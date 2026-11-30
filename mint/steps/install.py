#!/usr/bin/env python3
"""mint — the Ubiquity walk, driven by PIXELS and by the dots at the bottom of the window.

= WHAT THIS INSTALLER IS, AND HOW IT DIFFERS FROM ubuntu's ===========================

    mint's installer is UBIQUITY, and it runs on a LIVE DESKTOP. That changes the first two steps
    completely: ubuntu's subiquity is already the screen when the medium finishes booting, while
    this one starts as a desktop with an icon on it. Everything after the window opens is the same
    shape - a page, one Continue, the next page - so from `welcome` onward this file follows the
    same rule as ubuntu's: A PAGE IS A PICTURE.

= TWO MEASUREMENTS THAT COST THE MOST, AND ARE AT THE TOP FOR THAT REASON =============

    1. A DOUBLE-CLICK DOES NOT OPEN THE INSTALL ICON. MEASURED: a double-click left the icon
       selected - the blue label under it - for TEN AND A HALF MINUTES with no window. Clicking
       it once and pressing Return opened the installer in about three minutes. The walk this was
       migrated from says so in as many words: "open it with the keyboard, because a
       double-click does not". Nothing in this file double-clicks.

    2. THE INSTALLER TAKES MINUTES TO APPEAR. Three minutes, measured twice. An earlier drive of
       this leg clicked, looked after fifteen seconds, clicked again, and every re-click stole the
       focus the launching process needed - the observation was destroying what it observed. So
       the wait after Return is long and nothing is clicked inside it.

= THE DOTS ARE THE PAGE NUMBER, AND THEY ARE NOT A PICTURE ===========================

    The window carries seven dots at (890..1035, 815), one per wizard page, the current one
    accented. They are a SECOND, independent answer to "which page is this", used only in the
    log: a leg that says "at page keyboard" because a picture matched could still be one page off,
    and a person reading the log wants the dot count too. The DECISION is the picture.

= NO TERMINAL IS OPENED, AND NOTHING IS TYPED INTO ONE ================================

    The walk this replaces opened a terminal to disable the screen saver. This file drives the
    installer through its own controls only. The screen saver is not a problem here because every
    wait takes a screenshot, which keeps the session awake.

= THE TIME ZONE IS WHATEVER THE INSTALLER PICKED ======================================

    MEASURED: the map arrives with a zone already selected - Shanghai on one day, New York on
    another - because the installer geolocates from the network. NO MAP CLICK IS MADE. Pressing
    Continue accepts it, which is what a person does and what a CI runner will get. A click on
    the map would install a zone chosen by whichever pixel this file happens to name, and the
    daylight-saving rules that follow from it.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE.
STEPS = pathlib.Path(__file__).resolve().parent

# = THE TIMINGS, EACH ONE A MEASUREMENT ================================================
#
# BOOT: GRUB counts down and the live session draws in about 90 s on this machine.
BOOT_BUDGET = 15 * 60
# THE DESKTOP'S OWN APPEARANCE. The mode changes to 1920x1080 before the panel is drawn; a click
# five seconds after the mode change left the icon UNSELECTED, and the same click thirty seconds
# later selected it. That settle is why it is here and not folded into the wait below.
DESKTOP_SETTLE = 30
# THE LAUNCHER. MEASURED at three minutes, twice. Fifteen minutes leaves room for a loaded runner
# without making a genuine failure wait the whole budget.
LAUNCHER_BUDGET = 15 * 60
# A PAGE ARRIVES IN ABOUT TEN SECONDS on this installer (measured: the frames moved within the
# first 5 s poll on every page). Ninety seconds is the same budget ubuntu's leg uses.
PAGE_BUDGET = 90
# THE INSTALL. MEASURED on the local pod: the copy finished at about 13 minutes and the whole
# thing - copy, language packs, bootloader - at about 16. Forty minutes is the slow end, and a leg
# that runs out while the install is nearly done publishes nothing.
INSTALL_BUDGET = 120 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = A PAGE IS IDENTIFIED BY ITS OWN PICTURE ==========================================
#
# `page-*.png` ARE FULL 1920x1080 FRAMES of the installer's DIALOG, cut from a walk that passed.
# MEASURED over the eight pages: the same page differs in 0.0000 of these pixels and the CLOSEST
# two different pages differ in 0.0208 (multimedia vs welcome) - a factor of two either side of
# the threshold below.
#
# THE DIALOG, NOT THE WHOLE SCREEN. Every page is the same dark wallpaper around the same box, so
# the whole frame separates the closest two by much less. (543,210)-(1376,765) is the dialog: the
# title bar at the top, the page's body, its buttons at the bottom.
#
# THE TOP OF THE FRAME IS EXCLUDED ANYWAY, for the same reason ubuntu excludes it: the desktop's
# clock lives there and changes every minute, and a page test a clock can move is a page test that
# fails at 12:00.
PAGE_RECT = (543, 210, 1376, 765)

# = THE TIME-ZONE PAGE IS COMPARED WITHOUT ITS MAP, FOR THE REASON cachyos MEASURED =========
#
# MEASURED on cachyos, which is the same Calamares and the same map widget: two runs whose
# location frames were otherwise identical - same window, same size - differed ONLY in the
# highlighted region of the map, because a runner's IP decides which zone the installer picks.
# Over the whole window one of them scored 0.0222 against the picture; over the band BELOW the
# map the same two scored 0.0000 and 0.0017.
#
# MEASURED here, on run 46355536168: this leg stopped at `location (0.0237)`, the same number
# and the same cause - the first four pages of this wizard had already passed at 0.0000.
#
# THIS INSTALLER'S OWN MAP SITS AT y 315..645, so the band below it is y 645..765 and the
# heading above it y 270..310. The page is judged on BOTH, taking the larger of the two: the
# heading says which page this is and the band says it is the location page rather than the
# keyboard one, and NEITHER CONTAINS A PIXEL OF THE MAP.
LOCATION_HEAD = (543, 270, 1376, 310)
LOCATION_BAND = (543, 650, 1376, 770)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WINDOW'S BUTTONS. Every page of this installer puts its three buttons on the same line:
# Quit, Back, Continue, left to right, at y=728. Continue's centre is the right-hand one.
CONTINUE = (1306, 728)
# THE MODAL THAT `Install Now` RAISES. "Write the changes to disks?" asks a second question and
# has its own Continue inside a much smaller box, at (1269,662). IT IS NOT THE SAME CLICK: a leg
# that clicked the window's Continue twice advanced the page underneath and left the modal up.
MODAL_CONTINUE = (1269, 662)
# THE DESKTOP'S INSTALL ICON, and the point that selects it.
INSTALL_ICON = (114, 52)

# THE ACCOUNT FIELDS, READ OFF A WALK'S OWN SCREENSHOTS AT 1920x1080:
#
#     Your name                y 341
#     Your computer's name     y 377
#     Pick a username          y 426
#     Choose a password        y 459
#     Confirm your password    y 493
#
# BOTH NAME FIELDS MUST BE CLEARED BEFORE TYPING. MEASURED: typing `vmuser-desktop` into the
# computer name and then `vmuser` into the username produced `vmuser-desktop` AND `vmvmuser` -
# this installer appends what it thinks is the same person's name - and an earlier run that only
# cleared the username ended with `standardvmuser-desktop` in the machine's name.
ACCOUNT_FIELDS = (
    ("full name", (960, 341), "VM User"),
    ("computer name", (878, 377), "{user}-desktop"),
    ("username", (862, 426), "{user}"),
    ("password", (876, 459), "{password}"),
    ("confirm password", (876, 493), "{password}"),
)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    The location page is asked two questions over two bands that contain no map - see the note
    beside LOCATION_HEAD - and the larger of the two is its answer.
    """
    if name == "location":
        return max(frame.differs_from(
                       str(STEPS / "reference/page-location.png"), r,
                       threshold=PIXEL_THRESHOLD)
                   for r in (LOCATION_HEAD, LOCATION_BAND))
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECT, threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE, printing the difference on every poll.

    ONE COMPARISON PER POLL, because it is waiting for one page. When the budget runs out the leg
    stops rather than spending more comparisons guessing which page it was - every poll already
    printed how far the screen was from this one.
    """
    while True:
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differs)" % (name, score))
            return
        step.note("waiting for %r (%.4f of the dialog differs)" % (name, score))
        # THE FRAME THE COMPARISON SAW, SAVED SO A FAILURE LEAVES A PICTURE OF THE PAGE IT WAS ON.
        # Written at the size the comparison uses - the daemon's own recording is 1280x800.
        if work is not None:
            try:
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(poll)


async def type_into(vm: AsyncEasyVM, point: tuple[int, int], text: str) -> None:
    """Click a field, clear it, then type.

    THE CLEAR IS NOT DECORATION - see ACCOUNT_FIELDS: this installer fills one name field from
    another as it is typed. Clicking is followed by `ctrl+a`, `backspace`, and only then the text.
    """
    await vm.click(*point)
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("ctrl+a")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("backspace")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.type(text)
    await asyncio.sleep(1.2 * SETTLE_SCALE)


async def click_continue(vm: AsyncEasyVM, point=CONTINUE) -> None:
    await vm.click(*point)
    await asyncio.sleep(1.0 * SETTLE_SCALE)


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA, read off the walk's `boot` step.

    NO `-display none`: the guest then declines the requested 1920x1080 and every coordinate in
    this file would be in a 1280x800 frame. The daemon always adds `-vnc`, so a display backend
    exists without it.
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
        # VIRTIO-VGA AT THE SIZE EVERY COORDINATE HERE WAS MEASURED AT. A standard VGA is not a
        # fallback: the guest would decline 1920x1080 and the clicks would land on nothing.
        "-device", "virtio-vga,xres=1920,yres=1080",
        "-device", "qemu-xhci,id=xhci",
        # THE USB TABLET IS WHY A CLICK LANDS WHERE IT IS ASKED TO. Without an absolute pointer
        # the pointer moves in relative steps and every coordinate in this file drifts.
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
    iso = work / "mint.iso"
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

    # = THE GRUB MENU ==================================================================
    #
    # THE FIRST BOOT CHOICE IS A KEYSTROKE, NOT A CLICK. The menu counts down and boots anyway,
    # but Return takes the highlighted `Start Linux Mint` now rather than thirty seconds from now,
    # and the countdown is the only thing this step removes.
    # = THE GRUB MENU IS WAITED FOR, NOT SLEPT THROUGH ================================
    #
    # MEASURED on run 46299209171: the leg pressed Return after a fixed eight seconds and the
    # guest's own console still showed `*Start Linux Mint 22.3 Cinnamon 64-bit` when the run
    # ended 130 s later - the key had gone in BEFORE the menu was drawn, and the firmware ignored
    # it. A fixed sleep is a guess about a machine this file cannot see; the frame size is not.
    #
    # GRUB draws at 1280x800 and the live session at 1920x1080, so the menu is up when the frame
    # is the SMALLER size. Two Returns are sent, a second apart: the menu counts down and the
    # first one may land during the redraw.
    log_step("GRUB - wait for the menu, then Return")
    async with budget(120, "the GRUB menu") as step:
        while True:
            st = await vm.state()
            frame = st.get("frame") or {}
            if frame.get("width") and frame.get("height"):
                step.note("the frame is %sx%s" % (frame.get("width"), frame.get("height")))
                if frame.get("width") == 1280:
                    break
            await step.sleep(2)
    await asyncio.sleep(2 * SETTLE_SCALE)
    await vm.key("ret")
    await asyncio.sleep(1.5 * SETTLE_SCALE)
    await vm.key("ret")

    # = THE LIVE DESKTOP IS NOT A PAGE =================================================
    #
    # There is no picture of it here ON PURPOSE. The desktop's own wallpaper is drawn before its
    # panel, so a picture taken too early is a picture of a half-drawn session - and the thing
    # that has to be true is not "the wallpaper looks right" but "the frame is 1920x1080 and the
    # panel has stopped moving". The mode is asked of the daemon, which is a fact rather than a
    # picture. MEASURED: 30 s of settle after the mode change is what separates a click that
    # selects the icon from one that does nothing.
    log_step("wait for the live desktop at 1920x1080, and for it to STOP MOVING")
    # = THE MODE IS NOT THE DESKTOP, AND THIS COST RUN 46278391088. ==================
    #
    # MEASURED on that run: the frame reported 1920x1080 FIVE SECONDS after qemu answered - that is
    # the firmware handing over, not a session with a panel and an icon. The click on the icon then
    # landed on a desktop that was still drawing, the Return after it went nowhere, and the leg
    # waited its whole fifteen-minute launcher budget for a window that was never asked for.
    #
    # THE FIX IS TO WAIT FOR STILLNESS, NOT FOR A SIZE. A page that is still painting changes; a
    # desktop that is ready does not. Two frames three seconds apart that differ in almost nothing,
    # twice in a row, is what "the session is up" actually looks like on pixels.
    async with budget(BOOT_BUDGET, "the live desktop") as step:
        while True:
            st = await vm.state()
            frame = st.get("frame") or {}
            if frame.get("width") == 1920 and frame.get("height") == 1080:
                step.note("the frame is 1920x1080")
                break
            step.note("the frame is %sx%s" % (frame.get("width"), frame.get("height")))
            await step.sleep(5)
    # = "STILL" IS NOT "READY", AND THIS COST RUN 46304134779 ==========================
    #
    # MEASURED on that run: the frame was 1920x1080 five seconds after the GRUB Return, and three
    # consecutive screenshots differed by 0.0000 - so a stillness test passed twenty seconds after
    # the key. THE DESKTOP HAD NOT BEEN DRAWN YET. What was still was the blank framebuffer between
    # the kernel handing over and the session starting, and every later step then waited on a
    # desktop that never became the installer's.
    #
    # SO STILLNESS IS ONLY HALF THE TEST. The other half is a witness that a blank screen cannot
    # fake: THE TOP BAR'S CLOCK, which changes once a minute on a live session and never on a dead
    # framebuffer. Two looks seventy seconds apart, compared over the clock's own strip.
    async with budget(240, "the desktop to finish drawing") as step:
        await step.sleep(20)                      # let the session get as far as drawing a bar
        strip = (1500, 20, 1900, 70)
        before = await vm.screenshot()
        await step.sleep(70)                      # long enough for the minute to turn
        after = await vm.screenshot()
        moved = await asyncio.to_thread(
            lambda: after.differs_from_frame(before, strip, threshold=PIXEL_THRESHOLD))
        # A LIVE SESSION'S CLOCK MOVES; A BLANK FRAME'S STRIP DOES NOT. `moved` near zero after
        # seventy seconds means nothing is ticking up there, so this waits a further minute and
        # looks again rather than going on to click into a screen that cannot respond.
        tries = 1
        while moved <= 0.001 and tries < 3:
            tries += 1
            step.note("the clock has not moved in 70 s (%.4f); waiting another minute" % moved)
            before = after
            await step.sleep(70)
            after = await vm.screenshot()
            moved = await asyncio.to_thread(
                lambda: after.differs_from_frame(before, strip, threshold=PIXEL_THRESHOLD))
        step.note("the desktop is live: the clock moved %.4f over 70 s" % moved)
    await asyncio.sleep(DESKTOP_SETTLE * SETTLE_SCALE)

    # = THE LAUNCHER, AND THE ONE PLACE THIS FILE IS NOT A PICTURE TEST ================
    #
    # Nothing on this desktop is a reference picture yet, and what is waited for is the INSTALLER'S
    # first page, which is a picture. So the sequence is: select the icon, press Return, then wait
    # for `welcome` the same way every later page is waited for.
    log_step("select the installer's icon at %r" % (INSTALL_ICON,))
    await vm.click(*INSTALL_ICON)
    await asyncio.sleep(3 * SETTLE_SCALE)
    log_step("open it with Return - a double-click does NOT open it (measured)")
    await vm.key("ret")

    # = THE CLICK AND THE RETURN ARE RETRIED, BECAUSE THE DESKTOP MAY EAT EITHER ======
    #
    # MEASURED on run 46308506001: the clock test correctly proved the desktop was live at
    # 20:54:43, the icon was clicked at 20:55:13 and Return pressed four seconds later - and the
    # installer never appeared, so the leg waited its whole launcher budget at 0.8865. The launch
    # is the one step here that depends on a desktop having settled, and on a runner it had only
    # just been proven live by a minute-long clock test.
    #
    # SO IT IS TRIED THREE TIMES, each with its own three minutes - which is what the launcher
    # took on the local pod. A first-attempt success costs nothing extra.
    log_step("the installer window - about three minutes, measured, and retried")
    opened = False
    for attempt in (1, 2, 3):
        if attempt > 1:
            log_step("  no window yet; clicking the icon again (attempt %d)" % attempt)
            await vm.click(*INSTALL_ICON)
            await asyncio.sleep(3 * SETTLE_SCALE)
            await vm.key("ret")
        try:
            async with budget(180, "the installer's first page (attempt %d)" % attempt) as step:
                await wait_for_page_awake(step, vm, "welcome", work)
            opened = True
            break
        except StepTimeout:
            log_step("  still no window after attempt %d" % attempt)
    if not opened:
        raise SystemExit("the mint installer never opened after three attempts; the desktop was "
                         "live (its clock moved) but the icon did not start it")

    # = THE WIZARD, EVERY PAGE A PICTURE ===============================================
    #
    # THE ORDER, READ OFF THE DOTS AND THE PICTURES OF A RUN THAT PASSED:
    #
    #     welcome -> keyboard -> multimedia -> install-type -> (modal) -> location -> who-are-you
    #
    # `install-type` IS THE ODD ONE. Its Continue raises "Write the changes to disks?" BY ITSELF -
    # there is no Install Now click in this file, because that button is already pressed by the
    # time the modal appears. The modal has its own Continue at MODAL_CONTINUE, and the page behind
    # it does not move until that is clicked.
    log_step("1 - welcome")
    for n, page in enumerate(("keyboard", "multimedia"), 2):
        log_step("%d - %s" % (n, page))
        async with budget(PAGE_BUDGET, "the %s page" % page) as step:
            await click_continue(vm)
            await wait_for_page(step, vm, page, work)

    log_step("4 - install-type")
    # THE BUTTON ON THIS PAGE IS `Install Now`, NOT `Continue`, AND IT SITS WHERE CONTINUE SITS.
    # MEASURED on the local pod: clicking it raises "Write the changes to disks?" by itself.
    #
    # THE FAILURE THIS LOOP EXISTS FOR: on run 46276333136 the click landed while the page was
    # still painting, the modal never appeared, and the leg then waited the whole 90 s budget for
    # a picture at a constant 0.0449. So the wait for the modal is NOT its own budget - the modal
    # is retried, and the PAGE ITSELF is what ends the retries: if the third click has still not
    # raised it, the page picture is compared, and a page that has moved on is not a failure.
    modal_up = False
    for attempt in (1, 2, 3):
        await click_continue(vm)
        try:
            async with budget(30, "the write-changes modal (attempt %d)" % attempt) as step:
                await wait_for_page(step, vm, "write-changes", work)
            modal_up = True
            break
        except StepTimeout:
            # NOTHING IS AWAITED IN THIS HANDLER, AND THAT IS A MEASURED FIX.
            #
            # MEASURED on run 46311267364: this block took a screenshot for the record, and the
            # `await` inside a handler for a timeout that `asyncio.timeout` had just cancelled
            # raised through to the run - the leg died on the RECORDING of the failure rather than
            # on the failure. A handler for a cancelled scope must not await.
            log_step("  the modal did not appear on attempt %d" % attempt)
    if modal_up:
        # THE MODAL HAS ITS OWN CONTINUE INSIDE ITS OWN, SMALLER BOX.
        await click_continue(vm, MODAL_CONTINUE)
    else:
        # IT STILL MIGHT BE UP, and a leg that walked past it would click Continue on a page whose
        # modal is swallowing the click. So the frame is checked one last time and the modal's own
        # Continue is pressed if it is there - and if the modal is genuinely absent, the next page's
        # wait is what decides, because a machine that had already answered the question is not a
        # failure.
        frame = await vm.screenshot()
        off = await asyncio.to_thread(diff_from, frame, "write-changes")
        if off <= PAGE_THRESHOLD:
            log_step("  the modal IS up after all; pressing its Continue")
            await click_continue(vm, MODAL_CONTINUE)
        else:
            log_step("  no modal (%.4f away from its picture); carrying on" % off)

    log_step("5 - location (the installer's own zone; NO map click)")
    async with budget(PAGE_BUDGET, "the location page") as step:
        await wait_for_page(step, vm, "location", work)
    await click_continue(vm)

    log_step("6 - who are you")
    async with budget(PAGE_BUDGET, "the account page") as step:
        await wait_for_page(step, vm, "who-are-you", work)
    for label, point, value in ACCOUNT_FIELDS:
        text = value.format(user=user, password=password)
        log_step("  account - %s at %r" % (label, point))
        await type_into(vm, point, text)
    await click_continue(vm)

    # = THE INSTALL IS WATCHED BY ITS OWN PROGRESS PAGE, WHICH IS NOT STILL =============
    #
    # The installing page carries a SLIDESHOW: a picture test of it would fail on every poll where
    # the slide turned. So the wait is for the page AFTER it. THAT is a still picture -
    # "Installation Complete", with its two buttons - and it is the end signal.
    log_step("7 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
    async with budget(INSTALL_BUDGET, "the install reaches Installation Complete") as step:
        rounds = 0
        while True:
            rounds += 1
            await step.sleep(20)
            # A SCREENSHOT EVERY ROUND IS ALSO WHAT KEEPS THE SCREENSAVER AWAY.
            frame = await vm.screenshot()
            score = await asyncio.to_thread(diff_from, frame, "complete")
            if score <= PAGE_THRESHOLD:
                step.note("minute %.1f: INSTALLATION COMPLETE (%.4f of the dialog differs)"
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
            step.note("minute %.1f: not complete yet (%.4f of the dialog differs)"
                      % (rounds * 20 / 60.0, score))
            if work is not None:
                try:
                    (work / "page-complete-failing.png").write_bytes(frame.png)
                except OSError:
                    pass

    # "INSTALLATION COMPLETE" IS NOT "FLUSHED". The installer says the disk must be restarted
    # before anything written is kept, so this waits a beat before the machine is stopped - a qemu
    # killed while the last write is in flight boots to `grub>`.
    await asyncio.sleep(20 * SETTLE_SCALE)
    await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK. `qemu-img create` writes a 197,632-byte header,
    # so a leg whose every click missed still produces a file. MEASURED: this install writes about
    # 14000 MiB.
    # THE SIZE THAT MATTERS IS THE ALLOCATED ONE. `disk.raw` is a sparse file, so `st_size` is
    # the whole virtual size (64-128 GiB) whether the installer wrote one byte or ten gigabytes -
    # MEASURED: `truncate -s 8G` reports 8192 MiB by `stat` and 0 MiB by `du`. A floor read from
    # `st_size` therefore passes on an EMPTY disk, which is the exact failure it exists to catch.
    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, "
                         "so a click did not reach its disk (the last logged step is the one to "
                         "read)" % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB allocated"
             % (out.name, AsyncEasyVM.allocated_bytes(str(out)) / 2**20))


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    # A SPARSE RAW FILE, NOT A QCOW2. A qcow2 on top of a guest's own copy-on-write filesystem
    # (btrfs, and xfs to a lesser degree) is TWO layers of CoW: every write is copied twice, once
    # by the guest's filesystem and once by the image format. `truncate` gives a file that claims
    # the whole size and occupies nothing, and the guest sees a plain block device.
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))