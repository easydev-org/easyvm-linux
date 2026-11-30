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


async def wait_for_page(step, vm: AsyncEasyVM, name: str, work=None, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE - one comparison per poll, printed every time.

    THE LOG MUST BE READABLE WHILE IT WAITS: each poll prints the difference from the page wanted,
    so a number that falls toward 0.01 says the page is arriving and one that sits still says it is
    not. WHEN THE BUDGET RUNS OUT THE LEG STOPS: it does not spend fifteen more comparisons guessing
    which page it was.
    """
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
        # THE FRAME THE COMPARISON SAW, so a leg that fails leaves a picture of the page it was on,
        # at the size the comparison uses. The daemon's own recording is 1280x800.
        if work is not None:
            try:
                (work / ("page-%s-failing.png" % name)).write_bytes(frame.png)
            except OSError:
                pass
        await step.sleep(poll)


async def type_into(vm: AsyncEasyVM, point: tuple[int, int], text: str, clear: bool) -> None:
    """Click a field, optionally clear it, then type.

    THE CLEAR IS NOT DECORATION: this installer's username box arrives holding `vm`, and typing
    without clearing produced `vmvmuser` on the first pass at this page.
    """
    await vm.click(*point)
    await asyncio.sleep(0.4 * SETTLE_SCALE)
    if clear:
        await vm.key("ctrl+a")
        await asyncio.sleep(0.4 * SETTLE_SCALE)
        await vm.key("backspace")
        await asyncio.sleep(0.4 * SETTLE_SCALE)
    await vm.type(text)
    await asyncio.sleep(1.2 * SETTLE_SCALE)


async def click_next(vm: AsyncEasyVM, seconds: float = 1.0) -> None:
    await vm.click(*NEXT)
    await asyncio.sleep(seconds * SETTLE_SCALE)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "anduinos.iso"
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
        # = THE INSTALLER OPENS ITSELF, AND ITS FIRST PAGE IS THE WITNESS ==============
        #
        # There is no greeter, no login and no desktop picture: this medium goes straight to a live
        # session that starts the installer on its own. So the wait is for the installer's own first
        # page, by the same whole-dialog rule as every later page.
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await wait_for_page(step, vm, "welcome", work)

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
            await wait_for_page(step, vm, "keyboard", work)

        # `updates` IS THE PAGE WITH THE TICKED BOX. It is cleared BEFORE the click that leaves it.
        #
        # THE CLICK THAT OPENS IT IS PART OF THIS STEP. MEASURED on run 46279784416: the wait for
        # `updates` was written without a Next before it, so the leg sat on the KEYBOARD page
        # comparing against the updates picture at a constant 0.0432 until its budget ran out. The
        # page that a step waits for is the page the step BEFORE it opened.
        log_step("3 - updates (clear the download-updates box, then Next)")
        async with budget(PAGE_BUDGET, "the updates page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "updates", work)
        await vm.click(559, 444)
        await asyncio.sleep(1.5 * SETTLE_SCALE)

        # THE DISK ROW MUST BE CHOSEN BEFORE THE PILL DOES ANYTHING: it is grey until then.
        log_step("4 - select the installation disk")
        async with budget(PAGE_BUDGET, "the disk page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "disk", work)
        await vm.click(*DISK_ROW)
        await asyncio.sleep(1.5 * SETTLE_SCALE)

        # THE FILE SYSTEM IS THE INSTALLER'S OWN DEFAULT, AND THAT IS THE RULE. It arrives on
        # Btrfs - "recommended" - so this page needs NO click on a radio at all. The same for the
        # swap slider, which arrives at the size this installer recommends.
        log_step("5 - the file system is the installer's default (btrfs)")
        async with budget(PAGE_BUDGET, "the filesystem page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "filesystem", work)

        log_step("6 - swap, at the size the installer recommends")
        async with budget(PAGE_BUDGET, "the swap page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "swap", work)

        log_step("7 - the account")
        async with budget(PAGE_BUDGET, "the account page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "account", work)
        for label, point, value, clear in ACCOUNT_FIELDS:
            text = value.format(user=user, password=password)
            log_step("  account - %s at %r" % (label, point))
            await type_into(vm, point, text, clear)

        # THE THREE SWITCHES, ALL OFF BY DEFAULT, ALL THREE NEEDED.
        log_step("8 - advanced (sudo, autologin, ssh)")
        async with budget(PAGE_BUDGET, "the advanced page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "advanced", work)
        for switch, point in ADVANCED_SWITCHES:
            log_step("  switch - %s" % switch)
            await vm.click(*point)
            await asyncio.sleep(1.0 * SETTLE_SCALE)

        # THE TIME ZONE IS WHATEVER THE MEDIUM PICKED - MEASURED: it arrives on America/New_York
        # from the installer's own geolocation. No map click, no list click.
        log_step("9 - time zone (the installer's own choice)")
        async with budget(PAGE_BUDGET, "the time zone page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "timezone", work)

        log_step("10 - ready to install")
        async with budget(PAGE_BUDGET, "the ready page") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "ready", work)

        # THE LAST CONFIRMATION IS ITS OWN DIALOG, AND ITS BUTTON IS NOT THE PAGE'S PILL.
        log_step("11 - erase the disk and install (the confirmation's own button)")
        async with budget(PAGE_BUDGET, "the confirmation dialog") as step:
            await click_next(vm)
            await wait_for_page(step, vm, "confirm", work)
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


def _create_disk(path: pathlib.Path, gigabytes: int = 64) -> None:
    """An empty SPARSE RAW disk, made HOST-SIDE because it is a file, not a machine."""
    import subprocess
    # A SPARSE RAW FILE, NOT A QCOW2. A qcow2 on top of a guest's own copy-on-write filesystem
    # (btrfs, and xfs to a lesser degree) is TWO layers of CoW: every write is copied twice, once
    # by the guest's filesystem and once by the image format. `truncate` gives a file that claims
    # the whole size and occupies nothing, and the guest sees a plain block device.
    r = subprocess.run(["truncate", "-s", "%dG" % gigabytes, str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("truncate: %s" % (r.stderr or r.stdout))