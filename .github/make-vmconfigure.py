#!/usr/bin/env python3
"""vm-configure, as Python — the step list is `ssh` commands, so the translation is mechanical.

= WHAT THIS FILE DOES AND DOES NOT DO =================================================

    IT TRANSLATES THE `ssh \"...\"` STEPS, which are 20 of the 28. Each has a command and a timeout,
    and both go into `vm.ssh(command, timeout=...)` unchanged - the shell inside the guest is
    unchanged, because those commands are the guest's business and rewriting them would be a second
    place to get `sudo -S -p ''` wrong.

    IT DOES NOT TRANSLATE the three steps that are not ssh: `take the input disk` (the assets pull),
    `boot the disk` (launch), and the final `wait for the machine to stop` / `publish the disk`. Those
    are the STAGE's, not the guest's, and they belong to the script's own beginning and end.

= THE TEMPLATE VARIABLES ==============================================================

    The walk says `{{ hostname }}`, `{{ password }}`, `{{ user }}`, `{{ timezone }}`, `{{ locale }}`,
    `{{ out }}`. In Python those are `os.environ` reads with the SAME defaults the walk's header
    declares, so a caller that passes nothing gets what the walk would have used.

Usage:
    python3 .github/make-vmconfigure.py --all
"""

from __future__ import annotations

import ast
import pathlib
import re
import sys

DISTROS = ["ubuntu", "mint", "zorin", "cachyos", "mx", "popos", "kubuntu", "manjaro", "endeavour",
           "anduinos", "nixos", "pearos"]

# THE WALK'S OWN DEFAULTS, from its header. A distribution that names a different zone or locale has
# it here; the rest use the same values the walk declared.
DEFAULTS = {
    "hostname_prefix": "easyvm",
    "timezone": "America/Los_Angeles",
    "locale": "en_US.UTF-8",
    "user": "vmuser",
    "password": "admin1",
    "host": "172.30.0.1",
}


def ssh_steps(walk: pathlib.Path) -> list[tuple[str, str, int]]:
    """Every `ssh "<command>"` step, in order, WITH ITS OWN NAME and its timeout.

    THE NAME MUST COME FROM THE SAME BLOCK AS THE COMMAND. The first version took the names from a
    separate regex over the whole file and zipped the two lists - and because the walk has 28 steps
    while only 22 are `ssh`, every name was attached to the wrong command: `take the input disk`
    carried `echo "this machine will be named ..."`. A leg that failed would then name a step that
    had already succeeded.

    A COMMAND SPANS SEVERAL LINES IN THIS FORMAT - `ssh "set -e\\necho ..."` - so the parse is by
    STEP, not by line: a step begins at `step \"` and its `ssh \"` value runs until the closing quote
    that is followed by `\\n  timeout` or a blank line.
    """
    text = walk.read_text()
    out: list[tuple[str, str, int]] = []
    for block in re.split(r"\nstep \"", text)[1:]:
        m = re.search(r'\n  ssh "((?:[^"\\]|\\.)*)"', block)
        if not m:
            continue
        # THE BLOCK STARTS IMMEDIATELY AFTER `step "`, so the name is its first quoted string.
        name = block.split('"', 1)[0]
        t = re.search(r"\n  timeout (\d+)", block)
        raw = m.group(1)
        # THE WALK'S ESCAPES ARE SHELL-FACING: `\\n` is a newline the GUEST's shell sees, `\\"` a quote
        # inside the command. Undoing them here and re-escaping for Python would be two translations;
        # instead the command is kept as one string and the escapes are made literal for the guest.
        cmd = raw.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
        out.append((name, cmd, int(t.group(1)) if t else 120))
    return out


TEMPLATE = '''#!/usr/bin/env python3
"""{distro} — vm-configure: the name, the zone, the locale, the agent, the auto-login, the lock.

= WHAT THIS REPLACES ==================================================================

    `{distro}/steps/vm-configure.walk`, whose 28 steps were {ssh_count} `ssh \"...\"` commands and
    three stage steps. Every command is carried over UNCHANGED, because the shell inside the guest is
    the guest's business: `printf '%s\\\\n' ... | sudo -S -p ''` is how this account authenticates to
    sudo, and rewriting it would be a second place to get it wrong.

= THE SHAPE ===========================================================================

    launch the seeded disk -> wait for sshd -> the {ssh_count} commands, each with a budget ->
    power off -> wait for it to stop.

    A STEP THAT FAILS NAMES ITSELF. `vm.ssh` returns the guest's exit status, and each phase asserts
    on it rather than on the text, so a command that exits non-zero fails the leg with its own name.

= THE VALUES ==========================================================================

    hostname  {hostname}
    timezone  {timezone}
    locale    {locale}
    user      {user}

    They are `os.environ` reads with the walk's own defaults, so a caller that passes nothing gets
    what the walk would have used.
"""

from __future__ import annotations

import os
import pathlib

from easyvm import SSH
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = {boot_timeout}
# `-machine` IS PART OF THE ARGV: the walk writes it on the `boot:` line, NOT in `args:`, and
# `launch` takes a verbatim vector. MEASURED on run 46182730862: without it qemu picked a default
# machine with no accelerator, booted under TCG, and never reached a QMP socket in the budget.
MACHINE = {machine!r}
SERIAL_LOG = "/work/console.log"
ARGS = ["-machine", MACHINE] + {args!r} + ["-serial", "file:" + SERIAL_LOG]

HOSTNAME = os.environ.get("hostname", "{hostname}")
TIMEZONE = os.environ.get("timezone", "{timezone}")
LOCALE = os.environ.get("locale", "{locale}")
USER = os.environ.get("user", "{user}")
PASSWORD = os.environ.get("password", "{password}")

# THE STEPS, AS THE GUEST SEES THEM: a name, the command, and the seconds it may take.
#
# A COMMAND THAT NAMES A VALUE IS BUILT FROM THE GLOBALS ABOVE, so `{{ hostname }}` in the walk is
# `HOSTNAME` here - the same default, in one place.
STEPS = {steps}


def render(command: str) -> str:
    """`{{HOSTNAME}}` and friends, replaced once, at run time.

    THE VALUES LIVE IN ONE PLACE - the globals above - and a command says which it needs. A shell's
    own `{{ ... }}` is left alone because only the five known names are replaced.
    """
    for name, value in (("HOSTNAME", HOSTNAME), ("TIMEZONE", TIMEZONE), ("LOCALE", LOCALE),
                        ("USER", USER), ("PASSWORD", PASSWORD)):
        command = command.replace("{{{{%s}}}}" % name, value)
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
        await vm.ssh("printf '%s\\\\n' '" + PASSWORD + "' | sudo -S -p '' poweroff",
                     ssh=creds, timeout=270)
        step.note("poweroff asked")

    async with budget(300, "wait for the machine to stop") as step:
        await vm.wait_stopped(step)

    log_step("{distro}: configured and stopped")
'''


def build(distro: str) -> pathlib.Path | None:
    walk = pathlib.Path(distro) / "steps/vm-configure.walk"
    if not walk.exists():
        return None
    steps = ssh_steps(walk)
    if not steps:
        return None

    # THE BOOT ARGUMENTS AND THE BUDGET come from the same walk as the ssh stage's, because that is
    # the machine this stage boots.
    ssh_walk = pathlib.Path(distro) / "steps/ssh.walk"
    m = re.search(r"^\s*args (\[\[.*?\]\])\s*$", ssh_walk.read_text(), re.M | re.S)
    args = [x for p in ast.literal_eval(m.group(1)) for x in p] if m else []
    bt = re.search(r"^\s*timeout (\d+)\s*$", ssh_walk.read_text(), re.M)
    boot_timeout = int(bt.group(1)) if bt else 900
    mm = re.search(r'^\s*machine "([^"]+)"', ssh_walk.read_text(), re.M)
    machine = mm.group(1) if mm else ""

    # THE STEPS ARE ALREADY `(name, command, seconds)` - produced together, so they cannot drift.
    #
    # AND THE TEMPLATE VARIABLES BECOME PYTHON. The walk says `{{ hostname }}` and the daemon
    # substituted it; in a script those are `os.environ` reads, so each command is turned into an
    # f-string that reads the SAME globals the script declares. `{{`/`}}` inside a shell command
    # (brace expansion) are left alone, which is why only the names below are replaced.
    subst = {"hostname": "HOSTNAME", "timezone": "TIMEZONE", "locale": "LOCALE",
             "user": "USER", "password": "PASSWORD"}
    named = []
    for name, cmd, secs in steps:
        for var, py in subst.items():
            # `{{ x }}` -> `{{X}}`, a marker `render()` replaces at run time. The braces of a
            # shell's own brace-expansion are not `{{ x }}` and are untouched.
            cmd = cmd.replace("{{ %s }}" % var, "{{" + py + "}}")
        named.append((name, cmd, secs))

    # RENDERED BY HAND: a command is a Python expression (it may concatenate a global), so `repr`
    # of the tuple would quote the whole thing and the substitution would never run.
    VARS = ("HOSTNAME", "TIMEZONE", "LOCALE", "USER", "PASSWORD")

    def lit(c: str) -> str:
        """A command as a Python literal; substitutions are applied at RUN TIME by `render`.

        NOT AN f-STRING AND NOT `%`. Both are syntax that a shell command collides with: NixOS's
        `vm-configure` rewrites `configuration.nix` with an awk program full of `{ ... }` blocks and
        `printf \"%s\\n\"` conversions, and an f-string reads the braces as Python while `%` reads
        the conversions as its own. The command is therefore a PLAIN string with `{NAME}` markers,
        and `render()` replaces them once, at the moment the step runs - no syntax at all.
        """
        return repr(c)

    rendered = ",\n".join('    (%r, %s, %d)' % (n, lit(c), sec) for n, c, sec in named)
    steps_literal = "[\n" + rendered + ",\n]"
    body = TEMPLATE.format(
        distro=distro, ssh_count=len(named), steps=steps_literal,
        args=args, boot_timeout=boot_timeout, machine=machine,
        hostname=DEFAULTS["hostname_prefix"] + "-" + distro,
        timezone=DEFAULTS["timezone"], locale=DEFAULTS["locale"],
        user=DEFAULTS["user"], password=DEFAULTS["password"],
    )
    out = pathlib.Path(distro) / "steps/vm-configure.py"
    out.write_text(body)
    ast.parse(body)
    return out


def main(argv: list[str]) -> int:
    if "--all" in argv:
        for d in DISTROS:
            out = build(d)
            if out:
                print("WROTE %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))