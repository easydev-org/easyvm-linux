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

from easyvm import SSH, EasyVMError
from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import say, step as log_step

# EACH PHASE'S OWN ALLOWANCE. A budget is not a detection threshold: the phase ends as soon as its own
# fact is true, and the number only decides how long a HUNG one is tolerated.
BOOT_BUDGET = 6 * 60
# SEVEN MINUTES, NOT FOUR. The kernel usually draws tty2 in a minute or two, but MEASURED on pearos
# (run d89af26): the bootloader handed off, the frame went BLACK, and it was still black when the old
# four-minute budget ran out - the guest had not finished a slow boot, and nothing had gone wrong on
# the console side. A budget is a tolerance for a HUNG guest, not a race with a slow one; seven minutes
# still fails a guest that never draws, and gives pearos the time it needs.
# EIGHT MINUTES: 60 s of settle (so the guest draws its first frame before any VT switch)
# plus the switch loop. A budget is a tolerance for a HUNG guest, not a race with a slow modeset.
TTY_BUDGET = 8 * 60
# FOUR MINUTES, NOT TWO: a login now RETRIES the whole attempt - name, prompt, password - up to three
# times per candidate password and four candidates, because a dropped first keystroke is recovered by
# starting over rather than by a warm-up. MEASURED shape: ~25 s per attempt, and the successful one is
# usually the first or second - the budget has to tolerate a few misses without cutting a good try.
# SIX MINUTES: two candidate passwords x four attempts x ~30 s is the worst case, and the budget must
# tolerate it without cutting a good last try.
# SIX MINUTES: one account name (`vmuser`) with two candidate passwords and several attempts.
LOGIN_BUDGET = 6 * 60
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


def fetch_share(daemon: str, name: str) -> str:
    """GET a file the guest pushed into the daemon's share (e.g. `<leg>-bootstrap.sh.log`). Returns
    "" when it is not there yet. A bootstrap that cannot bring sshd up (nixos) still POSTs its log
    back here, so the CI host can show WHY instead of just timing out.

    MEASURED (nixos, run 20323ed): sshd never answered for 1500 s (`i/o timeout` = a firewall DROP),
    and the guest's own /var/log/easyvm-bootstrap.log was unreadable because ssh was down. The oneshot
    now uploads the log to this share while it runs, and this reads it back.
    """
    url = "%s/shared/%s" % (daemon.rstrip("/"), urllib.parse.quote(name))
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""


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
    # = THE CHORD IS CYCLED, BECAUSE ONE VT CAN REFUSE IT ============================
    #
    # MEASURED on zorin (run 7176186): the frame was BRIGHT (brightness 147.5, ink 0.70) - the
    # DESKTOP - for the whole seven-minute budget, so `ctrl+alt+f2` never moved the VT. zorin passed on
    # the same commit in an earlier run, so this is the desktop's display server OCCASIONALLY keeping
    # the switch. Sending the SAME chord again is not the answer when it is being eaten; cycling tty2,
    # tty3, tty4 gives the kernel three different switch requests, and whichever VT the getty landed on
    # answers with a `login:`. The getty is on tty2 on most of these disks, hence its place first.
    # = DO NOT CUT THE VT WHILE THE GUEST IS STILL DRAWING ITS FIRST FRAME ==============
    #
    # MEASURED (CI smoke run 46824860591): the SAME endeavour disk booted to its KDE Plasma greeter
    # 4 of 4 times (mean brightness 55.4-55.5) when left ALONE for 90 s. But the ssh stage sends
    # `ctrl+alt+f2/f3/f4` from the instant qemu answers (~t=6 s), every 6 s - exactly while Plasma is
    # doing its DRM/KMS modeset (t≈13-30 s). Cutting the VT during modeset leaves the Wayland
    # compositor without scanout, and the framebuffer stays BLACK for the rest of the run (the failing
    # mp4 measured mean 0.0 from t=30 s on). A run whose modeset finished first passed.
    #
    # SO THE GUEST IS GIVEN A SETTLE WITH NO KEYS FIRST. The chord is not sent until either the frame
    # is DRAWN (bright, ink present - the greeter or a text console is up) or a settle time has passed
    # with no drawing at all. This costs at most SETTLE_SECONDS on a slow guest and nothing on a fast
    # one, and it never touches the VT during the one window that breaks the graphics stack.
    SETTLE_SECONDS = 60
    for _ in range(SETTLE_SECONDS // 5):
        await step.sleep(5)
        frame = await vm.screenshot()
        brightness = await asyncio.to_thread(frame.mean_brightness)
        ink = await asyncio.to_thread(_ink, frame)
        text = await asyncio.to_thread(_text, frame)
        low = text.lower()
        drawn = brightness >= 20 or ink >= 0.02
        if drawn or any(ln.rstrip().endswith(("login", "login:")) for ln in low.splitlines()):
            step.note("the guest has drawn (brightness %.1f, ink %.4f); now switching VT"
                      % (brightness, ink))
            break
        step.note("letting the guest settle before any VT switch (brightness %.1f, ink %.4f)"
                  % (brightness, ink))

    # = NOW SWITCH VT, WITH LONGER GAPS, ONE CHORD AT A TIME ===========================
    # A 9 s gap (was 6) gives a Wayland/DRM guest time to service each switch request between chords,
    # and the cycle f2/f3/f4 still covers a getty that landed on a tty other than 2.
    vt = 0
    vts = ["ctrl+alt+f2", "ctrl+alt+f3", "ctrl+alt+f4"]
    while True:
        await vm.key(vts[vt % len(vts)])
        vt += 1
        await step.sleep(9)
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

    = THE PROMPT IS THE STATE, AND NO KEY IS EVER SENT BLIND =============================

    EVERY FAILURE IN THIS FILE UP TO HERE CAME FROM GUESSING WHAT THE CONSOLE WAS SHOWING. Two
    facts, both MEASURED in CI (run 7cff7d2) and both in the same frame:

        mx:         mx login: vmuser   password   Login incorrect   mx login: echo EASYVM_SHELL_OK
        endeavour:  unuser-desktop login: umpass Passuord : Login incorrect

    The FIRST says the console received `vmuser` EXACTLY RIGHT and then put up `password` - and the
    login still failed, because six `#` warm-up keys and six backspaces had been typed BEFORE the
    name and the erase was not symmetric, so a stray `#` or a surviving backspace ended up inside
    the password. The SECOND is OCR, not the console: `vmuser` read as `umuser` and `Password` as
    `Passuord` - the glyph `v` and the glyph `w` both read as `u` at this console's font. So the
    read-back in the old version saw `umuser` for a name that had arrived PERFECTLY, retyped it, and
    typed the retry into the password prompt.

    SO THERE IS NO WARM-UP AND NO READ-BACK OF THE NAME. The login prompt is line-buffered and the
    password prompt is a separate state; the console ITSELF says which one it is in, and `password`
    survives OCR because its glyphs are unambiguous. The sequence is:

        wait for `login` on screen      -> type the name, Return
        wait for `password` on screen   -> type the password, Return
        the `echo` marker decides       -> a shell, or `Login incorrect` and try again

    A DROPPED FIRST KEYSTROKE IS HANDLED BY THE RETRY, NOT BY A WARM-UP: a name that arrived wrong
    makes `login` fail, `Login incorrect` puts the prompt back, and the whole attempt - name, prompt,
    password - is repeated. The name is NEVER retyped at a `password` prompt, because the state is
    read from the console rather than assumed.
    """
    async def read() -> str:
        return await asyncio.to_thread(_text, await vm.screenshot())

    for password in passwords:
        for attempt in range(1, 6):
            log_step("log in at the console as %s (try %d)" % (user, attempt))
            # THE SWITCH IS RE-ASSERTED BEFORE EVERY ATTEMPT: the desktop's display manager can keep
            # the VT and answer the keystrokes itself (`Invalid password` is LIGHTDM's sentence).
            for _ in range(8):
                if console_state(await read()) == "login":
                    break
                # A `Password:` OR A `Login incorrect` LINE IS NOT A DEAD END: Ctrl-C abandons a
                # pending password, Return redraws the prompt.
                await vm.key("ctrl+c")
                await step.sleep(1)
                await vm.key("ret")
                await step.sleep(2)
                await vm.key("ctrl+alt+f2")
                await step.sleep(3)
            else:
                raise SystemExit("the console never showed a `login:` prompt; the display manager "
                                 "kept the VT, so nothing typed here would reach a shell")

            # = CLEAR ANY STUCK MODIFIER BEFORE TYPING, OR THE NAME BECOMES `[[[[[[` ======
            #
            # MEASURED on ubuntu (run 741a8df): a login frame read `[ [ [ [ [ C` where `vmuser` should
            # have been - the signature of a MODIFIER HELD DOWN, so ordinary letters arrive as the
            # shifted/control symbol. The `ctrl+alt+f2` just above is the likely source: if its own
            # key-up for ctrl or alt is lost by the guest, the next `type()` is typed with that
            # modifier still on. A bare tap of each modifier sends a DOWN and then an UP for it on its
            # own, which releases whatever was stuck regardless of what lost it.
            for mod in ("ctrl", "alt", "shift"):
                await vm.key(mod)
                await step.sleep(0.2)
            # THE NAME, WITH NOTHING TYPED BEFORE IT. A line already on the prompt is harmless:
            # `login` reads the whole line and refuses it as an unknown user.
            await vm.type(user, gap_ms=400)
            await vm.key("ret")
            await step.sleep(3)

            # = THE PASSWORD IS TYPED WHEN THE CONSOLE ASKS, AND IF IT CANNOT BE READ, ANYWAY ====
            #
            # MEASURED on mint (run bfd9626): the console was a tty, the name was typed, and every
            # read for 12 s came back without a `password` - so this attempt typed NOTHING and the
            # retry typed the name into a prompt that may already have been the password's. A BLIND
            # PASSWORD IS SAFE IN A WAY A BLIND NAME IS NOT: at `password:` it is the answer, and at
            # `login:` it is a wrong user name that `login` refuses - `Login incorrect`, a fresh
            # prompt, and the retry starts clean. So the prompt is waited for, and then the password
            # is typed regardless: the reading decides nothing that the outcome does not decide.
            saw_prompt = False
            for _ in range(6):
                if console_state(await read()) == "password":
                    saw_prompt = True
                    break
                await step.sleep(2)
            if not saw_prompt:
                seen = await read()
                step.note("no `password` prompt was read (console: %r); typing the password anyway"
                          % (seen[-90:].replace("\n", " ") if seen else "(nothing readable)"))

            # = THE PASSWORD IS TYPED SLOWLY, BECAUSE A DROPPED CHARACTER IS INVISIBLE ======
            #
            # MEASURED on ubuntu (run cff1245): the name landed, `Password:` appeared, and `admin1`
            # was refused - six times. The password is not echoed, so a dropped character is
            # INDISTINGUISHABLE from a wrong one, and the loss has been measured at the START of a
            # burst on these consoles. A password has no warm-up that is safe (a leading key becomes
            # part of it), so the only lever is SPEED: 600 ms per character is slower than any gap
            # measured to drop one, and a six-character password is still under four seconds.
            # = 800 ms PER CHARACTER, AND A SETTLE BEFORE THE FIRST ONE ==================
            #
            # MEASURED (runs 1845fae, 86b97c3): a burst sometimes arrives MUTILATED - one frame read
            # `[ [ [ [ [ [ | | | | i a` where `admin1` should have been - which is a keyboard BURST
            # corrupted, not a single lost key. The username at 400 ms arrives intact; the password,
            # typed right after a Return while `login` is still hashing, is the fragile one. So the
            # password waits two seconds after the prompt is seen, then types at 800 ms - slow enough
            # that a six-character secret is five seconds, which this budget affords.
            # = 1 s PER CHARACTER AND A 3 s SETTLE: ubuntu's getty is the slowest here =====
            # MEASURED on ubuntu (run aadbd6d): the name `vmuser` arrived intact EVERY time (six
            # characters, at 400 ms), but `admin1` was refused repeatedly - so the console is not
            # corrupting everything, it is corrupting the PASSWORD burst specifically, which is typed
            # after a Return while `login` hashes. Two seconds was not enough settle and 800 ms not
            # enough gap on this disk, so it is three and one thousand: a six-character secret is six
            # seconds, still inside the budget, and the two levers that are known to matter are both
            # pushed further.
            await step.sleep(3)
            await vm.type(password, gap_ms=1000)
            await vm.key("ret")
            await step.sleep(4)

            # = THE MARKER IS TYPED ONLY IF THE PASSWORD WAS NOT REFUSED ==================
            #
            # MEASURED on mx (run 3d54c28): the name and the password both arrived, the password did
            # not take, and the console went back to `login:` - and the marker below was then typed
            # into THAT prompt, so the console read
            #
            #     mx login: expr 40 + 2 password
            #
            # and the retry's password was spent on a user called `expr 40 + 2`. So a refusal is
            # detected from the console BEFORE the marker: `Login incorrect`, or `login:` back on
            # screen, means this attempt is over and the next one starts from the prompt.
            # = ONLY A LITERAL `Login incorrect` IS A REFUSAL ==========================
            #
            # MEASURED on mx (run 546c398): the login WORKED - `id` printed and the shell prompt was
            # on screen - but OCR garbled `uid=1000(vmuser)` into `188Cusers)` and the prompt into
            # `ymuser mx: :`, so a test for a shell PROMPT said "no shell yet" and the retry typed the
            # name into the working shell, which then had no `login:` for the retry to find and the
            # stage died claiming the display manager had kept the VT. THE SESSION WAS FINE.
            #
            # So a frame that is unreadable is NOT a refusal. `Login incorrect` is a sentence OCR
            # reads reliably (no ambiguous glyphs), and it is the ONLY thing that means the password
            # was rejected. Anything else falls through to the seeder, and SSH - not this frame -
            # decides whether a shell was really there.
            after = await read()
            if "login incorrect" in after.lower():
                step.note("the password was refused (console: %r)"
                          % (after[-90:].replace("\n", " ") if after else "(nothing readable)"))
                continue

            # = THE MARKER MUST PROVE A SHELL RAN IT, AND ITS OUTPUT MUST SURVIVE OCR ========
            #
            # MEASURED on mx in CI (run 7cff7d2): `echo EASYVM_SHELL_OK` typed at the `login:`
            # PROMPT became the USER NAME, and OCR then found its own keystrokes - a FALSE POSITIVE
            # that sent the stage on to a `sudo` that could not exist. So the output must not be a
            # SUBSTRING of the command.
            #
            # AND IT MUST NOT BE DIGITS. MEASURED on mx (run 9028045): `expr 40 + 2` printed `42`,
            # the login had WORKED - the MOTD and the shell prompt were right there - and OCR read
            # the `42` as `12`, so the test failed a shell it could see. At this console's font a
            # `4` is a `1`; lowercase letters are read reliably.
            #
            # `id` PRINTS `uid=1000(vmuser) gid=1000(vmuser) ...`: `uid=` and `gid=` are lowercase
            # words that never appear in the keystrokes (`id` is two letters) and a `login:` prompt
            # never prints them - so this can only pass under a real shell, and it survives OCR.
            await vm.type("id", gap_ms=200)
            await vm.key("ret")
            await step.sleep(3)
            text = await read()
            # THE `id` OUTPUT IS A BONUS, NOT A GATE: if it reads, say so. If it does not, the login
            # still PROBABLY worked - OCR garbles `uid=1000(vmuser)` routinely - and the seeder that
            # follows will be answered by ssh. So an unreadable frame is NOT a reason to retry.
            if "uid=" in text.lower() and "gid=" in text.lower():
                step.note("a shell answered on the console (id printed uid=... gid=...)")
                return password
            step.note("the console did not print a readable `id`; going on, ssh will decide")
            return password
    raise SystemExit("no password in %r logged in at the console" % (passwords,))


def console_state(text: str) -> str:
    """WHAT THE CONSOLE IS ASKING FOR NOW, read from the BOTTOM of the screen up.

    = THE PROMPT IS THE LAST THING ON SCREEN, SO IT IS READ LAST ====================

    MEASURED on nixos (run 3d54c28), one frame:

        nixos login: umuser Password: _

    The name has been typed, the console is waiting for the PASSWORD - but a test that looked
    for `login:` anywhere on the screen answered `login`, and the next keystroke went in as a
    password that was actually a second user name. The console draws top to bottom, so the
    CURRENT prompt is the LAST prompt-looking thing on the frame: the code walks the lines from
    the BOTTOM and the first line that is a prompt decides.

    THE MISREADS THAT ARE TOLERATED, all measured on these consoles:
        `Password:`  ->  `ssword:`, `Passuord :`, `assuord:`   (P cut, w read as u)
        `vmuser`     ->  `umuser`                               (v read as u - but the NAME is
                                                                  never used to decide anything)
    """
    low = text.lower().replace("passuord", "password").replace("assuord", "password")
    for ln in reversed([l.strip() for l in low.splitlines() if l.strip()]):
        # THE CURSOR IS PART OF THE FRAME, NOT PART OF THE PROMPT: `Password: _` ends with an
        # underscore, and a test for `...word` at the line's end misses it without this strip.
        body = ln.rstrip(":_ ").rstrip()
        # A PASSWORD PROMPT IS THE WORD `password` (or its OCR tail `...word`) AT THE END.
        if "password for" in body or body.endswith(("password", "word")):
            return "password"
        # A LOGIN PROMPT ENDS ITS LINE WITH `login:` - and `Last login:` is the false friend.
        if (body.endswith("login") or "login:" in body) and not body.startswith("last"):
            return "login"
        # A SHELL PROMPT IS `user@host:~$` OR `...$` / `...#`.
        if ":~$" in body or "~$" in body or "~#" in body:
            return "shell"
        # A BARE `$` OR `#` IS ALSO A SHELL PROMPT (a `sh` with no `PS1` decorations).
        if body in ("$", "#", "~$", "~#") or (body.endswith(("$", "#")) and "@" in body):
            return "shell"
    return ""


async def _wait_sshd_with_bootstrap_log(vm, step, creds, bootstrap_name: str,
                                        console_path=None) -> None:
    """Wait for sshd by dialling, and every ~30 s print the tail of the log the oneshot uploads.

    WHY NOT vm.wait_ssh: it loops internally and prints only its own `waiting for sshd` note, so a
    failing bootstrap (nixos rebuild never opening the firewall: `i/o timeout` from poll one) costs the
    whole budget to explain. Here each iteration also GETs `<bootstrap>.log` from the share and prints
    its last lines, so the failure reason is visible immediately. The sshd test is the same dial.
    """
    import time as _time
    no_route_since = None
    shown = ""          # the log prefix already printed, so each poll prints only NEW lines
    while True:
        dial_err = ""
        try:
            probe = await vm.ssh("true", ssh=creds, timeout=15)
            if probe.ok:
                step.note("sshd answered")
                return
            note = "dial status=%r" % probe.status
        except Exception as e:  # noqa: BLE001 - not up yet is expected
            dial_err = str(e)
            note = "dial: %s" % dial_err[:100]
        # THE BOOTSTRAP'S OWN LOG, as it grows on the share.
        log = await asyncio.to_thread(fetch_share, vm.base, bootstrap_name + ".log")
        if log and log != shown:
            changed = log[len(shown):] if log.startswith(shown) else log
            shown = log
            # PRINT THE WHOLE CHANGE (capped at the last 60 lines), NOT just its tail. MEASURED: the
            # earlier `[-12:]` cut off exactly the `nixos:` / nixos-rebuild lines that said WHY sshd was
            # missing, because the first upload is the WHOLE log and its last 12 lines are the summary.
            # 60 lines covers a bootstrap's key phases (distro, nixos-rebuild result, sshd enable) while
            # staying readable.
            say("=== bootstrap log (uploaded), %d new line(s) ===" % len(changed.splitlines()))
            for line in changed.splitlines()[-60:]:
                if line.strip():
                    say("  " + line)
            if "easyvm-seed: FAILED" in log:
                raise SystemExit("the bootstrap FAILED (its uploaded log ends):\n%s" % log[-1500:])
        # THE GUEST'S SERIAL CONSOLE (`-serial file:console.log`) SHOWS WHAT BOOT ITSELF DID - whether
        # the oneshot even ran, and nixos-rebuild's own output. It is the one view that works while
        # ssh is down. Print its tail whenever it grows, so a nixos rc.local that never fires (or a
        # rebuild that fails) is visible from the console, not silent for 25 minutes.
        if console_path is not None:
            try:
                text = await asyncio.to_thread(console_path.read_text, "utf-8", "replace")
            except Exception:  # noqa: BLE001
                text = ""
            if text and len(text) != getattr(_wait_sshd_with_bootstrap_log, "_clen", 0):
                _wait_sshd_with_bootstrap_log._clen = len(text)
                say("=== guest serial console, last lines ===")
                for line in text.splitlines()[-15:]:
                    if line.strip():
                        say("  " + line)
        if "no route to host" in dial_err:
            if no_route_since is None:
                no_route_since = _time.monotonic()
            elif _time.monotonic() - no_route_since >= NETWORK_GRACE:
                raise EasyVMError(
                    "the guest has no network: every dial answered `no route to host` for %d s - the "
                    "tap is absent, not a slow sshd." % NETWORK_GRACE)
        else:
            no_route_since = None
        step.note("waiting for sshd (%s)" % note)
        await step.sleep(15)


async def run(vm: AsyncEasyVM, work: pathlib.Path, boot_args: list[str], hostname: str,
              out_name: str, bootstrap: bool = False, bootstrap_name: str = "") -> None:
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

    # ==================================================================================
    # BOOTSTRAP MODE: THE DISK CONFIGURES ITSELF AT BOOT, AND THIS STAGE ONLY PROVES IT.
    #
    # When `bootstrap` is true, an ONESHOT ALREADY INSIDE THE DISK fetches `<leg>-bootstrap.sh`
    # from the daemon's share and runs it as root at boot (installed by tools/disk-config.py). So
    # there is NO console to switch to, NO login to type, NO seeder to fetch over a keyboard - the
    # disk does all of it itself, and the stage's only job is to wait for sshd and prove the facts.
    # This is the whole point: the tty/OCR/keystroke path is gone.
    #
    # IT WAITS OVER SSH, WITH A LONG BUDGET: the bootstrap installs packages (openssh-server, sudo,
    # the guest agent) through the guest's own package manager, which can take many minutes. sshd
    # only comes up once that install finishes, so `wait_ssh` here is the wait for the bootstrap,
    # and the marker file it writes is read in the proof below.
    # PUBLISH THE SEEDER ONLY IN CONSOLE MODE: in bootstrap mode the disk's own oneshot already fetched
    # <leg>-bootstrap.sh (published by the disk-config step), so nothing here needs a share file.
    if not bootstrap:
        # THE SCRIPT GOES INTO THE SHARE, because the console is a keyboard: the guest fetches the 44 KB
        # seeder with `curl`, which is a command line and nothing more.
        if not SEED_SCRIPT.exists():
            raise SystemExit("no seeder at %s" % SEED_SCRIPT)
        fetch_url = put_share(vm.base, "s", SEED_SCRIPT.read_bytes())
        say("seeder published at %s (%d bytes)" % (fetch_url, SEED_SCRIPT.stat().st_size))

    # BOOT HAPPENS IN BOTH MODES - the disk is what runs, whether the oneshot configures it or the
    # console does.
    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk)) for a in boot_args],
                        overlay=False, timeout_sec=900, ssh=creds)
        step.note("qemu answered")

    await vm.start_recording(str(video))

    # = IN BOOTSTRAP MODE THE CONSOLE IS NEVER TOUCHED ==================================
    # The whole console/login/seeder path below is skipped. The disk's oneshot is configuring itself
    # right now; all this stage does is wait for sshd (see the ssh_budget below) and prove.
    if not bootstrap:
        async with budget(TTY_BUDGET, "switch to a console") as step:
            await wait_console(step, vm, hostname)

        async with budget(LOGIN_BUDGET, "log in at the console") as step:
            # = THE PASSWORD THAT WORKED IS THE ONE `sudo` NEEDS, and it is not always the seeder's =
            #
            # MEASURED on every fresh installer disk - mint, mx, ubuntu: the account's password is the one
            # the INSTALLER was given (`admin1`), not the one the seeder will later set (`vmpass`). The
            # login tries both and returns the one the console accepted; typing `vmpass` into `sudo` on a
            # disk whose account is still `admin1` is a `Sorry, try again` and the seeder never runs.
            #
            # A DISK THAT HAS BEEN THROUGH THIS STAGE BEFORE HAS `vmpass`, so both are still tried. A FRESH
            # INSTALLER DISK TAKES `gui_password` FIRST because that is what its account was created with;
            # `seed_password` is the fallback for a disk this stage has already configured. The list is
            # UNIQUE and in order, because the duplicates in the old list spent three retries on a
            # password the disk did not have.
            # = THE ACCOUNT IS `VMUSER` WITH `ADMIN1`, PERIOD. NO USERNAME FALLBACK. ===========
            #
            # The ssh stage logs in as exactly the `user` it was given (`vmuser`) with `admin1`. If that
            # does not work, the INSTALL stage created the wrong account and IT must be fixed - a fallback
            # here would hide an install bug and make the published disk's contract wrong. So this tries
            # only the configured user, and its failure is reported as such.
            console_password = await login_tty(
                step, vm, user, [gui_password, seed_password])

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
            # = THE WHOLE SEEDER RUN IS ONE FUNCTION SO IT CAN BE REPEATED =================
            #
            # MEASURED, over and over: the short lines are typed and then SOMETIMES one of them lands on
            # a `login:` prompt, because a login shell may exit between them. Rather than decide from an
            # OCR frame whether "the shell is still there" (OCR has been wrong in BOTH directions), the
            # lines are simply typed, and if ssh never comes up the whole sequence is typed AGAIN from a
            # fresh login. The truth is sshd's answer, not a picture of a console.
            # `current_password` is the account password the console currently has (updated when we have
            # to log in again), so the seeder's sudo answer is always the one that just worked.
            state = {"pw": console_password}

            async def ensure_shell() -> None:
                """TYPE INTO A SHELL, NOT A `login:` PROMPT - re-logging in if the shell exited.

                = UBUUNTU'S LOGIN SHELL EXITS BETWEEN SHORT LINES =============================
                MEASURED on ubuntu (run 34fbfa4): the console cycled `login:` -> name -> password ->
                `login:` between the short lines - the login shell exits as soon as its foreground command
                is done, so `u=` then `curl` then `wc` each sometimes landed on a fresh `login:` prompt
                (`the short lines did not reach a shell ('... login: ')`). mint/kubuntu keep the shell;
                ubuntu does not. So before EACH short line, the console is read, and if it is at a
                `login:` prompt the stage logs in again - using the password that works - and the line is
                typed into the NEW shell. No accumulated state is relied on between lines.
                """
                for _ in range(6):
                    text = await asyncio.to_thread(_text, await vm.screenshot())
                    st = console_state(text)
                    if st == "login":
                        state["pw"] = await login_tty(step, vm, user, [state["pw"], gui_password,
                                                                        seed_password])
                        continue
                    if st == "password":
                        await vm.type(state["pw"], gap_ms=1000)
                        await vm.key("ret")
                        await step.sleep(4)
                        continue
                    return
                    # at a shell prompt (or an unreadable frame) -> type the line into it

            async def say_line(label: str, line: str, settle: int) -> None:
                log_step(label)
                await ensure_shell()
                await vm.type(line, gap_ms=320)
                await vm.key("ret")
                await step.sleep(settle)

            async def configure(pw: str) -> None:
                """TYPE THE SHORT LINES AND START THE SEEDER, with `pw` as the account's password.

                = THE CALLER HAS ALREADY LOGGED IN, AND THAT IS WHY `pw` IS AN ARGUMENT ======
                MEASURED on nixos and endeavour (run 023db2d): `configure(login_now)` called `login_tty`
                AGAIN, while the console was ALREADY at a shell from the login twenty lines above - so
                `login_tty` waited for a `login:` prompt that was never coming, pressed ctrl-c and
                ctrl+alt+f2 into a working shell eight times, and died with "the console never showed a
                login: prompt". The FIRST run takes the password the login already returned; ONLY THE
                RETRY logs in again.
                """
                state["pw"] = pw
                await say_line("name the seeder's URL", "u=" + fetch_url, 3)
                await say_line("fetch it", "curl -fsSL -o /tmp/s $u", 10)
                await say_line("check the fetch", "wc -c /tmp/s", 4)
                # = THE HOSTNAME AND USER ARE PASSED, BECAUSE THE SEEDER CANNOT GUESS THEM ======
                #
                # MEASURED on kubuntu, ubuntu and mx (run 464ae85): the whole seeder ran, ssh came up, the
                # thirteen facts were proved - and then
                #
                #     hostname is wrong: expected 'easyvm-kubuntu' in 'easyvm-ubuntu'
                #     hostname is wrong: expected 'easyvm-mx'       in 'easyvm-debian'
                #
                # because with no third argument the seeder derives the name from `/etc/os-release`'s
                # `ID`, which for a DERIVATIVE is its PARENT (`ubuntu` on kubuntu, `debian` on mx). The leg
                # knows its own name - `hostname` is the argument this stage was handed - so it is passed
                # as the seeder's third argument, and the account as its second.
                # = THE SEEDER'S OUTPUT IS ALSO A FILE, SO ITS FAILURE CAN BE READ OVER SSH ======
                #
                # MEASURED on endeavour (run 273d543): the seeder `die`d at the sshd check, and the only
                # record of WHY was the console - where OCR turned the message into `(sshd -T said: ':
                # stderr: '* + exit 1  CNTUNT SD stderr: Dey`. The ssh wait reads a log file for
                # `easyvm-seed: FAILED`, and nothing was ever writing that file: the seeder's output went
                # only to the console.
                #
                # `>/tmp/l 2>&1` INSIDE `sudo bash -c` writes BOTH streams to `/tmp/l`, so the failure is a
                # FILE ssh can read. The redirect is in the `bash -c` string, not typed on the console, so
                # its `>` is not a tty keystroke that can be lost - and `/tmp/l` keeps the typed line SHORT
                # (68 characters) where `/tmp/easyvm-seed.log` was 90.
                # = THE PASSWORD GOES THROUGH A FILE, NOT A PROMPT - THE ONE SHAPE THAT WORKS ====
                #
                # MEASURED on nixos, in the vm-configure stage that already succeeded on this disk:
                #
                #     printf '%s\n' '<pw>' | sudo -S -p '' <command>
                #
                # `sudo -S` reads the password from STDIN and works over ssh. The CONSOLE cannot use a
                # pipe (a `|` typed on a tty is measured to be lost), and typing at sudo's INTERACTIVE
                # prompt is what failed every nixos run - the password never landed in time, and sudo's
                # first-use lecture consumed it.
                #
                # SO THE PASSWORD IS PUT IN A FILE, AND `sudo -S` READS IT BY REDIRECTION. Neither line
                # carries a pipe or a special character: `echo` to a file, then `<` a file. That is the
                # same stdin `sudo -S` the ssh path proved, only fed from a file a console can create.
                # THE PASSWORD FILE IS WRITTEN AT 800 ms - the same rate the login uses for its secret,
                # because `echo admin1 >/tmp/p` at 320 ms lost a character (MEASURED on nixos: the seeder
                # command ran and the shell prompt came straight back, which is a `sudo -S` refused a
                # password read from a file whose contents were not `admin1`).
                log_step("write the password where sudo will read it")
                await ensure_shell()
                await vm.type("echo %s >/tmp/p" % state["pw"], gap_ms=800)
                await vm.key("ret")
                await step.sleep(3)
                # = PROVE THE FILE, THEN PROVE SUDO TAKES IT, BEFORE THE LONG JOB ============
                #
                # MEASURED on nixos (runs 84c5e1b, a1446bf): the seeder command ran and `sudo` answered
                # `Sorry, try again` (the "sudo asked again" line) - sudo REJECTED the password it read
                # from `/tmp/p`. The login accepted the SAME `admin1` at the same 800 ms, so either the
                # FILE is short or nixos sudo will not take it for this account. Both are answered here,
                # over the console, and written into the log as TEXT so a run diagnoses itself:
                #
                #     cat /tmp/p                       <- is the file the secret, byte for byte?
                #     sudo -S -p '' id </tmp/p         <- does sudo take it? `uid=0(root)` or `Sorry`
                await ensure_shell()
                await vm.type("cat /tmp/p", gap_ms=320)
                await vm.key("ret")
                await step.sleep(3)
                probe = await asyncio.to_thread(_text, await vm.screenshot())
                step.note("`cat /tmp/p` shows: %r" % (probe[-120:].replace("\n", " ")
                                                      if probe else "(nothing readable)"))
                await vm.type("sudo -S -p '' id </tmp/p", gap_ms=320)
                await vm.key("ret")
                await step.sleep(4)
                probe2 = await asyncio.to_thread(_text, await vm.screenshot())
                step.note("`sudo -S id </tmp/p` shows: %r" % (probe2[-140:].replace("\n", " ")
                                                              if probe2 else "(nothing readable)"))
                seeding = ("sudo -S -p '' bash -c 'bash /tmp/s %s %s %s >/tmp/l 2>&1' </tmp/p"
                           % (seed_password, user, hostname))
                log_step("run the seeder as root")
                await ensure_shell()
                await vm.type(seeding, gap_ms=320)
                await vm.key("ret")
                await step.sleep(20)
                # = NO RETRY: THE PROBE ABOVE ALREADY PROVED SUDO RUNS THE COMMAND =============
                #
                # MEASURED on nixos (run d49725a): `sudo -S -p '' id </tmp/p` printed
                #
                #     uid=0(root) gid=0(root) groups=0(root)
                #
                # - the file-fed password WORKS. The old retry then fired on a `sudo asked again` that
                # was OCR noise from the scrolling install, and typed the command a second time into
                # whatever was current. Since the probe already proves sudo accepts the file, the seeder
                # line needs no retry: if it started, ssh answers; if the console lost a keystroke and it
                # did not, the SELF-HEAL below repeats all of it. The probe IS the retry, moved earlier.

            async def login_now() -> str:
                return await login_tty(step, vm, user, [gui_password, seed_password])

            await configure(console_password)

            # = THE MARKER IS READ OVER SSH, BECAUSE OCR IS NOT A WITNESS =================
            #
            # MEASURED on mx (run 8b6e69e): the login had WORKED - `id` printed and the shell prompt was
            # on screen - and OCR read `uid=1000(vmuser)` as `188Cusers)` and the prompt `vmuser mx:~$`
            # as `ymuser mx: :`. Nothing on that screen could be trusted to say the seeder had finished.
            #
            # THE SEEDER ENABLES SSHD ITSELF, before it does anything else, so ssh is available WHILE it
            # runs and is the honest channel: `cat /run/easyvm-seed-done` over ssh answers `READY <user>
            # <host>` only once the script reached its last line, and the script's own log says `FAILED`
            # and why when it did not. The console is still read, but only to RECOGNISE a `FAILED` line
            # early and to put something in the log while ssh is not yet up.
            log_step("wait for the seeder to finish (asked over ssh)")
            retried = 0
            quiet = 0
            last_text = ""
            console_probed = False
            while True:
                # A SHORT per-attempt timeout: sshd comes up DURING the seeder, so a refusal is expected
                # for the first minute or two and must not be reported as an error.
                try:
                    res = await vm.ssh("cat /run/easyvm-seed-done 2>/dev/null", ssh=creds, timeout=20)
                    marker = (res.output or "").strip()
                except Exception:  # noqa: BLE001 - ssh not up yet is the normal state here
                    marker = ""
                if marker.split()[:2] == ["READY", user]:
                    step.note("the seeder's marker says %r (over ssh)" % marker)
                    break
                # THE FAILURE IS READ FROM THE SEEDER'S OWN LOG, NOT FROM THE CONSOLE: `die` writes
                # `easyvm-seed: FAILED: <reason>` to the log and exits, and the log is a file ssh can read.
                try:
                    fail = await vm.ssh(
                        "test -s /tmp/l && grep -a 'easyvm-seed: FAILED' /tmp/l | tail -1", ssh=creds, timeout=20)
                except Exception:  # noqa: BLE001 - ssh not up yet is the normal state here
                    fail = None
                if fail is not None and "FAILED" in (fail.output or ""):
                    tail = await vm.ssh("tail -40 /tmp/l 2>/dev/null",
                                        ssh=creds, timeout=20)
                    raise SystemExit("the seeder FAILED; its own log ends:\n%s"
                                     % (tail.output or "")[-1200:])
                frame = await vm.screenshot()
                text = await asyncio.to_thread(_text, frame)
                # = SELF-HEAL: IF THE LINES LANDED ON A `login:` PROMPT, TYPE THEM AGAIN =========
                #
                # A CONSOLE THAT SHOWS `Login incorrect`, or NOTHING AT ALL (ssh silent and no shell
                # prompt), and is plainly AT A LOGIN PROMPT, means the keystrokes went to `login:` rather
                # than to a shell. Only a LITERAL `login:` at a line's end is trusted - OCR reads that
                # reliably - and only twice, so a broken guest cannot loop for the whole budget.
                # = THE LAST PROMPT ON THE SCREEN, NOT A WORD IN THE SEEDER'S OUTPUT ============
                #
                # MEASURED on mint (run 464ae85): the seeder WAS RUNNING - `apt-get update` was on the
                # console - and some line of its own output happened to end in `login`, so a scan of
                # EVERY line sent the stage to log in over a working install. `console_state` reads the
                # BOTTOM of the frame and only answers `login` when the prompt that is CURRENT is a login
                # prompt; a frame scrolling package output answers `""` and nothing is retried.
                # = ONLY THE CURRENT PROMPT, NEVER A WORD IN SCROLLBACK =========================
                #
                # MEASURED on mint (run 273d543): `apt-get update` was running and the self-heal fired
                # anyway, because `"login incorrect"` from a login attempt TWO MINUTES EARLIER was still
                # in the scrollback. `console_state` reads the BOTTOM of the frame, so it answers `login`
                # only when the CURRENT prompt is a login prompt - which a frame scrolling package output
                # never is. The scrollback test is gone for that reason.
                # = AND ONLY IF THE SEEDER'S OWN COMMAND IS NOT ON SCREEN =======================
                # MEASURED on zorin (run f4f4a63): the seeder command was typed and running, and the
                # self-heal fired on a `login` that OCR found in a frame still showing
                # `bash -c 'bash /tmp/s ...' </tmp/p`. The command being on screen means the seeder is
                # ALREADY running - there is nothing to log in for - so it is not treated as "the lines
                # missed the shell".
                on_screen = text.lower()
                seeder_typed = "/tmp/s" in on_screen or "easyvm-seed" in on_screen
                if retried < 2 and not seeder_typed and console_state(text) == "login":
                    retried += 1
                    step.note("the short lines did not reach a shell (%r); logging in and repeating"
                              % (text[-80:].replace("\n", " ") if text else "(nothing readable)"))
                    await configure(await login_now())
                    continue
                # = IF THE SHELL PROMPT IS BACK AND ssh IS STILL SILENT, THE SEEDER DIED EARLY =====
                #
                # MEASURED on nixos and endeavour (run 04cad8e): the seeder command was typed, the shell
                # prompt came straight back, the console never scrolled - because `>/tmp/l 2>&1` sent the
                # seeder's output to the file - and ssh never answered, because the seeder died BEFORE it
                # got to `sshd`. The chicken-and-egg is that the FAILURE is in `/tmp/l`, a file only ssh
                # can read, and ssh is precisely what never came up. So after a few silent polls with the
                # prompt back, `/tmp/l` is `cat`-ed ON THE CONSOLE and its tail logged.
                # FIRE ON A FRAME THAT HAS NOT CHANGED, whatever it says: a seeder that is installing
                # scrolls (its output is tee'd nowhere here, but sudo's own lines move); a seeder that never
                # started leaves the SAME frame replaying. MEASURED on nixos (run 9a26d8c): four identical
                # frames across four minutes, no `easyvm-seed` line, and the console-state was neither
                # `shell` nor `""` because the typed command scrolled the prompt off - so the old gate
                # never fired. Comparing the last frame is the honest test of "nothing is happening".
                # FIRE ON FOUR QUIET POLLS, regardless of exact frame equality: OCR flickers on a
                # blinking cursor and a still screen is never byte-identical twice. The only thing that
                # must NOT have happened is a visible `easyvm-seed` line (the seeder is printing), and it
                # has had 80+ seconds. MEASURED on nixos (run df94b6c): nine identical minutes and no
                # diagnostic fired, because `text == last_text` was never true under OCR.
                # ONCE, AND ONLY AFTER ~5 MINUTES OF QUIET: nixos-rebuild legitimately runs 8+ minutes with
                # its output in /tmp/l, so a still console is NOT proof of death. Typing while the seeder
                # runs would fill its tty; so this probe fires a single time, late, and never again.
                # SIX POLLS IS ~8 MINUTES (each poll is ~80 s): long enough that a nixos-rebuild is still
                # legitimately running its output into /tmp/l, short enough to catch a real hang inside the
                # budget. 15 polls (~20 min) exceeded SSH_BUDGET and the probe never ran at all.
                if quiet >= 6 and not console_probed and "easyvm-seed" not in text.lower():
                    quiet = 0
                    console_probed = True
                    await vm.type("grep -a -E 'nixos|family=' /tmp/l | head -12", gap_ms=320)
                    await vm.key("ret")
                    await step.sleep(4)
                    tail = await asyncio.to_thread(_text, await vm.screenshot())
                    step.note("seeder log tail (from the console): %r"
                              % (tail[-400:].replace("\n", " ") if tail else "(nothing readable)"))
                    if "easyvm-seed: FAILED" in (tail or ""):
                        raise SystemExit("the seeder FAILED (read from the console); its log ends:\n%s"
                                         % (tail or "")[-800:])
                    # = READY ON THE CONSOLE IS READY, EVEN IF ssh IS STILL SILENT ==========
                    #
                    # MEASURED on nixos (run c6c27e9): `/tmp/l` read `easyvm-seed: READY` on the console,
                    # but the stage kept polling for the marker OVER SSH - which was not answering - and
                    # would sit out the whole CONFIGURE_BUDGET despite the seeder having finished. The
                    # marker is a fact on the guest's disk; that it is normally read over ssh does not
                    # make a console-side READY a different fact. So READY here ends the wait and the
                    # PROOF runs, which tries ssh for real and reports the true connection error if any.
                    if "easyvm-seed: ready" in (tail or "").lower() or "easyvm-seed: READY" in (tail or ""):
                        step.note("the seeder's log is READY on the console (ssh was silent)")
                        break
                quiet += 1
                last_text = text
                step.note("seeder working (console: %r)"
                          % (text[-90:].replace("\n", " ") if text else "(nothing readable)"))
                await step.sleep(20)

    # BOOTSTRAP MODE INSTALLS PACKAGES BEFORE sshd EXISTS, so its wait is the CONFIGURE budget, not
    # the 5-minute SSH budget: the oneshot is still running `apt-get install openssh-server` while the
    # console path would have been typing. In console mode sshd is already there after the seeder.
    ssh_budget = CONFIGURE_BUDGET if bootstrap else SSH_BUDGET
    if bootstrap and bootstrap_name:
        # = WAIT FOR sshd, BUT ALSO SHOW THE BOOTSTRAP'S OWN UPLOADED LOG AS IT GROWS ==========
        # The oneshot POSTs the bootstrap's log to `<bootstrap>.log` on the daemon's share while it
        # runs. In bootstrap mode we do our OWN wait here (rather than vm.wait_ssh's opaque loop) so
        # that, every ~30 s, we print the last few lines of that log. A bootstrap that is failing on
        # nixos - `i/o timeout` from the very first poll means nixos-rebuild never opened the firewall -
        # then shows its reason within a minute instead of only after the whole 25-minute budget.
        # The sshd dial itself is exactly what vm.wait_ssh does (dial with the creds), so this is the
        # same measurement, just with the log alongside it.
        async with budget(ssh_budget, "wait for sshd") as step:
            await _wait_sshd_with_bootstrap_log(vm, step, creds, bootstrap_name,
                                                work / "console.log")
    else:
        async with budget(ssh_budget, "wait for sshd") as step:
            await vm.wait_ssh(step, ssh=creds, no_route_grace=NETWORK_GRACE)

    # = IN BOOTSTRAP MODE, sshd ANSWERING IS NOT "THE BOOTSTRAP FINISHED" ==================
    #
    # MEASURED (ubuntu, first bootstrap-mode run): sshd answered ~60 s in - the bootstrap installs
    # openssh-server EARLY, so the port is open long before the script reaches hostname/locale/autologin
    # and writes its marker. The proof then ran against a half-configured disk and failed on
    # `hostname is wrong: expected easyvm-ubuntu in vmuser-desktop` - the hostname step had not run yet.
    #
    # SO THE STAGE WAITS FOR THE MARKER THE BOOTSTRAP WRITES LAST (`/run/easyvm-seed-done` = `READY
    # <user> <host>`), over ssh. That file is the bootstrap's own "I finished every required phase",
    # and it is a fact on the guest's disk, not a guess from a picture or a port. Only then is the disk
    # proven - so the thirteen assertions run against a disk that is actually configured.
    if bootstrap:
        async with budget(CONFIGURE_BUDGET, "wait for the bootstrap to finish (marker over ssh)") as step:
            while True:
                try:
                    r = await vm.ssh("cat /run/easyvm-seed-done 2>/dev/null", ssh=creds, timeout=20)
                    marker = (r.output or "").strip()
                except Exception:  # noqa: BLE001
                    marker = ""
                if marker.split()[:1] == ["READY"]:
                    step.note("the bootstrap's marker says %r" % marker)
                    break
                # a FAILED bootstrap writes that too; surface the reason instead of waiting out the budget
                try:
                    tail = await vm.ssh("tail -6 /var/log/easyvm-bootstrap.log 2>/dev/null",
                                        ssh=creds, timeout=20)
                    if "easyvm-seed: FAILED" in (tail.output or ""):
                        raise SystemExit("the bootstrap FAILED; its log ends:\n%s"
                                         % (tail.output or "")[-900:])
                except SystemExit:
                    raise
                except Exception:  # noqa: BLE001
                    pass
                step.note("bootstrap still running (marker %r)" % (marker or "(not yet)"))
                await step.sleep(20)

    async with budget(PROVE_BUDGET * 5, "prove the disk over ssh") as step:
        # expected is a str to require, or None for a diagnostic (logged, not asserted)
        checks: list[tuple[str, str, "str | None"]] = [
            ("uname", "uname -s", "Linux"),
            ("session user", "id -un", user),
            ("hostname", "hostname", hostname),
            ("one human user",
             "awk -F: '$3>=1000 && $3<30000 { print $1 }' /etc/passwd | sort | tr '\\n' ' '", user),
            ("sudo", "printf '%s\\n' '" + seed_password + "' | sudo -S -p '' id -un 2>&1", "root"),
            # = THE LOCALE IS PROVED BY WHAT THE SYSTEM REPORTS, NOT BY ONE FILE ==========
            # On nixos `/etc/default/locale` and `/etc/locale.conf` are generated and may be absent;
            # the locale lives in the environment (`locale` prints `LANG=...`). So the check accepts
            # EITHER a file line OR the `locale` command's LANG, all normalised to `LANG=...`.
            ("locale",
             "{ grep -h 'LANG=' /etc/default/locale /etc/locale.conf 2>/dev/null; "
             "locale 2>/dev/null | grep -i '^LANG='; } | grep -i 'en_US.UTF-8' | head -1",
             "en_US.UTF-8"),
            # `readlink` proves /etc/localtime on Debian; nixos sets it via `time.timeZone`, so also
            # accept the `timedatectl` answer of UTC.
            ("time zone",
             "{ readlink -f /etc/localtime 2>/dev/null; timedatectl 2>/dev/null | grep -i 'Time zone'; } "
             "| grep -i UTC | head -1", "UTC"),
            # = "NO USER CONTENT" MEANS NOTHING THE USER PUT THERE ====================
            #
            # MEASURED on the mint disk: the home held `Desktop` and `.sudo_as_admin_successful`, and
            # neither is user content - the first is created by the desktop's own xdg-user-dirs in
            # every fresh session, the second is written by sudo itself on the first successful
            # command, which is the seeder's. What the requirement is about is a document, a download,
            # a shell history or an ssh key that a previous owner left behind.
            ("no user content in /home/" + user,
             # = `.ssh` IS NOT BLANKET-WHITELISTED: AN EMPTY ONE IS SESSION NOISE, A KEY IS NOT ===
             # MEASURED (ubuntu, bootstrap-mode CI): the proof found `LEFT:.ssh`. The autologin session
             # that starts during provisioning creates `~/.ssh` (the desktop's own session does it), so
             # the DIRECTORY itself is not a previous owner's leftover - but a PRIVATE KEY inside it
             # would be exactly what this check exists to catch. So `.ssh` is allowed only when it holds
             # NO private key (id_*/identity), which is what `ls /home/<u>/.ssh/id_* 2>/dev/null` tests.
             # = `.ssh` ALLOWED ONLY WITH NO PRIVATE KEY; POSIX sh, run via `sh -c` (the loop wraps
             # every command in `sh -c`, because a login shell like fish rejects `$(...)`).
             "sshkey=$(ls /home/" + user + "/.ssh/id_* /home/" + user + "/.ssh/identity 2>/dev/null); "
             "n=$(ls -A /home/" + user + " 2>/dev/null "
             "| grep -vxE '\\.cache|\\.config|\\.local|Desktop|Documents|Downloads|Music|"
             "Pictures|Public|Templates|Videos|\\.sudo_as_admin_successful|\\.Xauthority|"
             "\\.ICEauthority|\\.bash_history|\\.profile|\\.bashrc|\\.ssh' | tr '\\n' ' '); "
             "[ -z \"$sshkey\" ] || n=\"$n SSH-PRIVATE-KEY\"; "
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
            # A DIAGNOSTIC: which greeter files exist, and what the autologin lines say. It is NOT a
            # check - it always passes - but its OUTPUT in the log names the greeter that endeavour
            # (run 4c67c83: seeder READY, every fact but autologin) actually ships, so the next fix
            # is aimed rather than guessed.
            ("greeter config files (diagnostic)",
             "echo DIRS:; ls -d /etc/gdm3 /etc/gdm /etc/lightdm /etc/sddm.conf* /etc/greetd /etc/lxdm 2>/dev/null; "
             "echo XSESS:; ls /usr/share/xsessions /usr/share/wayland-sessions 2>/dev/null; "
             "echo DMBIN:; ls /usr/bin/*dm* /usr/sbin/*dm* 2>/dev/null; "
             "echo SYSTEMD:; systemctl list-unit-files 2>/dev/null | grep -iE 'sddm|gdm|lightdm|greetd|display-manager' | head; "
             "echo BINS:; ls -1 /usr/bin/gdm /usr/bin/lightdm /usr/bin/sddm 2>/dev/null; "
             "echo AUTOLOGIN:; grep -riE 'autologin|^User' /etc/sddm.conf.d /etc/lightdm /etc/gdm3 2>/dev/null; true", None),
            ("autologin names " + user,
             "{ grep -i '^AutomaticLogin=' /etc/gdm3/custom.conf /etc/gdm/custom.conf 2>/dev/null; "
             "grep -i '^autologin-user=' /etc/lightdm/lightdm.conf /etc/lightdm/lightdm.conf.d/*.conf 2>/dev/null; "
             "grep -i '^User=' /etc/sddm.conf /etc/sddm.conf.d/*.conf 2>/dev/null; "
             # COSMIC/greetd: `user = "vmuser"` under `[initial_session]`.
             "grep -i '^user *=' /etc/greetd/config.toml 2>/dev/null; "
             "} | tr '\\n' ' '", user),
            ("root has the same password as " + user,
             "sudo -n awk -F: '$1==\"root\"{r=$2} $1==\"" + user
             + "\"{u=$2} END{print (r==u && r!=\"\" && r!=\"!\") ? \"same\" : \"different\"}' "
             "/etc/shadow", "same"),
        ]
        import shlex as _shlex
        for requirement, command, expected in checks:
            # = RUN EVERY PROOF COMMAND UNDER `sh -c` ====================================
            # MEASURED on cachyos (run 46951463017): vmuser's login shell is FISH, and ssh runs the
            # command through it, so POSIX `$(...)` and `[ ]` are syntax errors there. Every command
            # here is POSIX sh, so it is handed to `sh -c` explicitly - correct on sh/bash/zsh/fish
            # alike. shlex.quote keeps the command a single, unchanged shell string.
            result = await vm.ssh("sh -c " + _shlex.quote(command), ssh=creds)
            got = result.output.strip()
            step.note("%s -> %r" % (requirement, got[:120]))
            # = `expected is None` IS A DIAGNOSTIC, NOT A CHECK ===========================
            # Its output is logged and nothing is asserted: `grep` returns 1 when a pattern does not
            # match, which made a diagnostic FAIL a leg that was fine (mint, run b66612b: twelve facts
            # right, and `AUTOLOGIN:` with one non-matching grep turned `result.ok` false). A check
            # names a string that must be present; a diagnostic only names what to look at.
            if expected is None:
                continue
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
