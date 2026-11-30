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

BOOT_BUDGET = 20 * 60
FIRST_PAGE_BUDGET = 15 * 60
PAGE_BUDGET = 150
INSTALL_BUDGET = 60 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

PAGE_RECT = (0, 300, 1920, 1000)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WELCOME WINDOW'S `Install pearOS`, MEASURED off the live frame.
INSTALL_PEAROS = (897, 321)
# THE LANGUAGE PAGE'S arrow, bottom-right.
LANGUAGE_NEXT = (1340, 846)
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


def _bright_fraction(frame) -> float:
    """The fraction of a frame brighter than 200/255 - to tell a drawn screen from black."""
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 200).mean())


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


def _mean_grey(frame) -> float:
    """The frame's MEAN LEVEL (0..255) - the test that works on a DARK page.

    = WHY NOT "THE FRACTION BRIGHTER THAN 200" =========================================

    MEASURED on this leg's own pictures: the brightest of them has 0.0106 of its pixels above
    200/255, because pearOS's installer is a dark theme. A threshold in that units excludes every
    real page, and did - see the note in the install loop. A black screen has a mean of 0 to 3
    and every page here has 36 to 41, so the mean separates them by an order of magnitude.
    """
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float(a.mean())


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECT, threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 3.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE, printing the difference on every poll."""
    while True:
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differs)" % (name, score))
            return
        step.note("waiting for %r (%.4f of the page differs)" % (name, score))
        if work is not None:
            try:
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(poll)


async def click_at(vm: AsyncEasyVM, point, settle: float = 1.0) -> None:
    await vm.click(*point)
    await asyncio.sleep(settle * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "pearos.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(_create_disk, disk, DISK_GB)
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

    try:
        # = THE LIVE DESKTOP, WHICH IS DARK: ITS LIGHT COMES FROM THE PANELS ==================
        log_step("wait for the live desktop")
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            steady = 0
            while True:
                frame = await vm.screenshot()
                lit = await asyncio.to_thread(_bright_fraction, frame)
                if frame.width == 1920 and lit > 0.004:
                    steady += 1
                    step.note("lit (%.4f), %d/3" % (lit, steady))
                    if steady >= 3:
                        step.note("the desktop is up and steady (%.4f)" % lit)
                        break
                else:
                    steady = 0
                    step.note("waiting (%.4f lit)" % lit)
                await step.sleep(3)

        # = THE WELCOME WINDOW, AND ITS `Install pearOS` ====================================
        log_step("1 - the welcome window: Install pearOS")
        await asyncio.sleep(8 * SETTLE_SCALE)
        # THE CLICK IS RETRIED: MEASURED on other legs here, a window that is still appearing
        # swallows the first click and nothing starts.
        for attempt in (1, 2, 3):
            if attempt > 1:
                log_step("  the language page has not appeared; clicking Install again (%d)" % attempt)
            await click_at(vm, INSTALL_PEAROS)
            try:
                async with budget(120, "the language page (attempt %d)" % attempt) as step:
                    await wait_for_page(step, vm, "language", work)
                break
            except StepTimeout:
                log_step("  no language page after attempt %d" % attempt)
        else:
            raise SystemExit("the pearOS installer never opened after three clicks")

        log_step("2 - language (`English` is already first)")
        await click_at(vm, LANGUAGE_NEXT, settle=3.0)

        # = THE RECOVERY CHOOSER: ITS FIRST ROW IS `Restore from Time Machine` ===============
        log_step("3 - the recovery chooser: choose `Install pearOS NiceC0re`")
        async with budget(PAGE_BUDGET, "the recovery chooser") as step:
            await wait_for_page(step, vm, "recovery", work)
        # THE ROW ARRIVES HIGHLIGHTED ON `Restore from Time Machine`; it is chosen explicitly.
        await click_at(vm, RECOVERY_ROW, settle=2.0)
        await click_at(vm, RECOVERY_CONTINUE, settle=8.0)

        log_step("4 - welcome (Calamares, full screen)")
        async with budget(FIRST_PAGE_BUDGET, "Calamares' first page") as step:
            await wait_for_page(step, vm, "welcome", work)
        # = THE LANGUAGE COMBO MUST BE CONFIRMED BEFORE Next DOES ANYTHING =================
        #
        # MEASURED on run 46323299008, from the frame it uploaded: `American English` is showing in
        # the combo and BOTH `Back` and `Next` are DRAWN GREY - Next is inert until the combo's own
        # choice is taken. Clicking the combo and pressing Return is what takes it, and it costs
        # nothing: the value is already the one this leg wants.
        log_step("  welcome - take the language that is already showing")
        await click_at(vm, (960, 848), settle=2.0)
        await vm.key("ret")
        await asyncio.sleep(2 * SETTLE_SCALE)
        await click_at(vm, NEXT)

        # = LOCATION: THE INSTALLER'S OWN ZONE, AND ITS OWN LOCALE ===========================
        log_step("5 - location (the installer's own zone; its locale made English)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await wait_for_page(step, vm, "location", work)
        # THE SECOND `Change...` IS THE NUMBERS/DATES LOCALE, and it arrives as `ja_JP` on this
        # medium while the SYSTEM LANGUAGE is already American English - the two lines are set
        # separately. Typing is no help in this widget (it is ordered by locale code, not by name),
        # so the list is stepped with paced keys from `Home`.
        await click_at(vm, LOCALE_CHANGE, settle=3.0)
        await vm.key("home")
        await asyncio.sleep(1 * SETTLE_SCALE)
        for _ in range(63):
            await vm.key("down")
            await asyncio.sleep(0.35)
        await vm.key("ret")
        await asyncio.sleep(2 * SETTLE_SCALE)
        await click_at(vm, NEXT)

        log_step("6 - keyboard (English (US)/Default is already chosen)")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await wait_for_page(step, vm, "keyboard", work)
        await click_at(vm, NEXT)

        # = PARTITIONS: `Erase disk`, AND THE FILESYSTEM IS THE INSTALLER'S OWN ==============
        log_step("7 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await wait_for_page(step, vm, "partitions", work)
        # MEASURED: the page arrives with NOTHING selected and Next inert until a row is clicked.
        await click_at(vm, ERASE_DISK_RADIO, settle=3.0)
        await click_at(vm, NEXT)

        log_step("8 - summary: Install")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await wait_for_page(step, vm, "summary", work)
        await click_at(vm, INSTALL, settle=3.0)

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
                await vm.click(700, 400)
                await vm.click(1200, 520)
                frame = await vm.screenshot()
                # = A DARK FRAME IS NOT A PAGE, AND THIS LEG'S THRESHOLD IS ITS OWN ==========
                #
                # MEASURED on run 46378870179, which is this guard with too high a threshold:
                #
                #     [08:16:23] minute 1.3: the screen is dark (0.0132 lit), not a page
                #     [08:18:11] minute 2.3: the screen is dark (0.0132 lit), not a page
                #
                # 0.0132 was THE INSTALLER'S OWN `All done.` PAGE - this leg is a DARK theme.
                # MEASURED on this leg's pictures, the fraction of pixels above 200/255:
                #
                #     complete 0.0086   welcome 0.0102   summary 0.0106   booted 0.0090
                #
                # so NO page here reaches 0.02 and a "brighter than 200" test excludes all of
                # them. The test used here is MEAN GREY, which tells a drawn dark page from a
                # black screen where a bright-pixel count cannot: every page above has a mean of
                # 36 to 41, while a blanked frame is 0 to 3.
                mean = await asyncio.to_thread(_mean_grey, frame)
                if mean < 12.0:
                    step.note("minute %.1f: the screen is dark (mean %.1f), not a page"
                              % (rounds / 3.0, mean))
                    await step.sleep(15)
                    continue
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


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))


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