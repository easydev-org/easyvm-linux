#!/usr/bin/env python3
"""zorin — the Zorin OS installer, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    Zorin OS ships its own installer, recognisable by the row of dots along the bottom of every
    page - SIX of them, one per step. The sequence is:

        Welcome -> Keyboard layout -> Updates and other software -> Installation type
                -> Where are you? -> Who are you? -> (installing) -> done

    IT OPENS BY ITSELF a minute or two into the live session, like Pop!_OS's, so there is no icon
    to find.

= THE TWO THINGS THAT MAKE THIS LEG WORK =============================================

    1. `Updates and other software` ARRIVES WITH `Download updates while installing Zorin OS`
       TICKED. On a CI runner with no network that is a wait with no end, so it is CLEARED
       before Continue. MEASURED on the hand run: the box is at (540,379) at 1920x1080.

    2. THE INSTALLER CAN SAY `"Install Zorin OS" is not responding.` MEASURED: the dialog offers
       `Force Quit` and `Wait`, and WAIT brings it back - the process is blocked, not dead. A leg
       that pressed Force Quit would have to start over, so this file presses Wait.

= THE ACCOUNT PAGE IS A FORM, AND TAB IS HOW IT IS FILLED ============================

    Five fields - Your name, Your computer's name, Pick a username, Choose a password, Confirm your
    password - and then TWO RADIO BUTTONS, not a checkbox:

        ( ) Log in automatically
        (o) Require my password to log in      <- this is the one that arrives selected

    `admin1` draws `Weak password` beside the field, which is a warning and not a gate.

= A PAGE IS A PICTURE, AND THE END IS TOO ============================================

    Zorin's installer fills the screen with a light card, so the comparison rectangle is the card:
    (500,240)-(1440,960). The finish is `Installation Complete` - a still page, like ubuntu's.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

# THE RULES EVERY LEG SHARES LIVE IN lib/walk.py - one copy, imported here.
import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402


BOOT_BUDGET = 15 * 60
FIRST_PAGE_BUDGET = 10 * 60
PAGE_BUDGET = 120
HANG_BUDGET = 90
INSTALL_BUDGET = 50 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

PAGE_RECT = (500, 240, 1440, 960)
# THE TIME-ZONE PAGE IS JUDGED BY ITS TITLE, NOT BY ITS MAP.
#
# MEASURED on run 46319886663: the page was reached and compared at 0.0104 - just over the
# threshold - and the uploaded frame says why: THE INSTALLER PICKED LOS ANGELES, because that is where
# a runner's IP says it is, while this leg's reference was cut from a hand run that had picked
# TOKYO. The highlighted region of the map is what differed, and it will differ on every runner.
#
# THE POLICY HERE IS TO ACCEPT THE INSTALLER'S OWN ZONE and not touch the map, so the map cannot be
# part of the test. Over the title band (500,240)-(1440,380) the time-zone page differs from every
# other page by 0.147 or more.
TIMEZONE_RECT = (500, 240, 1440, 380)
# = THE FINISH IS A SMALL DIALOG OVER A WALLPAPER THAT MOVES ==============================
#
# MEASURED on run 46355553728: `Installation Complete` was on screen and this leg read 0.4947
# against its own picture for forty-six minutes. The picture and the frame are the same page -
# but `PAGE_RECT` is (500,240)-(1440,960), which is far bigger than the dialog, so most of what
# it compares is ZORIN'S WALLPAPER. That wallpaper is a photograph of mountains under a sky
# whose clouds and whose clock both change: the only stable thing on the screen is the dialog.
#
# MEASURED on the picture: the dialog spans x 690..1228 at y 500..647. Over exactly that box,
# the finish differs from every other page by 0.0247 or more, its own picture by 0.0000, and
# from a black screen by 0.96 - so a blanked display cannot be mistaken for it.
COMPLETE_RECT = (690, 495, 1230, 650)

# THE `Download updates while installing Zorin OS` BOX. MEASURED in this leg's recording (frame
# f0115): the ticked blue square spans x 514..529, y 374..389, so its centre is (521,381).
DOWNLOAD_UPDATES_BOX = (521, 381)


def _download_updates_ticked(frame) -> bool:
    """True when the `Download updates` box is drawn TICKED (its own blue fill).

    MEASURED in this leg's recording: ticked 0.76 blue in the box, clear 0.00. The box is
    16x16 at x 514..529, y 374..389, so the test is on those pixels and nothing else.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("RGB"), dtype=np.int16)
    box = a[374:390, 514:530]
    if box.size == 0:
        return False
    blue = ((box[:, :, 2] > 170) & (box[:, :, 0] < 110)
            & (box[:, :, 1] > 120) & (box[:, :, 1] < 200))
    return bool(blue.mean() > 0.30)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE BOTTOM BAR. `Continue` on every page but the first, at (1349,765); `Install Now` on the
# installation-type page at (1353,765); and the confirmation's own `Continue` at (1293,674).
CONTINUE = (1349, 765)
INSTALL_NOW = (1353, 765)
CONFIRM_CONTINUE = (1293, 674)
# THE WELCOME PAGE'S `Install Zorin OS`, which is the right-hand of its two tiles.
INSTALL_ZORIN = (1222, 592)
# THE UPDATES PAGE'S FIRST CHECKBOX - `Download updates while installing`.
# THE ACCOUNT PAGE'S FIRST FIELD; the rest are reached by Tab.
YOUR_NAME_FIELD = (900, 386)
# ITS `Log in automatically` RADIO. The page arrives with `Require my password` selected.
LOG_IN_AUTOMATICALLY = (798, 590)


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA."""
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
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
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0" % iso,
        "-device", "ide-cd,drive=media0,bootindex=0",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=1",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    if name == "timezone":
        rect = TIMEZONE_RECT
    elif name == "complete":
        rect = COMPLETE_RECT
    else:
        rect = PAGE_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)






async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "zorin.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(walk.create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk), str(iso)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    # THIS LEG'S OWN RECORDING, so its reference pictures can be cut from the machine that runs it.
    # See lib/walk.record: only ubuntu recorded before b962207, which is why the other eleven had
    # nothing to re-cut a picture from.
    await walk.record(vm, work)

    try:
        # = THE INSTALLER OPENS ITSELF, AND ITS FIRST PAGE IS THE WITNESS ================
        log_step("1 - welcome")
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), work)

        log_step("2 - install `Install Zorin OS`, not `Try Zorin OS`")
        await vm.click(*INSTALL_ZORIN)
        await asyncio.sleep(15 * SETTLE_SCALE)

        log_step("3 - keyboard layout (English (US) is already chosen)")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await walk.wait_for_page(step, vm, "keyboard", lambda f: diff_from(f, "keyboard"), work)
        await vm.click(*CONTINUE)

        # = THE UPDATES PAGE: `Download updates` ARRIVES TICKED AND MUST BE CLEARED =========
        #
        # MEASURED, from THIS leg's CI recording (b5c3ff3) - frames f0115..f0132 are the page,
        # and in every one of them the box is BLUE WITH A TICK:
        #
        #     f0115..f0132   blue-fraction in the box = 0.76   TICKED
        #     f0133          install-type page (the box's area is white)
        #
        # and this leg's own reference picture, `page-updates.png`, shows the box EMPTY. That is
        # the state AFTER a press - so the picture and the screen disagree, and the wait did not
        # notice: over `PAGE_RECT` (500,240)-(1440,960) the box is ~200 pixels of a 940x720
        # comparison, so the page still scored 0.0003 and the wait "passed".
        #
        # THE CONSEQUENCE, two runs whose code was identical:
        #
        #     rev 9b76f6c   pressed the box, which turned a CLEAR box ON  -> 3-hour download
        #     b5c3ff3       pressed NOTHING, so a TICKED box stayed ON     -> 161-minute download
        #
        # The box arrives TICKED, so it is pressed once here. The MEASUREMENT that decides it is
        # the box's own blue fill at (514..529, 374..389), not a threshold over the whole page.
        log_step("4 - updates: clear `Download updates while installing Zorin OS`")
        async with budget(PAGE_BUDGET, "the updates page") as step:
            await walk.wait_for_page(step, vm, "updates", lambda f: diff_from(f, "updates"), work)
        # = THE BOX IS MEASURED, NOT ASSUMED =========================================
        #
        # Over the page rectangle the ticked box is 0.0013 of the difference - far under the
        # threshold - so "is this the updates page" says nothing about the box's state. It is
        # measured directly instead, in its own 16x16 pixels: MEASURED on this leg's recording,
        # a TICKED box is 0.76 blue and a CLEAR one is 0.00, so the box's own fill is the answer
        # and no page-wide threshold can hide it.
        frame = await vm.screenshot()
        if await asyncio.to_thread(_download_updates_ticked, frame):
            log_step("  the box arrives TICKED - clearing it")
            await vm.click(*DOWNLOAD_UPDATES_BOX)
        else:
            log_step("  the box arrives CLEAR - leaving it")
        await vm.click(*CONTINUE)

        # = THE INSTALLATION TYPE PAGE ARRIVES WITH `Erase disk` ALREADY SELECTED ========
        log_step("5 - installation type (`Erase disk and install Zorin OS` is preselected)")
        async with budget(PAGE_BUDGET, "the install type page") as step:
            await walk.wait_for_page(step, vm, "install-type", lambda f: diff_from(f, "install-type"), work)
        await vm.click(*INSTALL_NOW)

        # = `Write the changes to disks?` IS ITS OWN DIALOG ==============================
        log_step("6 - the confirmation, and its own Continue")
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await walk.wait_for_page(step, vm, "confirm", lambda f: diff_from(f, "confirm"), work)
        await vm.click(*CONFIRM_CONTINUE)

        # = THE TIME ZONE IS THE INSTALLER'S OWN (Tokyo, measured) =======================
        log_step("7 - where are you? (the installer's own zone)")
        async with budget(PAGE_BUDGET, "the time zone page") as step:
            await walk.wait_for_page(step, vm, "timezone", lambda f: diff_from(f, "timezone"), work)
        await vm.click(*CONTINUE)

        # = THE ACCOUNT: ONE CLICK, THEN TAB =============================================
        log_step("8 - who are you?")
        async with budget(PAGE_BUDGET, "the account page") as step:
            await walk.wait_for_page(step, vm, "account", lambda f: diff_from(f, "account"), work)
        await vm.click(*YOUR_NAME_FIELD)
        await asyncio.sleep(1 * SETTLE_SCALE)
        await vm.key("ctrl+a")
        await vm.key("backspace")
        await vm.type("VM User")
        await asyncio.sleep(1 * SETTLE_SCALE)
        for value in ("%s-desktop" % user, user, password, password):
            await vm.key("tab")
            await asyncio.sleep(0.6 * SETTLE_SCALE)
            await vm.key("ctrl+a")
            await vm.key("backspace")
            await vm.type(value)
            await asyncio.sleep(1.0 * SETTLE_SCALE)
        # `Require my password` ARRIVES SELECTED; this is the radio beside it.
        log_step("  account - log in automatically at %r" % (LOG_IN_AUTOMATICALLY,))
        await vm.click(*LOG_IN_AUTOMATICALLY)
        await vm.click(*CONTINUE)

        log_step("9 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches Installation Complete") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(20)
                # THE POINTER MOVES BEFORE THE SHOT, LIKE EVERY OTHER LONG WAIT IN THIS REPOSITORY.
                # MEASURED on this leg: the install phase has read a constant 0.8914 for 11, 28 and
                # then 35+ minutes across runs - which is the NORMAL installing reading, but a
                # session that blanks during a half-hour copy draws nothing and would print the same
                # number forever, because this loop had no awake step. The top centre is above the
                # installer's content (see lib/walk: the pointer must not hover a control).
                await vm.move(960, 8)
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: INSTALLATION COMPLETE (%.4f)"
                              % (rounds * 20 / 60.0, score))
                    # A FRAME THAT LOOKS FINISHED ON AN UNWRITTEN DISK IS NOT A FINISHED INSTALL.
                    # MEASURED on runs 46347168775 and 46347207905: `INSTALLATION COMPLETE (0.0000)`
                    # at two and seven minutes, and the publish step then refused the disk - `allocates
                    # 0 MiB, below the 512 MiB floor`. The picture still decides; this only asks whether
                    # the install can be over, with the same floor the publish step enforces.
                    written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                    if written < 512:
                        step.note("the frame looks finished but the disk has only %d MiB written" % written)
                        await step.sleep(15)
                        continue
                    break
                step.note("minute %.1f: not complete yet (%.4f)"
                          % (rounds * 20 / 60.0, score))
                # = NO `Skip` IS PRESSED, AND THAT WAS MEASURED TOO ==========================
                #
                # A `Skip` pill sits beside the progress line and the pathological frame invites
                # pressing it. MEASURED, it makes things worse: run d93e76c pressed it twice at
                # 0.8914 - a WORKING install - and the page went to 0.9175 and never finished.
                #
                #     0.8914  unbroken for 13 minutes -> INSTALLATION COMPLETE (0.0000) on a green
                #             run of this same code
                #     0.9175  what the page became after `Skip`, still there past minute 25
                #
                # The three-hour fetch is prevented at its SOURCE instead - the `Download updates`
                # box is no longer ticked by this leg (see step 4) - so the fetching page cannot
                # arise, and a press that only ever ran on a screen already being fetched for is
                # gone with it.
                if work is not None:
                    try:
                        (work / "page-complete-failing.png").write_bytes(frame.png)
                    except OSError:
                        pass

        await asyncio.sleep(25 * SETTLE_SCALE)
    finally:
        await vm.stop()

    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit(
            "the disk allocates only %d MiB after the install - the installer never wrote to it, "
            "so a click did not reach its disk (the last logged step is the one to read)"
            % size_mib)

    log_step("publish the disk as it is", "sparse raw, no conversion")
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB allocated"
             % (out.name, AsyncEasyVM.allocated_bytes(str(out)) / 2**20))


