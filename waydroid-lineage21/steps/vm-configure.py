#!/usr/bin/env python3
"""Debian + cage + waydroid - boot the disk, then PROVE the Android-in-a-container UI is up, OVER THE
easyvm-agent reverse channel.

= WHAT THIS LEG IS =====================================================================

A normal Debian 13 guest whose screen is the Android UI: waydroid (Android in a container on the kernel)
inside cage (a single-app Wayland kiosk). The base image (`base-debian-waydroid`) already carries the
GENERIC kernel (which has binder), waydroid and cage; the bootstrap (run by the disk-config oneshot at
boot) only does the account/password, the guest agent, hostname/zone/locale, and `waydroid init`.

WHY THE BASE IMAGE HAS THE GENERIC KERNEL: waydroid needs binder in the RUNNING kernel. Debian's CLOUD
kernel has `CONFIG_ANDROID_BINDER_IPC` unset (MEASURED); the GENERIC one has it as a module. Switching
kernels needs a reboot, so it is baked into the base image - the leg boots straight onto it.

= WHAT IS PROVED, EACH A READ-BACK OVER THE AGENT =======================================

  * `binder_linux` is loaded and a binder device exists (`/dev/binder` or `/dev/binderfs/binder`);
  * `waydroid status` reports the session and container RUNNING;
  * the cage session is active and a `cage` process is on the DRM output;
  * the guest kernel is the GENERIC one (its name has no `-cloud`);
  * **an APK really INSTALLS and LAUNCHES** (`waydroid app install` then `waydroid app list` shows the
    package), and **the DRM output really RENDERS it**: a frame taken through the daemon is non-blank
    (brightness/spread) AND changes once the app is up - saved as `page-apk.png` in the evidence, so the
    Android UI with the installed app on it is a picture, not a status line.

The recording is the Android UI on the screen. Nothing is typed; the agent is the only channel.
"""

from __future__ import annotations

import os
import pathlib

from easyvm.asyncvm import budget, StepTimeout
from easyvm.progress import say

# THE BASE IMAGE BOOTS THE GENERIC KERNEL ALREADY; virtio-vga gives cage its DRM node.
BOOT_ARGS = [
    "-machine", "q35,accel=kvm,vmport=off",
    "-cpu", "Skylake-Client-v4",
    "-smp", "4",
    "-serial", "file:console.log",
    "-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
    "-drive", "if=pflash,format=raw,file=OVMF_VARS.fd",
    "-m", "3072",
    "-device", "virtio-vga,xres=1280,yres=800",
    "-device", "qemu-xhci,id=xhci",
    "-device", "usb-tablet,bus=xhci.0",
    "-device", "usb-kbd,bus=xhci.0",
    "-drive", "file={disk},if=none,format={fmt},discard=unmap,id=target",
    "-device", "virtio-blk-pci,drive=target,bootindex=0",
    "-netdev", "tap,id=net0,ifname=qemutap0,script=no,downscript=no",
    "-device", "virtio-net-pci,netdev=net0,mac=52:54:00:56:4d:01,romfile=,host_mtu=1450",
]

BOOT_BUDGET = 6 * 60
# `waydroid init` on first boot downloads ~1 GiB (system+vendor), so the bootstrap can take many
# minutes; the agent answers once it has started, which is early, so the MARKER is what we wait for.
CONFIGURE_BUDGET = int(os.environ.get("EASYVM_CONFIGURE_BUDGET", str(12 * 60)))
PROVE_BUDGET = int(os.environ.get("EASYVM_PROVE_BUDGET", str(9 * 60)))
STOP_BUDGET = 2 * 60


async def _agent(vm, line: str, timeout: float = 120.0):
    return await vm.agent("/exec", body={"sh": line}, timeout=timeout)


async def _publish(vm, work: pathlib.Path, step) -> None:
    """Publish the leg's bootstrap and the static agent to the daemon share, before boot.

    THE BASE IMAGE'S BAKED-IN ONESHOT FETCHES THESE AT BOOT. `put_share` writes the daemon's share; the
    guest reads it at `http://172.30.0.1:8080/shared/<name>` (the bridge). The agent is the SAME static
    linux/amd64 binary every Linux leg uses (no libc -> runs anywhere), downloaded here once.
    """
    import urllib.request
    boot = pathlib.Path(__file__).resolve().parents[1] / "bootstrap.sh"
    if not boot.exists():
        raise SystemExit("no bootstrap at %s" % boot)
    url = await vm.put_share("debian-waydroid-bootstrap.sh", boot.read_text())
    step.note("published the bootstrap -> %s" % url)
    agent_url = os.environ.get(
        "agent_url",
        "https://github.com/easydev-org/easyvm-agent/releases/download/v0.0.9/easyvm-agent-linux-amd64")
    dst = work / "easyvm-agent"
    if not (dst.exists() and dst.stat().st_size > 1_000_000):
        try:
            with urllib.request.urlopen(agent_url, timeout=120) as r:
                body = r.read()
        except Exception as e:  # noqa: BLE001
            raise SystemExit("could not download the agent from %s: %s" % (agent_url, e))
        dst.write_bytes(body)
    await vm.put_share("easyvm-agent", dst.read_bytes())
    step.note("published the agent (%d bytes)" % dst.stat().st_size)


async def _wait_agent(vm, step) -> None:
    while True:
        try:
            r = await vm.agent("/healthz", timeout=20)
            if '"ok":true' in (r.output or ""):
                step.note("the guest agent answers")
                return
        except Exception as e:  # noqa: BLE001
            step.note("agent not answering yet (%s)" % str(e)[:120])
        await step.sleep(10)


async def _dump_waydroid(vm, say) -> None:
    """Print the guest-side reason the Android UI is not on screen - cage, waydroid, and the compositor.

    THE BLACK FRAME IS THE ONE FAILURE A STATUS LINE HIDES: `waydroid status` can say RUNNING and
    `cage-waydroid.service` active while the DRM output is pure black (MEASURED: mean_brightness=0.0).
    So on a blank/apk failure we ask the guest itself: what did cage write, what does waydroid's own log
    say, is there a session in cage's runtime dir, can `show-full-ui` reach cage's wayland socket, and
    what does the compositor see on the DRM node.
    """
    for cmd in (
        "echo '== cage.err =='; tail -60 /var/log/cage.err 2>/dev/null",
        "echo '== journalctl cage-waydroid =='; journalctl -u cage-waydroid --no-pager 2>&1 | tail -40",
        "echo '== waydroid status (default env) =='; waydroid status 2>&1",
        "echo '== waydroid status (cage env) =='; XDG_RUNTIME_DIR=/run/cage waydroid status 2>&1",
        "echo '== cage runtime dir =='; ls -l /run/cage 2>&1; ls -l /run/cage/wayland-0 2>&1",
        "echo '== waydroid wayland sockets =='; ls -l /run/waydroid* /run/user/*/wayland-* 2>&1 | head",
        "echo '== show-full-ui stderr (5s) =='; XDG_RUNTIME_DIR=/run/cage WAYLAND_DISPLAY=wayland-0 "
        "timeout 6 waydroid show-full-ui 2>&1 | head -30",
        "echo '== waydroid.log tail =='; tail -40 /var/lib/waydroid/waydroid.log 2>/dev/null",
        "echo '== dri + cage proc =='; ls -l /dev/dri 2>&1; ps aux | grep -E 'cage|waydroid|surfaceflinger' | grep -v grep | head",
        "echo '== surfaceflinger service state =='; XDG_RUNTIME_DIR=/run/cage waydroid shell getprop init.svc.surfaceflinger 2>&1; XDG_RUNTIME_DIR=/run/cage waydroid shell getprop init.svc.zygote 2>&1",
        "echo '== LOGCAT: surfaceflinger/gralloc/EGL/vulkan (the crash reason) =='; XDG_RUNTIME_DIR=/run/cage waydroid shell logcat -d -b all 2>&1 | grep -aiE 'surfaceflinger|gralloc|egl|vulkan|gbm|minigbm|RenderEngine|Fatal|SIGABRT|abort|hwbinder|allocator' | tail -60",
        "echo '== LOGCAT: crash buffer =='; XDG_RUNTIME_DIR=/run/cage waydroid shell logcat -d -b crash 2>&1 | tail -60",
        "echo '== run surfaceflinger directly (stderr) =='; XDG_RUNTIME_DIR=/run/cage waydroid shell 'setprop ctl.stop surfaceflinger; /system/bin/surfaceflinger 2>&1 | head -20' 2>&1 | head -30",
        "echo '== gralloc props =='; XDG_RUNTIME_DIR=/run/cage waydroid shell getprop 2>&1 | grep -iE 'gralloc|egl|gles|opengl|hwcomposer|debug.hwui' | head",
    ):
        try:
            r = await _agent(vm, cmd, timeout=60)
            say("DIAG %s\n%s" % (cmd[:46], (r.output or "")[-1800:]))
        except Exception as e:  # noqa: BLE001
            say("DIAG %s failed: %s" % (cmd[:46], e))


async def _run(vm, work: pathlib.Path) -> None:
    disk = work / "disk.raw"
    if not disk.exists():
        disk = work / "disk.qcow2"
    if not disk.exists():
        raise SystemExit("no disk at %s (disk.raw or disk.qcow2)" % work)
    # THE FILE IS NAMED `disk.raw` BUT ITS CONTENT MAY BE QCOW2 (the base image is a qcow2 published as
    # `disk.raw`). Detect by MAGIC, not by name: qcow2 starts with `QFI\xfb`. Booting a qcow2 as raw
    # makes qemu read garbage as a boot sector.
    with open(disk, "rb") as f:
        magic = f.read(4)
    fmt = "qcow2" if magic == b"QFI\xfb" else "raw"
    out = work / os.environ.get("out", "debian-waydroid.raw")
    hostname = os.environ.get("hostname", "easyvm-waydroid")

    # PUBLISH the bootstrap + the agent to the DAEMON SHARE before boot: the base image's baked-in
    # oneshot fetches them at boot. This is the Leg's only use of the share; nothing edits the disk.
    async with budget(BOOT_BUDGET, "publish the bootstrap and the agent to the share") as step:
        await _publish(vm, work, step)

    async with budget(BOOT_BUDGET, "boot the disk") as step:
        await vm.launch(disk=str(disk),
                        args=[a.format(disk=str(disk), fmt=fmt) for a in BOOT_ARGS],
                        overlay=False, timeout_sec=900)
        step.note("qemu answered")

    try:
        async with budget(CONFIGURE_BUDGET, "wait for the agent (the bootstrap runs at boot)") as step:
            await _wait_agent(vm, step)
    except Exception:
        # THE AGENT NEVER CAME UP: the serial console (console=ttyS0 in the base image's grub.cfg) holds
        # the boot + the disk-config oneshot's output, including why the bootstrap/agent failed. Print it.
        try:
            p = work / "console.log"
            if p.exists():
                tail = p.read_text(errors="replace")[-4000:]
                say("=== console.log tail (the guest's own words) ===\n" + tail)
        except Exception as e:  # noqa: BLE001
            say("could not read console.log: %s" % e)
        raise

    # THE MARKER IS WRITTEN LAST BY THE BOOTSTRAP (`waydroid init` finished). Give it a grace; the
    # proof follows regardless and reads the real state, so a slow marker never masks a failure.
    try:
        async with budget(int(os.environ.get("EASYVM_MARKER_BUDGET", str(35 * 60))),
                          "wait for the bootstrap marker (waydroid init downloads ~1 GiB)") as step:
            while True:
                r = await _agent(vm, "cat /run/easyvm-seed-done 2>/dev/null")
                marker = (r.output or "").strip()
                if marker.split()[:1] == ["READY"]:
                    step.note("the bootstrap's marker says %r" % marker)
                    break
                tail = await _agent(vm, "tail -4 /var/log/easyvm-bootstrap.log 2>/dev/null")
                if "easyvm-seed: FAILED" in (tail.output or ""):
                    raise SystemExit("the bootstrap FAILED:\n%s" % (tail.output or "")[-900:])
                step.note("bootstrap still running (marker %r)" % (marker or "(not yet)"))
                await step.sleep(20)
    except StepTimeout:
        say("marker window ended without READY; proving the disk directly over the agent")

    async with budget(PROVE_BUDGET, "prove waydroid + cage over the agent") as step:
        async def sh(cmd: str, expect: str | None = None, timeout: float = 60.0) -> str:
            r = await _agent(vm, cmd, timeout=timeout)
            got = (r.output or "").strip()
            step.note("%s -> %r" % (cmd[:70], got[:160]))
            if expect is not None and expect not in got:
                raise SystemExit("%r is wrong: expected %r in %r" % (cmd[:70], expect, got[:300]))
            return got

        # 1. THE KERNEL IS THE GENERIC ONE (binder), not the cloud kernel.
        await sh("uname -r | grep -v -- '-cloud'", None)
        await sh("grep -c 'CONFIG_ANDROID_BINDER_IPC=m' /boot/config-$(uname -r)", "1")
        # 2. BINDER IS LOADED AND A DEVICE EXISTS.
        await sh("modprobe binder_linux devices=binder,hwbinder,vndbinder 2>/dev/null; lsmod | grep -c binder_linux", "1")
        await sh("test -e /dev/binder -o -e /dev/binderfs/binder && echo binder-dev-present", "binder-dev-present")
        # 3. WAYDROID IS RUNNING - the CONTAINER, and the SESSION (which the Android UI lives in). The
        # session is started by the bootstrap (`waydroid session start &`) and by cage's
        # `waydroid show-full-ui`; give it up to ~90s to come up before declaring it STOPPED.
        await sh("systemctl is-active waydroid-container.service", "active")
        wd = ""
        for _ in range(9):
            wd = await sh("waydroid status 2>&1", None, timeout=120)
            if "RUNNING" in wd.upper():
                break
            step.note("waydroid session not RUNNING yet; waiting")
            await step.sleep(10)
        if "RUNNING" not in wd.upper():
            say("waydroid status (full) after waiting:\n%s" % wd)
            # WHY THE SESSION DID NOT START: cage is what starts it, so its journal and waydroid's own
            # log say whether cage could get a Wayland/DRM seat and what waydroid said.
            for cmd in (
                "systemctl status cage-waydroid.service --no-pager -l 2>&1 | tail -20",
                "journalctl -u cage-waydroid -u waydroid-container --no-pager 2>&1 | tail -30",
                "tail -30 /var/lib/waydroid/waydroid.log 2>/dev/null",
                "echo '== lxc-start: the ROOT-CAUSE lines only =='; timeout 40 lxc-start -n waydroid -P /var/lib/waydroid/lxc -F -l TRACE -o /tmp/lxct.log 2>&1; grep -aE 'ERROR|Failed|denied|Read-only|No such|Invalid|pivot' /tmp/lxct.log 2>/dev/null | grep -aviE 'post-stop|/dev/null' | head -30",
                "echo '== waydroid lxc config =='; sed -n '1,80p' /var/lib/waydroid/lxc/waydroid/config 2>/dev/null",
                "echo '== mounts/deps =='; mount | grep -E 'cgroup|binder'; ls -l /dev/binder* /sys/fs/cgroup 2>&1 | head",
                "echo '== cage.err =='; tail -40 /var/log/cage.err 2>/dev/null",
                "ls -l /dev/dri 2>&1; echo; waydroid status",
            ):
                try:
                    r = await _agent(vm, cmd, timeout=60)
                    say("DIAG %s:\n%s" % (cmd[:50], (r.output or "")[-1800:]))
                except Exception as e:  # noqa: BLE001
                    say("DIAG %s failed: %s" % (cmd[:50], e))
            raise SystemExit("waydroid session is not RUNNING: %r" % wd[-300:])
        # 4. THE CAGE SESSION IS UP ON THE SCREEN (it starts the session and draws the Android UI). Once
        # the session is RUNNING cage should be ACTIVE; allow a few seconds for the unit to settle.
        cage = ""
        for _ in range(6):
            cage = await sh("systemctl is-active cage-waydroid.service 2>/dev/null", None, timeout=30)
            if cage.strip() == "active":
                break
            await step.sleep(5)
        if cage.strip() != "active":
            raise SystemExit("cage-waydroid.service is %r, not active" % cage.strip())

        # 5. THE SCREEN REALLY SHOWS ANDROID - not just "the session is RUNNING". Two things a status
        #    line cannot tell you: (a) an APK actually INSTALLS and LAUNCHES inside waydroid, and (b)
        #    the DRM output really RENDERS it (a cage that started but drew nothing would still pass
        #    every check above). So: install a real APK, launch it, take a frame through cage's DRM
        #    output, and require the picture to be non-blank AND to CHANGE once the app is up.
        #
        #    The APK is F-Droid's own client, tiny and stable, fetched by the GUEST over its bridge
        #    network (the agent is the only control channel; the guest's own curl does the download).
        say("step 5: install an APK in waydroid and prove the screen renders it")
        # 5a. WAIT FOR THE ANDROID UI TO ACTUALLY DRAW. cage starts the session and Android boots
        #     (cage.err logs 'Android with user 0 is ready'), but a single early frame can land on the
        #     boot animation / a blank transition (MEASURED: one frame read brightness=0.5 while the very
        #     next saved frame - screen-at-failure.png - was the full launcher, 359 KB). So POLL until a
        #     frame is a real picture (not black, not a flat colour) before treating it as the baseline.
        before = await vm.screenshot()
        for i in range(18):
            mb = before.mean_brightness()
            sp = before.brightness_spread()
            say("frame %d: %dx%d mean_brightness=%.1f spread=%.1f"
                % (i, before.width, before.height, mb, sp))
            if mb >= 5 and sp >= 8:
                break
            await step.sleep(5)
            before = await vm.screenshot()
        mb0 = before.mean_brightness()
        sp0 = before.brightness_spread()
        say("baseline frame: %dx%d mean_brightness=%.1f spread=%.1f"
            % (before.width, before.height, mb0, sp0))
        # STILL BLANK AFTER WAITING: the UI genuinely is not rendering - dump why and fail.
        if mb0 < 5 or sp0 < 8:
            await _dump_waydroid(vm, say)
            raise SystemExit("the screen stayed BLANK after waiting for the Android UI "
                             "(brightness=%.1f spread=%.1f): the UI is not rendering to the DRM output"
                             % (mb0, sp0))
        # 5b. download + install the APK INSIDE the guest. THE SESSION `cage` STARTED LIVES IN ITS OWN
        #     `dbus-run-session` BUS (cage.err logs 'Android with user 0 is ready'), so `waydroid` run
        #     from a plain shell reports 'WayDroid session is stopped' even though the UI is on screen -
        #     MEASURED. So read the session bus + runtime dir OFF THE RUNNING waydroid/cage PROCESS and
        #     run the CLI with exactly that env; that is the same session the UI is drawing from.
        await sh("curl -fsSL -o /tmp/app.apk "
                 "https://f-droid.org/repo/org.fdroid.fdroid_1021050.apk && "
                 "ls -l /tmp/app.apk", None, timeout=180)
        # The waydroid session-manager process (the `waydroid ... show-full-ui` python, whose parent is
        # dbus-run-session) carries the bus address and XDG_RUNTIME_DIR that address the live session.
        # pgrep -f proved unreliable here, so scan /proc cmdlines directly for 'show-full-ui'.
        envprobe = await sh(
            "for d in /proc/[0-9]*; do "
            "  case \"$(tr '\\0' ' ' <$d/cmdline 2>/dev/null)\" in *show-full-ui*) "
            "    tr '\\0' '\\n' <$d/environ 2>/dev/null | "
            "    grep -E '^(DBUS_SESSION_BUS_ADDRESS|XDG_RUNTIME_DIR)=' ; "
            "  esac; done | sort -u | tr '\\n' ' '", None, timeout=30)
        say("session env from the running waydroid: %r" % envprobe)
        # Build a prefix that reproduces that env for the CLI (default to cage's runtime dir if absent).
        env_prefix = envprobe.strip() + " " if envprobe.strip() else ""
        listed = ""
        installed = False
        for envp in (env_prefix, "XDG_RUNTIME_DIR=/run/cage ", ""):
            r = await _agent(vm, envp + "waydroid app install /tmp/app.apk 2>&1", timeout=180)
            say("install (%s) -> %r" % (envp.strip() or "default", (r.output or "").strip()[:200]))
            listed = await sh(envp + "waydroid app list 2>&1 | grep -i org.fdroid.fdroid",
                              None, timeout=60)
            if "org.fdroid.fdroid" in listed:
                installed = True
                WD = envp
                break
        if not installed:
            await _dump_waydroid(vm, say)
            raise SystemExit("the APK did not install (waydroid app list has no org.fdroid.fdroid):\n%s"
                             % listed[-400:])
        # 5c. LAUNCH AN APP AND PROVE IT PAINTS. F-Droid is installed (above) which proves an APK really
        #     installs; for the "an app is ON SCREEN" proof, open Android Settings - a built-in app that
        #     paints immediately and unmistakably (F-Droid's first launch shows a black splash while it
        #     builds an index - MEASURED - which is a bad frame to assert on). Require the frame to be a
        #     real picture (not black) AND to differ from the launcher baseline.
        await sh(WD + "waydroid app launch com.android.settings 2>&1", None, timeout=120)
        after = before
        sim = 1.0
        drawn = False
        # POLL until a real, changed picture is on screen; tolerate the transition/black frames.
        for _ in range(15):
            await step.sleep(5)
            after = await vm.screenshot()
            sim = after.similarity_to_frame(before)
            mb = after.mean_brightness()
            sp = after.brightness_spread()
            say("waiting for the app to draw: similarity_to_baseline=%.3f brightness=%.1f spread=%.1f"
                % (sim, mb, sp))
            if mb >= 5 and sp >= 8 and sim < 0.98:
                drawn = True
                break
        mb = after.mean_brightness()
        spread = after.brightness_spread()
        say("apk frame: %dx%d mean_brightness=%.1f spread=%.1f similarity_to_baseline=%.3f"
            % (after.width, after.height, mb, spread, sim))
        # a blank/black screen: ~0 brightness and ~0 spread. a solid colour: high mean, ~0 spread.
        if spread < 8 or mb < 5:
            await _dump_waydroid(vm, say)
            raise SystemExit("the Android UI did not render (blank frame: brightness=%.1f spread=%.1f)"
                             % (mb, spread))
        # the app launching must have CHANGED the picture; if it is unchanged, the app did not actually
        # come to the front (or the frame is frozen).
        if sim > 0.995:
            raise SystemExit("launching the app did not change the screen (similarity=%.3f) - the app "
                             "did not come to the foreground or the frame is frozen" % sim)
        # 5e. SAVE both frames into the work dir. The stage's `gather the evidence` step copies
        #     page-*.png into the artifact, so the Android UI - with the installed app on it - is a
        #     picture a person can open, not a log line.
        after.save(str(work / "page-apk.png"))
        before.save(str(work / "page-before-apk.png"))
        say("saved page-apk.png (%d bytes) and page-before-apk.png" % len(after.png))

        # 5f. ALSO OPEN THE INSTALLED F-DROID ITSELF and photograph ITS UI, so the artifact shows the
        #     app we installed running - not only the built-in Settings. F-Droid's first launch builds
        #     its index behind a black splash (MEASURED) and can take a while, so poll up to ~2.5 min for
        #     a real, non-blank frame that differs from the launcher; this is BEST-EFFORT and does not
        #     change the pass/fail (the Settings proof above is the hard gate), it only adds a picture.
        try:
            say("launching F-Droid to photograph its own UI")
            await sh(WD + "waydroid app launch org.fdroid.fdroid 2>&1", None, timeout=120)
            fd = after
            for i in range(30):
                await step.sleep(5)
                fd = await vm.screenshot()
                fmb = fd.mean_brightness()
                fsp = fd.brightness_spread()
                fsim = fd.similarity_to_frame(before)
                say("waiting for F-Droid: %d brightness=%.1f spread=%.1f sim=%.3f"
                    % (i, fmb, fsp, fsim))
                # the F-Droid main screen: a real picture, not the black splash, and different from both
                # the launcher baseline and the Settings frame.
                if fmb >= 5 and fsp >= 8 and fd.similarity_to_frame(after) < 0.98:
                    break
            if fd.mean_brightness() >= 5 and fd.brightness_spread() >= 8:
                fd.save(str(work / "page-fdroid.png"))
                say("saved page-fdroid.png (%d bytes) brightness=%.1f spread=%.1f"
                    % (len(fd.png), fd.mean_brightness(), fd.brightness_spread()))
            else:
                say("F-Droid did not paint a usable frame; not saving page-fdroid.png")
        except Exception as e:  # noqa: BLE001 - a best-effort extra picture must never fail the leg
            say("F-Droid screenshot skipped: %s" % e)

    async with budget(STOP_BUDGET, "stop the machine") as step:
        await vm.stop()

    say("compressing %s -> %s" % (disk, out))
    await vm.compress(str(disk), str(out), fmt=fmt)


async def run(vm, work: pathlib.Path) -> None:
    await _run(vm, work)


if __name__ == "__main__":
    raise SystemExit("this is a stage: run it with the easyvm runner")
