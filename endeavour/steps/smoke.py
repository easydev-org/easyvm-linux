#!/usr/bin/env python3
"""endeavour — does the published disk start? Nothing else.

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

BOOT_TIMEOUT = 300
MACHINE = 'q35,accel=kvm,vmport=off'
# `-machine` FIRST, THEN THE DEVICES. `-serial` IS NOT HERE: the engine adds
# `-serial file:<work>/console.log` to a verbatim vector that has none, because `/api/state` promises
# that file. A script naming the path would be a second copy of a fact the daemon owns.
ARGS = ["-machine", MACHINE] + ['-cpu', 'Skylake-Client-v4', '-smp', '4', '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd', '-drive', 'if=pflash,format=raw,file=OVMF_VARS.fd', '-m', '4096', '-chardev', 'socket,id=qga0,path=qga.sock,server=on,wait=off', '-device', 'virtio-serial', '-device', 'virtserialport,chardev=qga0,name=org.qemu.guest_agent.0', '-device', 'virtio-vga,xres=1920,yres=1080', '-device', 'qemu-xhci,id=xhci', '-device', 'usb-tablet,bus=xhci.0', '-device', 'usb-kbd,bus=xhci.0', '-drive', 'file=disk.raw,if=none,format=raw,discard=unmap,id=target', '-device', 'virtio-blk-pci,drive=target,bootindex=0', '-audiodev', 'none,id=snd0', '-device', 'ich9-intel-hda', '-device', 'hda-duplex,audiodev=snd0', '-netdev', 'tap,id=net0,ifname=qemutap0,script=no,downscript=no', '-device', 'virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450']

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
        tail = text[-300:].replace("\n", " | ") if text else "(no console yet)"
        step.note("waiting for %r; console tail: %s" % (wanted, tail))
        await step.sleep(poll)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    console = work / "console.log"
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the "
                         "tag (oci-pull unpacks a +zstd artifact to <name> without "
                         "the .zst)" % disk)

    try:
        console.unlink()
    except FileNotFoundError:
        pass

    log_step("boot the published disk", "nothing else is measured")
    async with budget(BOOT_TIMEOUT, "boot the published disk") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(ARGS, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    # NO RECORDING HERE, ON PURPOSE - THE EVIDENCE THIS LEG WANTS IS ONE PICTURE.
    #
    # MEASURED on run 46595312162: the disk booted (`BdsDxe: starting`) and the artifact was 393
    # BYTES, an empty zip, because this file slept 180 s and recorded nothing. The first fix was to
    # record - and that is the WRONG fix for this leg: a smoke's verdict is the console's
    # `BdsDxe: starting`, not a picture, and what a person needs afterwards is THE LAST FRAME, which
    # `screenshot` gives directly. Three minutes of 1 fps PNGs and an mp4 encode buy nothing here
    # that one screenshot does not - and they cost minutes and a multi-MB artifact per leg.
    #
    # (The INSTALL legs do record: their reference pictures are re-cut from that mp4. That is a
    # different need, and `install.py` keeps its `start_recording`.)
    async with budget(BOOT_TIMEOUT, "the firmware hands control to the disk") as step:
        await wait_console(step, console, BOOTED)

    async with budget(RECORD_SECONDS + 30, "let the boot run for %d seconds" % RECORD_SECONDS) as step:
        await step.sleep(RECORD_SECONDS)

    # = THE LAST FRAME, WHICH IS THE WHOLE POINT OF THE THREE MINUTES =======================
    #
    # A console line says the firmware STARTED the disk; this picture is what the guest had drawn
    # at the end of the window - a kernel panic, a login prompt or a blank screen are each visible
    # in it, and none of them is visible in `BdsDxe: starting`. It is taken after the sleep, so it
    # is the last frame the run had, without an mp4 to encode or store.
    try:
        frame = await vm.screenshot()
        (work / "last-frame.png").write_bytes(frame.png)
        log_step("last frame kept", "last-frame.png (%dx%d)" % (frame.width, frame.height))
    except Exception as e:  # noqa: BLE001 - a missing picture must not fail a boot that worked
        log_step("could not keep the last frame", str(e))

    await vm.stop()
    log_step("endeavour: the disk started, and the machine was stopped")
