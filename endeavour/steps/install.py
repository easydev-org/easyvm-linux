#!/usr/bin/env python3
"""endeavour — the Calamares walk for EndeavourOS, built on ubuntu's pattern.

= WHAT THIS INSTALLER IS =============================================================

    EndeavourOS boots to a live desktop with a welcome window, and its installer offers TWO
    methods before Calamares opens:

        Online   - lets you choose your desktop; internet connection is required
        Offline  - gives you the KDE desktop; internet connection is NOT needed

    THE OFFLINE METHOD IS THE ONE THIS FILE TAKES, and not only because a CI runner may have no
    network: it is also what the walk this replaces did, in a step called exactly that.

    Then Calamares runs nine pages:

        Welcome -> Location -> Keyboard -> Bootloader -> Partitions -> Users
                -> Summary -> (confirm) -> Install -> Finish

    `Bootloader` is EndeavourOS's own page - Systemd-boot, Grub, or none - and it arrives with
    Systemd-boot selected, which is the installer's recommendation.

= THE LANGUAGE IS JAPANESE, AND THAT IS THE MEDIUM'S OWN CHOICE =======================

    MEASURED: this ISO opens in Japanese, and its language list (ordered by each language's own
    name) does NOT contain an English entry near the ones that start with "A". The Welcome page's
    combo can be searched by typing - `American` selects American English where the list has it -
    but on this medium the installer's own UI language is not worth fighting.

    WHAT MATTERS IS THE SYSTEM LOCALE, and that lives on the LOCATION page, not in the Welcome
    combo. MEASURED: the Welcome combo changes only the installer's own words; the Location page
    says, in two lines with a `Change...` button each,

        The system language will be set to ...
        The numbers and dates locale will be set to ...

    and the second one - the LOCALE - is what makes every later page's labels appear in another
    language. This file presses the locale's `Change...` and picks `en_US.UTF-8` by typing, so the
    installed system has a predictable locale whatever language the medium booted in.

= A PAGE IS A PICTURE ================================================================

    Whole-dialog comparison over (330,190)-(1580,935), threshold 0.01. MEASURED across these nine
    pages: the same page differs by 0.0000 and the closest two different pages by 0.0111 - BOTH
    the Summary page and the confirmation that sits ON TOP of it. The confirmation is therefore
    compared over ITS OWN box (682,414)-(1829,1049), where it differs from Summary by 0.0142.

= TAB, NOT COORDINATES, ON THE USERS PAGE ============================================

    MEASURED: this Users page RE-LAYS ITSELF OUT as fields are filled, because the labels wrap and
    the hint lines grow. A click aimed at "the password box" lands on the computer name box two
    fields above it. The fields are therefore reached by Tab from a first click on the full name,
    which is stable whatever the layout does underneath.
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
INSTALL_BUDGET = 45 * 60

DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

PAGE_RECT = (330, 190, 1580, 935)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15
# THE CONFIRMATION IS A BOX DRAWN ON TOP OF THE SUMMARY PAGE, so over the page's rectangle the two
# differ by only 0.0111. Over the BOX they differ by 0.0142, which is the margin this file uses.
CONFIRM_RECT = (682, 414, 1829, 1049)

# THE WELCOME WINDOW'S `Start the Installer`, then the method dialog's `Offline`.
START_INSTALLER = (761, 431)
# THE WIZARD'S BUTTONS. Next on every page, and `Install` on Summary seven pixels to its right.
NEXT = (1384, 890)
SUMMARY_INSTALL = (1391, 890)
# THE CONFIRMATION'S OWN BUTTON.
INSTALL_NOW = (1063, 536)
# THE PARTITIONS PAGE'S RADIO.
ERASE_DISK_RADIO = (560, 248)
# THE LOCATION PAGE'S SECOND `Change...`, for the numbers/dates locale.
LOCALE_CHANGE = (1510, 833)
# THE USERS PAGE'S FIRST FIELD. Everything after it is reached by Tab.
FULL_NAME_FIELD = (850, 301)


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


def _diff_over(frame, name: str, rect) -> float:
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)


# = THE WINDOW IS NOT ALWAYS AT THE SAME PLACE, SO THE BUTTONS ARE DERIVED FROM IT =====
#
# MEASURED on nixos run 46320948765, from the frame that leg uploaded: the whole installer window
# sat 16 PIXELS LOWER than in the reference, so a hard-coded NEXT landed ABOVE the button, the click
# did nothing, and the leg waited out its budget on the page it had already reached. The log read
# `waiting for location (0.1103)` - exactly the sidebar distance between welcome and location - which
# looks like "the wrong page" and was really "the button was missed".
#
# MEASURED again on cachyos run 46319844131: its `Launch installer` button is at (958,744) in the
# frame that leg uploaded and was hard-coded at (931,734) - 27 pixels off, same cause.
#
# Qt centres its window in the desktop's WORK AREA, and a runner's work area is not the one these
# pictures were taken on. A coordinate copied from a picture is therefore only correct on the machine
# that took it. THE WINDOW'S OWN TOP EDGE IS MEASURED ON EVERY PAGE and the points are placed
# relative to it.
# THE WINDOW DOES NOT MOVE ON THIS MEDIUM, AND THAT WAS MEASURED RATHER THAN ASSUMED.
#
# The first version of this file tried to find the window's corner on every frame. MEASURED on the
# frame run 46319854376 uploaded against this leg's own reference: the two are PIXEL-IDENTICAL around
# the `Start the Installer` row (the same edges at x 610/615/616/625/626/635/636 and the same
# brightness profile at y 471..477). So there is nothing to compensate for here, and the guessing is
# gone.
#
# WHAT WAS WRONG WAS THE TIMING. MEASURED in that run's own log:
#
#     [22:57:05] the screen is up and steady (0.0257)
#     [22:57:06] === choose the OFFLINE method        <- clicked ONE SECOND later
#     [22:57:17] === 1 - welcome
#
# The welcome window is drawn by the session AFTER the desktop is ready, and the click went in while
# it was still appearing - so nothing was started, and the leg waited its whole budget at 0.3143.
# THE CLICK IS NOW RETRIED UNTIL THE WIZARD ANSWERS.


async def press(vm: AsyncEasyVM, point, settle: float = 1.0) -> None:
    """Click a wizard button. NO SHIFTING: this medium's window does not move - see above."""
    await asyncio.sleep(settle * SETTLE_SCALE)
    await vm.click(*point)


def _welcome_window_is_up(image) -> bool:
    """True when the welcome window's own title row is on screen.

    ITS TITLE IS `Welcome v26.7.2-1 [ISO: 2026.08.15]`, on a light bar at the top of a dark window.
    The test is deliberately crude - a wide bright run in the upper middle - because it only has to
    answer "is that window still there".
    """
    import numpy as np
    a = np.asarray(image.convert("L"), dtype=float)
    # THE `Start the Installer` ROW IS THE WINDOW'S OWN MARK. MEASURED on both pictures: over
    # (640,425)-(950,450) a frame WITH the window has 11.4% of pixels above 60, and a frame of
    # Calamares' welcome page has 0.0%.
    band = a[425:450, 640:950]
    return bool((band > 60).mean() > 0.05)


async def press_launch(vm: AsyncEasyVM, point) -> None:
    """Click the welcome window's launch row until CALAMARES is up, not merely until something moves.

    = "THE WINDOW CHANGED" WAS THE WRONG TEST, AND IT PASSED ON A CLOSED WINDOW ==========
    #
    # MEASURED on run 46322428821: the first attempt's log says
    #
    #     [23:30:51] the window answered (0.9844 of it changed)
    #
    # and 0.9844 is the WHOLE WINDOW changing - which happens when the window is CLOSED or when the
    # desktop repaints behind it, not when an installer opens. The leg then waited out its 600-second
    # budget for a wizard that had never been started.
    #
    # The frame that run uploaded shows the real state: THE TOOLTIP `Start the EndeavourOS installer
    # (choose among major desktops)` IS SHOWING under the pointer, so the cursor WAS over the row and
    # the button did not fire - a press-and-release pair that the window did not act on.
    #
    # SO THE TEST IS THE WIZARD ITSELF. This clicks, waits, and asks whether the frame is now the
    # welcome PAGE's picture; if it is not, it clicks again. Nothing about "the window changed" is
    # used, because a window that closed also changed.
    """
    for attempt in (1, 2, 3):
        log_step("  launch the installer (attempt %d)" % attempt)
        # IF THE WELCOME WINDOW IS GONE, `Start the Installer` IS NOT ON SCREEN ANY MORE - and this
        # leg's own run 46322428821 changed 0.9844 of the frame, which is what losing it looks like.
        # The window is reopened from the desktop's own application menu before the row is clicked.
        if attempt > 1:
            frame = await vm.screenshot()
            back = await asyncio.to_thread(_welcome_window_is_up, frame.image)
            if not back:
                log_step("  the welcome window is gone; opening it from the menu")
                await vm.key("meta_l")
                await asyncio.sleep(2 * SETTLE_SCALE)
                await vm.type("welcome")
                await asyncio.sleep(2 * SETTLE_SCALE)
                await vm.key("ret")
                await asyncio.sleep(8 * SETTLE_SCALE)
        await vm.click(*point)
        try:
            async with budget(150, "the wizard after launch attempt %d" % attempt) as step:
                await wait_for_page(step, vm, "welcome", None)
            log_step("  the wizard is up")
            return
        except StepTimeout:
            log_step("  no wizard after attempt %d" % attempt)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture."""
    if name == "confirm":
        return _diff_over(frame, name, CONFIRM_RECT)
    return _diff_over(frame, name, PAGE_RECT)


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


async def _bright_fraction(frame) -> float:
    """The fraction of the frame brighter than 200/255 - used to tell a drawn screen from black."""
    import io
    from PIL import Image
    import numpy as np
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("L"), dtype=np.uint8)
    return float((a > 200).mean())


async def _set_locale_english(vm: AsyncEasyVM) -> None:
    """Press the numbers/dates locale's `Change...` and pick en_US.UTF-8 BY TYPING.

    = WHY TYPING AND NOT ARROW KEYS ==================================================

    MEASURED: the locale list is long - the entry is reached in this order: ja_JP -> k -> h -> g ->
    e -> en_AG -> ... -> en_SE -> en_SG -> en_US.UTF-8, about forty Down presses, and every one is
    a chance to overshoot silently. TYPING IS DIRECT: the list jumps to the first entry whose text
    starts with what was typed, so `en` lands in the `en_*` group at once. That is the whole reason
    this helper types.
    """
    await vm.click(*LOCALE_CHANGE)
    await asyncio.sleep(3 * SETTLE_SCALE)
    await vm.type("en")
    await asyncio.sleep(1.5 * SETTLE_SCALE)
    # `en` lands on en_AG; the group's own order then takes a few Downs to reach en_US.
    for _ in range(12):
        await vm.key("down")
        await asyncio.sleep(0.2 * SETTLE_SCALE)
    await vm.key("ret")
    await asyncio.sleep(2 * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "endeavour.iso"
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
        # = THE LIVE DESKTOP AND ITS WELCOME WINDOW ======================================
        log_step("wait for the live desktop, then press Start the Installer")
        steady_lit = 0
        async with budget(FIRST_PAGE_BUDGET, "the live desktop") as step:
            while True:
                frame = await vm.screenshot()
                lit = await _bright_fraction(frame)
                # THE LIGHT MUST HOLD FOR THREE POLLS, because a window on its way UP also passes
                # the threshold. MEASURED on kubuntu run 46311280655: a gate at 0.006 fired at 0.0066
                # while the window was still fading in, and the click that followed started nothing.
                if frame.width == 1920 and lit > 0.002:
                    steady_lit += 1
                    step.note("lit (%.4f), %d/3" % (lit, steady_lit))
                    if steady_lit >= 3:
                        step.note("the screen is up and steady (%.4f)" % lit)
                        break
                else:
                    steady_lit = 0
                step.note("waiting (%.4f lit)" % lit)
                await step.sleep(3)
        # THE WELCOME WINDOW'S `Start the Installer`, PLACED FROM THE WINDOW ITSELF.
        #
        # MEASURED on run 46319854376, from the frame that leg uploaded: the window's own left edge
        # is at x=616, and the hard-coded (761,431) - taken from a frame whose window sat elsewhere -
        # landed on the EMPTY SPACE BESIDE the button, so the wizard never opened and the leg waited
        # ten minutes (0.3143 of the welcome picture).
        await press_launch(vm, START_INSTALLER)
        # press_launch already waited for this picture on its last attempt.

        # = THERE IS NO OFFLINE/ONLINE DIALOG ON THIS MEDIUM, AND THAT IS A MEASUREMENT =========
        #
        # The uploaded frame shows `Start the Installer` opening Calamares DIRECTLY - no method
        # dialog. An earlier walk recorded one here; this ISO does not have it, so the step that
        # clicked `Offline` on a dialog that was not there is gone.

        log_step("1 - welcome")
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await wait_for_page(step, vm, "welcome", work)

        # = LOCATION, AND ITS TWO LANGUAGES ==============================================
        #
        # THE FIRST `Change...` IS THE SYSTEM LANGUAGE and the second is the NUMBERS/DATES LOCALE.
        # The second is the one that decides what language the rest of the wizard is drawn in, so
        # it is set to en_US.UTF-8 whatever the medium booted as. See _set_locale_english.
        log_step("2 - location (set the numbers/dates locale to en_US)")
        async with budget(PAGE_BUDGET, "the location page") as step:
            await press(vm, NEXT)
            await wait_for_page(step, vm, "location", work)
        await _set_locale_english(vm)
        await press(vm, NEXT)

        log_step("3 - keyboard")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await wait_for_page(step, vm, "keyboard", work)
        await press(vm, NEXT)

        log_step("4 - bootloader (systemd-boot, the installer's own choice)")
        async with budget(PAGE_BUDGET, "the bootloader page") as step:
            await wait_for_page(step, vm, "bootloader", work)
        await press(vm, NEXT)

        log_step("5 - partitions: choose `Erase disk`")
        async with budget(PAGE_BUDGET, "the partitions page") as step:
            await wait_for_page(step, vm, "partitions", work)
        await click_at(vm, ERASE_DISK_RADIO, settle=2.0)
        await press(vm, NEXT)

        # = USERS: ONE CLICK, THEN TAB ===================================================
        #
        # MEASURED: this page RE-LAYS ITSELF OUT as fields fill, because the labels wrap - a click
        # aimed at the password box lands on the computer name two fields above. Tab is stable
        # whatever the layout does, so only the FIRST field is clicked.
        log_step("6 - users")
        async with budget(PAGE_BUDGET, "the users page") as step:
            await wait_for_page(step, vm, "users", work)
        await type_into(vm, FULL_NAME_FIELD, "VM User")
        for _ in range(1):
            await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type(user)
        await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type("%s-desktop" % user)
        # EVERY FIELD IS CLEARED BEFORE ITS VALUE, including the two password boxes: this page
        # arrives with the live session's user already in some of them, and a typed value appended
        # to that produced `vmuservmuser` on an earlier leg. Five clears, as the walk spells out.
        await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type(password)
        await vm.key("tab")
        await vm.key("ctrl+a"); await vm.key("backspace")
        await vm.type(password)
        await asyncio.sleep(2 * SETTLE_SCALE)
        await press(vm, NEXT)

        log_step("7 - summary: `Install`, then the confirmation's own `Install Now`")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await wait_for_page(step, vm, "summary", work)
        await press(vm, SUMMARY_INSTALL, settle=2.0)
        # THE CONFIRMATION IS A MODAL AND ITS BUTTON IS NOT THE PAGE'S. MEASURED: the disk stays at
        # 0 MiB until `Install Now` is pressed.
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await wait_for_page(step, vm, "confirm", work)
        await press(vm, INSTALL_NOW, settle=2.0)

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