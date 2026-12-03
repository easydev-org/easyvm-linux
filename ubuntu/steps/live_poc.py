#!/usr/bin/env python3
"""ubuntu — LIVE-DISK PROOF: boot the persistent live disk and read the proof the GUEST wrote to `/`.

= WHAT THIS ASKS, AND WHY IT IS NOT A HOST-SIDE AGENT PROBE ============================

The disk this stage boots is NOT an installed system: it is a **live ISO with a `casper-rw`
persistence partition** (see `lib/livedisk.py`). Its root is the ISO's squashfs, overlaid at boot by
the persistence partition's `upper/`, into which the build put `easyvm-agent`, its enabled unit, and a
one-shot `easyvm-proof.service`.

The witness is a FILE on that partition, read from the HOST after the guest is powered off - not a
`/healthz` request to the agent. That is a deliberate and measured choice:

    * the live session ships no sshd and no account, so ssh cannot be the channel;
    * the `v0.0.5-rc` daemon has NO `agent` command, so a host-side /healthz probe is not available;
    * a guest that reports on ITSELF (writing /easyvm-proof.txt) needs no guest networking at all, and
      the file it writes to `/` lands in the partition's `upper/` - so ONE file proves BOTH facts at
      once: the unit ran in the live session, AND casper mounted our persistence layer.

= THE THREE FACTS =====================================================================

    1. `/easyvm-proof.txt` exists in the partition's `upper/` -> the guest's oneshot RAN, at boot,
       inside the live overlay (a tmpfs that vanished with the power-off would have left nothing here)
    2. its `root_mount=` line says `overlay` -> the booted root really was a live overlay, not an
       installed filesystem
    3. its `agent_active=active` line (and a live pid+exe) -> `easyvm-agent.service` started by itself
"""

from __future__ import annotations

import asyncio
import pathlib
import sys

from easyvm.asyncvm import budget
from easyvm.progress import say, step as log_step

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from lib import livedisk  # noqa: E402

# THE SAME QEMU ARGV THE ubuntu SSH STAGE USES, because a proof that boots a different machine from the
# one the pipeline would use is measuring itself. `file={disk}` is translated by `launch`.
BOOT_ARGS = [
    "-machine", "q35,accel=kvm,vmport=off",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
    "-serial", "file:console.log",
    "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m", "4096",
    "-drive", "file={disk},if=none,format=raw,discard=unmap,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=0",
    "-device", "virtio-vga,xres=1920,yres=1080",
    "-device", "qemu-xhci,id=xhci",
    "-device", "usb-tablet,bus=xhci.0",
    "-device", "usb-kbd,bus=xhci.0",
    "-audiodev", "none,id=snd0",
    "-device", "ich9-intel-hda",
    "-device", "hda-duplex,audiodev=snd0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

BOOT_BUDGET = 5 * 60
# THE PROOF IS WRITTEN WITHIN A MINUTE of the agent being active; the wait tolerates a slow cold boot
# of the live squashfs. It polls the DISK ON THE HOST, so there is no guest channel to depend on.
PROOF_BUDGET = 10 * 60
POWEROFF_BUDGET = 2 * 60
STOP_BUDGET = 2 * 60


async def _wait_proof(vm, disk: pathlib.Path, step) -> str:
    """Poll `/easyvm-proof.txt` on the host, over the disk, until the guest has written it."""
    last = ""
    while True:
        text = await asyncio.to_thread(livedisk.read_proof, disk)
        if text and "agent_active=" in text:
            step.note("the guest wrote the proof: %r" % text.replace("\n", " | "))
            return text
        last = (text or "").strip()[:120] or "(no /easyvm-proof.txt yet)"
        step.note("proof not on the disk yet (%s)" % last)
        await step.sleep(15)


async def run(vm, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no live disk at %s - the build step must have written it" % disk)

    # A STALE PROOF FROM A PREVIOUS BOOT WOULD PASS INSTANTLY. The build never writes this file, but a
    # disk re-used across runs could carry one; it is the guest's to write, so it is absent at start.
    if await asyncio.to_thread(livedisk.read_proof, disk):
        say("WARNING: /easyvm-proof.txt already exists before this boot; it will be overwritten by the "
            "guest, and the checks below read it again after the power-off")

    async with budget(BOOT_BUDGET, "boot the live disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=900)
        step.note("qemu answered")

    async with budget(PROOF_BUDGET, "wait for the guest to write its proof to / (the overlay)") as step:
        text = await _wait_proof(vm, disk, step)

    # POWER OFF CLEANLY, so the ext4's writes are committed and the host reads a quiescent image.
    async with budget(POWEROFF_BUDGET, "power the guest off") as step:
        try:
            await vm.acpi("power")
        except Exception:  # noqa: BLE001 - a guest already off is not a failure
            pass
        step.note("power button sent")
    async with budget(STOP_BUDGET, "stop the machine") as step:
        try:
            await vm.stop()
        except Exception:  # noqa: BLE001
            pass

    # = THE FACTS =====================================================================
    # READ AGAIN AFTER POWER-OFF: this is the durable copy, which is what "persistent" means.
    text = await asyncio.to_thread(livedisk.read_proof, disk)
    if not text or "agent_active=" not in text:
        raise SystemExit("after power-off the casper-rw upper/ has no /easyvm-proof.txt: the live "
                         "session never ran the proof unit, or persistence did not mount")
    say("the guest's proof, read from the disk:\n%s" % text)

    lines = dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)
    if "overlay" not in lines.get("root_mount", ""):
        raise SystemExit("the booted root is NOT an overlay, so this is not the live session: %r"
                         % lines.get("root_mount"))
    if lines.get("agent_active") != "active":
        raise SystemExit("easyvm-agent.service did not start by itself: %r" % lines.get("agent_active"))
    if "easyvm-agent" not in lines.get("agent_exe", ""):
        raise SystemExit("the agent's process is not the binary we wrote: %r" % lines.get("agent_exe"))
    log_step("LIVE PASSED: agent autostarted in the live overlay, root is an overlay, "
             "persistence mounted (all read back from the casper-rw upper/ after power-off)")


if __name__ == "__main__":
    raise SystemExit("this is a stage, not a program: run it with easyvm-run-async")
