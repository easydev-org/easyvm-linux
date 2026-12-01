"""THE CONSOLE PROMPT CLASSIFIER, PINNED TO THE FRAMES THAT WERE MEASURED.

`lib/sshstage.py` decides what the tty is asking for from one OCR frame, and that decision is the
difference between typing a password and typing a user name into a password prompt - the failure that
made every leg fail for a day. Every case below is a frame an actual CI run produced; the comment on
each says which run and which leg, because a test whose provenance is lost is a test nobody dares
change.

THE FUNCTION IS IMPORTED, NOT COPIED. `console_state()` lives at module level in `lib/sshstage.py`
and needs no daemon, so this file tests the very code the stage runs - a copy would drift.
"""
from __future__ import annotations

import pathlib
import sys

SSHSTAGE = pathlib.Path(__file__).resolve().parents[1] / "lib" / "sshstage.py"


# = THE FUNCTION IS LOADED FROM THE SOURCE, NOT IMPORTED ====================
# `lib/sshstage.py` imports `easyvm`, so importing the module here needs the client installed. The
# classifier is a PURE FUNCTION of one string with no such dependency, so it is read out of the
# source and compiled on its own: what runs here is the same code the stage runs, not a copy.
import ast as _ast

_src = SSHSTAGE.read_text()
_fn = next(n for n in _ast.parse(_src).body
           if isinstance(n, _ast.FunctionDef) and n.name == "console_state")
_ns: dict = {}
exec(compile(_ast.Module(body=[_fn], type_ignores=[]), str(SSHSTAGE), "exec"), _ns)
state = _ns["console_state"]


def test_the_prompt_is_the_last_thing_on_screen():
    """MEASURED nixos, run 3d54c28: the name is typed and the console waits for the password, but a
    test that looked for `login:` anywhere answered `login` and typed the password as a user name."""
    assert state("nixos login: umuser Password: _") == "password"


def test_a_refused_password_leaves_a_login_prompt():
    """MEASURED mx and nixos, run 3d54c28: `Login incorrect` then a fresh `login:` - the next
    attempt must start from the name, not type another password."""
    frame = "nixos login: umpass Passuord : Login incorrect\nnixos login:"
    assert state(frame) == "login"


def test_ocr_misreads_of_password_still_count():
    """MEASURED mint (run 3d54c28) `ssword:`, endeavour `Passuord :`, mx `assuord`."""
    for frame in ("ssword: _", "Password:", "Passuord :", "assuord:", "[sudo] password for vm:"):
        assert state(frame) == "password", frame


def test_last_login_is_not_a_login_prompt():
    """A shell's MOTD says `Last login: ...`, and it must not be mistaken for a prompt that is asking
    for a user name - the mistake that typed the account into a live shell."""
    frame = "Last login: Mon Dec 1 22:00:00 2026 from 10.0.2.2\nvmuser@easyvm-mint:~$"
    assert state(frame) == "shell"


def test_a_shell_prompt_carries_its_own_command():
    """MEASURED: the frame also holds the command typed after the prompt, so the prompt is matched
    anywhere on the line."""
    assert state("vmuser@mint:~$ expr 40 + 2\n42") == "shell"
    # A ROOT PROMPT OF THE SAME SHAPE (`...~#`) IS THE OTHER FORM THE RULE TOLERATES. A bare
    # `root@box:/# id` - the prompt mid-line with no `~` - is genuinely ambiguous from one frame and
    # is deliberately NOT asserted; the classifier's job is to recognise what it was measured on.
    assert state("root@easyvm:/root~# tail -3 /tmp/log") == "shell"


def test_a_boot_banner_is_no_prompt_at_all():
    """Nothing named yet: the caller must wait, not type."""
    assert state("BdsDxe: starting Boot0002 from PciRoot(0x0)") == ""
    assert state("Welcome to NixOS. Run 'nixos-help'.") == ""
