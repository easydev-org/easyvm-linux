#!/usr/bin/env python3
"""pearos — the NiceC0re installer, as coroutines. The file system is the installer's default.

WHAT THIS IS

    A translation of `pearos/steps/install.walk` (22 steps): the walk's disk, the ISO as a CD-ROM, a
    desktop, two pages NO OTHER CALAMARES MEDIUM HERE HAS, and then Calamares itself.

    pearOS'S CALAMARES HAS NO `Users` PAGE. The account is created on first boot, which is why this
    walk declares neither `user` nor `password`: naming a credential nothing on the disk holds is a
    lie a later stage would discover.

THE TWO PAGES THAT ARE PEAROS'S OWN

    Language   the wrapper's page, an ARROW in the bottom-right rather than a worded button.
    Recovery   a macOS-style chooser. `Install pearOS NiceC0re` is the SECOND ROW and `Continue` is
               the button, AND BOTH ARE NEEDED: choosing a row only moves the highlight, and the row
               highlighted on arrival is `Restore from Time Machine` - so a script that pressed
               Continue without choosing would wipe nothing and install nothing.

THE WAIT THAT COST A FULL RUN, KEPT AS A WARNING

    The end of the install was once detected by watching a 25-pixel strip along the bottom for
    `Done`. MEASURED on run 45600760174: 83 minutes in `follow it`, then failure, on an install that
    had finished in twenty. The strip is BLANK on the progress page and its button label is too small
    for the reader - 159 consecutive empty reads. The witness is the HEADING: `All done.` is drawn
    large, centred, and on no other page of this installer.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 1800
MACHINE = 'q35,accel=kvm,vmport=off'

# THE WALK'S OWN VECTOR, `-machine` INCLUDED: a verbatim `launch` adds no machine, and without one
# qemu picks a default with no accelerator. `-serial` is the engine's.
ARGS = ["-machine", MACHINE] + [
    # `-display none` IS REQUIRED IN A CONTAINER: without it qemu tries to open a window, and the
    # framebuffer the daemon screenshots is never created. The engine adds it on the walkthrough path
    # and a VERBATIM vector must carry it itself - the same rule as `-machine`.
    "-display", "none",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
    "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m", "4096",
    "-chardev", "socket,id=qga0,path=qga.sock,server=on,wait=off",
    "-device", "virtio-serial",
    "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
    # `virtio-vga` IS A PCI DEVICE, which `q35` provides.
    "-device", "virtio-vga,xres=1920,yres=1080",
    "-device", "qemu-xhci,id=xhci",
    "-device", "usb-tablet,bus=xhci.0",
    "-device", "usb-kbd,bus=xhci.0",
    "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0",
    "-device", "ide-cd,drive=media0,bootindex=0",
    "-drive", "file=%s,if=none,format=raw,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=1",
    "-audiodev", "none,id=snd0",
    "-device", "ich9-intel-hda",
    "-device", "hda-duplex,audiodev=snd0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

# 128 GiB, LIKE EVERY OTHER LINUX LEG HERE. The hand run that produced the reference pictures used
# a smaller disk; the size a published image carries is this one.
DISK_GB = 128

# THE INSTALL TAKES ABOUT TWENTY MINUTES IN CI. 120 attempts of fifteen seconds is thirty minutes of
# headroom past what the hand run took.
INSTALL_BUDGET = 30 * 60


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    """The two files the vector names, made absolute for the daemon."""
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def wait_screen(step, vm, words, rect=None, poll=3.0):
    """Wait until EVERY word is on screen in `rect`, inside the step's budget."""
    await vm.wait_screen_text(step, words, rect, poll=poll)


# AN INSTALLER THAT FAILED MUST NOT BE WAITED OUT.
#
# MEASURED on run 46189143818: Calamares put `Could not unmount target system,` on screen and the
# script went on waiting the full thirty minutes for `All done.` - printing 360 identical lines while
# the answer had been on the screen since minute four. The wait's own log is what showed it; the wait
# itself did nothing about it.
#
# SO THE PAGE IS CHECKED FOR THE WORDS AN INSTALLER USES WHEN IT GIVES UP, and the leg fails with the
# sentence rather than with a budget.
FAILURE_WORDS = ("could not", "failed", "error", "unable to", "no space")


async def wait_install(step, vm) -> None:
    """Wait for `All done.`, and FAIL EARLY when Calamares says it could not finish.

    THE SCREEN IS READ ONCE PER POLL AND ASKED TWO QUESTIONS: is it done, and has it given up. The
    second is what a thirty-minute budget cannot answer - it only says the wait ran out.
    """
    while True:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, (700, 250, 1240, 900))).lower()
        if "all done" in text:
            step.note("found 'all done'")
            return
        for word in FAILURE_WORDS:
            if word in text:
                raise SystemExit("the installer gave up: %r" % text.strip()[-400:])
        seen = text.strip()[:160]
        if seen != getattr(step, "_last_screen", None):
            step._last_screen = seen
            step.note("installing; screen said %r" % seen)
        else:
            n = getattr(step, "_polls", 0) + 1
            step._polls = n
            if n % 10 == 0:
                step.note("still installing (%d polls, screen unchanged)" % n)
        await step.sleep(5)


async def click_and_settle(vm, x: int, y: int, seconds: float) -> None:
    """Click, then let the page repaint - the walk's `input` + `settle`, in one call.

    THE SETTLE IS NOT PADDING: every one of these pages draws over about a second, and a click sent
    before it finishes lands on the page behind. The walk's numbers are kept.
    """
    await vm.click(x, y)
    await asyncio.sleep(seconds)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    iso = work / "pearos.iso"
    disk = work / "disk.raw"
    if not iso.exists():
        raise SystemExit("no installer at %s - the assets pull step must run first" % iso)

    if not disk.exists():
        log_step("create the disk", "%d GiB" % DISK_GB)
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
    video = work / "install.mp4"

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    # TWO ARGUMENTS HAVE ONE PLACEHOLDER EACH, NOT TWO.
    #
    # MEASURED on the first run (46186478904): `a % (iso, disk)` over EVERY element raised
    # `TypeError: not all arguments converted` on the first `%s`, because a one-placeholder string
    # cannot take two. The medium and the target are named separately and substituted separately.
    args = [a % str(iso) if a.count("%s") == 1 and "media=cdrom" in a
            else a % str(disk) if a.count("%s") == 1
            else a
            for a in ARGS]
    async with budget(BOOT_TIMEOUT, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(args, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
        # THE LIVE SESSION LANDS ON A DESKTOP AND OPENS ITS OWN WELCOME WINDOW - there is no greeter.
        # `Welcome` is the window's title and the first word of every frame once the panel is up.
        log_step("wait for the live desktop")
        async with budget(180 * 5, "the live session is at its desktop") as step:
            await wait_screen(step, vm, ["welcome"], rect=(0, 0, 1920, 60), poll=4)

        log_step("open the installer", "the welcome window's first button")
        await click_and_settle(vm, 893, 322, 25)

        # THE WRAPPER'S LANGUAGE PAGE, whose Next is an ARROW in the bottom-right.
        log_step("language page")
        async with budget(60 * 5, "the installer's language page") as step:
            await wait_screen(step, vm, ["language"], rect=(700, 380, 1250, 620), poll=3)
        log_step("take English, already selected")
        await click_and_settle(vm, 1345, 845, 20)

        # THE RECOVERY CHOOSER. THE ROW IS CHOSEN, THEN THE BUTTON PRESSED - because the row
        # highlighted on arrival is `Restore from Time Machine`.
        log_step("the recovery chooser")
        async with budget(90 * 5, "the recovery chooser") as step:
            await wait_screen(step, vm, ["install", "pearos", "restore", "from", "time", "machine"],
                              rect=(700, 320, 1240, 830), poll=3)
        log_step("choose Install pearOS NiceC0re")
        await click_and_settle(vm, 970, 481, 6)
        log_step("continue into Calamares")
        await click_and_settle(vm, 1179, 797, 30)

        # FROM HERE IT IS CALAMARES.
        log_step("Calamares is up")
        async with budget(90 * 5, "Calamares is up") as step:
            await wait_screen(step, vm, ["welcome", "to", "the", "pearos", "installer"],
                              rect=(600, 60, 1330, 120), poll=3)

        # WELCOME -> LOCATION -> KEYBOARD. Each page's Next is the same pill in the bottom-right, and
        # each arrives with its own default already chosen: a zone on the map, English (US) on the
        # keyboard.
        for page in ("welcome", "location", "keyboard"):
            log_step("%s - next" % page)
            await click_and_settle(vm, 1777, 933, 18 if page != "keyboard" else 30)

        # THE PARTITIONS PAGE ARRIVES WITH NOTHING SELECTED AND ITS Next IS DISABLED until the disk is
        # told what to do. MEASURED on that frame: the radio beside `Erase disk` is empty and the pill
        # reads (47,47,47); after the click the chosen file system appears. WHICH file system that
        # is, is the installer's default - this repository no longer forces one.
        log_step("partitions - choose erase disk")
        await click_and_settle(vm, 20, 104, 8)
        log_step("partitions - next")
        await click_and_settle(vm, 1777, 933, 25)

        # THE SUMMARY IS READ RATHER THAN ASSUMED. On the measured frame it showed `300.00 MiB FAT32`
        # (EFI) and a root partition sized to the disk; the root file system is whatever this medium
        # chooses, which is the policy now.
        log_step("summary - install")
        await click_and_settle(vm, 1757, 933, 30)

        # THE INSTALL, READ FROM THE HEADING - see the file comment for the 83-minute run that
        # watched a blank strip instead.
        log_step("the install", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install runs to all done") as step:
            await wait_install(step, vm)

        log_step("dismiss the finished installer")
        await click_and_settle(vm, 1862, 933, 15)

        # "DONE" IS NOT "FLUSHED". MEASURED on mint's published disk: it boots to a bare `grub>`
        # although grub.cfg exists - a bootloader installed and its configuration not fsynced when
        # `stop kill` terminated qemu. Twenty-five seconds is the walk's number.
        log_step("give the installer its last few seconds")
        await asyncio.sleep(25)
    finally:
        try:
            rec = await vm.stop_recording()
            log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK, AND `-s` CANNOT TELL THE DIFFERENCE.
    #
    # `qemu-img create` writes a 197,632-byte header - "0 MiB" - and MEASURED on run 46194986217 an
    # install that never began published exactly that after waiting its whole budget. The stage's own
    # floor catches it LATER, after the upload attempt; this says it HERE, where the reason is still
    # in the log one step above.
    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (look for the step whose log line came last)"
                         % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB allocated"
             % (out.name, AsyncEasyVM.allocated_bytes(str(out)) / 2**20))


def _create_disk(path: pathlib.Path, gigabytes: int) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))