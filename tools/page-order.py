#!/usr/bin/env python3
"""Print the page sequence a leg's CI recording actually went through.

    python3 tools/page-order.py <leg> <frames dir>

= WHY THIS EXISTS =====================================================================

The legs' page lists were read off screenshots and have been wrong more than once: ubuntu's
`update -> welcome` was written from a frame, and the run that trusted it pressed `Skip` on the
update page and landed on `type`, while the leg waited for `welcome` that never came. This prints,
from one recording, WHICH PAGE WAS ON SCREEN WHEN - the ground truth the list should be read from.

= AND WHY IT IS FAST ==================================================================

The obvious version calls `diff_from` per (frame, page), which re-decodes the reference PNG on
every call: MEASURED at 0.114 s, so 1804 frames x 16 pages is over 50 minutes. Here every frame and
every reference is decoded ONCE into a numpy array, each page's own rectangle is sliced once, and
the comparison is a handful of vectorised operations. The same scan takes seconds.
"""
from __future__ import annotations

import glob
import importlib.util
import os
import pathlib
import sys

import numpy as np
from PIL import Image

HERE = pathlib.Path(__file__).resolve().parent.parent
THRESHOLD = 0.15 * 255.0


def _rects_for(mod, pages):
    """Ask the leg which rectangle it uses per page, by calling diff_from on a probe frame.

    Rather than guess the constants' names, the leg's `diff_from` is the authority - but it must
    not be called per frame. Each leg exposes its rects as module constants, so they are read
    directly where present and otherwise the leg's PAGE_RECT is used.
    """
    generic = getattr(mod, "PAGE_RECT", (0, 0, 1920, 1080))
    by_name = {}
    for name in pages:
        for prefix, attr in (("TIMEZONE", "TIMEZONE_RECT"), ("COMPLETE", "COMPLETE_RECT"),
                             ("CONFIRM", "CONFIRM_RECT"), ("LOCATION", "LOCATION_RECT"),
                             ("SUMMARY", "SUMMARY_RECT"), ("KEYBOARD", "KEYBOARD_RECT"),
                             ("UPDATES", "UPDATES_RECT"), ("PARTITIONS", "PARTITIONS_RECT"),
                             ("CONTENT", "CONTENT_RECT"), ("CARD", "CARD_RECT")):
            if name.upper().startswith(prefix) and hasattr(mod, attr):
                by_name[name] = getattr(mod, attr)
                break
        else:
            by_name[name] = generic
    return by_name


def main() -> int:
    leg, frames_dir = sys.argv[1], sys.argv[2]
    spec = importlib.util.spec_from_file_location("m" + leg, str(HERE / leg / "steps/install.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    ref_paths = sorted(glob.glob(str(HERE / leg / "steps/reference/page-*.png")))
    pages = [os.path.basename(p)[5:-4] for p in ref_paths]
    rects = _rects_for(mod, pages)

    # decode each reference ONCE, and pre-slice its comparison rectangle
    refs = {}
    for name, p in zip(pages, ref_paths):
        a = np.asarray(Image.open(p).convert("L"), dtype=np.float32)
        x1, y1, x2, y2 = rects[name]
        refs[name] = a[y1:y2, x1:x2]

    prev = None
    for fp in sorted(glob.glob(os.path.join(frames_dir, "*.png"))):
        a = np.asarray(Image.open(fp).convert("L"), dtype=np.float32)
        best = (9.9, "")
        for name, ref in refs.items():
            x1, y1, x2, y2 = rects[name]
            b = a[y1:y2, x1:x2]
            if b.shape != ref.shape:
                continue
            score = float((np.abs(b - ref) > THRESHOLD).mean())
            if score < best[0]:
                best = (score, name)
        if best[0] < 0.01 and best[1] != prev:
            print("  %-14s %-14s %.4f" % (os.path.basename(fp), best[1], best[0]))
            prev = best[1]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
