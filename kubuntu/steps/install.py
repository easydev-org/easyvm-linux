#!/usr/bin/env python3
"""kubuntu — the Calamares walk, driven by PIXELS, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    Kubuntu opens on a LAUNCHER - a small window with `Try Kubuntu` and `Install Kubuntu` -
    and Calamares follows. The wizard is eight pages:

        Welcome -> Location -> Keyboard -> Customize -> Partitions -> Users
                -> Summary -> (confirm) -> Install -> Finish

    `Customize` is Kubuntu's own page: an installation mode (Full / Normal / Minimal), a
    `Download and install updates` box, and a list of third-party packages. MEASURED: it
    arrives with Normal Installation selected and every box UNTICKED, which is what this stage
    wants - a CI runner has no network to fetch updates from.

= THE TWO CLICKS THAT COST THE MOST ==================================================

    1. THE INSTALL BUTTON RAISES A CONFIRMATION. MEASURED: pressing `Install` on Summary opens
       `Continue with Installation?` - "The Kubuntu installer is about to make changes to your
       disk... You will not be able to undo these changes." - with `Install Now` at (1060,537).
       A leg that pressed Install and waited for the disk sat at 0 MiB; the disk only started
       writing after `Install Now`.

    2. THE ACCOUNT FIELDS ARE LEFT-ALIGNED IN THE CONTENT AREA, NOT UNDER THEIR LABELS. MEASURED:
       the boxes start at x=196 and are 196 wide, so their centre is x=294 - a first pass that
       clicked x=400 put every value one field too high.

= A PAGE IS A PICTURE ================================================================

    WHOLE-FRAME COMPARISON, over (0,40)-(1900,1060). This is the one leg where the DIALOG is not
    the right rectangle: Kubuntu's installer fills the screen edge to edge, so the whole frame
    minus the top strip is the picture - and the sidebar is part of it, which is what separates
    the wizard's later pages. MEASURED across these nine pages: the same page differs by 0.0000
    and the closest two different pages by 0.0156 (Complete vs Users, where both are almost
    entirely blank).

= THE TIME ZONE IS THE INSTALLER'S OWN (Asia/Tokyo, measured). NO TERMINAL IS OPENED. ======
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

BOOT_BUDGET = 15 * 60
FIRST_PAGE_BUDGET = 10 * 60
PAGE_BUDGET = 120
# MEASURED: about seven minutes of copying and three of post-install on this machine.
INSTALL_BUDGET = 45 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# THE CONTENT AREA, NOT THE WHOLE FRAME. MEASURED: over (0,40)-(1900,1060) the Complete page and
# the Users page differ by only 0.0156 - both are almost entirely blank below the sidebar - and a
# CI runner's font rendering closed that to under 0.01. Over (0,200)-(1900,620) the same pair
# differs by 0.0254, because that is where each page's own text and fields actually live.
PAGE_RECT = (0, 200, 1900, 620)
# THE SUMMARY PAGE GETS ITS OWN BAND, AND THE MEASUREMENT IS WHY. Its content is long and it
# SCROLLS, so the lower two-thirds of the page is at a different offset on a runner than in the
# picture - MEASURED on run 46308535521: reached at 0.0282 and never lower. What does not move is
# the title and the first lines under it, which is where its own differences live (rows 342-361
# against the Users page). Over (0,250)-(1900,500) the closest two different pages differ by
# 0.0157.
# THE SUMMARY PAGE IS JUDGED BY ITS SIDEBAR, AND THE MEASUREMENT IS WHY.
#
# MEASURED on run 46315773722: the page was reached (0.0285 of the CONTENT differed) and the failing
# frame was 122,004 bytes against the reference's 121,480 - the same page, not a black one. What
# differed was the TEXT: this leg's reference was cut from a frame taken BEFORE the numbers/dates
# locale was made English, so its Location block still reads `日本語 (日本)` while the runner's page
# reads `American English (United States)`. A content comparison can never accept that, and the
# right answer is not a looser threshold but a region the locale does not touch.
#
# THE SIDEBAR IS THAT REGION. It names the step and highlights it, it is not scrolled, and over
# (0,60)-(200,620) the summary page differs from EVERY other page by 0.141 or more.
#
# IT DOES NOT TELL SUMMARY FROM THE CONFIRMATION, and the measurement says why: the confirmation is
# a MODAL DRAWN ON TOP OF THE SUMMARY PAGE, so outside the dialog the two frames are the same
# picture and compare at 0.0000. THAT IS FINE HERE BECAUSE OF THE ORDER: summary is waited for
# BEFORE `Install` is pressed, and the dialog cannot exist until it is. The confirmation is then
# recognised over ITS OWN box, where it differs from the summary beneath it by 0.0579.
SUMMARY_RECT = (0, 60, 200, 620)

# AND THE CONFIRMATION IS COMPARED OVER THE DIALOG'S OWN BOX.
#
# MEASURED on run 46319596293: summary passed (the sidebar rule fixed it) and the confirmation then
# sat at 0.0256. The dialog covers a small rectangle in the middle of the summary page, so a
# comparison over anything wider is dominated by the PAGE BENEATH IT - and that page carries the
# same Japanese locale line the summary did.
#
# Over the dialog's own box, (700,410)-(1200,552), the confirmation differs from every other page by
# 0.105 or more, and from the summary beneath it by 0.3035 - because inside that box, the dialog is
# all there is.
CONFIRM_RECT = (700, 410, 1200, 552)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE LAUNCHER. `Install Kubuntu` is the right-hand tile.
INSTALL_KUBUNTU = (1329, 844)
# THE WIZARD'S BUTTONS, bottom-right, at (1770,1055). Summary's `Install` is a few pixels above
# and to the right at (1778,1048) - MEASURED by cropping the button row.
NEXT = (1770, 1055)
SUMMARY_INSTALL = (1778, 1048)
# THE CONFIRMATION'S OWN BUTTON.
INSTALL_NOW = (1060, 537)

# THE PARTITIONS PAGE: the `Erase disk` radio, at the far left of the content area.
ERASE_DISK_RADIO = (223, 58)

# THE USERS PAGE. The boxes are LEFT-ALIGNED at x 196..392, so their centre is x 294 - MEASURED
# off the frame, and the y of each is the box's own middle:
#
#     Your Full Name       y 52
#     login                y 119
#     Computer Name        y 189
#     Password             y 257
#     Repeat Password      y 257, at x 410
#     [ ] Log in automatically   (203, 292)
USERS_FIELDS = (
    ("full name", (294, 52), "VM User"),
    ("login", (294, 119), "{user}"),
    ("computer name", (294, 189), "{user}-desktop"),
    ("password", (294, 257), "{password}"),
    ("repeat password", (410, 257), "{password}"),
)
AUTOLOGIN = (203, 292)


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



def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    if name == "summary":
        rect = SUMMARY_RECT
    elif name == "confirm":
        rect = CONFIRM_RECT
    else:
        rect = PAGE_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE, printing the difference on every poll."""
    while True:
        # THE POINTER MOVES ON EVERY ROUND, SO THE SESSION CANNOT BLANK WHILE A PAGE IS WAITED FOR.
        #
        # MEASURED on pearos run 46426659587: its first-page wait read a constant 0.0560 for the
        # whole 900-second budget and the frame it uploaded had a MEAN OF 0.1 - a completely black
        # screen. A blanked session draws no page, so no picture can match it however long the wait
        # runs; the number is a comparison against nothing.
        #
        # THIS IS UBUNTU'S OWN RULE, taken from its install loop: "keep the screensaver away (a
        # blank is a still frame)". The click lands at the bottom of the screen, under every panel
        # and button of every installer here, so it cannot press anything. ubuntu did it in one
        # place only; here it is in the wait itself, so every page of every leg gets it.
        await vm.click(960, 1050)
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
    await vm.click(*point)
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("ctrl+a")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.key("backspace")
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.type(text)
    await asyncio.sleep(1.2 * SETTLE_SCALE)


async def click_at(vm: AsyncEasyVM, point, settle: float = 1.0) -> None:
    await vm.click(*point)
    await asyncio.sleep(settle * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "kubuntu.iso"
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
        # = THE LAUNCHER, WHICH IS NOT A WIZARD PAGE =====================================
        #
        # Kubuntu's medium boots to a small window with `Try Kubuntu` and `Install Kubuntu`, so
        # the first thing this leg does is press the second one. MEASURED: the window appears
        # about ninety seconds after qemu answers.
        log_step("the launcher - Install Kubuntu")
        # = "IT STOPPED MOVING" IS NOT "THE LAUNCHER IS UP" ==============================
        #
        # MEASURED on run 46299145964: this step waited for a frame that had stopped changing and
        # the run failed with `waiting for 'welcome' (0.9923)` - the frame it settled on was BLACK.
        # A booting kernel draws nothing, and a still black screen satisfies "stopped moving"
        # perfectly. The launcher has a bright logo and two large tiles; a black frame does not.
        #
        # SO THE LAUNCHER IS RECOGNISED BY ITS OWN LIGHT. MEASURED on the real frame: the launcher
        # fills most of the screen with a dark navy panel and a white wordmark, so the fraction of
        # pixels brighter than 200 is around 1-2%; a black boot screen is under 0.1%.
        # = THE LAUNCHER IS A PICTURE, LIKE EVERY OTHER PAGE - THE UBUNTU RULE ============
        #
        # This used to poll the frame's brightness until it held above 0.006 for three reads,
        # because the launcher "is dark with a white wordmark" and a black screen is darker
        # still. ubuntu measures no light anywhere: it waits for a PICTURE and keeps the pointer
        # moving so the session cannot blank. This leg already carries `launcher.png`, taken on
        # this installer, so that is what is waited for now.
        async with budget(FIRST_PAGE_BUDGET, "the launcher") as step:
            while True:
                await vm.click(960, 540)          # keep the screensaver away
                frame = await vm.screenshot()
                if frame.width == 1920:
                    score = await asyncio.to_thread(
                        lambda: frame.differs_from(str(STEPS / "reference/launcher.png"),
                                                   (0, 0, 1920, 1080), threshold=PIXEL_THRESHOLD))
                    if score <= PAGE_THRESHOLD:
                        step.note("the launcher is up (%.4f differs)" % score)
                        break
                    step.note("waiting for the launcher (%.4f differs)" % score)
                await step.sleep(3)
        # AND THE CLICK IS PROVEN BY THE WIZARD: a launcher click that missed leaves the launcher
        # up, and the wait for `welcome` is what says so.
        # THE CLICK IS RETRIED, BECAUSE THE LAUNCHER MAY NOT HAVE ACCEPTED IT.
        #
        # MEASURED on run 46304164027: after the click the frame went to 0.9943 (black) and STAYED
        # there for the whole ten-minute budget - the launcher had gone but Calamares had not
        # started, which is what a click landing during the launcher's own fade-out looks like. Two
        # more attempts, each followed by a short wait for the wizard's first page, cost ninety
        # seconds when the first one works and save the leg when it does not.
        log_step("1 - welcome")
        # = INSTALL KUBUNTU IS CLICKED, THEN THE WIZARD IS WAITED FOR - IN THAT ORDER =====
        #
        # MEASURED on run 46371785977's own log: every attempt printed "no wizard after attempt 1",
        # because THE FIRST ATTEMPT CLICKED NOTHING - the click sat inside `if attempt > 1`, so the
        # loop's first pass only waited. The launcher was up and answered a click perfectly well on
        # attempts 2 and 3; the leg simply never asked on 1.
        #
        # ubuntu's order is the one that works: click the thing that opens the next page, THEN wait
        # for that page's picture. The retry is kept for a click that lands while the launcher is
        # still fading out, but the FIRST attempt now clicks too.
        welcome = False
        for attempt in (1, 2, 3):
            if attempt > 1:
                log_step("  the wizard has not appeared; clicking Install Kubuntu again "
                         "(attempt %d)" % attempt)
            await click_at(vm, INSTALL_KUBUNTU)
            try:
                async with budget(180, "the installer's first page (attempt %d)" % attempt) as step:
                    await wait_for_page(step, vm, "welcome", work)
                welcome = True
                break
            except StepTimeout:
                log_step("  no wizard after attempt %d" % attempt)
        if not welcome:
            raise SystemExit("the Kubuntu installer never opened; the launcher's own click may "
                             "have landed while it was fading out")

        log_step("2 - location (the installer's own zone)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await click_at(vm, NEXT)
            await wait_for_page(step, vm, "location", work)

        log_step("3 - keyboard (English (US)/Default)")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await click_at(vm, NEXT)
            await wait_for_page(step, vm, "keyboard", work)

        # = CUSTOMIZE: THE INSTALLER'S OWN DEFAULTS ARE THE RIGHT ANSWER =================
        #
        # MEASURED: Normal Installation is selected, `Download and install updates` is UNTICKED and
        # every third-party package is unticked. A CI runner has no network, so a leg that ticked
        # the updates box would wait for a mirror - and one that left it unticked does nothing here.
        log_step("4 - customize (normal install, no updates, no extras - the installer's defaults)")
        async with budget(PAGE_BUDGET, "the customize page") as step:
            await click_at(vm, NEXT)
            await wait_for_page(step, vm, "customize", work)
        await click_at(vm, NEXT)

        log_step("5 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await wait_for_page(step, vm, "partitions", work)
        # THE RADIO IS AT THE FAR LEFT OF THE CONTENT AREA, and clicking the row's icon or its text
        # does not select it.
        await click_at(vm, ERASE_DISK_RADIO, settle=2.0)
        await click_at(vm, NEXT)

        log_step("6 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await wait_for_page(step, vm, "users", work)
        for label, point, value in USERS_FIELDS:
            text = value.format(user=user, password=password)
            log_step("  users - %s at %r" % (label, point))
            await type_into(vm, point, text)
        # AUTOLOGIN: measured on the published disk, this is what makes it boot to a desktop.
        log_step("  users - autologin at %r" % (AUTOLOGIN,))
        await vm.click(*AUTOLOGIN)
        await asyncio.sleep(1.0 * SETTLE_SCALE)
        await click_at(vm, NEXT)

        log_step("7 - summary: `Install`, then the confirmation's own `Install Now`")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await wait_for_page(step, vm, "summary", work)
        await click_at(vm, SUMMARY_INSTALL, settle=2.0)
        # THE CONFIRMATION IS A MODAL AND ITS BUTTON IS NOT THE PAGE'S. MEASURED: the disk stays at
        # 0 MiB until `Install Now` is pressed, however long the leg waits after `Install`.
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await wait_for_page(step, vm, "confirm", work)
        await click_at(vm, INSTALL_NOW, settle=2.0)

        log_step("8 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches All done") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(20)
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: ALL DONE (%.4f)" % (rounds * 20 / 60.0, score))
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


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))