#!/usr/bin/env python3
"""REWRITE EVERY LINUX LEG'S ssh.py AS A THIN WRAPPER OVER `lib/sshstage.py`.

    python3 scripts/gen-ssh-stages.py [leg ...]

= WHY A GENERATOR AND NOT TWELVE HAND-EDITS ==========================================

The stage is now identical for every Linux leg: boot, wait for the guest agent, fetch the seeder over
the HTTP share, run it as root with one `sh -c`, wait for its marker, prove twelve facts over ssh,
power off, publish. What differs per leg is THREE VALUES - the qemu argv it boots with, its default
hostname, and its default output name - so twelve copies of 250 lines would be twelve places for the
same bug to live, which is exactly what the old GUI driving turned into.

= WHAT EACH WRAPPER KEEPS ============================================================

  * `BOOT_ARGS`, read out of the file that is being replaced, so a leg's own qemu wiring is preserved
    byte for byte. The btrfs legs still carry `-display none` and `format=qcow2`: the rules say every
    Linux leg uses `virtio-vga` and its own default filesystem, and BTRFS IS A SEPARATE TASK (those
    legs' disks cannot be written offline and their stage has not been run yet). Changing their argv
    here would be inventing a measurement.
  * the default `hostname`, which smoke-ssh checks (`easyvm-<distroid>`).

= THE TWO THINGS IT DOES CHANGE, DELIBERATELY ========================================

  * `-display none` IS REMOVED FROM ANY VECTOR THAT HAS IT. MEASURED: a guest started with it falls
    back to 1280x800, and this repository's rule is `virtio-vga` at 1920x1080. The screen is no longer
    READ by the stage, but it is still RECORDED, and a recording at the wrong size is a picture nobody
    can compare against a reference.
  * `format=qcow2` BECOMES `format=raw` when the leg's `assets` name `disk.raw` - the pipeline
    publishes raw now, and a `format=qcow2` on a raw file makes qemu refuse the disk.
"""
from __future__ import annotations

import pathlib
import re
import sys

LEGS = {
    # leg:        (hostname,              default out)
    "ubuntu":     ("easyvm-ubuntu",       "linux-ubuntu-ssh.raw"),
    "mint":       ("easyvm-linuxmint",     "linux-mint-ssh.raw"),
    "kubuntu":    ("easyvm-kubuntu",       "linux-kubuntu-ssh.raw"),
    "zorin":      ("easyvm-zorin",         "linux-zorin-ssh.raw"),
    "popos":      ("easyvm-popos",         "linux-popos-ssh.raw"),
    "endeavour":  ("easyvm-endeavour",     "linux-endeavour-ssh.raw"),
    "mx":         ("easyvm-mx",            "linux-mx-ssh.raw"),
    "anduinos":   ("easyvm-anduinos",      "linux-anduinos-ssh.raw"),
    "cachyos":    ("easyvm-cachyos",       "linux-cachyos-ssh.raw"),
    "manjaro":    ("easyvm-manjaro",       "linux-manjaro-ssh.raw"),
    "nixos":      ("easyvm-nixos",         "linux-nixos-ssh.raw"),
    "pearos":     ("easyvm-pearos",        "linux-pearos-ssh.raw"),
}

TEMPLATE = '''#!/usr/bin/env python3
"""linux-{leg} - the ssh stage: boot, configure over the guest agent, prove over ssh.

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
# (`<repo>/{leg}/steps/ssh.py`), which is how every leg already finds `scripts/seed.sh`.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from lib.sshstage import run as run_stage   # noqa: E402

# {leg}'S OWN qemu ARGV, COPIED FROM THE FILE THIS REPLACED.
#
# `-serial file:console.log` IS NOT DECORATION: `launch` takes a verbatim argv, so the engine adds only
# its own `-qmp`/`-vnc`; without this there is no console for a guest that never reaches a prompt.
#
# `file={disk}` IS THE ONE PATH THAT NAMES ITSELF, and `launch` translates it to the daemon's name.
BOOT_ARGS = [
{boot_args}
]

HOSTNAME = "{hostname}"
OUT = "{out}"
# THE DISK CONFIGURES ITSELF AT BOOT (a oneshot installed by tools/disk-config.py fetches this leg's
# bootstrap.sh and runs it as root), so the stage does NOT log in at a console or type a seeder - it
# boots, waits for sshd, and proves. Set False to fall back to the console/OCR path.
BOOTSTRAP = True
# THE NAME THE ONESHOT PUBLISHED THIS LEG'S BOOTSTRAP UNDER in the daemon's share (`<leg>-bootstrap.sh`,
# see .github/workflows/{leg}-seed.yml). The stage reads `<name>.log` back from the same share when the
# bootstrap fails before sshd comes up (nixos), so its reason is visible instead of only a timeout.
BOOTSTRAP_NAME = "{leg}-bootstrap.sh"


async def run(vm, work: pathlib.Path) -> None:
    await run_stage(vm, work, BOOT_ARGS, HOSTNAME, OUT, bootstrap=BOOTSTRAP,
                    bootstrap_name=BOOTSTRAP_NAME)


if __name__ == "__main__":
    raise SystemExit("this is a stage, not a program: run it with easyvm-run-async")
'''


def boot_args_of(leg: str) -> list[str]:
    """THE ONE VECTOR EVERY LINUX LEG BOOTS WITH.

    = IT IS NO LONGER READ PER LEG, AND THAT IS A MEASUREMENT =========================

    The first version copied each leg's own `BOOT_ARGS` out of the file it replaced, so a leg's qemu
    wiring was preserved byte for byte. That was right in principle and wrong here: anduinos and
    cachyos had been written for the OLD engine, and their vectors carried `-cpu Skylake-Client-v4`
    and `-smp 4` from a comment in `smoke.py` - and in CI that query failed with

        BdsDxe: No bootable option or device was found.

    on a disk whose own ESP was verified to hold `/EFI/BOOT/BOOTX64.EFI` (966,768 bytes) and which
    booted to AnduinOS' desktop when launched with the same vector mint uses.

    So there is ONE vector, the one measured on seven legs, and a leg that needs a different one will
    have to say so with its own measurement.
    """
    p = pathlib.Path("%s/steps/ssh.py" % leg)
    if p.exists():
        m = re.search(r'^BOOT_ARGS = \[(.*?)^\]', p.read_text(), re.S | re.M)
        if m:
            items = re.findall(r'"([^"]*)"', m.group(1))
            # = EVERY LEG KEEPS ITS OWN VECTOR; `normalise` ADDS THE SHARED CPU ============
            #
            # An earlier version forced every leg onto mint's vector because anduinos/cachyos reported
            # `No bootable option` with their own - but that was the missing/wrong `-cpu` and device
            # wiring, not the vector itself. The CPU is now added uniformly by `normalise` (every boot
            # uses `-cpu Skylake-Client-v4 -smp 4`), so each leg keeps its own disk/device wiring and
            # only the CPU is standardised. This removes the special-casing that let cachyos drift.
            return items
    # A leg with no ssh.py yet: the vector every ext4 desktop leg shares, which is the one measured on
    # seven of them (the other three are the btrfs legs with their own `-display none`).
    return [
        "-machine", "q35,accel=kvm,vmport=off",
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


def normalise(args: list[str]) -> tuple[list[str], list[str]]:
    """Remove `-display none`, and make the disk raw. Returns (args, notes)."""
    notes = []
    out: list[str] = []
    i = 0
    while i < len(args):
        if args[i] == "-display" and i + 1 < len(args) and args[i + 1] == "none":
            notes.append("removed `-display none` (a guest given it falls back to 1280x800)")
            i += 2
            continue
        a = args[i]
        if a.startswith("file=") and ",format=qcow2" in a:
            a = a.replace(",format=qcow2", ",format=raw")
            notes.append("disk `format=qcow2` -> `format=raw` (the pipeline publishes raw)")
        out.append(a)
        i += 1
    # = EVERY SSH BOOT USES THE SAME CPU AS INSTALL AND SMOKE ==============================
    # MEASURED on cachyos (CI videos, runs 46935811785 and 46948294892 on a FRESHLY INSTALLED disk): the
    # guest kernel-panics at boot (`Attempted to kill init exitcode=0x00000004`) when booted WITHOUT the
    # CPU it was installed on. cachyos/install.py and smoke.py boot with `-cpu Skylake-Client-v4 -smp 4`;
    # the ssh vectors had no -cpu. So the rule is now: EVERY boot - install, smoke, ssh, vm-configure -
    # runs on `-cpu Skylake-Client-v4 -smp 4`. This inserts it right after the `-machine` value when a
    # vector does not already carry it (idempotent: a vector that has -cpu is left alone).
    if "-cpu" not in out:
        for j in range(len(out) - 1):
            if out[j] == "-machine":
                out[j + 2:j + 2] = ["-cpu", "Skylake-Client-v4", "-smp", "4"]
                notes.append("added -cpu Skylake-Client-v4 -smp 4 (same CPU as install/smoke)")
                break
    return out, notes


def main() -> int:
    legs = sys.argv[1:] or list(LEGS)
    for leg in legs:
        hostname, out = LEGS[leg]
        args = boot_args_of(leg)
        args, notes = normalise(args)
        p = pathlib.Path("%s/steps/ssh.py" % leg)
        if not p.parent.is_dir():
            print("%-12s SKIP (no %s/steps)" % (leg, leg))
            continue
        body = "\n".join('    "%s",' % a for a in args)
        # `str.replace` AND NOT `str.format`, because the qemu argv contains `{disk}` - a placeholder
        # an earlier leg's own BOOT_ARGS carries, and one `format` would read as its own field.
        text = (TEMPLATE
                .replace("{boot_args}", body)
                .replace("{hostname}", hostname)
                .replace("{out}", out)
                .replace("{leg}", leg))
        p.write_text(text)
        print("%-12s written (%s)" % (leg, "; ".join(notes) or "argv unchanged"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
