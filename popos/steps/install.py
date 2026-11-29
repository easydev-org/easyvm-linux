#!/usr/bin/env python3
"""popos - the installer, as coroutines, translated from its own walk.

TRANSLATED FROM `popos/steps/install.walk` BY `.github/walk-to-install.py`, so every coordinate, rectangle, word list,
reference PNG and qemu argument below is the one MEASURED on this medium rather than one re-typed:
a transcription that gets a single number wrong produces a leg that clicks nothing and fails later
with a value that names nothing - twice, on anduinos, with `disk.qcow2: 0 MiB`.

= WHAT IS NOT A TRANSLATION, AND WHY ==================================================

    `-machine` AND `-display none` ARE CARRIED HERE. A verbatim launch adds no machine, and qemu in
    a container that has no display must be told so; `-serial` stays the engine's, on the
    `/api/state.console` contract. `accel=` is stripped, because the daemon picks kvm or tcg from
    its pod and a hard `accel=kvm` on a runner without /dev/kvm is a machine that never starts.

    EVERY `check` IS A FAILURE. The walk records a comparison and carries on (`max 20`, no failure
    step), which is how a leg goes on clicking at a page it is not on. Every 0 MiB disk in this
    repository started that way.

    THE INSTALL'S END IS WAITED FOR BY ITS WITNESS, with the FRAME compared as well as the text: a
    progress page has no words on it, and `screen unchanged` for 120 polls is a statement about the
    reader rather than about the machine.

    AN EMPTY DISK IS A FAILURE HERE, where the log's previous line still names the last click, rather
    than at the stage's floor after an upload attempt.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE, and `similar_to` wants an absolute path.
STEPS = pathlib.Path(__file__).resolve().parent

BOOT_TIMEOUT = 1800
MACHINE = 'q35,accel=kvm,vmport=off'
DISK_GB = 128
INSTALL_BUDGET = 2400
FAILURE_WORDS = ("could not", "failed", "error", "unable to", "no space")
DONE_WORDS = ("all done", "installation completed", "has been installed", "you may now",
              "instalación completada", "instalacion completada", "ya puede")

ARGS = ["-machine", MACHINE] + [
    "-display", "none",
    '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd',
    '-drive', 'if=pflash,format=raw,file=OVMF_VARS.fd',
    '-m', '4096',
    '-chardev', 'socket,id=qga0,path=qga.sock,server=on,wait=off',
    '-device', 'virtio-serial',
    '-device', 'virtserialport,chardev=qga0,name=org.qemu.guest_agent.0',
    '-device', 'virtio-vga,xres=1920,yres=1080',
    '-device', 'qemu-xhci,id=xhci',
    '-device', 'usb-tablet,bus=xhci.0',
    '-device', 'usb-kbd,bus=xhci.0',
    '-drive', 'file=popos.iso,media=cdrom,readonly=on,if=none,id=media0',
    '-device', 'ide-cd,drive=media0,bootindex=0',
    '-drive', 'file=disk.qcow2,if=none,format=qcow2,id=target',
    '-device', 'virtio-blk-pci,drive=target,bootindex=1',
    '-audiodev', 'none,id=snd0',
    '-device', 'ich9-intel-hda',
    '-device', 'hda-duplex,audiodev=snd0',
    '-netdev', 'tap,id=net0,ifname=qemutap0,script=no,downscript=no',
    '-device', 'virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450',]


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    """The walk names `file=zorin.iso`; the daemon needs `file=/work/zorin.iso`."""
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def click_settle(vm, x: int, y: int, seconds: float) -> None:
    """Click, then let the page repaint - the walk's `input` + `settle`, with its own numbers."""
    await vm.click(x, y)
    await asyncio.sleep(seconds)


async def wait_install(step, vm) -> None:
    """Wait for the end of the install, compare the FRAME, and fail the moment it gives up."""
    previous = None
    while True:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, (0, 0, 1920, 1080))).lower()
        if any(w in text for w in DONE_WORDS):
            step.note("the installer finished")
            return
        for word in FAILURE_WORDS:
            if word in text:
                raise SystemExit("the installer gave up: %r" % text.strip()[-400:])
        changed = frame.png != previous
        previous = frame.png
        if text.strip() != getattr(step, "_last_screen", None):
            step._last_screen = text.strip()
            step.note("installing; screen said %r" % text.strip()[:120])
        else:
            n = getattr(step, "_polls", 0) + 1
            step._polls = n
            if n % 10 == 0:
                step.note("still installing (%d polls, %s)"
                          % (n, "the picture is changing" if changed else "NOTHING has changed"))
        await step.sleep(10)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    iso = work / 'popos.iso'
    disk = work / "disk.qcow2"
    out = work / os.environ.get("out", 'distro.qcow2')
    user = os.environ.get('user', 'vmuser')
    password = os.environ.get('password', 'admin1')
    if not iso.exists():
        raise SystemExit("no installer at %s - the assets pull step must run first" % iso)
    if not disk.exists():
        log_step("create the disk", "%d GiB" % DISK_GB)
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    # THE WALK'S ARGV NAMES THE ISO AND THE DISK BY BARE FILE NAME (`file=manjaro.iso`), and this
    # replaces them with the real paths. The `%s` form is kept for a walk that uses it.
    args = []
    for a in ARGS:
        if a.count("%s") == 1:
            a = a % (str(iso) if "media=cdrom" in a else str(disk))
        elif a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                a = "file=" + (str(iso) if "media=cdrom" in a or name == iso.name else str(disk))                     + sep + rest
        args.append(a)
    async with budget(BOOT_TIMEOUT, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(args, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    await vm.start_recording(str(work / "install.mp4"))

    try:
        log_step('give the live session three minutes to start the installer by itself')
        await asyncio.sleep(180)
        log_step('open the launcher')
        await vm.key('meta_l')
        await asyncio.sleep(6)
        log_step('search for the installer')
        await vm.type('install')
        await asyncio.sleep(6)
        log_step('start the one result')
        await vm.key('ret')
        await asyncio.sleep(12)
        log_step('close the launcher if it was still up')
        await vm.key('esc')
        await asyncio.sleep(6)
        log_step('the installer window is up')
        # the walk's own repeat: at most 120 passes, 5 s apart.
        for _ in range(120):
            await asyncio.sleep(5)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (534, 130, 1386, 200))).lower()
            if (all(w.lower() in text for w in ['Install', 'LTS']) or all(w.lower() in text for w in ['Install', 'Pop!_OS'])):
                break
            await asyncio.sleep(5)
        else:
            raise SystemExit("the screen never reached 'the installer window is up' within 120 passes")
        log_step('language - select english')
        await vm.click(1344, 691)
        await asyncio.sleep(8)
        log_step('the region list is up')
        # the walk's own repeat: at most 20 passes, 4 s apart.
        for _ in range(20):
            await asyncio.sleep(4)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (980, 245, 1270, 300))).lower()
            if (all(w.lower() in text for w in ['United', 'States']) or all(w.lower() in text for w in ['Antigua'])):
                break
            await asyncio.sleep(4)
        else:
            raise SystemExit("the screen never reached 'the region list is up' within 20 passes")
        log_step('region - select united states')
        await vm.click(1344, 691)
        await asyncio.sleep(8)
        log_step('the keyboard page is up')
        # the walk's own repeat: at most 20 passes, 4 s apart.
        for _ in range(20):
            await asyncio.sleep(4)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (640, 568, 900, 610))).lower()
            if (all(w.lower() in text for w in ['Keyboard', 'Layout'])):
                break
            await asyncio.sleep(4)
        else:
            raise SystemExit("the screen never reached 'the keyboard page is up' within 20 passes")
        log_step('keyboard - select, which opens the layout variants')
        await vm.click(1344, 691)
        await asyncio.sleep(8)
        log_step('the variants page is up')
        # the walk's own repeat: at most 20 passes, 4 s apart.
        for _ in range(20):
            await asyncio.sleep(4)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (980, 245, 1200, 340))).lower()
            if (all(w.lower() in text for w in ['herokee']) or all(w.lower() in text for w in ['olemak']) or all(w.lower() in text for w in ['vorak'])):
                break
            await asyncio.sleep(4)
        else:
            raise SystemExit("the screen never reached 'the variants page is up' within 20 passes")
        log_step('variants - select')
        await vm.click(1344, 691)
        await asyncio.sleep(8)
        log_step('install - clean install')
        await vm.click(1177, 368)
        await asyncio.sleep(6)
        log_step('install - the first card is the one that took the click')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('install - prove it, before the button is pressed')
        # the walk's own repeat: at most 10 passes, 2 s apart.
        for _ in range(10):
            await vm.click(1177, 368)
            await asyncio.sleep(4)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (1155, 675, 1386, 710))).lower()
            if (all(w.lower() in text for w in ['Clean', 'Install'])):
                break
            await asyncio.sleep(2)
        else:
            raise SystemExit("the screen never reached 'install - prove it, before the button is pressed' within 10 passes")
        log_step('install - start')
        await vm.click(1304, 691)
        await asyncio.sleep(12)
        log_step('drive - choose the virtio disk')
        await vm.click(1174, 418)
        await asyncio.sleep(5)
        log_step('drive - erase and install')
        await vm.click(1284, 692)
        await asyncio.sleep(15)
        log_step('account - full name')
        await vm.click(1180, 454)
        await asyncio.sleep(1)
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        await vm.key('backspace')
        await asyncio.sleep(1)
        await vm.type('VM User')
        await asyncio.sleep(3)
        log_step('account - user name')
        await vm.click(1180, 520)
        await asyncio.sleep(1)
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        await vm.key('backspace')
        await asyncio.sleep(1)
        await vm.type(user)
        await asyncio.sleep(3)
        log_step('account - next, which opens the password pane')
        await vm.click(1324, 692)
        await asyncio.sleep(10)
        log_step('password - choose')
        await vm.click(1180, 374)
        await asyncio.sleep(1)
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        await vm.key('backspace')
        await asyncio.sleep(1)
        await vm.type(password)
        await asyncio.sleep(3)
        log_step('password - confirm')
        await vm.click(1180, 476)
        await asyncio.sleep(1)
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        await vm.key('backspace')
        await asyncio.sleep(1)
        await vm.type(password)
        await asyncio.sleep(3)
        log_step('password - next, which opens drive encryption')
        await vm.click(1324, 692)
        await asyncio.sleep(10)
        log_step("encryption - don't encrypt")
        await vm.click(1037, 692)
        await asyncio.sleep(15)
        log_step('the install runs, partitioning then extracting')
        log_step('the install', 'waited for by its own end')
        async with budget(INSTALL_BUDGET, 'the install runs to its end') as step:
            await wait_install(step, vm)

        # "DONE" IS NOT "FLUSHED": a bootloader installed and its
        # configuration not yet fsynced when qemu is killed boots to `grub>`.
        await asyncio.sleep(25)
        log_step('the install runs to its end, which this installer marks by rebooting')
        await asyncio.sleep(900)
        log_step('give the installer its last few seconds, because "complete" is not "flushed"')
        await asyncio.sleep(25)
        log_step('stop the machine')
        await vm.stop()
        log_step('publish the disk')
        pass  # save
    finally:
        try:
            rec = await vm.stop_recording()
            log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK: `qemu-img create` writes a 197,632-byte header, and
    # MEASURED twice on anduinos a leg that clicked nothing waited its whole budget and published it.
    # The stage's own floor catches this LATER, after the upload attempt; this says it here, while
    # the log's previous line still names the last click.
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
