#!/usr/bin/env python3
"""endeavour — the Calamares walk for EndeavourOS, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    EndeavourOS boots to a live desktop with a welcome window, and its installer offers TWO
    methods before Calamares opens:

        Online   - lets you choose your desktop; internet connection is required
        Offline  - gives you the KDE desktop; internet connection is NOT needed

    THE OFFLINE METHOD IS THE ONE THIS FILE TAKES, and not only because a CI runner may have no
    network: it is also what the walk this replaces did, in a step called exactly that.

    Then Calamares runs nine pages:

        Welcome -> Location -> Keyboard -> Bootloader -> Partitions -> Users
                -> Summary -> (confirm) -> Install -> Finish

    `Bootloader` is EndeavourOS's own page - Systemd-boot, Grub, or none - and it arrives with
    Systemd-boot selected, which is the installer's recommendation.

= THE LANGUAGE IS JAPANESE, AND THAT IS THE MEDIUM'S OWN CHOICE =======================

    MEASURED: this ISO opens in Japanese, and its language list (ordered by each language's own
    name) does NOT contain an English entry near the ones that start with "A". The Welcome page's
    combo can be searched by typing - `American` selects American English where the list has it -
    but on this medium the installer's own UI language is not worth fighting.

    WHAT MATTERS IS THE SYSTEM LOCALE, and that lives on the LOCATION page, not in the Welcome
    combo. MEASURED: the Welcome combo changes only the installer's own words; the Location page
    says, in two lines with a `Change...` button each,

        The system language will be set to ...
        The numbers and dates locale will be set to ...

    and the second one - the LOCALE - is what makes every later page's labels appear in another
    language. This file presses the locale's `Change...` and picks `en_US.UTF-8` by typing, so the
    installed system has a predictable locale whatever language the medium booted in.

= A PAGE IS A PICTURE ================================================================

    Whole-dialog comparison over (330,190)-(1580,935), threshold 0.01. MEASURED across these nine
    pages: the same page differs by 0.0000 and the closest two different pages by 0.0111 - BOTH
    the Summary page and the confirmation that sits ON TOP of it. The confirmation is therefore
    compared over ITS OWN box (682,414)-(1829,1049), where it differs from Summary by 0.0142.

= TAB, NOT COORDINATES, ON THE USERS PAGE ============================================

    MEASURED: this Users page RE-LAYS ITSELF OUT as fields are filled, because the labels wrap and
    the hint lines grow. A click aimed at "the password box" lands on the computer name box two
    fields above it. The fields are therefore reached by Tab from a first click on the full name,
    which is stable whatever the layout does underneath.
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
INSTALL_BUDGET = 80 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# THE WIZARD'S CONTENT, MEASURED. (340,180)-(1570,780) excludes the italic TITAN NOVA branding in
# the lower left, which is part of the wallpaper rather than the installer.
#
# MEASURED after the partitions picture was replaced with a runner's own frame (see that file's
# note): the closest two different pages are 0.0205 apart, and the confirmation keeps its own box.
PAGE_RECT = (340, 180, 1570, 780)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15
# THE CONFIRMATION IS A BOX DRAWN ON TOP OF THE SUMMARY PAGE, so over the page's rectangle the two
# differ by only 0.0111. Over the BOX they differ by 0.0142, which is the margin this file uses.
CONFIRM_RECT = (682, 414, 1829, 1049)

# THE WELCOME WINDOW'S `Start the Installer`, then the method dialog's `Offline`.
START_INSTALLER = (761, 431)
# THE `Choose installation method` DIALOG'S `Offline` BUTTON, measured off the frame that shows it.
OFFLINE_METHOD = (1067, 592)
# THE WIZARD'S BUTTONS. Next on every page, and `Install` on Summary seven pixels to its right.
NEXT = (1384, 890)
SUMMARY_INSTALL = (1391, 890)
# THE CONFIRMATION'S OWN BUTTON.
INSTALL_NOW = (1063, 536)
# THE PARTITIONS PAGE'S RADIO.
ERASE_DISK_RADIO = (560, 248)
# THE LOCATION PAGE'S SECOND `Change...`, for the numbers/dates locale.
LOCALE_CHANGE = (1510, 833)
# THE USERS PAGE'S FIRST FIELD. Everything after it is reached by Tab.
# THE ADMINISTRATOR'S OWN PAIR, from this leg's .walk: "input 700 703" and "input 993 703".
ROOT_PASSWORD = (700, 703)
ROOT_PASSWORD_REPEAT = (993, 703)
FULL_NAME_FIELD = (850, 301)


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


def _diff_over(frame, name: str, rect) -> float:
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)


# = THE WINDOW IS NOT ALWAYS AT THE SAME PLACE, SO THE BUTTONS ARE DERIVED FROM IT =====
#
# MEASURED on nixos run 46320948765, from the frame that leg uploaded: the whole installer window
# sat 16 PIXELS LOWER than in the reference, so a hard-coded NEXT landed ABOVE the button, the click
# did nothing, and the leg waited out its budget on the page it had already reached. The log read
# `waiting for location (0.1103)` - exactly the sidebar distance between welcome and location - which
# looks like "the wrong page" and was really "the button was missed".
#
# MEASURED again on cachyos run 46319844131: its `Launch installer` button is at (958,744) in the
# frame that leg uploaded and was hard-coded at (931,734) - 27 pixels off, same cause.
#
# Qt centres its window in the desktop's WORK AREA, and a runner's work area is not the one these
# pictures were taken on. A coordinate copied from a picture is therefore only correct on the machine
# that took it. THE WINDOW'S OWN TOP EDGE IS MEASURED ON EVERY PAGE and the points are placed
# relative to it.
# THE WINDOW DOES NOT MOVE ON THIS MEDIUM, AND THAT WAS MEASURED RATHER THAN ASSUMED.
#
# The first version of this file tried to find the window's corner on every frame. MEASURED on the
# frame run 46319854376 uploaded against this leg's own reference: the two are PIXEL-IDENTICAL around
# the `Start the Installer` row (the same edges at x 610/615/616/625/626/635/636 and the same
# brightness profile at y 471..477). So there is nothing to compensate for here, and the guessing is
# gone.
#
# WHAT WAS WRONG WAS THE TIMING. MEASURED in that run's own log:
#
#     [22:57:05] the screen is up and steady (0.0257)
#     [22:57:06] === choose the OFFLINE method        <- clicked ONE SECOND later
#     [22:57:17] === 1 - welcome
#
# The welcome window is drawn by the session AFTER the desktop is ready, and the click went in while
# it was still appearing - so nothing was started, and the leg waited its whole budget at 0.3143.
# THE CLICK IS NOW RETRIED UNTIL THE WIZARD ANSWERS.


# = THE KEYBOARD PAGE'S TWO LISTS SCROLL WITH THE SELECTION, SO THEY CANNOT BE COMPARED =====
#
# MEASURED on run 46501661106, whose `page-keyboard-best.png` IS the keyboard page - the sidebar
# has `Keyboard` highlighted, the model row says `Generic 105-key PC`, the key drawing is drawn -
# and it read 0.0107, just over the 0.01 threshold, for its whole budget.
#
# The difference is WHICH PART OF EACH LIST IS SHOWING. The left list is scrolled so that
# `English (US)` - the selected layout - is its bottom row; the picture was cut with the list at
# its top, so the picture's top row is `English (US)` and the runner's is `Croatian`. Every row
# below that is shifted, and that shift is the 0.0107.
#
# That is the SELECTION showing through, not a different page: the layout is already the one this
# leg wants. So the comparison uses the keyboard's OWN DRAWING and model row,
# (700,205)-(1420,400), which do not scroll.
#
# MEASURED against that run's frame: keyboard 0.0000, nearest other page 0.2764. (confirm/summary
# are within 0.0000 of each other over this strip, but each has its own rectangle and neither is
# ever asked by this name, so it cannot confuse them.)
KEYBOARD_RECT = (700, 205, 1420, 400)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    if name == "confirm":
        return _diff_over(frame, name, CONFIRM_RECT)
    if name == "keyboard":
        return _diff_over(frame, name, KEYBOARD_RECT)
    return _diff_over(frame, name, PAGE_RECT)








async def _bright_fraction(frame) -> float:
    """The fraction of a frame brighter than 200/255 - to tell a drawn screen from black."""
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 200).mean())


async def _set_locale_english(vm: AsyncEasyVM) -> None:
    """Press the numbers/dates locale's `Change...` and pick en_US.UTF-8 BY TYPING.

    = WHY TYPING AND NOT ARROW KEYS ==================================================

    MEASURED: the locale list is long - the entry is reached in this order: ja_JP -> k -> h -> g ->
    e -> en_AG -> ... -> en_SE -> en_SG -> en_US.UTF-8, about forty Down presses, and every one is
    a chance to overshoot silently. TYPING IS DIRECT: the list jumps to the first entry whose text
    starts with what was typed, so `en` lands in the `en_*` group at once. That is the whole reason
    this helper types.
    """
    await vm.click(*LOCALE_CHANGE)
    await asyncio.sleep(3 * SETTLE_SCALE)
    await vm.type("en")
    await asyncio.sleep(1.5 * SETTLE_SCALE)
    # `en` lands on en_AG; the group's own order then takes a few Downs to reach en_US.
    for _ in range(12):
        await vm.key("down")
        await asyncio.sleep(0.2 * SETTLE_SCALE)
    await vm.key("ret")
    await asyncio.sleep(2 * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "endeavour.iso"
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
        # = THE LIVE DESKTOP AND ITS WELCOME WINDOW ======================================
        # = THE DESKTOP IS A PICTURE - THE UBUNTU RULE ==================================
        #
        # This used to poll the frame's brightness until it held above 0.002 for three reads.
        # ubuntu measures no light anywhere: it waits for a PICTURE and keeps the pointer moving
        # so the session cannot blank. This leg's first page is `welcome`, so that is the wait.
        # = THE DESKTOP IS REACHED BY THE POINTER, AND THE WIZARD BY A CLICK ==============
        #
        # MEASURED on run 46422914923: this wait was changed to compare against `welcome`, and it
        # then read a constant 0.9944 - because `welcome` IS THE INSTALLER'S OWN FIRST PAGE, AND
        # THE INSTALLER HAD NOT BEEN OPENED YET. The thing that opens it is
        # `Start the Installer`, pressed just below.
        #
        # ubuntu's order, which this now follows: move the pointer so the session cannot blank,
        # click whatever opens the next page, THEN wait for that page's picture.
        log_step("wait for the live desktop, then press Start the Installer")
        # = THE LIVE DESKTOP IS WAITED FOR BY READING, NOT BY CLICKING ===================
        #
        # THIS WAS `for _ in range(40): await vm.click(960,540)` AND THAT IS NOT A KEEP-AWAKE,
        # IT IS FORTY CLICKS ON THE MIDDLE OF THE DESKTOP. The same loop on cachyos is what put
        # FIREFOX in front of the installer (run 46476529479: the saved frame is a browser with
        # four tabs), and the centre of a desktop is exactly where an icon can be.
        #
        # The green build (rev 879f294, artifact linux-endeavour 2026-11-30T03:15:42Z) clicked
        # NOTHING here: it read the frame and required the light to hold for three polls, which
        # is also why it cannot fire while the session is still blanking. That is restored.
        steady_lit = 0
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            while True:
                frame = await vm.screenshot()
                lit = await _bright_fraction(frame)
                if frame.width == 1920 and lit > 0.002:
                    steady_lit += 1
                    step.note("lit (%.4f), %d/3" % (lit, steady_lit))
                    if steady_lit >= 3:
                        step.note("the screen is up and steady (%.4f)" % lit)
                        break
                else:
                    steady_lit = 0
                step.note("waiting (%.4f lit)" % lit)
                await step.sleep(3)
        # THE WELCOME WINDOW'S `Start the Installer`, PLACED FROM THE WINDOW ITSELF.
        #
        # MEASURED on run 46319854376, from the frame that leg uploaded: the window's own left edge
        # is at x=616, and the hard-coded (761,431) - taken from a frame whose window sat elsewhere -
        # landed on the EMPTY SPACE BESIDE the button, so the wizard never opened and the leg waited
        # ten minutes (0.3143 of the welcome picture).
        # THE LAUNCH, THEN THE METHOD DIALOG, THEN THE WIZARD - IN THAT ORDER.
        #
        # `press_launch` as it stood waited for CALAMARES' welcome page after clicking, which cannot
        # work here: this medium puts `Choose installation method` up FIRST, and the wizard only
        # starts once `Offline` is chosen. So the retry loop is written out at the call site, with
        # the three things that actually have to happen between the click and the first page.
        #
        # MEASURED on run 46331639487's frame: the dialog is real, it is centred on the welcome
        # window, and its two buttons are `Online` and `Offline`.
        log_step("launch the installer, then choose the OFFLINE method")
        opened = False
        for attempt in (1, 2, 3):
            log_step("  attempt %d" % attempt)
            await vm.click(*START_INSTALLER)
            await asyncio.sleep(6 * SETTLE_SCALE)
            # THE METHOD DIALOG, WHICH IS UP WITHIN A FEW SECONDS OF THE CLICK.
            await vm.click(*OFFLINE_METHOD)
            try:
                async with budget(150, "the wizard after attempt %d" % attempt) as step:
                    await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), None)
                opened = True
                log_step("  the wizard is up")
                break
            except StepTimeout:
                log_step("  no wizard after attempt %d" % attempt)
        if not opened:
            raise SystemExit("the EndeavourOS installer never opened after three attempts")

        log_step("1 - welcome")
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), work)

        # = LOCATION, AND ITS TWO LANGUAGES ==============================================
        #
        # THE FIRST `Change...` IS THE SYSTEM LANGUAGE and the second is the NUMBERS/DATES LOCALE.
        # The second is the one that decides what language the rest of the wizard is drawn in, so
        # it is set to en_US.UTF-8 whatever the medium booted as. See _set_locale_english.
        log_step("2 - location (set the numbers/dates locale to en_US)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "location", lambda f: diff_from(f, "location"), work)
        await _set_locale_english(vm)
        await vm.click(*NEXT)

        log_step("3 - keyboard")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await walk.wait_for_page(step, vm, "keyboard", lambda f: diff_from(f, "keyboard"), work)
        await vm.click(*NEXT)

        log_step("4 - bootloader (systemd-boot, the installer's own choice)")
        async with budget(PAGE_BUDGET, "the bootloader page") as step:
            await walk.wait_for_page(step, vm, "bootloader", lambda f: diff_from(f, "bootloader"), work)
        await vm.click(*NEXT)

        log_step("5 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await walk.wait_for_page(step, vm, "partitions", lambda f: diff_from(f, "partitions"), work)
        await vm.click(*ERASE_DISK_RADIO)
        await vm.click(*NEXT)

        # = USERS: ONE CLICK, THEN TAB ===================================================
        #
        # MEASURED: this page RE-LAYS ITSELF OUT as fields fill, because the labels wrap - a click
        # aimed at the password box lands on the computer name two fields above. Tab is stable
        # whatever the layout does, so only the FIRST field is clicked.
        log_step("6 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await walk.wait_for_page(step, vm, "users", lambda f: diff_from(f, "users"), work)
        await walk.type_into(vm, FULL_NAME_FIELD, "VM User")
        for _ in range(1):
            await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type(user)
        await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type("%s-desktop" % user)
        # EVERY FIELD IS CLEARED BEFORE ITS VALUE, including the two password boxes: this page
        # arrives with the live session's user already in some of them, and a typed value appended
        # to that produced `vmuservmuser` on an earlier leg. Five clears, as the walk spells out.
        await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type(password)
        await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type(password)
        # = AND THE ROOT PASSWORD'S OWN TWO BOXES, WHICH THIS FILE NEVER FILLED =============
        #
        # MEASURED against this leg's own .walk, which spells out five clears and this file had
        # four: after the two user-password boxes the walk goes on to
        #
        #     "the root password - first field - click the field"   input 700 703
        #     "the root password - second field - click the field"  input 993 703
        #
        # and types the same password into each. The Python version stopped at the user's pair,
        # so the administrator account was left empty - the same shape as mx, whose installer then
        # refused with `You did not provide a passphrase for admin1` and sat on that dialog.
        await walk.type_into(vm, ROOT_PASSWORD, password)
        await walk.type_into(vm, ROOT_PASSWORD_REPEAT, password)
        await asyncio.sleep(2 * SETTLE_SCALE)
        await vm.click(*NEXT)

        log_step("7 - summary: `Install`, then the confirmation's own `Install Now`")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await walk.wait_for_page(step, vm, "summary", lambda f: diff_from(f, "summary"), work)
        await vm.click(*SUMMARY_INSTALL)
        # THE CONFIRMATION IS A MODAL AND ITS BUTTON IS NOT THE PAGE'S. MEASURED: the disk stays at
        # 0 MiB until `Install Now` is pressed.
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await walk.wait_for_page(step, vm, "confirm", lambda f: diff_from(f, "confirm"), work)
        await vm.click(*INSTALL_NOW)

        log_step("8 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches All done") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(20)
                # KEEP THE DISPLAY AWAKE, always before the shot that reads it. A blanked screen
                # draws nothing and a picture of nothing cannot match a page - MEASURED on this
                # leg's own pod, where the frame after an install was a LOCK SCREEN with a clock.
                await vm.move(700, 400)
                await vm.move(1200, 520)
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: ALL DONE (%.4f)" % (rounds * 20 / 60.0, score))
                # A FRAME THAT LOOKS FINISHED ON AN UNWRITTEN DISK IS NOT A FINISHED INSTALL.
                # MEASURED on runs 46347168775 and 46347207905: both reported
                # `INSTALLATION COMPLETE (0.0000)` at TWO AND SEVEN MINUTES, and the publish
                # step then refused the disk - `allocates 0 MiB, below the 512 MiB floor` -
                # because nothing had been written yet. The picture still decides; this only
                # asks whether the install can be over, and uses the same floor the publish
                # step enforces, so a leg that passes here cannot fail there.
                written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                if written < 512:
                    step.note("the frame looks finished but the disk has only %d MiB written"
                              % written)
                    await step.sleep(15)
                    continue
                # = AND A MATCHING PICTURE ON A WRITTEN DISK IS THE END =====================
                #
                # THERE WAS A `break` HERE THAT COULD NEVER RUN: it sat after a `continue`, so a
                # finished install - picture matched, disk written - fell through to the line
                # below, logged "not done yet", and polled until its budget expired. MEASURED on
                # popos run 46364897023, the same shape: `DONE (0.0001)` nine times and never an
                # exit. The wait ends HERE, where both conditions are known to hold.
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: the install is over (%.4f) and the disk has %d MiB" 
                              % (rounds * 20 / 60.0, score, written))
                    break
                step.note("minute %.1f: not done yet (%.4f)" % (rounds * 20 / 60.0, score))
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


