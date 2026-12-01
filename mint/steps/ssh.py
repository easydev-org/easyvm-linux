#!/usr/bin/env python3
"""linux-mint — the ssh stage: boot the installed disk, configure it FROM ITS OWN DESKTOP, prove it.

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

    1  BOOT + LOG IN                LightDM is reached, the user is selected, the password is typed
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

# MINT'S OWN qemu ARGV, from `mint/steps/ssh.py`.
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
# = ONE POINT IS NOT ENOUGH, MEASURED TWICE IN THIS POD ================================
#
# A single `move` to (960, 8) every 15 seconds did NOT stop GNOME's screen lock: the leg reported
#
#     seeder still running; screen says: 'Dec 1 08:24 | VM User | ubuntu'
#
# - GDM's password box - for two runs in a row. A pointer that is placed at the same coordinate it
# already holds sends a motion event the compositor can coalesce away, and GNOME's idle timer watches
# INPUT, not pointer position. Two different points per poll is still two moves and no button, so it
# cannot press anything, but it is two events the session can see.
#
# THE SAME PROBLEM HAS A SECOND ANSWER, AND THIS LEG USES BOTH: `seed.sh` turns the lock off in its
# FIRST phase (1d), before the packages. That fixes the lock from the moment the seeder starts; these
# two points cover the window before it does, which is where the lock was actually being armed.
AWAKE_POINTS = ((960, 8), (960, 300))

# GDM'S OWN CONTROLS, MEASURED OFF THE SMOKE ARTIFACT (run 46597987873, `last-frame.png`).
#
# That frame is the disk's first boot at 1920x1080: a dark screen, the account card "VM User" centred
# at (960, 482) with its highlight ring from x 780 to x 1140, `Not listed?` beneath it, and the Ubuntu
# logo at the bottom. The card is the ONLY control on the screen, so clicking it is not a guess about
# which of several things is a button.
# = LIGHTDM PUTS ITS PANEL AT THE LEFT EDGE, MEASURED OFF `lightdm.png` =================
#
# The greeter is a full-bleed wallpaper with a small login panel at (96..423, 498..587): the account
# name `VM User` at the top, the password field below it, and NOTHING ELSE on the screen. That is a
# different shape from GDM's centred card, so the two pictures cannot be compared with the same
# rectangle.
#
# THE ACCOUNT IS ALREADY SELECTED, so there is no card to click: LightDM shows one user by default and
# focuses the password field. The click below is a click ON THE FIELD to be sure of focus, and it is
# inside the panel rather than on the wallpaper.
LIGHTDM_PASSWORD_FIELD = (150, 545)
# THE PASSWORD ENTRY IS FOCUSED BY GDM ITSELF once the user is chosen, so it is TYPED INTO rather than
# clicked: a click needs a rectangle that only exists after the card grows, and clicking the wrong half
# of a growing card puts the caret in the username. Typing goes to whatever has focus, and after
# selecting a user that is the password entry.
#
# THE COMPARISON'S RECTANGLE STARTS BELOW THE TOP BAR. MEASURED on the artifact this leg's reference
# came from: the bar carries `Dec 1 01:30`, so a whole-frame comparison of two frames of the SAME
# screen differs by the clock and can never reach the threshold. Everything the login screen IS is
# below y=100.
#
# = AND THE ACCOUNT CARD IS EXCLUDED, BECAUSE ITS CONTENTS ARE THE ONE THING THAT LEGITIMATELY
#   DIFFERS ==============================================================================
#
# MEASURED in the sandbox pod: waiting for `lightdm.png` over `(0,100,1920,1080)` settled at 0.0191 for a
# real login screen and never reached 0.0100, so the wait ran its whole budget on the screen it was
# looking at. 0.0191 x 1920 x 980 is ~36,000 moved pixels - and the account card is 350x107 = 37,450.
# The card carries the account's DISPLAY NAME (`VM User` in the reference, whatever `/etc/passwd`'s
# GECOS says on the disk being seeded) and its avatar, so it is the one region that differs between
# two frames of the SAME login screen.
#
# SO THE COMPARISON IS THE SCREEN AROUND THE CARD: everything below the top bar, minus the card's own
# rectangle (784..1134 by 449..556, measured off `lightdm.png`). A login screen still matches at 0.0000
# whatever the account is called, and a DESKTOP still differs by the whole wallpaper.
LOGIN_RECTS = (
    (0, 0, 1920, 490),          # everything above the panel
    (0, 595, 1920, 1080),       # everything below it
    (430, 490, 1920, 595),      # the wallpaper band to the RIGHT of the panel
)


# THE GREETER'S OWN MEAN LUMINANCE, MEASURED OFF `lightdm.png`: 34.8, with p10/p50/p90 all equal to 34
# (a flat, dim backdrop). This is the number that tells the greeter from a black screen, which the
# picture test alone cannot do - see the wait below.
LOGIN_BRIGHTNESS = 34.8


def login_score(frame, reference) -> float:
    """How far this frame is from the login screen, IGNORING the account card.

    THE SCORE IS THE LARGEST OF THE BANDS, not the average: a band that is completely different
    (the desktop's wallpaper above the card, say) must not be diluted by three bands that happen to
    match. Taking the worst band is the same rule a full-frame comparison applies, restricted to the
    parts of the screen that do not legitimately change.
    """
    return max(one_picture(frame, reference, rect) for rect in LOGIN_RECTS)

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
# = TWENTY MINUTES, BECAUSE THIS PHASE IS A PACKAGE INSTALL AND NOT A SCREEN WAIT ====
#
# MEASURED on the mint disk in the sandbox pod: `configure the guest from inside` hit its 600 s budget
# with the seeder still in `apt-get`, and the disk had grown 0 MiB over a 15 s sample - it was waiting
# on the network, not working slowly. A guest that reaches its own mirror through a proxy pays for
# metadata, a dependency solve and one package per call, and the FIRST apt run on a fresh disk is the
# slowest one there is.
#
# THE BUDGET IS NOT A DETECTION THRESHOLD: the phase ends the moment the guest's own marker says so
# (`/run/easyvm-seed-done`), and this number only decides how long a HUNG one is tolerated. A
# CONFIGURE_BUDGET that is too small does not fail faster, it fails on a seeder that would have
# finished - which is exactly what happened here.
CONFIGURE_BUDGET = 20 * 60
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
LOGIN_PICTURE = pathlib.Path(__file__).resolve().parent / "reference" / "lightdm.png"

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
        for point in AWAKE_POINTS:
            await vm.move(*point)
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
    """OPEN ONE TERMINAL, from the desktop's own launcher.

    = WHY THE LAUNCHER AND NOT THE CHORD ================================================

    `ctrl+alt+t` is unbound on some desktops - MEASURED on nixos, where it opened no window at all and
    every later `run:` was typed into nothing. The launcher's own search exists on every GNOME and
    Cinnamon and is reached by the key that opens the overview.

    = AND WHY ONLY ONE ===================================================================

    MEASURED on the mint disk: this used to try the chord AND the launcher, so TWO terminals opened.
    Every later keystroke went to whichever had focus while the seeder ran in the other, and the frame
    at failure was a bare desktop - the window doing the work had been closed with the one that was
    focused. One method, one window.

    A TERMINAL THAT DID NOT OPEN IS NOT DETECTED HERE, ON PURPOSE: the next phase's seeder writes to
    the screen, and the marker file it creates is read over ssh. A terminal that never opened produces
    neither, and the wait says so by name.
    """
    # = TWO WAYS TO OPEN A TERMINAL WERE OPENING TWO TERMINALS ======================
    #
    # MEASURED on the mint disk: the chord opened a terminal AND the launcher opened another, so every
    # later keystroke went to whichever had focus while the seeder ran in the other. The frame at
    # failure was a bare desktop - the window that was doing the work had been closed with the one
    # that was focused.
    #
    # ONE METHOD, AND IT IS THE LAUNCHER. It is the control that exists on every GNOME and Cinnamon
    # (the chord is unbound on some desktops - measured on nixos, where it opened nothing), and it
    # leaves exactly one terminal focused.
    log_step("open a terminal from the launcher")
    await vm.key("meta_l")
    await step.sleep(5)
    await vm.type("terminal")
    await step.sleep(5)
    await vm.key("ret")
    await step.sleep(20)


async def _login(vm, work: pathlib.Path, candidates: list[str], step) -> str:
    """REACH A SESSION FROM GDM, trying each password in turn; return the one that worked.

    = WHY THIS TRIES MORE THAN ONE PASSWORD ==========================================

    MEASURED in the sandbox pod: the published `linux-ubuntu` disk's `/etc/shadow` carries a hash
    whose salt matches `vmpass` and NOT `admin1`, and its account is already `vmuser`. So the disk
    being seeded is a disk that has ALREADY been seeded at least once, and the GUI password the
    installer was given no longer logs it in.

    A FAILED GDM LOGIN LOOKS EXACTLY LIKE A LOCKED SCREEN - the same account card, the same
    `Not listed?` - and every later keystroke goes into a password box instead of a terminal. Two runs
    were spent reading "the seeder never finished" about a seeder that had never started. The fix is
    to TRY, and to say which one the disk accepted.

    = THE SCREEN IS THE WITNESS THAT THE LOGIN WORKED ================================

    `dismiss the first-login wizard` cannot tell a desktop from a password box. So after each attempt
    the frame is compared with `lightdm.png` again: still the login screen means THE PASSWORD WAS WRONG,
    and the next candidate is tried. That is a picture test, like every other page in this repository,
    and it is the only thing here that can distinguish the two screens a wrong password produces.
    """
    if not LOGIN_PICTURE.exists():
        raise SystemExit("no %s: this leg needs LightDM's own picture" % LOGIN_PICTURE)

    # = THE DISK MAY AUTOLOGIN, SO THE WAIT IS FOR A SESSION, NOT FOR A LOGIN SCREEN =====
    #
    # MEASURED in the sandbox pod: `wait_for_picture(gdm.png)` sat at 0.4408 for its whole budget while
    # the guest was fine - because a PREVIOUS seed had written
    #
    #     [daemon]
    #     AutomaticLoginEnable=true
    #     AutomaticLogin=vmuser
    #
    # into `/etc/gdm3/custom.conf`, so the login screen flashes past and the desktop appears on its
    # own. The leg then waited for a screen the disk had been configured never to show.
    #
    # AND THE SEED SETS THAT ON PURPOSE: automatic login IS a requirement of a finished disk. So this
    # cannot be "wait for the login screen" - it has to be "wait until there is a session", and there
    # are TWO ways that happens:
    #
    #     the login screen appears   -> click the card and type a password (the code below)
    #     a desktop appears         -> already logged in; nothing to click
    #
    # THE TWO ARE TOLD APART BY THE SAME PICTURE TEST: `lightdm.png` matching means the login screen;
    # ANYTHING ELSE that is not a black frame means a session is up. A still-blacking screen is
    # skipped, because a desktop that has not drawn yet looks like neither.
    log_step("wait for a login screen or a desktop (the disk may autologin)")
    autologged_in = False
    while True:
        for point in AWAKE_POINTS:
            await vm.move(*point)
        frame = await vm.screenshot()
        score = await asyncio.to_thread(login_score, frame, LOGIN_PICTURE)
        login_brightness = await asyncio.to_thread(frame.mean_brightness)
        # = THE PICTURE TEST ALONE CANNOT TELL THE GREETER FROM A BLACK SCREEN ==========
        #
        # MEASURED with this repository's own pictures, over the bands that exclude the account card
        # (which legitimately carries a different name on every disk):
        #
        #     the GDM greeter          score 0.0000
        #     a GRUB screen (3/255)    score 0.0062   <-- would PASS a 0.01 threshold
        #     a boot splash (15/255)   score 0.0045   <-- would PASS a 0.01 threshold
        #
        # because a greeter and a black screen are BOTH uniform and dark: excluding the card leaves
        # almost nothing for the difference to be made of. That is why the CI run walked into a
        # `grub>` prompt believing it had found the login screen.
        #
        # WHAT SEPARATES THEM IS THE ABSOLUTE LUMINANCE, AND IT IS SHARP: the greeter's own mean is
        # 34.8 with p10/p50/p90 ALL equal to 34 (a flat, dim backdrop), a GRUB screen is 3, a dark
        # splash is under 20, and a desktop is 119. So the greeter is recognised by "the picture
        # matches AND the screen is lit like the greeter it was measured from", and the band is
        # generous in both directions because only a screen within 20 of 34.8 can be this screen.
        if score <= 0.01 and abs(login_brightness - LOGIN_BRIGHTNESS) <= 8:
            step.note("this is the login screen (%.4f, brightness %.1f)" % (score, login_brightness))
            break
        # = A LIT FRAME IS NOT A DESKTOP, AND THAT COST A CI RUN =======================
        #
        # MEASURED (ubuntu-ssh CI run 4668663065, the first run of this leg against the published
        # disk): two seconds after qemu answered, this loop reported
        #
        #     a desktop is already up (0.0155 from the login screen, brightness 3.03) - automatic
        #     login did this
        #
        # and everything after it was typed into a **GRUB SHELL**:
        #
        #     error: syntax error.
        #     error: Incorrect command.
        #     grub> _
        #
        # TWO FAULTS IN ONE LINE OF MY OWN CODE:
        #
        #   1. `mean_brightness()` RETURNS 0..255, NOT 0..1. The threshold was `0.02`, which is
        #      satisfied by ANY frame - so the "still black" branch could never be taken and a
        #      black GRUB screen counted as a desktop.
        #   2. EVEN A CORRECT THRESHOLD IS THE WRONG TEST: "not the login screen and not black" is
        #      also true of the firmware menu, a GRUB prompt, and a boot splash. Measured off this
        #      repository's own pictures: an Ubuntu desktop has mean 119.4 / std 91.6; the GDM
        #      greeter 34.8 / 8.8; a GRUB screen ~3 / ~2. There is a 40x gap between a desktop and a
        #      GRUB screen, and it is the desktop's WALLPAPER that creates it.
        #
        # SO THE TEST IS "LIT LIKE A DESKTOP", and the number is a measurement, not a preference:
        # mean >= 30 is above every dark screen this repository has measured (GRUB 3, splash <20)
        # and below the darkest real desktop (119). A desktop that has not drawn yet, a boot splash,
        # a GRUB prompt and a black framebuffer all fall below it and are waited out.
        brightness = await asyncio.to_thread(frame.mean_brightness)
        if brightness < 30:
            step.note("not a desktop yet (brightness %.1f of 255 - a desktop measures ~119, a GRUB "
                      "screen ~3); waiting" % brightness)
            await step.sleep(3)
            continue
        step.note("a desktop is up (%.4f from the login screen, brightness %.1f) - automatic login "
                  "did this" % (score, brightness))
        autologged_in = True
        break

    if autologged_in:
        # NOTHING TO TYPE. The card and the password below are for a disk that shows a greeter.
        #
        # `""` IS RETURNED, NOT A PASSWORD, AND THAT IS NOT A DETAIL: reporting `candidates[0]` here
        # would be claiming the disk ACCEPTED a password nobody typed - and the next phase uses the
        # returned value, so it would then print "the disk accepted the GUI password" about an
        # automatic login. An empty string means "no password was used"; the caller says so.
        # = MINT'S WELCOME WINDOW IS NOT DISMISSED BY ESC, AND IT COVERS THE TERMINAL ====
        #
        # MEASURED on this disk, in the sandbox pod: `seed.sh` never ran because the terminal was
        # never reachable - the frame at failure was
        #
        #     Welcome to Linux Mint        [Let's go!]        (x) close
        #
        # a window that Escape does NOT close on Cinnamon. Every later keystroke went to it, so the
        # leg spent its whole 600 s budget waiting for an sshd that was never installed.
        #
        # THE CLOSE BUTTON IS (1343, 262), MEASURED off that same frame: the window spans x 558..1360
        # and its title bar is at y ~262, so the X is the last control in that bar. A CLICK, not a
        # key, because this is the one dialog on this desktop that answers no key.
        log_step("close Mint's Welcome window, which covers the terminal")
        await vm.click(1343, 262)
        await step.sleep(3)
        return ""

    for attempt, password in enumerate(candidates, 1):
        log_step("choose the account (attempt %d of %d)" % (attempt, len(candidates)))
        # = LIGHTDM HAS ONE ACCOUNT AND FOCUSES ITS PASSWORD FIELD ==================
        #
        # There is no card to choose: the panel already names `VM User` and the cursor is in the
        # password box. The click is on the FIELD, so a session that somehow lost focus still gets it
        # back - and it is inside the panel, where a stray click cannot pick a wallpaper menu.
        await vm.click(*LIGHTDM_PASSWORD_FIELD)
        await step.sleep(2)

        # GDM FOCUSES THE PASSWORD ENTRY WHEN THE USER IS CHOSEN, so the password is typed and Return
        # is sent - no click. A click would have to name the entry's centre, and the card GROWS when
        # the entry appears, so the one rectangle that is right is the one measured after the growth;
        # typing needs no rectangle at all.
        log_step("type a candidate password")
        await vm.type(password, gap_ms=200)
        await step.sleep(1)
        await vm.key("ret")
        await step.sleep(15)

        # STILL THE LOGIN SCREEN MEANS THIS PASSWORD IS WRONG.
        score = await asyncio.to_thread(login_score, await vm.screenshot(), LOGIN_PICTURE)
        if score > 0.01:
            step.note("attempt %d: the login screen is gone (%.4f from gdm.png) - this password "
                      "worked" % (attempt, score))
            break
        step.note("attempt %d: STILL the login screen (%.4f from gdm.png) - this password is wrong"
                  % (attempt, score))
    else:
        raise SystemExit("none of %d password(s) logged this disk in; the last frame is still the "
                         "login screen" % len(candidates))

    # = THE FIRST-LOGIN WIZARD IS ON TOP OF THE DESKTOP AND IT EATS THE NEXT KEY ========
    #
    # MEASURED on anduinos (its ssh stage, same GNOME shape): a fresh Ubuntu install opens
    # `Welcome to Ubuntu` on first login, and the `meta_l` that follows opens the WIZARD's search
    # rather than the shell's. The wizard answers Escape, twice because a second pane has been seen
    # behind the first; on a desktop with no wizard both escapes are no-ops.
    log_step("close Mint's Welcome window, which covers the terminal")
    await vm.click(1343, 262)
    await step.sleep(3)
    return password


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag "
                         "(oci-pull unpacks a +zstd artifact to <name> without .zst)" % disk)

    # `out` IS A NAME, NOT A PATH: `qemu-img convert` runs HERE, in the job's container, where the
    # shared directory has the job's own name and not the daemon's `/work`.
    out = work / os.environ.get("out", "linux-mint-ssh.raw")
    video = work / "ssh.mp4"

    # = THE DISK MAY ALREADY BE SEEDED, SO THE LOGIN PASSWORD IS TRIED, NOT ASSUMED ======
    #
    # `password` is what the walkthrough typed into the installer's GUI; `seed_password` is what
    # seed.sh writes and what ssh uses AFTER seeding. They are two stages of one disk - and a disk can
    # arrive having already been through the second stage, which is exactly what happened here.
    #
    # MEASURED in the sandbox pod: the published `linux-ubuntu` disk's `/etc/shadow` carries a hash
    # whose salt matches `vmpass` and NOT `admin1`, and its account is already named `vmuser`. Typing
    # `admin1` therefore FAILED to log in - and a failed GDM login looks exactly like a locked
    # screen: the same account card, the same `Not listed?`, and every later keystroke going into a
    # password box instead of a terminal. Two runs were spent reading "the seeder never finished"
    # about a seeder that had never started.
    #
    # SO BOTH ARE TRIED, GUI PASSWORD FIRST because that is the documented order. It is not a silent
    # retry: each attempt is REPORTED, so a reader of the log can see which one the disk accepted.
    gui_password = os.environ.get("password", "admin1")
    seed_password = os.environ.get("seed_password", "vmpass")
    user = os.environ.get("user", "vmuser")
    hostname = os.environ.get("hostname", "easyvm-linuxmint")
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
        # THE GUI PASSWORD FIRST (the documented order), THEN THE SEEDED ONE - because a disk that
        # has already been seeded no longer accepts the first, and that is the state this leg was
        # measured against. See `_login`.
        accepted = await _login(vm, work, [gui_password, seed_password], step)
        # WHEN `accepted` IS EMPTY the disk logged itself in (automatic login), so there is no
        # password to report and `seed_password` is still the one the seeder must be given.
        step.note("no password was typed - the disk logged in by itself" if not accepted
                  else "the disk accepted %r" % ("the GUI password" if accepted == gui_password
                                                 else "the seeded password"))
        if not accepted:
            accepted = seed_password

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
        # = THE FETCH MUST NOT ASSUME `curl`, BECAUSE A UBUNTU DESKTOP DOES NOT SHIP IT ======
        #
        # MEASURED in the sandbox pod, on the real `linux-ubuntu` disk: the terminal answered
        #
        #     Command 'curl' not found, but can be installed with:
        #     sudo apt install curl
        #
        # and nothing was fetched. A fresh Ubuntu Desktop install has no curl. The fetch is the FIRST
        # thing that has to work, so it cannot depend on a package the seeder would install - and
        # PYTHON3 is the one that is always there, because Ubuntu's installer puts it on the disk for
        # its own tooling.
        #
        # = TWO LINES, NOT ONE, AND THAT IS ABOUT THE KEYBOARD ===========================
        #
        # MEASURED over ten runs of a sibling leg: the virtual keyboard drops and doubles characters at
        # line boundaries. This names a URL and a quoting-heavy one-liner, and one 253-character line is
        # 51 seconds of typing - long enough that a dropped `'` leaves bash at a `>` prompt that
        # swallows everything after it, which reads as "the seeder did nothing".
        #
        # SO THE URL GOES IN FIRST, ON ITS OWN LINE. It is a plain assignment, so a dropped character
        # breaks the NEXT line's `$u` loudly instead of silently, and the fetch line is 60 characters
        # shorter.
        # = THE FIRST THING TYPED INTO THE TERMINAL IS "DO NOT LOCK", NOT THE FETCH ==========
        #
        # MEASURED in the sandbox pod, twice: the seeder was still in `apt-get update` when the screen
        # locked, and the leg then waited for `easyvm-seed: READY` on a picture of GDM's password box.
        # `seed.sh` turns the lock off in its own phase 1d - but THAT PHASE RUNS AFTER THE FETCH, and
        # the lock was being armed during the two minutes of typing and waiting before it.
        #
        # `gsettings` writes the RUNNING session's own database, so it takes effect immediately and
        # does not need a re-login. It is the shortest possible command for it (97 characters, 20 s of
        # typing) and it needs no password: these keys belong to the user whose session this is.
        #
        # A GUEST WITHOUT `gsettings` TAKES IT AS A NO-OP (`|| true`), because this is a courtesy to
        # the reader - the phase that MATTERS is seed.sh's, which writes files for the next boot.
        log_step("keep this session from locking while the seeder works")
        await vm.type(
            "echo DBUS=$DBUS_SESSION_BUS_ADDRESS DISPLAY=$DISPLAY; "
            "gsettings set org.gnome.desktop.session idle-delay 0 && "
            "gsettings set org.gnome.desktop.screensaver lock-enabled false && echo NOLOCK_OK",
            gap_ms=200)
        await vm.key("ret")
        await step.sleep(3)

        log_step("name the seeder's URL")
        await vm.type("u=" + fetch_url, gap_ms=200)
        await vm.key("ret")
        await step.sleep(2)

        # = FOUR SHORT LINES, BECAUSE MINT'S TERMINAL DROPS CHARACTERS IN A LONG ONE ====
        #
        # MEASURED on this disk, in the sandbox pod: the single 215-character command (43 s of typing at
        # 200 ms per character) arrived as
        #
        #     vmuser@vmuser-desktop:~$ lf . tro
        #     sudo: no password was provided
        #     sudo: 1 incorrect password attempt
        #
        # - the characters were mangled, `printf` never sent `vmpass`, and sudo refused. That is the
        # same fault this repository already documents for the INSTALL legs ("the virtual keyboard
        # drops and doubles characters at line boundaries"), and the answer is the same: SHORTER LINES,
        # each one its own keystrokes, so a dropped character breaks ONE short line instead of a
        # pipeline.
        #
        # THE PROXY IS ONE OF THE FOUR, AND ONLY WHEN THE JOB HAS ONE: a GitHub runner sets nothing and
        # skips it, a sandbox pod whose outbound port 80 is closed sets it. See seed.sh phase 1f.
        # = THE PROXY MUST NOT CARRY THE FETCH, BECAUSE THE FETCH GOES TO THE BRIDGE ======
        #
        # MEASURED on this disk, in the sandbox pod: with `http_proxy` exported to the pod's own proxy,
        # the fetch from `http://172.30.0.1:8080/shared/seed.sh` answered
        #
        #     urllib.error.URLError: <urlopen error [Errno -2] Name or service not known>
        #     -rw-r--r-- 1 vmuser vmuser 0 ... /tmp/s
        #
        # - an EMPTY script, because the request was sent to the PROXY instead of to the bridge. The
        # bridge is on the guest's own /24; a proxy outside it cannot route there, and the URL's host
        # is an address rather than a name, so what failed was the proxy's attempt to reach it.
        #
        # SO THE PROXY IS SET PER-COMMAND, ONLY FOR THE PACKAGE INSTALL: `sudo env http_proxy=... bash`
        # passes it to apt and nothing else. `NO_PROXY` names the bridge as well, which covers the
        # tools that read it rather than the variable.
        proxy = os.environ.get("EASYVM_GUEST_PROXY", "")

        log_step("fetch the seeder")
        # ONE LONG-ISH LINE, AND IT IS THE SHORTEST THAT FETCHES: `python3` is on every Mint desktop
        # (the installer and `mintreport` both need it), so there is no `curl` fallback to pay for.
        await vm.type("python3 -c 'import urllib.request as r,sys;"
                      "open(\"/tmp/s\",\"wb\").write(r.urlopen(sys.argv[1]).read())' $u",
                      gap_ms=200)
        await vm.key("ret")
        await step.sleep(15)

        log_step("prove the fetch and make the password available to sudo")
        await vm.type("ls -l /tmp/s && wc -c /tmp/s", gap_ms=200)
        await vm.key("ret")
        await step.sleep(5)
        # THE PASSWORD IS AN ENVIRONMENT VARIABLE RATHER THAN A `printf |` PIPELINE: one short
        # assignment, and `sudo -S` reads the same bytes with no second process to lose them.
        await vm.type("S=" + accepted, gap_ms=200)
        await vm.key("ret")
        await step.sleep(2)

        if proxy:
            # THE PROXY GOES IN A FILE THE SEEDER READS, NOT ON THE COMMAND LINE: 181 characters is
            # 36 seconds of typing, which is where this disk drops characters. `sudo -S` reads the
            # password from the pipe, and the seeder itself exports these for its own child processes
            # (see seed.sh phase 1f, which already understands EASYVM_GUEST_PROXY).
            log_step("hand the seeder its proxy")
            await vm.type("echo " + proxy + " | sudo -S -p '' tee /tmp/px >/dev/null",
                          gap_ms=200)
            await vm.key("ret")
            await step.sleep(2)

        log_step("run the seeder as root")
        await vm.type("printf '%s\\n' \"$S\" | sudo -S -p '' bash -x /tmp/s " + seed_password,
                      gap_ms=200)
        await vm.key("ret")
        await step.sleep(30)

        # THE SEEDER'S OWN LAST LINE IS THE CONTRACT, AND IT IS FOUND ON THE SCREEN.
        #
        # `easyvm-seed: READY` is printed only after every check in seed.sh passed. Waiting for it is
        # not a substitute for the ssh phase that follows - that phase proves the same facts from
        # outside - it is what makes THIS phase's failure name itself instead of timing out above.
        # = THE SEEDER'S VERDICT IS SSHD, NOT A SENTENCE ON A SCREEN ================
        #
        # This used to wait for `easyvm-seed: READY` in the screen's TEXT. MEASURED in the sandbox
        # pod, twice: the screen LOCKED while `apt-get update` was still running, so the picture this
        # read was GDM's password box and the loop waited on it until its budget ended - reporting an
        # unfinished seeder about one that had finished. The lock does not stop the script; it only
        # stops THE SCREEN from being watched, and a verdict read off a screen the guest controls is
        # the wrong witness for an unattended install.
        #
        # WHAT THIS LEG ACTUALLY NEEDS IS SSHD. `seed.sh` installs it and enables it BEFORE anything
        # else slow, and the daemon can ask the port directly (`wait_ssh` dials 172.30.0.2:2222 ->
        # 22). So the loop watches BOTH, and either one ends it:
        #
        #     sshd answers        the thing this leg is for, whatever the screen says
        #     READY on screen     the seeder's own claim, when the screen is readable
        #     FAILED on screen    the seeder's own refusal, when the screen is readable
        #
        # THE SCREEN IS READ OPPORTUNISTICALLY AND NEVER TRUSTED FOR SUCCESS. A locked screen shows
        # neither sentence, and that is fine: the port is the fact that matters.
        log_step("wait for the seeder, and for sshd it enables")
        while True:
            # = THE SCREEN IS NOT READ ANY MORE, AND THAT REMOVES THE LAST OCR ==========
            #
            # This loop used to run `frame.read_text` on every poll to look for the seeder's own
            # `READY`/`FAILED` line. MEASURED: those two calls were the ONLY OCR in this repository's
            # walkthroughs, and they were a DIAGNOSTIC - the verdict is sshd plus the marker file, both
            # of which are read over the connection and neither of which a locked screen can hide. So
            # the OCR is gone and the images no longer need tesseract at all.
            #
            # THE POINTER IS STILL MOVED: a screen that blanks wastes nothing here, but a session that
            # locks is one whose screenshots stop saying anything a person could use afterwards, and
            # moving is free.
            for point in AWAKE_POINTS:
                await vm.move(*point)

            # THE PORT IS THE VERDICT: one command over ssh, with a SHORT timeout. A failed dial
            # raises, and "not up yet" is the normal case for this loop - so the exception is the
            # loop's continue, not an error. `id -un` is used rather than a bare connect because the
            # daemon's ssh path is the one the next phase uses, so this proves THAT path.
            # = SSHD ALONE IS NOT "THE SEEDER FINISHED", AND THAT COST THIS LEG ==========
            #
            # MEASURED: sshd answered in THREE SECONDS - because the disk had been seeded before, so
            # openssh was already installed and already enabled. The loop then broke, the proof phase
            # ran against a guest whose seeder was still in `apt-get`, and it failed with
            #
            #     hostname is wrong: expected 'easyvm-ubuntu' in 'vm-user-Standard-PC-Q35-ICH9-2009'
            #
            # - a true statement about a seeder that had not reached its NAME phase yet.
            #
            # THE VERDICT IS BOTH: the port answering AND the seeder's own completion line. The
            # screen may be locked, so the line is accepted from EITHER the screen OR a marker file
            # the seeder writes; the marker is the one that survives a lock.
            try:
                probe = await vm.ssh("id -un", ssh=creds, timeout=20)
                if probe.ok and probe.output.strip():
                    # THE SEEDER'S MARKER, ASKED OVER THE CONNECTION THAT JUST WORKED.
                    marker = await vm.ssh("cat /run/easyvm-seed-done 2>/dev/null || echo MISSING",
                                          ssh=creds, timeout=20)
                    done = "READY" in marker.output
                    if done:
                        step.note("sshd answers as %r and the seeder finished (marker)"
                                  % probe.output.strip())
                        break
                    step.note("sshd answers but the seeder is still running (marker: %r)"
                              % marker.output.strip()[:40])
            except Exception:  # noqa: BLE001 - not up yet is the normal case for this loop
                pass
            step.note("sshd has not answered yet and the seeder's marker is still absent")
            await step.sleep(15)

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
            # = AUTOMATIC LOGIN, WHATEVER DISPLAY MANAGER THIS DISK RUNS ==================
            #
            # MEASURED on the mint disk: `/etc/gdm3/custom.conf` does not exist there - Mint runs
            # LIGHTDM - so a check that only reads GDM's file answered
            #
            #     autologin is wrong: expected 'true' in ''
            #
            # about a disk whose `/etc/lightdm/lightdm.conf` carries `autologin-user` correctly. The
            # requirement is "the disk logs itself in", not "GDM is configured", so both managers are
            # read and EITHER answer satisfies it.
            ("autologin",
             "{ grep -i '^AutomaticLogin=' /etc/gdm3/custom.conf /etc/gdm/custom.conf 2>/dev/null; "
             "grep -i '^autologin-user=' /etc/lightdm/lightdm.conf 2>/dev/null; "
             "} | tr '\\n' ' '",
             "autologin-user=" if "mint" in f else "AutomaticLogin="),
            # THE SCREEN STAYS ON: the GNOME keys are the ones a Ubuntu desktop reads. Plasma and
            # XFCE write their own files, and `seed.sh` writes all three that exist.
            ("screen stays on",
             "cat /etc/dconf/db/local.d/00-easyvm 2>/dev/null | grep -E 'idle-delay|lock-enabled' | tr '\\n' ' '",
             "idle-delay=uint32 0"),
            ("locale", "grep -h LANG /etc/default/locale /etc/locale.conf 2>/dev/null | head -1",
             "en_US.UTF-8"),
            ("time zone", "readlink -f /etc/localtime", "UTC"),
            # = "EMPTY" MEANS NO USER CONTENT, NOT ZERO DIRECTORY ENTRIES =================
            #
            # MEASURED: `/home/vmuser` held TWO entries after the seed, and both are RUNTIME state the
            # session creates for itself - `~/.cache` and `~/.config` are written by GNOME the moment
            # the desktop starts, and the leg's own terminal and settings changes live there. Deleting
            # them from a RUNNING session is pointless: they come back before the next screenshot.
            #
            # WHAT THE REQUIREMENT IS ABOUT IS USER CONTENT: no documents, no downloads, no shell
            # history, no ssh keys, no dotfiles a previous owner left. So the check names those, and
            # `/root` is held to zero because nothing runs there.
            # = "NO USER CONTENT" IS AN EMPTY LIST, AND THE COMMAND PRINTS A LABEL SO AN EMPTY
            #   EXPECTED VALUE CANNOT SILENTLY PASS ==================================
            #
            # MEASURED: `/home/<user>` held TWO entries after the seed and both are RUNTIME state the
            # session makes for itself (`~/.cache`, `~/.config`) - GNOME writes them the moment the
            # desktop starts, and the leg's own terminal and settings changes live there. Deleting them
            # from a RUNNING session is pointless: they are back before the next screenshot.
            #
            # WHAT THE REQUIREMENT IS ABOUT IS USER CONTENT: no documents, no shell history, no ssh
            # keys, no dotfiles a previous owner left. So the names the desktop owns are ignored, and
            # the command PRINTS `EMPTY` or `LEFT:<names>` - an assertion whose expected value is the
            # empty string would otherwise be true of any output at all.
            ("no user content in /home/" + user,
             "n=$(ls -A /home/" + user + " 2>/dev/null "
             "| grep -vxE '\\.cache|\\.config|\\.local' | tr '\\n' ' '); "
             "[ -z \"$n\" ] && echo EMPTY || echo \"LEFT:$n\"",
             "EMPTY"),
            ("no user content in /root",
             "n=$(ls -A /root 2>/dev/null | tr '\\n' ' '); "
             "[ -z \"$n\" ] && echo EMPTY || echo \"LEFT:$n\"",
             "EMPTY"),
            ("dns", "head -1 /etc/resolv.conf", "nameserver 172.30.0.1"),
            # SSHD'S EFFECTIVE CONFIGURATION, READ BACK FROM THE DAEMON THAT SERVED THIS SESSION.
            # = THE DROP-IN IS READ, BECAUSE `sshd -T` IS NOT AVAILABLE TO THIS ACCOUNT ======
            #
            # MEASURED: `sshd -T` over a NON-ROOT ssh session prints nothing (it reads host keys and
            # the daemon's own private state), so this check answered
            #
            #     password auth is wrong: expected 'passwordauthentication yes' in ''
            #
            # - a true statement about an empty answer, and a false one about the disk. The session is
            # `vmuser`, not root, and asking a non-root sshd for its effective config is not a test
            # this leg can run.
            #
            # WHAT CAN BE READ IS THE CONFIGURATION ITSELF, which is what the daemon reads: the
            # drop-in's own line, and the `Include` that brings it in. `sudo` is available (the seed
            # grants NOPASSWD) for the files a user cannot read.
            ("password auth",
             "sudo -n grep -h '^PasswordAuthentication' /etc/ssh/sshd_config "
             "/etc/ssh/sshd_config.d/*.conf 2>/dev/null | tail -1",
             "yes"),
            # AND THE INCLUDE, WITHOUT WHICH THE DROP-IN IS NEVER READ.
            ("sshd includes the drop-in dir",
             "sudo -n grep -c 'Include /etc/ssh/sshd_config.d' /etc/ssh/sshd_config 2>/dev/null "
             "|| echo 0", "1"),
            # = ROOT'S PASSWORD, READ FROM THE FIELD THAT AUTHENTICATES =================
            #
            # `su - root` DOES NOT TAKE A PASSWORD ON STDIN: `su` reads /dev/tty, not fd 0, so
            #
            #     printf '%s\n' 'vmpass' | su - root -c 'id -un'
            #
            # answers `Authentication failure` on a guest whose password is CORRECT - a pipe that looks
            # like a test and measures the terminal it is not attached to.
            #
            # THE SHADOW FIELD IS WHAT PAM READS, so it is what is compared: root's hash must be the
            # SAME hash as the user's. That is the actual requirement - "root and vmuser have the same
            # password" - and it needs no shell to prove.
            ("root has the same password as " + user,
             "sudo -n awk -F: '$1==\"root\"{r=$2} $1==\"" + user
             + "\"{u=$2} END{print (r==u && r!=\"\" && r!=\"!\") ? \"same\" : \"different\"}' "
             "/etc/shadow",
             "same"),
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
        # `qga` SPEAKS THE GUEST AGENT'S OWN PROTOCOL, and a bare command is not part of it:
        # MEASURED, `{"command":"qga","text":"uname -s"}` answers
        #
        #     409 `qga` does not know "uname"; it knows ping, info and exec
        #
        # - the daemon parses the FIRST WORD as the agent command. `exec` is the one that runs a shell
        # line, and the answer is the same text ssh gives.
        qga = await qga_command(vm.base, "exec uname -s")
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
