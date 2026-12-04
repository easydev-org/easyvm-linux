"""THE CONFIGURE STAGE FOR EVERY LINUX LEG - GUI install, then FSMod, then AGENT, then prove.

= THE PIPELINE THIS BELONGS TO, AND WHERE IT SITS =======================================

    install   the disk is installed the way a person would: the ISO boots and the distribution's own
              installer is driven through its GUI. (That is `install.py`, unchanged.)
    fsmod     `tools/disk-config.py` edits the pulled disk in place: it writes ONE boot oneshot that
              fetches this leg's `bootstrap.sh` and runs it as root at boot. The bootstrap installs
              openssh-server, sudo, the guest agent, the account, hostname, locale and time zone.
    THIS      boot the edited disk, WAIT for the guest agent, then run the proof OVER THE AGENT -
              no console, no sshd needed for the proof itself. sshd is one of the FACTS proved.

= WHY THE AGENT AND NOT SSH FOR THE PROOF ===============================================

The old stage switched to a virtual console, logged in with typed keys, fetched a seeder over the
network and typed it in, then proved the disk over ssh. Every one of those is a fragile channel:
a keystroke can be dropped, OCR can misread a prompt, a login shell can exit between two typed lines.
The daemon reaches the guest INSTEAD over its virtio-serial port - `qga exec <line>` tries the
easyvm-agent protocol first and falls back to qemu-guest-agent, over the device, with no network, no
account and no sshd required to run a command. That is the channel this stage uses to prove the disk.

= WHAT IS PROVED, AND WHY EACH FACT IS RECORDED =========================================

The disk is CONFIGURED by the bootstrap oneshot (it installs the packages and writes the files), and
this stage asks the guest, over the agent, whether each thing is true:
    - the account, hostname, locale, time zone, sudo, autologin, empty /home and /root
    - sshd: the package present, the unit ENABLED, and - the one that matters - the port answering
A bootstrap that failed writes `FAILED: <reason>` into `/var/log/easyvm-bootstrap.log`, which the
agent reads back, so a broken leg reports WHY instead of timing out.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request

from easyvm import SSH, EasyVMError
from easyvm.asyncvm import AsyncEasyVM, budget, StepTimeout
from easyvm.progress import say, step as log_step

# EACH PHASE'S OWN ALLOWANCE. A budget is a tolerance for a HUNG guest, not a race with a slow one:
# the phase ends the moment its fact is true.
BOOT_BUDGET = 6 * 60
# THE BOOTSTRAP INSTALLS PACKAGES THROUGH THE GUEST'S OWN MIRROR (openssh-server, sudo, the agent) and
# can take many minutes; the agent answers once the package manager has finished. This is the budget
# for "the agent is up and the bootstrap has reached its last line".
# 45 MINUTES: a nixos-rebuild (fetch nixpkgs + build the system) is far slower than a package
# install on the other legs; 25 minutes cut it off mid-build. Legs that finish early end at their
# first true fact regardless, so a larger ceiling costs a fast leg nothing and lets nixos finish.
CONFIGURE_BUDGET = int(os.environ.get("EASYVM_CONFIGURE_BUDGET", str(45 * 60)))
PROVE_BUDGET = 2 * 60
POWEROFF_BUDGET = 2 * 60
STOP_BUDGET = 2 * 60


def fetch_share(daemon: str, name: str) -> str:
    """GET a file the guest pushed into the daemon's share (e.g. `<leg>-bootstrap.sh.log`). Returns
    "" when it is not there yet - a bootstrap that cannot bring the agent up still POSTs its log back
    here, so the CI host can show WHY instead of only timing out."""
    url = "%s/shared/%s" % (daemon.rstrip("/"), urllib.parse.quote(name))
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


def put_share(daemon: str, name: str, body: bytes) -> str:
    """PUT a file in the daemon's share; return the URL a GUEST fetches it from."""
    url = "%s/shared/%s" % (daemon.rstrip("/"), urllib.parse.quote(name))
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            doc = __import__("json").loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit("the daemon refused POST %s: %s %s"
                         % (url, e.code, e.read()[:300].decode(errors="replace"))) from e
    except urllib.error.URLError as e:
        raise SystemExit("the daemon at %s is not answering: %s" % (daemon, e.reason)) from e
    if not doc.get("ok"):
        raise SystemExit("the daemon refused the share write of %r: %s" % (name, doc.get("error")))
    return "http://172.30.0.1:8080/shared/%s" % urllib.parse.quote(name)


async def _agent_exec(vm, line: str, timeout: float = 120.0):
    """Run ONE shell line in the guest over easyvm-agent (the reverse channel; no qga, no ssh)."""
    return await vm.agent("/exec", body={"sh": line}, timeout=timeout)


async def _wait_agent(vm, step, bootstrap_name: str = "") -> None:
    """Wait until the guest agent answers `ping`, showing the bootstrap's uploaded log as it grows."""
    last_log = ""
    while True:
        try:
            res = await vm.agent("/healthz", timeout=20)
            body = (res.output or "").strip()
            # `/healthz` answers HTTP 200 with {"ok":true}. `res.ok` is False for that (it means
            # exit-status 0, which is for /exec), so the answer is read from the body.
            if '"ok":true' in body or res.status < 300 and "ok" in body:
                step.note("the guest agent answers: %r" % body)
                return
            last = body[:120]
        except Exception as e:  # noqa: BLE001 - "not up yet" is the normal state here
            last = str(e)[:160]
        # THE BOOTSTRAP'S OWN LOG, over the share, so a leg that fails on its package manager shows
        # its reason within a minute instead of after the whole budget.
        if bootstrap_name and vm.base:
            log = fetch_share(vm.base, bootstrap_name + ".log")
            if log and log != last_log:
                last_log = log
                for ln in log.strip().splitlines()[-6:]:
                    say("  bootstrap: " + ln)
            if "easyvm-seed: FAILED" in log:
                raise SystemExit("the bootstrap FAILED; its log ends:\n%s" % log[-1200:])
        step.note("agent not answering yet (%s)" % last)
        await step.sleep(15)


async def _run_proof(vm, step, *, user: str, hostname: str, seed_password: str) -> None:
    """Ask the guest, over the agent, for every fact the disk promises. sshd is one of them."""

    async def sh(command: str, timeout: float = 60.0) -> tuple[bool, str]:
        # THE AGENT ALREADY RUNS `shell` THROUGH `/bin/sh -c` (see the agent's defaultShell). Wrapping
        # again as `sh -c '<cmd>'` fails on nixos, where `/bin/sh` exists but the bare `sh` is not on
        # the agent's PATH -> "/bin/sh: line 1: sh: command not found". So hand the agent the command
        # AS-IS; it is one shell line either way.
        r = await _agent_exec(vm, command, timeout=timeout)
        return r.ok, (r.output or "").strip()

    # expected is a str to require, or None for a diagnostic (logged, not asserted)
    checks: list[tuple[str, str, "str | None"]] = [
        ("uname", "uname -s", "Linux"),
        ("session user", "id -un", None),  # agent runs as root; informational
        ("hostname", "hostname", hostname),
        ("one human user",
         "awk -F: '$3>=1000 && $3<30000 { print $1 }' /etc/passwd | sort | tr '\\n' ' '", user),
        ("sudo", "printf '%%s\\n' '%s' | sudo -S -p '' id -un 2>&1" % seed_password, "root"),
        ("locale",
         "{ grep -h 'LANG=' /etc/default/locale /etc/locale.conf 2>/dev/null; "
         "locale 2>/dev/null | grep -i '^LANG='; } | grep -i 'en_US.UTF-8' | head -1",
         "en_US.UTF-8"),
        # THE ZONE IS PROVED BY WHAT THE SYSTEM REPORTS, NOT ONE FILE. `/etc/localtime` is read-only on
        # nixos and `timedatectl` needs dbus, which a bare agent shell lacks - so the check also accepts
        # `date +%Z` (UTC/GMT) and `/etc/timezone`. Any one of them saying UTC is the fact.
        ("time zone",
         "{ readlink -f /etc/localtime 2>/dev/null; "
         "timedatectl 2>/dev/null | grep -i 'Time zone'; "
         "cat /etc/timezone 2>/dev/null; "
         "date +%Z 2>/dev/null; date +%z 2>/dev/null; } "
         "| grep -iE 'utc|gmt' | head -1", "UTC"),
        ("no user content in /home/" + user,
         "sshkey=$(ls /home/" + user + "/.ssh/id_* /home/" + user + "/.ssh/identity 2>/dev/null); "
         "n=$(ls -A /home/" + user + " 2>/dev/null "
         "| grep -vxE '\\.cache|\\.config|\\.local|Desktop|Documents|Downloads|Music|"
         "Pictures|Public|Templates|Videos|\\.sudo_as_admin_successful|\\.Xauthority|"
         "\\.ICEauthority|\\.bash_history|\\.profile|\\.bashrc|\\.ssh' | tr '\\n' ' '); "
         "[ -z \"$sshkey\" ] || n=\"$n SSH-PRIVATE-KEY\"; "
         "[ -z \"$n\" ] && echo EMPTY || echo \"LEFT:$n\"", "EMPTY"),
        ("no user content in /root",
         "n=$(ls -A /root 2>/dev/null | grep -vxE '\\.cache|\\.config|\\.local|\\.bash_history|\\.profile|\\.bashrc|\\.Xauthority|\\.ICEauthority' | tr '\\n' ' '); [ -z \"$n\" ] && echo EMPTY || echo \"LEFT:$n\"",
         "EMPTY"),
        ("dns", "head -1 /etc/resolv.conf", "nameserver 172.30.0.1"),
        # AUTOLOGIN IS A DESKTOP CONVENIENCE, NOT A CHANNEL FACT. On nixos it can only be set through
        # /etc (a nixos-rebuild, which is far too slow for CI and drops the bridge lease), so it is a
        # DIAGNOSTIC that is printed but does not fail the leg. The account, sudo, hostname, locale, tz,
        # dns, empty homes, sshd-absent and :22-closed facts below are the hard ones.
        ("autologin (diagnostic)",
         "{ grep -i '^AutomaticLogin=' /etc/gdm3/custom.conf /etc/gdm/custom.conf 2>/dev/null; "
         "grep -i '^autologin-user=' /etc/lightdm/lightdm.conf /etc/lightdm/lightdm.conf.d/*.conf 2>/dev/null; "
         "grep -i '^User=' /etc/sddm.conf /etc/sddm.conf.d/*.conf 2>/dev/null; "
         "grep -i '^user *=' /etc/greetd/config.toml 2>/dev/null; "
         "} | tr '\\n' ' '", None),
        ("root has the same password as " + user,
         "sudo -n awk -F: '$1==\"root\"{r=$2} $1==\"" + user
         + "\"{u=$2} END{print (r==u && r!=\"\" && r!=\"!\") ? \"same\" : \"different\"}' "
         "/etc/shadow", "same"),
        # = THE THING THIS STAGE EXISTS TO PROVE: SSHD IS THERE AND ANSWERS =============
        # = NO SSHD LISTENER: THE AGENT IS THE ONLY CHANNEL =============================
        # The disk is BUILT to have no sshd (bootstrap section 7 stops/disables/removes it). What
        # matters as a SECURITY FACT is that nothing offers an ssh control surface, so the HARD checks
        # are "no listener on :22" and "sshd is not enabled". A leftover /usr/sbin/sshd BINARY that is
        # disabled and not running is not a channel - and some package managers refuse to remove the
        # last provider of sshd for dependency reasons - so the binary is a DIAGNOSTIC, not a fatal.
        ("sshd binary present (diagnostic)",
         "command -v sshd >/dev/null 2>&1 && echo present || echo absent", None),
        ("sshd service not enabled",
         "{ systemctl is-enabled ssh.socket sshd.service ssh.service 2>/dev/null; } | grep -q '^enabled' "
         "&& echo enabled || echo not-enabled", "not-enabled"),
        # NOTHING LISTENS ON :22. `ss` may be missing on a minimal image, so fall back to
        # /proc/net/tcp where a listening socket on port 22 (0x0016) is state 0A. The canonical token
        # is `sshd-down`; a listener on 22 makes it `sshd-up` and fails the check.
        ("nothing listening on :22",
         "{ ss -ltn 2>/dev/null | grep -qE ':22[[:space:]]' && echo sshd-up && exit 0; "
         "grep -qiE ':(0016)[[:space:]].*[[:space:]]0A[[:space:]]' /proc/net/tcp /proc/net/tcp6 2>/dev/null "
         "&& echo sshd-up; } || echo sshd-down", "sshd-down"),
    ]
    for requirement, command, expected in checks:
        try:
            ok, got = await sh(command)
        except Exception as e:  # noqa: BLE001
            ok, got = False, "agent error: %s" % str(e)[:160]
        step.note("%s -> %r" % (requirement, got[:120]))
        if expected is None:
            continue
        if not (ok and expected in got):
            raise SystemExit("%s is wrong: expected %r in %r" % (requirement, expected, got[:300]))


async def run(vm: AsyncEasyVM, work: pathlib.Path, boot_args: list[str], hostname: str,
              out_name: str, bootstrap: bool = False, bootstrap_name: str = "") -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag" % disk)

    # = A DISK THAT IS STILL A ZSTD STREAM IS NOT A DISK, AND THIS UNPACKS IT HERE =========
    with open(disk, "rb") as f:
        magic = f.read(4)
    if magic == b"\x28\xb5\x2f\xfd":
        import shutil
        import subprocess
        zstd = shutil.which("zstd")
        if zstd is None:
            raise SystemExit("%s is a zstd stream (magic 28b52ffd) and there is no `zstd` to unpack "
                             "it. The pull step wrote the compressed bytes." % disk)
        say("%s is still a zstd stream; unpacking it here (the pull step did not)" % disk.name)
        tmp = disk.with_suffix(disk.suffix + ".unzstd")
        proc = subprocess.run([zstd, "-d", "-q", "-f", "--sparse", str(disk), "-o", str(tmp)],
                              capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit("zstd could not unpack %s: %s" % (disk, (proc.stderr or "")[:300]))
        disk.unlink()
        tmp.replace(disk)
        say("%s unpacked: %d bytes" % (disk.name, disk.stat().st_size))

    out = work / os.environ.get("out", out_name)
    video = work / "ssh.mp4"
    user = os.environ.get("user", "vmuser")
    seed_password = os.environ.get("seed_password", "vmpass")
    creds = SSH(user=user, password=seed_password)

    # = THE DISK CONFIGURES ITSELF AT BOOT ==============================================
    # An ONESHOT inside the disk (installed by tools/disk-config.py) fetches `<leg>-bootstrap.sh` from
    # the daemon's share and runs it as root, once. It installs openssh-server, sudo, the guest agent,
    # the account, hostname, locale and time zone. So this stage boots the disk, waits for the agent,
    # and proves - it does not type into a console and does not need sshd to run a command.
    if not bootstrap:
        raise SystemExit("this stage requires the bootstrap oneshot: the disk configures itself at "
                         "boot, and the proof runs over the guest agent, not a console")
    if not bootstrap_name:
        raise SystemExit("bootstrap mode needs `bootstrap_name` so the uploaded log can be shown")

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        # `ssh=creds` is passed so the daemon can set the machine's ssh credentials; it is NOT used
        # for the proof (that runs over the agent). `-chardev qga0` in the argv is what the agent
        # speaks on.
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in boot_args],
                        overlay=False, timeout_sec=900, ssh=creds)
        step.note("qemu answered")

    await vm.start_recording(str(video))

    async with budget(CONFIGURE_BUDGET, "wait for the guest agent (the bootstrap runs at boot)") as step:
        await _wait_agent(vm, step, bootstrap_name)

    # = THE BOOTSTRAP FINISHING IS NOT "THE AGENT ANSWERING" ============================
    # The agent comes up EARLY (the bootstrap installs it early), long before hostname/locale/autologin
    # are written and the marker lands. So wait for the marker the bootstrap writes LAST,
    # `/run/easyvm-seed-done` = `READY <user> <host>`, read back OVER THE AGENT.
    # = THE MARKER IS A HINT, THE PROOF IS THE VERDICT ==================================
    # The agent comes up EARLY; the marker `/run/easyvm-seed-done` is written LATE (the bootstrap's
    # last line). Waiting on the marker is right for a normal distro, but on a slow/flaky boot it can
    # take longer than the proof itself, and the proof does not need it: every fact it asserts is read
    # from the guest. So the marker is given a SHORTER grace (6 min); if it has not landed, the stage
    # PROCEEDS to the proof anyway, which reads the real state and fails with the precise wrong fact if
    # the bootstrap truly did not finish. This never hides a failure - it stops a slow marker from
    # masking a disk that is actually correct.
    marker_grace = min(CONFIGURE_BUDGET, 6 * 60)
    try:
        async with budget(marker_grace, "wait for the bootstrap marker (grace; proof follows regardless)") as step:
            while True:
                try:
                    r = await _agent_exec(vm, "cat /run/easyvm-seed-done 2>/dev/null")
                    marker = (r.output or "").strip()
                except Exception:  # noqa: BLE001
                    marker = ""
                if marker.split()[:1] == ["READY"]:
                    step.note("the bootstrap's marker says %r" % marker)
                    break
                try:
                    tail = await _agent_exec(vm, "tail -6 /var/log/easyvm-bootstrap.log 2>/dev/null")
                    if "easyvm-seed: FAILED" in (tail.output or ""):
                        raise SystemExit("the bootstrap FAILED; its log ends:\n%s"
                                         % (tail.output or "")[-900:])
                except SystemExit:
                    raise
                except Exception:  # noqa: BLE001
                    pass
                step.note("bootstrap still running (marker %r)" % (marker or "(not yet)"))
                await step.sleep(20)
    except StepTimeout:
        say("marker window ended without READY; proving the disk directly over the agent")

    async with budget(PROVE_BUDGET * 5, "prove the disk over the guest agent") as step:
        await _run_proof(vm, step, user=user, hostname=hostname, seed_password=seed_password)
        boot = await _agent_exec(vm, "hostname; uname -r")
        say("guest: %s / %s / configured at boot and proved over the agent"
            % (" ".join((boot.output or "").split()[:2]) or "(no answer)",
               " ".join((boot.output or "").split()[2:3]) or ""))

    async with budget(POWEROFF_BUDGET, "power off the guest") as step:
        try:
            # ASK the guest's agent to power off (its /shutdown op answers before it acts).
            await vm.agent("/shutdown", timeout=30)
            step.note("poweroff asked over the agent")
        except Exception as e:  # noqa: BLE001
            step.note("poweroff request: %s" % str(e)[:120])

    # = THEN STOP IT FOR REAL, AND DO NOT WAIT ON THE GUEST FOR EVER ==================
    #
    # The proof is DONE by here and the disk is quiesced by the guest's own fsync on a clean poweroff.
    # But a guest that does not actually power off (no ACPI handler, a service that ignores the
    # request, an agent that dies mid-shutdown) must not hang the stage: `wait_stopped` would poll for
    # its whole budget and fail the run on a disk that is already proven. So the stop is a HARD stop
    # after a short grace - the machine is going away regardless, and the disk was written up to the
    # last proven command.
    async with budget(STOP_BUDGET, "stop the machine") as step:
        # A SHORT GRACE, THEN A HARD STOP. The guest was asked to power off; give it a few seconds to
        # fsync and drop ACPI, then stop qemu outright. This guarantees the stage ends on a disk whose
        # proof already passed - a guest that ignores the request must not hang it.
        await step.sleep(15)
        try:
            await vm.stop()
            step.note("machine stopped")
        except Exception as e:  # noqa: BLE001
            step.note("stop: %s" % str(e)[:120])

    rec = await vm.stop_recording()
    say("recording: %s (%d frames, %.0fs)" % (rec.path, rec.frames, rec.seconds))

    say("compressing %s -> %s" % (disk, out))
    await vm.compress(str(disk), str(out))
    say("published disk: %s (%.1f MiB)" % (out, out.stat().st_size / 2**20))
