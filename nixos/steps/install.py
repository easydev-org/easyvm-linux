#!/usr/bin/env python3
"""nixos — the graphical installer, as coroutines.

WHAT THIS IS

    A translation of `nixos/steps/install.walk` (36 steps): a 128 GiB disk, the ISO, a live desktop,
    then Calamares with a USERS PAGE whose form is filled in one pass.

THE SHAPE, AND IT IS DIFFERENT FROM pearos

    pearos clicks a fixed page sequence. This installer's page count depends on what it decides, so
    the walk CLICKS NEXT UNTIL A KNOWN HEADING APPEARS - `name`/`Password` for the users page,
    `partitioning`/`erase` for partitions, `overview` for the summary - and this does the same: a
    loop with a predicate rather than a list of clicks. That is what `wait_screen_text` is for.

THE STEP THAT WAS MISSING FOR A WHOLE RUN

    `PRESSING INSTALL IS NOT INSTALLING`. MEASURED on run 45225677859: the leg reached 34/34 and
    failed at `publish the disk` with

        the disk is 18 MiB, below the 512 MiB floor ... This is a qcow2 header with nothing written

    because the step above waited only until the word `Installing` appeared and the NEXT step killed
    the machine - twelve seconds to copy 3 GiB. So the end of the install is waited for BY ITS OWN
    WITNESS: `All done`, `installation completed` or `finished`, on the progress page's rectangle,
    with a thirty-minute budget.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 1800
MACHINE = 'q35,accel=kvm,vmport=off'

ARGS = ["-machine", MACHINE] + [
    "-display", "none",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
    "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m", "4096",
    "-chardev", "socket,id=qga0,path=qga.sock,server=on,wait=off",
    "-device", "virtio-serial",
    "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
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

DISK_GB = 128
INSTALL_BUDGET = 30 * 60
NEXT = (1330, 828)
FAILURE_WORDS = ("could not", "failed", "error", "unable to", "no space")


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def click_settle(vm, x: int, y: int, seconds: float) -> None:
    await vm.click(x, y)
    await asyncio.sleep(seconds)


async def next_until(step, vm, words, rect, *, attempts: int = 8, settle: float = 8.0):
    """READ THE PAGE FIRST, THEN CLICK ONLY IF THE DESTINATION IS NOT THERE - and nothing else.

    OVERSHOOT IS THE BUG THIS FIXES. MEASURED on run 46223488951:

        [04:22:44] found 'name password' after 3 click(s)     (the users page - correct)
        ...
        [04:23:24] clicking Next until ['partitioning', 'erase'] appears
        ::error::never reached ['partitioning', 'erase'] after 8 clicks;
                 the page said 'ne do you want to use to log i'

    The leg filled the users form, then `next to the partitions page` clicked EIGHT times and ended on
    `How do you want to log in?` - one page PAST partitions. The cause is the loop's ORDER: it read,
    did not find the heading (the page had not repainted yet), clicked, and on the next pass read a
    page that was ALREADY the destination, found it, and returned - having clicked once too many. On
    a page that advances in one click, `settle` shorter than the repaint makes that click skip the
    very page it was asked to stop on.

    SO THE PAGE IS READ, AND A CLICK ONLY HAPPENS WHEN THE HEADING IS ABSENT. A pass that finds the
    heading returns WITHOUT clicking; a page that is slow to repaint is waited on, not clicked past.
    THIS IS THE ANDUINOS LESSON IN ANOTHER FORM: a click is a thing to be proven, not a thing to do.
    """
    step.note("waiting for %r, clicking Next only while it is absent" % (words,))
    for i in range(attempts):
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, rect)).lower()
        if all(w.lower() in text for w in words):
            step.note("found %r after %d click(s)" % (" ".join(words), i))
            return
        step.note("%r is not here yet (pass %d); page says %r"
                  % (" ".join(words), i, " ".join(text.split())[:90]))
        await vm.click(*NEXT)
        # LET THE PAGE ACTUALLY REPAINT BEFORE READING AGAIN, so the next pass sees the new page
        # rather than the old one - which is what made a single click overshoot.
        await asyncio.sleep(settle)
    # ONE LAST LOOK BEFORE GIVING UP, so the message names what was actually on screen.
    frame = await vm.screenshot()
    text = (await asyncio.to_thread(frame.read_text, rect)).strip()
    raise SystemExit("never reached %r after %d clicks; the page said %r"
                     % (words, attempts, text[:200]))


async def fill(vm, x: int, y: int, value: str, *, settle: float) -> None:
    """Click a field, REPLACE what is there, and type - the walk's four steps per field."""
    await vm.click(x, y)
    await asyncio.sleep(1)
    await vm.key("ctrl+a")
    await asyncio.sleep(1)
    await vm.key("backspace")
    await asyncio.sleep(1)
    await vm.type(value)
    await asyncio.sleep(settle)


async def wait_install(step, vm) -> None:
    """Wait for the END of the install, and fail early if the installer gives up."""
    rect = (314, 241, 1600, 900)
    while True:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, rect)).lower()
        if ("all" in text and "done" in text) or "installation completed" in text \
                or "finished" in text:
            step.note("the installer finished")
            return
        for word in FAILURE_WORDS:
            if word in text:
                raise SystemExit("the installer gave up: %r" % text.strip()[-400:])
        if text.strip() != getattr(step, "_last_screen", None):
            step._last_screen = text.strip()
            step.note("installing; screen said %r" % text.strip()[:120])
        else:
            n = getattr(step, "_polls", 0) + 1
            step._polls = n
            if n % 10 == 0:
                step.note("still installing (%d polls, screen unchanged)" % n)
        await step.sleep(15)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    iso = work / "nixos.iso"
    disk = work / "disk.raw"
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    if not iso.exists():
        raise SystemExit("no installer at %s - the assets pull step must run first" % iso)

    if not disk.exists():
        log_step("create the disk", "%d GiB" % DISK_GB)
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
    video = work / "install.mp4"

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    args = [a % str(iso) if a.count("%s") == 1 and "media=cdrom" in a
            else a % str(disk) if a.count("%s") == 1 else a for a in ARGS]
    async with budget(BOOT_TIMEOUT, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(args, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
        # THE WALK'S OWN WITNESS, WHICH IS A PICTURE AND NOT A WORD.
        #
        # MEASURED on run 46221573728: `wait_screen_text(["nixos"])` answers on the LOGIN screen - the
        # word is there - so the leg went on to `open the installer` and double-clicked a desktop that
        # had not finished starting; the screen did not change for nine minutes and `Calamares is up`
        # timed out. THE WALK WAITS FOR `reference/desktop.png` AT 0.9 OVER `rect [1500,120,1900,280]`
        # - the top-right corner of THIS desktop - which is a picture no login screen matches.
        log_step("wait for the live desktop")
        async with budget(1080 * 5, "the live desktop") as step:
            await vm.wait_screen_like(step, str(pathlib.Path(__file__).resolve().parent /
                                               "reference/desktop.png"),
                                      rect=(1500, 120, 1900, 280), threshold=0.9, poll=5)

        # THE INSTALLER IS ON THE DOCK, AND THE DESKTOP PICTURE SAYS SO.
        #
        # MEASURED twice: `(960, 640)` is the CENTRE OF THE DESKTOP, and on this GNOME the NixOS
        # installer is a DOCK ICON at the bottom of the screen - `reference/desktop.png` shows the
        # orange download arrow at (1127, 1022) with Calamares already open, which is the state the
        # walk's `wait for the live desktop` waits for. A double-click at the centre of the desktop
        # opens nothing, and run 46221573728 spent its nine-minute budget on an unchanged screen.
        #
        # SO: click the dock's installer. If the window is already up, the click lands on its own
        # dock icon and brings it forward, which is harmless.
        log_step("open the installer")
        await click_settle(vm, 1127, 1022, 8)

        # THE WALK CLICKS (420,300) ON EVERY POLL OF THIS WAIT, AND THAT IS NOT NOISE.
        #
        # MEASURED on the walk's own comment-free line: `do: input 420 300; settle 10` runs until the
        # words appear. On this desktop the installer window can come up BEHIND the dock or without
        # focus, and a click on the desktop area brings it forward. It also reads `(810,361,978,495)`,
        # the window's own heading band, for `welcome` OR `language` OR `keyboard` - any of the three
        # says Calamares is up, which is right for a page that is still painting its title.
        log_step("Calamares is up")
        async with budget(30 * 25, "Calamares is up") as step:
            for _ in range(30):
                frame = await vm.screenshot()
                text = (await asyncio.to_thread(frame.read_text, (810, 361, 978, 495))).lower()
                if any(w in text for w in ("welcome", "language", "keyboard")):
                    step.note("Calamares is up: %r" % " ".join(text.split())[:80])
                    break
                await vm.click(420, 300)
                await asyncio.sleep(10)
            else:
                raise SystemExit("Calamares never drew its Welcome page; the last frame read %r"
                                 % " ".join(text.split())[:200])

        # THE LANGUAGE COMBO: open it, take the current entry.
        log_step("the language combo, opened and taken")
        await click_settle(vm, 1050, 736, 3)
        await vm.key("ret")
        await asyncio.sleep(3)

        # NEXT UNTIL THE USERS PAGE - the headings, not a click count.
        log_step("next through the pages, until the users page is up")
        async with budget(8 * 20, "the users page") as step:
            await next_until(step, vm, ["full", "name"], (560, 330, 1560, 560))

        # THE USERS FORM, IN ONE PASS. The full name is the account; the password is typed twice,
        # and the ADMINISTRATOR password twice more because this installer asks for both.
        log_step("users - full name")
        await fill(vm, 727, 375, user, settle=2)

        # A SHORT PASSWORD IS ALLOWED, because `admin1` is short and the policy would refuse it.
        log_step("users - allow a short password")
        await click_settle(vm, 634, 512, 3)

        log_step("users - password")
        await fill(vm, 722, 480, password, settle=2)
        log_step("users - repeat password")
        await fill(vm, 932, 480, password, settle=2)
        log_step("users - administrator password")
        await fill(vm, 722, 597, password, settle=2)
        log_step("users - administrator repeat password")
        await fill(vm, 932, 597, password, settle=3)

        log_step("next to the partitions page")
        async with budget(8 * 20, "the partitions page") as step:
            # `partitioning` IS IN THE SIDEBAR ON EVERY PAGE, so it cannot say which page this is -
            # the walk's own `[[partitioning], [erase]]` list is a disjunction and the sidebar only
            # ever satisfies the first. The page's OWN heading is `Erase disk` (its radio is the
            # default this installer preselects), and that phrase is not in the step list.
            await next_until(step, vm, ["erase", "disk"], (560, 330, 1560, 470), settle=6)

        log_step("partitions - erase the disk")
        await click_settle(vm, 633, 390, 6)

        log_step("partitions -> summary")
        async with budget(6 * 20, "the summary page") as step:
            await next_until(step, vm, ["overview"], (662, 322, 763, 377), attempts=6, settle=6)

        # PRESSING INSTALL IS NOT INSTALLING: the click is repeated until `Installing` appears,
        # because a single click that lands before the button is enabled does nothing.
        log_step("summary - install")
        async with budget(6 * 30, "the install begins") as step:
            await next_until(step, vm, ["installing"], (602, 809, 703, 870),
                             attempts=6, settle=12)

        log_step("the installation", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the installation runs to its end") as step:
            await wait_install(step, vm)

        # "DONE" IS NOT "FLUSHED": a bootloader installed and its configuration not yet fsynced when
        # `stop kill` terminates qemu boots to a bare `grub>` prompt.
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
    import subprocess
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))