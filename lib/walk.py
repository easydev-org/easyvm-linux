"""THE RULES EVERY LEG SHARES - one copy, imported by all twelve.

= WHY THIS EXISTS =====================================================================

Twelve walkthroughs had twelve copies of the same four functions, and they had drifted: a fix
applied to one leg (the pointer that keeps a blanked session awake, the disk floor, the click
that waits for the page) was written again in the next, often differently. MEASURED before this
file existed: `_create_disk` appeared in twelve files with identical bodies, `wait_for_page` in
six different versions, `click_at` in seven identical copies and `diff_from` in eleven.

What is here is what the twelve actually agreed on, measured against their own references. What
is NOT here is what genuinely differs per distro - each installer's own page list, its page
rectangles, its buttons, and its `install_args`. Those stay in the leg's own file, because a
shared guess at them is exactly the kind of invention that made earlier runs fail.

= THE RULES, IN THE ORDER A LEG USES THEM =============================================

    one_picture()    what a page comparison is: the fraction of pixels that moved, over a
                     rectangle, at 1920x1080.

    wait_for_page()  wait until the frame IS this page's picture. ONE comparison per poll, the
                     difference printed every time, and the pointer moved first so a session
                     that blanks cannot hide the page the wait is looking for.

    type_into()      click a field, replace its contents, type. The clear is not decoration -
                     these installers pre-fill the name fields from the live session.

    create_disk()    a sparse raw disk, made host-side, because it is a file and not a machine.

= THE PIECES THAT STAY PER LEG, AND WHY ===============================================

    install_args()   the qemu vector. Five different shapes across twelve legs, and each one is
                     this installer's own media and disk wiring.

    run()            the page list and the buttons. This is the leg's whole content.

    PAGE_RECT /      where each page's identity lives in the frame. MEASURED per leg: pearos is
    PAGE_RECTS       a dark full-screen theme, mx has a progress bar at the top, manjaro's
                     location page carries the runner's own time zone. A shared rectangle would
                     be wrong for eleven of them.
"""

from __future__ import annotations

import asyncio
import pathlib
import subprocess

# THE THRESHOLD IS THE SAME EVERYWHERE, AND IT IS ONE NUMBER.
#
# A page matches when no more than this fraction of its rectangle moved. MEASURED across the
# twelve legs: the same page matches itself at 0.0000, and the closest two DIFFERENT pages of any
# leg are 0.0186 or more - so 0.01 separates them everywhere.
PAGE_THRESHOLD = 0.01

# A PIXEL COUNTS AS MOVED WHEN ITS LEVEL CHANGES BY MORE THAN THIS FRACTION OF FULL SCALE.
#
# 0.15 is what every leg measured with: two frames of the same page differ by anti-aliasing on a
# few thousand pixels, and a threshold below that counts repaint noise as a page change.
PIXEL_THRESHOLD = 0.15

def one_picture(frame, reference: pathlib.Path, rect, *, threshold: float = PIXEL_THRESHOLD) -> float:
    """THE FRACTION OF PIXELS THAT MOVED between this frame and one reference picture.

    This is the whole of what a page test is in this repository: no OCR, no words, no profile.
    `rect` is the (x1,y1,x2,y2) where this page's identity lives - the full window for a light
    themed installer, a band for one whose body legitimately changes.
    """
    return frame.differs_from(str(reference), rect, threshold=threshold)


_closest: dict = {}


async def wait_for_page(step, vm, name: str, diff, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE - one comparison per poll, printed every time.

    `diff` IS THE LEG'S OWN COMPARISON: `lambda frame: one_picture(frame, ref, rect)`, or a call
    to a function of its own when a page needs more than one rectangle. That is the only thing a
    leg has to supply, and it is the only thing that legitimately differs.

    THE POINTER MOVES BEFORE EVERY SCREENSHOT. MEASURED on pearos run 46426659587: a first-page
    wait read a constant 0.0560 for its whole 900-second budget and the frame it uploaded had a
    MEAN OF 0.1 - a completely black screen. A blanked session draws no page, so no picture can
    match it however long the wait runs. The click is at the bottom edge of the frame, where nothing can be
    pressed. This is ubuntu's own rule, taken from its install loop: "keep the screensaver away
    (a blank is a still frame)".

    THE LOG IS READABLE WHILE IT WAITS: every poll prints how far the frame is from the page
    wanted, so a number falling toward 0.01 says the page is arriving and a still one says it is
    not. WHEN THE BUDGET RUNS OUT THE LEG STOPS - it does not spend more comparisons guessing
    which page it was, because every poll already printed that.
    """
    while True:
        # THE AWAKE POINT IS MEASURED FROM THIS FRAME, NOT FROM A CONSTANT.
        #
        # MEASURED on run 46436108827: the first poll of every leg ran before the guest had
        # switched to 1920x1080, so the frame was the firmware's 1280x800 and a click at y=1050
        # was REFUSED by the daemon - "outside a 1280x800 frame, so this coordinate cannot name a
        # pixel" - and the leg died in nine seconds without ever looking at a page.
        #
        # The bottom edge of whatever frame is on screen is the same place - under every panel and
        # button - at either size, and it is always a valid coordinate.
        frame = await vm.screenshot()
        await vm.click(frame.width // 2, frame.height - 30)
        # = A PAGE MATCH ONLY COUNTS AT 1920x1080 =========================================
        #
        # MEASURED on run 46437775628, pearos 26 seconds in: `language` matched at 0.0237 while
        # the frame was still the FIRMWARE'S 1280x800, and the very next click - a coordinate
        # measured on 1920x1080 - was refused:
        #
        #     EasyVMError: click: pointer to (1340, 846): outside a 1280x800 frame
        #
        # Every reference picture here is 1920x1080, so a "match" at another size compares two
        # differently-sized images - the comparator RESIZES rather than refuses, and the answer
        # means nothing. At 1280x800 the page has not arrived; the guest has not changed mode.
        if frame.width != 1920 or frame.height != 1080:
            step.note("waiting for the 1920x1080 desktop (this frame is %dx%d)"
                      % (frame.width, frame.height))
            await step.sleep(poll)
            continue
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff, frame)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f differs)" % (name, score))
            return
        step.note("waiting for %r (%.4f differs)" % (name, score))
        if work is not None:
            try:
                # THE CLOSEST FRAME IS KEPT, NOT THE LAST ONE.
                #
                # MEASURED on pearos run 46470145947: `recovery` read 0.0417 on the first polls -
                # close enough to be worth looking at - and the frame the leg finally saved read
                # 0.3691, the desktop, because by then the installer had gone. A failure picture
                # of where the leg ENDED is not a picture of where it came closest, and the
                # second is what says whether the page ever arrived.
                best_file = work / ("page-%s-best.png" % name)
                if not best_file.exists() or _closest.get(name, 9.9) > score:
                    best_file.write_bytes(frame.png)
                    _closest[name] = score
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(poll)




async def type_into(vm, point, text: str, settle: float = 1.0, scale: float = 1.0) -> None:
    """Click a field, REPLACE what is in it, then type.

    THE CLEAR IS NOT DECORATION. These installers pre-fill the name fields from the live session,
    so typing without clearing gives `ubuntuVMuser` - and MEASURED on mx, a click that is a few
    pixels off leaves the PREVIOUS field focused, so every later value lands in it. That is how
    `admin1` ended up as the user name on run 46399071857.
    """
    await vm.click(*point)
    await asyncio.sleep(0.4 * scale)
    await vm.key("ctrl+a")
    await asyncio.sleep(0.4 * scale)
    await vm.key("backspace")
    await asyncio.sleep(0.4 * scale)
    await vm.type(text)
    await asyncio.sleep(settle * scale)


async def raise_window(vm, title_bar_point) -> None:
    """Click an installer's TITLE BAR, so the window it belongs to is the one on top.

    = MEASURED ON THREE LEGS, ALL THE SAME FAULT ======================================

        anduinos  run 46460197835   a Files window over the disk row; four presses on the disk
                                    icon selected nothing, and one opened a Network view
        popos     run 46462777484   FOUR STACKED `New document` TEXT EDITORS over the account
                                    card; six cards had matched at 0.0001 before that
        manjaro   run 46462115024   FIREFOX, full-screen, on forum.manjaro.org, where the
                                    location card should have been

    In each case the clicks were going to the window in front and the installer was behind it.
    It does not happen on the pod, because the pod has no such windows open - which is why these
    three legs passed every local test and failed on a runner.

    A TITLE BAR PRESSES NO CONTROL. It is the one place on a window that is guaranteed to carry
    nothing but the window's own actions, and on all three installers it is a wide strip whose
    middle is empty. So this is not a guess at a button; it is the standard way to raise a
    window, and it cannot start an install or leave a page.
    """
    await vm.click(*title_bar_point)
    await asyncio.sleep(1.0)


def create_disk(path: pathlib.Path, gigabytes: int) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file and not a machine.

    THE SIZE IS THE CALLER'S, because it differs per leg (64 for anduinos, 128 for the rest) and
    a shared default would silently change one of them.
    """
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))


# HOW A LEG REACHES THIS FILE. The walkthroughs live at <repo>/<distro>/steps/install.py and are
# run with the repository as the working directory, so the package is two levels up. This is done
# in each leg's own file, in three lines, rather than by installing a package.
#
#     import pathlib, sys
#     sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
#     from lib import walk
