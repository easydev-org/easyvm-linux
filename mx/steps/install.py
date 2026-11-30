#!/usr/bin/env python3
"""mx — the MX Linux installer, driven by PIXELS, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    MX Linux ships the MX Installer: a Qt wizard on a live Xfce desktop. It is NOT Calamares and
    NOT Ubiquity, and it has TWO properties that shape this file:

        1. THE WIZARD PAUSES AND ASKS. Its progress bar says `Paused for required operator input`
           at three points - swap, computer identity, localization and the account - and each one
           is a page with a `Next` that must be pressed. A leg that watched only the progress bar
           would sit at "38%" while a whole page waited behind it.
        2. IT IS ONE LONG PROCESS. There is no "install now" that returns; the same window goes
           from Terms of Use to Installation complete, and the disk grows throughout.

= THE PAGES, IN THE ORDER A HAND RUN SAW THEM ========================================

    terms -> install-type -> confirmation -> (installing) -> swap -> identity
          -> localization -> account -> complete

    THE THREE MIDDLE PAGES ARRIVE AFTER THE COPYING HAS BEGUN, which is why the disk is watched
    separately from the pages: the wizard's own order is not the disk's order.

= A PAGE IS A PICTURE, AS IN ubuntu'S LEG ============================================

    Whole-dialog comparison over (314,190)-(1578,932), threshold 0.01. MEASURED across these eight
    pages: the same page differs by 0.0000 and the closest two different pages by 0.0378.

= NO TERMINAL, AND THE TIME ZONE IS THE INSTALLER'S OWN ==============================

    The localization page arrives on `United States - American English` / `America / New York`
    from the installer's own default; nothing here changes it.

= AUTOLOGIN IS TICKED, AND THAT IS A MEASUREMENT =====================================

    MEASURED on the published disk: with `Autologin` ticked the machine boots straight to the
    desktop; and the welcome dialog it lands on has NO `Install MX Linux` button, which is how a
    person can tell an installed system from the live session.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE.
STEPS = pathlib.Path(__file__).resolve().parent

# = THE TIMINGS =======================================================================
#
# THE GRUB MENU COUNTS DOWN IN ONE SECOND and its highlighted row is NOT the live session - it is
# `Language - Keyboard - Timezone`. MEASURED: the live entry is the second row, so this file sends
# two `up` before Return. The keys also STOP the countdown, which is why they are sent at once.
BOOT_BUDGET = 15 * 60
FIRST_PAGE_BUDGET = 10 * 60
PAGE_BUDGET = 120
# THE INSTALL. MEASURED on the local pod: copying finished about six minutes in, then the three
# paused pages, then initramfs - about twelve minutes end to end.
INSTALL_BUDGET = 90 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = THE TOP 110 PIXELS ARE THE INSTALLER'S PROGRESS BAR, AND THE PROGRESS BAR MOVES ==========
#
# THIS INSTALLER PAUSES FOR INPUT WHILE IT WORKS, so its pages are pictures of an install in
# progress: MEASURED on run 46371772899, at the `swap` page it was ALREADY 46% THROUGH
# `Copying new system`. The uploaded frame and this leg's `page-swap.png` differ by 0.0105 over
# (314,190)-(1578,932) - one two-thousandth over the threshold - AND THE DIFFERENCE IS ENTIRELY
# IN ROWS 258..285: the `Installation in progress` strip, whose fill width is the percentage.
# Everything below it is identical.
#
# THAT MAKES THE STRIP A PART OF THE PICTURE THAT CAN NEVER MATCH, for any captured frame: the
# bar is the installer's own state, not the page's content, and it moves between any two
# moments. It is not that these pictures are the wrong moment - a pause page IS the moment it
# appears - it is that the bar is not the page.
#
# So the comparison starts below it. MEASURED from row 300 down: the same real frame matches its
# picture at 0.0000, and the closest two different pages of this leg are 0.0307 apart.
PAGE_RECT = (314, 300, 1578, 932)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WIZARD'S OWN BUTTONS, at the places this installer draws them.
NEXT = (1477, 885)
START = (1477, 885)          # the confirmation page's button, same place
FINISH = (1477, 893)
# THE ACCOUNT PAGE'S THREE FIELDS, MEASURED off the frame:
#
#     Default user login name    y 346
#     Default user password      y 394
#     Confirm user password      y 430
#
# AND `Autologin` at (701,557), which is why the published disk boots to a desktop.
# = EVERY ONE OF THESE IS THE CENTRE OF ITS BOX, MEASURED ON THE PICTURE =====================
#
# THE OLD VALUES WERE 17 TO 18 PIXELS OUT ON THREE OF THEM, and the frame from run 46399071857
# shows what that costs:
#
#     Default user login name:  admin1        <- the PASSWORD, in the login box
#     Default user password:    (empty)
#     Confirm user password:    (empty)
#
# A click that misses a field leaves the PREVIOUS one focused, so every subsequent `type` lands
# in it: `vmuser`, then `admin1`, `admin1`, `admin1` all went into the login box, and the
# installer then asked `You did not provide a passphrase for admin1` because that really was the
# user name it had been given.
#
# MEASURED off `page-account.png` by scanning the column at x=1200 for the light boxes:
#
#     login name        y 330..354   centre 342
#     user password     y 365..389   centre 377
#     confirm password  y 400..424   centre 412
#     root password     y 471..495   centre 483
#     confirm root      y 506..530   centre 518
#
# The boxes run from x 870 to 1545, so x=1209 - the column the old values used - is inside all
# of them; it was the ROWS that were wrong.
ACCOUNT_FIELDS = (
    ("login name", (1209, 342), "vmuser"),
    ("password", (1209, 377), "admin1"),
    ("confirm password", (1209, 412), "admin1"),
    ("root password", (1209, 483), "admin1"),
    ("confirm root password", (1209, 518), "admin1"),
)
AUTOLOGIN = (701, 557)

# THE LIVE DESKTOP'S WELCOME WINDOW, whose `Install MX Linux` button is the first tile.
INSTALL_MX = (726, 402)


def _bright_fraction(frame) -> float:
    """The fraction of a frame brighter than 200/255 - to tell a drawn screen from black.

    = WHY THE INSTALL WAIT NEEDS THIS ==================================================

    MEASURED on popos run 46364897023: its done-card comparison read 0.0001 for three minutes
    and then 0.9888, because the session blanked and a black frame matches no page. A reading
    taken from a dark screen is not evidence about a page in either direction, so the install
    wait refuses to compare one and keeps polling.
    """
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 200).mean())


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA.

    NO `-display none`: the guest then declines 1920x1080 and every coordinate here is wrong.
    """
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


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECT, threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE, printing the difference on every poll."""
    while True:
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differs)" % (name, score))
            return
        step.note("waiting for %r (%.4f of the dialog differs)" % (name, score))
        if work is not None:
            try:
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(poll)


async def type_into(vm: AsyncEasyVM, point: tuple[int, int], text: str) -> None:
    """Click a field, clear it, then type.

    THE CLEAR MATTERS HERE TOO: this page's login name arrives pre-filled on some builds of the
    installer, and a typed name appended to it produced `vmuserusername` on the first pass.
    """
    await vm.click(*point)
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("ctrl+a")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("backspace")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.type(text)
    await asyncio.sleep(1.2 * SETTLE_SCALE)


async def click_next(vm: AsyncEasyVM, point=NEXT) -> None:
    """Press Next and CONFIRM that the page changed, up to three times.

    = "CLICKED" IS NOT "MOVED", AND THIS LEG PAID FOR THAT ==============================

    This used to click once and sleep a second. MEASURED on run 46381859168: the account page was
    reached at 0.0096 (its own picture is a picture of INSTALLATION IN PROGRESS, not of the empty
    form - see the note there), the fields were typed, `Next` was pressed, and the screen NEVER
    CHANGED. The leg then waited fifty minutes for `Installation complete` at a constant 0.1844,
    which is the frame it had been on since the click.

    A click that lands nowhere and a click that lands are indistinguishable from the caller's
    side unless the caller LOOKS. This looks: it takes the frame before the click, presses, and
    checks that the window has moved before returning. If it has not, it presses again - a
    button that is disabled on the first press (because a field was still settling) is enabled by
    the second, and one that was already handled simply shows a changed page.
    """
    previous = await vm.screenshot()
    for attempt in (1, 2, 3):
        await vm.click(*point)
        await asyncio.sleep(1.5 * SETTLE_SCALE)
        now = await vm.screenshot()
        moved = await asyncio.to_thread(
            lambda: now.differs_from_frame(previous, PAGE_RECT, threshold=PIXEL_THRESHOLD))
        if moved > PAGE_THRESHOLD:
            return
        log_step("  the page did not change after Next (attempt %d, %.4f)" % (attempt, moved))
        previous = now


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "mx.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk), str(iso)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")

    try:
        # = THE BOOT MENU, WHICH COUNTS DOWN IN ONE SECOND ==============================
        #
        # THE HIGHLIGHTED ROW IS NOT THE LIVE SESSION. MEASURED: it is
        # `Language - Keyboard - Timezone`, and the live entry is two rows up. The keys also STOP
        # the countdown, so two `up` and a Return is what boots the session rather than letting the
        # menu choose the language panel.
        log_step("the boot menu - two up, then Return")
        await asyncio.sleep(8 * SETTLE_SCALE)
        for _ in range(2):
            await vm.key("up")
            await asyncio.sleep(0.8 * SETTLE_SCALE)
        await vm.key("ret")

        # = THE LIVE DESKTOP, THEN ITS WELCOME WINDOW ==================================
        #
        # The mode is not the desktop: this waits for a 1920x1080 frame AND for the frame to stop
        # moving, the same rule mint's leg learned the hard way.
        log_step("wait for the live desktop at 1920x1080, and for it to stop drawing")
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            while True:
                st = await vm.state()
                frame = st.get("frame") or {}
                if frame.get("width") == 1920 and frame.get("height") == 1080:
                    step.note("the frame is 1920x1080")
                    break
                step.note("the frame is %sx%s" % (frame.get("width"), frame.get("height")))
                await step.sleep(5)
        async with budget(90, "the desktop to stop drawing") as step:
            steady, previous = 0, None
            while steady < 3:
                frame = await vm.screenshot()
                if previous is not None:
                    moved = await asyncio.to_thread(
                        lambda: frame.differs_from_frame(previous, PAGE_RECT,
                                                         threshold=PIXEL_THRESHOLD))
                    if moved <= PAGE_THRESHOLD:
                        steady += 1
                        step.note("the desktop is still (%d/3)" % steady)
                    else:
                        steady = 0
                        step.note("still drawing (%.4f)" % moved)
                previous = frame
                await step.sleep(3)

        # THE WELCOME WINDOW opens by itself and carries `Install MX Linux` as its first tile.
        log_step("open the installer from the welcome window at %r" % (INSTALL_MX,))
        await vm.click(*INSTALL_MX)

        log_step("1 - terms of use")
        async with budget(FIRST_PAGE_BUDGET, "the terms page") as step:
            await wait_for_page(step, vm, "terms", work)

        log_step("2 - installation type (the whole disk, the installer's own default)")
        async with budget(PAGE_BUDGET, "the installation type page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "install-type", work)

        log_step("3 - installation confirmation")
        async with budget(PAGE_BUDGET, "the confirmation page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "confirmation", work)

        # = THE COPYING BEGINS HERE, AND THE WIZARD PAUSES THREE TIMES INSIDE IT =======
        #
        # `Start` on the confirmation page is what writes the disk. The pages after it - swap,
        # identity, localization, account - are drawn OVER a progress bar that says
        # `Paused for required operator input`, so the disk stops growing while each waits. That is
        # why the disk cannot be the progress signal on its own: the pages are.
        log_step("4 - start the install, and answer each page it pauses on")
        await click_next(vm, START)

        for n, page in enumerate(("swap", "identity", "localization"), 5):
            log_step("%d - %s" % (n, page))
            async with budget(PAGE_BUDGET, "the %s page" % page) as step:
                await wait_for_page(step, vm, page, work)
            await click_next(vm)

        log_step("8 - the account")
        async with budget(PAGE_BUDGET, "the account page") as step:
            await wait_for_page(step, vm, "account", work)
        for label, point, _ in ACCOUNT_FIELDS:
            value = user if "login" in label else password
            log_step("  account - %s at %r" % (label, point))
            await type_into(vm, point, value)
        # AUTOLOGIN: measured on the published disk, this is what makes it boot to a desktop
        # instead of a login prompt.
        log_step("  account - autologin at %r" % (AUTOLOGIN,))
        await vm.click(*AUTOLOGIN)

        log_step("9 - finish the account page, then wait for Installation complete")
        await click_next(vm)

        async with budget(INSTALL_BUDGET, "the install reaches Installation complete") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(15)
                # KEEP THE DISPLAY AWAKE, always before the shot that reads it. A blanked screen
                # draws nothing and a picture of nothing cannot match a page - MEASURED on this
                # leg's own pod, where the frame after an install was a LOCK SCREEN with a clock.
                await vm.click(700, 400)
                await vm.click(1200, 520)
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: INSTALLATION COMPLETE (%.4f)" % (rounds * 15 / 60.0, score))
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
                # = AND A MATCHING PICTURE ON A WRITTEN DISK IS THE END =====================
                #
                # THERE WAS A `break` HERE THAT COULD NEVER RUN: it sat after a `continue`, so a
                # finished install - picture matched, disk written - fell through to the line
                # below, logged "not done yet", and polled until its budget expired. MEASURED on
                # popos run 46364897023, the same shape: `DONE (0.0001)` nine times and never an
                # exit. The wait ends HERE, where both conditions are known to hold.
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: the install is over (%.4f) and the disk has %d MiB" 
                              % (rounds * 15 / 60.0, score, written))
                    break
                step.note("minute %.1f: not complete yet (%.4f)" % (rounds * 15 / 60.0, score))
                if work is not None:
                    try:
                        (work / "page-complete-failing.png").write_bytes(frame.png)
                    except OSError:
                        pass

        # "COMPLETE" IS NOT "FLUSHED": the installer still has initramfs and the bootloader to
        # finish, and a qemu killed mid-write boots to `grub>`.
        await asyncio.sleep(25 * SETTLE_SCALE)
    finally:
        await vm.stop()

    # THE FLOOR READS ALLOCATED BYTES, because `disk.raw` is sparse: `st_size` is the whole virtual
    # size whether the installer wrote one byte or ten gigabytes.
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


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    # A SPARSE RAW FILE, NOT A QCOW2: a qcow2 on top of the guest's own copy-on-write filesystem is
    # two layers of CoW, and every write is paid for twice.
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))