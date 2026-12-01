"""THE SSH STAGE FOR EVERY LINUX LEG, DRIVEN OVER QGA INSTEAD OF THE DESKTOP.

= WHY THIS FILE EXISTS ===============================================================

Twelve legs had twelve `ssh.py` files that each drove a GUI: log in at the greeter, open a terminal
from a launcher, type a script URL into it, close a welcome window. MEASURED on the mint disk, every
one of those steps was a place to fail, and the failures were indistinguishable:

  * the greeter's password differed per disk (`admin1` on a fresh install, `vmpass` after a seed);
  * `ctrl+alt+t` is bound on Cinnamon and NOT on GNOME (measured on nixos);
  * the launcher's search matched the right row and Return activated the CATEGORY instead (captured
    in `menu-search.png`: highlight on `All Applications`, terminal at (478, 656));
  * a welcome window covered the terminal and answered no key (mint's answers none).

AND NONE OF IT WAS NECESSARY. The qemu guest agent is already in every one of these disks - it is
in the qemu argv the leg writes - and `qga exec` runs as **root**:

    {"command": "qga", "text": "exec id -un"}   ->   {"ok": true, "output": "root\\n"}

MEASURED in the sandbox pod, on the mint disk, after the launcher had failed four ways.

= THE PHASES =========================================================================

    1  BOOT, and wait for the agent to answer        - no login, no screen, no keystroke
    2  FETCH the seeder over the HTTP share          - the script is 43 KB; a command line is not
    3  RUN it as root over qga exec                  - one `sh -c`, quoted by the guest's own shell
    4  WAIT for the marker it writes                 - not a sentence on a screen
    5  PROVE every fact over ssh                     - the same twelve checks for every leg

THE SCREEN IS NEVER READ except for the recording, which is evidence for a person rather than an
input to a decision.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request

from easyvm import SSH
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import say, step as log_step

# THE PHASES, IN SECONDS. Each is an allowance for a slow host, not a detection threshold: the phase
# ends the moment its own fact is true.
BOOT_BUDGET = 6 * 60          # qemu answers in seconds; the guest's userspace is what takes minutes
AGENT_BUDGET = 8 * 60         # the guest agent answers once its userspace is up
CONFIGURE_BUDGET = 25 * 60    # a package install through a mirror: 20 measured, plus margin
SSH_BUDGET = 5 * 60           # sshd is enabled by the seeder, so this is a short confirmation
PROVE_BUDGET = 2 * 60
POWEROFF_BUDGET = 2 * 60
STOP_BUDGET = 2 * 60

# A NETWORK THAT DOES NOT EXIST IS NOT A SLOW GUEST. `connect: no route to host` is the tap being
# absent and it does not heal by waiting.
NETWORK_GRACE = 90

# = THE REPOSITORY ROOT IS `parents[1]` FROM HERE, NOT `parents[2]` ===================
#
# MEASURED: `__file__` in THIS module is `<repo>/lib/sshstage.py`, so `parents[1]` is the root. The leg
# files reach the same directory with `parents[2]` (`<repo>/<leg>/steps/ssh.py`), and copying that
# arithmetic here looked for `/repo/scripts/seed.sh` - one directory too high, which answered
#
#     no seeder at /repo/scripts/seed.sh
#
# in zero seconds.
SEED_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "seed.sh"


# ----------------------------------------------------------------------------- the daemon's API


def qga(daemon: str, text: str, timeout: float = 300.0) -> dict:
    """One qemu-guest-agent command, over the daemon's own HTTP API.

    IT IS PLAIN HTTP RATHER THAN A CLIENT METHOD: the leg runs inside a PUBLISHED image
    (`ghcr.io/easydev-org/easyvm-client:v0.0.5-raw`), and a method added to the client's source is not
    in that image until it is rebuilt. MEASURED (run 46645059460): `vm.put_share` answered
    `AttributeError: 'AsyncEasyVM' object has no attribute 'put_share'` in zero seconds, on a leg whose
    daemon had supported the endpoint for an hour.

    A NON-ZERO `status` IS NOT AN ERROR. The daemon runs the line through the guest's `sh -c`, so the
    caller can test (`[ -f /x ]`) and a status of 1 is an answer. `ok: false` is the failure to RUN it.
    """
    payload = {"command": "qga", "text": text, "timeout_sec": int(timeout)}
    req = urllib.request.Request(
        daemon.rstrip("/") + "/api/command",
        data=__import__("json").dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout + 30) as r:
            return __import__("json").loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "HTTP %d: %s" % (e.code, e.read()[:300].decode(errors="replace"))}
    except urllib.error.URLError as e:
        return {"ok": False, "error": "the daemon is not answering: %s" % (e.reason,)}
    except (TimeoutError, OSError) as e:
        # = A TIMEOUT IS "NOT READY YET", NOT A FAILURE ==============================
        #
        # MEASURED: the FIRST `qga exec` after `launch` blocks until the guest's own agent starts, and
        # that is longer than the request's own deadline - so `urllib` raised `TimeoutError` from
        # inside `getresponse()`, which is an OSError and NOT a URLError. It escaped `wait_agent`'s
        # loop and failed the leg 52 s in, on a guest that was still booting.
        #
        # The daemon answered nothing because it had nothing to answer YET; the caller's job is to ask
        # again. Returning the same shape as a refusal keeps one path for "not now".
        return {"ok": False, "error": "no answer in time: %s" % (e,)}


def put_share(daemon: str, name: str, body: bytes) -> str:
    """PUT a file in the daemon's share; return the URL a GUEST fetches it from.

    THE TWO ADDRESSES ARE DIFFERENT AND BOTH ARE NEEDED: `daemon` is where THIS process reaches the
    daemon (`http://daemon:8080` in CI), and the returned URL names the BRIDGE
    (`http://172.30.0.1:8080/shared/...`) because the guest has never heard of the name `daemon`.
    """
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


# ----------------------------------------------------------------------------- the stage


async def wait_agent(step, daemon: str) -> str:
    """WAIT UNTIL THE GUEST AGENT ANSWERS, and say what it says.

    THIS IS THE ONE THING THE WHOLE STAGE NEEDS, and it is a better witness than a screen: the agent
    is a root shell, so if it answers, the guest's own userspace is up - which is exactly the fact a
    login screen only suggests.
    """
    while True:
        doc = qga(daemon, "exec id -un", timeout=20)
        if doc.get("ok") and (doc.get("output") or "").strip():
            who = doc["output"].strip()
            step.note("the guest agent answers, as %r" % who)
            return who
        step.note("agent not answering yet: %s" % (doc.get("error") or doc.get("output") or "?"))
        await step.sleep(5)


async def run(vm: AsyncEasyVM, work: pathlib.Path, boot_args: list[str], hostname: str,
              out_name: str) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag" % disk)

    out = work / os.environ.get("out", out_name)
    video = work / "ssh.mp4"
    user = os.environ.get("user", "vmuser")
    # THE PASSWORD THE SEEDER WRITES. The GUI password (`password`) is not used at all: nothing types
    # into a greeter here, so the only credential that matters is the one the seeder sets.
    seed_password = os.environ.get("seed_password", "vmpass")
    creds = SSH(user=user, password=seed_password)

    # THE SCRIPT GOES INTO THE SHARE, because it is 43 KB and a qemu-guest-agent `exec` takes a
    # COMMAND LINE, not a file. The guest fetches it over the bridge in one short `sh -c`.
    if not SEED_SCRIPT.exists():
        raise SystemExit("no seeder at %s" % SEED_SCRIPT)
    fetch_url = put_share(vm.base, "seed.sh", SEED_SCRIPT.read_bytes())
    say("seeder published at %s (%d bytes)" % (fetch_url, SEED_SCRIPT.stat().st_size))

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in boot_args],
                        overlay=False, timeout_sec=900, ssh=creds)
        step.note("qemu answered")

    await vm.start_recording(str(video))

    async with budget(AGENT_BUDGET, "the guest agent answers") as step:
        who = await wait_agent(step, vm.base)
    assert who == "root", \
        "the guest agent is not root (%r); it is the channel the whole configuration runs over" % who

    async with budget(CONFIGURE_BUDGET, "configure the guest over the agent") as step:
        # = ONE `sh -c` OVER THE AGENT, AND THE GUEST'S OWN SHELL QUOTES IT ================
        #
        # `qga exec <line>` passes the line to `sh -c` INSIDE the guest (see `qgaOne` in the daemon),
        # so the quoting here is the guest's problem and not a second parser's. The fetch is tried
        # with `curl` then `python3`, because a fresh desktop has the second and often not the first.
        #
        # THE MARKER IS REMOVED FIRST so that a disk whose PREVIOUS run left one cannot be mistaken
        # for this run's success - `/run` is tmpfs, but a resumed disk is not.
        log_step("fetch the seeder and run it as root")
        line = ("rm -f /run/easyvm-seed-done; "
                "(curl -fsSL -o /tmp/s '%s' || python3 -c 'import urllib.request as r,sys;"
                "open(\"/tmp/s\",\"wb\").write(r.urlopen(sys.argv[1]).read())' '%s') && "
                "sh -x /tmp/s '%s' '%s' '%s' >/tmp/seed.log 2>&1; "
                "echo SEED_EXIT=$?"
                % (fetch_url, fetch_url, seed_password, user, hostname))
        doc = qga(vm.base, "exec " + line, timeout=CONFIGURE_BUDGET)
        if not doc.get("ok"):
            raise SystemExit("the agent refused the seeder: %s" % doc.get("error"))
        step.note("seeder finished: %r" % (doc.get("output") or "").strip()[-200:])

        # AND ITS OWN MARKER IS THE VERDICT, because the exit status of a `sh -x` that ran a 1000-line
        # script through several `|| true` is not a statement about the disk.
        marker = qga(vm.base, "exec cat /run/easyvm-seed-done 2>/dev/null; echo END",
                     timeout=60)
        text = (marker.get("output") or "")
        if "READY" not in text:
            log = qga(vm.base, "exec tail -40 /tmp/seed.log", timeout=60)
            raise SystemExit("the seeder did not report READY; its own log ends:\n%s"
                             % (log.get("output") or text))

    async with budget(SSH_BUDGET, "wait for sshd") as step:
        await vm.wait_ssh(step, ssh=creds, no_route_grace=NETWORK_GRACE)

    async with budget(PROVE_BUDGET * 5, "prove the disk over ssh") as step:
        checks: list[tuple[str, str, str]] = [
            ("uname", "uname -s", "Linux"),
            ("session user", "id -un", user),
            ("hostname", "hostname", hostname),
            ("one human user",
             "awk -F: '$3>=1000 && $3<30000 { print $1 }' /etc/passwd | sort | tr '\\n' ' '", user),
            ("sudo", "printf '%s\\n' '" + seed_password + "' | sudo -S -p '' id -un 2>&1", "root"),
            ("locale", "grep -h LANG /etc/default/locale /etc/locale.conf 2>/dev/null | head -1",
             "en_US.UTF-8"),
            ("time zone", "readlink -f /etc/localtime", "UTC"),
            # = "NO USER CONTENT" MEANS NOTHING THE USER PUT THERE ======================
            #
            # MEASURED on the mint disk: the home held `Desktop` and `.sudo_as_admin_successful`, and
            # NEITHER IS USER CONTENT -
            #
            #   Desktop                      created by the desktop's own xdg-user-dirs, present in
            #                                every fresh session before the user does anything;
            #   .sudo_as_admin_successful     written by sudo itself on the first successful command,
            #                                which is the SEEDER's sudo. Deleting it would be deleting
            #                                sudo's own note that it has already run.
            #
            # The rest of the runtime set (`~/.cache`, `~/.config`, `~/.local`) is GNOME's and
            # Cinnamon's, and comes back before the next screenshot if removed from a live session. What
            # the requirement is about is a document, a download, a shell history or an ssh key that a
            # previous owner left behind.
            ("no user content in /home/" + user,
             "n=$(ls -A /home/" + user + " 2>/dev/null "
             "| grep -vxE '\\.cache|\\.config|\\.local|Desktop|Documents|Downloads|Music|"
             "Pictures|Public|Templates|Videos|\\.sudo_as_admin_successful|\\.Xauthority|"
             "\\.ICEauthority|\\.bash_history|\\.profile|\\.bashrc' | tr '\\n' ' '); "
             "[ -z \"$n\" ] && echo EMPTY || echo \"LEFT:$n\"", "EMPTY"),
            ("no user content in /root",
             "n=$(ls -A /root 2>/dev/null | tr '\\n' ' '); "
             "[ -z \"$n\" ] && echo EMPTY || echo \"LEFT:$n\"", "EMPTY"),
            ("dns", "head -1 /etc/resolv.conf", "nameserver 172.30.0.1"),
            ("password auth",
             "sudo -n grep -h '^PasswordAuthentication' /etc/ssh/sshd_config "
             "/etc/ssh/sshd_config.d/*.conf 2>/dev/null | tail -1", "yes"),
            # = AUTOMATIC LOGIN, WHATEVER THE DISPLAY MANAGER ==========================
            #
            # MEASURED on the mint disk: `/etc/lightdm/lightdm.conf` carries `autologin-user=vmuser`
            # and there is no GDM file at all - so a check for GDM's `AutomaticLogin` answered
            #
            #     autologin is wrong: expected 'Login' in 'autologin-user=vmuser'
            #
            # about a disk that logs itself in correctly. The two spellings are DIFFERENT CASES of the
            # same idea, so the whole line is printed and the assertion is on the USER: either manager
            # naming this account is the fact, and a disk with neither prints nothing and fails with
            # its own empty answer.
            ("autologin names " + user,
             "{ grep -i '^AutomaticLogin=' /etc/gdm3/custom.conf /etc/gdm/custom.conf 2>/dev/null; "
             "grep -i '^autologin-user=' /etc/lightdm/lightdm.conf 2>/dev/null; "
             "grep -i '^User=' /etc/sddm.conf.d/*.conf 2>/dev/null; "
             "} | tr '\\n' ' '", user),
            ("root has the same password as " + user,
             "sudo -n awk -F: '$1==\"root\"{r=$2} $1==\"" + user
             + "\"{u=$2} END{print (r==u && r!=\"\" && r!=\"!\") ? \"same\" : \"different\"}' "
             "/etc/shadow", "same"),
        ]
        for requirement, command, expected in checks:
            result = await vm.ssh(command, ssh=creds)
            got = result.output.strip()
            step.note("%s -> %r" % (requirement, got[:120]))
            assert result.ok and expected in got, \
                "%s is wrong: expected %r in %r" % (requirement, expected, got[:300])

        # AND THE AGENT ITSELF, which is the channel the next stage may use.
        agent = qga(vm.base, "exec uname -s", timeout=60)
        step.note("agent -> %r" % (agent.get("output") or agent.get("error") or "").strip()[:60])
        assert agent.get("ok") and "Linux" in (agent.get("output") or ""), \
            "the guest agent does not answer: %s" % agent.get("error")

        boot = await vm.ssh("hostname; uname -r", ssh=creds)
        say("guest: %s / %s / configured over the guest agent and proved over ssh"
            % (boot.output.strip().split("\n")[0], boot.output.strip().split("\n")[-1]))

    async with budget(POWEROFF_BUDGET, "power off the guest") as step:
        await vm.ssh("printf '%s\\n' '" + seed_password + "' | sudo -S -p '' poweroff",
                     ssh=creds, timeout=POWEROFF_BUDGET - 30)
        step.note("poweroff asked")

    async with budget(STOP_BUDGET, "wait for the machine to stop") as step:
        await vm.wait_stopped(step)

    rec = await vm.stop_recording()
    say("recording: %s (%d frames, %.0fs)" % (rec.path, rec.frames, rec.seconds))

    say("compressing %s -> %s" % (disk, out))
    await vm.compress(str(disk), str(out))
    say("published disk: %s (%.1f MiB)" % (out, out.stat().st_size / 2**20))
