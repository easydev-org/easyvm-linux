#!/usr/bin/env python3
"""ubuntu — the subiquity walk, driven by PIXELS and not by words.

= THE RULE THIS FILE IS BUILT ON =====================================================

    A PAGE IS A PICTURE, AND THE WALK IS A LIST OF PAGES. For each page in order:

        WAIT until the frame matches that page's own reference picture - `wait_for_page`, one
        whole-frame comparison, no crop and no words.

        THEN do the one click that page needs, at ABSOLUTE 1920x1080 coordinates, and click
        `Next` at its absolute place.

    The coordinates are numbers read off a 1920x1080 frame and used as they are. THERE IS NO
    WINDOW-OFFSET ARITHMETIC IN THIS FILE, and no click is verified by asking whether the frame
    changed: the proof that a click worked is the NEXT page's picture appearing, which the next
    pass waits for. A click that lands nowhere therefore shows up as a page that never arrives,
    and the budget names it.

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

= AND THE ACCOUNT PAGE IS THE ONE PLACE A PICTURE IS NOT THE PROOF =====================

    Five fields are typed into - two name boxes and three password boxes - and the Next button
    that follows is GREY until they agree. Pixels cannot say whether a value landed in the field
    it was aimed at, so `type_into` reads its own value back. That is the only OCR in this file,
    and it is not a page decision.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
from typing import Sequence

from easyvm.asyncvm import AsyncEasyVM, StepTimeout, budget
from easyvm import SSH
from easyvm.progress import step as log_step

# THE REFERENCE PNGs ARE BESIDE THIS FILE. `work` is the SHARED directory - the ISO, the disk and the
# recording are there - and the frames this install compares against live next to the script.
STEPS = pathlib.Path(__file__).resolve().parent

# THE RULES EVERY LEG SHARES LIVE IN lib/walk.py - one copy, imported here.
import sys as _sys
_sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
from lib import walk  # noqa: E402



def install_args(disk: str, iso: str) -> list[str]:
    """THE INSTALLER'S OWN DISK AND MEDIA, copied from `install.walk`'s `boot` step."""
    return [
        "-machine", "q35,accel=kvm,vmport=off",
        "-cpu", "Skylake-Client-v4",
        "-smp", "4",
        # NO `-display none`: the daemon always adds `-vnc`, and this file already had both - MEASURED,
        # the guest then declined the requested 1920x1080 and every coordinate was in a 1280x800 frame.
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
        "-drive", "file=%s,if=none,format=raw,id=target" % disk,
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

# MEASURED: qemu answers immediately and the guest reaches the installer's first page in ~4 minutes
# (run 46235146561: 06:52:28 GRUB -> 06:56:19 the apps page). 10 minutes leaves room for a slow runner.
BOOT_BUDGET = 10 * 60
# THE FIRST PAGE IS THE SLOWEST: the live session has to boot and draw. It then goes through
# language -> accessibility in one step, so this budget and the loop's first iteration overlap in
# spirit but not in time. 5 minutes is the measurement (4) plus a margin.
FIRST_PAGE_BUDGET = 5 * 60
# 90 SECONDS, AND THE MEASUREMENT IS THE ARGUMENT. A page arrives in ~5 s on the passed runs (0.0374
# differences falling to 0.0001 within a poll or two), so 3 minutes was a 36x margin and, multiplied
# by thirteen pages, a worst case that outlived the workflow's own 60-minute limit. 90 s is still 18x
# the measured arrival and bounds the whole wizard at ~20 minutes even if every page is slow.
PAGE_BUDGET = 90
# THE OPTIONAL PAGE'S BUDGET, AND WHY IT IS NOT ZERO. `update` appears only when the installer can
# reach an archive, so a run without it must NOT wait ninety seconds on a page that will never come.
# But it must still be CAUGHT when it does - the page arrives in about 5 s - so the budget is a real
# wait, not a skip.
# THE `update` PAGE'S OWN `Skip`. MEASURED in this leg's CI recording (frame f0210):
# the grey pill spans x 1292..1419, y 836..875, centre (1355,855).
SKIP = (1357, 854)
# MEASURED TWICE, AND THE SECOND TIME IS WHY THIS IS 40 MINUTES.
#
#     run 46231189859 (CI)     16 minutes from the Install click to the complete page
#     the local pod            22.5 minutes and STILL on "Setting up the system", with 10,255 MiB
#                              already written - the disk was full and the page had not come
#
# A CI runner with more cores finished in sixteen; this machine, running eleven guests at once, was
# still working at twenty-two and a half. The budget is sized for the SLOW END, because a leg that
# runs out while the install is nearly done publishes nothing and has to start again.
INSTALL_BUDGET = 40 * 60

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


# THE TITLE BAR IS THE PAGE'S IDENTITY, AND SOME PAGES' BODIES ARE EXPECTED TO CHANGE.
#
# MEASURED on the time-zone page: its map marks the selected zone in green, so the page with Shanghai
# selected and the page with Los Angeles selected differ by 0.0250 over the whole dialog - almost
# exactly the 0.0278 that separates two DIFFERENT pages. No full-dialog threshold can tell "same page,
# another zone" from "another page".
#
# OVER THE TITLE BAR ALONE the numbers separate cleanly: the time-zone page differs from every other
# page by 0.0334-0.0455, and from ITSELF with a different zone selected by 0.0000. So a page whose
# content legitimately changes is recognised by its title, and the rest keep the whole-dialog test.
TITLE_RECT = (700, 215, 1250, 250)


def title_diff(frame, name: str) -> float:
    """How far THIS PAGE'S TITLE is from `name`'s - the identity, not the content."""
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              TITLE_RECT, threshold=PIXEL_THRESHOLD)


# = THE TIME ZONE IS ONE PAGE WHATEVER ZONE IT IS SHOWING ====================================
#
# MEASURED on run 46490255124, whose `page-timezone-best.png` is the page with
#
#     Location  Los Angeles (California, United States)     Timezone  America/Los_Angeles
#
# while `page-timezone.png` has `Shanghai / Asia/Shanghai`. The comment at the call site already
# said the page has to be recognised "by its title because its body is allowed to change", and
# `PAGE_RECT` does not do that: it compares the whole dialog, map included, so the green
# highlight on China against the one on California is the difference - and the leg sat at 0.0264
# for its whole budget on a page it had actually reached.
#
# The rectangle below is the TITLE ROW ONLY: `Select your timezone`, (490,210)-(1430,250).
# MEASURED over it: timezone is 0.0000 from itself, and its nearest neighbour is 0.0180 (account)
# - nearly twice the threshold.
TIMEZONE_RECT = (490, 210, 1430, 250)


def diff_from(frame, name: str) -> float:
    """HOW FAR THIS FRAME IS FROM ONE PAGE'S PICTURE - one comparison, one picture.

    A WAIT COMPARES ONE PICTURE PER POLL, because it is waiting for one page: `wait_for_page("disk")`
    asks "is this the disk page", and comparing the other fourteen would be work the answer does not
    need. That is the whole measurement, in one function so every caller uses the same one.

    `timezone` IS THE ONE PAGE WHOSE BODY IS ALLOWED TO CHANGE, because the zone it shows is chosen
    from the runner's own IP; it is compared over its title row. See TIMEZONE_RECT.
    """
    rect = TIMEZONE_RECT if name == "timezone" else PAGE_RECT
    return frame.differs_from(str(STEPS / ("reference/page-%s.png" % name)),
                              rect, threshold=PIXEL_THRESHOLD)






async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    iso = work / "ubuntu.iso"
    if not iso.exists():
        raise SystemExit("no installer at %s - the pull step must run first" % iso)
    if not disk.exists():
        await asyncio.to_thread(walk.create_disk, disk, DISK_GB)

    out = work / os.environ.get("out", "distro.raw")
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
            await walk.wait_for_page(step, vm, "language", lambda f: diff_from(f, "language"), work)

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
        # THE INSTALLER SHOWS "Preparing Ubuntu..." FIRST, WITH A SPINNER, AND IT MATCHES NOTHING.
        #
        # MEASURED on the local pod: the frame this leg captured while waiting for `language` was
        # "Preparing Ubuntu..." - a page with a spinner that no reference picture describes. It gives
        # way to the language chooser on its own, so the FIRST wait is not for a page but for the
        # spinner to finish: the picture the language page has, reached by waiting long enough.
        #
        # EACH PAGE IS WAITED FOR ONCE, THEN ITS NEXT IS CLICKED. The wait for the page that click
        # opens belongs to the NEXT pass of this loop, not to this one - MEASURED: the first version
        # waited for `nxt` inside the click's step AND again at the top of the next pass, so every
        # page was compared twice and the list cost two budgets per page instead of one.
        # `encryption` IS BETWEEN `disk` AND `account`, AND ITS ABSENCE COST TWO RUNS.
        #
        # MEASURED from run 46239761025's own recording, frame 318: after `disk`'s Next the installer
        # shows "Encryption and file system" - a page this list did not have - so the leg waited for
        # `account` at 0.0341 until its budget ran out. The picture is cut from that same recording,
        # at the frame the page first settled on, with `No encryption` already selected.
        # THE ORDER, READ OFF A RUN'S OWN FRAMES RATHER THAN FROM AN OLD RECORDING.
        #
        # MEASURED on the local pod: the installer shows "Preparing Ubuntu...", then **Choose your
        # language**, then Accessibility, then Keyboard layout, then Internet connection, then "Try or
        # install Ubuntu". An earlier list put `update` between internet and welcome and expected
        # `language` on the language page - both wrong, and both proved by a screenshot: the frame the
        # leg captured while waiting for `language` was the PREPARING screen, and the frame it
        # captured while waiting for `update` was the "Try or install" page.
        # THE ORDER, NOW READ OFF SIX CONSECUTIVE FAILURE SCREENS FROM ONE RUN:
        #
        #     language -> accessibility -> keyboard -> internet -> update -> welcome -> ...
        #
        # `update` IS REAL ("An update is available for the installer", with Update now and Skip) and
        # it sits between internet and "Try or install Ubuntu". An earlier list dropped it after a
        # failure frame showed the welcome page - but that frame was the one captured while waiting
        # for a picture that did not exist yet, not evidence the page was absent.
        # `update` IS OPTIONAL: MEASURED twice on the same ISO, the installer offers "An update is
        # available" when it can reach the archive and goes straight from internet to "Try or install
        # Ubuntu" when it cannot. A leg that insists on it waits ninety seconds on a run where it is
        # never offered. Every other page must appear.
        # = NO PAGE IS OPTIONAL ======================================================
        #
        # `update` USED TO BE `optional=True`: a timeout meant "not offered" and the leg carried
        # on. MEASURED against this leg's own CI recording (b5c3ff3), the page IS OFFERED, and it
        # is offered in the same place every time:
        #
        #     internet  f0206      update  f0210      welcome  f0214
        #
        # and f0210 is "An update is available for the installer", with `Update now` and `Skip`.
        # A page that is always there is not optional, and a timeout on it is a FAILURE, not a
        # branch: carrying on past it would press `Next` at whatever was on screen.
        #
        # It is SKIPPED, not updated: this repository installs from the medium, and an installer
        # that updates itself first would be testing a build nobody pinned. `SKIP` is the pill at
        # (1355,855), MEASURED in that frame (grey block x 1292..1419, y 836..875).
        pages = ("language", "accessibility", "keyboard", "internet", "update",
                 "welcome", "type", "apps", "software", "disk", "encryption", "account")
        for n, page in enumerate(pages, 1):
            log_step("%d - %s" % (n, page))
            # EVERY PAGE IS REQUIRED, AND A TIMEOUT IS THE END OF THE LEG.
            #
            # There is no `except StepTimeout` here on purpose. A wait that did not see its page
            # must stop the run - the runner encodes the recording and reports - because carrying
            # on presses the next button at whatever is on screen, which is how a leg walks past
            # the page that mattered and then fails ninety minutes later somewhere unrelated.
            async with budget(PAGE_BUDGET, "the %s page" % page) as step:
                # AWAITED. Without it this "wait" returned at once and the click that followed
                # went to a page that had not been drawn yet - the RuntimeWarning
                # `coroutine 'wait_for_page' was never awaited` in run 46487361263 is the proof,
                # and it is why `summary` was compared to whatever was on screen.
                await walk.wait_for_page(step, vm, page, lambda f: diff_from(f, page), work)
            if page == "update":
                # = `Skip` IS THIS PAGE'S ONLY FORWARD CONTROL, AND `NEXT` IS THE SAME PIXEL =====
                #
                # The `Update available` page has `Back` and `Skip` - there is no `Next` - and
                # `Skip` is at (1355,855) while `NEXT` is (1355,848): SEVEN PIXELS APART, because
                # both are the bottom-right button of this installer's dialog. So clicking `Skip`
                # and then falling through to the loop's `await vm.click(*NEXT)` pressed the
                # welcome page's `Next` on the way, and the leg never SAW welcome:
                #
                #     [04:06:07] at page 'update' (0.0000) -> press Skip
                #     [04:06:09] === 6 - welcome            -> the screen was already `type`
                #     waiting for 'welcome' (0.0783)        -> for ninety seconds, then failed
                #
                # MEASURED against this leg's own recording: the true order is
                # `update f0210 -> welcome f0214 -> type f0218`, so welcome is a real page and
                # `Skip` alone advances to it. `continue` is the fix: this page is left by its
                # own `Skip`, and by nothing else.
                log_step("  update - press its own `Skip`")
                await vm.click(*SKIP)
                continue
            if page == "account":
                break                      # the account page is filled in below, not clicked past
            if page == "disk":
                # THE DISK PAGE'S Next IS GREY UNTIL A CHOICE IS MADE, AND THE CHOICE IS ONE CLICK.
                #
                # MEASURED on run 38974409: the loop reached `disk` (0.0001), clicked Next, and the
                # frame sat at 0.0341 for ninety seconds - a page that never advanced, because Next
                # was disabled. The passed runs show the same page taking TWO clicks, the first of
                # which only SELECTED the row. So the row is clicked here, on purpose, and its colour
                # is the proof: the selected row is orange (R-G about 31) and an unselected one grey.
                # = THE RADIO BUTTON ITSELF, NOT THE CARD'S TEXT =========================
                #
                # MEASURED on run 46471136480: `summary` read 0.0461 for its whole budget and
                # the frame is MANUAL PARTITIONING again - so the `Erase disk` row was still
                # not chosen, with (1145,502) in place. That point is the middle of the row's
                # TEXT, and this installer only takes the selection from ITS OWN RADIO.
                #
                # MEASURED off `page-disk.png`, whose `Erase disk and install Ubuntu` card shows
                # the selected radio as an orange disc: its centre is (935,522). The row's text
                # begins at x 1000, which is where the old point was aiming.
                log_step("  disk - choose `Erase disk and install Ubuntu`")
                await vm.click(935, 522)
                await asyncio.sleep(3)
            await vm.click(*NEXT)

        log_step("11 - create your account")
        # THE LOOP ABOVE BROKE **ON** THE ACCOUNT PAGE, so waiting for it again would compare the
        # same page twice - the mistake this file made for every page before the loop was rewritten.
        # THE FIVE FIELD CENTRES, READ OFF A MANUAL WALK'S OWN SCREENSHOTS AT 1920x1080:
        #
        #     Your name                y 380
        #     Your computer's name     y 432
        #     Your username            y 485
        #     Password                 y 575
        #     Confirm password         y 628
        #
        # MEASURED, and the first attempt was wrong by 8-48 px per field because the numbers came from
        # a frame whose dialog sat higher. A field clicked on its border keeps the placeholder, and the
        # Next after it is refused - which is the shape of the account-page failures this leg had.
        #
        # THE USERNAME BOX REFORMATS AS IT IS TYPED: `vmuser` becomes `vm-user`, because this installer
        # will not accept a name without a separator. That is the installer's rule, not a fault, and
        # the account it creates is `vm-user` - which is what every later ssh must dial.
        # = THE COORDINATES ARE THE NEW FLUTTER INSTALLER'S, MEASURED FROM ITS OWN VIDEO ==========
        #
        # MEASURED from the install recording (artifact linux-ubuntu-install-video, frames t≈160-174,
        # ubuntu 26.04's Flutter installer) at 1920x1080, the five field centres are:
        #
        #     Your name            y 391
        #     Your computer's name y 443
        #     Your username        y 495
        #     Password             y 555
        #     Confirm password     y 615
        #
        # The OLD points were 380/432/485/575/628 - and they were a screen generation out of date: the
        # password click at 575 MISSED the Password box (555) and the confirm click at 628 missed its
        # box (615), which the video shows directly - Password got `•••••` but Confirm stayed EMPTY,
        # the page said "The passwords do not match", and Next stayed grey. A click 20-30 px low lands
        # on the GAP between fields, which the focus does not accept, so the value is lost.
        #
        # AND THE USERNAME: the installer derives it from `Your name` (`VM User` -> `vm-user`) and
        # REFORMATS a typed separator-free name the same way. The field is CLEARED then typed, so the
        # account ends up exactly what is typed here - which must be `vmuser` (one word) for the ssh
        # stage. If the installer still rewrites it, that is a fact to see in the next video, but the
        # COORDINATES being wrong is proven now and is fixed first.
        for label, point, value in (
                # = YOUR NAME IS `vmuser`, NOT `VM User`, ON PURPOSE =====================
                # The installer DERIVES `Your username` from `Your name`: `VM User` -> `vm-user`
                # (a space becomes a hyphen). Typing `vmuser` into the username box afterwards was
                # measured NOT to stick (the video's frame t=171 still showed `vm-user`), so the
                # account kept the hyphen and the ssh stage's `vmuser` login failed. Setting the
                # DISPLAY name to `vmuser` (one word, no space) makes the DERIVED username `vmuser`
                # too - the account name the whole pipeline expects. The display name is cosmetic.
                ("full name", (1139, 391), user),   # `vmuser`, so the derived username has no hyphen
                ("computer name", (1139, 443), "%s-desktop" % user),
                ("username", (1139, 495), user),
                ("password", (1100, 555), password),
                ("confirm password", (1100, 615), password)):
            log_step("  account - %s at %r" % (label, point))
            await walk.type_into(vm, point, value)

        # ONE WAIT PER PAGE, THE SAME AS THE LOOP: click, then wait for the page that click opens -
        # and the NEXT pass does not wait for it again.
        # THE TIME ZONE IS TYPED, NOT CLICKED ON THE MAP AND NOT ACCEPTED AS FOUND.
        #
        # MEASURED twice. The installer GEOLOCATES: on the local pod it offered `Asia/Shanghai`, and a
        # GitHub runner would offer wherever that host sits, so accepting the page's own choice
        # installs a different machine every run.
        #
        # AND A CLICK ON THE MAP IS A GUESS ABOUT A PIXEL. MEASURED on the page's own frame: the point
        # chosen for the west coast of North America, (580,483), is `rgb(219,226,225)` - LAND, and the
        # map marks the selected zone in GREEN, of which there is none in North America before the
        # click. A click there reads as a click on the map and may select nothing.
        #
        # THE `Location` FIELD IS A SEARCH BOX, so the zone is TYPED: click it, replace the text, type
        # `Los Angeles`, and take the first suggestion. That names the zone, and a later run can read
        # `/etc/timezone` from the disk to confirm it.
        # THE TIME ZONE IS ACCEPTED AS THE INSTALLER OFFERS IT, AND THE PAGE IS RECOGNISED BY ITS
        # TITLE BECAUSE ITS BODY IS ALLOWED TO CHANGE.
        #
        # MEASURED: the map marks the selected zone in green, so the page with Shanghai selected and
        # the page with any other zone selected differ by 0.0250 over the dialog - the same order as
        # the 0.0278 that separates two different pages. Over the TITLE BAR they are 0.0334-0.0455
        # from every other page and 0.0000 from themselves whatever zone is chosen. So this wait asks
        # the title, and the zone the installer geolocated is left alone.
        log_step("12 - time zone (the installer's own choice, page judged by its title)")
        async with budget(PAGE_BUDGET, "the time-zone page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "timezone", lambda f: diff_from(f, "timezone"), work)

        log_step("13 - ready to install (summary)")
        async with budget(PAGE_BUDGET, "the summary page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "summary", lambda f: diff_from(f, "summary"), work)

        log_step("14 - the install begins")
        async with budget(PAGE_BUDGET, "the installing page") as step:
            await vm.click(*NEXT)
            await walk.wait_for_page(step, vm, "installing", lambda f: diff_from(f, "installing"), work)

        # = THE INSTALL, WATCHED BY ITS OWN PICTURE =========================================
        #
        # THE PROGRESS PAGE HAS SLIDES THAT CHANGE, so "wait for the picture to be the INSTALLING
        # page" is not a wait for stillness - it is a wait for the COMPLETE page. THAT is the end
        # signal, and it is a picture.
        log_step("15 - the install runs", "up to %d minutes" % (INSTALL_BUDGET // 60))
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
                await vm.move(420, 300)           # keep the screensaver awake; a MOVE presses nothing
                frame = await vm.screenshot()
                # ONE COMPARISON PER POLL, PRINTED EVERY TIME: the install is waiting for exactly
                # one page, so it measures exactly that page. A falling number says the completion
                # dialog is arriving; a still one says the progress page is still up.
                score = await asyncio.to_thread(diff_from, frame, "complete")
                if score <= PAGE_THRESHOLD:
                    step.note("minute %.1f: THE COMPLETE PAGE (%.4f of the dialog differs)"
                              % (rounds * 15 / 60.0, score))
                    # A FRAME THAT LOOKS FINISHED ON AN UNWRITTEN DISK IS NOT A FINISHED INSTALL.
                    # MEASURED on runs 46347168775 and 46347207905: `INSTALLATION COMPLETE (0.0000)`
                    # at two and seven minutes, and the publish step then refused the disk - `allocates
                    # 0 MiB, below the 512 MiB floor`. The picture still decides; this only asks whether
                    # the install can be over, with the same floor the publish step enforces.
                    written = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
                    if written < 512:
                        step.note("the frame looks finished but the disk has only %d MiB written" % written)
                        await step.sleep(15)
                        continue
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
    # THE SIZE THAT MATTERS IS THE ALLOCATED ONE. `disk.raw` is a sparse file, so `st_size` is
    # the whole virtual size (64-128 GiB) whether the installer wrote one byte or ten gigabytes -
    # MEASURED: `truncate -s 8G` reports 8192 MiB by `stat` and 0 MiB by `du`. A floor read from
    # `st_size` therefore passes on an EMPTY disk, which is the exact failure it exists to catch.
    size_mib = AsyncEasyVM.allocated_bytes(str(disk)) >> 20 if disk.exists() else 0
    if size_mib < 512:
        raise SystemExit("the disk is %d MiB after the install - the installer never wrote to it, so "
                         "a click did not reach its disk (the last logged step is the one to read)"
                         % size_mib)

    log_step("compress the disk", "%s -> %s" % (disk.name, out.name))
    await vm.compress(str(disk), str(out))
    log_step("published disk", "%s, %.1f MiB allocated"
             % (out.name, AsyncEasyVM.allocated_bytes(str(out)) / 2**20))
