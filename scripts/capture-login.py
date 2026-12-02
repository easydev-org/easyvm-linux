#!/usr/bin/env python3
"""BOOT A PUBLISHED DISK AND KEEP ITS LOGIN SCREEN, for a leg that has no reference picture yet.

    python3 scripts/capture-login.py <leg> [--noboot]

= WHY THIS EXISTS ====================================================================

`<leg>/steps/ssh.py` judges the greeter by a PICTURE of it (`reference/lightdm.png` for mint,
`reference/gdm.png` for ubuntu). That picture has to come from THIS disk's own boot: a greeter's
background, its account card and its clock position are all things a photograph of another install
gets subtly wrong, and a comparison against the wrong picture fails on the screen it is looking at.

Ubuntu's picture came from its smoke artifact. A leg whose smoke has not run yet has nothing, so this
boots the disk, waits for the screen to settle at 1920x1080 and not be a boot splash, and writes the
frame to `<leg>/steps/reference/lightdm.png` (ubuntu: `gdm.png`).

= WHAT IT DOES NOT DO ===============================================================

It does not log in, does not type, does not configure anything. It reads one screen.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import sys

sys.path.insert(0, "/root/easyvm-client")

from easyvm.asyncvm import AsyncEasyVM, budget          # noqa: E402
from easyvm.progress import say, step as log_step      # noqa: E402

BOOT = 5 * 60
SETTLE = 6 * 60

# THE SAME ARGV THE LEG USES, so this photographs the machine the leg will drive.
BOOT_ARGS = [
    "-machine", "q35,accel=kvm,vmport=off",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
    "-serial", "file:console.log",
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
    "-drive", "file={disk},if=none,format=raw,discard=unmap,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=0",
    "-audiodev", "none,id=snd0",
    "-device", "ich9-intel-hda",
    "-device", "hda-duplex,audiodev=snd0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

AWAKE = ((960, 8), (960, 300))


async def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    leg = sys.argv[1]
    work = pathlib.Path(os.environ.get("EASYVM_WORK", "/work")) / ("%s-test" % leg)
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s" % disk)

    daemon = os.environ.get("EASYVM_DAEMON", "http://127.0.0.1:8080")
    out = pathlib.Path(os.environ.get("EASYVM_REPO", "/repo/sd")) / leg / "steps" / "reference"
    picture = out / ("gdm.png" if leg == "ubuntu" else "lightdm.png")

    vm = AsyncEasyVM(daemon, timeout=60)
    try:
        log_step("boot %s" % leg)
        async with budget(BOOT, "boot") as step:
            await vm.launch(disk=str(disk),
                            args=[a.format(disk=str(disk)) for a in BOOT_ARGS],
                            overlay=False, timeout_sec=900)
            step.note("qemu answered")

        log_step("wait for a settled, lit screen")
        previous = None
        still = 0
        grabbed = None
        async with budget(SETTLE, "the screen settles") as step:
            while True:
                for p in AWAKE:
                    await vm.move(*p)
                frame = await vm.screenshot()
                brightness = await asyncio.to_thread(frame.mean_brightness)
                # A greeter is dim (GDM measured 34), a desktop lit (119), a GRUB screen ~3 and a
                # splash under 20. Anything from a greeter upward is worth photographing.
                if brightness < 15:
                    step.note("still dark (%.1f); waiting" % brightness)
                    previous, still = None, 0
                    await step.sleep(4)
                    continue
                same = previous is not None and frame.similarity_to_frame(previous) >= 0.985
                still = still + 1 if same else 0
                step.note("brightness %.1f, unchanged for %d polls" % (brightness, still))
                if still >= 3:
                    grabbed = frame
                    break
                previous = frame
                await step.sleep(4)

        if grabbed is None:
            print("FAILED: the screen never settled")
            return 1
        out.mkdir(parents=True, exist_ok=True)
        (out / picture.name).write_bytes(grabbed.png)
        say("wrote %s (%dx%d)" % (picture, grabbed.width, grabbed.height))
        return 0
    finally:
        try:
            await vm.stop()
        except Exception:  # noqa: BLE001
            pass
        await vm.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
