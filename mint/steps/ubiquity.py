#!/usr/bin/env python3
"""mint — the OLD ubiquity installer, as coroutines.

= WHAT THIS IS, AND WHAT IT IS NOT =====================================================

    A translation of `mint/steps/ubiquity.walk` (17 steps), kept because the walks are being retired
    one at a time and a file that no workflow runs is still a file somebody may. MEASURED: NO
    WORKFLOW REFERENCES IT - `mint-install.yml` and `mint-install-python.yml` both run
    `install.walk`/`install.py`, which is the CALAMARES installer this image actually ships. So this
    is here for completeness and is NOT the mint leg's entry point.

= THE SHAPE OF THIS INSTALLER, WHICH IS WHY IT LOOKS DIFFERENT ========================

    UBIQUITY is the pre-Calamares Ubuntu/Mint installer: one continuous page per question, a
    `Continue` button in the SAME PLACE on every page, and a final step that does the whole copy
    with no progress dialogue to watch. The walk ends with `settle 2400` - forty minutes of plain
    sleeping - because that installer offers nothing to wait ON.

    THIS SCRIPT KEEPS THE FORTY-MINUTE WAIT BUT MAKES IT A BUDGET RATHER THAN A SLEEP: a `settle`
    that overruns a step must be cancelled, which is the whole reason this repository's waits are
    `budget(...)` and not counted loops.

= WHAT IS NOT TAKEN FROM THE WALK =====================================================

    The disk. `ubiquity.walk` has NO `disk` step and no `needs` - it was written to run against a
    `disk.qcow2` the caller had already made - so `DISK_GB` is only used when the file is absent.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 1800
MACHINE = 'q35,accel=kvm,vmport=off'
DISK_GB = 128
INSTALL_BUDGET = 40 * 60
CONTINUE = (1306, 727)

# THE WALK'S OWN VECTOR, with `-machine` and `-display none` carried here: a verbatim launch adds
# neither, and `-serial` remains the engine's on the `/api/state.console` contract.
ARGS = ["-machine", MACHINE] + ["-cpu", "Skylake-Client-v4", "-smp", "4"] + [
    "-display", "none",
    "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m", "4096",
    "-chardev", "socket,id=qga0,path=qga.sock,server=on,wait=off",
    "-device", "virtio-serial",
    "-device", "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
    "-device", "virtio-vga,xres=1920,yres=1080",
    "-device", "qemu-xhci,id=xhci",
    "-device", "usb-tablet,bus=xhci.0",
    "-device", "usb-kbd,bus=xhci.0",
    "-drive", "file=mint.iso,media=cdrom,readonly=on,if=none,id=media0",
    "-device", "ide-cd,drive=media0,bootindex=0",
    "-drive", "file=disk.qcow2,if=none,format=qcow2,discard=unmap,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=1",
    "-audiodev", "none,id=snd0",
    "-device", "ich9-intel-hda",
    "-device", "hda-duplex,audiodev=snd0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def click_settle(vm, x: int, y: int, seconds: float) -> None:
    await vm.click(x, y)
    await asyncio.sleep(seconds)


async def type_into(vm, x: int, y: int, value: str, settle: float) -> None:
    await vm.click(x, y)
    await asyncio.sleep(1)
    await vm.type(value)
    await asyncio.sleep(settle)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    iso = work / "mint.iso"
    disk = work / "disk.qcow2"
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    out = work / os.environ.get("out", "linux-mint.qcow2")
    if not iso.exists():
        raise SystemExit("no installer at %s - the assets pull step must run first" % iso)
    if not disk.exists():
        log_step("create the disk", "%d GiB (the walk assumed the caller made it)" % DISK_GB)
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    args = [a % str(iso) if a.count("%s") == 1 and "media=cdrom" in a
            else a % str(disk) if a.count("%s") == 1 else a for a in ARGS]
    async with budget(BOOT_TIMEOUT, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(args, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    await vm.start_recording(str(work / "install.mp4"))

    try:
        # THE SCREEN SAVER AND THE LOCK, AS SHELL IN THE GUEST'S OWN TERMINAL. The walk types this
        # into a terminal it opens with ctrl+alt+t; the pace is the 200 ms the daemon measured, and
        # `vm.type` uses the same number.
        log_step("disable the screen saver and the lock")
        await vm.key("ctrl+alt+t")
        await asyncio.sleep(8)
        await vm.type(
            "gsettings set org.cinnamon.desktop.session idle-delay 0; "
            "gsettings set org.cinnamon.desktop.screensaver lock-enabled false; "
            "gsettings set org.cinnamon.desktop.screensaver idle-activation-enabled false; "
            "xset s off; xset -dpms; xset s noblank")
        await vm.key("ret")
        await asyncio.sleep(10)

        # THE DESKTOP ICON, OPENED BY A DOUBLE CLICK AT ITS OWN POINT.
        log_step("open the installer")
        await vm.double(114, 47)
        await asyncio.sleep(25)
        log_step("the installer window")
        async with budget(120, "the installer window") as step:
            await vm.wait_screen_text(step, ["welcome"], rect=(0, 0, 1920, 1080), poll=4)

        # ONE CONTINUOUS FORM: Welcome, Keyboard, Codecs, Installation type, Time zone, Who are you.
        # The `Continue` button is at the same point on all of them, and `solve` is where the copy
        # begins - so the steps are counted rather than named.
        for i, page in enumerate(("welcome", "keyboard layout", "multimedia codecs",
                                  "installation type", "time zone"), 1):
            log_step("page %d - %s" % (i, page))
            await click_settle(vm, *CONTINUE, 12 + (3 if page == "installation type" else 0))

        log_step("write the changes to disks")
        await click_settle(vm, 1269, 659, 20)

        # THE ACCOUNT FORM. The walk types the user name into BOTH the full name and the host name,
        # which is its own measurement; nothing here clears, because ubiquity arrives empty.
        log_step("who are you - full name")
        await type_into(vm, 965, 347, user, 2)
        log_step("who are you - host name")
        await type_into(vm, 877, 375, user, 2)
        log_step("who are you - password")
        await type_into(vm, 877, 458, password, 2)
        log_step("who are you - confirm password")
        await type_into(vm, 877, 492, password, 2)

        log_step("create the account")
        await click_settle(vm, *CONTINUE, 20)

        # THE WALK'S `settle 2400` IS A BUDGET HERE. Ubiquity copies the system with NO progress
        # dialogue, so there is nothing to wait on - but a sleep cannot be cancelled and a budget
        # can, and a leg that overruns must cost its budget rather than the job's whole timeout.
        log_step("the install", "up to %d minutes, with nothing to watch" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "ubiquity copies the system") as step:
            for i in range(INSTALL_BUDGET // 30):
                await step.sleep(30)
                if i % 4 == 3:
                    step.note("still copying (%d of %d minutes)"
                              % ((i + 1) * 30 // 60, INSTALL_BUDGET // 60))
        log_step("give the installer its last few seconds, because \"done\" is not \"flushed\"")
        await asyncio.sleep(25)
    finally:
        try:
            rec = await vm.stop_recording()
            log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK: `qemu-img create` writes a 197,632-byte header and
    # MEASURED twice on anduinos a leg that clicked nothing waited its whole budget and published it.
    size_mib = disk.stat().st_size >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (the last logged step is the one to read)"
                         % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB" % (out.name, out.stat().st_size / 2**20))


def _create_disk(path: pathlib.Path, gigabytes: int) -> None:
    import subprocess
    r = subprocess.run(["qemu-img", "create", "-f", "qcow2", str(path), "%dG" % gigabytes],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("qemu-img create: %s" % (r.stderr or r.stdout))
