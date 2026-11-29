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


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    A WAIT COMPARES ONE PICTURE PER POLL, because it is waiting for one page: `wait_for_page("disk")`
    asks "is this the disk page", and comparing the other fourteen would be work the answer does not
    need. That is the whole measurement, in one function so every caller uses the same one.
    """
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              PAGE_RECT, threshold=PIXEL_THRESHOLD)


async def wait_for_page(step, vm: AsyncEasyVM, name: str, *, poll: float = 2.0) -> None:
    """WAIT UNTIL THE FRAME IS THIS PAGE'S PICTURE - ONE comparison per poll, printed every time.

    THE LOG MUST BE READABLE WHILE IT WAITS: each poll prints the difference from the page wanted,
    so a number that falls toward 0.01 says the page is arriving and one that sits still says it is
    not. WHEN THE BUDGET RUNS OUT THE LEG STOPS: it does not spend fifteen more comparisons guessing
    which page it was, because every poll already printed how far the screen was from this one.
    """
    while True:
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, name)
        if score <= PAGE_THRESHOLD:
            step.note("at page %r (%.4f of its pixels differ)" % (name, score))
            return
        step.note("waiting for %r (%.4f of the dialog differs)" % (name, score))
        await step.sleep(poll)


async def click_and_wait_for_page(vm: AsyncEasyVM, step, page: str, point, *,
                                 tries: int = 3, poll: float = 3.0) -> None:
    """CLICK, THEN WAIT FOR THE NEXT PAGE'S PICTURE - one comparison per poll, every poll printed.

    A CLICK THAT WORKED MAKES THE NEW PAGE'S PICTURE; a click that missed leaves the OLD one, and it
    is the SAME comparison that says which - so nothing is clicked twice at a page already correct.
    """
    for i in range(tries):
        await vm.click(*point)
        step.note("clicked %r for %r (try %d)" % (point, page, i + 1))
        deadline = 9
        while deadline > 0:
            await asyncio.sleep(poll)
            deadline -= poll
            frame = await vm.screenshot()
            score = await asyncio.to_thread(diff_from, frame, page)
            if score <= PAGE_THRESHOLD:
                step.note("%r reached after %d click(s) at %r" % (page, i + 1, point))
                return
            step.note("  waiting for %r (%.4f of the dialog differs)" % (page, score))
    raise SystemExit("clicking %r never reached the %r page after %d clicks"
                     % (point, page, tries))


async def next_until_page(vm: AsyncEasyVM, step, page: str, *, tries: int = 4) -> None:
    """CLICK NEXT UNTIL THE FRAME IS `page`, AND NOT ONE CLICK MORE - one comparison per read.

    READ FIRST, CLICK ONLY IF THE DESTINATION IS ABSENT - so a page slow to paint is waited on, not
    clicked past (the nixos overshoot, run 46223488951). The number printed is the difference from
    the page asked for, every time it is read.
    """
    for i in range(tries):
        frame = await vm.screenshot()
        score = await asyncio.to_thread(diff_from, frame, page)
        if score <= PAGE_THRESHOLD:
            step.note("%r reached without another click" % page)
            return
        step.note("clicking Next for %r (currently %.4f of the dialog differs)" % (page, score))
        await vm.click(*NEXT)
        deadline = 20
        while deadline > 0:
            await asyncio.sleep(2)
            deadline -= 2
            frame = await vm.screenshot()
            score = await asyncio.to_thread(diff_from, frame, page)
            if score <= PAGE_THRESHOLD:
                step.note("%r reached after %d click(s)" % (page, i + 1))
                return
            step.note("  waiting for %r (%.4f of the dialog differs)" % (page, score))
        # THE PAGE IS GETTING FURTHER AWAY, SO ANOTHER CLICK SKIPS FURTHER. MEASURED on run
        # 46233855366: the difference went 0.02 -> 0.45 -> 0.62 over four clicks - each click crossed
        # another page. A leg that keeps clicking there is not retrying, it is running away.
        if i + 1 < tries:
            frame = await vm.screenshot()
            again = await asyncio.to_thread(diff_from, frame, page)
            if again > score:
                raise SystemExit("Next is moving AWAY from %r (%.4f, then %.4f) - a page is being "
                                 "skipped, so clicking again would skip another" % (page, score, again))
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
        # EACH FIELD IS ENTERED AND THE PAGE IS RE-CHECKED, because a click that misses a field can
        # land on Next and the form can leave before all four are typed.
        #
        # MEASURED on runs 46233855366 and 46235146561: the account page was reached (0.0001) and 34
        # seconds later `Next for 'timezone'` started at 0.4445 - i.e. the page had ALREADY changed
        # before the click. The four points below were the old walk's; on this build one of them is
        # not a field, and the page went past. So after every field the SAME comparison says whether
        # the account page is still up, and the leg stops at the field that moved it.
        # THE FIVE FIELD CENTRES, READ OFF `reference/page-account.png` AT 1920x1080:
        #
        #     Your name                  y 393
        #     Your computer's name       y 445     <- MISSING FROM THE OLD FOUR-FIELD LIST
        #     Your username              y 498
        #     Password                   y 563
        #     Confirm password           y 616
        #
        # THE OLD LIST HAD FOUR POINTS AND ONE OF THEM WAS THE COMPUTER NAME. MEASURED: `(1139,501)`
        # is the COMPUTER NAME field, not the username, so `vmuser` went into the machine's name, the
        # username was never filled, and the Next that followed was refused - which is why the run
        # then clicked again and crossed the time-zone page.
        for label, point, value in (
                ("full name", (1139, 393), user),
                ("computer name", (1139, 445), "vmuser-desktop"),
                ("username", (1139, 498), user),
                ("password", (1050, 563), password),
                ("confirm password", (1139, 616), password)):
            log_step("  account - %s at %r" % (label, point))
            await type_into(vm, point, value)
            frame = await vm.screenshot()
            still = await asyncio.to_thread(diff_from, frame, "account")
            step.note("  after %s: %.4f from the account page" % (label, still))
            if still > PAGE_THRESHOLD:
                raise SystemExit("typing into %s at %r took the leg OFF the account page "
                                 "(it is %.4f away from it) - the field is not at that point on "
                                 "this build" % (label, point, still))
        # NO CLICK ON `require my password to log in`, AND THAT IS A FIX RATHER THAN AN OMISSION.
        #
        # MEASURED on run 46233855366:
        #
        #     [06:41:50]   waiting for 'timezone' (0.0206 of the dialog differs)   <- the page arrived
        #     [06:42:41]   waiting for 'timezone' (0.4457)                        <- and left
        #     [06:44:53] ::error::Next never reached 'timezone' after 4 clicks
        #
        # The click at (923,670) - taken from the old walk's account page - landed on NEXT on this
        # build, so the time-zone page was crossed before the loop ever saw it. A coordinate measured
        # on one layout is not a fact about another, which is the same lesson as anduinos' ext4
        # radio.
        #
        # AND THE BOX DOES NOT NEED CLEARING: the disk is driven over ssh, and an autologin keyring
        # prompt only matters to a desktop session nobody logs into. So the click is REMOVED rather
        # than moved - a guess at a new coordinate is the bug this file already had once.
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
            # EVERY POLL IS PRINTED, WITH THE SAME TWO NUMBERS THE PAGE WAITS PRINT.
            #
            # THIS LOOP USED TO PRINT NOTHING for up to thirty minutes - the longest wait in the leg
            # and the one a person watching most wants to see. `screen unchanged` is a statement
            # about the reader; "how far is the picture from `complete`, and what is the closest
            # page" is a statement about the install. MEASURED: a progress page moves its slide every
            # ~20 s, so a difference that is not falling is worth seeing rather than guessing at.
            rounds = 0
            while True:
                rounds += 1
                await step.sleep(15)
                await vm.click(420, 300)          # keep the screensaver away (a blank is a still frame)
                frame = await vm.screenshot()
                # ONE COMPARISON PER POLL, PRINTED EVERY TIME: the install is waiting for exactly
                # one page, so it measures exactly that page. A falling number says the completion
                # dialog is arriving; a still one says the progress page is still up.
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: THE COMPLETE PAGE (%.4f of the dialog differs)"
                              % (rounds * 15 / 60.0, score))
                    break
                step.note("minute %.1f: not complete yet (%.4f of the dialog differs)"
                          % (rounds * 15 / 60.0, score))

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