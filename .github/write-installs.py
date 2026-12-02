#!/usr/bin/env python3
"""Write a walkthrough's `install.py` from the PIXEL architecture `ubuntu/steps/install.py` proved.

= WHY A GENERATOR, AND WHY FROM UBUNTU ============================

    ubuntu's leg is CI-green with a rule that reads: A PAGE IS A PICTURE. `wait_for_page` screenshots,
    compares ONE reference PNG of the dialog, prints the difference every poll, and returns the moment
    the difference is at or under 0.01. The only way it stops is a `budget(...)` expiring. No OCR
    decides a page, and no click is sent twice.

    THAT RULE IS THE SAME FOR EVERY DISTRIBUTION. What differs is only: the qemu argv, the disk size,
    the ordered list of page picture names, and the clicks between them. So the rule is written once
    here, and each leg supplies its own four things.

= WHAT EACH LEG MUST PROVIDE TO `write()` =======================

    distro     the directory name
    machine    the `-machine` value from the walk's `boot`
    args       the walk's `argv`, verbatim (with `file=<iso>` / `file=disk.qcow2` placeholders)
    disk_gb    the walk's `size`
    iso        the file name the workflow pulls
    pages      [(name, [clicks]) ...] in order - `name` is `reference/page-<name>.png`, and `clicks`
               are the points to click ON THAT PAGE before moving on

A PAGE WITH NO CLICKS IS JUST WAITED FOR, and its `Next` is at `next`. A page whose clicks differ
(the account form, the disk selection) lists them, and the generator writes them in order.

BECAUSE THE REFERENCE PICTURES COME FROM A PASSED RUN, a leg generated before its first run has an
EMPTY `reference/` and its script cannot run. `--check` reports that instead of writing a file that
would wait ninety seconds for a picture that does not exist.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

TEMPLATE = '''#!/usr/bin/env python3
"""{distro} — the installer, driven by PICTURES of its own pages.

= THE RULE, AND IT IS ubuntu's =========================================================

    A PAGE IS A PICTURE. `wait_for_page` screenshots, compares ONE reference PNG of the installer's
    dialog, prints the difference every poll, and returns when it is at or under {threshold}. THE ONLY
    WAY THIS FILE STOPS IS A `budget(...)` EXPIRING - there is no click count, no "the picture moved
    away", no OCR reading a page's words.

    MEASURED, and this is why OCR is gone: on nixos (run 46223488951) a page was identified by the
    words it carried, the login page carried the same word as the users page, and the leg stopped one
    page too far. A picture cannot mean two things.

= THE PAGES, IN THE ORDER THIS INSTALLER SHOWS THEM =====================================

    {page_list}

    EACH `page-*.png` IS THE PAGE'S **INITIAL** STATE - the moment it first settled, before any field
    was typed or any radio chosen. A picture of a page mid-operation is not a picture of the page.

= THE FILE SYSTEM IS THIS INSTALLER'S OWN DEFAULT ========================================

    No file system is forced. Whatever this medium preselects is what gets installed, so a page that
    offers btrfs and a page that offers ext4 are both simply accepted.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE; `work` is the shared directory the ISO and disk live in.
STEPS = pathlib.Path(__file__).resolve().parent

MACHINE = {machine!r}

ARGS = ["-machine", MACHINE] + ["-cpu", "Skylake-Client-v4", "-smp", "4"] + [
{args}]

# THE NEXT BUTTON, the point every page's own `Next` is at.
NEXT = {next_point}

BOOT_BUDGET = {boot_budget}
FIRST_PAGE_BUDGET = {first_budget}
PAGE_BUDGET = {page_budget}
INSTALL_BUDGET = {install_budget}

# THE DISK, AT THE WALK'S OWN SIZE.
DISK_GB = {disk_gb}

# THE DIALOG: the installer's window, title bar at the top, its own buttons at the bottom.
# MEASURED on ubuntu's frames: over the WHOLE SCREEN the closest two pages differ by 0.0086, because
# the desktop dominates; over the DIALOG they differ by 0.0236. The top 160 px are excluded because
# the desktop clock ticks there.
PAGE_RECT = {page_rect}

# Same page 0.000, closest different pages 0.024 - so a threshold of {threshold} is half the gap and a
# blinking cursor or a ticking clock cannot trip it.
PAGE_THRESHOLD = {threshold}

# A pixel counts as moved when it changes by this much of full scale.
PIXEL_THRESHOLD = 0.15


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECT, threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE - ONE comparison per poll, printed every time.

    A number falling toward {threshold} says the page is arriving; one that sits still says it is not.
    When the STEP'S BUDGET runs out the leg stops - it does not guess which page it was, because every
    poll already printed how far the screen was from this one.
    """
    while True:
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differ)" % (name, score))
            return
        step.note("waiting for %r (%.4f of the dialog differs)" % (name, score))
        await step.sleep(poll)


async def fill(vm: AsyncEasyVM, point: tuple[int, int], value: str) -> None:
    """Click a field, REPLACE what is in it, and type - the clear is what makes the value the value."""
    await vm.click(*point)
    await vm.key("ctrl+a")
    await asyncio.sleep(1)
    await vm.key("backspace")
    await asyncio.sleep(1)
    await vm.type(value)
    await asyncio.sleep(2)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.qcow2"
    iso = work / {iso!r}
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", {out!r})
    video = work / "install.mp4"
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(ARGS, str(iso), str(disk)),
                        overlay=False, timeout_sec=BOOT_BUDGET)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
{body}
    finally:
        try:
            rec = await vm.stop_recording()
            log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK.
    size_mib = disk.stat().st_size >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (the last logged step is the one to read)"
                         % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB" % (out.name, out.stat().st_size / 2**20))


def _daemon_paths(args, iso: str, disk: str):
    """The walk names `file=x.iso`; the daemon needs the path it can open."""
    out = []
    for a in args:
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                a = "file=" + (iso if "media=cdrom" in a or name.endswith(".iso") else disk) + sep + rest
        out.append(a)
    return out


def _create_disk(path: pathlib.Path, gigabytes: int) -> None:
    import subprocess
    r = subprocess.run(["qemu-img", "create", "-f", "qcow2", str(path), "%dG" % gigabytes],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("qemu-img create: %s" % (r.stderr or r.stdout))
'''


def write(spec: dict, root: pathlib.Path, *, check_only: bool = False) -> int:
    distro = spec["distro"]
    ref = root / distro / "steps/reference"
    missing = [n for n, _ in spec["pages"] if not (ref / ("page-%s.png" % n)).exists()]

    if missing:
        print("SKIP %-11s %d page picture(s) missing: %s"
              % (distro, len(missing), ", ".join(missing[:6])))
        if check_only:
            return 1
        # WRITING A SCRIPT THAT WAITS FOR A PICTURE THAT IS NOT THERE gives a leg that times out on
        # its first page and blames the installer. Refuse instead, and say which pictures to cut.
        print("     (cut them from this leg's own recording with .github/cut-pages.py)")
        return 1

    page_list = "\n    ".join("%d. %-14s %s" % (i, n, ("clicks " + str(c)) if c else "Next")
                              for i, (n, c) in enumerate(spec["pages"], 1))

    body: list[str] = []
    for i, (name, clicks) in enumerate(spec["pages"], 1):
        body.append("        log_step(\"%d - %s\")" % (i, name))
        body.append("        async with budget(FIRST_PAGE_BUDGET if %d == 1 else PAGE_BUDGET,"
                    " \"the %s page\") as step:" % (i, name))
        body.append("            await wait_for_page(step, vm, %r)" % name)
        for c in clicks:
            if c[0] == "click":
                body.append("            await vm.click(%d, %d)" % (c[1], c[2]))
                body.append("            await asyncio.sleep(%g)" % (c[3] if len(c) > 3 else 2))
            elif c[0] == "fill":
                body.append("            await fill(vm, (%d, %d), %s)" % (c[1], c[2], c[3]))
        if i < len(spec["pages"]):
            body.append("            await vm.click(*NEXT)")
        body.append("")

    src = TEMPLATE.format(
        distro=distro, threshold=spec.get("threshold", 0.01),
        page_list=page_list, machine=spec["machine"],
        args="\n".join("    " + ", ".join(repr(a) for a in argv) + "," for argv in spec["args"]),
        next_point=tuple(spec["next"]), boot_budget=spec.get("boot_budget", 10 * 60),
        first_budget=spec.get("first_budget", 5 * 60), page_budget=spec.get("page_budget", 90),
        install_budget=spec.get("install_budget", 25 * 60),
        page_rect=tuple(spec.get("page_rect", (470, 160, 1450, 930))),
        disk_gb=spec["disk_gb"], iso=spec["iso"], out=spec["out"], body="\n".join(body).rstrip())

    import ast
    ast.parse(src)
    if check_only:
        print("ok   %-11s %d pages" % (distro, len(spec["pages"])))
        return 0
    (root / distro / "steps/install.py").write_text(src)
    print("ok   %-11s %d pages -> %s/steps/install.py" % (distro, len(spec["pages"]), distro))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="write-installs.py")
    ap.add_argument("--spec", required=True, help="a JSON file of leg specifications")
    ap.add_argument("--check", action="store_true", help="only report what is missing")
    ap.add_argument("--root", default=".")
    a = ap.parse_args(argv)
    specs = json.loads(pathlib.Path(a.spec).read_text())
    root = pathlib.Path(a.root)
    bad = 0
    for spec in (specs if isinstance(specs, list) else specs["legs"]):
        bad += write(spec, root, check_only=a.check)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())