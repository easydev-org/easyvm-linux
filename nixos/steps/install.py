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

# THE RULES EVERY LEG SHARES LIVE IN lib/walk.py - one copy, imported here.
import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402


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
NEXT = (1330, 844)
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
INSTALL = (1328, 873)

# THE PARTITIONS PAGE. `Erase disk` is a RADIO whose circle is at (633,379) - the text beside it
# and the disk icon at x 660 are both part of the same row, and clicking the icon does not select
# it. MEASURED: three runs clicked (643,355) and (663,379) and left the row unselected.
ERASE_DISK_RADIO = (633, 406)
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
# = EVERY POINT BELOW IS IN THE RUNNER'S FRAME, NOT THE PICTURE'S ==========================
#
# MEASURED on run 46471136480, whose uploaded frame is the users page with an EMPTY password box,
# "Password is too short" beside it, and `Next` grey:
#
#     the password boxes are at y 489..508 in that frame - centre 498
#     this file pressed (724,482) - SIXTEEN PIXELS ABOVE THEM
#
# The 16 is `WINDOW_OFFSET`: this window sits 16 rows lower on a runner than in the pictures, and
# `diff_from` adds it. The CLICKS did not, so they were aimed at where the picture puts each
# control rather than where the runner does - and the password box took nothing.
USERS_FIELDS = (
    ("full name", (724, 382), "VM User"),
    ("login", (724, 434), "{user}"),
    ("password", (724, 498), "{password}"),
    ("repeat password", (928, 498), "{password}"),
)
# `Use the same password for the administrator account`, which arrives unticked.
SAME_ROOT_PASSWORD = (630, 531)
# ITS OWN TWO BOXES, for the case where the tick does not remove them.
ROOT_PASSWORD = (724, 612)
ROOT_PASSWORD_REPEAT = (928, 612)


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
# = THE WINDOW SITS 16 PIXELS LOWER ON A RUNNER THAN IN THESE PICTURES ========================
#
# MEASURED ON THREE SEPARATE RUNS, and the number is the same every time - this is a CONSTANT
# OFFSET, not a window that wanders:
#
#     8 frames from run 46422914923      title bar at y=296
#     1 frame  from run 46426659587      title bar at y=296
#     the reference pictures             title bar at y=280
#
# And the FRAMES THEMSELVES ARE THE SAME PICTURE, shifted: row 296 of a runner frame has the
# same brightness as row 280 of the reference (0.52 lit against 0.52), and row 280 of the runner
# is bare desktop (0.00).
#
# SO THIS IS A FIXED NUMBER, NOT A MEASUREMENT TAKEN PER FRAME. An earlier version found the
# title bar in each frame and compared at that height, and it was worse: a frame that holds no
# wizard has no title bar to find, and the fallback silently compared the wrong rows.
#
# WHERE THE 16 PIXELS COME FROM: this window cannot be moved or maximised - MEASURED on the pod,
# `meta_l+pgup`, a double-click on its title and a drag to the top edge all leave it exactly
# where it is - so its position is whatever the session's work area gives it, and the pod's and
# the runner's differ by this much.
WINDOW_OFFSET = 16

# = THE LOCATION PAGE IS COMPARED WITHOUT ITS MAP, LIKE CACHYOS AND MANJARO ==================
#
# MEASURED on run 46459322969: `welcome` matched at 0.0000 - so the 16-row offset above is right
# - and then `location` sat at 0.0177 for its whole budget.
#
# THE PICTURE IS WHY: this leg's `page-location.png` shows `Region: Asia  Zone: Tokyo` with the
# map marking Japan, AND ITS SECOND LINE READS `日本語 (日本)` - the locale is JAPANESE in the
# picture. A runner offers English, so the map highlight AND that line differ every time.
#
# (The picture also breaks this repository's rule that every reference is an English page, and
# the honest fix is to re-cut it. Until there is a live machine to take it on, the line is
# excluded rather than the leg being red for a picture that cannot be right.)
#
# AND THE TWO LINES ARE NOT THE SAME LINE. MEASURED on run 46459322969 with the first rectangle
# in place, `location` still read 0.0173 for its whole budget. The picture says why:
#
#     The system language will be set to American English (United States).     <- English
#     The numbers and dates locale will be set to 日本語（日本）.                  <- JAPANESE
#
# The SECOND line is the one that cannot match: its picture is Japanese and every runner shows
# English for it. So only the FIRST line is compared.
#
# MEASURED over (660,745)-(1180,775) - that first line, without the Change buttons beside it -
# location is 0.0933 from its nearest neighbour, nine times the threshold.
LOCATION_RECT = (660, 745, 1180, 775)

# = AND THE SUMMARY PAGE CARRIES THE SAME TWO LINES =========================================
#
# MEASURED on run 46475856284: `summary` aligned at its best offset but read 0.0340, over three
# times the threshold. The frame and the picture are the same page - and the DIFFERENT LINES are
# the ones Location also has:
#
#     Set timezone to Asia/Tokyo.                              <- picture; a runner picks it from
#                                                                 its IP
#     The numbers and dates locale will be set to 日本語（日本）. <- picture; a runner shows English
#
# So this page is compared over its KEYBOARD section instead - (660,450)-(1470,545), two lines
# that say the model and layout and are the same on every machine.
#
# MEASURED over it, summary is 0.0000 and its nearest neighbour is 0.0329 - three times the
# threshold.
SUMMARY_RECT = (660, 450, 1470, 545)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    The picture is compared 16 rows lower, because that is where the window is on a runner. See
    WINDOW_OFFSET above: the offset is the SAME on every run measured, which is what makes a
    constant the right answer here.
    """
    import numpy as np
    from PIL import Image
    import io
    here = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=float)
    there = np.asarray(Image.open(str(STEPS / ("reference/page-%s.png" % name))).convert("L"),
                       dtype=float)
    # = THE OFFSET IS SEARCHED, BECAUSE IT IS NOT THE SAME ON EVERY PAGE ===============
    #
    # MEASURED on run 46475856284, from one summary frame against this leg's own pictures:
    #
    #     summary     best dy = 12   at 0.0340
    #     welcome     best dy = 16   (on ITS own frame)
    #     partitions  best dy = 16   (on ITS own frame)
    #
    # A SINGLE CONSTANT CANNOT BE RIGHT FOR ALL OF THEM. It was 16, measured from the title bar
    # of a welcome frame; on the summary frame the content aligns at 12. That is Calamares
    # sizing its window from its own content, so the panels are not all the same height.
    #
    # So the offset is measured per frame and per page: the search runs WINDOW_OFFSET +/- 6 rows
    # and takes the closest. THE THRESHOLD IS UNCHANGED - a page that really is different stays
    # different at every offset, which is why this cannot turn a wrong page into a right one:
    # MEASURED on the same frame, summary aligns at 0.0340 while every other page stays 0.13 or
    # worse at its own best offset.
    if name == "location":
        x1, y1, x2, y2 = LOCATION_RECT
    elif name == "summary":
        x1, y1, x2, y2 = SUMMARY_RECT
    else:
        x1, y1, x2, y2 = PAGE_RECT
    b = there[y1:y2, x1:x2]
    best = 9.9
    for dy in range(WINDOW_OFFSET - 6, WINDOW_OFFSET + 7):
        a = here[y1 + dy:y2 + dy, x1:x2]
        if a.shape != b.shape:
            continue
        moved = float((np.abs(a - b) > PIXEL_THRESHOLD * 255.0).mean())
        if moved < best:
            best = moved
    return best






async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "nixos.iso"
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
            await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), work)

        log_step("2 - location (the installer's own zone)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "location", lambda f: diff_from(f, "location"), work)

        log_step("3 - keyboard (English (US)/Default)")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "keyboard", lambda f: diff_from(f, "keyboard"), work)

        log_step("4 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "users", lambda f: diff_from(f, "users"), work)
        for label, point, value in USERS_FIELDS:
            text = value.format(user=user, password=password)
            log_step("  users - %s at %r" % (label, point))
            await walk.type_into(vm, point, text)
        # THE ADMINISTRATOR'S PASSWORD: tick the box that shares it, then fill its own boxes anyway.
        log_step("  users - use the same password for the administrator")
        await vm.click(*SAME_ROOT_PASSWORD)
        for label, point in (("root password", ROOT_PASSWORD),
                             ("root repeat", ROOT_PASSWORD_REPEAT)):
            log_step("  users - %s (in case the tick left the boxes)" % label)
            await walk.type_into(vm, point, password)
        # NEXT ADVANCES THROUGH THE PASSWORD WARNINGS. MEASURED: the reminder beside the fields
        # never clears with `admin1`, and the button works anyway.
        log_step("  users - Next (the password warning is not a gate)")
        await vm.click(*NEXT)

        log_step("5 - desktop (the installer's default environment)")
        async with budget(PAGE_BUDGET, "the desktop page") as step:
            await walk.wait_for_page(step, vm, "desktop", lambda f: diff_from(f, "desktop"), work)
        await vm.click(*NEXT)

        log_step("6 - unfree software (left unticked)")
        async with budget(PAGE_BUDGET, "the unfree software page") as step:
            await walk.wait_for_page(step, vm, "unfree", lambda f: diff_from(f, "unfree"), work)
        await vm.click(*NEXT)

        log_step("7 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await walk.wait_for_page(step, vm, "partitions", lambda f: diff_from(f, "partitions"), work)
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
            await walk.wait_for_page(step, vm, "summary", lambda f: diff_from(f, "summary"), work)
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
                lambda: now.differs_from_frame(before, PAGE_RECT, threshold=PIXEL_THRESHOLD))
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
                await vm.move(700, 400)
                await vm.move(1200, 520)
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
                # = THE FINISH IS THIS PAGE'S OWN PICTURE, COMPARED LIKE EVERY OTHER PAGE =====
                #
                # THIS CALLED `complete_score`, AND THAT NAME NO LONGER EXISTS. It went with the
                # sidebar profile in rev 088bdee ("absolute coordinates, plain vm.click, and no
                # window-offset arithmetic"), which rewrote this file's comparison to the same
                # one-picture rule the other legs use - and the call site was left behind. MEASURED
                # on run 46487374454: every page matched at 0.0000, `Install` was pressed, and the
                # leg died with `NameError: name 'complete_score' is not defined` at the very
                # place the install would have started. The same fault was at the Install click
                # (`COMPLETE_RECT`, also deleted) and is PAGE_RECT now.
                #
                # `diff_from` is the same whole-frame comparison over (448,282)-(1471,838) that
                # `complete_score` was, with the offset searched - so the page that used to be
                # judged by its own picture still is, by the one rule the rest of this file uses.
                score = await asyncio.to_thread(diff_from, frame, "complete")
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


