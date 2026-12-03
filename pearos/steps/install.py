#!/usr/bin/env python3
"""pearos — the pearOS walk, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    pearOS boots to a live desktop with a `pearOS NiceC0re` welcome window. `Install pearOS`
    opens a LANGUAGE page, then a RECOVERY CHOOSER that this medium shares with macOS-like
    installers, and only then Calamares:

        welcome window -> language -> recovery chooser -> Calamares
        (Welcome -> Location -> Keyboard -> Partitions -> Summary -> Install -> Finish)

    The recovery chooser's first row is `Restore from Time Machine` and it ARRIVES HIGHLIGHTED;
    `Install pearOS NiceC0re` must be chosen explicitly before `Continue` will do anything useful.

= THE DISK MUST HAVE A PARTITION TABLE BEFORE THE INSTALLER SEES IT ==================

    MEASURED, twice:

      * with a BLANK disk, Calamares answered `Could not unmount target system. The device 'vda'
        is mounted in the target system.` and the install stopped after 12,448 MiB;
      * with a GPT label written first, the same run wrote the SAME 12,448 MiB and the published
        disk BOOTS to a pearOS desktop - so the warning was the installer's own teardown, not a
        failed install, and the label is what makes that path work at all.

    The label is written here, host-side, before qemu starts: a protective MBR and a primary GPT
    header with an empty entry array. Nothing else is put on the disk - the installer partitions
    it itself.

= A PAGE IS A PICTURE ================================================================

    Over (0,300)-(1920,1000): the same page differs by 0.0000 and the closest two different pages
    by 0.0386. The rectangle starts at y=300 because the desktop's top bar and the installer's own
    menu bar live above it and carry a CLOCK - which changes and would make every page differ
    from its own picture.

= THE END IS A PICTURE, AND THE DISK MUST AGREE =======================================

    `All done.` is waited for as a picture, and then the allocated size is checked: a `done` on a
    disk under 512 MiB means a click never reached the installer's disk.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import struct
import uuid
import zlib

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

STEPS = pathlib.Path(__file__).resolve().parent

# THE RULES EVERY LEG SHARES LIVE IN lib/walk.py - one copy, imported here.
import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402


BOOT_BUDGET = 20 * 60
FIRST_PAGE_BUDGET = 15 * 60
PAGE_BUDGET = 150
INSTALL_BUDGET = 60 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = WHAT A PAGE IS COMPARED OVER, AND WHY IT IS NOT THE WHOLE SCREEN ===================
#
# THIS LEG'S PAGES ARE DARK CARDS ON A BLACK SCREEN. Over (0,300)-(1920,1000) - the whole area
# below the menu bar - a black screen is only 0.0076 from `page-language.png`, UNDER the 0.01
# threshold, so "nothing has been drawn" reads as "the language page is here".
#
# MEASURED, which is the whole argument:
#
#     the language card, faded towards black by  0%   30%   50%   70%   85%  100%
#     difference from the picture, WHOLE SCREEN   0.000 0.002 0.003 0.007 0.008 0.008
#     difference from the picture, CARD RECT      0.000 0.025 0.032 0.078 0.079 0.080
#
# The whole-screen number DOES NOT MOVE as the page disappears, because the dark card fills most
# of it; the card rectangle does. So the comparison is taken over the card ITSELF.
#
# MEASURED over (780,390)-(1140,700): black is 0.0795 away, the nearest OTHER page 0.0329, and
# the card 0.0000 - the separation the threshold needs, in both directions.
#
# This is also the answer to `0.0098` after three arrow presses in run 46491417216 and d9dd999:
# that reading was a screen on its way up (or still blank), not the card, and it could not change
# because the arrow was pressed at nothing.
PAGE_RECT = (780, 390, 1140, 700)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WELCOME WINDOW'S `Install pearOS`, MEASURED off the live frame.
INSTALL_PEAROS = (897, 321)
# THE LANGUAGE PAGE'S ARROW, MEASURED OFF ITS OWN PIXELS ==================================
#
# MEASURED on run 46491417216, where the arrow was pressed three times and the card's picture did
# not change by a single thousandth: `still up (0.0098)` after every press. A click that lands on
# the arrow moves the page; a click that lands beside it changes nothing, and 0.0098 three times
# is that.
#
# MEASURED off `page-language.png`, the arrow's own pixels (level above 40) span x 1331..1353,
# y 837..850 - a right-pointing arrow whose SHAFT is the row at y=844 (x 1331..1353) and whose
# HEAD is the widening rows at y 838..850. The old point, (1340,846), IS PIXEL VALUE 8 (black):
# on the row below the shaft, where only the head reaches, seven pixels short of it.
#
# The centre of the arrow's bounding box is (1342,844), and the shaft's own middle is (1342,844).
LANGUAGE_NEXT = (1342, 844)
# THE RECOVERY CHOOSER: the `Install pearOS NiceC0re` row, then `Continue`.
RECOVERY_ROW = (982, 482)
RECOVERY_CONTINUE = (1179, 797)
# CALAMARES, WHICH IS FULL-SCREEN HERE: Next and Install sit on the bottom bar.
# THE BOTTOM BAR'S PILLS, MEASURED OFF THE REFERENCE FRAMES BY THEIR OWN BORDERS. THE ORDER
# CHANGES FROM PAGE TO PAGE, and that is what went wrong:
#
#     welcome     |   Next 1726..1804  | Cancel 1823..1913 |
#     keyboard    | Back 1641..1719 | Next 1726..1804 | Cancel |
#     partitions  | Back 1641..1719 |            Cancel 1822..1914 |
#     summary     | Back 1632..1710 | Install 1717..1804 | Cancel |
#
# MEASURED on run 46323299008: the click at (1775,933) was meant for Next and, on the WELCOME page,
# where there is no Back pill, it landed on Next's left edge - and Next was DISABLED there anyway,
# because the language combo had not been confirmed. The leg then waited out its budget.
NEXT = (1765, 934)
INSTALL = (1760, 934)
# THE PARTITIONS PAGE'S `Erase disk` RADIO, first of the two.
ERASE_DISK_RADIO = (60, 103)
# THE LOCATION PAGE'S SECOND `Change...`, for the numbers/dates locale.
LOCALE_CHANGE = (1842, 875)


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


# = THIS LEG HAS TWO KINDS OF SCREEN, AND ONE RECTANGLE CANNOT DESCRIBE BOTH ============
#
# MEASURED off its own nine pictures:
#
#     the DARK CARD pages    language, recovery    the card sits at (780,390)-(1140,700)
#                                                  and the rest of the screen is black
#     the CALAMARES pages    welcome, location,    they fill the frame; over the card
#                            keyboard, partitions, rectangle 0.000 of their pixels differ
#                            summary, complete      from EACH OTHER - it is blank there
#
# That is not an opinion: `page-welcome.png` against `page-partitions.png` over the card
# rectangle read 0.0000, so the two pages were indistinguishable, which is why run 46496562688
# waited at `welcome` (0.0271) and could not have done better however long it ran.
#
# So each kind is compared where its own content is. MEASURED over each rectangle:
#
#     CARD pages       black 0.0795   the other card 0.2674
#     CALAMARES pages  black 0.0667   nearest other page 0.0161   (over (0,200)-(1920,1080))
#
# Both are above the 0.01 threshold in both directions, which is what a page test has to be.
CARD_RECT = (780, 390, 1140, 700)

# = THE BOTTOM 120 ROWS ARE THE DOCK, AND THE DOCK MOVES ================================
#
# MEASURED on run 46496562686: of the 57,569 pixels `welcome` differed by, OVER 40,000 WERE BELOW
# y=990 - the dock, whose icons highlight and whose tooltip appears under the pointer. The page
# itself was right; the strip along the bottom edge was not, and it was the largest single block
# of the difference.
#
# The rectangle stops above it. MEASURED at (0,200)-(1920,960), over which the closest two
# CALAMARES pages are welcome/complete at 0.0082 - still separable at the 0.01 threshold - and
# black is 0.0112 or more from every page.
# = THE CALAMARES PAGES ARE COMPARED OVER THE WHOLE FRAME, DOCK AND ALL ABOVE y=1040 ========
#
# MEASURED with the separability check: `complete` and `welcome` read 0.0082 apart over
# (0,200)-(1920,960), UNDER the 0.01 threshold - two Calamares pages that differ only in their
# body text, and that strip cut the body off. Over the full frame above the dock they are 0.0182,
# and every other pair is further still.
#
# THE DOCK IS STILL EXCLUDED (it is below y=1040 and its icons highlight), which is what the
# earlier (0,200)-(1920,960) was for; the fix is only to stop cutting the wizard's own body.
FULL_RECT = (0, 0, 1920, 1040)
CARD_PAGES = ("language", "recovery")

# = THE LOCATION PAGE CARRIES THE RUNNER'S OWN IP-DERIVED ZONE, SO IT IS NOT COMPARED WHOLE ===
# MEASURED on pearos (install runs 47020952532 vs 47024425296, same commit): the SAME reference
# matched the location page at 0.0068 in one run and failed at 0.0235 in the next. The cause is not
# rendering drift but the page's OWN CONTENT: the `Region: ... Zone: ...` row shows the installer's
# AUTO-DETECTED time zone, which follows the observing IP - `Asia / Tokyo` in the pod the reference
# was cut on, `America / Denver` on a GitHub runner. Comparing the whole frame therefore compares a
# value that changes with where the run executes.
#
# The two "The system language will be set to ... Change..." lines are STABLE (always American
# English) and sit at the same rows in both (MEASURED: y 846 and 884 in the reference AND the
# runner). So the location page is compared over those two lines only - everything the page must
# prove, nothing that depends on the IP.
LOCATION_RECT = (0, 828, 1920, 912)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    The rectangle depends on which kind of screen the page is; see CARD_RECT / FULL_RECT /
    LOCATION_RECT for the measurement that says why one is not enough.
    """
    if name == "location":
        rect = LOCATION_RECT
    else:
        rect = CARD_RECT if name in CARD_PAGES else FULL_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)






async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "pearos.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(walk.create_disk, disk, DISK_GB)
    # THE LABEL IS WRITTEN BEFORE QEMU STARTS - see this file's header for the run that needed it.
    await asyncio.to_thread(_write_gpt_label, disk)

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
        # = THE FIRST PAGE IS THE WITNESS - THE UBUNTU RULE ================================
        #
        # There is no separate "is the desktop up yet" gate here. This file used to count bright
        # pixels until the session stopped being black (three reads above 0.004), which is a rule
        # for exactly one moment and cannot be debugged against any picture.
        #
        # ubuntu waits for the installer's FIRST PAGE by the same whole-frame comparison it uses
        # for every other page, and so does this leg now: `welcome` is pearOS's first page.
        # = THE WELCOME WINDOW, AND ITS `Install pearOS` ====================================
        log_step("1 - the welcome window: Install pearOS")
        await asyncio.sleep(8 * SETTLE_SCALE)
        # THE CLICK IS RETRIED: MEASURED on other legs here, a window that is still appearing
        # swallows the first click and nothing starts.
        for attempt in (1, 2, 3):
            if attempt > 1:
                log_step("  the language page has not appeared; clicking Install again (%d)" % attempt)
            await vm.click(*INSTALL_PEAROS)
            try:
                async with budget(120, "the language page (attempt %d)" % attempt) as step:
                    await walk.wait_for_page(step, vm, "language", lambda f: diff_from(f, "language"), work)
                break
            except StepTimeout:
                log_step("  no language page after attempt %d" % attempt)
        else:
            raise SystemExit("the pearOS installer never opened after three clicks")

        # = THE ARROW IS PRESSED ONCE, THEN THE INSTALLER'S OWN LOADING SCREEN IS WAITED OUT ==
        #
        # MEASURED on run 46462778875, whose saved frames settle this: `page-language-stuck-1/2/3`
        # are ALL THE SAME PICTURE - a black screen with pearOS' pear logo and a loading bar,
        # mean 0.5, and the three are identical. That is the installer RESTARTING INTO ITS NEXT
        # STAGE, not the language card refusing to move.
        #
        # The old check was "is the language card still within 0.01 of its picture", and it was
        # answered YES by the loading screen: the language card is also a dark page (mean 5.3),
        # and over this leg's comparison rectangle the two differ by 0.0098. So the leg pressed
        # the arrow three times at a screen that was already doing what it was asked.
        #
        # = THE PRESS IS CONFIRMED BY THE CARD LEAVING, AND REPEATED IF IT DID NOT =========
        #
        # THE ONE PRESS WAS WRONG, AND RUN 46490254967 MEASURED IT. That run's saved frames are
        # both readable and they say two different things:
        #
        #     page-recovery-best.png     recovery 0.0417   language 0.0098   <- THE LANGUAGE CARD
        #     page-recovery-failing.png  recovery 0.3691                     <- the Welcome window,
        #                                                                      the installer exited
        #
        # So the arrow press WAS SWALLOWED - the card was still there at the closest frame - and
        # with no second press the leg simply waited 150 seconds at a card it was done with, then
        # found the installer gone. Rev 0145ccb had this right ("pressed until its card leaves")
        # and c8d7b1d replaced it with one press on the theory that the loading screen was being
        # mistaken for a stalled card.
        #
        # THE CONFIRMATION IS THE PICTURE, AND THE LOADING SCREEN CANNOT SATISFY IT: it asks
        # whether the LANGUAGE card is STILL there, not whether the next page has arrived, so a
        # pear logo on black answers "gone" and the loop stops - which is exactly what the one
        # press needed. Three presses, each confirmed by the same measurement.
        log_step("2 - language (`English` is already first)")
        for attempt in (1, 2, 3):
            await vm.click(*LANGUAGE_NEXT)
            await asyncio.sleep(2.0 * SETTLE_SCALE)
            frame = await vm.screenshot()
            still = await asyncio.to_thread(diff_from, frame, "language")
            if still > PAGE_THRESHOLD:
                log_step("  the language card is gone (%.4f from it) after press %d"
                         % (still, attempt))
                break
            log_step("  the language card is still up (%.4f) after press %d - pressing again"
                     % (still, attempt))
        else:
            raise SystemExit("three presses on the language arrow did not leave the card")

        # = THE RECOVERY CHOOSER: ITS FIRST ROW IS `Restore from Time Machine` ===============
        log_step("3 - the recovery chooser: choose `Install pearOS NiceC0re`")
        async with budget(PAGE_BUDGET, "the recovery chooser") as step:
            await walk.wait_for_page(step, vm, "recovery", lambda f: diff_from(f, "recovery"), work)
        # THE ROW ARRIVES HIGHLIGHTED ON `Restore from Time Machine`; it is chosen explicitly.
        await vm.click(*RECOVERY_ROW)
        await vm.click(*RECOVERY_CONTINUE)

        log_step("4 - welcome (Calamares, full screen)")
        async with budget(FIRST_PAGE_BUDGET, "Calamares' first page") as step:
            await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), work)
        # = THE LANGUAGE COMBO MUST BE CONFIRMED BEFORE Next DOES ANYTHING =================
        #
        # MEASURED on run 46323299008, from the frame it uploaded: `American English` is showing in
        # the combo and BOTH `Back` and `Next` are DRAWN GREY - Next is inert until the combo's own
        # choice is taken. Clicking the combo and pressing Return is what takes it, and it costs
        # nothing: the value is already the one this leg wants.
        log_step("  welcome - take the language that is already showing")
        await vm.click(*(960, 848))
        await vm.key("ret")
        await asyncio.sleep(2 * SETTLE_SCALE)
        await vm.click(*NEXT)

        # = LOCATION: THE INSTALLER'S OWN ZONE, AND ITS OWN LOCALE ===========================
        log_step("5 - location (the installer's own zone; its locale made English)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await walk.wait_for_page(step, vm, "location", lambda f: diff_from(f, "location"), work)
        # THE SECOND `Change...` IS THE NUMBERS/DATES LOCALE, and it arrives as `ja_JP` on this
        # medium while the SYSTEM LANGUAGE is already American English - the two lines are set
        # separately. Typing is no help in this widget (it is ordered by locale code, not by name),
        # so the list is stepped with paced keys from `Home`.
        await vm.click(*LOCALE_CHANGE)
        await vm.key("home")
        await asyncio.sleep(1 * SETTLE_SCALE)
        for _ in range(63):
            await vm.key("down")
            await asyncio.sleep(0.35)
        await vm.key("ret")
        await asyncio.sleep(2 * SETTLE_SCALE)
        await vm.click(*NEXT)

        log_step("6 - keyboard (English (US)/Default is already chosen)")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await walk.wait_for_page(step, vm, "keyboard", lambda f: diff_from(f, "keyboard"), work)
        await vm.click(*NEXT)

        # = PARTITIONS: `Erase disk`, AND THE FILESYSTEM IS THE INSTALLER'S OWN ==============
        log_step("7 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await walk.wait_for_page(step, vm, "partitions", lambda f: diff_from(f, "partitions"), work)
        # MEASURED: the page arrives with NOTHING selected and Next inert until a row is clicked.
        await vm.click(*ERASE_DISK_RADIO)
        await vm.click(*NEXT)

        log_step("8 - summary: Install")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await walk.wait_for_page(step, vm, "summary", lambda f: diff_from(f, "summary"), work)
        await vm.click(*INSTALL)

        # = THIS INSTALLER HAS NO SEPARATE CONFIRMATION, AND THAT IS A MEASUREMENT ===========
        #
        # MEASURED on the hand run: `Install` on Summary goes straight to the install, with no
        # `Continue with Installation?` dialog - the disk grew from 0 to 2,647 MiB within twenty
        # seconds of the click. A leg that waited for a confirmation picture here would wait for a
        # page that does not exist.
        # = THE END IS THE WIZARD'S OWN `All done.` =========================================
        #
        # MEASURED on run 46347194707, from its own uploaded frame: THIS LEG'S FINISH IS A PAGE
        # LIKE EVERY OTHER CALAMARES -
        #
        #     All done.
        #     pearOS has been installed on your computer.
        #     You may now restart into your new system, or continue using the pearOS NiceC0re
        #     Live environment.
        #     [ ] Restart now
        #
        # - and that frame is now this leg's `page-complete.png`.
        #
        # THE OLD TEST COULD NEVER PASS. It compared against `page-booted.png` and counted a
        # "window is gone" when it matched - BUT `page-booted.png` IS THE PEAROS HELLO WELCOME
        # WINDOW, the floating panel with its weather card, calendar and Dock SHOWN. The test
        # therefore only "finished" when that panel was ABSENT, while the picture it compared
        # against has it PRESENT. It waited its whole budget, logged `installing (0.0906)` the
        # way manjaro logged 0.6987 in the same shape, and for the same reason.
        #
        # MEASURED over this leg's rectangle (0,300)-(1920,1000) with the finish picture in
        # place: the closest two different pages are 0.0186 apart, 1.9x the threshold.
        #
        # AND THE POINTER IS MOVED ON EVERY POLL, because this medium blanks its screen and a
        # picture of a dark screen is not a picture of a finished install.
        log_step("9 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the installer closes") as step:
            rounds = 0
            with_hello = 0
            while True:
                rounds += 1
                await step.sleep(20)
                # KEEP THE DISPLAY AWAKE, always before the shot that reads it.
                await vm.move(700, 400)
                await vm.move(1200, 520)
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    # AND THE DISK MUST HAVE BEEN WRITTEN. MEASURED on runs 46347168775 and
                    # 46347207905: both legs reported a finished page at two and seven minutes and
                    # the publish step then refused the disk for allocating 0 MiB.
                    written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                    if written < 512:
                        step.note("the window is gone but the disk has only %d MiB written"
                                  % written)
                        await step.sleep(15)
                        continue
                    # THE WELCOME WINDOW IS GONE. Two in a row, so one repaint is not mistaken
                    # for the end.
                    with_hello += 1
                    step.note("minute %.1f: the installer's window is gone (%d/2, %.4f)"
                              % (rounds / 3.0, with_hello, score))
                    if with_hello >= 2:
                        break
                else:
                    with_hello = 0
                    step.note("minute %.1f: installing (%.4f)" % (rounds / 3.0, score))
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


def _write_gpt_label(path: pathlib.Path, gigabytes: int = 128) -> None:
    """A PROTECTIVE MBR AND A PRIMARY GPT HEADER, WITH NO PARTITIONS - see this file's header.

    MEASURED: without this, Calamares answered `Could not unmount target system. The device 'vda'
    is mounted in the target system.` and stopped after 12,448 MiB; with it, the same install
    completed and the disk booted. The installer partitions the disk itself - this only makes the
    disk have a LABEL, which is what its own partitioning step expects to find.

    `sfdisk`, `parted` and `sgdisk` are NOT in the client image (MEASURED: `sfdisk: not found`), so
    the two structures are written directly. A GPT is: a protective MBR at LBA 0, a header at LBA 1,
    and the entry array from LBA 2.
    """
    if path.stat().st_size < 34 * 512:
        return
    sector = 512
    n_sectors = (gigabytes * 1024 ** 3) // sector

    def crc32(b: bytes) -> int:
        return zlib.crc32(b) & 0xFFFFFFFF

    pmbr = bytearray(sector)
    pmbr[446:462] = struct.pack("<B3sB3sII", 0, b"\x00\x02\x00", 0xEE,
                                b"\xff\xff\xff", 1, min(n_sectors - 1, 0xFFFFFFFF))
    pmbr[510:512] = b"\x55\xaa"

    entries = bytearray(128 * 128)          # 128 unused entries, all zeroes

    hdr = bytearray(sector)
    hdr[0:8] = b"EFI PART"
    hdr[8:12] = struct.pack("<I", 0x00010000)
    hdr[12:16] = struct.pack("<I", 92)
    hdr[24:32] = struct.pack("<Q", 1)
    hdr[32:40] = struct.pack("<Q", n_sectors - 1)
    hdr[40:48] = struct.pack("<Q", 34)
    hdr[48:56] = struct.pack("<Q", n_sectors - 34)
    hdr[56:72] = uuid.uuid4().bytes_le
    hdr[72:80] = struct.pack("<Q", 2)
    hdr[80:84] = struct.pack("<I", 128)
    hdr[84:88] = struct.pack("<I", 128)
    hdr[88:92] = struct.pack("<I", crc32(bytes(entries)))
    hdr[16:20] = struct.pack("<I", crc32(bytes(hdr[:92])))

    with open(path, "r+b") as f:
        f.seek(0)
        f.write(pmbr)
        f.seek(sector)
        f.write(hdr)
        f.seek(2 * sector)
        f.write(entries)