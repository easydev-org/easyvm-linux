#!/usr/bin/env python3
"""RE-CUT A LEG'S REFERENCE PICTURES FROM ITS OWN CI RECORDING.

= WHY THIS EXISTS =====================================================================

Every geometry workaround in this repository - nixos' SUMMARY_RECT and LOCATION_RECT, ubuntu's
TIMEZONE_RECT, manjaro's page rectangles, pearos' two, zorin's title-row comparison - exists for
one reason: THE PICTURES WERE CUT SOMEWHERE OTHER THAN THE RUNNER. A picture cut on a pod carries
that pod's locale (`日本語（日本）` on nixos' location page), that pod's timezone (Asia/Tokyo), or
that pod's window geometry (a title bar 16 rows higher). None of those can match a runner, so a
rectangle was drawn around them, and the rectangle now hides whatever else lives in that rectangle.

Cut from the leg's OWN recording, a picture is of the machine that runs the leg, and the rectangle
can be deleted instead of maintained.

= HOW IT WORKS, AND THE ONE THING THAT IS NOT OBVIOUS =================================

The recording is 1920x1080 - the size the comparisons use (MEASURED with `ffprobe` on b962207's
ubuntu recording: width=1920, height=1080). So a frame IS a valid reference, with no resampling.

Each page is found by the leg's OWN `diff_from`: every frame is compared against the current
`page-<name>.png`, and the BEST frame is kept. That is the same measurement the walkthrough makes,
so "the frame where this page reads 0.0000" is the frame the wait itself accepted.

THE PICTURE MUST BE THE PAGE'S FIRST APPEARANCE, BEFORE ANY CLICK ON IT. Taking the best-scoring
frame satisfies that by construction: no click has happened on a page before the wait that found
it, so the best frame is the page as it arrived. (A picture taken after a click is what made
cachyos' old `page-disk.png` show a selected radio the wait could never see.)

=A USAGE THAT DOES NOT NEED THE VIDEO, WHEN THERE IS ONE ===============================

    python3 tools/recut-references.py <leg> <recording.mp4 or frames dir> [--apply]

    without --apply it only REPORTS, page by page:
        the best frame, its score, and its nearest OTHER page's score at that frame
    with --apply it writes the frame over `page-<name>.png` and prints what changed.

The frame is copied at full resolution; the old picture is saved as `page-<name>.prev.png` so a
re-cut can be undone by one `mv`, and NOT deleted: the difference between the two is the evidence
for which rectangles can now go.
"""

from __future__ import annotations

import argparse
import importlib.util
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent


def _load_leg(leg: str):
    path = HERE / leg / "steps/install.py"
    spec = importlib.util.spec_from_file_location("_recut_" + leg, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _frames(source: pathlib.Path, work: pathlib.Path) -> list[pathlib.Path]:
    """Every frame of the recording, at 1 per second, as pngs beside it."""
    if source.is_dir():
        return sorted(source.glob("*.png"))
    out = work / "frames"
    out.mkdir(parents=True, exist_ok=True)
    existing = sorted(out.glob("f*.png"))
    if existing:
        return existing
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(source),
                    "-vf", "fps=1", str(out / "f%04d.png")], check=True)
    return sorted(out.glob("f*.png"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("leg")
    ap.add_argument("source", help="the leg's install.mp4, or a directory of its frames")
    ap.add_argument("--apply", action="store_true", help="write the frames over the pictures")
    args = ap.parse_args()

    from easyvm import Frame

    leg = args.leg
    mod = _load_leg(leg)
    ref_dir = HERE / leg / "steps/reference"
    pages = sorted(p.stem.replace("page-", "") for p in ref_dir.glob("page-*.png"))
    frames = _frames(pathlib.Path(args.source), HERE / leg / "_recut")
    if not frames:
        print("no frames found from %s" % args.source)
        return 1

    # = TWO PASSES, BECAUSE ONE IS TOO SLOW TO BE RUN ====================================
    #
    # MEASURED: the leg's own `diff_from` takes 0.114 s, so 1059 frames x 20 pages is 40 minutes
    # PER LEG - long enough that it would not be run. The coarse pass downsamples each frame and
    # each picture to 480x270 and compares with plain numpy (about 100x faster); the best three
    # candidates per page are then measured with the LEG'S OWN `diff_from`, which is the number
    # that decides.
    import numpy as np
    from PIL import Image

    def small(path: pathlib.Path):
        return np.asarray(Image.open(path).convert("L").resize((480, 270), Image.BILINEAR),
                          dtype=np.int16)

    refs_small = {name: small(ref_dir / ("page-%s.png" % name)) for name in pages}
    frames_small = {fp: small(fp) for fp in frames}

    candidates = {name: [] for name in pages}   # (coarse score, frame)
    for fp, a in frames_small.items():
        for name, b in refs_small.items():
            v = float((np.abs(a - b) > 38).mean())
            candidates[name].append((v, fp))

    # = THE COARSE PASS IS ALLOWED TO SHORTLIST, NEVER TO CHOOSE =======================
    #
    # MEASURED: a 480x270 downsample of ubuntu's language page scored 0.0000 at f0115, which is
    # the BOOT SPLASH - the shrunken comparison cannot tell a small centred card from a logo on
    # a plain background. With three candidates the true frame (f0180, 0.0000 at full size) was
    # not among them, so a re-cut from this tool would have written a splash screen over a
    # reference picture.
    #
    # So a much wider shortlist is measured at full size - enough that the true frame is in it -
    # and the leg's own `diff_from` still makes the decision. 12 candidates per page is about
    # 12 x 0.114 s x 20 pages = 27 s per leg on top of the coarse pass.
    best = {p: (9.9, None) for p in pages}
    for name in pages:
        for _, fp in sorted(candidates[name])[:12]:
            f = Frame(png=fp.read_bytes(), width=1920, height=1080)
            try:
                score = mod.diff_from(f, name)
            except Exception:
                continue
            if score < best[name][0]:
                best[name] = (score, fp)

    print("%-14s %-8s %-10s %s" % ("page", "score", "nearest", "frame"))
    replaced = 0
    for name in pages:
        score, fp = best[name]
        if fp is None:
            print("%-14s  (no frame compared)" % name)
            continue
        f = Frame(png=fp.read_bytes(), width=1920, height=1080)
        others = sorted((mod.diff_from(f, n), n) for n in pages if n != name)
        near = others[0] if others else (9.9, "-")
        print("%-14s %-8.4f %-10s %s" % (name, score, "%.4f %s" % (near[0], near[1]), fp.name))
        if args.apply and score <= 0.01:
            target = ref_dir / ("page-%s.png" % name)
            shutil.copy(target, ref_dir / ("page-%s.prev.png" % name))
            target.write_bytes(fp.read_bytes())
            replaced += 1
    if args.apply:
        print("\nreplaced %d picture(s); the previous ones are beside them as page-*.prev.png"
              % replaced)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
