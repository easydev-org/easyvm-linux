#!/usr/bin/env python3
"""ubuntu — CAN THE CONSOLE LOG IN AT ALL, AND WITH WHICH PASSWORD? Boot and TRY, several times.

= WHY THIS IS A LOGIN SMOKE AND NOT A "did it start" SMOKE =============================

The ubuntu ssh stage keeps failing at the console login: the user name `vmuser` arrives intact, the
`Password:` prompt appears, and then `Login incorrect` - every time, even at 1 s per character and five
tries. The name arriving and the password not is NOT random keystroke loss (that would drop the name too).
Two possibilities, and one boot cannot tell them apart:

    1. the disk's password is not `admin1`; or
    2. something about the PASSWORD input specifically is wrong.

So this boots the published disk, waits for a text console, and tries a SET of candidate passwords, a
few times each, reporting which password (if any) logs in and after how many attempts. If none of the
candidates ever logs in, the disk's account is the problem; if `admin1` logs in on some attempts and not
others, it is keystroke loss; if a DIFFERENT string logs in, the password is simply not what the stage
types.

IT PUBLISHES NOTHING. One boot, overlay=False, stopped at the end.
"""

from __future__ import annotations

import asyncio
import os
import pathlib

from easyvm.asyncvm import AsyncEasyVM, budget
from easyvm.progress import step as log_step

BOOT_TIMEOUT = 300
MACHINE = 'q35,accel=kvm,vmport=off'
# THE SSH STAGE'S VECTOR.
ARGS = ["-machine", MACHINE] + ['-cpu', 'Skylake-Client-v4', '-smp', '4', '-drive', 'if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd', '-drive', 'if=pflash,format=raw,file=OVMF_VARS.fd', '-m', '4096', '-chardev', 'socket,id=qga0,path=qga.sock,server=on,wait=off', '-device', 'virtio-serial', '-device', 'virtserialport,chardev=qga0,name=org.qemu.guest_agent.0', '-device', 'virtio-vga,xres=1920,yres=1080', '-device', 'qemu-xhci,id=xhci', '-device', 'usb-tablet,bus=xhci.0', '-device', 'usb-kbd,bus=xhci.0', '-drive', 'file=disk.raw,if=none,format=raw,discard=unmap,id=target', '-device', 'virtio-blk-pci,drive=target,bootindex=0', '-audiodev', 'none,id=snd0', '-device', 'ich9-intel-hda', '-device', 'hda-duplex,audiodev=snd0', '-netdev', 'tap,id=net0,ifname=qemutap0,script=no,downscript=no', '-device', 'virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450']

# = THE INSTALLER MAY RENAME THE ACCOUNT. `ubuntu/steps/install.py` records that THIS installer
# REFORMATS `vmuser` to `vm-user` (it will not accept a name without a separator), so the account the
# disk actually has might be `vm-user`, not `vmuser` - which would explain a login that echoes the name
# and then refuses the password: `vmuser` is not an account at all. So BOTH are tried.
USERS = [u for u in os.environ.get("SMOKE_USERS", "vmuser:vm-user").split(":") if u]
# THE CANDIDATES, MOST LIKELY FIRST. `admin1` is what the install types; `vmpass` is what the seeder
# sets; the rest are common defaults, in case the install's account page set something else.
PASSWORDS = [p for p in os.environ.get(
    "SMOKE_PASSWORDS", "admin1:admin:vmpass:vmuser:ubuntu:password:123456").split(":") if p]
TRIES_PER_PASSWORD = int(os.environ.get("SMOKE_TRIES", "2"))
SETTLE_SECONDS = 75   # let the guest draw its greeter/console before we touch the keyboard


def _daemon_paths(args: list[str], daemon_work: str) -> list[str]:
    out = list(args)
    for i, a in enumerate(out):
        if a.startswith("file="):
            name, sep, rest = a[len("file="):].partition(",")
            if not name.startswith("/"):
                out[i] = "file=" + daemon_work.rstrip("/") + "/" + name + sep + rest
    return out


def _text(frame) -> str:
    try:
        return frame.read_text() or ""
    except Exception:  # noqa: BLE001
        return ""


def _state(text: str) -> str:
    low = text.lower().replace("passuord", "password").replace("assuord", "password")
    lines = [ln.rstrip().rstrip(":").rstrip() for ln in low.splitlines()]
    if any("login:" in ln and not ln.strip().startswith("last") for ln in lines) \
            or any(ln.endswith("login") for ln in lines):
        return "login"
    if any("password" in ln for ln in lines):
        return "password"
    if any(":~$" in ln or "~$" in ln or "~#" in ln for ln in lines):
        return "shell"
    return ""


async def run(vm: AsyncEasyVM, work: pathlib.Path) -> None:
    daemon_work = os.environ.get("EASYVM_DAEMON_WORK", "/work")
    disk = work / "disk.raw"
    if not disk.exists():
        raise SystemExit("no disk at %s" % disk)

    log_step("boot ubuntu", "then try to log in at the console with several passwords")
    async with budget(BOOT_TIMEOUT, "boot") as step:
        await vm.launch(disk=str(disk), args=_daemon_paths(ARGS, daemon_work),
                        overlay=False, timeout_sec=BOOT_TIMEOUT)
        step.note("qemu answered")

    async with budget(SETTLE_SECONDS + 30, "settle") as step:
        await step.sleep(SETTLE_SECONDS)

    # = SWITCH TO A TEXT CONSOLE, after the settle (the same order the ssh stage now uses) =========
    log_step("switch to a console")
    text = ""
    for chord in ("ctrl+alt+f2", "ctrl+alt+f3", "ctrl+alt+f4"):
        await vm.key(chord)
        await asyncio.sleep(9)
        text = _text(await vm.screenshot())
        log_step("after %s: state=%r text=%r" % (chord, _state(text), text[-70:].replace("\n", " ")))
        if _state(text):
            break

    # = TRY EACH USER x PASSWORD, EACH UP TO TRIES_PER_PASSWORD TIMES ===========================
    outcomes: dict[str, str] = {}
    winner = None
    for user in USERS:
        for pw in PASSWORDS:
            if winner:
                break
            got_in = False
            for attempt in range(1, TRIES_PER_PASSWORD + 1):
                # get back to a login prompt
                for _ in range(4):
                    cur = _state(text)
                    if cur == "login":
                        break
                    if cur in ("", "shell"):
                        await vm.key("ctrl+c")
                        await asyncio.sleep(1)
                        await vm.key("ret")
                        await asyncio.sleep(2)
                    text = _text(await vm.screenshot())
                for mod in ("ctrl", "alt", "shift"):
                    await vm.key(mod)
                    await asyncio.sleep(0.2)
                await vm.type(user, gap_ms=400)
                await vm.key("ret")
                await asyncio.sleep(3)
                for _ in range(6):
                    if _state(_text(await vm.screenshot())) == "password":
                        break
                    await asyncio.sleep(2)
                await asyncio.sleep(3)
                await vm.type(pw, gap_ms=1000)
                await vm.key("ret")
                await asyncio.sleep(4)
                frame = await vm.screenshot()
                text = _text(frame)
                (work / ("try-%s-%s-%d.png" % (user, pw, attempt))).write_bytes(frame.png)
                if "login incorrect" in text.lower():
                    log_step("user %r pw %r try %d: Login incorrect (text %r)"
                             % (user, pw, attempt, text[-60:].replace("\n", " ")))
                    continue
                await vm.type("echo SMOKE_OK", gap_ms=200)
                await vm.key("ret")
                await asyncio.sleep(3)
                text = _text(await vm.screenshot())
                if ("SMOKE_OK" in text.upper()) or _state(text) == "shell":
                    log_step("user %r pw %r try %d: LOGGED IN" % (user, pw, attempt))
                    got_in = True
                    winner = (user, pw)
                    break
                log_step("user %r pw %r try %d: no refusal, no shell (text %r)"
                         % (user, pw, attempt, text[-60:].replace("\n", " ")))
            outcomes["%s / %s" % (user, pw)] = "IN" if got_in else "rejected"

    log_step("SUMMARY of console logins:")
    for label, res in outcomes.items():
        log_step("  %-20s %s" % (label, res))
    good = [k for k, r in outcomes.items() if r == "IN"]
    if not good:
        raise SystemExit("NO user x password logged in - tried users %r, passwords %r; the disk's "
                         "account takes none (not keystroke loss - the name echoes). The account name "
                         "or password itself is wrong." % (USERS, PASSWORDS))
    log_step("RESULT: the console logs in with user/password = %s" % (winner,))

    try:
        await vm.stop()
    except Exception:  # noqa: BLE001
        pass
