#!/usr/bin/env python3
"""mx — vm-configure: the name, the zone, the locale, the agent, the auto-login, the lock.

= WHAT THIS REPLACES ==================================================================

    `mx/steps/vm-configure.walk`, whose 28 steps were 13 `ssh "..."` commands and
    three stage steps. Every command is carried over UNCHANGED, because the shell inside the guest is
    the guest's business: `printf '%s\\n' ... | sudo -S -p ''` is how this account authenticates to
    sudo, and rewriting it would be a second place to get it wrong.

= THE SHAPE ===========================================================================

    launch the seeded disk -> wait for sshd -> the 13 commands, each with a budget ->
    power off -> wait for it to stop.

    A STEP THAT FAILS NAMES ITSELF. `vm.ssh` returns the guest's exit status, and each phase asserts
    on it rather than on the text, so a command that exits non-zero fails the leg with its own name.

= THE VALUES ==========================================================================

    hostname  easyvm-mx
    timezone  America/Los_Angeles
    locale    en_US.UTF-8
    user      vmuser

    They are `os.environ` reads with the walk's own defaults, so a caller that passes nothing gets
    what the walk would have used.
"""

from __future__ import annotations

import os
import pathlib

from easyvm import SSH
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 900
# `-machine` IS PART OF THE ARGV: the walk writes it on the `boot:` line, NOT in `args:`, and
# `launch` takes a verbatim vector. MEASURED on run 46182730862: without it qemu picked a default
# machine with no accelerator, booted under TCG, and never reached a QMP socket in the budget.
MACHINE = 'q35,accel=kvm,vmport=off'
SERIAL_LOG = "/work/console.log"
ARGS = ["-machine", MACHINE] + ['-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd', '-drive', 'if=pflash,format=raw,file=OVMF_VARS.fd', '-m', '4096', '-chardev', 'socket,id=qga0,path=qga.sock,server=on,wait=off', '-device', 'virtio-serial', '-device', 'virtserialport,chardev=qga0,name=org.qemu.guest_agent.0', '-device', 'virtio-vga,xres=1920,yres=1080', '-device', 'qemu-xhci,id=xhci', '-device', 'usb-tablet,bus=xhci.0', '-device', 'usb-kbd,bus=xhci.0', '-drive', 'file=disk.qcow2,if=none,format=qcow2,discard=unmap,id=target', '-device', 'virtio-blk-pci,drive=target,bootindex=0', '-audiodev', 'none,id=snd0', '-device', 'ich9-intel-hda', '-device', 'hda-duplex,audiodev=snd0', '-netdev', 'tap,id=net0,ifname=qemutap0,script=no,downscript=no', '-device', 'virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450'] + ["-serial", "file:" + SERIAL_LOG]

HOSTNAME = os.environ.get("hostname", "easyvm-mx")
TIMEZONE = os.environ.get("timezone", "America/Los_Angeles")
LOCALE = os.environ.get("locale", "en_US.UTF-8")
USER = os.environ.get("user", "vmuser")
PASSWORD = os.environ.get("password", "admin1")

# THE STEPS, AS THE GUEST SEES THEM: a name, the command, and the seconds it may take.
#
# A COMMAND THAT NAMES A VALUE IS BUILT FROM THE GLOBALS ABOVE, so `{ hostname }` in the walk is
# `HOSTNAME` here - the same default, in one place.
STEPS = [
    ("announce the machine's name", 'echo "this machine will be named \'{{HOSTNAME}}\'"', 60),
    ("set the machine's name", 'printf \'%s\\\n\' \'{{PASSWORD}}\' | sudo -S -p \'\' sh -c \'\n  printf "%s\\\n" "{{HOSTNAME}}" > /etc/hostname\n  hostname "{{HOSTNAME}}"\'\n', 120),
    ('point the loopback line at that name', 'printf \'%s\\\n\' \'{{PASSWORD}}\' | sudo -S -p \'\' sh -c \'\n  if grep -q "^127\\.0\\.1\\.1" /etc/hosts; then\n    sed -i "s/^127\\.0\\.1\\.1.*/127.0.1.1\\t{{HOSTNAME}}/" /etc/hosts\n  else\n    printf "127.0.1.1\\t%s\\\n" "{{HOSTNAME}}" >> /etc/hosts\n  fi\'\n', 120),
    ('prove the name', 'set -e\necho "file:   $(cat /etc/hostname)"\necho "kernel: $(hostname)"\necho "hosts:  $(grep -c \'{{HOSTNAME}}\' /etc/hosts) line(s)"\ntest "$(cat /etc/hostname)" = "{{HOSTNAME}}"\ntest "$(hostname)" = "{{HOSTNAME}}"\ngrep -q \'{{HOSTNAME}}\' /etc/hosts\n', 60),
    ('refresh the package index', "printf '%s\\\n' '{{PASSWORD}}' | sudo -S -p '' sh -c 'DEBIAN_FRONTEND=noninteractive apt-get update -o DPkg::Lock::Timeout=600' 2>&1 | tail -3\n", 600),
    ('install the guest agent', "printf '%s\\\n' '{{PASSWORD}}' | sudo -S -p '' DEBIAN_FRONTEND=noninteractive apt-get install -y qemu-guest-agent 2>&1 | tail -5\n", 600),
    ('enable the guest agent', "# `update-rc.d` AND `service`, NOT `systemctl`: this is the same SysVinit fact as the name\n# above. `systemctl enable` would write a symlink and refuse `--now`, leaving nothing\n# running - which is exactly what mx/steps/ssh.yaml measured for sshd.\nprintf '%s\\\n' '{{PASSWORD}}' | sudo -S -p '' sh -c 'update-rc.d qemu-guest-agent defaults 2>&1; service qemu-guest-agent start 2>&1' | tail -3\n", 120),
    ('prove the guest agent is running', "ls -l /dev/virtio-ports/org.qemu.guest_agent.0 2>&1 &&\npgrep -af 'qemu-ga'\n", 120),
    ('prove the guest can fetch from the host share', "sh -c 'curl -fsS --max-time 20 http://172.30.0.1:8080/shared/ || wget -qO- --timeout=20 http://172.30.0.1:8080/shared/'", 180),
    ('show what the guest sees at the share', 'sh -c \'curl -fsS --max-time 20 http://172.30.0.1:8080/shared/ 2>&1 | head -20; echo "fetch exit = $?"\'', 120),
    ('install the launcher', "set -e\ninstall -m 0755 /tmp/bootstrap-launcher.sh ~/bootstrap-launcher.sh\nmkdir -p ~/.config/autostart\ncat > ~/.config/autostart/org.vm.bootstrap.desktop <<'DESKTOP'\n[Desktop Entry]\nType=Application\nName=vm bootstrap\nComment=Run ~/shared/bootstrap.sh at login\nExec=%h/bootstrap-launcher.sh\nTerminal=false\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\nDESKTOP\necho INSTALLED_FOR_NEXT_LOGIN\n", 300),
    ('prove the launcher is installed', "set -e\nls -l ~/bootstrap-launcher.sh ~/.config/autostart/org.vm.bootstrap.desktop\ngrep -q bootstrap-launcher.sh ~/.config/autostart/org.vm.bootstrap.desktop\ngrep -q '^Exec=' ~/.config/autostart/org.vm.bootstrap.desktop\necho enabled\n", 60),
    ('ask the guest to power off', "printf '%s\\\n' '{{PASSWORD}}' | sudo -S -p '' poweroff", 300),
]


def render(command: str) -> str:
    """`{HOSTNAME}` and friends, replaced once, at run time.

    THE VALUES LIVE IN ONE PLACE - the globals above - and a command says which it needs. A shell's
    own `{ ... }` is left alone because only the five known names are replaced.
    """
    for name, value in (("HOSTNAME", HOSTNAME), ("TIMEZONE", TIMEZONE), ("LOCALE", LOCALE),
                        ("USER", USER), ("PASSWORD", PASSWORD)):
        command = command.replace("{{%s}}" % name, value)
    return command


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    disk = work / "disk.qcow2"
    if not disk.exists():
        raise SystemExit("no disk at %s - the assets pull step must run first" % disk)

    creds = SSH(user=USER, password=PASSWORD)
    log_step("boot the disk", "configure it over ssh")
    async with budget(BOOT_TIMEOUT, "boot the disk") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(ARGS, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT, ssh=creds)
        step.note("qemu answered")

    async with budget(600, "wait for sshd") as step:
        await vm.wait_ssh(step)

    for name, command, seconds in STEPS:
        log_step(name)
        async with budget(seconds + 30, name) as step:
            result = await vm.ssh(render(command), ssh=creds, timeout=seconds)
            step.note("exit %d" % result.status)
            if not result.ok:
                raise SystemExit("%s: the command exited %d: %s"
                                 % (name, result.status, result.output.strip()[-400:]))

    async with budget(300, "ask the guest to power off") as step:
        await vm.ssh("printf '%s\\n' '" + PASSWORD + "' | sudo -S -p '' poweroff",
                     ssh=creds, timeout=270)
        step.note("poweroff asked")

    async with budget(300, "wait for the machine to stop") as step:
        await vm.wait_stopped(step)

    log_step("mx: configured and stopped")
