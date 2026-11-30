#!/usr/bin/env python3
"""manjaro — the Calamares walk, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    Manjaro arrives on a live Plasma desktop with a `Welcome to Manjaro!` window whose
    `Launch installer` button starts Calamares. The wizard has NINE pages:

        Welcome -> Location -> Keyboard -> Partitions -> Users -> Office Suite
                -> Summary -> (confirm) -> Install -> Finish

    `Office Suite` is Manjaro's own page: a list of `No Office Suite`, LibreOffice and FreeOffice.
    MEASURED: it arrives with `No Office Suite` FIRST in the list but NOT selected, so the pill is
    grey until the row is clicked. That is the same lesson as the partition radio: a list's first
    row being highlighted is not the same as it being chosen.

= THIS MEDIUM IS ALREADY IN ENGLISH ==================================================

    MEASURED, and it is the exception here: the Welcome page arrives with `American English` in
    its combo, and the Location page's two lines both read `American English (United States)`.
    NO LANGUAGE WORK IS NEEDED - unlike endeavour and cachyos, whose medium boots in Japanese and
    whose locale has to be set by hand.

= THE USERS PAGE HAS SIX FIELDS, AND TWO CHECKBOXES ==================================

    Your Full Name / Login / Computer Name / Password + Repeat, then
    `[ ] Log in automatically without asking for the password.`
    `[ ] Use the same password for the administrator account.`
    and a SECOND pair of password boxes for the administrator.

    MEASURED: ticking `Use the same password` removes the administrator's boxes from the form, so
    the two ticks are what make a three-field fill enough. The fields are reached by Tab from the
    first one - the page re-lays itself out as they fill, and a click aimed at a later box lands
    on an earlier one.

= A PAGE IS A PICTURE, AND THE MARGIN HERE IS THE WIDEST IN THIS REPOSITORY ===========

    Over (440,180)-(1345,780): the same page differs by 0.0000 and the CLOSEST two different pages
    by 0.0580 - nearly six times the 0.01 threshold.

= THE FINISH IS THE DISK, NOT A PAGE =================================================

    MEASURED on the local pod: Manjaro's own `Finish` page puts the display to sleep within a
    couple of minutes, and the frame that comes back says `Display output is not active.` - a
    BLACK screen, not the wizard. So the end of this leg is the disk: it stops growing, and the
    published image is what proves the install, which was then booted and checked.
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
INSTALL_BUDGET = 80 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = THE MAXIMISED WIZARD FILLS THE SCREEN, SO THE RECTANGLE IS THE SCREEN ===============
#
# MEASURED: after `meta_l+pgup` the window's light panel spans the whole 1920x1080 - the
# pictures in this directory are of exactly that - so the comparison rectangle is the frame
# itself. It was (440,180)-(1345,780), which is the FLOATING window's panel.
PAGE_RECT = (0, 0, 1920, 1040)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WIZARD'S CONTROLS, MEASURED off its own frames. Next on every page at (1321,801); the
# Summary page's `Install` at (1324,804), three pixels right; and the confirmation's own
# `Install Now` at (1058,544).
# = THE BUTTONS OF THE MAXIMISED WIZARD, MEASURED ON ITS OWN FRAMES =======================
#
# THESE WERE THE FLOATING WINDOW'S COORDINATES. `NEXT = (1321,801)` is where Next sits in a
# 799-pixel-wide window; after `meta_l+pgup` the wizard is 1920 wide and Next is at (1770,1013).
#
# MEASURED on run 46365527285, which is what that costs: the welcome page was reached and
# drawn perfectly at the full-screen geometry - the uploaded frame is that page, 0.0176 from
# this leg's own picture - and then `2 - location` waited 120 seconds for a page that one
# click would have reached. THE CLICK LANDED ON EMPTY CANVAS 450 PIXELS LEFT AND 212 ABOVE
# the button.
NEXT = (1770, 1013)
# THE SUMMARY PAGE'S `Install` SITS IN THE SAME PLACE, and the confirmation's button is
# measured on its own dialog.
SUMMARY_INSTALL = (1770, 1013)
INSTALL_NOW = (1051, 524)
# THE OFFICE SUITE PAGE'S `No Office Suite` ROW, first in its list.
# MEASURED on the maximised wizard: the `No Office Suite` row is at the TOP LEFT of its list.
NO_OFFICE = (250, 47)
# THE USERS PAGE'S FIRST FIELD; everything after it is reached by Tab.
# MEASURED on the maximised wizard: the first field of the users form.
FULL_NAME_FIELD = (295, 80)
# ITS TWO CHECKBOXES: autologin, and use-the-same-password-for-root.
# MEASURED on the maximised wizard: the two checkboxes at the bottom of the users form.
AUTOLOGIN = (203, 322)
SAME_ROOT_PASSWORD = (203, 346)
# THE LIVE DESKTOP'S `Launch installer` BUTTON.
# `Launch installer` IS CLICKED WHILE THE WIZARD IS STILL FLOATING - this is the one point
# in this file that is measured on the FLOATING window, because the button is the thing that
# opens it and `meta_l+pgup` happens afterwards. MEASURED: the pill spans x 850..1086 at
# y 742..770 in Manjaro Hello.
LAUNCH_INSTALLER = (968, 756)


def _wizard_sidebar(frame):
    """(x, height) of Calamares' DARK SIDEBAR when the wizard is in this frame, else None.

    = WHY THIS REPLACED A BRIGHTNESS TEST, WHICH WAS VACUOUS =============================

    MEASURED on run 46367429733, and its own uploaded frame is the proof. That run's log says

        ===   launch attempt 1
            something is drawn over the desktop (0.262 lit)
        ===   the wizard is up
        ===   full-screen the wizard, so nothing behind it is in the picture

    and the frame the leg stopped on is **MANJARO HELLO, FULL-SCREENED** - 0.9502 lit, the
    `Welcome to Manjaro!` page with its six pill rows and `Launch installer` at (647..1273,
    531..570). The wizard was never opened at all.

    THE TEST WAS "brightness > 0.15", AND THE FLOATING HELLO WINDOW *IS* 0.2623. So the
    condition was already true BEFORE the click was sent, on the window the click was aimed
    AT: the loop declared the wizard open, never retried, and `meta_l+pgup` then full-screened
    HELLO. A test that the thing you are looking for and the thing you are looking THROUGH both
    satisfy answers nothing.

    WHAT ACTUALLY DISTINGUISHES THEM IS SHAPE, NOT LIGHT. Calamares draws a DARK SIDEBAR with
    the nine step names down its left edge, and immediatly right of it a bright form panel.
    Manjaro Hello has no such column - it is a light window on a light page.

    MEASURED on ten frames, and this test is right on all ten:

        reference page-welcome/users/office/summary (maximised)  True, sidebar x=0
        the pod's maximised wizard                                 True, x=0
        the pod's FLOATING wizard                                  True, x=448
        a runner's FLOATING wizard (run 46361526978)               True, x=448
        Manjaro Hello, floating                                    False
        Manjaro Hello, full-screen (run 46367429733)               False
        the bare Manjaro desktop                                   False
    """
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    dark = a < 120
    bright = a > 200
    height, width = dark.shape
    best = np.zeros(width, dtype=np.int32)
    end = np.zeros(width, dtype=np.int32)
    run = np.zeros(width, dtype=np.int32)
    for y in range(height):
        run = np.where(dark[y], run + 1, 0)
        longer = run > best
        best = np.where(longer, run, best)
        end = np.where(longer, y, end)
    for x in np.where(best >= 300)[0]:
        if x + 280 >= width:
            continue
        y1 = int(end[x])
        y0 = y1 - int(best[x]) + 1
        # THE PANEL TO ITS RIGHT IS BRIGHT OVER THE SAME ROWS - that is what makes this a sidebar
        # and not, say, a dark wallpaper down the left of a desktop.
        if bright[y0:y1 + 1, x + 240:x + 280].mean() > 0.85:
            return int(x), int(best[x])
    return None


def _bright_fraction(frame) -> float:
    """The fraction of a frame brighter than 200/255 - to tell a drawn screen from black."""
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 200).mean())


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
async def press(vm: AsyncEasyVM, point, settle: float = 0.0) -> None:
    """Click a point measured on the MAXIMISED wizard.

    = NO SHIFT AT ALL, AND THE SHIFT IS WHAT BROKE THIS LEG ==============================

    This used to offset every y by `_window_top(frame) - 190`, on the reasoning that a floating
    window's top edge moves between machines and a coordinate copied from a picture is only
    right on the machine that took it. THAT REASONING BELONGS TO THE FLOATING WINDOW, AND EVERY
    PICTURE IN THIS DIRECTORY IS OF THE MAXIMISED ONE.

    MEASURED on run 46365527285: `_window_top` returns 0 for a maximised wizard (its sidebar
    starts at row 0) but 190 for a floating one - so this function was SUBTRACTING 190 from
    coordinates that were already correct, and `NEXT` (1770,1013) was clicked at (1770,823),
    which is the tab strip. The log then waited 120 seconds for `location` while the frame it
    uploaded was the welcome page, drawn perfectly: the page had never been asked to move.
    Run 46367429733 failed the same way at the same step.

    The wizard is full-screened before any of these points are used, so its geometry is the
    screen's, at x=0 and y=0 on every runner. There is nothing left to shift.
    """
    if settle:
        await asyncio.sleep(settle * SETTLE_SCALE)
    await vm.click(point[0], point[1])


# = TWO PAGES ARE MOSTLY EMPTY, AND THE WHOLE-SCREEN RECTANGLE CANNOT TELL THEM APART =====
#
# MEASURED over (0,0)-(1920,1040), which is right for the other seven pages: `users` against
# `complete` differs by only 0.0114 - barely above the 0.01 threshold - because BOTH pages are
# a blank light panel with a small amount of text at the top or the middle. This is anduinos'
# problem again, and it has the same answer: COMPARE THE PART OF THE PAGE THAT IS THE PAGE.
#
# MEASURED, the closest other page under each of these rectangles:
#
#     users     (180,30)-(760,420)      the whole form           0.0527   (was 0.0114)
#     complete  (700,400)-(1250,500)    `All done.` and its text 0.0194   (was 0.0114)
#
# The other seven keep the screen, where their nearest neighbour is 0.0206 or more.
PAGE_RECTS = {
    "users": (180, 30, 760, 420),
    "complete": (700, 400, 1250, 500),
}


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECTS.get(name, PAGE_RECT), threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE, printing the difference on every poll.

    = A BLACK FRAME IS WOKEN HERE, NOT ONLY WHILE LOOKING FOR THE DESKTOP ================
    #
    # MEASURED on run 46335960842: the desktop was reached at 0.2617 lit - the pointer-wake
    # works - and then, one log line later, every poll for `welcome` read 0.9512. The uploaded
    # frame is 6,519 bytes: COMPLETELY BLACK. THIS LIVE SESSION BLANKS AGAIN within seconds of
    # the last pointer movement, and the installer is slow to draw, so the wait sits on a dark
    # screen printing the same number until its budget ends.
    #
    # The wake has to be part of the WAIT, not only of the desktop step: any page of this wizard
    # can be looked at while the display is off.
    """
    while True:
        frame = await vm.screenshot()
        if frame.width == 1920:
            lit = await asyncio.to_thread(_bright_fraction, frame)
            if lit < 0.02:
                step.note("the screen has blanked (%.4f lit); moving the pointer" % lit)
                await vm.click(700, 400)
                await asyncio.sleep(0.5 * SETTLE_SCALE)
                await vm.click(1100, 500)
                await step.sleep(1)
                continue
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


async def click_at(vm: AsyncEasyVM, point, settle: float = 1.0) -> None:
    await vm.click(*point)
    await asyncio.sleep(settle * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "manjaro.iso"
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
        # = THE LIVE DESKTOP AND ITS WELCOME WINDOW ======================================
        log_step("wait for the live desktop")
        # = TWO THINGS CAN BE IN FRONT OF THIS DESKTOP: THE FIRMWARE MENU, AND BLANKING =====
        #
        # MEASURED from run 46331652012's console.log: the guest reached
        #
        #     Please select boot device:
        #       UEFI QEMU DVD-ROM QM00011
        #       UEFI Misc Device
        #       ...
        #     ENTER to select boot device
        #     ESC to exit
        #
        # and STAYED there - and the `esc` this file used to wake a blank screen IS THAT MENU'S
        # EXIT KEY, so every poll sent it back. MEASURED again on run 46333570237: one Return got
        # past the menu and the desktop started, and then the screen BLANKED before the wizard was
        # up, because this live session blanks quickly.
        #
        # SO THE RETURN IS SENT ONCE (for the menu) AND THEN WAKING IS DONE BY THE POINTER, which
        # cannot activate anything - the cursor lands on the wallpaper. `ret` on a live session
        # presses whatever window has focus's default button, and that is how a wake turns into a
        # click nobody asked for.
        await asyncio.sleep(15 * SETTLE_SCALE)
        await vm.key("ret")
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            while True:
                frame = await vm.screenshot()
                lit = await asyncio.to_thread(_bright_fraction, frame)
                if frame.width == 1920 and lit > 0.06:
                    step.note("the desktop is up (%.4f lit)" % lit)
                    break
                step.note("the screen is dark (%.4f); moving the pointer" % lit)
                await vm.click(700, 400)
                await asyncio.sleep(0.6 * SETTLE_SCALE)
                await vm.click(960, 540)
                await step.sleep(3)

        # = THE LAUNCH IS RETRIED UNTIL THE WIZARD ITSELF IS UP ==========================
        #
        # MEASURED on run 46337661528: the desktop came up at 0.6324 lit - the pointer-wake
        # works - `Launch installer` was clicked at (960,757), and the leg then waited TEN
        # MINUTES on 0.1676. THE UPLOADED FRAME IS THE HELLO WINDOW WITH THE INSTALLER NOT
        # OPEN: the click did not take.
        #
        # It is the same fault as cachyos and endeavour: a click on a window that is still
        # settling is swallowed. The retry asks THE WIZARD'S OWN PICTURE whether it worked,
        # which is the only answer that matters.
        # = THE WIZARD IS OPENED, FULL-SCREENED, AND ONLY THEN COMPARED ==================
        #
        # MEASURED on run 46361526978: THE ORDER THIS FILE USED WAS WRONG. It clicked
        # `Launch installer`, then waited for the `welcome` PICTURE - and that picture is of a
        # MAXIMISED window. The wizard was up and drawn perfectly (the uploaded frame shows
        # `Welcome to the Manjaro Linux 26.1.0 "Bian-May" installer` with all nine steps), but
        # it was a FLOATING window at that moment, so the comparison failed three times and the
        # line that maximises it was never reached. The log said "the installer never opened"
        # about an installer that had opened.
        #
        # SO THE OPENING IS DECIDED BY THE WIZARD'S OWN SHAPE - its dark sidebar - and not by
        # brightness. See `_wizard_sidebar`: MEASURED on run 46367429733, a brightness test was
        # satisfied by MANJARO HELLO ITSELF (0.2623 lit against a 0.15 threshold), so the loop
        # declared the wizard open before the click had done anything, `meta_l+pgup` full-screened
        # HELLO, and the leg then waited two minutes for a `location` page inside a window that
        # had never been opened. The sidebar is present at both of the wizard's sizes and absent
        # from Hello at both of its, measured on ten frames.
        log_step("open the installer from the welcome window")
        opened = False
        for attempt in (1, 2, 3):
            log_step("  launch attempt %d" % attempt)
            await click_at(vm, LAUNCH_INSTALLER, settle=2.0)
            try:
                async with budget(180, "the wizard's window (attempt %d)" % attempt) as step:
                    while True:
                        frame = await vm.screenshot()
                        found = await asyncio.to_thread(_wizard_sidebar, frame)
                        if frame.width == 1920 and found is not None:
                            step.note("the wizard's sidebar is at x=%d, %d tall" % found)
                            break
                        step.note("no Calamares sidebar in this frame (Hello, or the desktop)")
                        await step.sleep(3)
                opened = True
                log_step("  the wizard is up")
                # = AND THE WIZARD IS MAXIMISED, BECAUSE ITS SIZE DECIDES EVERY COORDINATE ====
                #
                # MEASURED on this leg, three runs of one commit, the same page: the window sat
                # at y 191..889 every time and its WIDTH was 799 on one run and 1025 on the next
                # two - and the two wide frames were BYTE-IDENTICAL outside the clock. A FLOATING
                # GTK WINDOW SIZES ITSELF FROM ITS CONTENT, so the same page can come out a
                # different width, and every coordinate measured against one is wrong on the
                # other. That is what "the page does not match its picture" meant here.
                #
                # A MAXIMISED WINDOW IS SIZED BY THE SCREEN. VERIFIED ON THE POD: after
                # `meta_l+up` two screenshots taken seconds apart differ by 0.00000 and the window
                # spans x 0..1919.
                #
                # (MAXIMISING THE **WELCOME** WINDOW WAS TRIED FIRST AND IS WRONG: Manjaro Hello
                # rearranges itself at full width and its `Launch installer` row disappears behind
                # an `Applications` panel. The wizard is the window that needs a fixed size, and it
                # is maximised after it is up, not before.)
                # = FULL SCREEN, NOT HALF: `meta_l+up` TILES TO THE TOP HALF ON KDE ==========
                #
                # MEASURED BY HAND ON THE POD, one key at a time:
                #
                #     meta_l+up    the wizard covered y 0..533 - KDE's half-screen tile - and
                #                  Manjaro Hello stayed visible BELOW it, which is the window
                #                  whose bottom toolbar changes height between runs.
                #     meta_l+pgup  the wizard covered the whole 1920x1080, Hello was completely
                #                  hidden, AND THREE SCREENSHOTS TAKEN SECONDS APART DIFFERED BY
                #                  0.00000.
                #
                # So this is not a maximised-window gesture, it is the one that removes the
                # other window from the picture - which is the point: a picture cannot contain
                # a window whose own height is decided at runtime.
                log_step("  full-screen the wizard, so nothing behind it is in the picture")
                await vm.key("meta_l+pgup")
                await asyncio.sleep(3 * SETTLE_SCALE)
                break
            except StepTimeout:
                log_step("  no wizard after attempt %d" % attempt)
        if not opened:
            raise SystemExit("the Manjaro installer never opened after three clicks on its button")

        # = LOCATION AND KEYBOARD NEED NO CHOICE: both arrive right. =====================
        log_step("2 - location")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await press(vm, NEXT)
            await wait_for_page(step, vm, "location", work)
        await press(vm, NEXT)

        # = THE KEYBOARD PAGE IS NOT IN THIS WIZARD AT ALL ================================
        #
        # MEASURED on the hand run: Next on Location goes STRAIGHT to Partitions. The sidebar
        # lists a Keyboard page but this installer's own sequence skips it, so there is no picture
        # of it here and nothing to wait for - a wait on it would spend its budget on a page that
        # never comes.
        log_step("3 - partitions (the installer skips its own Keyboard page)")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await press(vm, NEXT)
            await wait_for_page(step, vm, "partitions", work)

        # = PARTITIONS: ERASE DISK IS ALREADY SELECTED ON THIS MEDIUM ====================
        #
        # MEASURED: Manjaro's Calamares arrives with `Erase disk` chosen and `btrfs` in its
        # filesystem list, so this page needs no click beyond Next. The picture taken from the
        # hand run shows exactly that state.
        log_step("5 - install with the page as drawn (erase disk, btrfs)")
        await press(vm, NEXT)

        log_step("6 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await wait_for_page(step, vm, "users", work)
        await vm.click(*FULL_NAME_FIELD)
        await asyncio.sleep(1 * SETTLE_SCALE)
        await vm.type("VM User")
        await asyncio.sleep(1 * SETTLE_SCALE)
        for value in (user, "%s-desktop" % user, password, password):
            await vm.key("tab")
            await asyncio.sleep(0.6 * SETTLE_SCALE)
            await vm.key("ctrl+a")
            await vm.key("backspace")
            await vm.type(value)
            await asyncio.sleep(1.0 * SETTLE_SCALE)
        # THE TWO TICKS ARE CLICKED, NOT TABBED TO. MEASURED: Tab from the last password box moves
        # into the hint text, and Space there does nothing. Their own coordinates are stable.
        await click_at(vm, AUTOLOGIN, settle=1.0)
        await click_at(vm, SAME_ROOT_PASSWORD, settle=1.0)
        await press(vm, NEXT)

        log_step("7 - office suite: choose `No Office Suite` (first row, NOT preselected)")
        async with budget(PAGE_BUDGET, "the office suite page") as step:
            await wait_for_page(step, vm, "office", work)
        # THE ROW MUST BE CLICKED: its highlight is not its selection, and Next stays grey until
        # the row is chosen. MEASURED on the local pod.
        await click_at(vm, NO_OFFICE, settle=2.0)
        await press(vm, NEXT)

        log_step("8 - summary: Install, then the confirmation's own Install Now")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await wait_for_page(step, vm, "summary", work)
        await press(vm, SUMMARY_INSTALL, settle=2.0)
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await wait_for_page(step, vm, "confirm", work)
        await press(vm, INSTALL_NOW, settle=2.0)

        # = THE END IS THE DISK, BECAUSE THIS WIZARD'S FINISH PAGE SLEEPS THE SCREEN ======
        #
        # MEASURED: a couple of minutes after Finish, the frame reads `Display output is not
        # active.` - black. Waiting for a picture of the Finish page there would wait forever, so
        # this watches the ALLOCATED size: it climbs while files are written and stops when they
        # are not.
        # = THE END IS A PICTURE: THE DESKTOP THE INSTALLER LEAVES BEHIND ==================
        #
        # THERE IS NO DISK TEST HERE. MEASURED reason: this leg's own `Finish` page puts the
        # display to sleep within a couple of minutes (`Display output is not active.`), so a
        # picture of the wizard's last page is a picture of a BLACK SCREEN - and the disk is not
        # the thing this repository decides a page by.
        #
        # The picture that says "finished" is the one this installer actually leaves: THE WELCOME
        # WINDOW CLOSES AND THE BARE DESKTOP IS BEHIND IT. That is `reference/page-booted.png`,
        # captured from this leg's own hand run at that moment (mean 110.4, 31.6% of pixels above
        # 140 - nothing like any wizard page).
        #
        # AND THE POINTER IS MOVED ON EVERY POLL, because this medium blanks its screen and a
        # picture of a dark screen is not a picture of a finished install.
        log_step("9 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the installer closes") as step:
            rounds = 0
            seen = 0
            while True:
                rounds += 1
                await step.sleep(20)
                # KEEP THE DISPLAY AWAKE, always before the shot that reads it.
                await vm.click(700, 400)
                await vm.click(1200, 520)
                frame = await vm.screenshot()
                # = THE END IS THE WIZARD'S OWN `All done.`, NOT THE DESKTOP BEHIND IT ========
                #
                # MEASURED on run 46369701592: this loop compared against `page-booted.png` - and
                # THAT PICTURE IS THE MANJARO HELLO WELCOME WINDOW, the floating `Welcome to
                # Manjaro!` panel with its six pill rows that greets the LIVE session before the
                # installer is ever opened. It is not what a finished install looks like, so the
                # comparison sat at 0.6987 from minute 3.3 to minute 53 and would have sat there
                # until the budget ended. The install had been over since minute 3.
                #
                # This leg carries the real finish page as `page-complete.png` - `All done.`
                # with `Manjaro Linux 26.1.0 Bian-May has been installed on your computer.` -
                # captured on the pod from a completed run.
                lit = await asyncio.to_thread(_bright_fraction, frame)
                if lit < 0.02:
                    step.note("minute %.1f: the screen is dark (%.4f lit), not a page"
                              % (rounds / 3.0, lit))
                    await step.sleep(15)
                    continue
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    # AND THE DISK MUST HAVE BEEN WRITTEN. MEASURED on runs 46347168775 and
                    # 46347207905: both legs reported a finished page at two and seven minutes and
                    # the publish step then refused the disk for allocating 0 MiB.
                    written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                    if written < 512:
                        step.note("the window is gone but the disk has only %d MiB written"
                                  % written)
                        await step.sleep(15)
                        continue
                    # TWO IN A ROW, so one repaint between pages is not mistaken for the end.
                    seen += 1
                    step.note("minute %.1f: the installer's window is gone (%d/2, %.4f)"
                              % (rounds / 3.0, seen, score))
                    if seen >= 2:
                        break
                else:
                    seen = 0
                    step.note("minute %.1f: installing (%.4f)" % (rounds / 3.0, score))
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


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))