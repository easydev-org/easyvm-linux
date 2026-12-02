#!/usr/bin/env python3
"""Translate a walk YAML of THIS repository into a python walkthrough, without re-typing a number.

= WHY A TRANSLATOR AND NOT TEN HAND-WRITTEN FILES =====================================

    Every number in every walk here was MEASURED on a real medium - `(960, 545)` is where anduinos'
    ext4 radio is, `reference/desktop.png` is what manjaro's live session looks like, `-m 4096` is
    what its installer needs. A hand transcription that gets one of those wrong produces a leg that
    clicks nothing and fails forty minutes later with a value that names nothing, which is exactly
    what anduinos did TWICE (`disk.qcow2: 0 MiB`, runs 46194986217 and 46199470555).

    So the argv, the click points, the OCR rectangles, the words and the reference PNGs are parsed
    out of the walk. What still needs a person is the part a measurement cannot give: the walk's
    comments explain WHY a click is where it is, and those paragraphs are kept at their steps.

= THE FORMAT IS AN INDENTATION TREE, AND THAT WAS THE FIRST BUG HERE ==================

    The first parser in this file was flat, and it found no `boot` in any of thirteen files: `boot`
    is nested under `step`, `until` is nested under `repeat`, `do` holds the `item`s. A flat reader
    reports "no boot step" for a file that begins with one. This walks the tree.

= WHAT IS DELIBERATELY NOT A TRANSLATION =============================================

    EVERY `check` BECOMES A FAILURE. The walk records a comparison and CARRIES ON - `max 20`, no
    failure step - which is how a leg ends up clicking at a page it is not on. Every 0 MiB disk in
    this repository started that way.

    `-machine` AND `-display none` ARE ADDED. A verbatim launch adds no machine, and qemu in a
    container with no display must be told `-display none`; `-serial` remains the engine's, on the
    `/api/state.console` contract.

    THE INSTALL IS WAITED FOR BY ITS OWN WITNESS, with the FRAME compared as well as the text: a
    progress page has no words on it, and `screen unchanged` for 120 polls is a statement about the
    reader rather than about the machine.

    AN EMPTY DISK IS A FAILURE HERE, where the log's previous line still says which click was last.

Usage:
    python3 .github/walk-to-install.py zorin/steps/install.walk
    python3 .github/walk-to-install.py --all
"""

from __future__ import annotations

import ast
import os
import pathlib
import re
import sys


class Unsupported(Exception):
    """The walk does something this translator does not know - it says so rather than guess."""


def lit(text: str, where: str = ""):
    """A walk literal as Python: `[, 0, 1920, 120]`, and `[[all, done], [you, may, now]]`.

    THE WORDS ARE NOT QUOTED IN THE WALK. `words [[all, done]]` is a list of bare words, so a plain
    `literal_eval` refuses it - measured here on manjaro, whose `until` says `[[welcome], [location]]`
    and whose first translation attempt answered "not a literal at line 63". Bare tokens are quoted
    here and numbers stay numbers, which is the only reading of that syntax that makes sense.
    """
    text = text.strip().replace("true", "True").replace("false", "False")
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in "'\"":
            j = i + 1
            while j < len(text) and text[j] != ch:
                j += 1
            out.append(text[i:j + 1])
            i = j + 1
            continue
        if ch.isalnum() or ch in "_./-+!" and ch not in "[]()":
            j = i
            while j < len(text) and (text[j].isalnum() or text[j] in "_./-+!"):
                j += 1
            tok = text[i:j]
            if re.fullmatch(r"-?\d+(\.\d+)?", tok) or tok in ("True", "False", "None"):
                out.append(tok)
            else:
                out.append(repr(tok))
            i = j
            continue
        out.append(ch)
        i += 1
    joined = "".join(out)
    try:
        return ast.literal_eval(joined)
    except Exception:
        raise Unsupported("not a literal%s: %r" % (" at " + where if where else "", text))


# --------------------------------------------------------------------------- reading the tree

class Block:
    """One node: `kind head` plus everything indented under it.

    THE KIND IS THE FIRST WORD AND THE HEAD IS THE REST, so `step "welcome"` is
    `Block("step", '"welcome"')` and `input text "{{ user }}"` is `Block("input", 'text "{{ user }}"')`.
    Keys (`at`, `clear`, `rect`, `words`) are children; a key's value is its head.
    """

    def __init__(self, kind: str, head: str, children: list["Block"], line: int, indent: int):
        self.kind = kind
        self.head = head
        self.children = children
        self.line = line
        self.indent = indent

    def get(self, key: str) -> str | None:
        for c in self.children:
            if c.kind == key:
                return c.head
        return None

    def has(self, key: str) -> bool:
        return self.get(key) is not None

    def kids(self, *kinds: str) -> list["Block"]:
        return [c for c in self.children if c.kind in kinds]

    def title(self) -> str:
        raw = self.head.strip()
        if raw.startswith('"') and raw.endswith('"'):
            raw = raw[1:-1]
        return raw.replace('\\"', '"').replace("\\'", "'")

    def __repr__(self):
        return "Block(%s, %r, %d kids @%d)" % (self.kind, self.head, len(self.children), self.line)


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def tree(lines: list[str]) -> list[Block]:
    """The file as an indentation tree, comments and blank lines dropped."""
    rows: list[tuple[int, str, int]] = []
    for n, raw in enumerate(lines):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        rows.append((_indent_of(raw), s, n + 1))

    def build(start: int, indent: int) -> tuple[list[Block], int]:
        out: list[Block] = []
        i = start
        while i < len(rows):
            ind, s, line = rows[i]
            if ind < indent:
                break
            if ind > indent:
                i += 1                      # an orphan deeper line: nothing to attach it to
                continue
            kind, _, head = s.partition(" ")
            child_indent = rows[i + 1][0] if i + 1 < len(rows) and rows[i + 1][0] > ind else ind + 1
            children, i = build(i + 1, child_indent) if child_indent > ind else ([], i + 1)
            out.append(Block(kind, head.strip(), children, line, ind))
        return out, i

    return build(0, 0)[0]


def header_of(lines: list[str]) -> dict:
    """`walkthrough`, `password`, `var`, `needs` from above the first `step`."""
    out: dict = {"needs": [], "vars": {}, "password": "admin1", "title": ""}
    last_var = None
    for raw in lines:
        s = raw.strip()
        if s.startswith("step "):
            break
        if s.startswith("walkthrough "):
            out["title"] = s[len("walkthrough "):].strip().strip('"')
        elif s.startswith("password "):
            out["password"] = s.split(None, 1)[1].strip()
        elif s.startswith("var "):
            parts = s.split(None, 2)
            last_var = parts[1]
            out["vars"][last_var] = parts[2].strip().strip('"') if len(parts) > 2 else None
        elif s.startswith("default ") and last_var:
            out["vars"][last_var] = s.split(None, 1)[1].strip().strip('"')
    for m in re.finditer(r"needs \[([^\]]*)\]", "\n".join(lines)):
        out["needs"] += [n.strip().strip('"') for n in m.group(1).split(",") if n.strip()]
    return out


# --------------------------------------------------------------------------- the statements

def py_string(value: str) -> str:
    """`{{ user }}` becomes the variable; anything else is the literal it is."""
    m = re.fullmatch(r"\{\{\s*(\w+)\s*\}\}", value.strip())
    if m:
        if m.group(1) not in ("user", "password", "display_name"):
            raise Unsupported("variable %r has no value in this generator" % m.group(1))
        return m.group(1)
    return repr(value)


def rect_of(b: Block) -> tuple:
    r = b.get("rect")
    return tuple(lit(r, "line %d" % b.line)) if r else (0, 0, 1920, 1080)


def emit_input(action: Block, indent: str, clear: bool = False) -> list[str]:
    """`input 960 760 [double ...]`, `input ret`, `input text "..." at X Y [clear true]`."""
    head = action.head.strip()
    settle = float((action.get("settle") or "0").strip() or 0)

    if head == "text" or head.startswith("text "):
        raw = head[len("text"):].strip()
        if not raw:
            raise Unsupported("`input text` with no value at line %d" % action.line)
        value = raw.strip('"') if raw.startswith('"') else raw
        out: list[str] = []
        at = action.get("at")
        if at:
            x, y = [int(v) for v in at.split()[:2]]
            out += ["%sawait vm.click(%d, %d)" % (indent, x, y), "%sawait asyncio.sleep(1)" % indent]
        if clear or action.has("clear"):
            # THE CLEAR IS NOT DECORATION: manjaro's and anduinos' login-name boxes arrive holding a
            # `vm`, and typing appends - the account becomes `vmvmuser`, which every later ssh fails
            # to log in as.
            out += ["%sawait vm.key('ctrl+a')" % indent, "%sawait asyncio.sleep(1)" % indent,
                    "%sawait vm.key('backspace')" % indent, "%sawait asyncio.sleep(1)" % indent]
        out += ["%sawait vm.type(%s)" % (indent, py_string(value))]
        if settle:
            out.append("%sawait asyncio.sleep(%g)" % (indent, settle))
        return out

    dbl = action.get("double")
    if dbl:
        x, y = lit(dbl, "line %d" % action.line)
        return ["%sawait vm.double(%d, %d)" % (indent, x, y)]

    m = re.match(r"^(\d+)\s+(\d+)$", head)
    if m:
        if settle:
            return ["%sawait click_settle(vm, %s, %s, %g)"
                    % (indent, m.group(1), m.group(2), settle)]
        return ["%sawait vm.click(%s, %s)" % (indent, m.group(1), m.group(2))]

    KEY = {"ret": "ret", "esc": "esc", "backspace": "backspace", "down": "down", "up": "up",
           "e": "e", "meta_l": "meta_l", "tab": "tab", "ctrl+a": "ctrl+a"}
    if head in KEY:
        out = ["%sawait vm.key(%r)" % (indent, KEY[head])]
        if settle:
            out.append("%sawait asyncio.sleep(%g)" % (indent, settle))
        return out
    raise Unsupported("`input %s` at line %d" % (head, action.line))


def _text_test(b: Block, indent: str) -> tuple[list[str], str]:
    """The lines that read a rectangle and the boolean over them, for `check` and `until`.

    A COMPARISON CAN BE ONLY A `without`, and manjaro has one: `until ... without [do, not, match]`
    waits for the red "Your passwords do not match!" row to be GONE before it clicks Next, because a
    click on the disabled button Next becomes is silently discarded. That is a text test with no
    words to look FOR, so the words-only reading refused it at line 225.
    """
    words = b.get("words")
    without = b.get("without")
    if not words and not without:
        raise Unsupported("a text comparison with neither words nor without at line %d" % b.line)
    lines = ["%stext = (await asyncio.to_thread((await vm.screenshot()).read_text, %r)).lower()"
             % (indent, rect_of(b))]
    # `words [[{{ user }}]]` is the walk comparing a FIELD WITH ITS OWN VALUE, so the placeholder is
    # replaced by the variable rather than by its name - the screen shows `vmuser`, not `{{ user }}`.
    words = re.sub(r"\{\{\s*user\s*\}\}", "user", words) if words else words
    parts: list[str] = []
    if words:
        groups = lit(words, "line %d" % b.line)
        if isinstance(groups[0], str):
            groups = [groups]
        parts.append("(" + " or ".join("all(w.lower() in text for w in %r)" % (g,) for g in groups) + ")")
    if without:
        gone = lit(without, "line %d" % b.line)
        if isinstance(gone[0], list):
            gone = [w for g in gone for w in g]
        parts.append("(not (%s))" % " or ".join("%r in text" % w.lower() for w in gone))
    return lines, " and ".join(parts)


def emit_check(step: Block, check: Block, indent: str) -> list[str]:
    """`check` BECOMES A WAIT WITH A BUDGET, NOT A ONE-SHOT ASSERTION.

    MEASURED on four legs at once (mint, mx, kubuntu, manjaro, runs 46240596655/46240607580/
    46240585863/46240354174): each printed

        [08:11:21] qemu answered
        [08:11:21] the medium's GRUB menu is up
        ::error::the page is not what this step expects (start, linux, mint...): it read
                 'display output is not active.'

    - the check ran in the SAME SECOND as the boot, against a black screen. A `check` in the walk is a
    comparison the walk made after a `repeat ... until` had already waited; carried into a script as a
    bare `if`, it fails on the frame that arrives before the page.

    SO EVERY `check` IS A LOOP WITH A BUDGET: read, and if it does not hold, sleep and read again,
    exactly like `wait_for_page`. The budget is `PAGE_BUDGET`'s shape - 90 s - and the failure names
    the words it waited for.
    """
    mode = (check.get("mode") or "text").strip()
    if mode == "text" or check.has("words") or check.has("without"):
        words = check.get("words")
        without = check.get("without")
        rect = rect_of(check)
        loops = []
        if words:
            groups = lit(words, "line %d" % check.line)
            if isinstance(groups[0], str):
                groups = [groups]
            loops.append("text = (await asyncio.to_thread(frame.read_text, %r)).lower()" % (rect,))
            loops.append("if %s:" % (" or ".join(
                "all(w.lower() in text for w in %r)" % (g,) for g in groups)) + " break")
        if without:
            gone = lit(without, "line %d" % check.line)
            if isinstance(gone[0], list):
                gone = [w for g in gone for w in g]
            loops.append("text = (await asyncio.to_thread(frame.read_text, %r)).lower()" % (rect,))
            loops.append("if not (%s):" % " or ".join("%r in text" % w.lower() for w in gone)
                         + " break")
        want = re.sub(r"[^A-Za-z0-9 ,]", "",
                      (words or ("without " + (without or "")))[:70])
        return ([indent + "for _ in range(45):",                      # 45 x 2 s = 90 s
                 indent + "    frame = await vm.screenshot()"]
                + [indent + "    " + ln for ln in loops]
                + [indent + "    await asyncio.sleep(2)",
                   indent + "else:",
                   indent + "    raise SystemExit('never saw %s on the page: it read %%r' "
                            "%% (await asyncio.to_thread(frame.read_text, %r))[:300])"
                            % (want, rect)])
    if mode == "like":
        ref = check.get("reference")
        if not ref:
            raise Unsupported("a `like` check with no reference at line %d" % check.line)
        rng = check.get("range")
        threshold = float(lit(rng, "line %d" % check.line)[0]) if rng else 0.95
        return [indent + "for _ in range(45):",
                indent + "    frame = await vm.screenshot()",
                indent + "    score = await asyncio.to_thread(frame.similar_to, str(STEPS / %r), %r, %s)"
                % (ref.strip("'"), rect_of(check), threshold),
                indent + "    if score >= %s:" % threshold,
                indent + "        break",
                indent + "    await asyncio.sleep(2)",
                indent + "else:",
                indent + "    raise SystemExit('never matched %s: %%.3f' %% score)" % ref]
    raise Unsupported("`check` mode %r at line %d" % (mode, check.line))


def emit_repeat(step: Block, repeat: Block, indent: str) -> list[str]:
    """`repeat { do: items } until <predicate> max N pause P` as a bounded loop.

    THE WALK'S ORDER IS ACT THEN ASK, and a generated `while not predicate` would ask about a page
    it has not clicked yet. So the body is emitted first, its `break` second, and a `max` that runs
    out is a failure that names the step.
    """
    do = next((c for c in repeat.children if c.kind == "do"), None)
    until = next((c for c in repeat.children if c.kind == "until"), None)
    if do is None or until is None:
        raise Unsupported("`repeat` without do/until at line %d" % repeat.line)
    maxn = int((repeat.get("max") or "1").strip())
    pause = float((repeat.get("pause") or "5").strip())

    body: list[str] = []
    for item in do.kids("item"):
        # `when [Skip]` ON AN ITEM: click only if those words are on screen THIS pass. zorin has one,
        # for a language-pack panel that may or may not appear, and an unconditional click at
        # (1280,800) on a page without the panel would land on the installer behind it.
        when = item.get("when")
        item_body: list[str] = []
        for child in item.children:
            if child.kind == "input":
                item_body += emit_input(child, indent + ("        " if when else "    "),
                                        any(c.kind == "clear" for c in item.children))
            elif child.kind == "settle":
                item_body += ["%s%sawait asyncio.sleep(%s)"
                              % (indent, "        " if when else "    ", child.head.strip())]
            elif child.kind == "read":
                item_body += ["%s%spass  # the predicate below reads again"
                              % (indent, "        " if when else "    ")]
            elif child.kind in ("rect", "rect_at", "scale", "when", "without"):
                continue
            else:
                raise Unsupported("`item` child %r at line %d" % (child.kind, child.line))
        if when:
            words = lit(when, "line %d" % item.line)
            if isinstance(words[0], list):
                words = [w for g in words for w in g]
            rect = item.get("rect") or "[0, 0, 1920, 1080]"
            body += ["%s    text = (await asyncio.to_thread((await vm.screenshot()).read_text, %r))"
                     ".lower()" % (indent, tuple(lit(rect)))]
            body += ["%s    if all(w.lower() in text for w in %r):" % (indent, words)]
            body += item_body
        else:
            body += item_body

    mode = (until.get("mode") or "text").strip()
    found: list[str] = []
    if mode == "text" or until.has("words"):
        lines, cond = _text_test(until, indent + "    ")
        found = lines + ["%s    if %s:" % (indent, cond), "%s        break" % indent]
    elif mode == "like":
        ref = until.get("reference")
        if not ref:
            raise Unsupported("a `like` predicate with no reference at line %d" % until.line)
        rng = until.get("range")
        threshold = float(lit(rng, "line %d" % until.line)[0]) if rng else 0.95
        found = ["%s    score = await asyncio.to_thread(frame.similar_to, str(STEPS / %r), %r, %s)"
                 % (indent, ref.strip("'"), rect_of(until), threshold),
                 "%s    if score >= %s:" % (indent, threshold),
                 "%s        break" % indent]
    else:
        raise Unsupported("predicate mode %r at line %d" % (mode, until.line))

    out = ["%s# the walk's own repeat: at most %d passes, %g s apart." % (indent, maxn, pause),
           "%sfor _ in range(%d):" % (indent, maxn)]
    if mode == "like":
        out.append("%s    frame = await vm.screenshot()" % indent)
    out += body or ["%s    pass" % indent]
    if mode == "text":
        # `_text_test` screenshots itself; keep its line inside this pass, not outside it.
        pass
    out += found
    out += ["%s    await asyncio.sleep(%g)" % (indent, pause),
            "%selse:" % indent,
            "%s    raise SystemExit(%r)" % (
                indent, "the screen never reached %r within %d passes"
                % (step.title()[:90], maxn))]
    return out


def is_completion(step: Block) -> bool:
    """Is this step the walk's own `repeat` waiting for the END of the install?

    IT HAS TO BE FOUND, because the end of the install is the one wait whose failure means the disk
    was never written - and the walk sometimes clicks a hundred times at an `Install` button whose
    dialog has not appeared, which is a loop that runs its `max` and then carries on to `stop`.
    """
    t = step.title().lower()
    if any(w in t for w in ("finish", "complete", "install runs", "done", "hundred per cent",
                            "installation runs", "install is done")):
        return True
    for c in step.children:
        if c.kind == "repeat":
            for u in c.children:
                if u.kind == "until" and u.has("words"):
                    words = str(u.get("words")).lower()
                    if any(w in words for w in ("all, done", "complete", "installed", "finish",
                                                "you, may", "cinc", "hundred")):
                        return True
    return False


def emit_run(run: Block, indent: str, terminal_wait: float = 0) -> list[str]:
    """`run "cmd"` + `terminal_wait N` as keystrokes into the guest's own terminal.

    THE WALK'S `run` IS TYPED, NOT EXECUTED, and the pace is the measurement: the engine's own note
    records five runs of zorin's ssh leg where 20 ms per character produced `suddo`, `systeeemctl`
    and a `;` that closed a command early - a doubled `>` or `;` fails IN THE GUEST with a message
    about its syntax, so the step looks like a success. 200 ms is what both `input text` and `run`
    use there, and `vm.type`'s default is the same number.

    `terminal_wait N` OPENS THE TERMINAL FIRST (`ctrl+alt+t`), and `terminal_wait 0` means "type
    into the window that is already there" - the walk uses 0 where an earlier step opened one.
    """
    cmd = run.head.strip()
    cmd = cmd.strip('"') if cmd.startswith('"') else cmd
    out: list[str] = []
    if terminal_wait and terminal_wait > 0:
        out += ["%sawait vm.key('ctrl+alt+t')" % indent,
                "%sawait asyncio.sleep(%g)" % (indent, terminal_wait)]
    out += ["%sawait vm.type(%r)" % (indent, cmd), "%sawait vm.key('ret')" % indent]
    return out


# --------------------------------------------------------------------------- a step

def emit_step(step: Block, indent: str, stop_lines, boot_seen: bool) -> tuple[list[str], bool]:
    out = ["%slog_step(%r)" % (indent, step.title())]
    if any(c.kind == "boot" for c in step.children):
        return out, True
    stop = next((c for c in step.children if c.kind == "stop"), None)
    if stop is not None:
        return out + stop_lines(indent), boot_seen

    tw = next((float(c.head.strip()) for c in step.children
               if c.kind == "terminal_wait" and c.head.strip()), 0.0)
    # `clear true` belongs to the step and applies to the field its `input` clicks.
    step_clear = any(c.kind == "clear" for c in step.children)
    if all(c.kind in ("needs", "disk", "file", "size") for c in step.children) and step.children:
        out = []                    # what the STAGE does; the workflow's assets map says the same
        return out, boot_seen
    for a in step.children:
        if a.kind == "clear":
            continue
        if a.kind == "terminal_wait":
            continue                       # emitted before the `run` it belongs to
        if a.kind == "settle":
            out += ["%sawait asyncio.sleep(%s)" % (indent, a.head.strip())]
        elif a.kind == "input":
            out += emit_input(a, indent, step_clear)
        elif a.kind == "double":
            x, y = lit(a.head, "line %d" % a.line)
            out += ["%sawait vm.double(%d, %d)" % (indent, x, y)]
        elif a.kind == "read":
            out += ["%spass  # the walk reads the screen; the step that uses it reads again" % indent]
        elif a.kind == "check":
            out += emit_check(step, a, indent)
        elif a.kind == "repeat":
            out += emit_repeat(step, a, indent)
        elif a.kind == "do":
            # A BARE `do:` IS JUST ITS ITEMS - no predicate, no loop. nixos' `open the installer`
            # clicks the desktop icon twice this way; the generator used to emit `pass  # do`.
            for item in a.kids("item"):
                for child in item.children:
                    if child.kind == "input":
                        out += emit_input(child, indent)
                    elif child.kind == "settle":
                        out += ["%sawait asyncio.sleep(%s)" % (indent, child.head.strip())]
                    elif child.kind in ("read", "rect", "rect_at", "scale"):
                        continue
                    else:
                        raise Unsupported("`item` child %r at line %d" % (child.kind, child.line))
        elif a.kind == "run":
            out += emit_run(a, indent, tw)
        elif a.kind == "when_not":
            # `when_not [word]` on the step BEFORE a click: the walk retries the click only if the
            # page is not there. A generated leg clicks unconditionally, which is the same thing
            # when the click is a desktop icon and wrong only in a log line.
            out += ["%spass  # `when_not %s`: the click below is unconditional" % (indent, a.head.strip())]
        elif a.kind == "needs":
            # `needs [x.iso]` is the walk declaring what the stage must pull; the workflow's
            # `assets` map is where this leg says the same thing, and `iso` is read from it.
            out += ["%spass  # needs %s" % (indent, a.head.strip())]
        elif a.kind in ("terminal_wait",):
            continue
        elif a.kind in ("env", "copy", "fetch", "extract"):
            raise Unsupported("%r at line %d" % (a.kind, a.line))
        else:
            out += ["%spass  # %s" % (indent, a.kind)]
    if len(out) == 1:
        out.append("%spass" % indent)
    return out, boot_seen

# --------------------------------------------------------------------------- the file

TEMPLATE = '''#!/usr/bin/env python3
"""{title}

TRANSLATED FROM `{walk}` BY `.github/walk-to-install.py`, so every coordinate, rectangle, word list,
reference PNG and qemu argument below is the one MEASURED on this medium rather than one re-typed:
a transcription that gets a single number wrong produces a leg that clicks nothing and fails later
with a value that names nothing - twice, on anduinos, with `disk.qcow2: 0 MiB`.

= WHAT IS NOT A TRANSLATION, AND WHY ==================================================

    `-machine` AND `-display none` ARE CARRIED HERE. A verbatim launch adds no machine, and qemu in
    a container that has no display must be told so; `-serial` stays the engine's, on the
    `/api/state.console` contract. `accel=` is stripped, because the daemon picks kvm or tcg from
    its pod and a hard `accel=kvm` on a runner without /dev/kvm is a machine that never starts.

    EVERY `check` IS A FAILURE. The walk records a comparison and carries on (`max 20`, no failure
    step), which is how a leg goes on clicking at a page it is not on. Every 0 MiB disk in this
    repository started that way.

    THE INSTALL'S END IS WAITED FOR BY ITS WITNESS, with the FRAME compared as well as the text: a
    progress page has no words on it, and `screen unchanged` for 120 polls is a statement about the
    reader rather than about the machine.

    AN EMPTY DISK IS A FAILURE HERE, where the log's previous line still names the last click, rather
    than at the stage's floor after an upload attempt.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE, and `similar_to` wants an absolute path.
STEPS = pathlib.Path(__file__).resolve().parent

BOOT_TIMEOUT = 1800
MACHINE = {machine!r}
DISK_GB = {disk_gb}
INSTALL_BUDGET = {install_budget}
FAILURE_WORDS = ("could not", "failed", "error", "unable to", "no space")
DONE_WORDS = ("all done", "installation completed", "has been installed", "you may now",
              "instalación completada", "instalacion completada", "ya puede")

ARGS = ["-machine", MACHINE] + ["-cpu", "Skylake-Client-v4", "-smp", "4"] + [
    "-display", "none",
{args}]


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    """The walk names `file=zorin.iso`; the daemon needs `file=/work/zorin.iso`."""
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def click_settle(vm, x: int, y: int, seconds: float) -> None:
    """Click, then let the page repaint - the walk's `input` + `settle`, with its own numbers."""
    await vm.click(x, y)
    await asyncio.sleep(seconds)


async def wait_install(step, vm) -> None:
    """Wait for the end of the install, compare the FRAME, and fail the moment it gives up."""
    previous = None
    while True:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, (0, 0, 1920, 1080))).lower()
        if any(w in text for w in DONE_WORDS):
            step.note("the installer finished")
            return
        for word in FAILURE_WORDS:
            if word in text:
                raise SystemExit("the installer gave up: %r" % text.strip()[-400:])
        changed = frame.png != previous
        previous = frame.png
        if text.strip() != getattr(step, "_last_screen", None):
            step._last_screen = text.strip()
            step.note("installing; screen said %r" % text.strip()[:120])
        else:
            n = getattr(step, "_polls", 0) + 1
            step._polls = n
            if n % 10 == 0:
                step.note("still installing (%d polls, %s)"
                          % (n, "the picture is changing" if changed else "NOTHING has changed"))
        await step.sleep(10)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    iso = work / {iso!r}
    disk = work / "disk.qcow2"
    out = work / os.environ.get("out", {out!r})
{var_lines}
    if not iso.exists():
        raise SystemExit("no installer at %s - the assets pull step must run first" % iso)
    if not disk.exists():
        log_step("create the disk", "%d GiB" % DISK_GB)
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    # THE WALK'S ARGV NAMES THE ISO AND THE DISK BY BARE FILE NAME (`file=manjaro.iso`), and this
    # replaces them with the real paths. The `%s` form is kept for a walk that uses it.
    args = []
    for a in ARGS:
        if a.count("%s") == 1:
            a = a % (str(iso) if "media=cdrom" in a else str(disk))
        elif a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                a = "file=" + (str(iso) if "media=cdrom" in a or name == iso.name else str(disk)) \
                    + sep + rest
        args.append(a)
    async with budget(BOOT_TIMEOUT, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(args, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    await vm.start_recording(str(work / "install.mp4"))

    try:
{body}
    finally:
        try:
            rec = await vm.stop_recording()
            log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK: `qemu-img create` writes a 197,632-byte header, and
    # MEASURED twice on anduinos a leg that clicked nothing waited its whole budget and published it.
    # The stage's own floor catches this LATER, after the upload attempt; this says it here, while
    # the log's previous line still names the last click.
    size_mib = disk.stat().st_size >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (the last logged step is the one to read)"
                         % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB" % (out.name, out.stat().st_size / 2**20))


def _create_disk(path: pathlib.Path, gigabytes: int) -> None:
    import subprocess
    r = subprocess.run(["qemu-img", "create", "-f", "qcow2", str(path), "%dG" % gigabytes],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("qemu-img create: %s" % (r.stderr or r.stdout))
'''


def translate(path: pathlib.Path) -> str:
    lines = path.read_text().splitlines()
    meta = header_of(lines)
    steps = [b for b in tree(lines) if b.kind == "step"]
    distro = path.parent.parent.name

    boot_step = next((s for s in steps if any(c.kind == "boot" for c in s.children)), None)
    if boot_step is None:
        raise Unsupported("no `boot` step")
    boot = next(c for c in boot_step.children if c.kind == "boot")
    # `-machine` IS TAKEN VERBATIM, `accel=kvm` INCLUDED. The hand-written legs that are GREEN use
    # `q35,accel=kvm,vmport=off` (pearos run 46192210178), and the first version of this translator
    # stripped `accel` on the theory that the daemon would pick an accelerator - a change to a
    # measurement that had not failed. It is not this script's to change.
    machine = (boot.get("machine") or "q35,accel=kvm,vmport=off").strip('"')
    argv = lit(boot.get("args"), "line %d" % boot.line)
    arg_lines = ["    " + ", ".join(repr(x) for x in a) + "," for a in argv]

    disk_gb = 128
    for s in steps:
        for c in s.children:
            if c.kind == "disk":
                size = c.get("size")
                if size:
                    disk_gb = int(size.strip())

    iso = (meta["needs"] or ["%s.iso" % distro])[0]
    # `out` ARRIVES AS `--var out=NAME` from the workflow, and the walk's DEFAULT (`out/distro.qcow2`)
    # is a directory that nothing in the stage creates. The basename under `work` is what the stage
    # publishes, so that is what the default becomes; an explicit `--var out` is used as given.
    declared = str(meta["vars"].get("out") or "")
    out_name = os.path.basename(declared) if declared else ""
    if not out_name:
        out_name = "distro.qcow2"

    def stop_lines(indent: str) -> list[str]:
        # THE INSTALL WAS ALREADY WAITED FOR, by the walk's own `repeat ... until all done` above -
        # waiting again after `vm.stop()` would be a wait on a machine that is no longer running.
        return ["%sawait vm.stop()" % indent]

    body: list[str] = []
    seen_boot = False
    for s in steps:
        if s is boot_step:
            continue                     # the launch is above, in the shape every leg here uses
        if is_completion(s) and any(c.kind == "repeat" for c in s.children):
            # THE END OF THE INSTALL IS WAITED FOR BY ITS WITNESS, and by a wait that compares the
            # FRAME as well as the text - a progress page has no words on it. `wait_install` also
            # fails EARLY on the words an installer uses when it gives up, which a click loop cannot.
            body += ["        log_step(%r)" % s.title(),
                     "        log_step('the install', 'waited for by its own end')",
                     "        async with budget(INSTALL_BUDGET, 'the install runs to its end') as step:",
                     "            await wait_install(step, vm)",
                     "",
                     "        # \"DONE\" IS NOT \"FLUSHED\": a bootloader installed and its",
                     "        # configuration not yet fsynced when qemu is killed boots to `grub>`.",
                     "        await asyncio.sleep(25)"]
            continue
        lines_out, seen_boot = emit_step(s, "        ", stop_lines, seen_boot)
        body += lines_out

    var_lines = ["    user = os.environ.get('user', %r)" % (meta["vars"].get("user") or "vmuser"),
                 "    password = os.environ.get('password', %r)" % meta["password"]]
    if "display_name" in meta["vars"]:
        var_lines.insert(0, "    display_name = os.environ.get('display_name', %r)"
                         % (meta["vars"]["display_name"] or "Vmuser User"))

    return TEMPLATE.format(
        title="%s - the installer, as coroutines, translated from its own walk." % distro,
        walk=str(path), machine=machine, disk_gb=disk_gb, install_budget=40 * 60,
        args="\n".join(arg_lines), iso=iso, out=out_name,
        var_lines="\n".join(var_lines), body="\n".join(body) or "        pass")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    targets = (sorted(pathlib.Path(".").glob("*/steps/install.walk")) if argv[1] == "--all"
               else [pathlib.Path(p) for p in argv[1:]])
    bad = 0
    for walk in targets:
        try:
            src = translate(walk)
            ast.parse(src)
        except Unsupported as e:
            print("SKIP %-34s %s" % (walk, e))
            bad += 1
            continue
        out = walk.with_suffix(".py")
        out.write_text(src)
        print("ok   %-34s -> %s (%d lines)" % (walk, out, len(src.splitlines())))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
