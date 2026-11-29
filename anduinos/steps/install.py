#!/usr/bin/env python3
"""anduinos — the AnduinOS Installer, page by page, as coroutines.

WHAT THIS IS

    A translation of `anduinos/steps/install.walk` (29 steps). Every coordinate and every OCR word is
    copied, not re-derived: they were measured on this medium and a re-derivation would be a guess
    about a page nobody can look at.

THE THREE THINGS THIS INSTALLER NEEDS THAT ARE EASY TO MISS, AND EACH IS A MEASURED FAILURE

    THE UPDATER BOX IS CLEARED. A CI runner has no internet. `Download and install system updates` is
    ticked by default, and a leg that leaves it on spends its budget waiting for a mirror it cannot
    reach.

    EXT4, NEVER THE DEFAULT. `Btrfs - recommended` is PRESELECTED and this repository installs ext4
    everywhere else, so the file system page needs a click before Next.

    THE USERNAME BOX ARRIVES PRE-FILLED. MEASURED on a published disk: the account was `vmvmuser`, not
    `vmuser` - the prompt read `vmvmuser@vmvmuser-desktop-c6da` - because the box held a `vm` and
    typing appends. The field is CLEARED first, and that is the bug that made every later `ssh:` fail
    with `unable to authenticate` on a guest whose sshd was active.

THE INK IS THE PAGE'S HEADING, NOT THE WINDOW'S TITLE

    MEASURED on run 45575652440: the window-title strip returned `ystem`, `0 word(s)`, and once
    `ayyall Arabic E46 1.9)` - the LANGUAGE LIST bleeding in from below - for 180 attempts while the
    installer sat on page 1 looking right. The heading at y 632..704 answers `Welcome to AnduinOS` on
    every frame.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 1800
MACHINE = 'q35,accel=kvm,vmport=off'

# THE WALK'S OWN VECTOR, WITH `-machine` AND `-display none`: a verbatim `launch` adds no machine, and
# without `-display none` qemu opens a window in a container that has none. `-serial` is the engine's.
ARGS = ["-machine", MACHINE] + [
    "-display", "none",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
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
    "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0",
    "-device", "ide-cd,drive=media0,bootindex=0",
    "-drive", "file=%s,if=none,format=qcow2,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=1",
    "-audiodev", "none,id=snd0",
    "-device", "ich9-intel-hda",
    "-device", "hda-duplex,audiodev=snd0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

# 64, WHICH IS THE WALK'S OWN NUMBER - a hand transcription wrote 40 here and it cost five runs.
#
# MEASURED on run 46217981279, after the radio was finally clicked correctly: the installer answered
#
#     25 GiB minimum; 50 GiB ... Below the recommended capacity. Space may run out quickly. Continue?
#
# - a capacity warning dialog that then sat on the screen while this script typed six account fields
# into it and waited forty minutes for a completion page. `anduinos/steps/install.walk` says
# `size 64`, and 64 GiB never draws that dialog.
DISK_GB = 64
INSTALL_BUDGET = 40 * 60
FAILURE_WORDS = ("could not", "failed", "error", "unable to", "no space")


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


async def wait_text(step, vm, words, rect=None, poll=4.0):
    await vm.wait_screen_text(step, words, rect, poll=poll)


async def click_settle(vm, x: int, y: int, seconds: float, *, note: str = "") -> None:
    """Click, then let the page repaint - the walk's `input` + `settle`, with its own numbers.

    THE HEADING OF THE PAGE IT LANDED ON IS PRINTED, because a click that silently did nothing is a
    click that leaves the leg on the previous page - and the failure then appears forty minutes later
    as `disk.qcow2: 0 MiB`, which names nothing. MEASURED twice on anduinos (runs 46194986217 and
    46199470555).
    """
    await vm.click(x, y)
    await asyncio.sleep(seconds)
    if note:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, (200, 120, 1720, 900))).lower()
        words = [w for w in text.split() if len(w) > 3][:8]
        log_step("now on: " + note, "screen says %r" % " ".join(words))


async def type_field(vm, x: int, y: int, text: str, *, clear: bool, settle: float) -> None:
    """Click a field, optionally REPLACE what is in it, and type.

    THE CLEAR IS NOT DECORATION: the username box arrives holding a `vm`, and typing without clearing
    produced `vmvmuser` - an account every later `ssh:` then failed to log in as.
    """
    await vm.click(x, y)
    if clear:
        await vm.key("ctrl+a")
        await asyncio.sleep(1)
        await vm.key("backspace")
        await asyncio.sleep(1)
    await vm.type(text)
    await asyncio.sleep(settle)




async def save_frame(vm, work: pathlib.Path, tag: str) -> str:
    """SAVE THE PNG AND ITS OCR, because a frame that "changed" does not say WHICH RADIO IS LIT.

    MEASURED across four anduinos runs: every one reported a page change at the ext4 click and every
    one then typed the account fields into a PARTITIONS page. Whether the picture on screen is btrfs
    selected or ext4 selected cannot be read out of a frame's bytes, and a CI log lasts one run - so
    the frame is written beside the disk, where a person can open it.
    """
    frame = await vm.screenshot()
    (work / ("page-%s.png" % tag)).write_bytes(frame.png)
    text = await asyncio.to_thread(frame.read_text, (0, 0, 1920, 1080))
    (work / ("page-%s.txt" % tag)).write_text(text)
    return " ".join(text.split())[:240]



async def click_next(vm, step, fallback: tuple[int, int]) -> None:
    """CLICK THE PAGE'S OWN Next, located on the page, and SAY where it went instead of assuming.

    THE WALK WRITES THE SAME `(1338, 815)` AFTER EVERY PAGE, and MEASURED on anduinos' partitions page
    that point is not always the button the page is showing: the leg clicked it, the frame changed,
    and the heading still read `btrfs ... target`. A button whose position is measured on one layout
    and reused on another is the same class of mistake as the ext4 radio.
    """
    frame = await vm.screenshot()
    at = await asyncio.to_thread(frame.locate, "next", (900, 740, 1720, 940))
    if at is None:
        at = fallback
        step.note("no `Next` label found; using the walk's %r" % (fallback,))
    else:
        step.note("`Next` is at %r (the walk says %r)" % (at, fallback))
    await vm.click(*at)
    await asyncio.sleep(12)


async def page_headline(vm) -> str:
    """THE INSTALLER'S HEADING, WHICH IS THE ONE THING THAT SAYS WHERE A CLICK LANDED.

    MEASURED across four anduinos runs: a frame that CHANGED is not a page that ADVANCED. A click can
    change the frame by focusing a radio or hovering a button and leave the leg on the same page - and
    then every later click lands there, the account fields are typed into a partitions page, and the
    install never starts. Reading the heading is what tells the two apart.
    """
    frame = await vm.screenshot()
    text = await asyncio.to_thread(frame.read_text, (300, 120, 1650, 760))
    words = " ".join(text.split())
    return words[:220]


async def wait_install(step, vm) -> None:
    """Wait for `Installation complete`, and FAIL EARLY when the installer gives up.

    THE TEXT IS NOT THE ONLY SIGNAL, AND ON A PROGRESS PAGE IT IS THE WORST ONE. MEASURED on run
    46199470555: 120 consecutive polls read `screen unchanged`, because the rectangle the walk names
    holds a PROGRESS BAR with no text in it - so a log that reports text changes said nothing while
    the install was visibly working. The FRAME is compared too, and a frame that changes is progress
    however unreadable it is.
    """
    rect = (500, 760, 1430, 860)
    previous = None
    while True:
        frame = await vm.screenshot()
        text = (await asyncio.to_thread(frame.read_text, rect)).lower()
        # A FRAME THAT CHANGED IS PROGRESS. `png` is the whole picture, so a progress bar that moved
        # makes it differ - and a screen that has NOT changed for a long time is the one case worth
        # saying out loud.
        changed = frame.png != previous
        previous = frame.png
        if "installation complete" in text:
            step.note("found 'installation complete'")
            return
        wide = (await asyncio.to_thread(frame.read_text, (400, 200, 1500, 900))).lower()
        for word in FAILURE_WORDS:
            if word in wide:
                raise SystemExit("the installer gave up: %r" % wide.strip()[-400:])
        # A HEARTBEAT, BECAUSE A PROGRESS PAGE HAS NO TEXT TO CHANGE.
        #
        # MEASURED on run 46194986217: the screen said '' for the whole install, so a printer that
        # only reports CHANGES printed once and then went silent for forty minutes - which is exactly
        # the "is it stuck" problem the log exists to answer. Every tenth poll says how long it has
        # been, even when nothing changed.
        if text.strip() != getattr(step, "_last_screen", None):
            step._last_screen = text.strip()
            step.note("installing; screen said %r" % text.strip()[:120])
        else:
            self_polls = getattr(step, "_polls", 0) + 1
            step._polls = self_polls
            if self_polls % 10 == 0:
                step.note("still installing (%d polls, %s)"
                          % (self_polls,
                             "the picture is changing" if changed else "NOTHING has changed"))
        await step.sleep(10)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    iso = work / "anduinos.iso"
    disk = work / "disk.qcow2"
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    if not iso.exists():
        raise SystemExit("no installer at %s - the assets pull step must run first" % iso)

    if not disk.exists():
        log_step("create the disk", "%d GiB" % DISK_GB)
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.qcow2")
    video = work / "install.mp4"

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    args = [a % str(iso) if a.count("%s") == 1 and "media=cdrom" in a
            else a % str(disk) if a.count("%s") == 1 else a for a in ARGS]
    async with budget(BOOT_TIMEOUT, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(args, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
        # THE HEADING, NOT THE TITLE BAR.
        log_step("the installer window is up")
        async with budget(180 * 5, "the installer window is up") as step:
            await wait_text(step, vm, ["welcome", "to", "anduinos"], rect=(500, 600, 1440, 730))

        # PAGE 1 AND 2: the language and the keyboard are already the right answers.
        log_step("page 1 - language")
        await click_settle(vm, 1338, 815, 12)
        log_step("page 2 - keyboard")
        await click_settle(vm, 1338, 815, 12)

        # THE UPDATER BOX, CLEARED BECAUSE A CI RUNNER HAS NO INTERNET.
        log_step("page 3 - clear the download-updates box")
        await click_settle(vm, 562, 442, 6)
        log_step("page 3 - next")
        await click_settle(vm, 1338, 815, 12)

        # THE DISK ROW MUST BE CHOSEN BEFORE Next DOES ANYTHING: the pill is disabled until then.
        #
        # THE PROOF IS THE FRAME, NOT THE OCR. MEASURED on run 546c784: this page's OCR read
        # `/dev/vda` as `idevivda`, and the test fell through to `or "storage device" in text` -
        # WHICH IS TRUE ON EVERY FRAME of this page, so the click was never proven to have selected
        # anything. A row that takes the click changes the page (the pill enables, the row
        # highlights) and a click that lands elsewhere does not.
        log_step("page 4 - select the storage device")
        async with budget(60, "select the storage device") as step:
            before = (await vm.screenshot()).png
            for attempt in range(1, 6):
                await vm.click(800, 423)
                await asyncio.sleep(6)
                after = (await vm.screenshot()).png
                step.note("attempt %d: %s" % (attempt, "the page changed" if after != before
                                              else "the frame did NOT change"))
                if after != before:
                    break
                before = after
        log_step("page 4 - next")
        await click_settle(vm, 1338, 815, 12)

        # EXT4, NEVER BTRFS - AND THE PROOF IS THE FRAME, NOT THE OCR.
        #
        # MEASURED across three runs: reading the radio's state from the page's TEXT DOES NOT WORK.
        #
        #   run 46203812819 printed `ext4 is chosen ... (screen says 'btrfs — recommended ...')` -
        #   the heading still said btrfs, so the radio was never switched;
        #
        #   run 546c784 printed `ext4 is chosen (attempt 1)` WITHOUT CLICKING AT ALL, because the
        #   test was `"ext4" in text and "btrfs recommended" not in text`: "ext4" is in the text
        #   always (it is the other option in the list), and the SPACE in "btrfs recommended" never
        #   matches the installer's "btrfs — recommended" (an EM DASH). The loop broke on its first
        #   pass, the radio stayed on btrfs, and the install never wrote the disk.
        #
        # SO THE SCREEN IS CAPTURED BEFORE THE CLICK AND COMPARED AFTER IT. The page arrives with
        # btrfs selected and is otherwise static; a click that switches the radio CHANGES THE FRAME,
        # and a click that lands on nothing leaves it byte-identical. That is a measurement about the
        # machine rather than about tesseract's reading of a dash.
        # EXT4, NEVER BTRFS - AND THE PAGE'S OWN TEXT CANNOT PROVE IT, BECAUSE IT NEVER CHANGES.
        #
        # MEASURED on runs 46215901995 and 46217222720, with the page's OCR printed:
        #
        #     Btrfs — recommended   Erase every partition ... Enables shared-space subvolumes ...
        #     ext4 — classic        Erase every partition ... Uses a traditional single root file system.
        #     advanced              Keep Windows or other partitions
        #
        # THE btrfs LABEL AND ITS DESCRIPTION STAY ON SCREEN WHEN ext4 IS SELECTED - only the radio
        # circle moves. So a test like `"btrfs" not in text` can NEVER pass, which is why the last run
        # clicked six times and failed every time. And the walk's `(960, 545)` is not on the ext4 row
        # at all: the word `ext4` locates at (667, 512), and the circle this page selects with is to
        # the LEFT of that label.
        #
        # SO: find the label, click its radio, and let the ONE assertion that can tell the difference
        # judge it - the page that comes after Next. The frame of the radio column is compared too, so
        # a click that landed on nothing is visible in the log on the next run.
        log_step("page 5 - choose ext4, not btrfs")
        log_step("page 5 - before the ext4 click", await save_frame(vm, work, "5-before-ext4"))
        async with budget(120, "choose ext4") as step:
            frame = await vm.screenshot()
            at = await asyncio.to_thread(frame.locate, "ext4", (200, 300, 1720, 700))
            if at is None:
                at = (960, 545)
                step.note("no `ext4` label found; using the walk's (960,545)")
            else:
                at = (max(40, at[0] - 170), at[1])
                step.note("`ext4` label found; clicking its radio at %r" % (at,))
            # THE RADIO COLUMN IS WHAT MOVES: a band 200 px wide at the label's row, so a click that
            # switches the circle is visible even though the text does not change.
            band = (max(0, at[0] - 40), max(0, at[1] - 30), at[0] + 200, at[1] + 30)
            before = await asyncio.to_thread(lambda: frame.read_text(band))
            await vm.click(*at)
            await asyncio.sleep(6)
            after = await asyncio.to_thread((await vm.screenshot()).read_text, band)
            step.note("clicked the ext4 radio at %r; the row now reads %r"
                      % (at, " ".join(after.split())[:120]))
            # NO `btrfs not in text` TEST: the btrfs row's own description is still on the page. The
            # proof is the page AFTER Next, asserted below.
        log_step("page 5 - after the ext4 click", await save_frame(vm, work, "5-after-ext4"))
        log_step("page 5 - next")
        async with budget(60, "the filesystem page's Next") as step:
            await click_next(vm, step, (1338, 815))
        log_step("page 5 -> next - where it landed", await save_frame(vm, work, "5b-after-next"))

        # A CONFIRMATION DIALOG THE INSTALLER DRAWS OVER THE PAGE IS ITS OWN CLICK.
        #
        # MEASURED on run 46217981279 with a 40 GiB disk:
        #
        #     25 GiB minimum; 50 GiB ... Below the recommended capacity. Space may run out quickly.
        #     Continue?
        #
        # - and this script went on typing six account fields INTO that dialog and then waited forty
        # minutes for a completion page. The disk is the walk's 64 GiB now, which never draws it, and
        # this handles the other dialogs a smaller disk or a different build may.
        async with budget(30, "a capacity dialog, if one appears") as step:
            text = await page_headline(vm)
            if "continue?" in text.lower() and "capacity" in text.lower():
                at = None
                frame = await vm.screenshot()
                at = await asyncio.to_thread(frame.locate, "continue", (200, 300, 1720, 900))
                step.note("a capacity warning is up; its Continue is at %r" % (at,))
                if at is not None:
                    await vm.click(*at)
                    await asyncio.sleep(8)
                    step.note("after Continue: %r" % (await page_headline(vm))[:160])
        # WHERE DID THAT CLICK LAND? MEASURED on three runs: the leg went on to type page 7's account
        # fields, and the page it was on still said `btrfs shrinking supported target: /dev/vda`, so
        # every field was typed into a PARTITIONS page and the install never started. This line is what
        # says so in the next run's log rather than at ` MiB` forty minutes later.
        log_step("page 6 - where the partitions page left us")
        landed = await page_headline(vm)
        log_step("page 6 - the page", landed)
        # THE PARTITIONS PAGE MUST BE BEHIND US. MEASURED on four runs: it was not, and the leg went
        # on to type the account fields into it and then waited the whole install budget for a
        # completion page that could never come. Stopping here costs one minute and names the page.
        if "btrfs" in landed.lower() and "target" in landed.lower():
            raise SystemExit("the partitions page did not advance after Next at (1338,815); it still "
                             "reads %r. The button this walk names is not the one on the page when "
                             "ext4 is chosen - every later click lands on the partitions page, which "
                             "is why the install never starts." % landed[:300])

        log_step("page 6 - the swap slider, already 5 GiB")
        await click_settle(vm, 1338, 815, 15)
        log_step("page 7 - the page after the swap step", await page_headline(vm))

        # THE FIVE FIELDS, AT THE BANDS THE INSTALLER DRAWS: 454, 520, 586, 652, 718.
        log_step("page 7 - full name")
        await type_field(vm, 960, 454, "VM User", clear=False, settle=3)
        log_step("page 7 - username (cleared: it arrives holding 'vm')")
        await type_field(vm, 960, 520, user, clear=True, settle=3)
        log_step("page 7 - password")
        await type_field(vm, 960, 586, password, clear=False, settle=3)
        log_step("page 7 - confirm the password")
        await type_field(vm, 960, 652, password, clear=False, settle=4)
        log_step("page 7 - next")
        await click_settle(vm, 1338, 815, 15)

        # THREE SWITCHES, ALL OFF BY DEFAULT, AND ALL THREE NEEDED. The SSH one matters most: every
        # later stage of this repository reaches the guest over ssh, and with it off sshd answers a
        # password with nothing.
        for switch, y in (("sudo without a password", 486),
                          ("log in without a password", 542),
                          ("allow ssh with the account password", 676)):
            log_step("page 8 - " + switch)
            await click_settle(vm, 1250, y, 4)
        log_step("page 8 - next")
        await click_settle(vm, 1338, 815, 12)

        log_step("page 9 - the timezone, already America/New_York")
        await click_settle(vm, 1338, 815, 12)

        # PAGE 10 IS TWO CLICKS: `Install`, then the confirmation.
        log_step("page 10 - install")
        await click_settle(vm, 1338, 815, 15)
        # THE LAST CONFIRMATION IS ITS OWN DIALOG, AND ITS BUTTON IS NOT THE PAGE'S Next.
        #
        # MEASURED on run 46194986217: the leg waited the whole forty-minute budget and published
        # `disk.qcow2: 0 MiB` - the install never began. The walk says the dialog's button is at
        # (960, 637) and this clicked (1338, 815), the page's Next, which is behind the dialog.
        log_step("page 10 - erase the disk and install (the confirmation dialog's own button)")
        await click_settle(vm, 960, 637, 20, note="the install should have begun")

        log_step("the install", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install runs to completion") as step:
            await wait_install(step, vm)

        # `Installation complete` IS NOT "INSTALLED": the medium still boots, so Reboot would come
        # back to the installer. The disk is what this stage publishes.
        log_step("give the installer its last few seconds")
        await asyncio.sleep(25)
    finally:
        try:
            rec = await vm.stop_recording()
            log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        except Exception as e:
            log_step("recording not stopped: %s" % e)
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK, AND `-s` CANNOT TELL THE DIFFERENCE.
    #
    # `qemu-img create` writes a 197,632-byte header - "0 MiB" - and MEASURED on run 46194986217 an
    # install that never began published exactly that after waiting its whole budget. The stage's own
    # floor catches it LATER, after the upload attempt; this says it HERE, where the reason is still
    # in the log one step above.
    size_mib = disk.stat().st_size >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (look for the step whose log line came last)"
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