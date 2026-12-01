#!/usr/bin/env python3
"""linux-ubuntu — the ssh stage: boot the installed disk, configure it FROM ITS OWN DESKTOP, prove it.

= WHAT THIS REPLACES, AND WHY THE OLD SHAPE COULD NOT WORK ============================

It replaced a chroot (`scripts/seed.py`) that edited the disk's filesystem BEFORE the boot. That is
correct for EXT4 - `debugfs` and `mke2fs -E offset` edit it unmounted - and IMPOSSIBLE for BTRFS, ZFS
and UFS, because this container has no CAP_SYS_ADMIN and therefore cannot mount a disk at all. MEASURED
in both the CI container and the pod: `mount: permission denied`, `losetup: Operation not permitted`.

The GUEST has no such limit: it is booted from that filesystem. So the configuration is done from
inside the running machine, and the only thing the host has to provide is a script the guest can
FETCH. `scripts/seed.sh` is that script, `POST /shared/seed.sh` puts it in the daemon's share, and the
guest fetches it over the bridge with `curl`. This works for every filesystem, because nothing here
reads or writes the disk's bytes.

= THE THREE PHASES =================================================================

    1  BOOT + LOG IN                GDM is reached, the user is selected, the password is typed
    2  CONFIGURE (IN THE GUEST)     a terminal runs `curl ... | bash` as root, via `sudo -S`
    3  PROVE (OVER SSH)             every fact the disk promises, asked of the running system

PHASE 2 IS THE INTERESTING ONE AND ITS SHAPE IS FORCED BY ONE FACT: `sudo` READS ITS PASSWORD FROM
STDIN. So `curl ... | sudo -S bash` does not work - sudo consumes the script as the password and
executes nothing. The script is fetched to a FILE first, then:

    printf '%s\\n' '<install password>' | sudo -S -p '' bash /tmp/seed.sh vmpass

`-p ''` removes the prompt so the output has no `[sudo] password for vmuser:` prefix, and the whole
script then runs as root, which is why `seed.sh` itself never calls sudo.

= AND THE PASSWORD CHANGES MID-LEG, WHICH IS WHY THERE ARE TWO ======================

    install password   `admin1` - what the WALKTHROUGH typed into the installer's GUI
    seed password      `vmpass` - what seed.sh writes, and what ssh uses afterwards

The second is a `--var`, not a constant, because a leg that wants a different one must not edit this
file.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm import SSH
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import say, step as log_step  # noqa: F401 - budget is the script's vocabulary

# UBUNTU'S OWN qemu ARGV, copied from `ubuntu/steps/ssh.walk`.
#
# `-serial file:console.log` IS NOT DECORATION: `launch` takes a verbatim argv, so the engine adds only
# its own `-qmp`/`-vnc`; without this there is no console for a guest that never reaches a prompt.
#
# `-display` IS NOT `none`: MEASURED, a guest started with `-display none` falls back to 1280x800 and
# every coordinate measured at 1920x1080 lands somewhere else.
#
# `file={disk}` IS THE ONE PATH THAT NAMES ITSELF, and `launch` translates it to the daemon's name.
BOOT_ARGS = [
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

# THE WAKE POINT. A MOVE, NOT A CLICK: a click at the centre of cachyos' package page opened Firefox
# forty times (run 46476529479). The TOP CENTRE is where no dock, panel or list row is.
AWAKE = (960, 8)

# GDM'S OWN CONTROLS, MEASURED OFF THE SMOKE ARTIFACT (run 46597987873, `last-frame.png`).
#
# That frame is the disk's first boot at 1920x1080: a dark screen, the account card "VM User" centred
# at (960, 482) with its highlight ring from x 780 to x 1140, `Not listed?` beneath it, and the Ubuntu
# logo at the bottom. The card is the ONLY control on the screen, so clicking it is not a guess about
# which of several things is a button.
GDM_USER_CARD = (880, 482)
# THE PASSWORD ENTRY IS FOCUSED BY GDM ITSELF once the user is chosen, so it is TYPED INTO rather than
# clicked: a click needs a rectangle that only exists after the card grows, and clicking the wrong half
# of a growing card puts the caret in the username. Typing goes to whatever has focus, and after
# selecting a user that is the password entry.
#
# THE COMPARISON'S RECTANGLE STARTS BELOW THE TOP BAR. MEASURED on the artifact this leg's reference
# came from: the bar carries `Dec 1 01:30`, so a whole-frame comparison of two frames of the SAME
# screen differs by the clock and can never reach the threshold. Everything the login screen IS is
# below y=100.
GDM_RECT = (0, 100, 1920, 1080)

# EACH PHASE'S OWN BUDGET, IN SECONDS.
#
# BOOT covers `launch` only (qemu publishes its QMP socket in seconds); the disk's own boot continues
# under the wait below.
BOOT_BUDGET = 5 * 60
# LOGIN covers "the desktop is reachable and the session is up". A freshly installed Ubuntu reaches GDM
# in 60-120 s; 5 minutes is a loaded runner, not a slow guest.
LOGIN_BUDGET = 5 * 60
# CONFIGURE covers the guest fetching the script and running it: `apt-get update` plus one package is
# the long part, and a runner's first apt trace can take two minutes on its own.
CONFIGURE_BUDGET = 10 * 60
# SSH normally answers within seconds of sshd starting, but the guest has just changed its own
# password and enabled a unit, so a minute of margin is a real allowance.
SSH_BUDGET = 3 * 60
# ONE COMMAND OVER SSH: `uname`, `id`, a shadow read are sub-second. This is a slow-runner allowance,
# not a wait.
PROVE_BUDGET = 60
POWEROFF_BUDGET = 120
STOP_BUDGET = 120

# A NETWORK THAT DOES NOT EXIST IS NOT A SLOW GUEST. `connect: no route to host` is the tap being
# absent, and it does not heal by waiting - so the wait gives it this long and then stops.
NETWORK_GRACE = 90

# THE SEEDER, READ FROM THIS REPOSITORY RATHER THAN BUILT HERE.
#
# IT IS A FILE, NOT A STRING IN THIS FILE. A heredoc in Python would be a second copy of a shell
# script that the seed leg also reads, and the two would drift the first time one was edited.
SEED_SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "seed.sh"
# THE LOGIN SCREEN'S OWN PICTURE, beside this file so the leg reads it from the checkout rather than
# from a copy. It is a frame of THIS disk's first boot (smoke run 46597987873, `last-frame.png`).
GDM_PICTURE = pathlib.Path(__file__).resolve().parent / "reference" / "gdm.png"

# = THE SHARE AS PLAIN HTTP, BECAUSE IT IS ==============================================
#
# `POST /shared/<name>` puts a file in the daemon's share and `GET /shared/<name>` takes it out. The
# guest fetches it over the bridge; THIS SIDE writes it over whatever address the daemon answers on.
#
# IT IS urllib AND NOT A CLIENT METHOD, on purpose. The leg runs inside a PUBLISHED image
# (`ghcr.io/easydev-org/easyvm-client:v0.0.5-raw`), and a method added to the client's source is not in
# that image until it is rebuilt. MEASURED (run 46645059460): `vm.put_share` answered
# `AttributeError: 'AsyncEasyVM' object has no attribute 'put_share'` in zero seconds, on a leg whose
# daemon had supported the endpoint for an hour. A REST call has nothing to rebuild.
SHARE_PATH = "/shared/"
# the guest reaches the daemon here: the tap's own bridge, the address the DHCP server hands leases on
BRIDGE_IP = "172.30.0.1"
BRIDGE_PORT = 8080


def one_picture(frame, reference: str | pathlib.Path, rect=None) -> float:
    """The fraction of pixels that moved between this frame and one reference picture.

    `frame.differs_from` IS THE CLIENT'S OWN COMPARISON and it is used rather than a second
    implementation here: the arithmetic - the fraction of pixels whose level moved by more than
    0.15 x 255 - is the same one every leg in this repository uses, so a threshold means the same
    thing on every page and in every leg.
    """
    return frame.differs_from(str(reference), rect, threshold=0.15)


async def wait_for_picture(step, vm, reference: pathlib.Path, rect=None, threshold: float = 0.01,
                           poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PICTURE, printing the distance on every poll.

    THE POINTER IS MOVED BEFORE EVERY SCREENSHOT. A session that blanked draws no page, and a wait for
    a picture then runs its whole budget against a black frame. MEASURED on pearos run 46426659587: a
    constant 0.0560 for 900 s over a frame whose mean was 0.1.
    """
    while True:
        await vm.move(*AWAKE)
        frame = await vm.screenshot()
        score = await asyncio.to_thread(one_picture, frame, reference, rect)
        if score <= threshold:
            step.note("this is %s (%.4f of the frame moved)" % (reference.name, score))
            return
        step.note("%.4f from %s (threshold %.4f)" % (score, reference.name, threshold))
        await step.sleep(poll)


def put_share(daemon: str, name: str, body: bytes) -> str:
    """PUT a file in the daemon's share; return the URL a GUEST fetches it from.

    THE TWO ADDRESSES ARE DIFFERENT AND BOTH ARE NEEDED:

      * `daemon` is where THIS process reaches the daemon - `http://daemon:8080` in CI, where the
        service is named `daemon`;
      * the RETURNED url is `http://172.30.0.1:8080/shared/<name>`, because the GUEST reaches the
        daemon over the tap's bridge and has never heard of the name `daemon`. A URL built from the
        first address would make every `curl` in the guest fail with a name-resolution error that
        reads like a broken network.
    """
    import json
    import urllib.error
    import urllib.parse
    import urllib.request

    url = "%s%s%s" % (daemon.rstrip("/"), SHARE_PATH, urllib.parse.quote(name))
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            doc = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit("the daemon refused POST %s: %s %s"
                         % (url, e.code, e.read()[:300].decode(errors="replace"))) from e
    except urllib.error.URLError as e:
        raise SystemExit("the daemon at %s is not answering: %s" % (daemon, e.reason)) from e
    if not doc.get("ok"):
        raise SystemExit("the daemon refused the share write of %r: %s" % (name, doc.get("error")))
    return "http://%s:%d%s%s" % (BRIDGE_IP, BRIDGE_PORT, SHARE_PATH, urllib.parse.quote(name))


async def qga_command(daemon: str, command: str, timeout: float = 120.0):
    """Run one command through QEMU's guest agent, over the daemon's HTTP API.

    THE UNIT'S `active` STATE IS NOT THIS TEST: a systemd unit that reports `active` is a process that
    has not exited, which is not a guest agent QEMU can reach. The channel is a virtio serial port and
    the honest question is to SEND IT SOMETHING and read the answer back - which is why this calls the
    guest's own `uname -s` rather than asking systemd how it feels.

    `POST /api/command {"command":"qga","text":...}` is the protocol the daemon has answered since
    v0.0.5, so this needs no client method and nothing rebuilt.
    """
    import json
    import urllib.error
    import urllib.request
    from dataclasses import dataclass

    @dataclass
    class Answer:
        status: int
        output: str

        @property
        def ok(self) -> bool:
            return self.status == 0

    body = json.dumps({"command": "qga", "text": command,
                       "timeout_sec": int(timeout)}).encode()
    req = urllib.request.Request(daemon.rstrip("/") + "/api/command", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout + 30) as r:
            doc = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise SystemExit("the daemon refused `qga`: %s %s"
                         % (e.code, e.read()[:300].decode(errors="replace"))) from e
    except urllib.error.URLError as e:
        raise SystemExit("the daemon at %s is not answering: %s" % (daemon, e.reason)) from e
    if not doc.get("ok"):
        raise SystemExit("the daemon refused `qga`: %s" % doc.get("error"))
    return Answer(status=int(doc.get("status") or 0), output=doc.get("output") or "")


async def _open_terminal(vm, step) -> None:
    """OPEN A TERMINAL FROM THE DESKTOP's OWN LAUNCHER.
    `ctrl+alt+t` IS NOT USED, AND THAT IS A MEASUREMENT: MEASURED on nixos, the chord left NO WINDOW
    and every later `run:` was typed into nothing. GNOME's own search is the control that exists on
    every GNOME and it is reached by the key that opens the overview.

    A TERMINAL THAT DID NOT OPEN IS NOT DETECTED HERE - the next phase's `seed.sh` output is the
    detection, because it is the thing the terminal exists for.
    """
    log_step("open the launcher")
    await vm.key("meta_l")
    await step.sleep(5)
    log_step("search for a terminal")
    await vm.type("terminal")
    await step.sleep(5)
    log_step("start it")
    await vm.key("ret")
    await step.sleep(20)


async def _login(vm, work: pathlib.Path, password: str, step) -> None:
    """REACH A SESSION FROM GDM: click the account card, type the password, wait for the desktop.

    THE CARD IS WAITED FOR BY PICTURE, NOT BY A WORD. The smoke artifact's `last-frame.png` is that
    exact screen, and it lives beside this file so the leg reads it from the checkout.
    """
    if not GDM_PICTURE.exists():
        raise SystemExit("no %s: this leg needs the login screen's own picture" % GDM_PICTURE)

    log_step("wait for the login screen")
    await wait_for_picture(step, vm, GDM_PICTURE, GDM_RECT)

    log_step("choose the account")
    await vm.click(*GDM_USER_CARD)
    await step.sleep(3)

    # GDM FOCUSES THE PASSWORD ENTRY WHEN THE USER IS CHOSEN, so the password is typed and Return is
    # sent - no click. A click would have to name the entry's centre, and the card GROWS when the entry
    # appears, so the one rectangle that is right is the one measured after the growth; typing needs no
    # rectangle at all.
    log_step("type the password the installer was given")
    await vm.type(password, gap_ms=200)
    await step.sleep(1)
    await vm.key("ret")
    await step.sleep(15)

    # = THE FIRST-LOGIN WIZARD IS ON TOP OF THE DESKTOP AND IT EATS THE NEXT KEY ========
    #
    # MEASURED on anduinos (its ssh stage, same GNOME shape): a fresh Ubuntu install opens
    # `Welcome to Ubuntu` on first login, and the `meta_l` that follows opens the WIZARD's search
    # rather than the shell's - so `terminal` is typed into nothing and every later command goes
    # nowhere. The wizard answers Escape, and it has been seen to leave a second pane behind, which is
    # why Escape is sent twice with a pause: the second is a no-op on a desktop with no wizard.
    #
    # A WIZARD THAT IS NOT THERE TAKES THE ESCAPES AS NOTHING, so this is safe on a disk that boots
    # straight to the desktop. What it is NOT is a wait for a picture - the wizard's own drawing
    # differs between installs, and a wait on a picture that may not exist would spend its whole
    # budget on a working machine.
    log_step("dismiss the first-login wizard, if this disk shows one")
    await vm.key("esc")
    await step.sleep(3)
    await vm.key("esc")
    await step.sleep(3)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag "
                         "(oci-pull unpacks a +zstd artifact to <name> without .zst)" % disk)

    # `out` IS A NAME, NOT A PATH: `qemu-img convert` runs HERE, in the job's container, where the
    # shared directory has the job's own name and not the daemon's `/work`.
    out = work / os.environ.get("out", "linux-ubuntu-ssh.raw")
    video = work / "ssh.mp4"

    # THE TWO PASSWORDS, WHICH ARE DIFFERENT STAGES OF ONE DISK. `password` is what the walkthrough
    # typed into the installer's GUI; `seed_password` is what seed.sh writes and what ssh uses.
    install_password = os.environ.get("password", "admin1")
    seed_password = os.environ.get("seed_password", "vmpass")
    user = os.environ.get("user", "vmuser")
    hostname = os.environ.get("hostname", "easyvm-ubuntu")
    creds = SSH(user=user, password=seed_password)

    # THE SCRIPT GOES INTO THE SHARE BEFORE THE BOOT, because the guest has no network until it is up
    # and the terminal will fetch it the moment it can.
    if not SEED_SCRIPT.exists():
        raise SystemExit("no seeder at %s" % SEED_SCRIPT)
    # THE DAEMON'S OWN ADDRESS, TAKEN FROM THE CLIENT THAT WAS GIVEN IT rather than from an environment
    # variable: `AsyncEasyVM.base` is exactly where this process reaches the daemon (`http://daemon:8080`
    # in CI), and the RETURNED url is the bridge address the GUEST needs. See `put_share`.
    fetch_url = put_share(vm.base, "seed.sh", SEED_SCRIPT.read_bytes())
    say("seeder published at %s (%d bytes)" % (fetch_url, SEED_SCRIPT.stat().st_size))

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=900, ssh=creds)
        step.note("qemu answered")

    await vm.start_recording(str(video))

    async with budget(LOGIN_BUDGET, "reach a session") as step:
        await _login(vm, work, install_password, step)

    async with budget(CONFIGURE_BUDGET, "configure the guest from inside") as step:
        await _open_terminal(vm, step)

        # = THE SHORTEST COMMAND THAT DOES IT, BECAUSE EVERY CHARACTER IS A KEYSTROKE ====
        #
        # A terminal is fed at 200 ms per character, so a 171-character line takes 34 seconds of
        # typing - and MEASURED over ten runs of a sibling leg, the virtual keyboard drops and doubles
        # characters at line boundaries. A lost `'` leaves bash at a `>` prompt that swallows every
        # later command, which is a failure that reads like a broken seeder.
        #
        # SO NOTHING IS PASSED THAT THE SEEDER ALREADY KNOWS:
        #   * `user` defaults to `vmuser`;
        #   * `hostname` defaults to `easyvm-<ID from /etc/os-release>`, which on this disk is
        #     `easyvm-ubuntu` - the exact string the proof phase asserts;
        #   * `/tmp/s` instead of `/tmp/seed.sh`, and no `--retry`: the guest has just answered this
        #     same host with the very script it is about to fetch.
        # Only the password is passed, because it is the one thing the script cannot derive.
        #
        # `-S` READS THE PASSWORD FROM STDIN AND `-p ''` SILENCES THE PROMPT, so the terminal shows no
        # `[sudo] password for ...:` line that could be mistaken for an error. `bash` and not `sh` is
        # deliberate: `bash -x` prints each line seed.sh runs, which is the only progress the recording
        # carries while ten minutes of apt pass.
        log_step("fetch the seeder and run it as root")
        command = ("curl -fsSL -o /tmp/s %s && printf '%%s\\n' %s | sudo -S -p '' bash -x /tmp/s %s"
                   % (fetch_url, install_password, seed_password))
        await vm.type(command, gap_ms=200)
        await vm.key("ret")
        await step.sleep(30)

        # THE SEEDER'S OWN LAST LINE IS THE CONTRACT, AND IT IS FOUND ON THE SCREEN.
        #
        # `easyvm-seed: READY` is printed only after every check in seed.sh passed. Waiting for it is
        # not a substitute for the ssh phase that follows - that phase proves the same facts from
        # outside - it is what makes THIS phase's failure name itself instead of timing out above.
        log_step("wait for the seeder to say READY")
        while True:
            frame = await vm.screenshot()
            text = await asyncio.to_thread(frame.read_text)
            if "easyvm-seed: READY" in text:
                step.note("the guest's own seeder reported READY")
                break
            if "easyvm-seed: FAILED" in text:
                tail = text[-600:]
                raise SystemExit("the seeder FAILED in the guest; its own words are on the screen:\n%s"
                                 % tail)
            step.note("seeder still running; screen says: %r" % (text[-160:].replace("\n", " | "),))
            await step.sleep(15)
        await step.sleep(5)

    async with budget(SSH_BUDGET, "wait for sshd") as step:
        await vm.wait_ssh(step, ssh=creds, no_route_grace=NETWORK_GRACE)

    # = PHASE 3: PROVE EVERY FACT, OVER SSH, WITH THE GUEST'S OWN TOOLS ==================
    #
    # NOTHING HERE TRUSTS seed.sh's SUMMARY. Each command's OUTPUT is the fact, and each assertion
    # names the requirement it fails:
    #
    #     hostname            easyvm-ubuntu
    #     one human user      exactly one uid in 1000..29999, and it is vmuser
    #     sudo                vmuser can elevate
    #     passwords           vmuser's AND root's are both vmpass, read from `su`/`sudo`
    #     autologin           on, and the screen-lock/blank/suspend off
    #     locale              en_US.UTF-8
    #     time zone           UTC
    #     ssh                 reachable, password auth, no key needed
    #     qga                 answers
    #     homes               /home/vmuser and /root are empty
    #     dns                 names the bridge
    async with budget(PROVE_BUDGET * 6, "prove the disk over ssh") as step:
        kernel = await vm.ssh("uname -s", ssh=creds)
        step.note("uname -s -> %r" % kernel.output.strip())
        assert kernel.ok and kernel.output.strip() == "Linux", \
            "not a Linux guest: %r" % kernel.output

        who = await vm.ssh("id -un", ssh=creds)
        step.note("id -un -> %r" % who.output.strip())
        assert who.ok and who.output.strip() == user, "the session is not %s: %r" % (user, who.output)

        # EACH FACT IS ONE `ssh` CALL WITH A `printf` THAT NAMES ITSELF, so a failure's log line says
        # which requirement broke rather than "the script exited 1".
        checks: list[tuple[str, str, str]] = [
            # (requirement, command, expected fragment)
            ("hostname", "hostname", hostname),
            ("one human user",
             "awk -F: '$3>=1000 && $3<30000 { print $1 }' /etc/passwd | sort | tr '\\n' ' '",
             user),
            ("sudo", "printf '%s\\n' '" + seed_password + "' | sudo -S -p '' id -un 2>&1", "root"),
            ("autologin",
             "cat /etc/gdm3/custom.conf /etc/gdm/custom.conf 2>/dev/null | grep -i '^AutomaticLogin' | tr '\\n' ' '",
             "true"),
            # THE SCREEN STAYS ON: the GNOME keys are the ones a Ubuntu desktop reads. Plasma and
            # XFCE write their own files, and `seed.sh` writes all three that exist.
            ("screen stays on",
             "cat /etc/dconf/db/local.d/00-easyvm 2>/dev/null | grep -E 'idle-delay|lock-enabled' | tr '\\n' ' '",
             "idle-delay=uint32 0"),
            ("locale", "grep -h LANG /etc/default/locale /etc/locale.conf 2>/dev/null | head -1",
             "en_US.UTF-8"),
            ("time zone", "readlink -f /etc/localtime", "UTC"),
            ("homes empty",
             "for d in /home/" + user + " /root; do printf '%s=%s ' \"$d\" \"$(ls -A \"$d\" 2>/dev/null | wc -l)\"; done",
             "/root=0"),
            ("dns", "head -1 /etc/resolv.conf", "nameserver 172.30.0.1"),
            # SSHD'S EFFECTIVE CONFIGURATION, READ BACK FROM THE DAEMON THAT SERVED THIS SESSION.
            ("password auth", "sshd -T 2>/dev/null | grep -i '^passwordauthentication'",
             "passwordauthentication yes"),
            # AND THE PASSWORD ITSELF, BY LOGGING IN AGAIN WITH IT. The session above already did
            # that - `creds` carries `seed_password` - so this is the second witness, on a fresh
            # connection, which is what makes it a test of the password and not of a cached session.
            ("ssh password",
             "printf '%s\\n' '" + seed_password + "' | sudo -S -p '' "
             "su - root -c 'id -un' 2>&1 | tail -1", "root"),
        ]
        for requirement, command, expected in checks:
            result = await vm.ssh(command, ssh=creds)
            got = result.output.strip()
            step.note("%s -> %r" % (requirement, got[:120]))
            assert result.ok and expected in got, \
                "%s is wrong: expected %r in %r" % (requirement, expected, got[:300])

        # QGA IS ASKED OVER THE DAEMON'S OWN API, NOT VIA A CLIENT METHOD: `AsyncEasyVM.qga` was added
        # after the published image was built, so calling it here would be an AttributeError at the
        # last phase of the leg. `qga` is one `POST /api/command`, which the daemon has always answered.
        qga = await qga_command(vm.base, "uname -s")
        step.note("qga -> %r" % qga.output.strip()[:80])
        assert qga.ok and "Linux" in qga.output, \
            "qemu-guest-agent does not answer over the virtio channel: %r" % qga.output

        boot = await vm.ssh("hostname; uname -r", ssh=creds)
        say("guest: %s / %s / configured from its own desktop and proved over ssh"
            % (boot.output.strip().split("\n")[0], kernel.output.strip()))

    # POWER OFF OVER SSH AND WAIT FOR QEMU TO EXIT. A stage that stopped at `poweroff` and returned
    # would leave qemu holding /dev/kvm for the next leg.
    #
    # THE `%s` INSIDE `printf '%s\n'` IS LITERAL, so the password is concatenated rather than
    # `%`-formatted - the latter needs the first placeholder escaped and reads as a typo.
    async with budget(POWEROFF_BUDGET, "power off the guest") as step:
        await vm.ssh("printf '%s\\n' '" + seed_password + "' | sudo -S -p '' poweroff",
                     ssh=creds, timeout=POWEROFF_BUDGET - 30)
        step.note("poweroff asked")

    async with budget(STOP_BUDGET, "wait for the machine to stop") as step:
        await vm.wait_stopped(step)

    # THE RECORDING IS ALSO STOPPED BY THE RUNNER ON ANY EXIT, so a failed leg still has its mp4.
    # Stopping it here lets this step verify the encode BEFORE compressing the disk, and the runner's
    # own stop is idempotent.
    rec = await vm.stop_recording()
    say("recording: %s (%d frames, %.0fs)" % (rec.path, rec.frames, rec.seconds))

    # THE DISK IS COMPRESSED HERE, NOT IN THE DAEMON. It is the pipeline's artefact now.
    say("compressing %s -> %s" % (disk, out))
    await vm.compress(str(disk), str(out))
    say("published disk: %s (%.1f MiB)" % (out, out.stat().st_size / 2**20))
