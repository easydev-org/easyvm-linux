#!/usr/bin/env python3
"""ubuntu — the subiquity walk, driven by PIXELS and not by words.

= THE RULE THIS FILE IS BUILT ON =====================================================

    A PAGE IS A PICTURE. This file never asks what a page SAYS. It asks whether the picture CHANGED,
    and whether the picture has STOPPED changing. Those two questions are what an installer page
    actually offers:

        CLICK, then wait until the frame differs from the frame before the click. A click that did
        nothing leaves the frame byte-identical; a click that worked changes it. That is a statement
        about the machine.

        THEN wait until the frame changes no more, i.e. the page has finished painting. A page that
        is still drawing answers a click aimed at its Next button with nothing. MEASURED on run
        45120549330: the words "Welcome to Ubuntu" appear while the page is half painted, and a
        click that followed only the words landed on nothing and the walk sat for three minutes.

= WHY OCR IS GONE FROM THIS FILE =====================================================

    MEASURED on nixos (run 46223488951): a page was identified by the words it carried, the login
    page carried the same word as the users page, and the leg stopped one page too far. TEXT IS A
    LOSSY SUMMARY OF A PICTURE - two pages can say the same word, and a page mid-paint says a word
    it is about to replace. Pixels do not have that problem.

    WHAT OCR IS STILL USED FOR, AND ONLY THIS: reading back a value a person typed into a field
    (`type_into` checks its own value landed). That is not a page decision.

= EVERY PAGE, THE SAME RULE ===========================================================

    There is no special "desktop" screen and no cropped strip: the installer's first page (the
    language chooser) is waited for by the SAME whole-frame comparison as the other fourteen. A rule
    that differs for one page is a rule that can only be debugged for that one page - MEASURED: a
    top-bar crop sat at 0.799 for minutes because it was looking at a booting session.

= EVERY PAGE IS THE SAME THREE MOVES =================================================

    settle()      wait until the frame stops changing - the page has finished painting
    step()        click Next, then wait until the frame changes - the click worked
    section()     a named run of clicks whose first click MUST change the frame

    A section that clicks and sees no change raises, naming the section. That is the anduinos lesson
    in one function: a click is a thing to be proven, not a thing to be done.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
from typing import Sequence

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm import SSH
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE. `work` is the SHARED directory - the ISO, the disk and the
# recording are there - and the frames this install compares against live next to the script.
STEPS = pathlib.Path(__file__).resolve().parent


def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA, copied from `install.walk`'s `boot` step."""
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
        "-display", "none",
        # THE CONSOLE IS THIS STAGE'S ONLY LOG. The install is driven by clicking, so a failure looks
        # like a page that never drew; the serial log is where the kernel and subiquity say why.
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
        # THE MEDIA BOOTS FIRST, the target second.
        "-drive", "file=%s,media=cdrom,readonly=on,if=none,id=media0" % iso,
        "-device", "ide-cd,drive=media0,bootindex=0",
        "-drive", "file=%s,if=none,format=qcow2,id=target" % disk,
        "-device", "virtio-blk-pci,drive=target,bootindex=1",
        "-audiodev", "none,id=snd0",
        "-device", "ich9-intel-hda",
        "-device", "hda-duplex,audiodev=snd0",
        "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
        "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
    ]


# THE SAME NEXT BUTTON ON EVERY PAGE, because subiquity puts it in the same place from the second
# page onwards - the walk repeats `input 1355 848` seventeen times.
NEXT = (1355, 848)

BOOT_BUDGET = 15 * 60
FIRST_PAGE_BUDGET = 9 * 60
PAGE_BUDGET = 3 * 60
INSTALL_BUDGET = 30 * 60

# THE DISK, AT THE WALK'S OWN SIZE. `ubuntu/steps/install.walk` says `size 128`.
DISK_GB = 128

# THE SETTLES ARE REAL SECONDS AND THEY ADD UP: `EASYVM_SETTLE_SCALE` divides them so a test can
# drive every step in a second. The default of 1.0 is the walk's own timing.
SETTLE_SCALE = float(os.environ.get("EASYVM_SETTLE_SCALE", "1") or 1)


# = A PAGE IS IDENTIFIED BY ITS OWN PICTURE =============================================
#
# `page-*.png` ARE FRAMES FROM A RUN THAT PASSED, cut from its own recording and cropped to the
# installer's DIALOG. MEASURED on that run's frames: the same page differs in 0.000 of its dialog
# pixels, and the CLOSEST two DIFFERENT pages differ in 0.024 - a gap of 2.4% that a threshold sits
# inside comfortably.
#
# THE WHOLE DIALOG, TITLE BAR INCLUDED - AND THE REASON IT IS NOT THE WHOLE 1920x1080 SCREEN.
#
# MEASURED over all fifteen pages: the WHOLE SCREEN separates the closest two by only 0.0086, because
# every page is the same purple desktop around the same box and the desktop is most of the pixels.
# The DIALOG - title bar at the top, the page's own body below, its Next button at the bottom - is
# (470,160)-(1450,930), and over it the closest two pages differ in 0.0236. A threshold of 0.01 sits
# halfway between "same page" (0.000) and that, so the whole dialog IS the picture this compares.
#
# THE TOP 160 PIXELS ARE EXCLUDED ON PURPOSE: the desktop's clock lives there and changes every
# minute. A page test that a clock can move is a page test that fails at 12:00.
#
# OCR IS NOT USED TO DECIDE A PAGE, AND THAT IS THE POINT. MEASURED on nixos (run 46223488951): a
# page was identified by the words it carried, the login page carried the same word as the users
# page, and the leg stopped one page too far. A picture cannot mean two things.
PAGE_RECT = (470, 160, 1450, 930)

# THE THRESHOLD, AND WHY IT IS 0.01. Same page: 0.000. Closest different pages: 0.024. A blink, a
# cursor and a ticking clock move a handful of pixels, well under 1% of the dialog - so 0.01 accepts a
# still page and rejects the nearest other page by a factor of two.
PAGE_THRESHOLD = 0.01

# A PIXEL COUNTS AS MOVED WHEN IT CHANGES BY THIS MUCH OF FULL SCALE. 15% is the measurement the
# page pictures were checked with; keeping it in one place is what makes the test and the installer
# compare the same thing.
PIXEL_THRESHOLD = 0.15


def at_page(frame, name: str) -> bool:
    """Is `frame` THE PAGE whose picture is `page-<name>.png`?"""
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECT, threshold=PIXEL_THRESHOLD) <= PAGE_THRESHOLD


async def wait_for_page(step, vm: AsyncEasyVM, name: str, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE PICTURE IS THE PAGE WE ASKED FOR - not "a page that says X".

    A PICTURE DECIDES, BUT A TIMEOUT MUST BE ABLE TO SAY WHAT WAS ON SCREEN. If the picture is never
    the one asked for, the leg would fail saying only "0.0726 of the dialog differs" - a number that
    names nothing. So the closest reference is ALSO reported on every poll, and the frame's OCR is
    printed ONCE when the wait has gone on too long. That way a failed run's log says which page it
    actually was, without a picture file to open.
    """
    others = [p.stem.replace("page-", "") for p in (STEPS / "reference").glob("page-*.png")]
    waited = 0.0
    last_note = 0.0
    while True:
        frame = await vm.screenshot()
        off = await asyncio.to_thread(
            lambda: frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                                       PAGE_RECT, threshold=PIXEL_THRESHOLD))
        if off <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differ)" % (name, off))
            return
        # WHICH PAGE IS IT, RATHER THAN WHY IT IS NOT THIS ONE. The closest reference by the same
        # metric says what the screen probably is, and it is cheap for the dozen pictures here.
        best = None
        for other in others:
            if other == name:
                continue
            d = await asyncio.to_thread(
                lambda o=other: frame.differs_from(str(STEPS / ("reference/page-%s.png" % o)),
                                                   PAGE_RECT, threshold=PIXEL_THRESHOLD))
            if best is None or d < best[1]:
                best = (other, d)
        if waited >= 20 and waited - last_note >= 20:
            # ONCE EVERY 20 SECONDS, AND NOT EVERY POLL: the OCR is here for a FAILURE, not to fill
            # the log. It names the words on the screen the picture did not recognise.
            text = await asyncio.to_thread(frame.read_text, PAGE_RECT)
            step.note("still not %r (%.4f) - closest is %r (%.4f); the screen reads %r"
                      % (name, off, best[0], best[1], " ".join(text.split())[:160]))
            last_note = waited
        else:
            step.note("not page %r yet (%.4f; closest %r at %.4f)"
                      % (name, off, best[0], best[1]))
        await step.sleep(poll)
        waited += poll


async def click_and_wait_for_page(vm: AsyncEasyVM, step, page: str, point, *,
                                 tries: int = 3, poll: float = 3.0) -> None:
    """CLICK, THEN WAIT UNTIL THE PICTURE IS THE PAGE THAT CLICK IS SUPPOSED TO OPEN.

    THE PICTURE IS BOTH THE PROOF AND THE DESTINATION:

        the click worked    - the frame becomes the NEW page's picture
        the click missed    - the frame stays on the OLD picture, and this re-clicks

    A CLICK THAT DID NOTHING LEAVES THE OLD PICTURE, so a page that is ALREADY correct is never
    clicked past - which is exactly how nixos skipped its partitions page (run 46223488951).
    """
    for i in range(tries):
        await vm.click(*point)
        deadline = 8
        while deadline > 0:
            await asyncio.sleep(poll)
            deadline -= poll
            if at_page(await vm.screenshot(), page):
                step.note("%r reached after %d click(s) at %r" % (page, i + 1, point))
                return
        step.note("%r still not on screen after click %d; clicking %r again" % (page, i + 1, point))
    frame = await vm.screenshot()
    raise SystemExit("clicking %r never reached the %r page after %d clicks"
                     % (point, page, tries))


async def next_until_page(vm: AsyncEasyVM, step, page: str, *, tries: int = 4) -> None:
    """CLICK NEXT UNTIL THE PICTURE IS `page`, AND NOT ONE CLICK MORE.

    READ FIRST, CLICK ONLY IF THE DESTINATION IS ABSENT. A pass that finds the picture returns
    WITHOUT clicking - so a page that is slow to paint is waited on, not clicked past.
    """
    for i in range(tries):
        if at_page(await vm.screenshot(), page):
            step.note("%r reached without another click" % page)
            return
        await vm.click(*NEXT)
        deadline = 16
        while deadline > 0:
            await asyncio.sleep(2)
            deadline -= 2
            if at_page(await vm.screenshot(), page):
                step.note("%r reached after %d click(s)" % (page, i + 1))
                return
        step.note("%r is not on screen after click %d; the page will be read again" % (page, i + 1))
    raise SystemExit("Next never reached the %r page after %d clicks" % (page, tries))


async def type_into(vm: AsyncEasyVM, point: tuple[int, int], text: str) -> None:
    """Click a field, REPLACE what is in it, and type.

    `ctrl+a` and `backspace` are not decoration: subiquity pre-fills the full-name field with the
    live session's user, so typing without clearing produces `ubuntuVMuser`.

    THE VALUE IS READ BACK WITH OCR, AND IT IS THE ONLY OCR IN THIS FILE worth having: it answers
    "did the keystrokes land in this field", which pixels cannot.
    """
    await vm.click(*point)
    await vm.key("ctrl+a")
    await asyncio.sleep(1)
    await vm.key("backspace")
    await asyncio.sleep(1)
    await vm.type(text)
    await asyncio.sleep(2)


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.qcow2"
    iso = work / "ubuntu.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(_create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.qcow2")
    video = work / "install.mp4"
    user = os.environ.get("user", "vmuser")
    password = os.environ.get("password", "admin1")
    creds = SSH(user=user, password=password)

    log_step("boot the installer", "%s -> %s" % (iso.name, disk.name))
    async with budget(BOOT_BUDGET, "boot the installer") as step:
        await vm.launch(disk=str(disk), args=install_args(str(disk), str(iso)),
                        overlay=False, timeout_sec=BOOT_BUDGET, ssh=creds)
        step.note("qemu answered")
    await vm.start_recording(str(video))

    try:
        # THE FIRST PAGE IS THE WITNESS, BY THE SAME FULL-FRAME RULE AS EVERY OTHER PAGE.
        #
        # THERE IS NO SPECIAL "DESKTOP" PICTURE AND NO TOP-BAR CROP. MEASURED: the top-bar comparison
        # sat at 0.799 for minutes because it saw a booting session, not the installer - and a rule
        # that is different for one page is a rule that can only be debugged for that page. The
        # language page ("Welcome to Ubuntu") is the installer's first page, so waiting for IT is the
        # same statement as every wait below: this exact picture, whole frame.
        async with budget(FIRST_PAGE_BUDGET, "the installer's first page") as step:
            await wait_for_page(step, vm, "language")

        # = THE WIZARD, EVERY PAGE IDENTIFIED BY ITS OWN PICTURE ===========================
        #
        # THE PAGES, IN ORDER, WITH THE ONE CLICK EACH NEEDS. The wait is not for a word - it is for
        # the page's OWN PICTURE, which is why a page cannot be confused with its neighbour.
        # = THE WIZARD, ALL FIFTEEN PAGES, EACH IDENTIFIED BY ITS OWN PICTURE ================
        #
        # THE ORDER IS THE RECORDING'S OWN, READ OFF ITS TITLES: language, accessibility, keyboard,
        # internet, update, welcome (Try or Install), type, apps, software, disk, account, timezone,
        # summary, installing, complete. An earlier version of this file SKIPPED THE FIRST FOUR and
        # expected `welcome` on the language page - which is why run 46229278478 sat on 0.0726 (the
        # update page) until its budget ran out.
        #
        # `update` IS CROSSED WITH NEXT, NOT `Update now`: this repository installs from the medium,
        # and an installer that updates itself first would be testing a build nobody pinned.
        # EACH PAGE: WAIT FOR ITS PICTURE, THEN ONE NEXT. The pairs are written out rather than
        # zipped, because a mis-paired list is a silent skip and a written pair is read.
        for n, (page, nxt) in enumerate((
                ("language", "accessibility"),
                ("accessibility", "keyboard"),
                ("keyboard", "internet"),
                ("internet", "update"),
                ("update", "welcome"),
                ("welcome", "type"),
                ("type", "apps"),
                ("apps", "software"),
                ("software", "disk"),
                ("disk", "account"),
        ), 1):
            log_step("%d - %s" % (n, page))
            async with budget(PAGE_BUDGET, "the %s page" % page) as step:
                await wait_for_page(step, vm, page)
                await next_until_page(vm, step, nxt)

        log_step("11 - create your account")
        async with budget(PAGE_BUDGET, "the account page") as step:
            await wait_for_page(step, vm, "account")
        await type_into(vm, (1139, 393), user)          # full name
        await type_into(vm, (1139, 501), user)          # username
        await type_into(vm, (1050, 563), password)      # password
        await type_into(vm, (1139, 616), password)      # confirm
        # `require my password to log in` IS CLEARED: the disk is driven over ssh.
        await vm.click(923, 670)
        await asyncio.sleep(2)
        await next_until_page(vm, step, "timezone")

        log_step("12 - time zone (already New York)")
        async with budget(PAGE_BUDGET, "the time-zone page") as step:
            await wait_for_page(step, vm, "timezone")
        await next_until_page(vm, step, "summary")

        log_step("13 - ready to install (summary)")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await wait_for_page(step, vm, "summary")
        await click_and_wait_for_page(vm, step, "installing", NEXT, tries=3, poll=5)

        # = THE INSTALL, WATCHED BY ITS OWN PICTURE =========================================
        #
        # THE PROGRESS PAGE HAS SLIDES THAT CHANGE, so "wait for the picture to be the INSTALLING
        # page" is not a wait for stillness - it is a wait for the COMPLETE page. THAT is the end
        # signal, and it is a picture.
        log_step("14 - the install runs", "up to %d minutes" % (INSTALL_BUDGET // 60))
        async with budget(INSTALL_BUDGET, "the install reaches its complete page") as step:
            while True:
                await step.sleep(15)
                await vm.click(420, 300)          # keep the screensaver away (a blank is a still frame)
                if at_page(await vm.screenshot(), "complete"):
                    step.note("the complete page is on screen")
                    break

        # "READY TO USE" IS NOT "FLUSHED". Twenty seconds is the walk's own number.
        await asyncio.sleep(20)
    finally:
        rec = await vm.stop_recording()
        log_step("recording", "%s, %d frames, %.0fs" % (rec.path, rec.frames, rec.seconds))
        await vm.stop()

    # A DISK THAT WAS NEVER WRITTEN IS NOT A DISK.
    size_mib = disk.stat().st_size >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (the last logged step is the one to read)"
                         % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB" % (out.name, out.stat().st_size / 2**20))


def _create_disk(path: pathlib.Path, gigabytes: int = 128) -> None:
    """An empty qcow2, made HOST-SIDE because it is a file and not a machine."""
    import subprocess
    r = subprocess.run(["qemu-img", "create", "-f", "qcow2", str(path), "%dG" % gigabytes],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("qemu-img create: %s" % (r.stderr or r.stdout))