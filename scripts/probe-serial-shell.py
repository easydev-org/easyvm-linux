#!/usr/bin/env python3
"""PROVE that a booted Linux disk gives a ROOT SHELL on the serial console.

    python3 scripts/probe-serial-shell.py <leg>            # e.g. ubuntu

= THE QUESTION THIS ANSWERS, AND WHY IT MATTERS ======================================

Writing files into a published disk needs the disk's own filesystem tools: `debugfs` and `mke2fs`
can do it for EXT4 WITHOUT MOUNTING, and nothing here can do it for BTRFS/ZFS/UFS, because this
container has no CAP_SYS_ADMIN and therefore cannot mount them at all.

But every one of those filesystems CAN BE MOUNTED BY THE KERNEL THAT OWNS IT. So the way to
configure a disk of ANY filesystem is to boot it and talk to the guest - and the cheapest channel
that needs no network, no GUI and no file on the disk is the SERIAL CONSOLE.

    -serial file:/work/console.log          what the daemon already does (one way)
    + kernel args  console=ttyS0 init=/bin/sh

If `init=/bin/sh` comes up on ttyS0, the console gets a ROOT SHELL with no login, and a caller can
type the seeder's commands into it. THAT is the thing to prove before any of this is built.

THIS SCRIPT IS A PROBE, NOT A STAGE: it boots, waits for the shell, prints what it saw, and stops.
It writes nothing to the disk and changes nothing under ubuntu/steps.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys

sys.path.insert(0, "/root/easyvm-client")
sys.path.insert(0, "/root/sd-linux")

from easyvm.asyncvm import AsyncEasyVM, budget          # noqa: E402
from easyvm.progress import step as log_step            # noqa: E402

BOOT = 15 * 60
SHELL_WAIT = 5 * 60
PROMPT = "#"          # `init=/bin/sh` gives the plain `#` prompt


async def wait_for_text(step, console: pathlib.Path, want: str, since: int = 0):
    """Return the text after `since` once `want` appears, or None when the step's budget ends."""
    while True:
        try:
            data = console.read_text(errors="replace")
        except FileNotFoundError:
            data = ""
        tail = data[since:]
        if want in tail:
            return tail
        step.note("waiting for %r; console is %d bytes; tail: %r"
                  % (want, len(data), data[-160:].replace("\n", " | ")))
        await step.sleep(2)


async def main() -> int:
    leg = sys.argv[1] if len(sys.argv) > 1 else "ubuntu"
    work = pathlib.Path("/tmp/serial-probe-%s" % leg)
    work.mkdir(parents=True, exist_ok=True)
    iso = work / ("%s.iso" % leg)
    disk = work / "disk.raw"
    if not disk.exists():
        print("need a disk at %s (pull one, or copy a published disk here)" % disk)
        return 2

    # reuse the leg's own boot vector so this measures the same machine
    import importlib.util
    spec = importlib.util.spec_from_file_location("%s_install" % leg,
                                                  "/root/sd-linux/%s/steps/install.py" % leg)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    args = list(mod.install_args(str(disk), str(iso)))
    # THE THREE CHANGES THIS PROBE IS ABOUT, and nothing else:
    #   1  a serial console on ttyS0 with the kernel talking to it
    #   2  init=/bin/sh, so there is a ROOT SHELL instead of a login manager
    #   3  a writable rootfs at boot, because init=/bin/sh does not remount it
    args += ["-append", "console=ttyS0,115200 init=/bin/sh rw"]

    vm = AsyncEasyVM(os.environ.get("EASYVM_DAEMON", "http://127.0.0.1:8080"), timeout=30)
    console = work / "console.log"
    try:
        log_step("boot %s with init=/bin/sh on ttyS0" % leg)
        async with budget(BOOT, "boot") as step:
            await vm.launch(disk=str(disk), args=args, overlay=False, timeout_sec=BOOT)
            step.note("qemu answered")

        async with budget(SHELL_WAIT, "the serial root shell") as step:
            seen = await wait_for_text(step, console, PROMPT)
        if seen is None:
            log_step("NO SHELL", "the console never showed %r" % PROMPT)
            return 1
        log_step("A ROOT SHELL ANSWERED ON ttyS0")
        print("=== console tail ===")
        print(console.read_text(errors="replace")[-1200:])
        return 0
    finally:
        try:
            await vm.stop()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
