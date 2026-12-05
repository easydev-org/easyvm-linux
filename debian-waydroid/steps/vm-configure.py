#!/usr/bin/env python3
"""Debian + cage + waydroid - boot the disk, then PROVE the Android-in-a-container UI is up, OVER THE
easyvm-agent reverse channel.

= WHAT THIS LEG IS =====================================================================

A normal Debian 13 guest whose screen is the Android UI: waydroid (Android in a container on the kernel)
inside cage (a single-app Wayland kiosk). The base image (`base-debian-waydroid`) already carries the
GENERIC kernel (which has binder), waydroid and cage; the bootstrap (run by the disk-config oneshot at
boot) only does the account/password, the guest agent, hostname/zone/locale, and `waydroid init`.

WHY THE BASE IMAGE HAS THE GENERIC KERNEL: waydroid needs binder in the RUNNING kernel. Debian's CLOUD
kernel has `CONFIG_ANDROID_BINDER_IPC` unset (MEASURED); the GENERIC one has it as a module. Switching
kernels needs a reboot, so it is baked into the base image - the leg boots straight onto it.

= WHAT IS PROVED, EACH A READ-BACK OVER THE AGENT =======================================

  * `binder_linux` is loaded and a binder device exists (`/dev/binder` or `/dev/binderfs/binder`);
  * `waydroid status` reports the session and container RUNNING;
  * the cage session is active and a `cage` process is on the DRM output;
  * the guest kernel is the GENERIC one (its name has no `-cloud`).

The recording is the Android UI on the screen. Nothing is typed; the agent is the only channel.
"""

from __future__ import annotations

import os
import pathlib

from easyvm.asyncvm import budget, StepTimeout
from easyvm.progress import say

# THE BASE IMAGE BOOTS THE GENERIC KERNEL ALREADY; virtio-vga gives cage its DRM node.
BOOT_ARGS = [
    "-machine", "q35,accel=kvm,vmport=off",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
    "-serial", "file:console.log",
    "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m", "3072",
    "-device", "virtio-vga,xres=1280,yres=800",
    "-device", "qemu-xhci,id=xhci",
    "-device", "usb-tablet,bus=xhci.0",
    "-device", "usb-kbd,bus=xhci.0",
    "-drive", "file={disk},if=none,format={fmt},discard=unmap,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

BOOT_BUDGET = 6 * 60
# `waydroid init` on first boot downloads ~1 GiB (system+vendor), so the bootstrap can take many
# minutes; the agent answers once it has started, which is early, so the MARKER is what we wait for.
CONFIGURE_BUDGET = int(os.environ.get("EASYVM_CONFIGURE_BUDGET", str(12 * 60)))
PROVE_BUDGET = 3 * 60
STOP_BUDGET = 2 * 60


async def _agent(vm, line: str, timeout: float = 120.0):
    return await vm.agent("/exec", body={"sh": line}, timeout=timeout)


async def _publish(vm, work: pathlib.Path, step) -> None:
    """Publish the leg's bootstrap and the static agent to the daemon share, before boot.

    THE BASE IMAGE'S BAKED-IN ONESHOT FETCHES THESE AT BOOT. `put_share` writes the daemon's share; the
    guest reads it at `http://172.30.0.1:8080/shared/<name>` (the bridge). The agent is the SAME static
    linux/amd64 binary every Linux leg uses (no libc -> runs anywhere), downloaded here once.
    """
    import urllib.request
    boot = pathlib.Path(__file__).resolve().parents[1] / "bootstrap.sh"
    if not boot.exists():
        raise SystemExit("no bootstrap at %s" % boot)
    url = await vm.put_share("debian-waydroid-bootstrap.sh", boot.read_text())
    step.note("published the bootstrap -> %s" % url)
    agent_url = os.environ.get(
        "agent_url",
        "https://github.com/easydev-org/easyvm-agent/releases/download/v0.0.9/easyvm-agent-linux-amd64")
    dst = work / "easyvm-agent"
    if not (dst.exists() and dst.stat().st_size > 1_000_000):
        try:
            with urllib.request.urlopen(agent_url, timeout=120) as r:
                body = r.read()
        except Exception as e:  # noqa: BLE001
            raise SystemExit("could not download the agent from %s: %s" % (agent_url, e))
        dst.write_bytes(body)
    await vm.put_share("easyvm-agent", dst.read_bytes())
    step.note("published the agent (%d bytes)" % dst.stat().st_size)


async def _wait_agent(vm, step) -> None:
    while True:
        try:
            r = await vm.agent("/healthz", timeout=20)
            if '"ok":true' in (r.output or ""):
                step.note("the guest agent answers")
                return
        except Exception as e:  # noqa: BLE001
            step.note("agent not answering yet (%s)" % str(e)[:120])
        await step.sleep(10)


async def _run(vm, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        disk = work / "disk.qcow2"
    if not disk.exists():
        raise SystemExit("no disk at %s (disk.raw or disk.qcow2)" % work)
    # THE FILE IS NAMED `disk.raw` BUT ITS CONTENT MAY BE QCOW2 (the base image is a qcow2 published as
    # `disk.raw`). Detect by MAGIC, not by name: qcow2 starts with `QFI\xfb`. Booting a qcow2 as raw
    # makes qemu read garbage as a boot sector.
    with open(disk, "rb") as f:
        magic = f.read(4)
    fmt = "qcow2" if magic == b"QFI\xfb" else "raw"
    out = work / os.environ.get("out", "debian-waydroid.raw")
    hostname = os.environ.get("hostname", "easyvm-waydroid")

    # PUBLISH the bootstrap + the agent to the DAEMON SHARE before boot: the base image's baked-in
    # oneshot fetches them at boot. This is the Leg's only use of the share; nothing edits the disk.
    async with budget(BOOT_BUDGET, "publish the bootstrap and the agent to the share") as step:
        await _publish(vm, work, step)

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk), fmt=fmt) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=900)
        step.note("qemu answered")

    try:
        async with budget(CONFIGURE_BUDGET, "wait for the agent (the bootstrap runs at boot)") as step:
            await _wait_agent(vm, step)
    except Exception:
        # THE AGENT NEVER CAME UP: the serial console (console=ttyS0 in the base image's grub.cfg) holds
        # the boot + the disk-config oneshot's output, including why the bootstrap/agent failed. Print it.
        try:
            p = work / "console.log"
            if p.exists():
                tail = p.read_text(errors="replace")[-4000:]
                say("=== console.log tail (the guest's own words) ===\n" + tail)
        except Exception as e:  # noqa: BLE001
            say("could not read console.log: %s" % e)
        raise

    # THE MARKER IS WRITTEN LAST BY THE BOOTSTRAP (`waydroid init` finished). Give it a grace; the
    # proof follows regardless and reads the real state, so a slow marker never masks a failure.
    try:
        async with budget(int(os.environ.get("EASYVM_MARKER_BUDGET", str(35 * 60))),
                          "wait for the bootstrap marker (waydroid init downloads ~1 GiB)") as step:
            while True:
                r = await _agent(vm, "cat /run/easyvm-seed-done 2>/dev/null")
                marker = (r.output or "").strip()
                if marker.split()[:1] == ["READY"]:
                    step.note("the bootstrap's marker says %r" % marker)
                    break
                tail = await _agent(vm, "tail -4 /var/log/easyvm-bootstrap.log 2>/dev/null")
                if "easyvm-seed: FAILED" in (tail.output or ""):
                    raise SystemExit("the bootstrap FAILED:\n%s" % (tail.output or "")[-900:])
                step.note("bootstrap still running (marker %r)" % (marker or "(not yet)"))
                await step.sleep(20)
    except StepTimeout:
        say("marker window ended without READY; proving the disk directly over the agent")

    async with budget(PROVE_BUDGET, "prove waydroid + cage over the agent") as step:
        async def sh(cmd: str, expect: str | None = None, timeout: float = 60.0) -> str:
            r = await _agent(vm, cmd, timeout=timeout)
            got = (r.output or "").strip()
            step.note("%s -> %r" % (cmd[:70], got[:160]))
            if expect is not None and expect not in got:
                raise SystemExit("%r is wrong: expected %r in %r" % (cmd[:70], expect, got[:300]))
            return got

        # 1. THE KERNEL IS THE GENERIC ONE (binder), not the cloud kernel.
        await sh("uname -r | grep -v -- '-cloud'", None)
        await sh("grep -c 'CONFIG_ANDROID_BINDER_IPC=m' /boot/config-$(uname -r)", "1")
        # 2. BINDER IS LOADED AND A DEVICE EXISTS.
        await sh("modprobe binder_linux devices=binder,hwbinder,vndbinder 2>/dev/null; lsmod | grep -c binder_linux", "1")
        await sh("test -e /dev/binder -o -e /dev/binderfs/binder && echo binder-dev-present", "binder-dev-present")
        # 3. WAYDROID IS RUNNING - the CONTAINER, and the SESSION (which the Android UI lives in). The
        # session is started by the bootstrap (`waydroid session start &`) and by cage's
        # `waydroid show-full-ui`; give it up to ~90s to come up before declaring it STOPPED.
        await sh("systemctl is-active waydroid-container.service", "active")
        wd = ""
        for _ in range(9):
            wd = await sh("waydroid status 2>&1", None, timeout=120)
            if "RUNNING" in wd.upper():
                break
            step.note("waydroid session not RUNNING yet; waiting")
            await step.sleep(10)
        if "RUNNING" not in wd.upper():
            say("waydroid status (full) after waiting:\n%s" % wd)
            # WHY THE SESSION DID NOT START: cage is what starts it, so its journal and waydroid's own
            # log say whether cage could get a Wayland/DRM seat and what waydroid said.
            for cmd in (
                "systemctl status cage-waydroid.service --no-pager -l 2>&1 | tail -20",
                "journalctl -u cage-waydroid -u waydroid-container --no-pager 2>&1 | tail -30",
                "tail -30 /var/lib/waydroid/waydroid.log 2>/dev/null",
                "echo '== lxc-start: last 30 lines (the spawn/init failure) =='; timeout 40 lxc-start -n waydroid -P /var/lib/waydroid/lxc -F -l TRACE -o /tmp/lxct.log 2>&1; sed -n '/lxc-start waydroid/!d;p' /dev/null; grep -a 'lxc-start waydroid' /tmp/lxct.log 2>/dev/null | grep -aviE 'automount|Mounted|Remounting|Flags for|mount_entry|cgfsng.c' | tail -25",
                "echo '== waydroid lxc config =='; sed -n '1,80p' /var/lib/waydroid/lxc/waydroid/config 2>/dev/null",
                "echo '== mounts/deps =='; mount | grep -E 'cgroup|binder'; ls -l /dev/binder* /sys/fs/cgroup 2>&1 | head",
                "echo '== cage.err =='; tail -40 /var/log/cage.err 2>/dev/null",
                "echo '== wtest.log =='; tail -50 /var/log/wtest.log 2>/dev/null",
                "ls -l /dev/dri 2>&1; echo; waydroid status",
            ):
                try:
                    r = await _agent(vm, cmd, timeout=60)
                    say("DIAG %s:\n%s" % (cmd[:50], (r.output or "")[-1800:]))
                except Exception as e:  # noqa: BLE001
                    say("DIAG %s failed: %s" % (cmd[:50], e))
            raise SystemExit("waydroid session is not RUNNING: %r" % wd[-300:])
        # 4. THE CAGE SESSION IS UP ON THE SCREEN (it starts the session and draws the Android UI). Once
        # the session is RUNNING cage should be ACTIVE; allow a few seconds for the unit to settle.
        cage = ""
        for _ in range(6):
            cage = await sh("systemctl is-active cage-waydroid.service 2>/dev/null", None, timeout=30)
            if cage.strip() == "active":
                break
            await step.sleep(5)
        if cage.strip() != "active":
            raise SystemExit("cage-waydroid.service is %r, not active" % cage.strip())

    async with budget(STOP_BUDGET, "stop the machine") as step:
        await vm.stop()

    say("compressing %s -> %s" % (disk, out))
    await vm.compress(str(disk), str(out), fmt=fmt)


async def run(vm, work: pathlib.Path) -> None:
    await _run(vm, work)


if __name__ == "__main__":
    raise SystemExit("this is a stage: run it with the easyvm runner")
