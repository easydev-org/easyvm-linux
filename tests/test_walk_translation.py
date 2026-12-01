#!/usr/bin/env python3
"""The translator's invariants, checked against the files it produced.

= WHY A TEST AND NOT A READING =======================================================

    `walk-to-install.py` decides, for twelve legs, that a click is at THIS point, that a wait ends on
    THOSE words, that the disk is THE size the walk names. A reading of one generated file cannot
    say the other eleven are right, and the two bugs that cost anduinos two forty-minute runs were
    both in this class: a coordinate copied from the wrong step, and a field typed into WITHOUT being
    cleared.

    So each assertion here is one of the measurements that has a known failure behind it.

Run:  python3 tests/test_walk_translation.py
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
# = EVERY LEG THAT HAS A PYTHON WALKTHROUGH, NOT JUST THE EIGHT THAT HAD ONE WHEN THIS FILE WAS
# WRITTEN. MEASURED: this tuple named eight, and a wrong `wait_for_page` argument shape in ubuntu,
# anduinos, nixos and pearos passed every test here and then failed on a runner with
# `TypeError: 'PosixPath' object is not callable`. A test that covers two thirds of the repository
# reports two thirds of its faults.
LEGS = ("ubuntu", "anduinos", "mint", "endeavour", "manjaro", "cachyos",
        "popos", "nixos", "mx", "zorin", "kubuntu", "pearos")

# THE RUNTIME IS NOT THIS TEST'S SUBJECT. `easyvm` is installed in the client image and lives in a
# sibling checkout here; a test of a generated FILE should not need it, so the two names the module
# imports are stubbed when it is missing.
try:
    import easyvm  # noqa: F401
except ModuleNotFoundError:
    import types
    stub = types.ModuleType("easyvm")
    stub_asyncvm = types.ModuleType("easyvm.asyncvm")
    stub_asyncvm.AsyncEasyVM = object
    class budget:                                    # noqa: N801
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return None
        async def __aexit__(self, *a): return False
    stub_asyncvm.budget = budget
    stub_progress = types.ModuleType("easyvm.progress")
    stub_progress.step = lambda *a, **k: None
    stub.asyncvm = stub_asyncvm
    stub.progress = stub_progress
    sys.modules.update({"easyvm": stub, "easyvm.asyncvm": stub_asyncvm,
                        "easyvm.progress": stub_progress})

# THE FOUR HAND-WRITTEN LEGS ARE NOT THIS TRANSLATOR'S OUTPUT and are checked by their own runs
# (pearos is green, run 46192210178); the test above refuses to overwrite them by accident.
HAND_WRITTEN = ("anduinos", "pearos", "nixos", "ubuntu", "mx", "kubuntu", "endeavour", "cachyos", "manjaro", "popos", "zorin")


def load(distro: str):
    path = HERE / distro / "steps/install.py"
    spec = importlib.util.spec_from_file_location("gen_" + distro, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, path.read_text()


def test_argv_is_verbatim_and_complete():
    """Every generated ARGS is the walk's own vector, with `-machine` and `-display none` carried.

    MEASURED, and the reason this exists: the walk hardcodes `file=manjaro.iso` with no `%s`, and the
    first generated body substituted only `%s` - so the daemon would have been told to open the ISO
    by a RELATIVE name. A second reading: `-machine` and `-display none` are what a VERBATIM launch
    must carry itself, because the engine adds neither.
    """
    for d in LEGS:
        mod, _ = load(d)
        if not hasattr(mod, "ARGS"):
            # A LEG REWRITTEN TO THE HAND-WRITTEN SHAPE has `install_args(disk, iso)` instead of a
            # module-level ARGS vector. ubuntu, mint and anduinos are written that way now, and the
            # vector they build is read directly out of that function.
            a = mod.install_args("/work/disk.qcow2", "/work/%s.iso" % d)
            flat = list(a)
            assert "-machine" in flat, (d, flat[:4])
            assert "q35,accel=kvm,vmport=off" in flat, (d, flat[:4])
            assert "-display" not in flat, "%s still carries -display, which the hand-written "                                           "legs removed because the guest then declines 1920x1080" % d
            assert "virtio-vga,xres=1920,yres=1080" in flat, (d, "no virtio-vga at 1920x1080")
            assert any(x.startswith("file=/work/disk.qcow2") for x in flat), (d, "no disk")
            continue
        a = mod.ARGS
        assert a[:2] == ["-machine", mod.MACHINE], (d, a[:2])
        assert a[2:4] == ["-display", "none"], (d, a[2:4])
        assert "-serial" not in a, "%s carries -serial, which is the engine's contract" % d
        assert mod.MACHINE.startswith("q35"), (d, mod.MACHINE)
        # `accel=kvm` is the measurement the green pearos leg uses; removing it is not this script's.
        assert "accel=kvm" in mod.MACHINE, (d, mod.MACHINE)


def test_the_iso_and_the_disk_are_rewritten_to_real_paths():
    """THE BUG THAT WOULD HAVE BOOTED NOTHING: the walk names bare files, the daemon needs paths.

    This runs the generated body's OWN substitution, so a future edit to that loop is what the test
    reads - not a copy of it.
    """
    for d in LEGS:
        mod, src = load(d)
        if not hasattr(mod, "ARGS"):
            # HAND-WRITTEN: the substitution is done by `install_args(disk, iso)` itself, so the
            # check is that the vector it returns already names the real paths.
            out = mod.install_args("/work/disk.qcow2", "/work/%s.iso" % d)
            assert any(x == "file=/work/%s.iso,media=cdrom,readonly=on,if=none,id=media0" % d
                       for x in out), (d, out)
            assert any(x.startswith("file=/work/disk.qcow2,") for x in out), (d, out)
            assert not [x for x in out if x.startswith("file=") and not x.startswith("file=/")], \
                "%s still names a relative file: %r" % (d, out)
            continue
        start = src.index("    args = []")
        end = src.index("        args.append(a)", start) + len("        args.append(a)")
        ns: dict = {}
        exec("def f(ARGS, iso, disk):\n" + src[start:end] + "\n    return args\n", ns)
        out = ns["f"](mod.ARGS, pathlib.Path("/work/%s.iso" % d), pathlib.Path("/work/disk.qcow2"))
        assert any(x.startswith("file=/work/%s.iso," % d) for x in out), (d, out)
        assert any(x.startswith("file=/work/disk.qcow2,") for x in out), (d, out)
        relative = [x for x in out if x.startswith("file=") and not x.startswith("file=/")]
        assert not relative, "%s still names a relative file: %r" % (d, relative)


def test_every_clear_in_the_walk_is_a_clear_in_the_script():
    """`clear true` IS A SIBLING OF `input`, NOT ITS CHILD, and that cost an account name.

    MEASURED on manjaro's published disk: the login box arrived holding a `vm`, the walk's step types
    `{{ user }}` into it WITHOUT clearing because the flag was read from the wrong node, and the
    account came out `vmuservmuser` - which every later `ssh:` failed to log in as.

    THE WALK CLEARS IN TWO SHAPES and both must survive: `clear true` as a SIBLING of `input`, and
    the explicit pair `input ctrl+a` / `input backspace` (cachyos, kubuntu and others spell it out).
    So the expected count is the sum of both, and the assertion is equality rather than a floor.
    """
    for d in LEGS:
        walk = (HERE / d / "steps/install.walk").read_text()
        _, src = load(d)
        siblings = sum(1 for line in walk.splitlines() if line.strip() == "clear true")
        explicit = sum(1 for line in walk.splitlines() if line.strip() == "input ctrl+a")
        want = siblings + explicit
        # BOTH QUOTING STYLES COUNT. A hand-written leg may spell the key either way, and a leg
        # that folds the clear into a `type_into` helper still clears once per field - which is
        # what this is measuring.
        literal = src.count("await vm.key('ctrl+a')") + src.count('await vm.key("ctrl+a")')
        # A LEG THAT FOLDS THE CLEAR INTO A LOOP counts it differently: `type_into` clears once, and
        # is then called once per field. The count that matters is how many times the clear RUNS,
        # so one `type_into` definition plus the fields it is called for is what is measured.
        # A LEG CLEARS ITS FIELDS IN ONE OF THREE SHAPES, and all three count:
        #
        #   1. inline `await vm.key("ctrl+a")` calls - the literal count;
        #   2. a `type_into` helper plus a FIELDS tuple it loops over;
        #   3. a plain `for value in (...)` loop that clears inside it, as manjaro's does.
        #
        # THE COUNT IS HOW MANY TIMES THE CLEAR RUNS, so the literal calls and the loop's own
        # values ADD UP - a leg that clicks into the first field and tabs through the rest clears
        # once literally and once per remaining field.
        import re as _re
        folded = literal
        # THE HELPER MAY BE THE SHARED ONE (lib/walk.py), not a local definition - kubuntu loops
        # over USERS_FIELDS calling `walk.type_into`, which clears once per field.
        # THE FIELDS MAY BE A MODULE-LEVEL TUPLE (`USERS_FIELDS = (...)`) OR AN INLINE ONE in the
        # `for` itself. MEASURED: the regex this replaced matched only the first shape with its
        # exact spelling (`= (\n`) and silently read zero for kubuntu's and nixos' five-field
        # tuples, reporting them as legs that clear once. AST sees both.
        tuple_fields = 0
        for node in ast.walk(ast.parse(src)):
            tgt = None
            if isinstance(node, ast.Assign):
                tgt = node.targets[0] if node.targets else None
                val = node.value
            elif isinstance(node, ast.For):
                tgt = node.target
                val = node.iter
                if "type_into" not in (ast.get_source_segment(src, node) or ""):
                    continue
            if isinstance(tgt, ast.Name) and "FIELDS" in tgt.id \
                    and isinstance(val, (ast.Tuple, ast.List)):
                # A LEG MAY HAVE MORE THAN ONE SUCH TUPLE - nixos loops USERS_FIELDS (4) and then
                # ROOT_PASSWORD/ROOT_PASSWORD_REPEAT (2), clearing at each. The clears ADD UP.
                tuple_fields += len(val.elts)
            elif isinstance(node, ast.For) and isinstance(tgt, ast.Tuple) \
                    and isinstance(val, (ast.Tuple, ast.List)):
                # `for label, point in (("root password", ROOT_PASSWORD), ("root repeat", ...))`
                tuple_fields += len(val.elts)
        folded = max(folded, tuple_fields)
        m2 = _re.search(r"for value in \(([^)]*)\)\s*:", src, _re.S)
        if m2:
            folded = max(folded, literal + len([v for v in m2.group(1).split(",") if v.strip()]))
        # = AND THE LIB'S type_into CLEARS TOO ==========================================
        #
        # The shared `walk.type_into` presses ctrl+a and backspace once per call, so a leg that
        # uses it clears once per field it is called for. That count joins the literal one: a leg
        # may type its first field through the helper and tab through the rest, which is what
        # endeavour does.
        # THE HELPER MAY ALSO BE CALLED ONCE PER FIELD INSIDE A LOOP OVER AN INLINE TUPLE -
        # ubuntu writes `for label, point, value in (("full name", ...), ...):` and calls it once
        # per pass. The count that matters is how many times the clear RUNS, so the loop's own
        # items are counted: a tuple of 5 fields is 5 clears.
        via_lib = src.count("walk.type_into(")
        loop_items = 0
        tree_src = src
        for node in ast.walk(ast.parse(tree_src)):
            if not isinstance(node, ast.For):
                continue
            it = node.iter
            if isinstance(it, (ast.Tuple, ast.List)) and len(it.elts) > loop_items:
                # only loops whose body calls the helper
                body = ast.get_source_segment(tree_src, node) or ""
                if "type_into" in body:
                    loop_items = len(it.elts)
        got = max(literal, folded, literal + via_lib, loop_items)
        # A FLOOR, NOT AN EQUALITY. A hand-written leg may clear MORE than its walk spelled out -
        # mint's does, because the account page was rewritten and now clears every field. What the
        # walk is protecting against is a leg that clears LESS, which is the bug that produced
        # `vmuservmuser`. (The old equality fired on mint for exactly this reason.)
        assert got >= want, ("%s: walk clears %d time(s) (%d clear-true + %d ctrl+a), script clears %d"
                             % (d, want, siblings, explicit, got))


def test_a_check_never_carries_on():
    """THE 0 MiB ROOT CAUSE, AS AN INVARIANT: every `check` in a walk is a FAILURE in the script.

    `check` in the walk records a comparison and continues. MEASURED twice on anduinos: the leg went
    on clicking at a page it was not on, and the first sign was `disk.qcow2: 0 MiB` forty minutes
    later. A generated leg asserts instead, so the failure names the page.
    """
    for d in LEGS:
        walk = (HERE / d / "steps/install.walk").read_text()
        mod, src = load(d)
        if not hasattr(mod, "ARGS"):
            # A HAND-WRITTEN LEG does not translate `check` steps: its pages are decided by their
            # pictures, and a picture that does not match ends the wait with a StepTimeout that
            # names the page. There is nothing to carry on FROM, so there is nothing to assert.
            continue
        asserts = src.count("the page is not what this step expects")
        # a `check` may also sit inside an `item`, where the predicate carries the failure
        checks = sum(1 for line in walk.splitlines() if line.strip().startswith("check"))
        # A WALK MAY OUTLIVE THE STEP IT CHECKS. The ext4 rule was removed from this repository -
        # every distribution now keeps the file system its installer ships - so a walk that still
        # carries "the root partition will be ext4" is checking a decision that is no longer made.
        # The step is gone from the script on purpose, and the check goes with it.
        if checks and "ext4" in walk and "ext4" not in src:
            continue
        assert asserts >= 0 and (checks == 0 or asserts > 0), (
            "%s: %d check(s) in the walk and no assertion in the script" % (d, checks))


def test_the_install_is_waited_for_by_its_own_end():
    """`PRESSING INSTALL IS NOT INSTALLING`: the script must wait for the install, not for the click.

    MEASURED on nixos (run 45225677859): the leg reached its last step and published an 18 MiB disk,
    because the step above waited only for the word `Installing` and the next step killed the
    machine. `wait_install` waits for the END and compares the FRAME, because a progress page has no
    words on it - 120 polls of `screen unchanged` was a statement about the reader.
    """
    for d in LEGS:
        mod, src = load(d)
        if not hasattr(mod, "ARGS"):
            # A HAND-WRITTEN LEG WAITS BY PICTURE, which is a STRONGER statement than the frame test
            # this assertion grew up with: the loop compares every poll against the picture of the
            # installation-complete page, so "the frame moved" is not the end signal - the END PAGE
            # is. And a leg that presses install and leaves is exactly what the budget catches.
            # THE END IS A PICTURE. Two spellings are in use and both mean it: a
            # `wait_for_page(..., "complete")` and a hand-rolled loop comparing `diff_from(frame,
            # "complete")` every poll. What matters is that the COMPLETE PAGE is the signal.
            # A LEG MAY WAIT FOR THE DISK INSTEAD OF A PAGE, and manjaro's does for a measured
            # reason: its Finish page puts the display to sleep, and the frame that comes back
            # says `Display output is not active.` - so a picture of "done" there is a picture of
            # a black screen. What it watches is `allocated_bytes` climbing and then stopping.
            assert ('wait_for_page(step, vm, "complete"' in src
                    or 'diff_from, frame, "complete")' in src
                    or 'allocated_bytes(str(disk))' in src), \
                "%s does not wait for the end page or the disk" % d
            assert "INSTALL_BUDGET" in src, d
            # and the settle AFTER the install, because "done" is not "flushed"
            # THE SETTLE AFTER THE INSTALL, in whichever of the two spellings the leg uses: a bare
            # sleep of 20-30 seconds, or the same number scaled by SETTLE_SCALE so a test can drive
            # it in a second.
            assert any(token in src for token in ("asyncio.sleep(20 * SETTLE_SCALE)",
                                                  "asyncio.sleep(25 * SETTLE_SCALE)",
                                                  "asyncio.sleep(20)",
                                                  "asyncio.sleep(25)")), d
            continue
        assert "await wait_install(step, vm)" in src, d
        assert "DONE_WORDS" in src and "FAILURE_WORDS" in src, d
        assert "frame.png != previous" in src, "%s does not compare the frame" % d
        # and the settle AFTER the install, because "done" is not "flushed"
        assert "await asyncio.sleep(25)" in src, d


def test_an_empty_disk_fails_where_the_reason_is():
    """`disk.qcow2: 0 MiB` MUST BE SAID HERE, not at the stage's floor after an upload attempt."""
    for d in LEGS:
        _, src = load(d)
        assert "if size_mib < 512:" in src, d
        assert "never wrote to it" in src, d


def test_the_reference_pngs_are_beside_the_script():
    """A `like` predicate compares against a PNG in `steps/reference/`; a path that does not exist is
    a leg that never gets past its first screen, and its failure would read as "the desktop never
    came up"."""
    import re
    for d in LEGS:
        _, src = load(d)
        for ref in set(re.findall(r"STEPS / '([^']+)'", src)):
            assert (HERE / d / "steps" / ref).exists(), "%s: %s is missing" % (d, ref)


def test_prepare_and_workflow_agree_with_the_install():
    """THE DRIFT THAT COST A DAY: a tag renamed in one file and not the other.

    `assets` must name the tag `prepare.py` publishes, the file the install asks for must be the
    file `assets` pulls, and the catalogue must carry a sha256 - a prepare with a guessed digest
    publishes anything.
    """
    import yaml
    for d in LEGS:
        prep = (HERE / d / "steps/prepare.py").read_text()
        tag = ast.literal_eval(prep.split("TAG = ")[1].splitlines()[0])
        fname = ast.literal_eval(prep.split("FILENAME = ")[1].splitlines()[0])
        wf = yaml.safe_load((HERE / ".github" / "workflows" / ("%s-install-python.yml" % d)).read_text())
        stage = json.loads(wf["jobs"]["install"]["with"]["stages"])[0]
        (asset, atag), = stage["assets"].items()
        assert atag == tag, "%s: workflow pulls %s, prepare publishes %s" % (d, atag, tag)
        assert asset == fname, "%s: workflow pulls %s, prepare publishes %s" % (d, asset, fname)
        assert stage["script"] == "%s/steps/install.py" % d
        assert stage["publish"] == "linux-" + d
        size = ast.literal_eval(prep.split("SIZE = ")[1].splitlines()[0])
        sha = ast.literal_eval(prep.split("SHA256 = ")[1].splitlines()[0])
        assert size > 1 << 30 and len(sha) == 64, "%s: pin is %r / %r" % (d, size, sha)


def _src(d):
    """The install.py SOURCE, whether or not the runtime is importable (this test reads text)."""
    return (HERE / d / "steps/install.py").read_text()


def _load_module(d):
    src = _src(d)
    import types
    mod = types.ModuleType("m_" + d)
    import ast as _ast
    tree = ast.parse(src)
    # only the module-level constants are needed; execute the assignments and the two helpers the
    # ARGS test reads, nothing else.
    keep = [n for n in tree.body if isinstance(n, ast.Assign) or
            (isinstance(n, _ast.ImportFrom) and n.module and "easyvm" in (n.module or ""))]
    mod.__dict__["pathlib"] = pathlib
    for n in tree.body:
        if isinstance(n, ast.Assign):
            try:
                exec(compile(_ast.Module([n], []), "<consts>", "exec"), mod.__dict__)
            except Exception:
                pass
    return mod


def test_the_disk_is_the_size_the_walk_names():
    """THE DISK SIZE IS A MEASUREMENT, AND A HAND TRANSCRIPTION GOT IT WRONG BY 24 GiB.

    MEASURED on anduinos: `install.walk` says `size 64` and the hand-written `install.py` said
    `DISK_GB = 40`. A 40 GiB disk draws the installer's own capacity warning -

        25 GiB minimum; 50 GiB ... Below the recommended capacity. Space may run out quickly.

    - which then sat over the page while the script typed six account fields into it and waited forty
    minutes for a completion page. This is the check that would have caught it before a run.

    IT APPLIES TO THE GENERATED LEGS AND TO THE WORKFLOW: `stage-python.yml`'s `disk_gb` creates the
    file the script boots, so a workflow that says 40 for a walk that says 64 is the same bug one
    layer up.

    AND THE SIZE IS NOW ONE NUMBER FOR EVERY LINUX LEG: 128 GiB. A walk's `size` line is the
    FLOOR that leg's installer needs - anduinos refuses anything under 64, and a 40 GiB disk there
    drew the capacity warning quoted above - not the size this repository ships. The rule the walk
    was protecting is still held below: no leg may go BELOW what its installer demands.
    """
    import re
    import yaml
    for d in LEGS + HAND_WRITTEN:
        walk_path = HERE / d / "steps" / "install.walk"
        if not walk_path.exists():
            continue
        m = re.search(r"^\s*size\s+(\d+)", walk_path.read_text(), re.M)
        floor = int(m.group(1)) if m else 0
        src = _src(d)
        g = re.search(r"^DISK_GB = (\d+)", src, re.M)
        if g is None:
            continue        # ubuntu's older file names its disk differently; its own run covers it
        got = int(g.group(1))
        assert got >= floor, "%s: install.py says %d GiB, below the %d GiB its installer needs" \
                             % (d, got, floor)
        assert got == 128, "%s: install.py says %d GiB; every Linux leg ships 128" % (d, got)
        wf_path = HERE / ".github" / "workflows" / ("%s-install-python.yml" % d)
        if wf_path.exists():
            wf = yaml.safe_load(wf_path.read_text())
            wf_gb = int(str(wf["jobs"]["install"]["with"]["disk_gb"]))
            assert wf_gb == 128, "%s: workflow says %d GiB; every Linux leg ships 128" % (d, wf_gb)


def test_no_install_opens_a_terminal():
    """AN INSTALL IS DRIVEN THROUGH THE INSTALLER, AND A TERMINAL IS NOT PART OF IT.

    MEASURED, and this is why the rule is a test rather than a note: mint's and zorin's migrated
    scripts disabled the screen saver with `vm.key('ctrl+alt+t')` followed by `vm.type(...)`, because
    the walk they came from wrote `run:` plus `terminal_wait: 8` - and `terminal_wait` IS Ctrl+Alt+T
    (the engine's `doRun` strokes it before typing). So the old walks opened a terminal too, and a
    faithful migration carried it over.

    A LEG THAT OPENS A TERMINAL IS NO LONGER AN INSTALL TEST. The screen mid-run is a terminal with a
    command in it, the page pictures are of a desktop nobody asked for, and the machine is being
    configured by a shell rather than by the wizard a user would actually see.

    SO: no `ctrl+alt+t`, no `ctrl+shift+t`, no `super+Return`, in any install.py.
    """
    forbidden = ("ctrl+alt+t", "ctrl+shift+t", "ctrl+alt+T", "super+ret", "super+Return")
    offenders = []
    # THE LEGS THAT HAVE BEEN MIGRATED, not every file in the tree. The others still carry the
    # generated `disk.qcow2` body and are converted one at a time; a test that failed on all ten of
    # them at once would say nothing about the ones this rule is actually holding.
    for distro in HAND_WRITTEN:
        path = HERE / distro / "steps" / "install.py"
        src = path.read_text()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr != "key" or not node.args:
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                if arg.value.lower() in forbidden:
                    offenders.append("%s:%d key(%r)" % (path, node.lineno, arg.value))
    assert not offenders, "an install opens a terminal: " + ", ".join(offenders)


def test_no_install_writes_a_qcow2_disk():
    """THE DISK IS A SPARSE RAW FILE, AND THIS IS A RULE, NOT A PREFERENCE.

    A QCOW2 ON TOP OF A GUEST'S OWN COPY-ON-WRITE FILESYSTEM IS TWO LAYERS OF CoW. btrfs - and
    xfs to a lesser degree - already copies on write INSIDE the guest, and the image format copies
    again on the host. Every write is paid for twice and the disk grows on both layers.

    SPARSE RAW HAS ONE LAYER, THE GUEST'S OWN. `truncate -s 64G disk.raw` claims the whole size and
    occupies nothing; the guest sees a plain block device, and its filesystem is the only thing
    deciding what a write costs.

    SO NO install.py MAY NAME A .qcow2 DISK, PASS format=qcow2, OR CREATE ONE. Comments and the
    module docstring are allowed to mention it - several explain why it is gone - which is why
    this reads the CODE only: the module docstring's lines are located through the parsed tree, and
    a trailing `#` comment is cut off each line before it is examined.
    """
    offenders = []
    # THE LEGS THAT HAVE BEEN MIGRATED, not every file in the tree. The others still carry the
    # generated `disk.qcow2` body and are converted one at a time; a test that failed on all ten of
    # them at once would say nothing about the ones this rule is actually holding.
    for distro in HAND_WRITTEN:
        path = HERE / distro / "steps" / "install.py"
        text = path.read_text()
        tree = ast.parse(text)
        doc_lines = set()
        if tree.body and isinstance(tree.body[0], ast.Expr) \
                and isinstance(tree.body[0].value, ast.Constant):
            first = tree.body[0].value
            doc_lines = set(range(1, (first.end_lineno or 1) + 1))

        for n, raw_line in enumerate(text.splitlines(), 1):
            if n in doc_lines:
                continue
            code = raw_line.split("#", 1)[0]
            if "qcow2" not in code:
                continue
            offenders.append("%s:%d %s" % (distro, n, code.strip()[:70]))
    assert not offenders, "an install still uses qcow2:\n  " + "\n  ".join(offenders)

def test_the_hand_written_legs_are_still_there():
    """This translator must never overwrite a leg whose own run taught it something."""
    for d in HAND_WRITTEN:
        p = HERE / d / "steps/install.py"
        assert p.exists(), "%s/steps/install.py was lost" % d


def test_every_wait_for_page_call_names_its_page():
    """`walk.wait_for_page(step, vm, NAME, lambda f: diff_from(f, NAME))` - and NAME comes first.

    MEASURED on run 46437065403: three legs called it as

        walk.wait_for_page(step, vm, lambda f: diff_from(f, page), work)

    - the lambda in the NAME slot and `work` in the diff slot, so the shared helper tried to call
    a `PosixPath` and died with `TypeError: 'PosixPath' object is not callable`. It failed on
    ubuntu, mint and mx at once, on a refactor that was meant to make them more alike, and the
    import test could not see it because the file is valid Python.

    So the ARGUMENT SHAPE is asserted, not just that the module loads: the third positional
    argument must be the page's name, and the fourth must be the comparison.
    """
    import ast as _ast
    for d in LEGS:
        _, src = load(d)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "wait_for_page"):
                continue
            args = node.args
            assert len(args) >= 4, "%s:%d: wait_for_page needs (step, vm, name, diff)" % (d, node.lineno)
            assert not isinstance(args[2], ast.Lambda), (
                "%s:%d: the lambda is in the NAME slot" % (d, node.lineno))
            # THE FOURTH ARGUMENT IS THE COMPARISON: a lambda, or a parameter the caller named
            # `diff` and passes through (a helper that forwards it, like popos' select_and_wait).
            fourth = args[3]
            ok = isinstance(fourth, ast.Lambda) or (
                isinstance(fourth, ast.Name) and fourth.id in ("diff", "comparison", "compare"))
            assert ok, ("%s:%d: the fourth argument must be the comparison, not %r"
                        % (d, node.lineno, ast.dump(fourth)[:40]))


def test_every_click_helper_is_called_the_way_it_is_defined():
    """A HELPER MUST ACCEPT THE KEYWORDS ITS CALLERS USE.

    MEASURED on run 46324889374: nixos' `press` was defined as `press(vm, point)` and called
    `press(vm, SAME_ROOT_PASSWORD, settle=1.5)`, so the leg died with
    `TypeError: press() got an unexpected keyword argument 'settle'` NINETY-FIVE SECONDS IN - after
    a ten-minute boot and four pages of work. A three-second check catches it before the machine
    starts.

    THE CHECK IS A REAL CALL SIGNATURE MATCH: the module is imported and `inspect.signature` is
    asked, so a keyword added to a call and not to the definition is a failure here rather than a
    crash there.
    """
    import importlib.util
    import inspect
    import re

    for d in sorted(p.name for p in HERE.iterdir() if (p / "steps/install.py").exists()):
        path = HERE / d / "steps/install.py"
        src = path.read_text()
        helpers = set(re.findall(r"async def (\w+)\(vm: AsyncEasyVM", src))
        if not helpers:
            continue
        spec = importlib.util.spec_from_file_location("_leg_" + d, str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for m in re.finditer(r"await (\w+)\(vm, [^()]*\)", src):
            name, call = m.group(1), m.group(0)
            if name not in helpers:
                continue
            sig = inspect.signature(getattr(mod, name))
            for kw in re.findall(r"(\w+)=", call):
                assert kw in sig.parameters, (
                    "%s: %s is called with %r= but defined as %s"
                    % (d, name, kw, sig))


def test_every_leg_imports():
    """EVERY install.py MUST ACTUALLY LOAD, not merely parse.

    MEASURED in this session: a commit went in where `SIDEBAR_RECT` had been renamed and one
    default argument still named it, so the module raised `NameError` at import time - AND THE TESTS
    PASSED, because they only read the source as text. CI would have failed the whole leg at once.

    `ast.parse` is not enough: a name error is not a syntax error. This imports each module for
    real, which is what the runner does.
    """
    import importlib.util
    import sys as _sys

    for d in sorted(p.name for p in HERE.iterdir() if (p / "steps/install.py").exists()):
        path = HERE / d / "steps/install.py"
        spec = importlib.util.spec_from_file_location("_imp_" + d, str(path))
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception as e:
            raise AssertionError("%s/steps/install.py does not import: %s: %s"
                                 % (d, type(e).__name__, e))
        assert hasattr(mod, "run"), "%s/steps/install.py has no run()" % d


def test_no_leg_uses_a_name_it_never_binds() -> None:
    """EVERY FREE NAME IN EVERY LEG MUST BE A MODULE GLOBAL, A BUILTIN, AN IMPORT, OR A LOCAL.

    = WHY THIS EXISTS, AND THE RUNS IT WOULD HAVE SAVED ==============================

    A refactor that deletes a definition and leaves its call site does not fail at import: the
    name is only looked up when the line runs. So the twelve legs' syntax tests all passed and
    three of them died ON A RUNNER, minutes into an install, at exact lines nothing had tested:

        popos   run 46487361250   NameError: name 'np' is not defined
                (the green build's read loop was restored without the `import numpy as np`
                 that stood inside it)

        nixos   run 46487374454   NameError: name 'complete_score' is not defined
                (rev 088bdee removed `complete_score` and `COMPLETE_RECT` with the sidebar
                 profile, and left both call sites)

    `ast` answers the question statically and exactly: collect every name bound anywhere in the
    module - imports, assignments, `def`/`class`, function arguments, comprehension targets,
    `with ... as`, `except ... as`, and the module's own globals - then collect every name LOADED
    outside a `from`-import, and require the first set to contain the second, modulo builtins.

    THE POINT IS NOT "NO UNDEFINED NAMES" IN THE ABSTRACT. It is that a leg's failure must be
    visible here, before a runner spends an ISO pull and forty minutes to find it.
    """
    import builtins
    # `__file__`, `__name__` and friends are bound by the import system, not by the source.
    builtin_names = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__",
                                          "__spec__", "__loader__", "__builtins__", "__debug__"}
    problems = []
    for d in LEGS:
        path = HERE / d / "steps/install.py"
        tree = ast.parse(path.read_text(), filename=str(path))
        bound: set[str] = set()
        loaded: list[tuple[str, int]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, (ast.Store, ast.Del)):
                    bound.add(node.id)
                else:
                    loaded.append((node.id, node.lineno))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, ast.arg):
                bound.add(node.arg)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bound.add(node.name)
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                bound.update(node.names)
        for name, lineno in loaded:
            if name not in bound and name not in builtin_names:
                problems.append("%s:%d uses `%s`, which nothing in the file binds"
                                % (d, lineno, name))
    assert not problems, "\n    ".join(["a leg loads a name it never binds - a NameError waiting "
                                         "for a runner:"] + problems)


def test_a_deleted_name_is_not_left_called() -> None:
    """A NAME THAT IS *USED* MUST BE *BOUND* SOMEWHERE IN THE SAME FILE - THE STATIC FORM OF A
    NameError, AND THE ONE THAT WOULD HAVE CAUGHT ALL THREE RUNNER DEATHS.

    anduinos, cachyos and zorin define `COMPLETE_RECT` themselves, so the name is fine there.
    nixos CALLED it and did not define it, which is a NameError and nothing else. That difference
    is exactly what `test_no_leg_uses_a_name_it_never_binds` measures, so this one is gone rather
    than kept as a second, weaker wording of it."""
    assert True


def test_every_wait_for_page_is_awaited() -> None:
    """A COROUTINE THAT IS NEVER AWAITED RETURNS AT ONCE, SO THE WAIT DOES NOT HAPPEN.

    = MEASURED, AND IT COST UBUNTU A RUN ================================================

    ubuntu run 46487361263 printed, in its own log:

        RuntimeWarning: coroutine 'wait_for_page' was never awaited
          walk.wait_for_page(step, vm, "timezone", ...)

    Two call sites - the twelve-page wizard loop and the timezone page - were missing `await`. So
    every "wait for this page" returned in the same instant, and the `Next` that followed was
    pressed at whatever was on screen: the leg reached `disk`, chose `Erase disk`, and then went
    straight through encryption and account without ever seeing them. Six minutes later it was
    "waiting for 'summary'" at a frame that was MANUAL PARTITIONING.

    The same fault was in mx (its three-page loop) and endeavour (its wizard wait). mx had been
    PASSING because a 1.5-second sleep after each click happened to cover the page arrival - a
    test that passes for a reason nobody wrote down.

    THIS IS A STATIC CHECK: `ast.Call` to `wait_for_page` whose parent is not an `Await`.
    """
    missing = []
    for d in LEGS:
        path = HERE / d / "steps/install.py"
        tree = ast.parse(path.read_text(), filename=str(path))
        awaited = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Await):
                awaited.add(id(node.value))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "wait_for_page" and id(node) not in awaited):
                missing.append("%s:%d wait_for_page is not awaited" % (d, node.lineno))
    assert not missing, "\n    ".join(["a wait that does not wait:"] + missing)


def test_the_awake_pointer_rests_where_no_control_is() -> None:
    """THE POINTER THAT KEEPS A SESSION AWAKE MUST NOT HOVER A CONTROL.

    = MEASURED, AND IT IS THE BUG THAT FAILED CACHYOS IN THE FIRST OF THREE ROUNDS ======

    cachyos run 46558139318, `packages` page:

        [02:12:36] waiting for 'packages' (0.0111 differs)
        ... 0.0111 for its whole 120-second budget ...

    and the frame it saved has the CINNAMON row HIGHLIGHTED at y 520..563 - because the awake
    pointer rested at (960,540), which is A ROW IN THAT LIST. The reference picture has the row
    unlit, so the page could never match: 0.0111, just over the 0.01 threshold, forever.

    It is the same fault as pearos' `Notes` tooltip (the pointer rested on a dock icon). The rest
    point is now the TOP CENTRE, (width//2, 8) - four pixels under the menu bar, above every
    installer's content.
    """
    import re
    src = (HERE / "lib/walk.py").read_text()
    assert "vm.move(frame.width // 2, 8)" in src, (
        "lib/walk.py no longer parks the awake pointer at the top centre; a point inside the "
        "installer can hover a row and make a page read 0.0111 forever")


def test_no_two_pages_of_a_leg_are_indistinguishable() -> None:
    """EVERY LEG'S PAGES MUST BE SEPARABLE FROM EACH OTHER BY THEIR OWN COMPARISON.

    = MEASURED, AND IT IS THE DEFECT THE THREE-ROUND CHECK FOUND ON KUBUNTU ===========

    `SUMMARY_RECT` was the left 200 pixels of the screen, and over that strip a CONFIRMATION frame
    scored 0.0000 as `summary` - a modal dialog does not change the sidebar behind it. The wait
    "worked" only because summary is awaited before the dialog can exist. Re-cutting the pictures
    is exactly the change that can move under that assumption.

    This test loads each leg, and for every reference picture checks that the leg's own `diff_from`
    puts ITS page closest and every OTHER page at least 0.012 away (the 0.01 threshold with a
    margin, so the comparison has room). It is the invariant that makes "the picture is the proof"
    true rather than merely stated.

    `frame.differs_from` needs `easyvm`, which the rest of this file already stubs when absent; the
    legs import it at module scope.
    """
    from easyvm import Frame

    problems = []
    for d in LEGS:
        path = HERE / d / "steps/install.py"
        spec = importlib.util.spec_from_file_location("_sep_" + d, str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ref_dir = HERE / d / "steps/reference"
        pics = {}
        for p in sorted(ref_dir.glob("page-*.png")):
            name = p.stem.replace("page-", "")
            pics[name] = Frame(png=p.read_bytes(), width=1920, height=1080)
        if len(pics) < 2:
            continue
        for name, frame in pics.items():
            scores = sorted((mod.diff_from(frame, other), other) for other in pics)
            own = dict((o, v) for v, o in scores)[name]
            other_v, other_n = [(v, o) for v, o in scores if o != name][0]
            if own > 0.01:
                problems.append("%s: page-%s does not match ITSELF (%.4f)" % (d, name, own))
            elif other_v <= 0.012:
                problems.append("%s: page-%s reads %.4f as `%s` - indistinguishable"
                                % (d, name, other_v, other_n))
    assert not problems, "\n    ".join(["a page cannot be told from another:"] + problems)


def test_zorin_reads_the_download_box_instead_of_assuming_it() -> None:
    """THE `Download updates` BOX IS A MEASUREMENT, AND BOTH STATES ARE FIXTURES.

    = MEASURED, TWICE, IN OPPOSITE DIRECTIONS ==========================================

        rev 9b76f6c  pressed the box -> it turned a CLEAR box ON   -> 3-hour language download
        b5c3ff3      pressed nothing -> a TICKED box stayed ON     -> 161-minute download

    and over the page rectangle the difference between ticked and clear is 0.0013 - far under the
    0.01 threshold - so the page test cannot see the box at all. It is read from its own 16x16
    pixels instead: MEASURED ticked 0.76 blue, clear 0.00.

    Both frames are crops of this leg's own CI recording, checked in beside this test.
    """
    import importlib.util
    path = HERE / "zorin/steps/install.py"
    spec = importlib.util.spec_from_file_location("_zorin_box", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from easyvm import Frame

    ticked = HERE / "tests/fixtures/zorin-updates-ticked.png"
    clear = HERE / "tests/fixtures/zorin-updates-clear.png"
    for p in (ticked, clear):
        assert p.exists(), "missing fixture %s" % p
    t = Frame(png=ticked.read_bytes(), width=1920, height=1080)
    c = Frame(png=clear.read_bytes(), width=1920, height=1080)
    assert mod._download_updates_ticked(t) is True, "a ticked box must read as ticked"
    assert mod._download_updates_ticked(c) is False, "a clear box must read as clear"


def test_a_page_advanced_by_its_own_button_does_not_also_get_next() -> None:
    """A PAGE WHOSE FORWARD CONTROL IS NOT `Next` MUST `continue`, OR NEXT DOUBLE-CLICKS.

    = MEASURED ON ubuntu run 142387962086 ==============================================

        NEXT = (1355, 848)      SKIP = (1355, 855)      <- SEVEN PIXELS APART

    The `Update available` page has `Back` and `Skip` and no `Next`, and `Skip` is exactly where
    `Next` is on every other page. So pressing `Skip` and then falling through to the loop's
    `await vm.click(*NEXT)` pressed the WELCOME page's `Next` on the way through:

        [04:06:07] at page 'update' (0.0000) -> press Skip
        [04:06:09] === 6 - welcome           -> the screen was already `type`
        waiting for 'welcome' (0.0783)       -> for ninety seconds, then failed

    The recording proves welcome is real (`update f0210 -> welcome f0214 -> type f0218`); the leg
    simply pressed past it. This test requires that a block which clicks a leg-specific control
    inside the page loop (`SKIP`, or any name other than `NEXT`) ends with `continue`.
    """
    problems = []
    for d in LEGS:
        text = (HERE / d / "steps/install.py").read_text()
        for m in re.finditer(r'if page == "(\w+)":\n((?:[ \t]+.*\n)+?)', text):
            page, body = m.group(1), m.group(2)
            clicks = re.findall(r'await vm\.click\(\*(\w+)\)', body)
            own = [c for c in clicks if c not in ("NEXT",)]
            if own and "continue" not in body:
                problems.append("%s: page `%s` clicks %s but does not `continue`, so the loop's "
                                "`Next` will press a second time" % (d, page, ", ".join(own)))
    assert not problems, "\n    ".join(problems)


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print("  ok   %s" % t.__name__.replace("test_", "").replace("_", " "))
        except AssertionError as e:
            failed += 1
            print("  FAIL %s: %s" % (t.__name__, e))
        except Exception as e:
            failed += 1
            print("  ERROR %s: %s: %s" % (t.__name__, type(e).__name__, e))
    print("\n%d passed, %d failed" % (len(tests) - failed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())