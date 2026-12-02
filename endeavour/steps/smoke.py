#!/usr/bin/env python3
"""endeavour — DOES THE DISK REACH A DESKTOP EVERY TIME IT BOOTS? Boot it N times and count.

= WHY THIS REPLACED "does it start once" ==============================================

The ssh stage's `wait_console` failed on endeavour with a PURE BLACK framebuffer for its whole budget,
while the SAME commit passed on an earlier run and the disk's owner console showed the full systemd boot
(`Started Plasma Login Manager`, `Started QEMU Guest Agent`). The frames from a failing run are black
(mean 0.0, 16 stray pixels) from about t=30s to the end, and the frames from a passing run show the
KDE/Plasma (Wayland) SDDM greeter at t=30s. So the disk boots, but WHETHER THE GRAPHICAL GREETER DRAWS
TO virtio-vga VARIES BETWEEN RUNS.

That is a DETERMINISM question, and one boot cannot answer it. So this smoke boots the SAME published
disk SEVERAL times and records, for each boot, the last frame's brightness and whether it looks like a
drawn desktop. If every boot draws a desktop, the ssh stage's black frames are something the STAGE does
(KV switching, timing); if some boots draw and some do not, the disk/graphics stack is the variable.

IT PUBLISHES NOTHING. Every boot is `overlay=False` on the same disk, and each boot is stopped before the
next starts.
"""

from __future__ import annotations

import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 300
MACHINE = 'q35,accel=kvm,vmport=off'
# THE SSH STAGE'S VECTOR, byte for byte (`-cpu Skylake-Client-v4 -smp 4` included - that is what the
# install and the ssh stage both use, and a smoke on a different machine measures itself).
ARGS = ["-machine", MACHINE] + ['-cpu', 'Skylake-Client-v4', '-smp', '4', '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd', '-drive', 'if=pflash,format=raw,file=OVMF_VARS.fd', '-m', '4096', '-chardev', 'socket,id=qga0,path=qga.sock,server=on,wait=off', '-device', 'virtio-serial', '-device', 'virtserialport,chardev=qga0,name=org.qemu.guest_agent.0', '-device', 'virtio-vga,xres=1920,yres=1080', '-device', 'qemu-xhci,id=xhci', '-device', 'usb-tablet,bus=xhci.0', '-device', 'usb-kbd,bus=xhci.0', '-drive', 'file=disk.raw,if=none,format=raw,discard=unmap,id=target', '-device', 'virtio-blk-pci,drive=target,bootindex=0', '-audiodev', 'none,id=snd0', '-device', 'ich9-intel-hda', '-device', 'hda-duplex,audiodev=snd0', '-netdev', 'tap,id=net0,ifname=qemutap0,script=no,downscript=no', '-device', 'virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450']

BOOTED = "BdsDxe: starting"

# HOW MANY BOOTS, AND HOW LONG EACH SETTLES. 90 s is past the point the passing run had drawn its
# greeter (t≈30 s) and the failing run had gone black (t≈30 s and stayed), so 90 s distinguishes the two.
BOOTS = int(os.environ.get("SMOKE_BOOTS", "4"))
SETTLE_SECONDS = int(os.environ.get("SMOKE_SETTLE", "90"))
# A drawn desktop is bright; a black framebuffer is mean ~0. The passing greeter frame measured ~48 mean,
# a booting console ~9, a black screen 0.0 - so 15 separates "something rendered" from "nothing did".
DRAWN_MEAN = 15.0


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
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
        tail = text[-200:].replace("\n", " | ") if text else "(no console yet)"
        step.note("waiting for %r; console tail: %s" % (wanted, tail))
        await step.sleep(poll)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    console = work / "console.log"
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag" % disk)

    results: list[tuple[int, float, bool]] = []
    for n in range(1, BOOTS + 1):
        try:
            console.unlink()
        except FileNotFoundError:
            pass
        log_step("BOOT %d/%d" % (n, BOOTS))
        try:
            async with budget(BOOT_TIMEOUT, "boot %d" % n) as step:
                await vm.launch(disk=str(disk), args=_daemon_paths(ARGS, daemon_work),
                                overlay=False, timeout_sec=BOOT_TIMEOUT)
                step.note("qemu answered")
            async with budget(BOOT_TIMEOUT, "firmware hands control (boot %d)" % n) as step:
                await wait_console(step, console, BOOTED)
            async with budget(SETTLE_SECONDS + 30, "settle (boot %d)" % n) as step:
                await step.sleep(SETTLE_SECONDS)
            frame = await vm.screenshot()
            (work / ("boot-%d.png" % n)).write_bytes(frame.png)
            mean = frame.mean_brightness()
            drawn = mean >= DRAWN_MEAN
            # = THE SECOND WITNESS IS THE FRAMEBUFFER ITSELF, NOT THE SERIAL CONSOLE =========
            # systemd's boot log goes to the FRAMEBUFFER console (tty0, virtio-vga), NOT to the serial
            # port - so grepping `console.log` for "graphical"/"login manager" reads the wrong stream and
            # is always empty. What is actually ON virtio-vga is the FRAME, so it is OCR'd: a drawn
            # greeter says `Password`/the user name (SDDM) or `login:` (a text getty), and a black screen
            # says nothing.
            try:
                seen = (frame.read_text() or "").lower()
            except Exception:  # noqa: BLE001 - an unreadable frame is just "no text"
                seen = ""
            shows_login = ("password" in seen or "passuord" in seen or "login" in seen
                           or "vm user" in seen or "vmuser" in seen or "umuser" in seen)
            results.append((n, mean, drawn))
            log_step("boot %d: mean_brightness=%.1f drawn=%s shows_login=%s (frame text %r)"
                     % (n, mean, drawn, shows_login, seen[-60:].replace("\n", " ")))
        except Exception as e:  # noqa: BLE001 - a boot that fails is a RESULT, not a crash
            results.append((n, -1.0, False))
            log_step("boot %d FAILED: %s" % (n, e))
        finally:
            try:
                await vm.stop()
            except Exception:  # noqa: BLE001
                pass

    drawn = sum(1 for _, _, d in results if d)
    log_step("SUMMARY: %d of %d boots drew a desktop" % (drawn, len(results)))
    for n, mean, d in results:
        log_step("  boot %d: mean=%.1f drawn=%s" % (n, mean, d))
    if drawn == 0:
        raise SystemExit("NONE of %d boots drew a desktop - the disk/graphics stack never rendered; a "
                         "black framebuffer is the disk's own failure, not the console stage's"
                         % len(results))
    if drawn < len(results):
        log_step("DETERMINISM: %d/%d boots drew - the greeter renders only SOMETIMES, so the ssh "
                 "stage's black frames are the same intermittency" % (drawn, len(results)))
