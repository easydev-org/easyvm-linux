#!/usr/bin/env python3
"""linux-endeavour - the ssh stage: boot, configure over the guest agent, prove over ssh.

= THE STAGE IS SHARED, AND THIS FILE IS THE THREE THINGS THAT ARE NOT ===================

`lib/sshstage.py` is the whole stage: boot, wait for the qemu guest agent, fetch `scripts/seed.sh`
over the daemon's HTTP share, run it as root with one `qga exec`, wait for the marker it writes, prove
twelve facts over ssh, power off, publish.

WHAT IS HERE IS WHAT DIFFERS: the qemu argv this guest boots with, the hostname smoke-ssh checks, and
the default name of the published disk. TWELVE COPIES OF THE STAGE WOULD BE TWELVE PLACES FOR THE SAME
BUG - which is what driving a desktop turned into: a greeter password that differed per disk, a
`ctrl+alt+t` bound on Cinnamon and not on GNOME, a launcher whose Return activated a category, and a
welcome window that answered no key.

= THE SCREEN IS NOT READ ============================================================

Nothing here types into the guest and nothing compares a page: the agent is a root shell, and the
seeder's own marker file is the verdict. The recording is kept as evidence for a person.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys

# THE SHARED STAGE, imported from the checkout rather than copied. `parents[2]` is the repository root
# (`<repo>/endeavour/steps/ssh.py`), which is how every leg already finds `scripts/seed.sh`.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from lib.sshstage import run as run_stage   # noqa: E402

# endeavour'S OWN qemu ARGV, COPIED FROM THE FILE THIS REPLACED.
#
# `-serial file:console.log` IS NOT DECORATION: `launch` takes a verbatim argv, so the engine adds only
# its own `-qmp`/`-vnc`; without this there is no console for a guest that never reaches a prompt.
#
# `file={disk}` IS THE ONE PATH THAT NAMES ITSELF, and `launch` translates it to the daemon's name.
BOOT_ARGS = [
    "-machine",
    "q35,accel=kvm,vmport=off",
    "-cpu",
    "Skylake-Client-v4",
    "-smp",
    "4",
    "-serial",
    "file:console.log",
    "-drive",
    "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive",
    "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m",
    "4096",
    "-chardev",
    "socket,id=qga0,path=qga.sock,server=on,wait=off",
    "-device",
    "virtio-serial",
    "-device",
    "virtserialport,chardev=qga0,name=org.qemu.guest_agent.0",
    "-device",
    "virtio-vga,xres=1920,yres=1080",
    "-device",
    "qemu-xhci,id=xhci",
    "-device",
    "usb-tablet,bus=xhci.0",
    "-device",
    "usb-kbd,bus=xhci.0",
    "-drive",
    "file={disk},if=none,format=raw,discard=unmap,id=target",
    "-device",
    "virtio-blk-pci,drive=target,bootindex=0",
    "-audiodev",
    "none,id=snd0",
    "-device",
    "ich9-intel-hda",
    "-device",
    "hda-duplex,audiodev=snd0",
    "-netdev",
    "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device",
    "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

HOSTNAME = "easyvm-endeavour"
OUT = "linux-endeavour-ssh.raw"
# THE DISK CONFIGURES ITSELF AT BOOT (a oneshot installed by tools/disk-config.py fetches this leg's
# bootstrap.sh and runs it as root), so the stage does NOT log in at a console or type a seeder - it
# boots, waits for sshd, and proves. Set False to fall back to the console/OCR path.
BOOTSTRAP = True
# THE NAME THE ONESHOT PUBLISHED THIS LEG'S BOOTSTRAP UNDER in the daemon's share (`<leg>-bootstrap.sh`,
# see .github/workflows/endeavour-ssh.yml). The stage reads `<name>.log` back from the same share when the
# bootstrap fails before sshd comes up (nixos), so its reason is visible instead of only a timeout.
BOOTSTRAP_NAME = "endeavour-bootstrap.sh"


async def run(vm, work: pathlib.Path) -> None:
    await run_stage(vm, work, BOOT_ARGS, HOSTNAME, OUT, bootstrap=BOOTSTRAP,
                    bootstrap_name=BOOTSTRAP_NAME)


if __name__ == "__main__":
    raise SystemExit("this is a stage, not a program: run it with easyvm-run-async")
