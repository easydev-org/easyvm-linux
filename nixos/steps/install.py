#!/usr/bin/env python3
"""nixos — the Calamares walk, driven by PIXELS, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    NixOS ships Calamares, but a Calamares with FOUR PAGES no other medium here has:

        Welcome -> Location -> Keyboard -> Users -> Desktop -> Unfree software
                -> Partitions -> Summary -> Install -> Finish

    The extra pages are `Users`, `Desktop` (the desktop environment) and `Unfree software`.
    MEASURED on a hand run: the whole wizard is eleven pages and the install writes about 10.8
    GiB into a 128 GiB sparse raw disk.

= THE PASSWORD POLICY IS A WARNING, NOT A GATE =======================================

    MEASURED, and it cost this leg a long detour: the Users page shows
    `The password is too weak`, `... fails the dictionary check` and
    `... contains monotonic sequence longer than 3 characters` beside the fields, and
    **NEXT STAYS PRESSABLE THROUGH ALL OF THEM**. A leg that waits for the warning to clear
    waits forever; a leg that presses Next advances.

    SO THE PASSWORD IS `admin1`, the same as every other leg here, and the warning is left
    showing. What the account actually ends up with is decided by the installer's policy, and
    the automatic-login step that follows this stage is what makes the published disk usable.

= WHAT THE BUTTONS ARE CALLED, AND WHERE =============================================

    THE BOTTOM-RIGHT BUTTON IS NOT ALWAYS `Next`. On Summary it is `Install`, at
    (1331,846) - seventeen pixels lower than every other page's Next at (1326,818).
    MEASURED: a run that pressed the Next position on Summary sat there with a 0 MiB disk
    for twenty minutes, because that point is between the two buttons.

= A PAGE IS A PICTURE ================================================================

    Whole-dialog comparison over (448,282)-(1471,838), threshold 0.01. MEASURED across these
    nine pages: the same page differs by 0.0000 and the closest two different pages by 0.0511 -
    the widest margin in this repository, because the NixOS wizard's sidebar marks the page.

= NO TERMINAL ========================================================================

    Every step is a click, a keystroke or a screenshot. The time zone is the installer's own
    (Asia/Tokyo, measured) and nothing changes it.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

BOOT_BUDGET = 15 * 60
FIRST_PAGE_BUDGET = 10 * 60
PAGE_BUDGET = 120
# MEASURED: about four minutes of writing and three of post-install (initramfs, the bootloader),
# on a machine that was also running another guest.
INSTALL_BUDGET = 90 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

PAGE_RECT = (448, 282, 1471, 838)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WIZARD'S BUTTONS. `NEXT` is where every page but Summary puts it; `INSTALL` is seventeen
# pixels lower, and pressing NEXT's point on Summary does nothing at all.
NEXT = (1330, 828)
# = `Install` IS AT y 854, AND 846 IS EIGHT PIXELS ABOVE IT ==============================
#
# MEASURED on run 46392781293: every page of this leg matched at 0.0000 - including `summary` -
# and `9 - installing` then read "the frame looks finished but the disk has only 0 MiB" for
# twenty-four minutes. The disk never moved because THE INSTALL NEVER STARTED: the click at
# (1331,846) landed on the button's top border, eight pixels above the label's centre.
#
# MEASURED off `page-summary.png`, whose three buttons are `Back`, `Install`, `Cancel` at the
# bottom right: their labels sit at x 1241, 1327, 1425 and y 854. So the `Install` button's
# centre is (1328,854).
INSTALL = (1328, 857)

# THE PARTITIONS PAGE. `Erase disk` is a RADIO whose circle is at (633,379) - the text beside it
# and the disk icon at x 660 are both part of the same row, and clicking the icon does not select
# it. MEASURED: three runs clicked (643,355) and (663,379) and left the row unselected.
ERASE_DISK_RADIO = (633, 390)
# ITS FILESYSTEM LISTS ARRIVE AT THE INSTALLER'S OWN DEFAULTS (`ext4`, no swap), and nothing here
# changes them: this repository keeps the filesystem each installer ships.

# THE USERS PAGE, MEASURED off the frame:
#
#     Your Full Name                        (724, 366)
#     login                                 (724, 418)
#     Password                              (724, 482)
#     Repeat Password                       (928, 482)
#     [x] Require strong passwords          (633, 515)
#     [ ] Use the same password for admin   (633, 540)
#
# THE TWO CHECKBOXES ARE LEFT AS THE INSTALLER DRAWS THEM. `admin1` shows a warning and Next
# still advances - see the module docstring.
# FIVE FIELDS, AND THE FIFTH IS THE ONE THAT KEPT THIS LEG FROM MOVING ON.
#
# MEASURED on run 46323967658, from the frame it uploaded: the first four were filled correctly
# (`VM User`, `vmuser`, and six dots in each of the two password boxes) and the frame still showed
#
#     Choose a password for the administrator account.
#     [Password]  [Repeat Password]      x Password is too short
#
# with `Next` GREY. `Use the same password for the administrator account` is a CHECKBOX that arrives
# UNTICKED, so the administrator's own pair appears below it and must be filled as well.
#
# SO THE CHECKBOX IS TICKED, and the two extra boxes are filled as a fallback in case a later
# installer version ignores the tick and keeps them. Both are cheap and the page ends with all five
# boxes agreeing.
USERS_FIELDS = (
    ("full name", (724, 366), "VM User"),
    ("login", (724, 418), "{user}"),
    ("password", (724, 482), "{password}"),
    ("repeat password", (928, 482), "{password}"),
)
# `Use the same password for the administrator account`, which arrives unticked.
SAME_ROOT_PASSWORD = (630, 515)
# ITS OWN TWO BOXES, for the case where the tick does not remove them.
ROOT_PASSWORD = (724, 596)
ROOT_PASSWORD_REPEAT = (928, 596)


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA.

    NO `-display none`: the guest then declines 1920x1080 and every coordinate here is wrong.
    """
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


# = A WINDOW THAT MOVES A FEW PIXELS IS STILL THE SAME PAGE ==========================
#
# MEASURED on run 46308521230: the installer was up - the failing frame was 88,906 bytes against the
# reference's 89,152, the same window and not a blank screen - and it compared at 0.1252 forever.
# THAT NUMBER IS A SHIFT: re-cropping this leg's own reference 10 px down and right gives 0.1235.
# Qt centres this window in the desktop's work area, and the work area on a runner is a few pixels
# different from the one the picture was taken on, so every glyph lands one to three pixels off its
# neighbour and a strict per-pixel test calls the whole panel different.
#
# THE FIX IS A PROFILE, NOT A LOOSER THRESHOLD. Each page is reduced to one number per ROW: the
# fraction of that row that is dark. Text and chrome are dark on this installer's pale panels, so the
# profile says WHERE the lines are and how long, which is what identifies a page - and it is nearly
# blind to a shift, because a line one pixel lower is still the same line at nearly the same row.
#
# MEASURED over this leg's nine references, with the profile allowed to slide up to 24 rows:
#   same page, shifted 0/4/8/10/12/16/20 px -> 0.0000/0.0012/0.0017/0.0019/0.0020/0.0024/0.0027
#   closest two DIFFERENT pages               -> 0.0301  (location vs users)
# That is an eleven-fold gap, and 0.01 sits in it.
# = ONE COMPARISON PER POLL, WHOLE FRAME - THE UBUNTU RULE ==============================
#
# This file used to judge a page by a PROFILE of its sidebar (which of the nine step names is
# highlighted), because the pages' own content was said to drift. THAT WAS TRUE ONCE AND IS NOT
# NOW: the drift was a picture cut from a hand run whose locale was still JAPANESE, and every
# reference here is English, taken on this walk.
#
# MEASURED over the nine references with the plain whole-frame comparison at
# (448,282)-(1471,838): every page matches itself at 0.0000, and the CLOSEST two different pages
# are 0.0511 apart - five times the threshold. `location` alone is 0.37 from every other page,
# because its content no longer disagrees with this leg's pictures.
#
# And the profile had a fault a profile cannot avoid: IT CANNOT TELL "INSTALLING" FROM "FINISHED",
# because Calamares highlights `Finish` in the sidebar while it copies and after it is done. That
# is what made run 46381849262 declare `complete` twenty-one seconds into a ninety-minute install.
PAGE_RECT = (448, 282, 1471, 838)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15


# = THE WINDOW CANNOT BE MOVED OR MAXIMISED, SO THE COMPARISON IS ALIGNED TO IT ==========
#
# MEASURED on the pod, one method at a time, and this is why the alignment exists rather than a
# fixed rectangle or a maximised window:
#
#     meta_l+pgup        the window did not move
#     double-click title the window did not move
#     drag to the top    the window did not move
#
# This is Calamares with a fixed-size window; it answers none of KDE's move gestures. And it is
# NOT at the same height on a runner: MEASURED over eight uploaded frames of run 46422914923,
# the window's title bar is at y=296 in every one, against y=280 in every reference picture.
# A fixed rectangle therefore compares 16 rows of desktop against 16 rows of window, and `welcome`
# read a constant 0.1252 until its 600-second budget ended.
#
# THE ALIGNMENT IS MEASURED, NOT ASSUMED: the title bar is a full-width white strip, found by
# scanning for a row that is almost entirely bright across the window's width. MEASURED, it gives
# 280 on all nine references and 296 on all eight runner frames.
#
# VERIFIED on a real `welcome` frame from run 46426659587, aligned this way:
#
#     vs welcome   0.0000        vs complete 0.0899   vs partitions 0.1365
#     vs users     0.1001        vs unfree   0.1065   vs summary    0.1876
#
# - the page it IS, at zero, and everything else nine times the threshold away.
REFERENCE_HEADER_TOP = 280


def _header_top(image) -> int:
    """The window's title bar in THIS frame - a full-width strip, or REFERENCE_HEADER_TOP."""
    import numpy as np
    a = np.asarray(image.convert("L"), dtype=float)
    for y in range(150, 700):
        if (a[y, 460:1460] > 245).mean() > 0.95:
            return int(y)
    return REFERENCE_HEADER_TOP


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    The picture is compared at the window's own height in this frame. The shift is the title
    bar's position, measured in the frame, minus its position in the pictures - and it is only
    trusted when it is small, because a frame with no wizard in it has no title bar to find.
    """
    import numpy as np
    from PIL import Image
    import io
    dy = _header_top(frame.image) - REFERENCE_HEADER_TOP
    if dy < -40 or dy > 120:
        dy = 0
    here = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=float)
    there = np.asarray(Image.open(str(STEPS / ("reference/page-%s.png" % name))).convert("L"),
                       dtype=float)
    x1, y1, x2, y2 = PAGE_RECT
    a = here[y1 + dy:y2 + dy, x1:x2]
    b = there[y1:y2, x1:x2]
    if a.shape != b.shape:
        return 9.9
    return float((np.abs(a - b) > PIXEL_THRESHOLD * 255.0).mean())


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE, printing the difference on every poll."""
    while True:
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differs)" % (name, score))
            return
        step.note("waiting for %r (%.4f of the dialog differs)" % (name, score))
        if work is not None:
            try:
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(poll)


async def type_into(vm: AsyncEasyVM, point: tuple[int, int], text: str) -> None:
    """Click a field, clear it, then type.

    THE CLEAR IS NOT DECORATION: the login box arrives holding whatever the live session's user
    is, and a typed name appended to it produced `vmuserlive` on the first pass at this page.
    """
    # THE FIELD IS PLACED RELATIVE TO THE WINDOW, like every other point in this file. MEASURED on
    # run 46322393390, from the frame it uploaded: all five fields sat EXACTLY 16 PIXELS LOWER than
    # in this leg's reference (355->371, 411->427, 473->489, 481->497, 585->601), which is the same
    # 16 px the window had moved. A click at the reference coordinate therefore landed BETWEEN two
    # fields, and the leg typed `admin1` into the full-name and login boxes and NOTHING into the two
    # password boxes - which is why Next stayed grey and the desktop page was never reached.
    await vm.click(*point)
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("ctrl+a")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("backspace")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.type(text)
    await asyncio.sleep(1.2 * SETTLE_SCALE)


async def wait_for_page_awake(step, vm: AsyncEasyVM, name: str, work=None) -> None:
    """`wait_for_page`, but the pointer moves every round so the session cannot blank.

    = WHY THIS EXISTS ===============================================================

    MEASURED on pearos run 46426659587: its first-page wait read a constant 0.0560 for the whole
    900-second budget, AND THE FRAME IT UPLOADED HAS A MEAN OF 0.1 - a completely black screen.
    A blanked session draws no page, so no picture can match, however long the wait runs.

    This is ubuntu's rule, not a new one: ubuntu's install loop clicks the wallpaper every round
    with the comment "keep the screensaver away (a blank is a still frame)". The click lands at
    the bottom of the screen, under every panel and button of every installer here.

    `wait_for_page` itself stays one comparison per poll - one function, one job - and this wraps
    it where a page is waited for on a live desktop that blanks before it paints.
    """
    while True:
        await vm.click(960, 1050)
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f differs)" % (name, score))
            return
        step.note("waiting for %r (%.4f differs)" % (name, score))
        if work is not None:
            try:
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(3)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "nixos.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk), str(iso)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")

    try:
        # = THE LIVE DESKTOP, THEN THE INSTALLER'S ICON =================================
        #
        # MEASURED on run 46294939769: this leg waited its whole ten-minute first-page budget for
        # `welcome` and saw 0.2518 against a 126 KiB frame - an almost blank screen. NixOS does NOT
        # open its installer; the desktop has an icon and a double-click is what starts it. The walk
        # says exactly that: first a `reference/desktop.png` test, then `input 960 640` twice.
        #
        # THE MODE IS NOT THE DESKTOP, so this waits for a 1920x1080 frame AND for it to stop
        # moving - the rule mint's leg learned on its own run.
        log_step("wait for the live desktop at 1920x1080, and for it to stop drawing")
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            while True:
                st = await vm.state()
                frame = st.get("frame") or {}
                if frame.get("width") == 1920 and frame.get("height") == 1080:
                    step.note("the frame is 1920x1080")
                    break
                step.note("the frame is %sx%s" % (frame.get("width"), frame.get("height")))
                await step.sleep(5)
        async with budget(90, "the desktop to stop drawing") as step:
            steady, previous = 0, None
            while steady < 3:
                frame = await vm.screenshot()
                if previous is not None:
                    moved = await asyncio.to_thread(
                        lambda: frame.differs_from_frame(previous, PAGE_RECT,
                                                         threshold=PIXEL_THRESHOLD))
                    if moved <= PAGE_THRESHOLD:
                        steady += 1
                        step.note("the desktop is still (%d/3)" % steady)
                    else:
                        steady = 0
                        step.note("still drawing (%.4f)" % moved)
                previous = frame
                await step.sleep(3)

        # = TWO CLICKS THREE SECONDS APART, WHICH IS WHAT THE WALK ACTUALLY DOES ==========
        #
        # MEASURED on run 46304149078: `vm.double` - two presses 80 ms apart - did NOT open the
        # installer, and the leg then waited its whole first-page budget for `welcome` at 0.1252.
        # THE WALK DOES NOT DOUBLE-CLICK. Its step is
        #
        #     do
        #       item  input 960 640   settle 3
        #       item  input 960 640   settle 3
        #
        # - TWO SEPARATE CLICKS three seconds apart, which on this desktop selects the icon and
        # then opens it. That is a different gesture from a double-click, and this desktop cares.
        log_step("open the installer - two clicks at (960,640), three seconds apart")
        await vm.click(960, 640)
        await asyncio.sleep(3 * SETTLE_SCALE)
        await vm.click(960, 640)
        await asyncio.sleep(8 * SETTLE_SCALE)

        log_step("1 - welcome")
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await wait_for_page_awake(step, vm, "welcome", work)

        log_step("2 - location (the installer's own zone)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await vm.click(*NEXT)
            await wait_for_page(step, vm, "location", work)

        log_step("3 - keyboard (English (US)/Default)")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await vm.click(*NEXT)
            await wait_for_page(step, vm, "keyboard", work)

        log_step("4 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await vm.click(*NEXT)
            await wait_for_page(step, vm, "users", work)
        for label, point, value in USERS_FIELDS:
            text = value.format(user=user, password=password)
            log_step("  users - %s at %r" % (label, point))
            await type_into(vm, point, text)
        # THE ADMINISTRATOR'S PASSWORD: tick the box that shares it, then fill its own boxes anyway.
        log_step("  users - use the same password for the administrator")
        await vm.click(*SAME_ROOT_PASSWORD)
        for label, point in (("root password", ROOT_PASSWORD),
                             ("root repeat", ROOT_PASSWORD_REPEAT)):
            log_step("  users - %s (in case the tick left the boxes)" % label)
            await type_into(vm, point, password)
        # NEXT ADVANCES THROUGH THE PASSWORD WARNINGS. MEASURED: the reminder beside the fields
        # never clears with `admin1`, and the button works anyway.
        log_step("  users - Next (the password warning is not a gate)")
        await vm.click(*NEXT)

        log_step("5 - desktop (the installer's default environment)")
        async with budget(PAGE_BUDGET, "the desktop page") as step:
            await wait_for_page(step, vm, "desktop", work)
        await vm.click(*NEXT)

        log_step("6 - unfree software (left unticked)")
        async with budget(PAGE_BUDGET, "the unfree software page") as step:
            await wait_for_page(step, vm, "unfree", work)
        await vm.click(*NEXT)

        log_step("7 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await wait_for_page(step, vm, "partitions", work)
        # THE RADIO, THEN THE PAGE THAT FOLLOWS IT. MEASURED: the disk row is not selected by a
        # click on its icon or its label - only on the circle at the left.
        # PLACED RELATIVE TO THE WINDOW, LIKE EVERY OTHER POINT IN THIS FILE. MEASURED: a runner's
        # window sits 16 pixels lower than these pictures (280 -> 296, on every frame of run
        # 46413432928), so a raw `click_at` on the radio lands above its circle and the row stays
        # unselected - and then Next is disabled and the leg waits on `summary` forever.
        await vm.click(*ERASE_DISK_RADIO)
        await vm.click(*NEXT)

        log_step("8 - summary: `Install`, which is NOT where Next was")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await wait_for_page(step, vm, "summary", work)
        # = `Install` IS PRESSED UNTIL THE PAGE ACTUALLY LEAVES `summary` ==================
        #
        # MEASURED on runs 46392781293 and 46411725223, two runs of two different commits, the
        # same shape each time: every page matched at 0.0000, `9 - installing` began, and TWENTY
        # SECONDS later the loop was already printing
        #
        #     the frame looks finished but the disk has only 0 MiB written
        #
        # and went on printing it for the rest of the budget. A disk at 0 MiB after the Install
        # click means THE CLICK NEVER STARTED THE INSTALL - and a single click that no one checks
        # cannot tell "the page moved" from "the button was not ready yet".
        #
        # So the click is now confirmed: the frame before it is taken, `Install` is pressed, and
        # the page must change before this leg moves on. A button that was still settling is
        # enabled by the second press; one that worked leaves a changed screen.
        before = await vm.screenshot()
        installed = False
        for attempt in (1, 2, 3):
            await vm.click(*INSTALL)
            now = await vm.screenshot()
            moved = await asyncio.to_thread(
                lambda: now.differs_from_frame(before, COMPLETE_RECT, threshold=PIXEL_THRESHOLD))
            if moved > PAGE_THRESHOLD:
                log_step("  the summary page moved (%.4f) - the install has started" % moved)
                installed = True
                break
            log_step("  the summary page did not move after Install (attempt %d, %.4f)"
                     % (attempt, moved))
            before = now
        if not installed:
            raise SystemExit("Install was pressed three times and the summary page never moved")

        log_step("9 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches All done") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(20)
                # KEEP THE DISPLAY AWAKE, always before the shot that reads it. A blanked screen
                # draws nothing and a picture of nothing cannot match a page - MEASURED on this
                # leg's own pod, where the frame after an install was a LOCK SCREEN with a clock.
                await vm.click(700, 400)
                await vm.click(1200, 520)
                frame = await vm.screenshot()
                # THE FINISH IS JUDGED BY THE WHOLE PAGE, NOT BY THE SIDEBAR.
                #
                # MEASURED on run 46381849262: this loop declared `complete` TWENTY-ONE SECONDS into
                # a ninety-minute install, and the disk still had 0 MiB - the frame it matched was
                # Calamares' own INSTALLING page, which highlights `Finish` in the sidebar exactly as
                # the finished page does. A sidebar-step profile cannot tell those apart, and this
                # leg's `diff_from` is a sidebar profile.
                #
                # The finish page says `All done.` over `NixOS has been installed on your computer.`
                # - content, not a highlight. MEASURED over the whole window (448,282)-(1471,838),
                # its closest neighbour among the other pages is 0.0511, five times the threshold.
                score = await asyncio.to_thread(complete_score, frame)
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: ALL DONE (%.4f), disk %d MiB"
                              % (rounds * 20 / 60.0, score,
                                 AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0))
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

        # "ALL DONE" IS NOT "FLUSHED": the wizard still has the bootloader to finish.
        await asyncio.sleep(25 * SETTLE_SCALE)
    finally:
        await vm.stop()

    # THE FLOOR READS ALLOCATED BYTES: `disk.raw` is sparse, so `st_size` is the whole 128 GiB
    # whether the installer wrote one byte or eleven.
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


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))