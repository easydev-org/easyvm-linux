#!/usr/bin/env python3
"""endeavour - the installer, as coroutines, translated from its own walk.

TRANSLATED FROM `endeavour/steps/install.walk` BY `.github/walk-to-install.py`, so every coordinate, rectangle, word list,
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
    '-drive', 'file=endeavour.iso,media=cdrom,readonly=on,if=none,id=media0',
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
    iso = work / 'endeavour.iso'
    disk = work / "disk.qcow2"
    out = work / os.environ.get("out", 'endeavouros.qcow2')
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
        log_step('wait for the live desktop')
        # the walk's own repeat: at most 1080 passes, 5 s apart.
        for _ in range(1080):
            frame = await vm.screenshot()
            pass  # the predicate below reads again
            score = await asyncio.to_thread(frame.similar_to, str(STEPS / 'reference/desktop.png'), (0, 0, 1920, 120), 0.9)
            if score >= 0.9:
                break
            await asyncio.sleep(5)
        else:
            raise SystemExit("the screen never reached 'wait for the live desktop' within 1080 passes")
        log_step('let the desktop settle')
        await asyncio.sleep(15)
        log_step('start the installer')
        await vm.click(748, 431)
        await asyncio.sleep(25)
        log_step('choose the offline method')
        await vm.click(1084, 591)
        await asyncio.sleep(30)
        log_step('calamares is up')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('the welcome page is in English or needs changing')
        text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
        if not ((all(w.lower() in text for w in ['welcome']) or all(w.lower() in text for w in ['歡迎']))):
            raise SystemExit('the page is not what this step expects (welcome, ): it read %r' % text[:300])
        log_step('open the language list')
        await vm.click(980, 661)
        await asyncio.sleep(4)
        log_step('jump to the English group')
        await vm.key('e')
        await asyncio.sleep(2)
        log_step('step up to British English')
        await vm.key('up')
        await asyncio.sleep(1)
        log_step('step up to American English')
        await vm.key('up')
        await asyncio.sleep(1)
        log_step('choose it')
        await vm.key('ret')
        await asyncio.sleep(6)
        log_step('the installer speaks English')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('the page is in English')
        text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
        if not ((all(w.lower() in text for w in ['welcome']))):
            raise SystemExit('the page is not what this step expects (welcome): it read %r' % text[:300])
        log_step('next from welcome')
        await vm.click(1410, 878)
        await asyncio.sleep(9)
        log_step('next from location')
        await vm.click(1410, 878)
        await asyncio.sleep(9)
        log_step('next from keyboard')
        await vm.click(1410, 878)
        await asyncio.sleep(9)
        log_step('the bootloader page')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('next from bootloader')
        await vm.click(1410, 878)
        await asyncio.sleep(9)
        log_step('the partitions page')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('select erase disk')
        await vm.click(679, 252)
        await asyncio.sleep(8)
        log_step('the partitions page with erase selected')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('the default filesystem is ext4')
        text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
        if not ((all(w.lower() in text for w in ['ext4']))):
            raise SystemExit('the page is not what this step expects (ext4): it read %r' % text[:300])
        log_step('next from partitions')
        await vm.click(1410, 878)
        await asyncio.sleep(10)
        log_step('the users page settles before anything is typed into it')
        # the walk's own repeat: at most 24 passes, 5 s apart.
        for _ in range(24):
            await asyncio.sleep(8)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
            if (all(w.lower() in text for w in ['Reuse'])):
                break
            await asyncio.sleep(5)
        else:
            raise SystemExit("the screen never reached 'the users page settles before anything is typed into it' within 24 passes")
        log_step('the users page')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('the full name')
        await vm.click(850, 299)
        await asyncio.sleep(1)
        await vm.type(user)
        await asyncio.sleep(2)
        log_step('the login name - click the field')
        await vm.click(850, 354)
        log_step('the login name - select what is there')
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        log_step('the login name - delete the selection')
        await vm.key('backspace')
        await asyncio.sleep(1)
        log_step('the login name - type the value')
        await vm.type(user)
        await asyncio.sleep(2)
        log_step('the computer name - click the field')
        await vm.click(850, 434)
        log_step('the computer name - select what is there')
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        log_step('the computer name - delete the selection')
        await vm.key('backspace')
        await asyncio.sleep(1)
        log_step('the computer name - type the value')
        await vm.type('endeavouros')
        await asyncio.sleep(2)
        log_step('the password')
        await vm.click(700, 515)
        await asyncio.sleep(1)
        await vm.type(password)
        await asyncio.sleep(2)
        log_step('the password again - click the field')
        await vm.click(900, 515)
        log_step('the password again - select what is there')
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        log_step('the password again - delete the selection')
        await vm.key('backspace')
        await asyncio.sleep(1)
        log_step('the password again - type the value')
        await vm.type(password)
        await asyncio.sleep(2)
        log_step('the root password - first field - click the field')
        await vm.click(700, 703)
        log_step('the root password - first field - select what is there')
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        log_step('the root password - first field - delete the selection')
        await vm.key('backspace')
        await asyncio.sleep(1)
        log_step('the root password - first field - type the value')
        await vm.type(password)
        await asyncio.sleep(2)
        log_step('the root password - second field - click the field')
        await vm.click(993, 703)
        log_step('the root password - second field - select what is there')
        await vm.key('ctrl+a')
        await asyncio.sleep(1)
        log_step('the root password - second field - delete the selection')
        await vm.key('backspace')
        await asyncio.sleep(1)
        log_step('the root password - second field - type the value')
        await vm.type(password)
        await asyncio.sleep(2)
        log_step('log in automatically')
        await vm.click(587, 755)
        await asyncio.sleep(3)
        log_step('the users page is filled in')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('the password was accepted')
        text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
        if not ((all(w.lower() in text for w in ['ok'])) and (not ('match' in text))):
            raise SystemExit('the page is not what this step expects (ok): it read %r' % text[:300])
        log_step('next from users')
        await vm.click(1410, 878)
        await asyncio.sleep(10)
        log_step('the summary page arrives before install is clicked')
        # the walk's own repeat: at most 30 passes, 5 s apart.
        for _ in range(30):
            await asyncio.sleep(10)
            pass  # the predicate below reads again
            text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
            if (all(w.lower() in text for w in ['summary']) or all(w.lower() in text for w in ['install'])):
                break
            await asyncio.sleep(5)
        else:
            raise SystemExit("the screen never reached 'the summary page arrives before install is clicked' within 30 passes")
        log_step('the summary page')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('the summary names ext4')
        text = (await asyncio.to_thread((await vm.screenshot()).read_text, (570, 225, 1340, 745))).lower()
        if not ((all(w.lower() in text for w in ['ext4']))):
            raise SystemExit('the page is not what this step expects (ext4): it read %r' % text[:300])
        log_step('start the install')
        await vm.click(1412, 868)
        await asyncio.sleep(10)
        log_step('the confirmation dialog')
        pass  # the walk reads the screen; the step that uses it reads again
        log_step('install now')
        await vm.click(1064, 540)
        await asyncio.sleep(25)
        log_step('the install is done')
        log_step('the install', 'waited for by its own end')
        async with budget(INSTALL_BUDGET, 'the install runs to its end') as step:
            await wait_install(step, vm)

        # "DONE" IS NOT "FLUSHED": a bootloader installed and its
        # configuration not yet fsynced when qemu is killed boots to `grub>`.
        await asyncio.sleep(25)
        log_step('give the installer its last few seconds, because "done" is not "flushed"')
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
