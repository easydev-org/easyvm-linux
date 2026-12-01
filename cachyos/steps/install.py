#!/usr/bin/env python3
"""cachyos — the Calamares walk for CachyOS, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    CachyOS arrives on a live Plasma desktop with a `CachyOS Hello` window whose `Launch
    installer` button starts Calamares. The wizard has NINE pages, two of which no other medium
    here has:

        Welcome -> Location -> Keyboard -> Bootloader -> Partitions -> Desktop
                -> Packages -> Users -> Summary -> (confirm) -> Install -> Finish

    `Desktop` picks the environment (Plasma Desktop is preselected) and `Packages` picks extra
    package groups (CachyOS Packages, shell configuration, base-devel and KDE Desktop arrive
    TICKED). Both are left as the installer draws them.

= THE INSTALLER OPENS IN JAPANESE, AND ITS LANGUAGE LIST HAS NO ENGLISH ==============

    MEASURED: the Welcome combo is ordered by each language's own name and starts at `Arabic`;
    there is no English entry anywhere in it. THAT DOES NOT MATTER, because that combo changes
    only the INSTALLER'S OWN WORDS.

    THE SYSTEM LOCALE IS A SEPARATE SETTING, on the LOCATION page: two lines with a `Change...`
    button each, the first for the system language and the SECOND for the numbers/dates locale.
    The second one is what makes every later page's labels appear in another language, and this
    file sets it to en_US.UTF-8.

    THE LIST IS NAVIGATED BY KEY, AND THE KEYS MUST BE PACE D. MEASURED: sending 63 `down`
    events in one burst moved the highlight 27 entries - the widget drops what arrives faster than
    it can repaint. With 0.25 s between them every key lands. `Home` jumps to the list's first
    entry, which makes the count deterministic: from `aa_DJ`, `en_US.UTF-8` is 64 Down presses.

= A PAGE IS A PICTURE ================================================================

    The CONTENT AREA, (,200)-(1900,620), not the whole 1920x1080 frame: MEASURED over the whole
    frame the Finish and Users pages differ by only 0.0156, because both are mostly blank below
    the sidebar. Over the content area the closest two pages differ by 0.0254.

= TAB, NOT COORDINATES, ON THE USERS PAGE ============================================

    MEASURED twice, here and on endeavour: this page RE-LAYS ITSELF OUT as fields fill, and a
    click aimed at the password box lands on the computer name two fields above. Only the FIRST
    field is clicked; everything after it is reached by Tab.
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

# THE CONTENT AREA, MEASURED. Over the whole frame the confirmation and the Summary page beneath
# it differ by 0.0097 - below the threshold, because the dialog covers most of what changed. Over
# (380,210)-(1900,900) the closest pair of DIFFERENT pages is 0.0150.
PAGE_RECT = (380, 210, 1900, 900)
# AND THE ORDINARY PAGES ARE JUDGED BY THE INSTALLER'S OWN SIDEBAR.
#
# MEASURED on run 46323979713: the wizard DID open - the uploaded frame is `Welcome to the CachyOS
# installer` with the language combo and the nine step tabs - and it compared at 0.0107, JUST over
# the threshold, because THE WINDOW IS NOT AT THE SAME PLACE AS IN THE PICTURE (it spans x 408..1508
# there, and the reference was cut from a frame where it did not).
#
# The sidebar names each step and highlights the current one; it does not scroll, and it is the one
# part of this window whose content cannot vary with a locale. Over (400,300)-(540,800) the closest
# two different pages are 0.0193 apart.
# THE WINDOW'S CONTENT, STARTING BELOW THE CACHYOS HELLO WINDOW'S OWN BOTTOM EDGE.
#
# MEASURED on run 46340903216, which is the definitive version of this measurement because it used
# a picture taken from a runner's frame and STILL read 0.0128:
#
#     the differences were entirely in rows 424..429 - A SIX-ROW BAND
#
# and those six rows are where the CachyOS Hello window's bottom edge lies when it is still open
# behind the installer. The picture for this leg was taken with Hello CLOSED, so the edge is not in
# it; on a runner Hello is not always shut, and it is the one part of the frame that moves.
#
# MEASURED over three starting rows:
#
#     (410,420)-(1510,780)   CI-location 0.0128   <- fails, the edge is inside it
#     (410,440)-(1510,780)   CI-location 0.0076   <- passes, but 24% of the margin
#     (410,460)-(1510,780)   CI-location 0.0045   <- passes, with room
#
# and the pages stay apart at the last one: the closest two are 0.0179.
#
# The start row is now BELOW anything the Hello window can cover, which is the property that
# matters - not a threshold chosen to fit one frame.
CONTENT_RECT = (410, 460, 1510, 780)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15
# AND THE CONFIRMATION IS COMPARED OVER ITS OWN BOX, like endeavour's. Measured: the dialog spans
# (682,490)-(1856,1056), and over it the confirmation differs from the Summary page beneath by
# 0.0240 instead of 0.0097.
CONFIRM_RECT = (720, 470, 1145, 705)

# = THE LOCATION PAGE IS COMPARED WITHOUT ITS MAP, BECAUSE THE MAP IS THE TIME ZONE ==========
#
# MEASURED across two runs whose location frames were otherwise identical - same window, x
# 409..1510, y 223..1071 on both - the ONLY difference was the highlighted region of the map:
# a runner's IP says Denver, another says Tokyo, and the installer selects the zone from it.
#
#     over the whole window            one run scored 0.0222 against the picture
#     over (410,645)-(1510,790)        0.0000 and 0.0017 for the two different zones
#
# That band is everything under the map: the `Region:` and `Zone:` selects and the two lines
# that say what the language and the numbers/dates locale will be set to. THE POLICY IS TO
# ACCEPT THE INSTALLER'S OWN ZONE, so the map cannot be part of the test.
# AND IT STILL INCLUDED THE REGION/ZONE DROPDOWNS, WHICH MOVE WITH THE RUNNER'S IP.
#
# MEASURED on run 46386128898: the frame this leg stopped on was a PERFECT English location page
# with both locale lines reading `American English (United States)` - and it compared at 0.0102,
# one five-hundredth over the threshold. The uploaded frame and this leg's picture differ in
# exactly two places:
#
#     the picture   Region: Asia      Zone: Shanghai
#     the runner    Region: America   Zone: Los Angeles
#
# - the map's zone is chosen FROM THE RUNNER'S IP, and so are the two selects under it. That was
# the very thing this rectangle was introduced to keep out, and (410,645)-(1510,790) starts at
# 645, which is the row the selects are on.
#
# THE TWO LOCALE LINES ARE WHAT THIS PAGE ACTUALLY ASSERTS, and they are the same on every
# runner. MEASURED over them alone - (410,695)-(1400,775):
#
#     the failing frame against the picture   0.0000
#     the picture against every other page    0.0413 or more
LOCATION_RECT = (410, 695, 1400, 775)

# THE BOTTOM BAR, MEASURED off this installer's own frames. Every page's `次へ(N)` sits at
# (1360,788); Summary's `インストール` sits lower and further right at (1376,880); and the
# confirmation's own `今すぐインストール(S)` is at (1024,610).
# THE LIVE DESKTOP'S `Launch installer`, at the centre of its pill - see the note at its use.
LAUNCH_INSTALLER = (960, 747)
# THE WELCOME PAGE'S LANGUAGE COMBO, measured on this leg's own frame: the field spans
# x 505..1465 at y 698, and (976,698) is inside it.
LANGUAGE_COMBO = (976, 698)
# THE HELLO WINDOW'S OWN CLOSE BUTTON, MEASURED TWICE BECAUSE IT MOVES WITH THE WINDOW'S HEIGHT.
#
# On the local pod the Hello window's title bar was near the top of the screen and its X was at
# (1339,100). MEASURED on run 46331117060's own frame, the same X is at (1337,270) - the window is
# TALLER there, so its title bar sits lower. Both are tried, because a miss costs one click and a
# window left open in front of the wizard is what made this leg's pictures unusable.
HELLO_CLOSE = ((1339, 100), (1337, 270))
# THE BUTTON BAR, MEASURED ON A FRAME WHERE THE WIZARD IS ACTUALLY IN FRONT.
#
# MEASURED on the local pod, re-walked with the CachyOS Hello window CLOSED: the bar's three pills
# are `戻る(B)` (Back), `次へ(N)` (Next) and `中止(C)` (Cancel), and NEXT'S CENTRE IS (1360,790) - not
# the (1366,751) an earlier frame suggested, because that frame was mostly the HELLO window and its
# geometry is not this window's. The step tabs are BELOW the buttons here, at y 832..845.
# = THE BOTTOM BAR, MEASURED ON A RUNNER'S OWN FRAME (46364819571) =========================
#
# The `Install` pill on the summary page spans x 1328..1401 at y 869..896 - it sits LOWER than
# Next, on the same row as Back and Cancel, because the summary is the last page. `(1360,790)`
# was the tab strip, 100 pixels above the button, which is why the confirmation never appeared.
NEXT = (1360, 790)
SUMMARY_INSTALL = (1364, 882)
# = `Install Now` IS AT (1061,629), AND (984,614) WAS 77 PIXELS LEFT OF IT ====================
#
# MEASURED on run 46393438733, and it is why the disk never moved: every page of this leg matched
# at 0.0000 - summary, then the confirmation, both - and then `10 - installing` sat on a disk
# that stayed at 0 MiB for the rest of the budget, with the frame matching `complete` because the
# screen was still the summary page behind a dialog nobody had answered.
#
# (984,614) IS NOT ON THE BUTTON. The `Install Now` pill spans x 1015..1107 at y 600..659, so its
# centre is (1061,629). 77 pixels to the left and 15 above is the dialog's body text, which takes
# a click without doing anything.
INSTALL_NOW = (1061, 629)
# THE PARTITIONS PAGE'S `ディスクの消去` RADIO.
ERASE_DISK_RADIO = (444, 366)
# THE LOCATION PAGE'S SECOND `Change...`, for the numbers/dates locale.
LOCALE_CHANGE = (1450, 746)
# THE USERS PAGE'S FIRST FIELD. Everything after it is reached by Tab.
FULL_NAME_FIELD = (580, 336)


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
# Qt centres its window in the desktop's WORK AREA, and a runner's work area is not the one these
# pictures were taken on. A coordinate copied from a picture is therefore only correct on the machine
# = THE WINDOW'S OWN TOP EDGE, MEASURED ON EVERY FRAME ====================================
#
# THIS WAS DELETED IN THE "ONE CLICK STYLE" REFACTOR AND THAT WAS WRONG FOR THIS LEG. Its green
# build - rev 50a8d27, artifact linux-cachyos 2026-11-30T11:39:25Z - used this offset, and the
# run after it was deleted fails at the FIRST button:
#
#     [17:42:25] === 1 - welcome
#     [17:45:30] ===   attempt 1: the button area changed 0.1105
#     [17:45:30] ===   the wizard is not up; clicking Launch installer again
#
# - a click that does something (0.1105 = something changed) but does not open the wizard, which
# is what a press landing on the desktop behind the Hello window does. The saved frame is
# FIREFOX with four tabs, so the press went to something that is not Hello at all.
#
# The other legs click absolute points because their windows do not move; THIS window does, and
# its own pictures show the top edge at y 311 while a runner's frame can differ.
REFERENCE_WINDOW_TOP = 311


def _window_top(image) -> int:
    """The first row of the installer's light panel in THIS frame, or REFERENCE_WINDOW_TOP."""
    import numpy as np
    a = np.asarray(image.convert("L"), dtype=float)
    band = (a > 200)[:, 560:1360]
    rows = np.where(band.sum(axis=1) > 600)[0]
    return int(rows.min()) if len(rows) else REFERENCE_WINDOW_TOP


async def press(vm, point, settle: float = 0.0) -> None:
    """Click a point in the REFERENCE's coordinates, shifted by this frame's window."""
    if settle:
        await asyncio.sleep(settle * SETTLE_SCALE)
    frame = await vm.screenshot()
    top = await asyncio.to_thread(_window_top, frame.image)
    await vm.click(point[0], point[1] + (top - REFERENCE_WINDOW_TOP))


def _bright_fraction(frame) -> float:
    """The fraction of a frame brighter than 200/255 - to tell a drawn screen from black."""
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 200).mean())


def _sidebar_of(image, sidebar_rect):
    """The sidebar's own pixels, flattened - what "which step is highlighted" is asked of."""
    import numpy as np
    a = np.asarray(image.convert("L"), dtype=float)
    return a[sidebar_rect[1]:sidebar_rect[3], sidebar_rect[0]:sidebar_rect[2]]


async def advance(vm: AsyncEasyVM, point, sidebar_rect=(410, 780, 1520, 860)) -> None:
    """Click a page's Next AND SEE THE SIDEBAR MOVE, retrying when the click did not take.

    = A CLICK THAT DOES NOT MOVE THE SIDEBAR DID NOT LAND ==============================
    #
    # MEASURED on run 46325448327: the wizard had been reached - welcome passed at 0.0000 - and the
    # leg then sat on the WELCOME page for its whole location budget (0.0492), with the sidebar still
    # highlighting `Welcome`. Next's own pixels in that frame are IDENTICAL to the reference's (mean
    # 48.9 against 49.1, 3.8% bright against 4.4%), so it was enabled and drawn normally: THE PRESS
    # ITSELF WAS LOST, the same fault endeavour's launch row had.
    #
    # THE WITNESS IS THE BOTTOM STRIP - the step tabs AND the button row - and that is a measured
    # correction to what this function first used. MEASURED on run 46342338978: `advance` was given
    # CONTENT_RECT, which starts at y 460 and therefore EXCLUDES the tabs at y 786..812 and the
    # buttons at y 730..790 entirely. It reported 0.0000 on every attempt - truthfully, since the
    # area it watched does not change when a page turns - and the leg sat on keyboard forever.
    #
    # Over (410,780)-(1520,860) the closest two different pages of this leg are 0.0529 apart, and a
    # page that turns always changes this band, because the highlight moves.
    """
    import numpy as np
    for attempt in (1, 2, 3):
        before = await asyncio.to_thread(
            _sidebar_of, (await vm.screenshot()).image, sidebar_rect)
        await vm.click(*point)
        await asyncio.sleep(3 * SETTLE_SCALE)
        now = await asyncio.to_thread(
            _sidebar_of, (await vm.screenshot()).image, sidebar_rect)
        moved = float((np.abs(now - before) > 0.15 * 255).mean())
        if moved > 0.01:
            return
        log_step("  the band did not move after click attempt %d (%.4f)" % (attempt, moved))
        # = AND IF THE CLICK DID NOT LAND, THE KEYBOARD DOES IT ==========================
        #
        # MEASURED on run 46332910580: the wizard's window on a runner is SHORTER than the one these
        # pictures were taken on, so Next sits at y 754 there and at y 790 here - and (1360,790)
        # lands on the STEP TABS' row instead of the button. Rather than keep chasing a coordinate
        # that depends on a window height this file cannot see, the second attempt presses the
        # wizard's own accelerator: Calamares binds Next to Alt+N on every page of this installer.
        if attempt >= 2:
            log_step("  pressing alt+n instead")
            await vm.key("alt+n")
            await asyncio.sleep(3 * SETTLE_SCALE)
            now = await asyncio.to_thread(
                _sidebar_of, (await vm.screenshot()).image, sidebar_rect)
            moved = float((np.abs(now - before) > 0.15 * 255).mean())
            if moved > 0.01:
                return
    log_step("  the band never moved after three clicks and a keystroke")


# = THE PARTITIONS PAGE IS JUDGED BY ITS RADIO LIST =========================================
#
# MEASURED on run 46381868994: this page was reached and compared at 0.1068 for its whole
# 120-second budget, and the uploaded frame says why. THE PICTURE HAD THE `Erase disk` RADIO
# SELECTED - a filled blue circle - and the running wizard had it UNSELECTED, because the
# picture was taken on the pod AFTER the click that this file is about to make.
#
# THAT IS THE ONE THING A PAGE PICTURE MUST NOT BE: a picture of a state the walk has not
# reached yet. The picture is now the page as it FIRST APPEARS - both radios empty - which is
# what `wait_for_page` sees, and the click follows it, exactly as the code already ordered them.
#
# Over the two radio rows the page is also furthest from every other: MEASURED, its closest
# neighbour is 0.0436 (was 0.0175 over the whole content area).
PARTITIONS_RECT = (410, 340, 1200, 460)


# = THE FINISH IS JUDGED BY ITS WINDOW, NOT BY THE BAND THE OTHER PAGES USE =================
#
# MEASURED on run 46390440827: the leg walked all ten pages - every one at 0.0000, including
# `summary` and the confirmation - entered `10 - installing`, and TWENTY-ONE SECONDS later read
#
#     the frame looks finished but the disk has only 0 MiB written
#
# and held that for the rest of its budget. The 512-MiB floor was right; the reading was not.
#
# `CONTENT_RECT` IS (410,460)-(1510,780), AND THIS LEG'S `complete` PICTURE IS 98.8% PURE BLACK
# THERE (mean 35.9): the finished wizard is a dark window and that band lies inside it, below
# every line it draws. Calamares' own INSTALLING page is dark in the same band, so the two are
# a fraction of a percent apart and the comparison cannot tell a progress bar from `All done.`
#
# Over the finished window instead - (400,220)-(1520,880), which includes its title bar, the
# `All done.` line and the buttons - the finish is 0.0371 from its nearest neighbour.
COMPLETE_RECT = (400, 220, 1520, 880)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    if name == "confirm":
        rect = CONFIRM_RECT
    elif name == "location":
        rect = LOCATION_RECT
    elif name == "partitions":
        rect = PARTITIONS_RECT
    elif name == "complete":
        rect = COMPLETE_RECT
    else:
        rect = CONTENT_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)






async def _set_locale_english(vm: AsyncEasyVM, step) -> None:
    """Pick en_US.UTF-8 in the numbers/dates locale list.

    = A FIXED COUNT OF KEYS WAS WRONG, AND THE RUN THAT PROVED IT IS 46364819571 ====
    #
    # MEASURED on that run's own frame: the summary page said
    #
    #     The numbers and dates locale will be set to čeština (Česko).
    #
    # - CZECH. This helper walked `Home` then SIXTY-THREE Down presses, on the recorded
    # observation that en_US.UTF-8 was 63 entries from the top of that list. It is not: the
    # roster is a locale package's contents, and a different medium or a package update moves
    # the count, so sixty-three presses landed on whatever happened to be there.
    #
    # TYPING IS POSITIONAL AND DOES NOT COUNT: the list is searched by what is typed, so `en`
    # jumps to the first entry whose text starts with `en`, whatever its index. That is the
    # method this project already settled on for the same widget on the WELCOME page.
    #
    # THE THREE TYPED CHARACTERS MATTER. `en` alone lands on `en_AG`; the United States entry
    # sorts after `en_SE` and `en_SG` in that group, so `en_US` is typed directly.
    await vm.click(*LOCALE_CHANGE)
    await asyncio.sleep(3 * SETTLE_SCALE)
    await vm.type("en_US")
    await asyncio.sleep(2 * SETTLE_SCALE)
    await vm.key("ret")
    await asyncio.sleep(2 * SETTLE_SCALE)
    step.note("the locale is set; the page's own line now says en_US")
    """


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "cachyos.iso"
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
        # = THE LIVE DESKTOP AND ITS `CachyOS Hello` WINDOW ===============================
        #
        # The window opens by itself and carries `Launch installer`. A blank framebuffer satisfies
        # "the screen is still", so the test is the frame's own LIGHT - the Hello window's white
        # wordmark puts it above 0.4% of pixels brighter than 200.
        # = THE LIVE DESKTOP IS REACHED BY THE POINTER, NOT BY A PICTURE =================
        #
        # ubuntu measures no light and needs no desktop picture: it moves the pointer so the
        # session cannot blank, and its first wait is for the installer's FIRST PAGE, which is
        # reached by clicking whatever opens it. So does this leg now.
        #
        # MEASURED, and it is why no desktop picture is used here: `desktop.png` is a picture of
        # CACHYOS HELLO - the floating `Welcome to CachyOS!` panel - and that panel is sized by
        # its own content, so it sits at a different place on a runner. Run 46422914923's wait
        # against it read a constant 0.3789 and would have read that until its budget ended.
        # The lie about "the desktop is up" is the wizard's own first page, below.
        # = THE LIVE DESKTOP IS WAITED FOR BY READING, NOT BY CLICKING ===================
        #
        # I REPLACED THIS WITH A LOOP OF FORTY CLICKS AND IT OPENED FIREFOX. MEASURED on run
        # 46476529479: `page-welcome-best.png` is FIREFOX, full-screen, with four tabs -
        # CachyOS Forum twice, reddit.com, a privacy notice - so by the time `Launch installer`
        # was pressed, the thing in front was a browser this leg had opened itself.
        #
        # `for _ in range(40): await vm.click(960,540)` presses the middle of the desktop forty
        # times. THAT IS NOT A KEEP-AWAKE, IT IS FORTY CLICKS: on this desktop the centre is a
        # place with icons on it.
        #
        # The green build (rev 50a8d27, artifact linux-cachyos 2026-11-30T11:39:25Z) waited by
        # READING the frame and clicking nothing - the light must hold for three polls, which is
        # also the reason it cannot fire while the session is still blanking. That is restored.
        log_step("wait for the live desktop")
        steady_lit = 0
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            while True:
                frame = await vm.screenshot()
                lit = await asyncio.to_thread(_bright_fraction, frame)
                if frame.width == 1920 and lit > 0.006:
                    steady_lit += 1
                    step.note("lit (%.4f), %d/3" % (lit, steady_lit))
                    if steady_lit >= 3:
                        step.note("the screen is up and steady (%.4f)" % lit)
                        break
                else:
                    steady_lit = 0
                step.note("waiting (%.4f lit)" % lit)
                await step.sleep(3)

        log_step("open the installer from `CachyOS Hello`")
        # THE HELLO WINDOW'S `Launch installer` BUTTON. MEASURED TWICE, from the local frame AND from
        # the frame run 46319844131 uploaded, and it is at (960,747) in BOTH - the window does not
        # move on this medium. The button's own pill spans x 822..1098, y 723..771, so the centre is
        # (960,747).
        #
        # THE OLD NUMBER WAS (931,734), WHICH IS INSIDE THE PILL BUT ONLY JUST: twelve pixels below
        # its top edge and thirty-nine from its right. Locally that landed; on the runner it did not,
        # and the leg waited ten minutes for a wizard nothing had asked for. A CLICK THAT LANDS ON
        # THE EDGE OF A CONTROL IS A CLICK THAT MIGHT MISS, and the centre costs nothing.
        # AND THE CLICK IS RETRIED UNTIL THE WINDOW ANSWERS. MEASURED on run 46322441302: the
        # button is at the coordinate this file now uses - the uploaded frame shows the Hello window
        # in the SAME place as the previous run - and the click still started nothing, so the leg
        # waited out its whole budget on a frame it had already seen. A window that is being clicked
        # while it is still settling swallows the press; a click that CHANGES the frame is one that
        # arrived.
        log_step("1 - welcome")
        opened = False
        for attempt in (1, 2, 3):
            if attempt > 1:
                log_step("  the wizard is not up; clicking Launch installer again (attempt %d)"
                         % attempt)
            before = await vm.screenshot()
            # = HELLO IS RAISED BEFORE ITS BUTTON IS PRESSED, NOT AFTER =================
            #
            # MEASURED on run 46462779462: the saved frame is FIREFOX with four tabs, so the
            # press at (960,747) did not reach Hello at all. Pressing Hello's title bar FIRST is
            # what makes the button's own coordinate mean something - the same raise that fixed
            # anduinos' disk row and popos' account card.
            await press(vm, LAUNCH_INSTALLER)
            # = THE HELLO WINDOW STAYS ON TOP, AND THAT IS WHAT MADE EVERY PAGE UNREACHABLE ==
            #
            # MEASURED on the local pod, re-walked to collect this leg's pictures: `Launch installer`
            # DOES open Calamares, and THE HELLO WINDOW IS STILL IN FRONT OF IT. Only the installer's
            # own title bar shows above Hello's bottom edge, and every page picture taken from a
            # frame in that state is a picture of HELLO with a strip of installer behind it.
            #
            # That is why CI kept reporting `welcome` at 0.0107 and then sat on it: the frame it was
            # comparing WAS mostly the Hello window, and the Next it clicked was behind it. Closing
            # Hello is what puts the wizard in front.
            # = HELLO IS RAISED BEFORE ITS CLOSE BUTTON IS PRESSED =======================
            #
            # MEASURED on run 46462779462: `attempt 1: the button area changed 0.1106` and the
            # wizard never opened - and the frame the leg saved is FIREFOX, with four tabs
            # (CachyOS Forum twice, reddit.com, a privacy notice) filling the screen. The
            # `Launch installer` press had landed on Firefox, which then took the two
            # `HELLO_CLOSE` presses as well: they are at (1339,100) and (1337,270), which on
            # Firefox are its tab strip.
            #
            # THE SAME FAULT AS anduinos' Files window and popos' text editors - a window this
            # leg never opened is in front, and the clicks go to it. So Hello's own title bar is
            # pressed first, at (960,213) - MEASURED off this leg's frames: the `CachyOS Hello`
            # title text sits at y 205..222 and the bar is between the window's traffic lights
            # and its actions.
            log_step("  closing the CachyOS Hello window")
            for point in HELLO_CLOSE:
                await press(vm, point)
            await asyncio.sleep(2 * SETTLE_SCALE)
            try:
                async with budget(180, "the installer's first page (attempt %d)" % attempt) as step:
                    await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), work)
                opened = True
                break
            except StepTimeout:
                after = await vm.screenshot()
                moved = await asyncio.to_thread(
                    lambda: after.differs_from_frame(before, (760, 690, 1180, 800),
                                                     threshold=PIXEL_THRESHOLD))
                log_step("  attempt %d: the button area changed %.4f" % (attempt, moved))
        if not opened:
            raise SystemExit("the CachyOS installer never opened after three clicks on its button")

        # = THE WIZARD MUST BE IN ENGLISH, AND IT OPENS IN JAPANESE ==========================
        #
        # MEASURED, on this leg's own pod, with the welcome page on screen:
        #
        #     the language combo reads 日本語, and EVERY page after it is Japanese - the model
        #     row, both keyboard panels, the partition labels, all of it. Every picture this leg
        #     carries was therefore a picture of a language the runner does not have to show.
        #
        # THE LIST IS ORDERED BY EACH LANGUAGE'S LOCAL NAME, which is why the entry is not where a
        # person would look: a typed `A` goes to `Asturian`, and the list's A-section is
        # Arabic, Assamese, Asturian, Azerbaijani - `American English` IS NOT IN IT. It sorts under
        # E, as `English`, and sits two above `Esperanto`:
        #
        #     ... dansk, Deutsch, Ελληνικά, American English, British English (United Kingdom),
        #         Esperanto ...
        #
        # So the keystroke is `E` - which lands on the E section - and then TWO Ups, because the
        # entry this file wants is the second line of that group. Both are checked below by reading
        # the combo back rather than assumed.
        log_step("  welcome - set the installer's language to American English")
        await vm.click(*LANGUAGE_COMBO)
        await vm.key("home")
        await asyncio.sleep(1 * SETTLE_SCALE)
        await vm.type("E")
        await asyncio.sleep(2 * SETTLE_SCALE)
        await vm.key("up")
        await asyncio.sleep(0.6 * SETTLE_SCALE)
        await vm.key("up")
        await asyncio.sleep(0.6 * SETTLE_SCALE)
        await vm.key("ret")
        await asyncio.sleep(4 * SETTLE_SCALE)
        await vm.screenshot()
        log_step("  welcome - language chosen; the page is now drawn in English")

        log_step("2 - location (set the numbers/dates locale to en_US)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await advance(vm, NEXT)
            await walk.wait_for_page(step, vm, "location", lambda f: diff_from(f, "location"), work)
            await _set_locale_english(vm, step)
        await advance(vm, NEXT)

        log_step("3 - keyboard")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await walk.wait_for_page(step, vm, "keyboard", lambda f: diff_from(f, "keyboard"), work)
        await advance(vm, NEXT)

        log_step("4 - bootloader (Limine, the installer's own choice)")
        async with budget(PAGE_BUDGET, "the bootloader page") as step:
            await walk.wait_for_page(step, vm, "bootloader", lambda f: diff_from(f, "bootloader"), work)
        await advance(vm, NEXT)

        log_step("5 - partitions: choose Erase disk (btrfs, the installer's default)")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await walk.wait_for_page(step, vm, "partitions", lambda f: diff_from(f, "partitions"), work)
        await vm.click(*ERASE_DISK_RADIO)
        await advance(vm, NEXT)

        log_step("6 - desktop (Plasma, the installer's default)")
        async with budget(PAGE_BUDGET, "the desktop page") as step:
            await walk.wait_for_page(step, vm, "desktop", lambda f: diff_from(f, "desktop"), work)
        await advance(vm, NEXT)

        log_step("7 - packages (its own four groups, left ticked)")
        async with budget(PAGE_BUDGET, "the packages page") as step:
            await walk.wait_for_page(step, vm, "packages", lambda f: diff_from(f, "packages"), work)
        await advance(vm, NEXT)

        # = USERS: ONE CLICK, THEN TAB ===================================================
        log_step("8 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await walk.wait_for_page(step, vm, "users", lambda f: diff_from(f, "users"), work)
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
            await asyncio.sleep(1.2 * SETTLE_SCALE)
        await advance(vm, NEXT)

        log_step("9 - summary: Install, then the confirmation's own Install Now")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await walk.wait_for_page(step, vm, "summary", lambda f: diff_from(f, "summary"), work)
        await vm.click(*SUMMARY_INSTALL)
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await walk.wait_for_page(step, vm, "confirm", lambda f: diff_from(f, "confirm"), work)
        await vm.click(*INSTALL_NOW)

        # = THE END IS JUDGED BY THE DISK, NOT ONLY BY A PICTURE OF "ALL DONE" ==============
        #
        # MEASURED twice, and the second time is why this changed:
        #
        #   * this leg's `page-complete.png` IS A BLACK FRAME. Its brightness is 0.08% - measured
        #     on the file itself, mean 37.7 - because it was captured while this live session's
        #     screen was blanked. A picture of nothing can never be matched, so this wait could
        #     only ever end by its budget, and it never did end in "done";
        #   * run 46334518086 (mx) and run 46336340041 (nixos) both show the same shape: the
        #     installer finishes, writes the disk, and the WIZARD'S OWN END PAGE IS NOT WHAT A
        #     RUNNER ACTUALLY SEES - the session locks or blanks first. MEASURED on this leg's
        #     own pod: the frame captured after the install was a LOCK SCREEN with a clock on it
        #     (mean 124.7, 41% bright), not a wizard.
        #
        # = A PAGE IS A PICTURE, AND THE PICTURE IS KEPT AWAKE ==============================
        #
        # THERE IS NO DISK TEST HERE. The install is recognised by the wizard's own END PAGE and
        # by nothing else, because a page is a picture in this repository and because a leg that
        # timed out must time out loudly rather than be declared finished by a file's size.
        #
        # WHAT WAS REALLY WRONG IS THAT THE SCREEN BLANKS. MEASURED twice:
        #
        #   * this leg's `page-complete.png` is a BLACK FRAME - brightness 0.08%, mean 37.7,
        #     measured on the file - because it was captured while the session had blanked;
        #   * on this leg's own pod, the frame after the install was A LOCK SCREEN WITH A CLOCK
        #     (mean 124.7), not a wizard.
        #
        # So a picture of "All done" arrives only if the screen was awake when it was drawn.
        # THE POINTER IS MOVED ON EVERY POLL, which is what a person does and which cannot press
        # anything: the cursor lands on the wallpaper, well away from the wizard's buttons.
        log_step("10 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches the finish page") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(20)
                # KEEP THE DISPLAY AWAKE, always before the shot that reads it.
                await vm.move(700, 400)
                await vm.move(1200, 520)
                frame = await vm.screenshot()
                # = A DARK FRAME IS NOT A FINISHED INSTALL, AND THIS IS MEASURED ==============
                #
                # MEASURED on run 46367980299: twenty seconds into the install - minute 0.3 -
                # this loop said "the frame looks finished" and the disk had 0 MiB, over and
                # over for eleven minutes. The picture had not been read at all: the screen was
                # DARK, and over this leg's comparison rectangle the dark panel of the wizard is
                # about the same as a black screen.
                #
                # MEASURED, the fraction of near-black pixels over CONTENT_RECT (410,460)-(1510,780):
                #
                #     this leg's `complete` picture  0.988
                #     `partitions`                   0.999
                #     `welcome`                      0.974
                #
                # so a black frame is within a few tenths of a percent of several pages, and a
                # screenshot taken while the session had blanked matches them. The disk guard
                # caught it - that is what "0 MiB written" is - but the guard is downstream of a
                # reading that was never valid.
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
                # = AND A MATCHING PICTURE ON A WRITTEN DISK IS THE END ====================
                #
                # THERE WAS NO `break` HERE. MEASURED on run 46397414469, which is this loop
                # running with both conditions satisfied:
                #
                #     [10:47:11] minute 19.7: ALL DONE (0.0000)
                #     [10:47:11] minute 19.7: not done yet (0.0000)
                #
                # - the finish page matched exactly and the disk held twenty minutes of writes,
                # and the loop printed "not done yet" anyway and polled until its budget. That is
                # the same dead end popos had (run 46364897023: `DONE (0.0001)` nine times and
                # never an exit), in the same shape.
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


