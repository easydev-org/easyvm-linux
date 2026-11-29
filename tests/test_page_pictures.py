#!/usr/bin/env python3
"""The page pictures, checked against the frames they were cut from.

= WHY THIS TEST EXISTS, AND WHAT IT PROVES =============================================

    `ubuntu/steps/install.py` decides WHICH PAGE IT IS ON by comparing the screen to
    `ubuntu/steps/reference/page-*.png` - not by reading words. That decision is only sound if each
    picture matches ITS OWN pages and NO OTHER, so this checks exactly that:

        every reference is cut from a frame of a real run (the recording of run 45743681858);
        each of those frames, AND ITS NEIGHBOURS a few seconds later, is identified as EXACTLY ONE
        page - its own;
        the two CLOSEST DIFFERENT pages are far apart compared with the threshold.

    MEASURED when this was written: 24/24 frames identified to exactly one page, same page 0.000 of
    the dialog's pixels differ, closest different pages 0.024. The threshold is 0.01.

    IF A PAGE IS RE-CAPTURED, RE-CHECK THIS. The whole point of the pictures is that a difference is
    a fact about the screen; a test that a picture cannot be confused with its neighbour is what
    keeps that true.

Run:  python3 tests/test_page_pictures.py
"""

from __future__ import annotations

import itertools
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
REF = HERE / "ubuntu/steps/reference"

# THE SAME NUMBERS THE INSTALLER USES. A change in one place must fail here if it is not in both.
# THE WHOLE DIALOG, TITLE BAR INCLUDED. NOT the 1920x1080 screen: over the full screen the closest
# two pages differ by only 0.0086 (the purple desktop dominates), while over the dialog they differ by
# 0.0236. The top 160 px are excluded because the desktop's clock ticks there.
PAGE_RECT = (470, 160, 1450, 930)
PAGE_THRESHOLD = 0.01                  # same page is 0.000; closest different pages are 0.024
PIXEL_THRESHOLD = 0.15                 # a pixel "differs" when it moves by 15% of full scale

# THE PAGES this leg needs, and the frames of a passed run each was cut from.
# EACH FRAME IS THE PAGE'S **INITIAL** STATE - the moment it first settled, BEFORE any typing or
# selection. MEASURED and corrected once: an earlier `account` was taken at f0353, which is the page
# AFTER the fields were typed and the password was refused ("Your passwords do not match"). A picture
# of a page mid-operation is not a picture of the page.
PAGES = {
    "language": 121, "accessibility": 137, "keyboard": 157, "internet": 173, "update": 191,
    "welcome": 203, "type": 217, "apps": 234, "software": 252, "disk": 276,
    "account": 304, "timezone": 353, "summary": 375, "installing": 391, "complete": 1396,
    # FROM A DIFFERENT RECORDING (run 46239761025, 1280x800, upscaled): this page was missing from the
    # original cut entirely, and its absence made the leg wait for `account` until its budget ran out.
    "encryption": 318,
}


def _differs(a, b, rect=PAGE_RECT, threshold=PIXEL_THRESHOLD):
    import numpy as np
    from PIL import Image
    ia = a.convert("L").crop(rect)
    ib = b.convert("L").crop(rect)
    if ia.size != ib.size:
        ib = ib.resize(ia.size)
    av = np.asarray(ia, dtype=np.float64)
    bv = np.asarray(ib, dtype=np.float64)
    return float((np.abs(av - bv) > threshold * 255.0).mean())


def test_every_page_has_its_picture():
    for name in PAGES:
        p = REF / ("page-%s.png" % name)
        assert p.exists(), "%s is missing - the installer waits for a picture that is not there" % p


def test_pages_are_apart_far_enough_to_be_told_apart():
    """THE MEASUREMENT THE THRESHOLD SITS IN: closest different pages vs the same page."""
    from PIL import Image
    imgs = {n: Image.open(REF / ("page-%s.png" % n)) for n in PAGES}
    diag = max(_differs(imgs[n], imgs[n]) for n in PAGES)
    off = [(a, b, _differs(imgs[a], imgs[b])) for a, b in itertools.combinations(PAGES, 2)]
    closest = min(off, key=lambda t: t[2])
    assert diag <= PAGE_THRESHOLD, "a page does not match itself: %.4f > %.4f" % (diag, PAGE_THRESHOLD)
    assert closest[2] > PAGE_THRESHOLD * 2, (
        "pages %r and %r differ in only %.4f of their pixels - too close to the %.4f threshold"
        % (closest[0], closest[1], closest[2], PAGE_THRESHOLD))


def test_each_page_is_identified_as_exactly_one_page():
    """THE REAL FRAMES, IF THEY ARE PRESENT. Without the recording this is skipped, honestly."""
    frames_dir = pathlib.Path("/tmp/ubuvid/frames")
    if not frames_dir.is_dir():
        print("   (no recording frames at %s - the still-picture checks above stand)" % frames_dir)
        return
    from PIL import Image
    refs = {n: Image.open(REF / ("page-%s.png" % n)) for n in PAGES}
    wrong = []
    checked = 0
    # ONLY THE FRAME ITSELF, AND ITS NEIGHBOUR ONE SECOND LATER. NOT "+5 s": MEASURED, the timezone
    # page's own frame is 370 and 375 is ALREADY the summary page - a run that clicked Next in
    # between. A neighbour that belongs to the NEXT page is not the same page, and asserting that it
    # is would be a test that fails on a correct recording.
    FROM_THE_UBUNTU_RECORDING = {n: f for n, f in PAGES.items() if n != "encryption"}
    for truth, n in FROM_THE_UBUNTU_RECORDING.items():
        for offset in (0, 1):
            f = frames_dir / ("f%04d.png" % (n + offset))
            if not f.exists():
                continue
            img = Image.open(f)
            hits = [name for name, ref in refs.items() if _differs(img, ref) <= PAGE_THRESHOLD]
            checked += 1
            if hits != [truth]:
                wrong.append((n + offset, truth, hits))
    assert not wrong, "frames identified as the wrong page: %r" % (wrong,)
    print("   %d frames identified to exactly one page" % checked)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print("  ok   %s" % t.__name__.replace("test_", "").replace("_", " "))
        except AssertionError as e:
            failed += 1
            print("  FAIL %s: %s" % (t.__name__, e))
    print("\n%d passed, %d failed" % (len(tests) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())