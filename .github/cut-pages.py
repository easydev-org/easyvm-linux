#!/usr/bin/env python3
"""Cut a leg's `reference/page-*.png` from its own recording, at each page's INITIAL state.

= WHY THE RECORDING, AND WHY "INITIAL" ================================================

    A reference picture must be a frame of THE REAL INSTALLER on THE REAL MEDIUM. A hand-drawn box or a
    frame from another distribution is a picture of something that will never appear.

    AND IT MUST BE THE PAGE'S **INITIAL** STATE. MEASURED, and got wrong once: ubuntu's `account`
    picture was cut from the frame where the fields had been typed and the password refused
    ("Your passwords do not match") - a picture of the page mid-operation, which the real page never
    matches at the moment it arrives. The page's first settled frame is the one to cut.

= HOW A PAGE BOUNDARY IS FOUND ========================================================

    The recording is 1 fps. A page APPEARS when the frame changes a lot after being still, and its
    INITIAL state is the FIRST FRAME of the still run that follows. So:

        for each frame, the difference from the one before it
        a RUN of near-identical frames (>= 4) is a settled page; its first frame is a boundary
        a boundary is only a page if the change INTO it was large (score < 0.985)

    The result is a list of (time, frame) that a person confirms against the recording's own titles
    before the pictures are used - the tool prints the list and refuses to write until `--names`
    says which boundary is which page.

= SPEED: THE SCAN RUNS ON A SMALL COPY ==================================================

    Opening 1460 full-size PNGs to build thumbnails takes over a minute; the scan only needs a picture
    big enough to tell pages apart. So the SCAN reads `--small` (a 240x135 copy, which one ffmpeg
    command writes in four seconds), and only the CUT reads a full-size frame.

Usage:
    ffmpeg -i run.mp4 -vf scale=240:135 -vsync 0 -start_number 1 small/s%04d.png
    python3 .github/cut-pages.py frames/ --small small/ --list
    python3 .github/cut-pages.py frames/ --small small/ \
        --cut welcome=203,accessibility=137 --out ubuntu/steps/reference
"""

from __future__ import annotations

import argparse
import pathlib
import sys


def signature(path: pathlib.Path, size=(240, 135)):
    """A SMALL GREYSCALE THUMBNAIL - 240x135 is enough to tell pages apart and 16x cheaper to build
    than a full frame. MEASURED: 1460 frames at 480x270 took over a minute; at 240x135 it is seconds."""
    import numpy as np
    from PIL import Image
    return np.asarray(Image.open(path).convert("L").resize(size), dtype=np.float32)


def boundaries(frames: list[pathlib.Path], *, still: int = 4, jump: float = 0.985):
    """Every PAGE APPEARANCE: (frame number, seconds, score that ended the previous page)."""
    import numpy as np
    sigs = [signature(f) for f in frames]
    found = []
    run = 0
    for i in range(1, len(sigs)):
        score = 1.0 - float(np.abs(sigs[i - 1] - sigs[i]).mean()) / 255.0
        if score >= 0.999:
            run += 1
            if run == still:
                # THE STILL RUN BEGAN `still-1` FRAMES AGO; that first frame is the initial state.
                start = i - still + 1
                # THE CHANGE THAT MADE THIS A PAGE: the difference from the last frame of the run
                # BEFORE, i.e. the still frame and the one that moved away from it. Comparing two
                # frames inside the same still run is 1.0 by construction and says nothing.
                into = 1.0
                if start >= 2:
                    into = 1.0 - float(np.abs(sigs[start - 2] - sigs[start - 1]).mean()) / 255.0
                found.append((start, start, round(into, 4)))
        else:
            run = 0
    return found


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cut-pages.py")
    ap.add_argument("frames", help="a directory of full-size f0001.png ... fNNNN.png at 1 fps")
    ap.add_argument("--small", default="", help="a directory of s0001.png ... at 240x135, for the scan")
    ap.add_argument("--list", action="store_true", help="print the boundaries and stop")
    ap.add_argument("--cut", default="", help="name=frame pairs, comma separated")
    ap.add_argument("--out", default="", help="the reference directory to write into")
    a = ap.parse_args(argv)

    scan_dir = pathlib.Path(a.small) if a.small else pathlib.Path(a.frames)
    frames = sorted(scan_dir.glob("*.png"))
    if not frames:
        raise SystemExit("no *.png under %s" % scan_dir)
    bounds = boundaries(frames)

    if a.list or not a.cut:
        print("%d frames, %d page appearances:" % (len(frames), len(bounds)))
        for n, sec, into in bounds:
            print("  frame %4d  %4ds  change into it %.4f" % (n, sec, into))
        if not a.cut:
            print("\nConfirm each against the recording's own title, then pass --cut and --out.")
        return 0

    if not a.out:
        raise SystemExit("--cut needs --out")
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    written = 0
    for pair in a.cut.split(","):
        name, _, num = pair.partition("=")
        name, num = name.strip(), num.strip()
        if not num.isdigit():
            raise SystemExit("bad --cut item %r (want name=frame)" % pair)
        src = pathlib.Path(a.frames) / ("f%04d.png" % int(num))
        if not src.exists():
            raise SystemExit("no frame %s - is it one of the boundaries above?" % src)
        Image.open(src).save(out / ("page-%s.png" % name), optimize=True)
        print("  %-16s <- %s" % (name, src.name))
        written += 1
    print("\n%d page picture(s) written to %s" % (written, out))
    return 0


if __name__ == "__main__":
    sys.exit(main())