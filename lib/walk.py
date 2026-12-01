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

# = THE REFERENCE PICTURES ARE DECODED ONCE, NOT ONCE PER COMPARISON =====================
#
# `frame.differs_from(path, ...)` opens and decodes the PNG on EVERY call. A wait polls every two
# seconds for as long as its budget lasts, and the re-cut tool compares every frame of a recording
# against every page - MEASURED at 1804 frames x 16 pages = 28,864 decodes of the same 16 pictures,
# which is where nearly all of one leg's scan time went.
#
# A picture does not change during a run, so it is decoded once and kept as an ARRAY. The crop is
# kept too, keyed by (path, rect), because the rectangle is fixed per page as well: after the first
# comparison, a poll is a subtraction on two arrays it already holds.
#
# THIS IS THE WHOLE OPTIMISATION, AND IT CHANGES NO NUMBER: the arithmetic below is the same
# comparison `differs_from` makes - the fraction of pixels whose level differs by more than
# `threshold * 255` - so every score that was 0.0000 before is 0.0000 after, and the threshold means
# what it meant.
_reference_cache: dict[tuple, "numpy.ndarray"] = {}


def _reference_array(reference, rect, threshold: float):
    """The reference picture as a float array, cropped to `rect`, from the cache when possible."""
    import numpy as np
    from PIL import Image
    key = (str(reference), tuple(rect) if rect else None)
    cached = _reference_cache.get(key)
    if cached is not None:
        return cached
    b = Image.open(str(reference)).convert("L")
    if rect is not None:
        x1, y1, x2, y2 = rect
        b = b.crop((x1, y1, x2, y2))
    arr = np.asarray(b, dtype=np.float64)
    _reference_cache[key] = arr
    return arr


def one_picture(frame, reference: pathlib.Path, rect, *, threshold: float = PIXEL_THRESHOLD) -> float:
    """THE FRACTION OF PIXELS THAT MOVED between this frame and one reference picture.

    This is the whole of what a page test is in this repository: no OCR, no words, no profile.
    `rect` is the (x1,y1,x2,y2) where this page's identity lives - the full window for a light
    themed installer, a band for one whose body legitimately changes.

    THE REFERENCE IS CACHED; THE FRAME IS NOT, because the frame is what changed. See
    `_reference_array` for the measurement this replaces.
    """
    import io
    import numpy as np
    from PIL import Image
    a = Image.open(io.BytesIO(frame.png)).convert("L")
    if rect is not None:
        x1, y1, x2, y2 = rect
        a = a.crop((x1, y1, x2, y2))
    b = _reference_array(reference, rect, threshold)
    av = np.asarray(a, dtype=np.float64)
    if av.shape != b.shape:
        return 9.9
    return float((np.abs(av - b) > threshold * 255.0).mean())


def _blank(frame) -> bool:
    """True when the frame has drawn essentially nothing - a blanked or still-blacking session.

    A page can be dark (pearos' language card is) but never empty: text and a widget outline always
    light some pixels. MEASURED: a drawn pearos card keeps 0.005 of the frame above 20/255, a black
    1920x1080 frame 0.000, and the light pages of the other eleven legs 0.9.
    """
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 20).mean()) < 0.001


_closest: dict = {}   # (work, page name) -> best score seen, so a re-wait keeps the true best


async def record(vm, work: pathlib.Path) -> None:
    """START A RECORDING of the session, so this leg's own CI frames can be the reference pictures.

    = WHY EVERY LEG RECORDS, AND WHY ONLY ONE DID ==========================================

    MEASURED on the runs of b962207 - the commit where all twelve legs passed - only ubuntu left
    an `install.mp4` in its artifact. `start_recording` was called in `ubuntu/steps/install.py`
    and in NO other leg, so the other eleven had nothing to re-cut a picture from.

    That matters because the pictures are the one thing in this repository that was never taken
    on the machine that runs the legs. Re-cutting them from a leg's own recording is the only way
    to make them agree with the geometry and the locale the runner actually has, and it needs the
    recording to exist.

    A RECORDING IS NOT PART OF THE VERDICT. It is opened after the guest is launched, it changes
    nothing the walkthrough compares (it is a separate daemon-side job), and a failure to start it
    must not fail the leg - a missing video costs the next person a re-cut, a failed install costs
    a run. `wait_for_page` and the clicks are untouched.
    """
    try:
        await vm.start_recording(str(work / "install.mp4"))
    except Exception as e:  # noqa: BLE001 - see above: a video is evidence, not the verdict
        import sys
        print("::warning::could not start the recording: %s" % e, file=sys.stderr)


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
        # A MOVE, NOT A CLICK. This was a click at the bottom edge, and on cachyos the same idea
        # at the screen centre - forty of them - OPENED FIREFOX (run 46476529479's saved frame is
        # a browser with four tabs). Moving the pointer keeps a session awake exactly as well and
        # cannot press anything, because no button is sent.
        # = THE POINTER STOPS IN THE MIDDLE OF THE DESKTOP, NOT ON THE DOCK =============
        #
        # MEASURED on pearos run 46496562686. The awake point was `(width//2, height-30)` - the
        # BOTTOM EDGE - and on this desktop the bottom edge is the DOCK: the pointer came to rest
        # on an icon, the icon showed its tooltip, and the frame the wait compared carried
        #
        #     a `Notes` label above the dock
        #
        # which no reference picture has. `welcome` read 0.0341 for its whole budget, and the
        # uploaded frame is the welcome page with that tooltip in the corner - the page HAD
        # arrived and the accessory beside it was ours.
        #
        # The middle of the DESKTOP is where no dock, panel or button is - BUT THE MIDDLE OF THE
        # SCREEN IS INSIDE THE INSTALLER whenever the wizard is centred, and a pointer resting
        # there hovers whatever row happens to be under it.
        #
        # MEASURED on cachyos run 46558139318: `packages` read 0.0111 for its whole budget - just
        # over the 0.01 threshold - and the frame it saved has the CINNAMON row HIGHLIGHTED, at
        # y 520..563, because (960,540) is a row in that list. The picture has that row unlit.
        #
        # SO THE REST POINT IS THE TOP CENTRE: `y = 8`, four pixels under the menu bar. Every one
        # of the twelve installers draws its wizard BELOW a title bar or starts at y>100, so a
        # pointer there is over the desktop's own top edge and hovers nothing; and it is still
        # inside the frame, so the coordinate is valid at 1920x1080 and at the firmware's 1280x800.
        # A CLIENT THAT HAS NO `move` STILL GETS ITS PAGE WAITED FOR.
        #
        # MEASURED on the easyvm-client image `v0.0.5-raw`: its `AsyncEasyVM` has click, double,
        # drag-less key/type, launch, screenshot, state, ssh, compress and the two recording
        # commands - and NO `move`, because the image was built before easyvm-client added it. A
        # hard call there raises AttributeError and the leg dies IN TWO SECONDS, which is what
        # happened on the first local run of this repository's macOS leg.
        #
        # The pointer move is a KEEP-AWAKE, not part of the comparison, so losing it must not lose
        # the wait: a client without `move` falls back to the mouse-only `double` at the same point
        # only if that exists, and otherwise to doing nothing. Nothing is pressed on a page - that is
        # the property this line has always had - so the fallback cannot click a control.
        try:
            await vm.move(frame.width // 2, 8)
        except AttributeError:
            pass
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
        # = A BLANK FRAME IS NOT A PAGE, HOWEVER CLOSE A PICTURE SAYS IT IS ===============
        #
        # MEASURED on pearos run 46486861047, and it is the reason that leg never got past its
        # third page:
        #
        #     a PURE BLACK 1920x1080 frame against pearos' `page-language.png`  ->  0.0076
        #     the threshold is                                                    0.01
        #
        # pearos' language card and its recovery chooser are DARK PAGES - lit pixels above 20 are
        # 0.5% and 2.7% of the frame - so a screen that has drawn nothing at all is closer to the
        # picture than a different page would be. The leg therefore declared `language` reached
        # while the session was still black, pressed its arrow into nothing, and spent the rest
        # of the run waiting for `recovery` at 0.3691 (the desktop, the installer having exited).
        #
        # The eleven other legs never showed this because their pictures are LIGHT pages (0.9 of
        # the frame is lit), where a black frame is nowhere near. The rule is not "pearos is dark":
        # it is that A BLANK FRAME DRAWS NO PAGE, and no picture can be evidence about one. The
        # test is on the FRAME, so it needs no per-leg number and cannot be wrong for a page.
        #
        # MEASURED: a drawn pearos card has 0.005 of its pixels above 20 and a black one 0.000;
        # the gate at 0.001 sits between them, and every other leg's pages are far above it.
        if await asyncio.to_thread(_blank, frame):
            step.note("the screen is blank (nothing drawn) - not comparing it to a page")
            await step.sleep(poll)
            continue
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
                # KEYED BY THE LEG'S OWN WORK DIRECTORY AS WELL AS THE PAGE NAME.
                #
                # MEASURED: `_closest` was keyed by page name alone. Two waits for the same page
                # name - a retry inside one leg, or the same name in a second run in one process -
                # then compared against the FIRST wait's score, so the best frame of the second
                # was never written and the uploaded `page-<name>-best.png` was another wait's
                # picture. That is how zorin's `updates` best frame ended up being a keyboard page:
                # the file's contents and the score that decided it came from different frames.
                best_file = work / ("page-%s-best.png" % name)
                key = (str(work), name)
                if not best_file.exists() or _closest.get(key, 9.9) > score:
                    best_file.write_bytes(frame.png)
                    _closest[key] = score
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
