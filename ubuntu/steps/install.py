#!/usr/bin/env python3
"""ubuntu — the subiquity walk, as coroutines.

WHAT THIS IS

    A translation of `ubuntu/steps/install.walk` (59 steps, 517 lines of YAML) into the same walk
    expressed as Python. The vocabulary it replaces was the reason v0.0.5 exists:

        step "keyboard layout"                       async def next_page(vm, step, words=[...])
          input 1355 848                             await vm.click(1355, 848)
          settle 12                                  await step.sleep(12)

    The YAML had a `repeat do/until` block, `read`/`check`/`see` verbs, `mode: text|like`, `rect`,
    `rect_at` and a `words:` list with its own nesting rules. Here the same thing is a function with
    a `while` in it and a `for` that names what it is waiting for.

THE SHAPE OF A PAGE, AND IT IS THE WHOLE FILE

    Every page is: WAIT FOR IT TO BE DRAWN, CLICK NEXT, LET IT REPAINT. The wait is not politeness -
    MEASURED on run 45120549330: the words "Welcome to Ubuntu" appear while the page is still half
    painted, so a click that followed only the words landed on nothing and the walk sat for three
    minutes. That is why `next_page` waits for TEXT before clicking, and why the two places where
    text is not enough use a PIXEL REFERENCE instead.

THE REFERENCE IMAGES ARE THE WALK'S OWN

    `reference/desktop.png` and `reference/langpage.png` live beside this file. They are frames from
    runs that succeeded, and `similar_to` is a mean absolute difference - stable against a small
    brightness drift, honest about movement.

EVERY PHASE HAS A BUDGET, AND THE RUNNER STOPS THE MACHINE WHEN ONE EXPIRES

    A 59-step install spends most of its time waiting for pages. `budget(...)` cancels a wait where
    it stands, so a page that never draws costs its own budget and not the job's whole timeout.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
from typing import Sequence

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm import SSH
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE. `work` is the SHARED directory - the ISO, the disk and
# the recording are there - and the frames this install compares against live next to the script.
STEPS = pathlib.Path(__file__).resolve().parent

# THE INSTALLER'S OWN DISK AND MEDIA, AND THE ONLY DIFFERENCE FROM THE SSH STAGE'S ARGV: a 128 GiB
# empty target and Ubuntu's ISO as a CD-ROM that boots first.
def install_args(disk: str, iso: str) -> list[str]:
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
        "-display", "none",
        # THE CONSOLE IS THIS STAGE'S ONLY LOG. The install is driven by clicking, so a failure looks
        # like a page that never drew; the serial log is where the kernel and subiquity say why.
        "-serial", "file:console.log",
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
        # THE MEDIA BOOTS FIRST, the target second. `bootindex=0` on the CD is what makes qemu start
        # the installer rather than the empty disk.
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0" % iso,
        "-device", "ide-cd,drive=media0,bootindex=0",
        "-drive", "file=%s,if=none,format=qcow2,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=1",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


# THE SAME NEXT BUTTON ON EVERY PAGE, because subiquity puts it in the same place from the second
# page onwards. The walk repeats `input 1355 848` seventeen times; naming it once is why this file
# is shorter than the YAML and says the same thing.
NEXT = (1355, 848)

# EACH PHASE'S BUDGET. These are the walk's own numbers, not round constants:
#
#	BOOT      15 minutes - `timeout 1800` on the boot step, and a live desktop under KVM is minutes.
#	DESKTOP   9 minutes - `max 1080 pause 5`, then the installer window's own `max 120`.
#	PAGE      2 minutes - `max 24 pause 5`, the page wait on every single page.
#	SETTLE    the walk's `settle 12` after a Next, plus room for a slow repaint.
#	INSTALL   22 minutes - `max 270 pause 5` for "installed and ready to use".
BOOT_BUDGET = 15 * 60
DESKTOP_BUDGET = 9 * 60
PAGE_BUDGET = 2 * 60
INSTALL_BUDGET = 22 * 60
SETTLE_AFTER_CLICK = 12

# THE DISK, AT THE WALK'S OWN SIZE. `ubuntu/steps/install.walk` says `size 128`; a hand transcription
# wrote 40 into this workflow's `disk_gb`, and the same 24 GiB-scale disagreement cost anduinos five
# runs (see tests/test_walk_translation.py::test_the_disk_is_the_size_the_walk_names).
DISK_GB = 128

# THE SETTLES ARE REAL SECONDS AND THEY ADD UP: seventeen pages at twelve seconds is three and a
# half minutes of waiting on top of the install. `EASYVM_SETTLE_SCALE` divides them, and it exists
# so `tests/test_install_walk.py` can drive all 59 steps in a second - a test that had to wait the
# real time would be a test nobody runs. The default of 1.0 is the walk's own timing.
SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)


async def settle(seconds: float) -> None:
    """Sleep (scaled for tests), because every page needs a moment to repaint after a click."""
    await asyncio.sleep(seconds / SETTLE_SCALE if SETTLE_SCALE > 0 else 0)


async def next_page(vm: AsyncEasyVM, words: Sequence[str],
                    rect: Sequence[int] | None = None,
                    wait_after: float = SETTLE_AFTER_CLICK,
                    name: str = "") -> None:
    """WAIT FOR THE PAGE, CLICK NEXT, LET IT REPAINT - the shape every page has.

    THE WAIT IS THE POINT. `subiquity` draws a page over about a second, and a click sent before it
    is finished lands on the page behind it. MEASURED: a walk that clicked on a word match sat for
    three minutes on a page whose Next button had not been painted yet.

    `words` IS A CONJUNCTION - every word must be present - because a single word like "update" also
    appears on pages that are not the update page.
    """
    label = name or ("page: " + " ".join(words))
    # THE PAGE IS ANNOUNCED BEFORE THE WAIT, not after it. A log that says "keyboard layout" only
    # once the page has drawn cannot answer "which page is it stuck on", which is the question a
    # 40-minute install raises.
    log_step(label)
    async with budget(PAGE_BUDGET, "wait for " + label) as step:
        await vm.wait_screen_text(step, words, rect)
    await vm.click(*NEXT)
    log_step("clicked Next on " + label)
    await settle(wait_after)


async def type_into(vm: AsyncEasyVM, point: tuple[int, int], text: str) -> None:
    """Click a field, REPLACE what is in it, and type - the four steps the walk repeats per field.

    THE `ctrl+a` AND `backspace` ARE NOT DECORATION. Subiquity pre-fills the full-name field with the
    live session's user, so typing without clearing produces `ubuntuVMuser`, and the account page
    then refuses the username it was given.
    """
    await vm.click(*point)
    await vm.key("ctrl+a")
    await settle(1)
    await vm.key("backspace")
    await settle(1)
    await vm.type(text)
    await settle(2)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.qcow2"
    iso = work / "ubuntu.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    # THE DISK IS CREATED HERE, NOT BY THE DAEMON. `qemu-img create` is a file operation, and the
    # daemon drives a machine; a 128 GiB qcow2 is an empty header either way.
    if not disk.exists():
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.qcow2")
    video = work / "install.mp4"
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk), str(iso)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
        # THE LIVE DESKTOP. `reference/desktop.png` is the top 120 pixels of a booted live session -
        # the panel, which is the part that is the same on every machine. A word list says the
        # desktop exists; the pixels say it FINISHED drawing.
        async with budget(DESKTOP_BUDGET, "wait for the live desktop") as step:
            await vm.wait_screen_like(step, str(STEPS / "reference/desktop.png"),
                                      rect=(0, 0, 1920, 120), threshold=0.90)

        # THE LIVE SESSION LEAVES A RIGHT-CLICK MENU OPEN, and it covers the installer's window.
        await vm.key("esc")
        await settle(2)

        # THE INSTALLER WINDOW, WHICH IS A DIFFERENT QUESTION FROM "IS THERE A DESKTOP".
        #
        # MEASURED ACROSS THREE RUNS: run 44349187441 captured the installer as a black rectangle
        # (0.6753), run 44361392014 caught a right-click menu (0.6664), and run 44365861355 caught
        # the window fully drawn (0.6710). Three different screens under one word list - so the
        # window is waited for as a PICTURE, and the reference is the frame from a run that passed.
        async with budget(PAGE_BUDGET, "wait for the installer window") as step:
            await vm.wait_screen_like(step, str(STEPS / "reference/langpage.png"),
                                      rect=(0, 0, 1920, 1080), threshold=0.92)
        await settle(3)

        # THE WIZARD, PAGE BY PAGE. Each `next_page` waits for THIS page's own words, because a click
        # that assumes the page before it is a click that can miss.
        await next_page(vm, ["accessibility"])
        await next_page(vm, ["keyboard", "layout"], rect=(885, 208, 1036, 271))
        await next_page(vm, ["internet", "connection"], rect=(873, 210, 1046, 268))

        # THE UPDATE DIALOG IS CONDITIONAL, AND IT BLOCKS EVERY PAGE BEHIND IT.
        #
        # THIS IS THE ONE PLACE THE WALK BRANCHED (`if update_offered`), and here it is an `if` the
        # reader can follow: the same words in the same rectangle, and a Next only when they are
        # there. A machine with no network offers no update, so the branch is real rather than
        # defensive.
        frame = await vm.screenshot()
        offered = await asyncio.to_thread(
            frame.has_words, ["update", "available"], (883, 208, 1036, 271))
        if offered:
            log_step("the installer offered an update; taking its Next")
            await vm.click(*NEXT)
            await settle(8)

        await next_page(vm, ["install", "ubuntu"], rect=(944, 477, 1085, 554))
        await next_page(vm, ["interactive", "installation"], rect=(944, 209, 1045, 501))
        await next_page(vm, ["apps"], rect=(937, 433, 1027, 496))
        await next_page(vm, ["proprietary"], rect=(1082, 397, 1232, 465))
        await next_page(vm, ["erase", "disk"], rect=(944, 473, 1054, 545))
        await next_page(vm, ["encryption"], rect=(852, 210, 967, 271))

        # THE ACCOUNT PAGE, WHERE EVERY FIELD IS CLICKED, CLEARED AND TYPED.
        log_step("create your account", "four fields, each cleared before typing")
        async with budget(PAGE_BUDGET, "wait for the account page") as step:
            await vm.wait_screen_text(step, ["create", "account"])
        await type_into(vm, (1139, 393), user)          # full name
        await type_into(vm, (1139, 501), user)          # username
        await type_into(vm, (1050, 563), password)      # password
        await type_into(vm, (1139, 616), password)      # confirm

        # `require my password to log in` IS CLEARED, because the disk is driven over ssh and a
        # keyring prompt on the first login is a dialog nothing answers.
        await vm.click(923, 670)
        await settle(3)
        await vm.click(*NEXT)
        await asyncio.sleep(SETTLE_AFTER_CLICK)

        # THE TIME ZONE, BY CLICKING NEW YORK ON THE MAP rather than typing a zone name: the map is
        # what the reference frames were measured against.
        await next_page(vm, ["timezone"], rect=(944, 210, 1050, 268), wait_after=0)
        await vm.click(762, 483)
        await settle(4)
        await vm.click(*NEXT)
        await settle(14)

        # THE GREEN INSTALL BUTTON, on the summary page.
        await vm.click(*NEXT)
        await settle(30)

        # THE INSTALL ITSELF, WHICH IS THE LONGEST WAIT IN THIS FILE.
        #
        # THE MOUSE IS MOVED FIRST (`input 420 300`) because the screensaver would otherwise blank
        # the screen and the OCR would read nothing - the walk did the same thing, for the same
        # reason.
        log_step("the install", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the installer finishes") as step:
            # FAILURE_WORDS IS THE LIST AN INSTALLER USES WHEN IT STOPS. A budget only says the wait
            # ran out, which is a fact about the clock rather than about the disk.
            failure_words = ("could not", "failed", "error", "unable to", "no space")
            while True:
                await vm.click(420, 300)
                await step.sleep(20)
                frame = await vm.screenshot()
                text = (await asyncio.to_thread(frame.read_text, (690, 630, 1270, 730))).lower()
                if ("installed" in text and "ready" in text) or "restart now" in text:
                    break
                for word in failure_words:
                    if word in text:
                        raise SystemExit("the installer gave up: %r" % text.strip()[-400:])
                # THE INSTALLER'S OWN WORDS ARE THE PROGRESS BAR. Subiquity prints "Installing
                # system", "Copying files", "Running post-install", and each is a different phase -
                # far more useful than a percentage nothing here can measure.
                step.note("installer said %r" % text.strip()[:160].replace("\n", " | "))

        # "READY TO USE" IS NOT "FLUSHED". Twenty seconds is the walk's own number, and the machine is
        # then KILLED rather than shut down: a shutdown from an installer's live session takes
        # minutes and writes nothing the disk needs.
        await settle(20)
    finally:
        rec = await vm.stop_recording()
        log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        # THE MACHINE GOES BEFORE THE DISK IS READ. A qcow2 with a qemu still writing to it is a
        # corrupt image, and `stop` waits for the process.
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK. `qemu-img create` writes a 197,632-byte header -
    # "0 MiB" - and MEASURED on anduinos (run 46194986217) a leg that clicked the wrong button waited
    # its whole budget and published exactly that. The stage's floor catches it LATER, after the
    # upload; this says it while the reason is still one line above.
    size_mib = disk.stat().st_size >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (look for the step whose log line came last)"
                         % size_mib)

    # THE DISK IS COMPRESSED HERE, NOT IN THE DAEMON.
    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB" % (out, out.stat().st_size / 2**20))


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty qcow2, made HOST-SIDE because it is a file and not a machine."""
    import subprocess
    r = subprocess.run(["qemu-img", "create", "-f", "qcow2", str(path), "%dG" % gigabytes],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("qemu-img create: %s" % (r.stderr or r.stdout))
