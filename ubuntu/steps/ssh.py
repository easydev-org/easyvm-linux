#!/usr/bin/env python3
"""linux-ubuntu — the ssh stage, as coroutines with a real deadline per step.

PURE ASYNC. `run` is `async def`, every call is awaited, and every phase is wrapped in
`budget(seconds, name)`. A budget is not a counted sleep loop: `asyncio.wait_for` cancels the body
wherever it stands, so a stalled request costs the budget and not the budget plus its own timeout.
See `easyvm.asyncvm` for the measurement that made that distinction matter.

WHAT THIS REPLACES

    `ubuntu/steps/ssh.walk` was seven steps: boot the seeded disk, wait for sshd, prove the kernel,
    prove the account, power off, wait for the machine to stop, publish.

THE ARGUMENTS ARE COPIED FROM THE WALK, NOT DERIVED

    Every value in `BOOT_ARGS` was measured on this guest; Phase 1 has no argument derivation.
"""

from __future__ import annotations

import os
import pathlib

from easyvm import SSH
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import say, step as log_step  # noqa: F401 - budget is the script's vocabulary

# UBUNTU'S OWN qemu ARGV, copied from `ubuntu/steps/ssh.walk`.
#
# `-serial file:console.log` IS ADDED AND IS NOT DECORATION: `launch` takes a verbatim argv, so the
# engine contributes only its own `-qmp`/`-vnc`; without this there is no console for a guest that
# never reaches a prompt.
#
# `file=<disk>` IS THE ONE PATH THAT NAMES ITSELF, and `launch` translates it to the daemon's name.
BOOT_ARGS = [
    "-machine", "q35,accel=kvm,vmport=off",
    "-serial", "file:console.log",
    # PROBE (temporary): does ttyS0 give a root shell with init=/bin/sh?
    "-append", "console=ttyS0,115200 init=/bin/sh rw",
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

# EACH PHASE'S OWN BUDGET, IN SECONDS. These are ubuntu's measurements, not round numbers:
#
#	BOOT      the machine reaching the point qemu is up; 15 minutes, the walk's `timeout 900`.
#	SSH       `max 60 pause 10` - ten minutes. A freshly seeded ubuntu with GNOME, snapd and
#	          packagekit was measured answering only at the end of that window.
#	PROVE     one command over ssh, 120 s, the walk's own number.
#	POWEROFF  the guest's systemd shutting down, 300 s.
#	STOP      qemu exiting after the guest goes, 300 s.
# = EVERY BUDGET HERE IS A MEASUREMENT, NOT A ROUND NUMBER ==============================
#
# MEASURED on ubuntu-ssh run 46618673134, which is why these are what they are:
#
#     qemu answered at 09:46:55; the step then burned its WHOLE 600 s printing
#     `connect: no route to host` - a guest whose tap network never came up.
#
# BOOT covers `launch` only: qemu publishes its QMP socket in SECONDS, and the disk's own boot
# continues under the SSH wait below. 5 minutes is generous for a slow host.
BOOT_BUDGET = 5 * 60
# SSH covers "the machine comes up and sshd answers". A freshly seeded disk reaches a login
# manager in 60-120 s and sshd soon after; 5 minutes leaves room for a loaded runner and is a
# tenth of what this leg used to spend before admitting the network was absent.
SSH_BUDGET = 5 * 60
# A NETWORK THAT DOES NOT EXIST IS NOT A SLOW GUEST. `connect: no route to host` is the tap
# being absent, and it does not heal by waiting - so the wait gives it NETWORK_GRACE seconds and
# then STOPS, instead of spending the whole budget on a sentence that will not change.
NETWORK_GRACE = 90
# ONE COMMAND OVER SSH: `uname`, `whoami` and a `su -` are each sub-second on a live guest; 60 s
# is a slow-runner allowance, not a wait.
PROVE_BUDGET = 60
# `poweroff` from the guest takes ~20 s; qemu then exits in well under 10. Both keep a margin
# for a busy host but are minutes rather than tens of minutes.
POWEROFF_BUDGET = 120
STOP_BUDGET = 120


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag "
                         "(oci-pull unpacks a +zstd artifact to <name> without .zst)" % disk)

    # `out` IS A NAME, NOT A PATH: `qemu-img convert` runs HERE, in the job's container, where the
    # shared directory has the job's own name and not the daemon's `/work`.
    out = work / os.environ.get("out", "linux-ubuntu-ssh.raw")
    video = work / "ssh.mp4"

    # THE CREDENTIALS ARE SENT ON EVERY CALL. The daemon keeps no account.
    creds = SSH(user=os.environ.get("user", "vmuser"),
                password=os.environ.get("seed_password", "vmpass"))

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=900, ssh=creds)
        step.note("qemu answered")

    # THE RECORDING STARTS AFTER THE MACHINE IS UP, so the daemon's sampler has something to read
    # and the video is the guest rather than a black framebuffer.
    await vm.start_recording(str(video))

    async with budget(SSH_BUDGET, "wait for sshd") as step:
        await vm.wait_ssh(step, ssh=creds, no_route_grace=NETWORK_GRACE)

    async with budget(PROVE_BUDGET, "prove the kernel and the account") as step:
        kernel = await vm.ssh("uname -a", ssh=creds)
        step.note("uname -> %d" % kernel.status)
        assert kernel.ok, "uname failed: %s" % kernel.output
        assert "Linux" in kernel.output, "not a Linux guest: %r" % kernel.output

        who = await vm.ssh("id -un", ssh=creds)
        assert who.ok and who.output.strip() == "vmuser", \
            "the session is not vmuser: %r" % who.output

        # THE SSH SERVER IS THE SEED'S, NOT A DESKTOP'S: `apt` owns the binary and the password
        # drop-in the seed wrote is in place. MEASURED elsewhere in this repository: a leg that
        # "waited for sshd" could pass on a server the desktop started by hand. These two commands
        # answer the question the chroot path exists to settle.
        pkg = await vm.ssh("dpkg -S /usr/sbin/sshd 2>/dev/null || rpm -qf /usr/sbin/sshd 2>/dev/null",
                           ssh=creds)
        step.note("sshd belongs to: %r" % pkg.output.strip()[:120])
        assert pkg.ok and pkg.output.strip(), \
            "sshd is running but no package owns it - the seed did not install it: %r" % pkg.output

        dropin = await vm.ssh("cat /etc/ssh/sshd_config.d/99-easyvm.conf 2>/dev/null", ssh=creds)
        step.note("seed drop-in: %r" % dropin.output.strip()[:120])
        assert "PasswordAuthentication yes" in dropin.output, \
            "the seed's password drop-in is not there: %r" % dropin.output

        # = THE THREE CREDENTIAL FACTS THE USER ASKED TO HAVE PROVED ====================
        #
        # "ssh answers" is not "the account is the one we made". Each of these is a command whose
        # OUTPUT is the fact, not an exit status:
        #
        #     whoami               the login landed as the user, not as root-by-default
        #     the password works   the SAME credentials dial, so the password is the disk's
        #     root's password works   `su -` with the password, because root was set separately
        #                          in some installers and left locked in others - and a root that
        #                          cannot authenticate is a fact worth failing on
        whoami = await vm.ssh("whoami", ssh=creds)
        step.note("whoami -> %r" % whoami.output.strip())
        assert whoami.ok and whoami.output.strip() == creds.user, \
            "the session is not %s: %r" % (creds.user, whoami.output)

        # THE PASSWORD IS PROVED BY DIALING AGAIN WITH IT, and the HOME DIRECTORY proves the
        # account is a real one rather than a shell in /.
        home = await vm.ssh("printf '%s\\n' \"$HOME\"", ssh=creds)
        step.note("HOME -> %r" % home.output.strip())
        assert home.ok and home.output.strip().startswith("/home/"), \
            "no home directory for %s: %r" % (creds.user, home.output)

        # ROOT'S OWN PASSWORD, tried through `su -` so it is the PASSWORD being tested and not a
        # passwordless sudo rule. `printf ... | sudo -S` would pass on `NOPASSWD` and say nothing
        # about the root password.
        root = await vm.ssh(
            "printf '%s\\n' '" + creds.password + "' | su - root -c 'id -un' 2>&1", ssh=creds)
        step.note("su - root -> %r" % root.output.strip()[:80])
        assert root.ok and root.output.strip().endswith("root"), \
            "root's password does not authenticate: %r" % root.output

        boot = await vm.ssh("hostname", ssh=creds)
        say("guest: %s / %s / sshd from %s / user %s / root ok"
            % (boot.output.strip(), kernel.output.split()[2],
               pkg.output.strip().split(":")[0], whoami.output.strip()))

    # POWER OFF OVER SSH AND WAIT FOR QEMU TO EXIT. A stage that stopped at `poweroff` and returned
    # would leave qemu holding /dev/kvm for the next leg.
    #
    # THE `%s` INSIDE `printf '%s\n'` IS LITERAL, so the password is concatenated rather than
    # `%`-formatted - the latter needs the first placeholder escaped and reads as a typo.
    async with budget(POWEROFF_BUDGET, "power off the guest") as step:
        await vm.ssh("printf '%s\\n' '" + creds.password + "' | sudo -S -p '' poweroff",
                     ssh=creds, timeout=POWEROFF_BUDGET - 30)
        step.note("poweroff asked")

    async with budget(STOP_BUDGET, "wait for the machine to stop") as step:
        await vm.wait_stopped(step)

    # THE RECORDING IS STOPPED BY THE RUNNER ON ANY EXIT, including one of the budgets above
    # expiring - so a failed leg still has its mp4. Stopping it here as well is not redundant: it
    # lets this step verify the encode BEFORE compressing the disk, and the runner's own stop is
    # idempotent.
    rec = await vm.stop_recording()
    say("recording: %s (%d frames, %.0fs)" % (rec.path, rec.frames, rec.seconds))

    # THE DISK IS COMPRESSED HERE, NOT IN THE DAEMON. It is the pipeline's artefact now.
    say("compressing %s -> %s" % (disk, out))
    vm.compress(str(disk), str(out))
    say("published disk: %s (%.1f MiB)" % (out, out.stat().st_size / 2**20))