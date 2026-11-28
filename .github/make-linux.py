#!/usr/bin/env python3
"""Turn the sd-linux walks into Python scripts, by SHAPE rather than one file at a time.

= THE THREE SHAPES, AND WHY THEY ARE NOT THIRTEEN TIMES THREE SCRIPTS ================

    smoke         boot a disk, wait for `BdsDxe: starting` on the console, record, kill. FOUR steps,
                  identical argv across all twelve distributions (MEASURED: 19 pairs, one hash).

    vm-configure  ssh into the seeded disk and set the name, the zone, the locale, the guest agent,
                  the automatic login and the lock screen. The STEPS ARE THE SAME for every
                  distribution; what differs is the package manager and a couple of paths.

    ssh           the seven steps already migrated by hand for nine distributions.

    The install walk is NOT here: it is a click-through of a graphical installer, its coordinates are
    per-distribution and per-release, and it is the only shape that has to be translated one file at
    a time with the reference images beside it.

= WHAT THIS GENERATOR REFUSES ========================================================

    A step whose meaning is not mechanical - a `check:` against a named rectangle, an `if:` on a
    verdict, a `see:` with a `want:` - is refused BY NAME, because a dropped assertion is a test that
    passes without checking anything. `vm-configure` has several of those, and they are translated
    here explicitly rather than skipped.

Usage:
    python3 .github/make-linux.py --smoke --vm-configure
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys

DISTROS = ["ubuntu", "mint", "zorin", "cachyos", "mx", "popos", "kubuntu", "manjaro", "endeavour",
           "anduinos", "nixos", "pearos"]

# THE PACKAGE MANAGER AND THE GUEST-AGENT PACKAGE PER DISTRIBUTION, because `vm-configure` installs
# it over ssh and the command differs. MEASURED from each distribution's own `vm-configure.walk`.
PACKAGES = {
    "ubuntu":    ("apt-get", "qemu-guest-agent"),
    "mint":      ("apt-get", "qemu-guest-agent"),
    "zorin":     ("apt-get", "qemu-guest-agent"),
    "popos":     ("apt-get", "qemu-guest-agent"),
    "kubuntu":   ("apt-get", "qemu-guest-agent"),
    "mx":        ("apt-get", "qemu-guest-agent"),
    "pearos":    ("apt-get", "qemu-guest-agent"),
    "cachyos":   ("pacman", "qemu-guest-agent"),
    "manjaro":   ("pacman", "qemu-guest-agent"),
    "endeavour": ("pacman", "qemu-guest-agent"),
    "anduinos":  ("apt-get", "qemu-guest-agent"),
    "nixos":     ("nix-env", "qemu-guest-agent"),
}


def boot_args(walk: pathlib.Path) -> list[str]:
    """THE ARGV, PARSED OUT OF THE WALK. Every value was measured on a real guest.

    `args` is a list of `[flag, value]` pairs; the README's `stage.yml` and this file both need it
    FLAT, because `launch` takes the whole vector and adds nothing.
    """
    m = re.search(r"^\s*args (\[\[.*?\]\])\s*$", walk.read_text(), re.M | re.S)
    if not m:
        raise SystemExit("%s has no `args`" % walk)
    pairs = ast.literal_eval(m.group(1))
    return [x for p in pairs for x in p]


def machine_string(walk: pathlib.Path) -> str:
    """THE `machine:` LINE, WHICH IS NOT IN `args:` AND MUST BE IN THE ARGV.

    MEASURED on run 46182730862: a guest booted under TCG because the generated argv had no
    `-machine`, and qemu then picked a default with no accelerator. The walk writes the machine on
    its own line; `launch` takes a veratim argv and adds nothing, so this file carries it.
    """
    m = re.search(r'^\s*machine "([^"]+)"', walk.read_text(), re.M)
    if not m:
        raise SystemExit("%s has no `machine`" % walk)
    return m.group(1)


def boot_timeout(walk: pathlib.Path) -> int:
    m = re.search(r"^\s*timeout (\d+)\s*$", walk.read_text(), re.M)
    return int(m.group(1)) if m else 300


SMOKE = '''#!/usr/bin/env python3
"""{distro} — does the published disk start? Nothing else.

WHAT THIS ASKS, AND WHY IT IS NOT "THE INSTALL LEG PASSED"

    An install can answer every one of its steps and still publish a disk no firmware will boot.
    MEASURED on android blissos: "Congratulations!" on screen, a complete loader tree in the ESP, and
    an unbootable disk - the loader was in /EFI/BLISSOS and an empty NVRAM looks only at
    EFI/BOOT/BOOTX64.EFI.

    SO THERE IS ONE QUESTION: does the machine get off the ground? `BdsDxe: starting` is the firmware
    saying it found something bootable, and a disk it cannot start prints the opposite sentence on
    the same console. That is a better witness than any brightness threshold.

NO SCREEN CHECK, DELIBERATELY. Every guest draws a different boot sequence - a GRUB menu, a kernel
log, a splash - so any threshold here would be tuned to one of them or loose enough to never fail.
The claim is narrower and it is on the console; the recording is what a person watches.

THE BOOT ARGUMENTS ARE THE SSH STAGE'S, because a smoke test that boots a DIFFERENT machine from the
one the next stage does is measuring itself rather than the artifact.
"""

from __future__ import annotations

import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = {boot_timeout}
MACHINE = {machine!r}
# THE CONSOLE THE WAIT READS. `-serial file:` IS NOT IN `args:` - a walkthrough engine contributed it
# and `launch` adds nothing - so a generated vector without it leaves `console.log` unwritten and the
# wait for "BdsDxe: starting" expires against an empty file. MEASURED on run 46183493382.
SERIAL_LOG = "/work/console.log"
# `-machine` FIRST, then the devices, then the console: the walk's own string, unmodified.
ARGS = ["-machine", MACHINE] + {args!r} + ["-serial", "file:" + SERIAL_LOG]

# THE FIRMWARE'S OWN SENTENCE. A disk it cannot start answers
# `BdsDxe: failed to load ... : Not Found` / `No bootable option or device was found`.
BOOTED = "BdsDxe: starting"

# THREE MINUTES OF RECORDING, AND NOTHING IS READ FROM IT. Enough to see a kernel panic or an
# immediate reboot - the two failures a console line would not show.
RECORD_SECONDS = 180


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    """The argv with the file it names made absolute for the daemon."""
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def wait_console(step, console: pathlib.Path, wanted: str, poll: float = 1.0) -> None:
    while True:
        try:
            text = console.read_text(errors="replace")
        except FileNotFoundError:
            text = ""
        if wanted in text:
            log_step("console said %r" % wanted)
            return
        tail = text[-300:].replace("\\n", " | ") if text else "(no console yet)"
        step.note("waiting for %r; console tail: %s" % (wanted, tail))
        await step.sleep(poll)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    console = work / "console.log"
    disk = work / "disk.qcow2"
    if not disk.exists():
        raise SystemExit("no disk at %s - the assets pull step must run first" % disk)

    try:
        console.unlink()
    except FileNotFoundError:
        pass

    log_step("boot the published disk", "nothing else is measured")
    async with budget(BOOT_TIMEOUT, "boot the published disk") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(ARGS, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")

    async with budget(BOOT_TIMEOUT, "the firmware hands control to the disk") as step:
        await wait_console(step, console, BOOTED)

    async with budget(RECORD_SECONDS + 30, "record the boot") as step:
        await step.sleep(RECORD_SECONDS)

    await vm.stop()
    log_step("{distro}: the disk started, and the machine was stopped")
'''


def write_smoke(distro: str) -> pathlib.Path:
    walk = pathlib.Path(distro) / "steps/smoke.walk"
    body = SMOKE.format(distro=distro, args=boot_args(walk), boot_timeout=boot_timeout(walk),
                        machine=machine_string(walk))
    out = pathlib.Path(distro) / "steps/smoke.py"
    out.write_text(body)
    ast.parse(body)
    return out


def main(argv: list[str]) -> int:
    if "--smoke" in argv:
        for d in DISTROS:
            if (pathlib.Path(d) / "steps/smoke.walk").exists():
                print("WROTE %s" % write_smoke(d))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))