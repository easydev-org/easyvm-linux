#!/usr/bin/env python3
"""popos — the Pop!_OS installer, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    Pop!_OS uses its OWN installer - not Calamares, not subiquity - and it looks like a sequence
    of small centred cards rather than a wizard with a sidebar. It STARTS ITSELF a minute or two
    into the live session, so there is no icon to find:

        language -> region -> keyboard -> input language -> install type
        -> select a drive -> account -> password -> encryption -> (installing) -> done

    EIGHT OF THOSE TEN ARE TWO-STEP: selecting a row and pressing `Select`, or filling a card and
    pressing `Next`. The `Select`/`Next` pill sits at the card's bottom-right, and ITS POSITION IS
    THE SAME ON EVERY PAGE - (1344,692) at 1920x1080 - which is what makes this leg simple.

= TWO PAGES THAT LOOK FINISHED AND ARE NOT ===========================================

    1. THE INSTALL-TYPE PAGE'S PILL IS GREY UNTIL A ROW IS CLICKED. MEASURED: `Clean Install` is
       the first row and is highlighted, but the pill reads `Next` and does nothing until the row
       itself is clicked - after which it becomes a green `Clean Install`. The same lesson as every
       other list in this repository.

    2. THE DRIVE PAGE'S ONLY ROW IS NOT SELECTED EITHER, and its pill reads `Erase and Install` in
       RED only once the drive is chosen. MEASURED: the row reports `VirtIO Block Device / vda
       128.0 GB`, which is the chance to confirm the disk size the stage created.

= THE ACCOUNT IS TWO CARDS, NOT ONE ==================================================

    `Create User Account` asks for the full name and the login name; its `Next` opens a SECOND card
    with the two password boxes, and that card's `Next` is what continues. MEASURED: a leg that
    typed four fields on the first card put the passwords into nothing.

= THE PASSWORD WARNING IS NOT A GATE =================================================

    MEASURED: `The password is shorter than 8 characters` appears beside the boxes for `admin1`
    and the pill stays green. The password is `admin1`, as on every other leg.

= THE END IS A PICTURE ===============================================================

    The install finishes on `Continue Setting Up` with `Restart Device` and `Shut Down` beside it -
    a still page, so the disk's own growth is not needed to recognise it.

= A PAGE IS A PICTURE ================================================================

    Over (510,125)-(1410,640): the same page differs by 0.0000 and the closest two different pages
    by 0.0367.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

# THE RULES EVERY LEG SHARES LIVE IN lib/walk.py - one copy, imported here.
import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402


BOOT_BUDGET = 15 * 60
FIRST_PAGE_BUDGET = 10 * 60
PAGE_BUDGET = 120
INSTALL_BUDGET = 50 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

PAGE_RECT = (510, 125, 1410, 640)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE ONE PILL, ON EVERY CARD. MEASURED at 1920x1080.
SELECT = (1344, 692)
# THE INSTALL-TYPE PAGE'S FIRST ROW (`Clean Install`), and the drive page's only row.
CLEAN_INSTALL_ROW = (1050, 356)
DRIVE_ROW = (1141, 424)
# THE ACCOUNT CARD'S FIRST FIELD; the login name is reached by Tab from it.
FULL_NAME_FIELD = (1030, 393)
# THE PASSWORD CARD'S FIRST BOX; the confirmation is reached by Tab.
PASSWORD_FIELD = (1177, 415)
# THE ENCRYPTION PAGE'S `Don't Encrypt`, which is the left of its three buttons.
DONT_ENCRYPT = (1036, 692)


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA."""
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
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
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0" % iso,
        "-device", "ide-cd,drive=media0,bootindex=0",
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=1",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


# = THIS CARD'S LIST DECIDES ITS OWN HEIGHT, SO THE CARD MOVES BY A PIXEL OR TWO ========
#
# MEASURED on the frames this leg has left behind, after a first reading of them was wrong:
# `/tmp/ev_p` - which this file had taken to be a popos frame - is A pearOS DESKTOP, so the
# "width 640 -> 916" recorded earlier was not this installer at all. The two real popos
# language frames are 1741 and 1737 pixels wide and 698 and 696 tall: THE CARD IS STABLE.
#
# What does move is the LIST. MEASURED: one frame drew 157 text rows and the other 154, with
# the bottom of the list FIXED at y 1045 and the top moving - so the card's bottom edge stays
# put and its top edge follows the number of rows. Compared where they stand, the same page
# scores 0.0422; compared two pixels up, 0.0001.
#
# THAT IS THE WHOLE DIFFERENCE, and it is why this leg kept failing against a picture that was
# right to the pixel. The comparator looks one step up and one step down and takes the best,
# which is the same range the measurement covered. IT IS NOT A LOOSER THRESHOLD: a picture that
# matches nothing still scores exactly what it scored.
SHIFT = 2


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    The picture is compared at FIVE vertical positions - the nominal rectangle and two pixels
    above and below it - and the closest is the answer. `SHIFT = 2` means two pixels, so the
    loop runs -2, -1, 0, +1, +2. See the note above for the measurement that made it necessary:
    the same page scored 0.0422 in place and 0.0001 two pixels up.
    """
    import numpy as np
    from PIL import Image

    reference = str(STEPS / ("reference/page-%s.png" % name))
    here = frame.image.convert("L")
    there = Image.open(reference).convert("L")
    x1, y1, x2, y2 = PAGE_RECT
    want = np.asarray(there.crop((x1, y1, x2, y2)), dtype=np.float64)
    best = 9.9
    for dy in range(-SHIFT, SHIFT + 1):
        box = (x1, y1 + dy, x2, y2 + dy)
        if box[1] < 0 or box[3] > here.height:
            continue
        got = np.asarray(here.crop(box), dtype=np.float64)
        if got.shape != want.shape:
            continue
        moved = float((np.abs(got - want) > PIXEL_THRESHOLD * 255.0).mean())
        if moved < best:
            best = moved
    return best






async def select_and_wait(vm, step, name: str, diff, work=None) -> None:
    """Click `Select`, and if the card does not change, click again.

    = MEASURED ON THE POD, AND IT IS WHY THIS EXISTS ==================================

    The whole chain works when nothing is swallowed: `Select` on the language card lands on
    `Keyboard Layout` (0.0003 against its picture), the next lands on `Input Language` (0.0000),
    and so on. MEASURED on run 504e742 IN CI: the fourth card read a constant 0.2139 and the
    uploaded frame is AN EMPTY TEXT EDITOR OVER THE DESKTOP - the installer had lost the screen
    entirely, which is what a click landing outside the card does.

    A click that arrives while a card is still fading in is dropped, and this installer's cards
    are 300 ms animations. So the click is repeated until the NEXT card's picture appears; the
    picture is the proof, and there is no other.
    """
    # = THE CARD IS CHECKED BEFORE ANY EXTRA CLICK, AND THE WAIT IS LONG ENOUGH TO PAINT ==
    #
    # MEASURED on run 46472432043, and the saved frames settle it:
    #
    #     page-keyboard-stuck-1.png   keyboard 0.0013   input-language 0.0846
    #     page-keyboard-best.png      keyboard 0.0843   input-language 0.0010
    #
    # STUCK-1 IS THE KEYBOARD CARD - the first `Select` WORKED. But the probe was 15 seconds and
    # this card takes longer than that to paint on a runner, so the probe timed out, and the
    # SECOND `Select` was pressed on a card that was already the one being waited for - so it
    # moved on to `Input Language`, and from then on the leg waited for a card that had passed.
    #
    # Two changes: THE WAIT IS 60 SECONDS (a runner's card can take most of that), and BEFORE
    # EACH RETRY THE CURRENT FRAME IS CHECKED - if the card has arrived while the last probe was
    # giving up, that counts, and nothing more is pressed.
    for attempt in (1, 2, 3):
        if attempt > 1:
            frame = await vm.screenshot()
            here = await asyncio.to_thread(diff, frame)
            if here <= PAGE_THRESHOLD:
                log_step("  the %s card had already arrived (%.4f) - no further press" % (name, here))
                return
        await vm.click(*SELECT)
        try:
            async with budget(60, "the %s card (attempt %d)" % (name, attempt)) as probe:
                await walk.wait_for_page(probe, vm, name, diff, work)
            return
        except StepTimeout:
            log_step("  the `Select` click did not change the card (attempt %d)" % attempt)
            if work is not None:
                try:
                    stuck = await vm.screenshot()
                    (work / ("page-%s-stuck-%d.png" % (name, attempt))).write_bytes(stuck.png)
                except OSError:
                    pass
    raise SystemExit("three `Select` clicks did not open the %r card" % name)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "popos.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(walk.create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk), str(iso)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    # THIS LEG'S OWN RECORDING, so its reference pictures can be cut from the machine that runs it.
    # See lib/walk.record: only ubuntu recorded before b962207, which is why the other eleven had
    # nothing to re-cut a picture from.
    await walk.record(vm, work)

    try:
        # = THIS INSTALLER STARTS ITSELF =================================================
        #
        # There is no icon and no launcher to find: the live session opens the installer on its
        # own a minute or two in. So the first wait is for the first card, which is a picture.
        # = THE CARD IS FULL-SCREENED BEFORE IT IS PHOTOGRAPHED, NOT AFTER =================
        #
        # MEASURED, four runs of this same page: THE CARD'S WIDTH WAS 640, then 851, 851, 916.
        # A floating card sizes itself from its content, so the same page comes out a different
        # width on every run and no fixed rectangle can describe it - which is why this leg kept
        # "not matching its own picture" while the picture was correct to the pixel.
        #
        # MEASURED BY HAND ON MANJARO, one key at a time, on the same class of window:
        #
        #     meta_l+up    tiles to the TOP HALF (y 0..533), other windows still in the picture
        #     meta_l+pgup  the window covers all 1920x1080 AND THREE SCREENSHOTS SECONDS APART
        #                  DIFFERED BY 0.00000
        #
        # SO THE CARD IS FULL-SCREENED FIRST and only then compared. This installer opens by
        # itself, so there is nothing to click: the desktop is polled until a window is up, the
        # window is given the keyboard, and full-screen is pressed.
        log_step("1 - full-screen the installer, then read its first card")
        async with budget(FIRST_PAGE_BUDGET, "the installer's window") as step:
            # = THE INSTALLER'S WINDOW IS A PICTURE - THE UBUNTU RULE =================
            #
            # This used to poll the frame's brightness until a window was "up" (0.02 lit), then
            # full-screen it. ubuntu measures no light anywhere: it waits for a PICTURE and keeps
            # the pointer moving. The card that follows is this leg's `language` page, so the wait
            # below already answers "is the installer up" - and the full-screen key is pressed on
            # the frame that shows it.
            # = READ, DO NOT CLICK: A CLICK ON THE DESKTOP CENTRE OPENS THINGS ==========
            #
            # This was `while True: await vm.click(960,540)` before every screenshot. The same
            # shape on cachyos opened FIREFOX (run 46476529479: its saved frame is a browser with
            # four tabs), and this leg's own saved frames have shown four stacked text editors
            # over the installer. The centre of a desktop is where icons are.
            #
            # The green build (rev 6909b33, artifact linux-popos 2026-11-30T08:57:43Z) clicked
            # NOTHING here: it read the frame and required the light to pass 0.02 before doing
            # anything. That is restored.
            import io
            import numpy as np
            from PIL import Image
            while True:
                frame = await vm.screenshot()
                lit = await asyncio.to_thread(
                    lambda: float((np.asarray(
                        Image.open(io.BytesIO(frame.png)).convert("L"),
                        dtype=np.uint8) > 140).mean()))
                if frame.width == 1920 and lit > 0.02:
                    score = await asyncio.to_thread(diff_from, frame, "language")
                    if score <= PAGE_THRESHOLD:
                        step.note("the installer's card is up (%.4f differs) - full-screening it"
                                  % score)
                        await vm.key("meta_l+pgup")
                        await asyncio.sleep(4 * SETTLE_SCALE)
                        break
                    step.note("waiting for the installer (%.4f differs)" % score)
                await step.sleep(3)

        async with budget(FIRST_PAGE_BUDGET, "the installer's first card") as step:
            await walk.wait_for_page(step, vm, "language", lambda f: diff_from(f, "language"), work)

        log_step("2 - region (`United States` is already first)")
        async with budget(PAGE_BUDGET, "the region card") as step:
            await select_and_wait(vm, step, "region", lambda f: diff_from(f, "region"), work)

        log_step("3 - keyboard (`English (US)` is already the layout)")
        async with budget(PAGE_BUDGET, "the keyboard card") as step:
            await select_and_wait(vm, step, "keyboard", lambda f: diff_from(f, "keyboard"), work)

        log_step("4 - input language (`Default`)")
        async with budget(PAGE_BUDGET, "the input language card") as step:
            await select_and_wait(vm, step, "input-language", lambda f: diff_from(f, "input-language"), work)

        # = THE INSTALL TYPE: THE PILL IS GREY UNTIL THE ROW IS CLICKED =================
        log_step("5 - install type: click `Clean Install`, THEN its pill")
        async with budget(PAGE_BUDGET, "the install type card") as step:
            await select_and_wait(vm, step, "install-type", lambda f: diff_from(f, "install-type"), work)
        # MEASURED: the first row is highlighted but not SELECTED, and the pill reads `Next` and
        # does nothing until the row is clicked - after which it becomes a green `Clean Install`.
        await vm.click(*CLEAN_INSTALL_ROW)
        await vm.click(*SELECT)

        # = THE DRIVE: ALSO NOT SELECTED UNTIL CLICKED ===================================
        log_step("6 - the drive (`vda 128.0 GB`), then `Erase and Install`")
        async with budget(PAGE_BUDGET, "the drive card") as step:
            await walk.wait_for_page(step, vm, "drive", lambda f: diff_from(f, "drive"), work)
        await vm.click(*DRIVE_ROW)
        await vm.click(*SELECT)

        # = THE ACCOUNT IS TWO CARDS =====================================================
        log_step("7 - account: full name and login name")
        async with budget(PAGE_BUDGET, "the account card") as step:
            await walk.wait_for_page(step, vm, "account", lambda f: diff_from(f, "account"), work)
        await vm.click(*FULL_NAME_FIELD)
        await asyncio.sleep(1 * SETTLE_SCALE)
        # THE WALK CLEARS THIS FIELD TOO: its step is `input text "VM User"` with `clear true`,
        # because this build derives a full name from the login name and a leg that only typed
        # could end with the derived one in front of the typed one.
        await vm.key("ctrl+a")
        await vm.key("backspace")
        await vm.type("VM User")
        await asyncio.sleep(1 * SETTLE_SCALE)
        await vm.key("tab")
        await asyncio.sleep(0.6 * SETTLE_SCALE)
        await vm.key("ctrl+a")
        await vm.key("backspace")
        await vm.type(user)
        await asyncio.sleep(1.2 * SETTLE_SCALE)
        await vm.click(*SELECT)

        log_step("8 - password: the SECOND card, with its two boxes")
        async with budget(PAGE_BUDGET, "the password card") as step:
            await walk.wait_for_page(step, vm, "password", lambda f: diff_from(f, "password"), work)
        await vm.click(*PASSWORD_FIELD)
        await asyncio.sleep(1 * SETTLE_SCALE)
        await vm.key("ctrl+a")
        await vm.key("backspace")
        await vm.type(password)
        await asyncio.sleep(1 * SETTLE_SCALE)
        await vm.key("tab")
        await asyncio.sleep(0.6 * SETTLE_SCALE)
        await vm.key("ctrl+a")
        await vm.key("backspace")
        await vm.type(password)
        await asyncio.sleep(1.2 * SETTLE_SCALE)
        # THE SHORT-PASSWORD WARNING IS NOT A GATE: MEASURED, the pill stays green and the install
        # goes on.
        await vm.click(*SELECT)

        log_step("9 - encryption: `Don't Encrypt`")
        async with budget(PAGE_BUDGET, "the encryption card") as step:
            await walk.wait_for_page(step, vm, "encryption", lambda f: diff_from(f, "encryption"), work)
        await vm.click(*DONT_ENCRYPT)

        log_step("10 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the done card") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(20)
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: DONE (%.4f)" % (rounds * 20 / 60.0, score))
                # A FRAME THAT LOOKS FINISHED ON AN UNWRITTEN DISK IS NOT A FINISHED INSTALL.
                # MEASURED on runs 46347168775 and 46347207905: both reported
                # `INSTALLATION COMPLETE (0.0000)` at TWO AND SEVEN MINUTES, and the publish
                # step then refused the disk - `allocates 0 MiB, below the 512 MiB floor` -
                # because nothing had been written yet. The picture still decides; this only
                # asks whether the install can be over, and uses the same floor the publish
                # step enforces, so a leg that passes here cannot fail there.
                written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                if written < 512:
                    step.note("the frame looks finished but the disk has only %d MiB written"
                              % written)
                    await step.sleep(15)
                    continue
                # = AND A MATCHING PICTURE ON A WRITTEN DISK *IS* THE END ===================
                #
                # MEASURED on 46364897023: this loop printed `DONE (0.0001)` NINE TIMES and
                # never left, because the only `break` in it sat after a `continue` and could
                # never run. The done card had been on screen from minute 11.3; the leg went on
                # polling until its budget, and the comparison then read a blanked screen.
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: the install is over (%.4f) and the disk has %d MiB"
                              % (rounds * 20 / 60.0, score, written))
                    break
                step.note("minute %.1f: not done yet (%.4f)" % (rounds * 20 / 60.0, score))
                if work is not None:
                    try:
                        (work / "page-complete-failing.png").write_bytes(frame.png)
                    except OSError:
                        pass

        await asyncio.sleep(25 * SETTLE_SCALE)
    finally:
        await vm.stop()

    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit(
            "the disk allocates only %d MiB after the install - the installer never wrote to it, "
            "so a click did not reach its disk (the last logged step is the one to read)"
            % size_mib)

    log_step("publish the disk as it is", "sparse raw, no conversion")
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB allocated"
             % (out.name, AsyncEasyVM.allocated_bytes(str(out)) / 2**20))


