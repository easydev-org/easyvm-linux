#!/usr/bin/env python3
"""anduinos — the AnduinOS Installer walk, built the same way ubuntu's is.

= THE RULE THIS FILE IS BUILT ON =====================================================

    A PAGE IS A PICTURE. This file never asks what a page SAYS. It asks whether the frame is the
    picture of the page it wants, over the installer's own dialog. Pixels cannot mean two things;
    words can - MEASURED on nixos (run 46223488951) a login page carried the same word as the users
    page and the leg stopped one page too far.

    THE ONE CLICK IS PROVEN, TOO. Every page here is reached by one click at the place this
    installer puts its Next button, and the wait that follows is what proves the click landed.
    MEASURED on anduinos four times: a click that did nothing left the leg on the page before it,
    and the failure only surfaced forty minutes later as `disk.qcow2: 0 MiB`.

= WHAT IS DIFFERENT FROM ubuntu, AND ONLY THIS =========================================

    ubuntu's subiquity is already the screen when the medium finishes booting. THIS installer runs
    on a live desktop and has to be started: it opens itself, so what is waited for is its own
    first page. Everything after that is the same shape as ubuntu's wizard.

    THE FILE SYSTEM IS THE INSTALLER'S OWN. This repository used to force ext4 everywhere; it no
    longer does. This installer preselects Btrfs ("Btrfs - recommended") and that is what gets
    installed - so this page needs NO click on a filesystem radio at all.

    THE TIME ZONE IS WHATEVER THE MEDIUM PICKED. MEASURED: it arrives on America/New_York, from
    the installer's own geolocation. Pressing Next accepts it, which is what a person does.

= NO TERMINAL IS OPENED ===============================================================

    Nothing here types into a shell. The installer is driven through its own buttons.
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

# THE RULES EVERY LEG SHARES LIVE IN lib/walk.py - one copy, imported here.
import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402


# = THE TIMINGS, EACH ONE A MEASUREMENT ===============================================
#
# THE LIVE SESSION OPENS THE INSTALLER ITSELF - there is no greeter and no login step. MEASURED:
# the window is up within two minutes of GRUB on this machine.
FIRST_PAGE_BUDGET = 6 * 60
# THE FIRST BOOT, GROUND TO GRUB.
BOOT_BUDGET = 15 * 60
# A PAGE ARRIVES IN ABOUT TEN SECONDS here (measured: every page's frame moved inside the first
# 12 s settle). Ninety seconds is the same budget ubuntu's leg uses.
PAGE_BUDGET = 90
# THE INSTALL. MEASURED on the local pod: the copy took about four minutes and the whole thing -
# partitioning, btrfs, the bootloader - under ten. Forty minutes is the slow end.
INSTALL_BUDGET = 40 * 60

# 128 GiB, LIKE EVERY OTHER LINUX LEG HERE. This installer refuses anything below 64 GiB -
# MEASURED on a 24 GiB disk, where the page drew the row with a red `Too small` - so 64 was the
# floor it needed; the uniform size is what this repository uses now.
DISK_GB = 128

SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)

# = A PAGE IS IDENTIFIED BY ITS OWN PICTURE ==========================================
#
# `page-*.png` ARE FULL 1920x1080 FRAMES of the installer's dialog, cut from a walk that passed.
# MEASURED over these thirteen pages: the same page differs in 0.0000 of these pixels and the
# CLOSEST two different pages differ in 0.0290 (account vs keyboard) - a factor of three either
# side of the threshold below.
#
# THE DIALOG, NOT THE WHOLE SCREEN. Every page is the same blue wallpaper around the same box, so
# the whole frame separates the closest two by much less. (525,212)-(1408,816) is the dialog. The
# desktop's clock lives above it and changes every minute, which is the other reason this is a
# rectangle rather than the frame.
PAGE_RECT = (525, 212, 1408, 816)
# THE FINISH PAGE'S OWN CARD - see the note in diff_from for the run that needed it.
COMPLETE_RECT = (700, 390, 1200, 560)
PAGE_THRESHOLD = 0.01
PIXEL_THRESHOLD = 0.15

# THE WINDOW'S CONTROLS, AT THE PLACES THIS INSTALLER DRAWS THEM, read off a walk that passed.
# Every page puts its pill on the same line, and the pill is the right-hand one.
NEXT = (1338, 815)
# THE DISK ROW IS ITS OWN CLICK: the pill stays grey until a row is chosen. MEASURED: the pill's
# own colour is the proof - (84,151,232) is blue and enabled, a grey (233,233,233) is not.
DISK_ROW = (800, 423)
# THE LAST CONFIRMATION IS ITS OWN DIALOG, AND ITS BUTTON IS NOT THE PAGE'S PILL. MEASURED on run
# 46194986217: the leg clicked (1338,815) - the pill BEHIND the dialog - and waited its whole
# forty-minute budget while `disk.qcow2` stayed at 0 MiB.
CONFIRM_ERASE = (960, 637)

# THE THREE SWITCHES ON THE ADVANCED PAGE, ALL OFF BY DEFAULT AND ALL THREE NEEDED. The SSH one
# matters most: every later stage of this repository reaches the guest over ssh.
ADVANCED_SWITCHES = (
    ("sudo without a password", (1250, 490)),
    ("log in without a password", (1250, 544)),
    ("allow ssh with the account password", (1258, 680)),
)

# THE FIVE ACCOUNT FIELDS, READ OFF THIS INSTALLER'S OWN SCREENSHOTS AT 1920x1080:
#
#     Full Name           y 452
#     Username            y 519
#     Password            y 584
#     Confirm Password    y 649
#     Computer Name       y 715   (pre-filled; not typed into)
#
# MEASURED, and the first pass got three of them wrong by 17 px - 567 instead of 584, 632 instead
# of 649 - because the numbers came from a frame where the dialog sat higher. A field clicked on
# its label instead of its box keeps the placeholder, and the pill then refuses.
#
# THE USERNAME ARRIVES HOLDING `vm`, so it is cleared before typing. The Full Name does not.
ACCOUNT_FIELDS = (
    ("full name", (960, 452), "VM User", False),
    ("username", (960, 519), "{user}", True),
    ("password", (960, 584), "{password}", False),
    ("confirm password", (960, 649), "{password}", False),
)


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA, copied from `install.walk`'s `boot` step.

    NO `-display none`: the guest then declines the requested 1920x1080 and every coordinate in
    this file would be in a 1280x800 frame. The daemon always adds `-vnc`, so a display backend
    exists without it.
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
        # VIRTIO-VGA AT THE SIZE EVERY COORDINATE HERE WAS MEASURED AT.
        "-device", "virtio-vga,xres=1920,yres=1080",
        "-device", "qemu-xhci,id=xhci",
        # THE USB TABLET IS WHY A CLICK LANDS WHERE IT IS ASKED TO.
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


# = THE NEXT PILL IS THE PROOF, AND ITS COLOUR IS THE MEASUREMENT ========================
#
# MEASURED on this leg's own two frames, at the same pixel:
#
#     reference page-disk.png (row selected)    mean RGB (63,138,229)   - lit blue
#     run 46449082950        (row NOT selected)  mean RGB (49,86,133)    - dimmed
#
# The dimmed pill is the same button DISABLED, which is why a click on it does nothing and why
# the leg sat on this page for its whole budget. Nothing else on the page changes colour when
# the row is chosen, so this is both the proof and the test.
NEXT_PILL_RECT = (1290, 800, 1390, 832)


def _next_is_lit(frame) -> bool:
    """True when the Next pill is the ENABLED blue - which it only is once a disk row is chosen."""
    import io
    import numpy as np
    from PIL import Image
    x1, y1, x2, y2 = NEXT_PILL_RECT
    a = np.asarray(Image.open(io.BytesIO(frame.png)).convert("RGB"), dtype=np.float64)
    patch = a[y1:y2, x1:x2]
    return bool(patch[:, :, 2].mean() > 180)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    A WAIT COMPARES ONE PICTURE PER POLL, because it is waiting for one page: `wait_for_page("disk")`
    asks "is this the disk page", and comparing the other twelve would be work the answer does not
    need.
    """
    # THE FINISH PAGE IS JUDGED BY ITS OWN CARD, AND THAT IS A MEASURED CORRECTION.
    #
    # MEASURED on run 46350011090: this leg reported
    #
    #     [04:03:41] minute 3.0: INSTALLATION COMPLETE (0.0000 differs, 3923 MiB on disk)
    #
    # THREE MINUTES INTO THE INSTALL, with the disk floor satisfied and the picture an exact
    # match. Over the page's full rectangle the finish page and the WELCOME page are only 0.0670
    # apart - both are a dark window with a pale card in the middle and a progress bar under it -
    # so the wrong page can score 0.0000.
    #
    # Over the finish page's OWN CARD, (700,390)-(1200,560), the two are 0.1709 apart and the
    # closest two pages of this leg are 0.0390.
    rect = COMPLETE_RECT if name == "complete" else PAGE_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)






# THE WIZARD'S OWN TITLE BAR, raised before anything is pressed or typed.
#
# MEASURED TWICE ON THIS LEG, and both times the frame shows a window that is not the installer
# in front of it:
#
#   run 46460197835  `page-disk-unselected.png`   FILES over the disk row - four presses on the
#                                                 disk icon selected nothing
#   run 46467637434  `page-advanced-failing.png`  FILES over the account form, WITH THE TYPED
#                                                 VALUES IN ITS SEARCH BOX:
#                                                     VM Usermvuseradmin1admin1
#                                                 - `VM User`, `mvuser`, `admin1`, `admin1`, the
#                                                 exact strings this leg types into the account
#                                                 fields, went into a file search instead
#
# So the wizard is raised before every press and every keystroke: (960,172) is the empty middle of
# its title strip - MEASURED off that frame, whose window top edge is y 160 and whose title text
# sits at y 170..186.
WIZARD_TITLE = (960, 172)


async def raise_wizard(vm) -> None:
    """Put the installer's window in front, so the next press or keystroke is aimed at IT."""
    await vm.click(*WIZARD_TITLE)
    await asyncio.sleep(0.5 * SETTLE_SCALE)


async def click_next(vm: AsyncEasyVM, seconds: float = 1.0) -> None:
    await raise_wizard(vm)
    await vm.click(*NEXT)
    await asyncio.sleep(seconds * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "anduinos.iso"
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

    try:
        # = THE INSTALLER OPENS ITSELF, AND ITS FIRST PAGE IS THE WITNESS ==============
        #
        # There is no greeter, no login and no desktop picture: this medium goes straight to a live
        # session that starts the installer on its own. So the wait is for the installer's own first
        # page, by the same whole-dialog rule as every later page.
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await walk.wait_for_page(step, vm, "welcome", lambda f: diff_from(f, "welcome"), work)

        # = THE WIZARD, EVERY PAGE A PICTURE ==========================================
        #
        # THE ORDER, READ OFF THE PICTURES AND THE DOTS OF A RUN THAT PASSED:
        #
        #     welcome -> keyboard -> updates -> disk -> filesystem -> swap
        #     -> account -> advanced -> timezone -> ready -> (confirm) -> complete
        #
        # THE PAGES THAT TAKE ONE CLICK AND NO CHOICE COME FIRST. `keyboard` and `updates` are
        # already the right answers - except the updater box, which is CLEARED, because it is
        # ticked by default and a CI runner has no internet to fetch updates from.
        log_step("1 - welcome")
        log_step("2 - keyboard")
        async with budget(PAGE_BUDGET, "the keyboard page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "keyboard", lambda f: diff_from(f, "keyboard"), work)

        # `updates` IS THE PAGE WITH THE TICKED BOX. It is cleared BEFORE the click that leaves it.
        #
        # THE CLICK THAT OPENS IT IS PART OF THIS STEP. MEASURED on run 46279784416: the wait for
        # `updates` was written without a Next before it, so the leg sat on the KEYBOARD page
        # comparing against the updates picture at a constant 0.0432 until its budget ran out. The
        # page that a step waits for is the page the step BEFORE it opened.
        log_step("3 - updates (clear the download-updates box, then Next)")
        async with budget(PAGE_BUDGET, "the updates page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "updates", lambda f: diff_from(f, "updates"), work)
        await vm.click(559, 444)
        await asyncio.sleep(1.5 * SETTLE_SCALE)

        # THE DISK ROW MUST BE CHOSEN BEFORE THE PILL DOES ANYTHING: it is grey until then.
        log_step("4 - select the installation disk")
        async with budget(PAGE_BUDGET, "the disk page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "disk", lambda f: diff_from(f, "disk"), work)
        # = ONE POINT SELECTS THE ROW, AND IT IS THE DEVICE ICON =========================
        #
        # MEASURED ON THE POD, pixel by pixel, with the pill's colour after each attempt:
        #
        #     click (594,442)  - the disk icon  ->  Next RGB (63,138,229)  LIT
        #     click (700,415)  - the name       ->  Next RGB ( 49,86,133)  still dimmed
        #     double (800,423) - the empty part ->  Next RGB ( 49,86,133)  still dimmed
        #
        # So exactly ONE point on that row is a control: THE ICON. The row's text and its blank
        # space are not, and this Qt list takes no selection from them - which is why trying four
        # points in turn (the previous version) reported "ignored" for each in turn.
        #
        # AND IT NEEDS MORE THAN ONE PRESS. MEASURED on the pod: the first press after the page
        # paints leaves the pill dimmed; pressing the same point again lights it. That is the same
        # swallowed-first-click this repository has measured on four other installers.
        #
        # So the SAME point is pressed up to four times, and the pill's colour after each press is
        # the only thing that decides whether to stop.
        # = AND THE WIZARD IS RAISED FIRST, BECAUSE ANOTHER WINDOW CAN BE IN FRONT ======
        #
        # MEASURED on run 46460197835, whose saved frame `page-disk-unselected.png` is THE FILES
        # MANAGER filling the wizard's area, with the wizard's Back/Next and step dots showing
        # around its edges. Four presses on the disk icon did not select anything because THE
        # FILES WINDOW WAS IN FRONT OF THE WIZARD: the clicks went to it, and one of them opened
        # a Network view.
        #
        # The two pictures are otherwise identical - the pod's disk page, CI's, and the reference
        # all put the wizard in the same place - so this is not a coordinate fault. It is z-order:
        # a window that this leg never opened is on top of the one it is driving.
        #
        # A click on the wizard's own TITLE BAR raises it without pressing any control: the title
        # bar carries no button but its window actions, and (960,172) is between them on this
        # installer's 1920-wide window (measured off the failing frame: the bar's text row is at
        # y 170..186 and the window's top edge is y 160).
        WIZARD_TITLE = (960, 172)
        await vm.click(*WIZARD_TITLE)
        await asyncio.sleep(1.0 * SETTLE_SCALE)

        DISK_ICON = (594, 442)
        chosen = False
        for attempt in (1, 2, 3, 4):
            await vm.click(*DISK_ICON)
            await asyncio.sleep(1.5 * SETTLE_SCALE)
            frame = await vm.screenshot()
            if await asyncio.to_thread(_next_is_lit, frame):
                log_step("  the disk row is selected (press %d) - Next is lit" % attempt)
                chosen = True
                break
            log_step("  the disk row is not selected yet (press %d) - Next is dimmed" % attempt)
            if work is not None:
                try:
                    (work / "page-disk-unselected.png").write_bytes(frame.png)
                except OSError:
                    pass
        if not chosen:
            raise SystemExit("four presses on the disk icon did not light the Next pill, so the "
                             "wizard cannot leave step 4")

        log_step("5 - the file system is the installer's default (btrfs)")
        async with budget(PAGE_BUDGET, "the filesystem page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "filesystem", lambda f: diff_from(f, "filesystem"), work)

        log_step("6 - swap, at the size the installer recommends")
        async with budget(PAGE_BUDGET, "the swap page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "swap", lambda f: diff_from(f, "swap"), work)

        log_step("7 - the account")
        async with budget(PAGE_BUDGET, "the account page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "account", lambda f: diff_from(f, "account"), work)
        # RAISED AGAIN BEFORE TYPING: MEASURED on run 46467637434, the account values went into a
        # Files window's search box because that window was in front when the first click landed.
        await raise_wizard(vm)
        # = EVERY FIELD IS CLEARED, LIKE EVERY OTHER LEG ===============================
        #
        # MEASURED on this leg: the username box arrives holding `vm`, and typing without a clear
        # produced `vmvmuser` on the first pass. This file used to pass a per-field `clear` flag -
        # and passed it into `walk.type_into`'s SETTLE parameter, which is a float: `clear=False`
        # became `settle=False` and typed with NO pause at all, `clear=True` became `settle=True`.
        #
        # The shared helper always clears, which is what ubuntu, nixos, mx, mint, kubuntu and
        # kubunmt do, and clearing an empty box costs one keystroke pair. So the flag is gone.
        for label, point, value, _unused in ACCOUNT_FIELDS:
            text = value.format(user=user, password=password)
            log_step("  account - %s at %r" % (label, point))
            await walk.type_into(vm, point, text)

        # THE THREE SWITCHES, ALL OFF BY DEFAULT, ALL THREE NEEDED.
        log_step("8 - advanced (sudo, autologin, ssh)")
        async with budget(PAGE_BUDGET, "the advanced page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "advanced", lambda f: diff_from(f, "advanced"), work)
        for switch, point in ADVANCED_SWITCHES:
            log_step("  switch - %s" % switch)
            await vm.click(*point)
            await asyncio.sleep(1.0 * SETTLE_SCALE)

        # THE TIME ZONE IS WHATEVER THE MEDIUM PICKED - MEASURED: it arrives on America/New_York
        # from the installer's own geolocation. No map click, no list click.
        log_step("9 - time zone (the installer's own choice)")
        async with budget(PAGE_BUDGET, "the time zone page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "timezone", lambda f: diff_from(f, "timezone"), work)

        log_step("10 - ready to install")
        async with budget(PAGE_BUDGET, "the ready page") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "ready", lambda f: diff_from(f, "ready"), work)

        # THE LAST CONFIRMATION IS ITS OWN DIALOG, AND ITS BUTTON IS NOT THE PAGE'S PILL.
        log_step("11 - erase the disk and install (the confirmation's own button)")
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await click_next(vm)
            await walk.wait_for_page(step, vm, "confirm", lambda f: diff_from(f, "confirm"), work)
        await vm.click(*CONFIRM_ERASE)

        # = THE INSTALL IS WATCHED BY ITS OWN PROGRESS PAGE, WHICH IS NOT STILL ==========
        #
        # The progress page carries a SLIDESHOW, so a picture test of it would fail on every poll
        # where the slide turned. So the wait is for the page AFTER it - `complete`, which is still.
        log_step("12 - installing", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches Installation Complete") as step:
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(15)
                # A SCREENSHOT EVERY ROUND IS ALSO WHAT KEEPS THE SCREENSAVER AWAY.
                frame = await vm.screenshot()
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    # = A PAGE THAT MATCHES IN TWO MINUTES IS NOT A FINISHED INSTALL ==========
                    #
                    # MEASURED on run 46347168775: this leg reported
                    #
                    #     [03:34:22] minute 2.2: INSTALLATION COMPLETE (0.0000 differs)
                    #
                    # TWO MINUTES INTO THE INSTALL, and the publish step then refused the disk:
                    # `allocates 0 MiB, below the 512 MiB floor ... the walkthrough's clicks did
                    # not reach the installer's disk`. So the PICTURE matched while nothing had
                    # been installed.
                    #
                    # THE PICTURE IS STILL WHAT DECIDES. What is asked here is only whether the
                    # install can possibly be over: a disk with less than 512 MiB allocated has
                    # not been written, so a `complete` frame on it is a frame of something else -
                    # a repaint, a stale window, a wizard that has not started. The floor is the
                    # same one the publish step enforces, so a leg that passes here cannot fail
                    # there.
                    written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                    if written < 512:
                        step.note("minute %.1f: the frame looks finished but the disk has only "
                                  "%d MiB written; not counting it"
                                  % (rounds * 15 / 60.0, written))
                        await step.sleep(15)
                        continue
                    step.note("minute %.1f: INSTALLATION COMPLETE (%.4f differs, %d MiB on disk)"
                              % (rounds * 15 / 60.0, score, written))
                    break
                step.note("minute %.1f: not complete yet (%.4f differs)"
                          % (rounds * 15 / 60.0, score))
                if work is not None:
                    try:
                        (work / "page-complete-failing.png").write_bytes(frame.png)
                    except OSError:
                        pass

        # `Installation Complete` IS NOT "FLUSHED". The installer says the machine must be
        # restarted before anything written is kept, so this waits a beat before the stop - a qemu
        # killed while the last write is in flight boots to `grub>`.
        await asyncio.sleep(20 * SETTLE_SCALE)
    finally:
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK. `qemu-img create` writes a 197,632-byte header,
    # so a leg whose every click missed still produces a file. MEASURED: this install writes about
    # 3900 MiB.
    # THE SIZE THAT MATTERS IS THE ALLOCATED ONE. `disk.raw` is a sparse file, so `st_size` is
    # the whole virtual size (64-128 GiB) whether the installer wrote one byte or ten gigabytes -
    # MEASURED: `truncate -s 8G` reports 8192 MiB by `stat` and 0 MiB by `du`. A floor read from
    # `st_size` therefore passes on an EMPTY disk, which is the exact failure it exists to catch.
    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, "
                         "so a click did not reach its disk (the last logged step is the one to "
                         "read)" % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB allocated"
             % (out.name, AsyncEasyVM.allocated_bytes(str(out)) / 2**20))


