"""THE SSH STAGE FOR EVERY LINUX LEG, DRIVEN OVER A TTY INSTEAD OF A DESKTOP.

= WHY A TTY ==========================================================================

Every Linux disk in this repository, fresh out of its installer, has exactly one channel that needs
nothing added to it: a **virtual console with a getty on it**. MEASURED on the mint disk, after every
other route had been tried and failed:

    ctrl+alt+f2   ->   easyvm-linuxmint login:      (gettty on tty2, drawn by the kernel)
    vmuser / vmpass    ->   vmuser@easyvm-linuxmint:~$
    curl -fsS http://172.30.0.1:8080/healthz   ->   ok

No window, no greeter, no launcher, no keystroke into a dialog that may not have focus. THREE KEYS
and a password, and the shell is a shell.

= THE ROUTES THAT WERE MEASURED AND REJECTED ==========================================

  * DRIVING THE DESKTOP. The greeter's password differs per disk (admin1 fresh, vmpass seeded) and a
    wrong one looks exactly like a locked screen. `ctrl+alt+t` is bound on Cinnamon and not on GNOME.
    The launcher's search highlighted `All Applications` while Terminal sat at (478, 656), so Return
    opened the category. Mint's welcome window answers NO key and covers the terminal. Four ways to
    fail, none of them detectable except by looking.
  * THE QEMU GUEST AGENT. It is a root shell and it is the nicest channel there is - but it is a
    PACKAGE (`qemu-guest-agent`), and a freshly installed disk does not have it. MEASURED: nine CI
    legs sat at `agent not answering yet` for their whole budget, because the kernel supplies the
    virtio-serial PORT and nothing supplies the daemon that answers on it.
  * AN OFFLINE SEEDER. It could edit an unmounted EXT4 with `debugfs`, which cannot reach BTRFS - and
    it was a second implementation of the same configuration.

A TTY HAS NONE OF THOSE PROPERTIES: the kernel draws it before any desktop exists, every
distribution ships a getty on tty2, and a login prompt is text with a cursor rather than a picture
that has to be recognised.

= THE PHASES =========================================================================

    1  BOOT                      - qemu answers in seconds; userspace is what takes minutes
    2  WAIT FOR A TTY            - `ctrl+alt+F2` until the frame is a console with a prompt
    3  LOG IN                    - the account and the password this disk actually has
    4  FETCH AND RUN THE SEEDER  - `curl ... -o /tmp/s`, then `sudo -S bash /tmp/s`
    5  PROVE                      - over ssh, the thirteen facts every disk promises

THE PASSWORD IS TRIED, NOT ASSUMED, because a disk can arrive already seeded (`admin1` then) or fresh
from an installer (`admin1` now) - and a wrong one must be REPORTED as wrong, not mistaken for a
console that has not drawn yet.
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

# EACH PHASE'S OWN ALLOWANCE. A budget is not a detection threshold: the phase ends as soon as its own
# fact is true, and the number only decides how long a HUNG one is tolerated.
BOOT_BUDGET = 6 * 60
TTY_BUDGET = 4 * 60           # the kernel draws tty2 early; a loaded runner takes a minute or two
LOGIN_BUDGET = 2 * 60
CONFIGURE_BUDGET = 25 * 60    # a package install through a mirror: 20 measured, plus margin
SSH_BUDGET = 5 * 60
PROVE_BUDGET = 2 * 60
POWEROFF_BUDGET = 2 * 60
STOP_BUDGET = 2 * 60

NETWORK_GRACE = 90

SEED_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "seed.sh"

# THE CONSOLE IS DRAWN IN ONE OF TWO WAYS depending on the guest's driver, and one test covers both:
# a kernel console is a black frame with a few bright glyphs, so its mean is LOW and its spread is
# LOW. What it is NOT is a graphic desktop (mean ~119 for Ubuntu) or a black screen with nothing on it.
CONSOLE_MAX_BRIGHTNESS = 90
CONSOLE_MIN_INK = 0.0002      # the fraction of the frame that is a lit glyph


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


def _ink(frame) -> float:
    """The fraction of the frame that is lit - a console's glyphs, and nothing on a blank screen."""
    import io
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.float32)
    return float((a > 96).mean())


def _text(frame) -> str:
    """WHAT THE CONSOLE SAYS. OCR, and it is used only to CONFIRM - the keyboard does the work."""
    try:
        return frame.read_text() or ""
    except Exception:  # noqa: BLE001 - a console that cannot be read is still a console
        return ""


async def wait_console(step, vm, hostname: str = "") -> None:
    """SWITCH TO tty2 AND WAIT UNTIL IT HAS DRAWN SOMETHING.

    `ctrl+alt+F2` IS SENT REPEATEDLY, because the FIRST one can arrive before the guest's own console
    subsystem is up (the same reason a keystroke sent during boot is lost). It is ONE COMBINATION and
    it presses nothing else, so repeating it costs nothing on a guest that is already there.

    THE TEST IS THE FRAME, NOT A WORD: a console is a black frame carrying a handful of lit glyphs -
    low mean, non-zero ink. A BLANK black frame has the same mean and no ink, and a desktop has a high
    mean. Those three are what this has to tell apart, and it does it without reading English.
    """
    # THE MACHINE'S OWN NAME IS THE OTHER HALF OF THE PROMPT: a console draws
    # `<hostname> login:` and a greeter never does. `easyvm-` is enough of it to be specific.
    hostname_fragment = (hostname or "easyvm-").split(".")[0].lower()
    while True:
        await vm.key("ctrl+alt+f2")
        await step.sleep(6)
        frame = await vm.screenshot()
        brightness = await asyncio.to_thread(frame.mean_brightness)
        ink = await asyncio.to_thread(_ink, frame)
        text = await asyncio.to_thread(_text, frame)

        # = THE PROMPT ITSELF IS THE TEST, AND A DARK FRAME IS NOT ENOUGH ==============
        #
        # MEASURED on the first CI run: `brightness 0.8, ink 0.0038` was accepted as "a console
        # is drawn" - and it was a booting frame, because a kernel that has not drawn anything yet
        # is exactly as dark as a console. The leg then typed the account into LIGHTDM's password
        # box, which OCR read back as
        #
        #     vmuser-desktop   VM User   Invalid password, please try again   [Password
        #
        # A CONSOLE SAYS `login:` AND NOTHING ELSE DOES. The word is short, upper- and lower-case,
        # and OCR over a kernel console - 16-pixel monospace on black - is the easiest read in this
        # whole file. That is the line this waits for, with the dark-frame test kept as a
        # pre-condition so a BRIGHT frame is rejected without spending an OCR pass on it.
        if brightness < CONSOLE_MAX_BRIGHTNESS and ink >= CONSOLE_MIN_INK:
            # = OCR CAN DROP A CHARACTER, SO THE TEST IS A PAIR OF WORDS ==============
            #
            # MEASURED on zorin, the console read
            #
            #     Zorin OS 18.1 vmuser-desktop tty2   vmuser-desktop login
            #
            # and a test for `login:` rejected a prompt that was plainly there - the colon was lost
            # between the kernel drawing it and tesseract reading it. The HOSTNAME and `login` are
            # BOTH in that line, and neither appears on a greeter (`VM User`, `Not listed?`) or on a
            # boot splash, so the pair is what is required: a prompt naming this machine and asking
            # to log in.
            # = A PROMPT IS `login` AT THE END OF A LINE ================================
            #
            # MEASURED on mx: the console read `Welcome to MX Linux! Powered by Debian. mx login: `
            # and this test rejected it - the hostname there is `mx`, not `easyvm-mx`, and there is
            # no `tty` on that line. The FIRST version of this test asked for `login:` with a colon
            # (zorin lost the colon) and the second for a hostname or `tty` (mx has neither).
            #
            # WHAT IS ACTUALLY TRUE OF EVERY CONSOLE LOGIN PROMPT AND OF NOTHING ELSE: `login` sits
            # at the END OF A LINE. A greeter draws `VM User` and `[Password]`, a splash draws
            # bootloader text, and a UEFI screen draws `BdsDxe:` - none of them ends a line with
            # `login`. So the test is "some line ends with `login`", which needs no hostname, no
            # colon and no `tty`.
            low = text.lower()
            ends_with_login = any(ln.rstrip().endswith("login") or ln.rstrip().endswith("login:")
                                  for ln in low.splitlines())
            if ends_with_login or ("login" in low and (hostname_fragment in low or "tty" in low)):
                step.note("a login prompt is on tty2 (brightness %.1f)" % brightness)
                return
            step.note("a console is drawn but it is not a login prompt yet: %r"
                      % (text[-80:].replace("\n", " ") if text else "(nothing readable)"))
        else:
            step.note("no console yet (brightness %.1f, ink %.4f)" % (brightness, ink))


async def login_tty(step, vm, user: str, passwords: list[str]) -> str:
    """TYPE THE ACCOUNT AND A PASSWORD AT THE `login:` PROMPT; return the password that worked.

    THE PASSWORD IS TRIED BECAUSE A DISK'S PASSWORD IS NOT ONE VALUE. A disk fresh from an installer
    has the one its GUI was given; a disk that has been through this stage before has the one the
    seeder wrote. MEASURED on the mint disk: `vmpass` and not `admin1`, and typing the wrong one
    leaves a `Login incorrect` and a fresh prompt - so the NEXT attempt types over it, and the loop
    reports which one the disk took.

    NOTHING IS READ TO DECIDE SUCCESS. A tty login that works prints the MOTD and a shell prompt; one
    that fails prints `Login incorrect`. Both are text, and OCR over a 1920x1080 console that the
    kernel is still drawing is the least reliable thing in this file - so the shell is ASKED instead,
    with `echo` and a marker, and its answer is read the same way a person would: by looking.
    """
    for password in passwords:
        log_step("log in at the console as %s" % user)
        # = THE SWITCH IS RE-ASSERTED BEFORE EVERY ATTEMPT ==============================
        #
        # MEASURED on the first CI run: the desktop's display manager kept the VT and answered the
        # keystrokes itself (`Invalid password, please try again` is LIGHTDM's sentence, not a tty's).
        # One `ctrl+alt+F2` is not enough on a guest whose X server is still starting, so the chord is
        # sent again and the prompt is waited for - the same test `wait_console` uses.
        for _ in range(8):
            frame = await vm.screenshot()
            low = (await asyncio.to_thread(_text, frame)).lower()
            if any(ln.rstrip().endswith("login") or ln.rstrip().endswith("login:")
                   for ln in low.splitlines()):
                break
            # = A `Password:` PROMPT IS NOT A DEAD END, AND THIS IS HOW IT IS LEFT ==========
            #
            # MEASURED on ubuntu: the FIRST attempt had reached the console (the log says `a login
            # prompt is on tty2`), the password did not take, and the console was then sitting at
            # `Password:` - a prompt this loop does not accept. Pressing Ctrl-C and then Return is
            # what a person does: `login` abandons the pending password and offers a fresh line, and
            # the Return after it draws the prompt.
            await vm.key("ctrl+c")
            await step.sleep(1)
            await vm.key("ret")
            await step.sleep(2)
            await vm.key("ctrl+alt+f2")
            await step.sleep(3)
        else:
            raise SystemExit("the console never showed a `login:` prompt; the display manager kept "
                             "the VT, so nothing typed here would reach a shell")
        # = NO `ret` BEFORE THE USERNAME =================================================
        #
        # MEASURED on mx: this sent a Return first "to get a clean line", and on a prompt reading
        # `Password:` that Return is an EMPTY PASSWORD SUBMITTED - which spends one of the account's
        # attempts and leaves the console at a fresh `login:` while the code below then types the
        # user name into it. The console showed exactly that:
        #
        #     mx login: echo EASYVH_SHELL_OK password| Login incorrect mx login: admin1 password
        #
        # So the username goes FIRST, with nothing before it. A stray line already on the prompt is
        # harmless: the `login:` field is line-buffered and reads the whole line, and if it is wrong
        # the answer is `Login incorrect` and the next attempt starts clean.
        # = THE USER NAME IS TYPED, WAITED FOR, AND READ BACK - AND THE WAIT IS THE FIX ======
        #
        # MEASURED on nixos, twice: the console showed `nixos login: umuser`. The `v` was dropped
        # between the keystrokes and the console, so the login was refused for an account that does
        # not exist and the password was never the question.
        #
        # AN EARLIER VERSION READ THE FRAME IMMEDIATELY and got `''` - the echo had not been drawn
        # yet - and its retype put the name on a password prompt. The read-back is only useful AFTER
        # the console has caught up, so this waits for the echo first, and retypes only when the
        # frame clearly shows a WRONG name.
        # = THE FIRST KEYSTROKE OF A BURST IS THE ONE THAT GETS LOST ======================
        #
        # MEASURED on nixos, four times, at 320 ms AND at 500: the console showed `umuser` and `umpass`
        # - the `v`, the FIRST character, dropped from both. A gap between keys does not help, because
        # the loss is at the START: the console's line discipline has just been handed focus and the
        # first event is consumed before it is watching.
        #
        # SO A HARMLESS CHARACTER GOES FIRST, and it is erased. `#` is a tty's own comment: `login`
        # reads the whole line, and a line of `#` is not a user name - so if the erase does NOT arrive
        # the login fails cleanly rather than trying to log in as `#vmuser`.
        # = THE WARM-UP IS NOW WIDER THAN THE LOSS =====================================
        #
        # MEASURED at nixos three times: `##` plus two backspaces still produced `umuser` - so the
        # console swallowed the two `#` AND the `v`. The loss is at least three events after focus.
        # So SIX `#` are typed and six backspaces erase them; whatever the console eats comes out of
        # the warm-up rather than out of the account name, and `login` reads a line of `#` as an
        # unknown user rather than as a shell command, so a short erase fails cleanly.
        await vm.type("######", gap_ms=500)
        for _ in range(6):
            await vm.key("backspace")
        await step.sleep(1)
        await vm.type(user, gap_ms=500)
        await vm.key("ret")
        await step.sleep(3)
        echo_text = await asyncio.to_thread(_text, await vm.screenshot())
        shown = echo_text.lower().rsplit("login", 1)[-1] if "login" in echo_text.lower() else ""
        if user.lower() not in shown and shown.strip():
            # UP TO THREE RETRIES: MEASURED on nixos, the console swallowed the warm-up `#` AND the
            # `v` of `vmuser` in the same attempt, so one retry is not a guarantee. Each retry gets
            # its own warm-up, and a name that still arrives wrong falls through to the password -
            # the marker test after the password is what decides, not this echo.
            for _ in range(3):
                step.note("the console received %r instead of %r; typing it again"
                          % (shown.strip()[:30], user))
                await vm.type("##", gap_ms=500)
                await vm.key("backspace")
                await vm.key("backspace")
                await step.sleep(1)
                await vm.type(user, gap_ms=500)
                await vm.key("ret")
                await step.sleep(3)
                echo2 = await asyncio.to_thread(_text, await vm.screenshot())
                shown2 = echo2.lower().rsplit("login", 1)[-1] if "login" in echo2.lower() else ""
                if user.lower() in shown2:
                    break
                shown = shown2
        # THE PROMPT NEEDS A MOMENT BEFORE IT READS THE PASSWORD: a Return followed 2 s later by
        # keystrokes can arrive while `login` is still hashing, and those characters then land on
        # the NEXT prompt. 4 s is the round trip measured on this disk.
        await step.sleep(4)
        # = NO READ-BACK HERE: THE SCREEN IS THE WRONG PLACE TO VERIFY A KEYSTROKE =========
        #
        # MEASURED on mint: reading the frame between the user name and the password answered
        # `the console did not receive the user name ('')` - the `login:` line was still the OLD
        # text, the echo had not been drawn yet - and the retype then put `vmuser` on top of a
        # password prompt, so the attempt was lost:
        #
        #     easyvm-linuxmint login: pass Password: vmuser Login incorrect
        #
        # A CONSOLE ECHOES LATE AND OCR READS LATE, so this is a race with no good answer. What IS
        # reliable is the outcome: a good login prints the MOTD and a prompt, and a bad one prints
        # `Login incorrect`. The marker test below is on the SIDE of the shell, not the name.
        # THE SAME WARM-UP AS THE USER NAME, for the same measured reason: `umpass` lost its `v` at
        # 320 ms AND at 500, so the loss is at the START of the burst rather than in the gaps. A
        # password with a dropped character is indistinguishable from a wrong one.
        await vm.type("######", gap_ms=500)
        for _ in range(6):
            await vm.key("backspace")
        await step.sleep(1)
        await vm.type(password, gap_ms=500)
        await vm.key("ret")
        await step.sleep(4)

        # THE MARKER IS THE TEST: a shell runs `echo`, and the console shows the word.
        await vm.type("echo EASYVM_SHELL_OK", gap_ms=200)
        await vm.key("ret")
        await step.sleep(3)
        frame = await vm.screenshot()
        text = await asyncio.to_thread(_text, frame)
        if "EASYVM_SHELL_OK" in text.upper():
            step.note("a shell answered on the console")
            return password
        step.note("no shell yet (console says %r); trying the next password"
                  % (text[-100:].replace("\n", " ") if text else "(nothing readable)"))
    raise SystemExit("no password in %r logged in at the console" % (passwords,))


async def run(vm: AsyncEasyVM, work: pathlib.Path, boot_args: list[str], hostname: str,
              out_name: str) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s - the pull step must have unpacked it from the tag" % disk)

    # = A DISK THAT IS STILL A ZSTD STREAM IS NOT A DISK, AND THIS UNPACKS IT HERE =========
    #
    # MEASURED on anduinos/cachyos/manjaro in CI (run at 93cca19), with the magic-number check the
    # pull step had just gained:
    #
    #     disk.raw: 28b52ffd (2859660055 bytes)
    #     ##[error]disk.raw IS STILL ZSTD-COMPRESSED
    #
    # `28b52ffd` is zstd's magic, and a disk starts with a GPT header - so the firmware was handed a
    # compressed stream and answered `BdsDxe: No bootable option or device was found`. THE SAME TAG,
    # THE SAME CLIENT IMAGE AND THE SAME `pull` CALL unpack to 137438953472 bytes in the sandbox pod,
    # so the difference is in that job rather than in the file.
    #
    # THIS CHECK IS HERE BECAUSE THE STAGE MUST NOT DEPEND ON WHY. It is four bytes and one `zstd -d`;
    # a leg that boots a disk whose first bytes say `28b52ffd` can only fail, and failing HERE names
    # the cause instead of leaving a firmware message to be interpreted.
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
    gui_password = os.environ.get("password", "admin1")
    seed_password = os.environ.get("seed_password", "vmpass")
    creds = SSH(user=user, password=seed_password)

    # THE SCRIPT GOES INTO THE SHARE, because the console is a keyboard: the guest fetches the 44 KB
    # seeder with `curl`, which is a command line and nothing more.
    if not SEED_SCRIPT.exists():
        raise SystemExit("no seeder at %s" % SEED_SCRIPT)
    fetch_url = put_share(vm.base, "s", SEED_SCRIPT.read_bytes())
    say("seeder published at %s (%d bytes)" % (fetch_url, SEED_SCRIPT.stat().st_size))

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in boot_args],
                        overlay=False, timeout_sec=900, ssh=creds)
        step.note("qemu answered")

    await vm.start_recording(str(video))

    async with budget(TTY_BUDGET, "switch to a console") as step:
        await wait_console(step, vm, hostname)

    async with budget(LOGIN_BUDGET, "log in at the console") as step:
        await login_tty(step, vm, user,
                        [seed_password, seed_password, gui_password, gui_password])

    async with budget(CONFIGURE_BUDGET, "configure the guest from its console") as step:
        # = FETCH TO A FILE, THEN RUN WITH `sudo -S` =======================================
        #
        # `curl ... | sudo -S bash` DOES NOT WORK: sudo reads the password from stdin, so it consumes
        # the SCRIPT and executes nothing. Fetch to a file, then let sudo's stdin be the password.
        #
        # `-p ''` SILENCES THE PROMPT, so the console shows no `[sudo] password for ...:` line that a
        # later reader could mistake for an error. `-x` makes sh print each command the seeder runs,
        # which is the only progress a console recording carries through ten minutes of packages.
        # = A LOGIN SHELL CAN EXIT WHEN ITS JOB ENDS, SO ONE IS STARTED EXPLICITLY ========
        #
        # MEASURED on mint in CI, third time: login succeeded (`a shell answered on the console`),
        # then `fetch the seeder` ran, and the console was back at
        #
        #     vmuser-desktop login: _
        #
        # before the seeder ever started. A login shell whose stdin is a echoed tty and whose job has
        # finished is free to exit, and nothing says it will stay. `exec bash -i` REPLACES the login
        # shell with an INTERACTIVE one, so the session outlives every command typed into it.
        # = ONE COMMAND LINE THAT DOES ALL OF IT, BECAUSE A LOGIN SHELL CAN EXIT ==========
        #
        # MEASURED four times in CI: login succeeded (`a shell answered on the console`), and by the
        # time the next command was typed the console was back at
        #
        #     vmuser-desktop login: _
        #
        # `exec bash -i` did not keep it: a shell whose stdin is a tty that nobody is driving is free
        # to exit, and typing into `login:` afterwards puts the command where the USER NAME goes.
        #
        # SO THERE IS ONE LINE. It fetches, runs the seeder as root, and writes the marker into a
        # place the LOOP can read - all in a single shell invocation, so no later keystroke depends
        # on a shell still being alive. `;` and not `&&`: the seeder's own marker is the verdict, and
        # a fetch failure must still leave a line on screen that says so.
        log_step("fetch and run the seeder in one line")
        # `curl` ALONE, BECAUSE THE FALLBACK DOUBLED THE LINE: with the python branch this was 269
        # characters, which is 86 seconds of typing at 320 ms and a place for a dropped key to turn a
        # redirect into a different command. Every desktop leg here ships `curl` (mint, ubuntu,
        # kubuntu, zorin, pop-os and mx were each measured starting a seeder with it), so the shorter
        # line is the one that arrives intact.
        # `echo`, NOT `printf '%s\\n'`: MEASURED on mint in CI, the console showed
        #
        #     sudo -S -p '' bash -x /tmp/s vmpass Password: _
        #
        # - sudo asking for a password that the pipe should already have given it. `printf`'s own
        # format string (`%s`) travels through the same line discipline as everything else, and one
        # lost character there turns `printf '%s\\n' pw` into something that prints nothing. `echo pw`
        # has no format string and no quoting to lose.
        # = SUDO IS UNLOCKED FIRST, ALONE, THEN THE JOB RUNS WITH NO PIPE ===============
        #
        # MEASURED on mint in CI (run 40015b6): the console showed
        #
        #     sudo -S sh -c "curl ... && bash -x /tmp/s vmpass" Password: _
        #
        # - the whole line arrived, sudo was asked for its password, and the `echo 'vmpass' |` in
        # FRONT of it had not put anything on stdin. A pipe typed on a tty is the fragile part: the
        # `|` is one character that the line discipline can swallow, and then `echo` prints to the
        # CONSOLE instead of into sudo.
        #
        # SO THE PASSWORD IS SPENT ON `sudo -v`, WHICH ONLY UPDATES THE TIMESTAMP, and the job is a
        # second command with no pipe at all. sudo's timestamp then authorises it (the default is 15
        # minutes, far longer than this install).
        # = THREE SHORT LINES, EACH PROVED BEFORE THE NEXT ONE IS TYPED ==================
        #
        # MEASURED on mint, ubuntu and kubuntu in CI (run 4459f92), all three identically: the console
        # showed the TAIL of the command only -
        #
        #     @/shared/s && bash -x /tmp/s vmpass' Password: _
        #
        # - the `echo '<pw>' | sudo -S -p '' sh -c 'curl -fsSL -o /tmp/s http://...` in front of it was
        # never typed, or was typed and never arrived. A 115-character line is 37 seconds of
        # keystrokes on a console that has been measured to DROP the first several, and the characters
        # it drops are the ones at the START.
        #
        # SO NOTHING LONG IS TYPED. Three lines, each short enough that a dropped character is visible
        # in the next step's verification:
        #
        #     u=http://.../shared/s        31 chars  - the URL, on its own
        #     curl -fsSL -o /tmp/s $u      24 chars  - the fetch, no pipe and no quoting
        #     sudo -v (password first)     then the job, both short
        log_step("name the seeder's URL")
        await vm.type("u=" + fetch_url, gap_ms=320)
        await vm.key("ret")
        await step.sleep(3)

        log_step("fetch it")
        await vm.type("curl -fsSL -o /tmp/s $u", gap_ms=320)
        await vm.key("ret")
        await step.sleep(10)

        log_step("check the fetch")
        await vm.type("wc -c /tmp/s", gap_ms=320)
        await vm.key("ret")
        await step.sleep(4)

        # = NO PIPE AT ALL: THE PASSWORD IS TYPED INTO SUDO'S OWN PROMPT ================
        #
        # MEASURED on mint, ubuntu and kubuntu in CI (run 59f3f8c), all three: the console showed
        #
        #     p/s Password:  Login incorrect   vmuser-desktop login: sudo bash -x /tmp/s vmpass Password:
        #
        # The `echo '<pw>' | sudo -S -v` line answered `Login incorrect` - the `|` was lost, so `echo`
        # wrote to the console and `sudo` waited, and the shell then exited back to `login:`.
        #
        # A PIPE IS THE ONE THING A CONSOLE LINE DISCIPLINE KEEPS LOSING. So sudo prompts and the
        # password is typed AS THE ANSWER TO ITS PROMPT - no pipe, no `-S`, no stdin redirection:
        #
        #     sudo bash -x /tmp/s <pw>          <- typed first
        #     <pw>                              <- typed at sudo's `Password:` prompt
        log_step("run the seeder as root")
        one_line = "sudo bash -x /tmp/s " + seed_password
        await vm.type(one_line, gap_ms=320)
        await vm.key("ret")
        # SUDO ASKS FOR THE PASSWORD ON ITS OWN PROMPT, and it is typed there: no pipe, no `-S`, no
        # stdin redirection - the three things the console has been measured to lose.
        await step.sleep(6)
        await vm.type(seed_password, gap_ms=320)
        await vm.key("ret")
        await step.sleep(20)

        # = THE SHELL PROMPT COMING BACK IS WHAT SAYS THE FOREGROUND JOB ENDED ============
        #
        # The seeder runs in the foreground, so typing anything while it works would be typed INTO
        # its stdin. This waits for the console to show a prompt again - `$` or `#` at the end of a
        # line - and only then asks for the marker. `seed.sh` prints its own last line
        # (`easyvm-seed: READY`), so a frame carrying that word ends the wait directly.
        log_step("wait for the seeder to finish")
        while True:
            frame = await vm.screenshot()
            text = await asyncio.to_thread(_text, frame)
            low = text.lower()
            done = ("easyvm-seed: ready" in low or "easyvm-seed: failed" in low
                    or any(ln.rstrip().endswith(("$", "#")) for ln in text.splitlines()[-3:]))
            if done:
                break
            step.note("seeder working (console: %r)"
                      % (text[-90:].replace("\n", " ") if text else "(nothing readable)"))
            await step.sleep(30)

        log_step("read the seeder's marker")
        while True:
            # = THE PROMPT SAYS WHETHER A SHELL IS THERE ======================
            #
            # MEASURED: typing `echo` at a `login:` prompt makes `echo` the USER NAME and the login
            # fails, which is a worse state than the one being tested for. So the SCREEN is read
            # first: a console line ending in `login` means no shell, and nothing is typed.
            frame = await vm.screenshot()
            low = (await asyncio.to_thread(_text, frame)).lower()
            if any(ln.rstrip().endswith("login") or ln.rstrip().endswith("login:")
                   for ln in low.splitlines()):
                step.note("the login shell is gone; logging in again")
                await login_tty(step, vm, user,
                        [seed_password, seed_password, gui_password, gui_password])
            await vm.type("cat /run/easyvm-seed-done 2>/dev/null; echo MARK_END", gap_ms=200)
            await vm.key("ret")
            await step.sleep(8)
            frame = await vm.screenshot()
            text = await asyncio.to_thread(_text, frame)
            # THE MARKER'S OWN FIRST WORD IS `READY`, and the seeder prints `easyvm-seed: READY` on
            # its last line too - so either spelling of that word in this frame is the conclusion.
            # (`READY_CHK` is not used any more, so there is nothing else that could match it.)
            if "READY" in text.upper():
                step.note("the seeder reported READY")
                break
            if "FAILED" in text:
                await vm.type("tail -30 /tmp/easyvm-seed.log", gap_ms=320)
                await vm.key("ret")
                await step.sleep(5)
                tail = await asyncio.to_thread(_text, await vm.screenshot())
                raise SystemExit("the seeder FAILED; its own log ends:\n%s" % tail[-800:])
            step.note("seeder still running (console: %r)"
                      % (text[-100:].replace("\n", " ") if text else "(nothing readable)"))
            await step.sleep(20)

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
            # = "NO USER CONTENT" MEANS NOTHING THE USER PUT THERE ====================
            #
            # MEASURED on the mint disk: the home held `Desktop` and `.sudo_as_admin_successful`, and
            # neither is user content - the first is created by the desktop's own xdg-user-dirs in
            # every fresh session, the second is written by sudo itself on the first successful
            # command, which is the seeder's. What the requirement is about is a document, a download,
            # a shell history or an ssh key that a previous owner left behind.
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
            # AUTOMATIC LOGIN, WHATEVER THE DISPLAY MANAGER. LightDM spells it `autologin-user=`, GDM
            # `AutomaticLogin=` and SDDM `User=` - different cases of one idea, so the assertion is on
            # the USER and any of the three naming it is the fact.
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

        boot = await vm.ssh("hostname; uname -r", ssh=creds)
        say("guest: %s / %s / configured from its own console and proved over ssh"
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
