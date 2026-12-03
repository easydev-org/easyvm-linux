#!/usr/bin/env python3
"""ubuntu — LIVE-DISK PROOF: boot the persistent live disk and let the AGENT prove it started.

= WHAT THIS ASKS, AND WHY IT IS NOT THE SSH STAGE ======================================

The disk this stage boots is NOT an installed system: it is a **live ISO with a `casper-rw`
persistence partition** (see `lib/livedisk.py`). Its root is the ISO's squashfs, overlaid at boot by
that partition's `upper/` - into which this build put `easyvm-agent` and its enabled systemd unit.

So the question is narrower than "is it configured": **did the live session come up, and did the agent
that lives in the persistence layer start by itself?** The agent is the right witness for that and ssh
is not: the live session ships no sshd and no account, but a systemd unit starts regardless of either.

= THE PROOF, AND THE THREE FACTS IT PUTS ON THE RECORD ================================

    1. `/healthz` answers on the agent port -> the unit ran, as root, in the live session
    2. `/exec` says the booted root is an OVERLAY -> this is a live system with persistence, not an
       installed one (an installed ext4 root is not overlayfs)
    3. `/exec` sees `/usr/local/bin/easyvm-agent` -> the file came from OUR casper-rw `upper/`

Any one of those failing is a real failure, and each names which half of the build broke.
"""

from __future__ import annotations

import asyncio
import json
import pathlib

from easyvm.asyncvm import budget
from easyvm.progress import say, step as log_step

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

# A LIVE DESKTOP'S FIRST BOOT IS SLOW: squashfs decompression, then casper's overlay set-up, then the
# desktop. The unit is wanted by multi-user, so the agent is up before the desktop paints - but the
# budget has to tolerate a cold live boot on a shared runner.
BOOT_BUDGET = 5 * 60
AGENT_BUDGET = 6 * 60
PROVE_BUDGET = 2 * 60


def _json(out: str) -> dict:
    try:
        return json.loads(out)
    except Exception:  # noqa: BLE001 - a non-JSON body is reported as-is below
        return {}


async def _wait_agent(vm, step) -> None:
    """Poll `/healthz` until the guest agent answers. The agent IS the thing this stage proves."""
    last = ""
    while True:
        try:
            r = await vm.agent("/healthz", timeout=20)
            doc = _json(r.output or "")
            if r.status == 200 and doc.get("ok"):
                step.note("the agent answered /healthz: %r" % (doc,))
                return
            last = "status %s, body %r" % (r.status, (r.output or "")[:120])
        except Exception as e:  # noqa: BLE001 - "not up yet" is the normal state here
            last = str(e)[:160]
        step.note("agent not answering yet (%s)" % last)
        await step.sleep(10)


async def _exec(vm, shell: str, timeout: float = 60) -> dict:
    """One `/exec` (`sh -c`) through the agent; returns its parsed {code,stdout,stderr}."""
    r = await vm.agent("/exec", body={"sh": shell, "timeout": int(timeout)}, timeout=timeout + 20)
    return _json(r.output or "")


async def run(vm, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no live disk at %s - the build step must have written it" % disk)

    async with budget(BOOT_BUDGET, "boot the live disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=900)
        step.note("qemu answered")

    async with budget(AGENT_BUDGET, "wait for the agent the persistence layer autostarts") as step:
        await _wait_agent(vm, step)

    async with budget(PROVE_BUDGET, "prove the live-persistence facts") as step:
        # FACT 1 is the answer we just waited for (the agent running as root).
        health = _json((await vm.agent("/healthz", timeout=20)).output or "")
        if not health.get("ok"):
            raise SystemExit("the agent stopped answering /healthz after it had: %r" % (health,))
        say("healthz: %r" % (health,))

        # FACT 2: the booted root is an OVERLAY (a live system with persistence), not an installed fs.
        mounts = await _exec(vm, "mount | grep -E ' on / type ' || true")
        say("root mount: %s" % (mounts.get("stdout", "").strip() or "(none)"))
        if "overlay" not in (mounts.get("stdout") or ""):
            raise SystemExit("the booted root is NOT an overlay, so this is not the live session: %r"
                             % (mounts,))

        # FACT 3: the agent binary came from OUR casper-rw `upper/` (present at the path we wrote).
        exists = await _exec(vm, "ls -l /usr/local/bin/easyvm-agent")
        say("agent binary: %s" % (exists.get("stdout", "").strip() or exists.get("stderr", "").strip()))
        if "easyvm-agent" not in (exists.get("stdout") or ""):
            raise SystemExit("the agent binary is not at /usr/local/bin/easyvm-agent in the live root: %r"
                             % (exists,))

        # A little context for the record: which live image this is, and that the unit is enabled.
        osrel = await _exec(vm, "cat /etc/os-release | head -2")
        say("os-release: %s" % (osrel.get("stdout", "").strip().replace("\n", " | ")))
        unit = await _exec(vm, "systemctl is-enabled easyvm-agent.service 2>&1; "
                               "systemctl is-active easyvm-agent.service 2>&1")
        say("unit: %s" % (unit.get("stdout", "").strip().replace("\n", " / ")))

        step.note("LIVE PASSED: agent autostarted from the casper-rw upper/, root is an overlay")


if __name__ == "__main__":
    raise SystemExit("this is a stage, not a program: run it with easyvm-run-async")
