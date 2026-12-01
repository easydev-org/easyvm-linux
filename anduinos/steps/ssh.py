#!/usr/bin/env python3
"""anduinos — the ssh stage, as coroutines with a real deadline per step.

= WHAT THIS IS =========================================================================

    A translation of `anduinos/steps/ssh.walk` (22 steps): boot the installed disk, answer the
    desktop's own first-login window, open a terminal, generate the host keys the installer did not,
    start sshd, ask the guest four questions about its OWN sshd, then prove the account over ssh and
    publish the disk.

= THE FOUR FACTS THIS STAGE ASKS THE GUEST, AND WHY EACH IS A SEPARATE STEP ============

    MEASURED: three runs ended on `ssh: unable to authenticate, attempted methods [none password]`
    with sshd `active` and `PasswordAuthentication yes`. That message means the SERVER OFFERED NO
    METHOD THE CLIENT COULD USE, and there are exactly three ways a stock Ubuntu sshd gets there:

        no host keys      sshd starts, then refuses every client in that shape
        no such account   `vmuser` absent (this was the `vmvmuser` bug, an afternoon)
        PAM refuses it    sshd offers `password`, the check fails, this message follows

    The console can answer all three, so it does, and the answers go to the recording. The guest then
    asks ITS OWN sshd with `SSH_ASKPASS`, because the printf'ed answers and a refused password
    together mean PAM divides on the two paths: `sudo` reads `/etc/pam.d/sudo`, sshd reads
    `/etc/pam.d/sshd`, which on Ubuntu carries `pam_nologin`, account expiry and `@include
    common-auth` in an order sudo's does not.

= AND IT ENDS BY PUBLISHING THE DISK, NOT BY `stop kill` =================================

    THIS WALK USED TO END WITH `stop kill` AND NO `save`, and the cost was measured: run 45772653186
    reported success, `push the disk` was skipped, and the vm-configure leg dispatched on its tag
    answered `404 (no linux-anduinos-ssh in the package)`. A `stop kill` is a power cut: it
    publishes nothing, and a qcow2 that was not closed cleanly is the worst input to compress.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm import SSH
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import say, step as log_step  # noqa: F401

# ANDUINOS' OWN qemu ARGV, copied from `anduinos/steps/ssh.walk`. `-serial file:console.log` is added
# because `launch` takes a verbatim vector and the engine contributes only its own `-qmp`/`-vnc`;
# `file={disk}` is the one path that names itself and `launch` translates it to the daemon's name.
BOOT_ARGS = [
    "-machine", "q35,accel=kvm,vmport=off",
    "-display", "none",
    "-serial", "file:console.log",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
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
    "-drive", "file={disk},if=none,format=qcow2,discard=unmap,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=0",
    "-audiodev", "none,id=snd0",
    "-device", "ich9-intel-hda",
    "-device", "hda-duplex,audiodev=snd0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

BOOT_BUDGET = 900
DESKTOP_BUDGET = 90 * 5       # the walk's `max 90, pause 5`
SSH_BUDGET = 90 * 10          # the walk's `max 90, pause 10` - fifteen minutes
PROVE_BUDGET = 120
POWEROFF_BUDGET = 300
STOP_BUDGET = 300


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.qcow2"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must run first" % disk)
    out = work / os.environ.get("out", "linux-anduinos-ssh.qcow2")
    video = work / "ssh.mp4"

    # THE CREDENTIALS ARE SENT ON EVERY CALL: the daemon keeps no account.
    creds = SSH(user=os.environ.get("user", "vmuser"),
                password=os.environ.get("seed_password", "vmpass"))

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
        # THE BOOT MENU, IF THERE IS ONE. An installed AnduinOS boots straight through, and a leg
        # that insisted on a menu would fail on a working system - so Return is sent and a menu that
        # is not there simply takes it as nothing.
        log_step("the disk's boot menu, when it has one")
        await vm.key("ret")
        await asyncio.sleep(10)

        # THE DESKTOP'S OWN FIRST-LOGIN WINDOW IS THE WITNESS, NOT `Activities`.
        #
        # MEASURED on run 45624016210: that leg spent its whole budget reading an empty top bar while
        # the recording showed a complete desktop, because AnduinOS draws its top bar WITHOUT GNOME's
        # `Activities` label and the word was never going to appear. `Welcome Home.` is the body of
        # the `AnduinOS Setup` window this desktop opens on first login: large, centred, and present
        # only once the session is up.
        log_step("the desktop is up")
        async with budget(DESKTOP_BUDGET, "the desktop is up") as step:
            await vm.wait_screen_text(step, ["welcome", "home"], rect=(700, 580, 1250, 660), poll=5)

        # THE WINDOW IS DISMISSED WITH ESCAPE, NOT A CLICK AT ITS BUTTON: a click has to know where a
        # button is on a window that may not have finished drawing, and on this GNOME the dialog
        # answers `esc` (nixos' stage closes the same kind of window that way).
        log_step("close the welcome window")
        await vm.key("esc")
        await asyncio.sleep(3)
        log_step("and anything it left behind")
        await vm.key("esc")
        await asyncio.sleep(3)

        # A TERMINAL FROM THE LAUNCHER, NOT `ctrl+alt+t`: AnduinOS 2.0.6's desktop is GNOME, where
        # that chord is not bound by default - and the nixos stage measured `ctrl+alt+t` leaving no
        # window at all, with every later `run:` typed into nothing.
        log_step("open the launcher")
        await vm.key("meta_l")
        await asyncio.sleep(5)
        log_step("search for a terminal")
        await vm.type("terminal")
        await asyncio.sleep(5)
        log_step("start it")
        await vm.key("ret")
        await asyncio.sleep(20)

        # EVERY COMMAND BELOW USES `printf | sudo -S`, AND THAT IS NOT STYLE.
        #
        # MEASURED on run 45637800502: a `run` whose `sudo -S` had no pipe logged its command and
        # nothing else, `sshd` stayed inactive, and the stage spent its whole fifteen-minute probe
        # budget on `ssh_ready=false` while the machine sat at a desktop. `sudo -S` reads the password
        # from STDIN; with no pipe it waits for a password that never arrives, and the command it
        # prefixes never runs.
        log_step("keep the screen on and unlock sudo")
        await vm.type("xset s off; xset s noblank 2>/dev/null; "
                      "printf '%s\\n' '" + creds.password + "' | sudo -S -v")
        await vm.key("ret")
        await asyncio.sleep(8)

        # THE HOST KEYS FIRST: without them sshd starts and refuses every client in the handshake
        # error above, which reads like a credentials problem and is not one.
        log_step("generate the host keys the installer did not")
        await vm.type("printf '%s\\n' '" + creds.password + "' | sudo -S ssh-keygen -A")
        await vm.key("ret")
        await asyncio.sleep(12)

        log_step("enable and start sshd")
        await vm.type("printf '%s\\n' '" + creds.password + "' | sudo -S systemctl enable --now "
                      "ssh.service; printf '%s\\n' '" + creds.password + "' | sudo -S ufw disable "
                      "2>&1; printf '%s\\n' '" + creds.password + "' | sudo -S systemctl disable "
                      "--now firewalld 2>&1; sudo sysctl -w net.ipv4.conf.all.rp_filter=2 "
                      ">/dev/null 2>&1; sudo sysctl -w net.ipv4.conf.default.rp_filter=2 "
                      ">/dev/null 2>&1; for i in /proc/sys/net/ipv4/conf/*/rp_filter; do echo 2 | "
                      "sudo tee \"$i\" >/dev/null 2>&1; done; echo FIREWALL_OFF")
        await vm.key("ret")
        await asyncio.sleep(15)

        log_step("the unit says it is running")
        await vm.type("systemctl is-active ssh.service")
        await vm.key("ret")
        await asyncio.sleep(6)

        # THE THREE FACTS THAT DECIDE WHETHER SSHD CAN AUTHENTICATE ANYONE, ASKED IN THE GUEST.
        log_step("what the server has to offer")
        await vm.type("ls /etc/ssh/ssh_host_*_key 2>&1 | wc -l; id -un; "
                      "getent passwd %s | cut -d: -f1" % creds.user)
        await vm.key("ret")
        await asyncio.sleep(8)

        log_step("does the account take its password")
        await vm.type("printf '%s\\n' '" + creds.password + "' | sudo -S -v && echo SUDO_OK")
        await vm.key("ret")
        await asyncio.sleep(8)

        # THE GUEST ASKS ITS OWN SSHD, AND ITS OWN ANSWER IS THE ONE THAT MATTERS.
        #
        # `SUDO_OK` AND A REFUSED SSH PASSWORD TOGETHER MEAN PAM DIVIDES ON THE TWO PATHS, so the
        # guest's own `ssh` is asked with `SSH_ASKPASS` supplying the password - the same technique
        # AnduinOS' own acceptance suite uses for exactly this question.
        log_step("the guest asks its own sshd, and says what it answers")
        await vm.type(
            "printf '#!/bin/sh\\nprintf \"%s\\\\n\" " + creds.password + "\\n' > /tmp/ap.sh; "
            "chmod +x /tmp/ap.sh; SSH_ASKPASS=/tmp/ap.sh SSH_ASKPASS_REQUIRE=force DISPLAY=:0 "
            "ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
            "-o PubkeyAuthentication=no -o NumberOfPasswordPrompts=1 "
            + creds.user + "@127.0.0.1 'id -un' 2>&1 | tail -5")
        await vm.key("ret")
        await asyncio.sleep(15)

        # AND NOW FROM THE HOST, WHICH IS WHAT THE PIPELINE ACTUALLY USES.
        log_step("sshd answers for the installer's account")
        async with budget(SSH_BUDGET, "wait for sshd") as step:
            await vm.wait_ssh(step, ssh=creds)

        async with budget(PROVE_BUDGET, "prove the build and the account") as step:
            build = await vm.ssh("grep PRETTY_NAME /etc/os-release", ssh=creds)
            step.note("PRETTY_NAME -> %d" % build.status)
            assert build.ok, "grep PRETTY_NAME failed: %s" % build.output

            who = await vm.ssh("id -un", ssh=creds)
            assert who.ok and who.output.strip() == creds.user, \
                "the session is not %s: %r" % (creds.user, who.output)

            # THE FILE SYSTEM IS REPORTED, NOT JUDGED. This leg used to require ext4 because the
            # repository forced it; the policy is now each installer's own default, so `btrfs` on
            # anduinos is CORRECT and an `ext4` assertion would fail a good install. What must hold
            # is that the root is mounted at all.
            fs = await vm.ssh("findmnt -no FSTYPE /", ssh=creds)
            assert fs.ok and fs.output.strip(), \
                "the root file system could not be read: %r" % fs.output
            say("guest: %s / root is %s" % (who.output.strip(), fs.output.strip()))

        # ASK THE GUEST TO POWER OFF, THEN WAIT FOR QEMU TO EXIT. A stage that stopped at `poweroff`
        # and returned would leave qemu holding /dev/kvm for the next leg.
        log_step("ask the guest to power off")
        async with budget(POWEROFF_BUDGET, "power off the guest") as step:
            await vm.ssh("printf '%s\\n' '" + creds.password + "' | sudo -S -p '' poweroff",
                         ssh=creds, timeout=POWEROFF_BUDGET - 30)
            step.note("poweroff asked")

        log_step("wait for the machine to stop")
        async with budget(STOP_BUDGET, "wait for the machine to stop") as step:
            await vm.wait_stopped(step)
    finally:
        try:
            rec = await vm.stop_recording()
            say("recording: %s (%d frames, %.0fs)" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB" % (out.name, out.stat().st_size / 2**20))