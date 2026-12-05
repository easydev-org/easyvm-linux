#!/usr/bin/env python3
"""Build the `base-debian-waydroid` disk: a Debian 13 cloud qcow2 with the GENERIC kernel (which has
binder), waydroid and cage, so a leg boots straight into a binder-capable Android-container host.

= WHY THIS IS A SEPARATE BASE IMAGE AND NOT PART OF THE LEG'S BOOTSTRAP ==================

waydroid needs binder to be in the RUNNING kernel. The Debian CLOUD kernel has
`CONFIG_ANDROID_BINDER_IPC` unset (MEASURED); the GENERIC `linux-image-amd64` has it as a module.
A single-boot "install generic then use it" cannot work - the running kernel is already the wrong one,
and switching kernels needs a reboot. So the generic kernel is baked into a base image ONCE here, and
every leg boot is already on it.

= HOW IT EDITS THE IMAGE ================================================================

The same proven offline machinery `scripts/seed.py` uses: qemu-img to raw, find the root partition,
`debugfs rdump /` it to a directory, chroot `apt-get` in that directory (native amd64, no qemu-user),
then `mke2fs -d <dir> -U <original-uuid>` to write a new ext4 IN PLACE at the partition offset -
keeping the filesystem UUID so GRUB's `root=UUID=` still matches.

= WHAT IT INSTALLS =====================================================================

  linux-image-amd64        the generic kernel (binder module)
  firmware-linux-free      virtio/net if any module is needed early
  waydroid                 from trixie-backports (Debian 13 route) or the waydro.id repo
  cage, seatd              the kiosk compositor and the seat manager
  lxc, nftables, curl, ca-certificates
and it writes the binder module-load config and the cage systemd unit.

usage: build-base.py OUT.qcow2 [--in cloud.qcow2]
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

# REUSE the offline-chroot machinery rather than copy it. seed.py's functions are module level and its
# main() only runs under __main__, so importing it is safe.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import seed  # noqa: E402


def log(m):
    print("[build-base] " + m, flush=True)


MODULES_LOAD = "binder_linux\n"

MODPROBE = "options binder_linux devices=binder,hwbinder,vndbinder\n"

# THE CAGE UNIT. cage presents ONE app full-screen on the DRM/KMS output; `waydroid show-full-ui` is
# that app, so the first thing on the screen is the Android UI. After waydroid-container, which owns
# the LXC session, and on seat0/tty1 which seatd/logind give it.
CAGE_UNIT = """[Unit]
Description=waydroid in cage (the Android UI, full screen)
After=waydroid-container.service seatd.service systemd-user-sessions.service
Wants=waydroid-container.service
# Run on tty1 as a kiosk; getty@tty1 is masked so nothing else owns the VT.
Conflicts=getty@tty1.service
[Service]
# CAGE ON DRM, HEADLESS. virtio-vga gives /dev/dri/card0. There is no input DEVICE to libinput to find in
# a headless VM, and cage CRASHES (status=1/HUP, a restart loop - MEASURED) if libinput fails to init, so
# WLR_LIBINPUT_NO_DEVICES=1 lets it come up with no seat input. WLR_BACKENDS=drm pins the backend.
Environment=XDG_RUNTIME_DIR=/run/cage
Environment=XDG_SESSION_TYPE=wayland
Environment=WLR_BACKENDS=drm
Environment=WLR_LIBINPUT_NO_DEVICES=1
# SOFTWARE RENDERING: virtio-vga in this VM has no GL/EGL, and wlroots' GL renderer then fails and cage
# exits 1 (MEASURED: caused a restart loop). pixman is the CPU renderer and needs no GPU. If the guest
# gains a GL-capable virtio-gpu this can be dropped.
Environment=WLR_RENDERER=pixman
Environment=WLR_NO_HARDWARE_CURSORS=1
ExecStartPre=/bin/mkdir -p /run/cage
ExecStartPre=/bin/chmod 0700 /run/cage
# A SESSION D-BUS IS REQUIRED. `waydroid show-full-ui` starts the Android session via `dbus-launch`,
# which FAILS with "org.freedesktop.DBus.Error.Spawn.ExecFailed: /usr/bin/dbus-launch terminated
# abnormally" when there is no user session bus (MEASURED - a kiosk has no login session). dbus-run-session
# gives the whole cage tree its own session bus, so waydroid's session start succeeds.
ExecStart=/bin/sh -c 'exec dbus-run-session -- /usr/bin/cage -- waydroid show-full-ui 2>>/var/log/cage.err'
Restart=always
RestartSec=3
StandardInput=tty
TTYPath=/dev/tty1
[Install]
WantedBy=multi-user.target
"""


def chroot_run(tree, script, env=None):
    e = env or chroot_env_with_proxy()
    r = subprocess.run(["chroot", str(tree), "/bin/sh", "-c", script],
                       capture_output=True, text=True, env=e)
    return r


def chroot_env_with_proxy():
    """The chroot environment: KEEP the host's proxy IF ONE IS SET.

    `seed.chroot_env()` strips the proxy because in CI a proxy is a LAB artefact. But in a sandbox that
    REQUIRES a proxy to reach a mirror, stripping it makes apt stall on a direct HTTPS fetch (MEASURED:
    `apt-get update` sat for 10+ minutes with no progress on direct). So: if the host has a proxy, pass
    it into the chroot; if not (CI), the chroot goes direct exactly as seed.py intends. This is correct
    for both environments rather than freezing one's assumption.
    """
    e = dict(seed.chroot_env())
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        if os.environ.get(k):
            e[k] = os.environ[k]
            e.pop("no_proxy", None)
            e.pop("NO_PROXY", None)
    return e


def build(in_qcow2: pathlib.Path, out_qcow2: pathlib.Path) -> None:
    work = pathlib.Path(tempfile.mkdtemp(prefix="bb-"))
    base = work / "base.raw"
    tree = work / "rootfs"
    try:
        log("convert %s -> raw (sparse)" % in_qcow2)
        seed.run(["qemu-img", "convert", "-S", "4096", "-O", "raw", str(in_qcow2), str(base)])
        # = GROW THE DISK, OR WAYDROID'S ~2-3 GiB OF IMAGES WILL NOT FIT ==================
        # The cloud image is 3 GiB with ~1.4 GiB free; `waydroid init` downloads a system + vendor image
        # that do not fit there. Resize the raw image out to 16 GiB and grow the LAST partition to fill;
        # the repack below then writes a fresh ext4 of the NEW size. `sgdisk` grows the partition in the
        # backup-GPT-safe way (`-d`+`-n` with the same start), and the ext4 is rebuilt to match.
        GROW_GIB = 16
        seed.run(["qemu-img", "resize", "-f", "raw", str(base), "%dG" % GROW_GIB], check=True)
        # read the root partition geometry, then recreate the partition to the new end
        root0 = seed.find_root(base)
        seed.run(["sgdisk", "-d", "1", base], check=True)
        # start unchanged (262144) to the end of the disk, type Linux filesystem (8300)
        seed.run(["sgdisk", "-n", "1:%d:0" % root0.first_sector, "-t", "1:8300", base], check=True)
        seed.run(["sgdisk", "-v", base], check=False)
        root = seed.find_root(base)
        log("grew disk to %d GiB; root partition now %d MiB (start_sector=%d)"
            % (GROW_GIB, root.bytes >> 20, root.first_sector))
        part = seed.slice_out(base, root, work)
        seed.extract_tree(part, tree, work)
        seed.prepare_chroot(tree)

        # = 1. THE GENERIC KERNEL + WAYDROID + CAGE =====================================
        script = r"""
set -x
export DEBIAN_FRONTEND=noninteractive
# APT: force IPv4 (a chroot here resolves AAAA first and an IPv6 route that does not exist stalls the
# fetch - MEASURED), bounded timeouts, and retries, so a slow mirror fails fast instead of hanging.
printf 'Acquire::ForceIPv4 "true";\nAcquire::http::Timeout "30";\nAcquire::https::Timeout "30";\nAcquire::Retries "3";\n' > /etc/apt/apt.conf.d/99-easyvm-net
apt-get update -o Acquire::Retries=3 || true
# enable trixie-backports for waydroid (the documented Debian 13 route)
echo 'deb http://deb.debian.org/debian trixie-backports main' > /etc/apt/sources.list.d/backports.list || true
apt-get update -o Acquire::Retries=3 || true
# the generic kernel carries binder; waydroid + cage; seatd for the seat; lxc/nftables for waydroid
apt-get install -y --no-install-recommends \
    linux-image-amd64 linux-headers-amd64 firmware-linux-free \
    cage seatd lxc nftables curl ca-certificates dbus dbus-x11 || true
# waydroid: try backports first, then the waydro.id repo
apt-get install -y --no-install-recommends -t trixie-backports waydroid || true
if ! command -v waydroid >/dev/null 2>&1; then
    apt-get install -y curl ca-certificates
    curl -s https://repo.waydro.id | bash -s trixie || true
    apt-get update -o Acquire::Retries=3 || true
    apt-get install -y --no-install-recommends waydroid || true
fi
echo "=== WAYDROID_BIN: $(command -v waydroid || echo MISSING) ==="
echo "=== CAGE_BIN: $(command -v cage || echo MISSING) ==="
grep -h 'CONFIG_ANDROID_BINDER' /boot/config-$(ls /boot/config-* | sed 's#.*config-##' | sort -V | tail -1) 2>/dev/null || true
apt-get clean
rm -rf /var/lib/apt/lists/*
"""
        log("chroot: apt install generic kernel + waydroid + cage (this is the long step)")
        r = chroot_run(tree, script)
        tail = (r.stdout or "")[-2500:] + (r.stderr or "")[-1500:]
        log("chroot output tail:\n" + tail)
        if not (tree / "usr/bin/cage").exists():
            raise SystemExit("[build-base] cage did not install")
        if not (tree / "usr/bin/waydroid").exists():
            raise SystemExit("[build-base] waydroid did not install")

        # = 2. BINDER MODULE LOAD CONFIG ================================================
        (tree / "etc/modules-load.d").mkdir(parents=True, exist_ok=True)
        (tree / "etc/modules-load.d/binder.conf").write_text(MODULES_LOAD)
        (tree / "etc/modprobe.d").mkdir(parents=True, exist_ok=True)
        (tree / "etc/modprobe.d/binder.conf").write_text(MODPROBE)

        # = 3. THE CAGE UNIT ============================================================
        unitd = tree / "etc/systemd/system"
        unitd.mkdir(parents=True, exist_ok=True)
        (unitd / "cage-waydroid.service").write_text(CAGE_UNIT)
        wants = unitd / "multi-user.target.wants"
        wants.mkdir(parents=True, exist_ok=True)
        link = wants / "cage-waydroid.service"
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to("/etc/systemd/system/cage-waydroid.service")
        # MASK getty@tty1 so the serial getty and cage's VT do not fight over tty1 (cage needs the VT).
        (unitd / "getty@tty1.service").symlink_to("/dev/null")
        # seatd must run; waydroid-container too
        for svc in ("seatd", "waydroid-container"):
            w = unitd / "multi-user.target.wants"
            w.mkdir(parents=True, exist_ok=True)
            l = w / (svc + ".service")
            if l.exists() or l.is_symlink():
                l.unlink()
            l.symlink_to("/usr/lib/systemd/system/%s.service" % svc)

        # = 3c. NETWORKING (the cloud image relies on cloud-init to write this; we do not use it) ==
        # WITHOUT THIS THE GUEST HAS NO IP and cannot reach the daemon share at 172.30.0.1:8080 (MEASURED:
        # the oneshot's curl gets "Could not connect ... after 0 ms"). systemd-networkd with a DHCP
        # match on any ethernet brings up the tap lease the daemon's dnsmasq hands out.
        netd = tree / "etc/systemd/network"
        netd.mkdir(parents=True, exist_ok=True)
        (netd / "20-wired.network").write_text(
            "[Match]\nName=en* eth*\n[Network]\nDHCP=yes\n")
        for svc in ("systemd-networkd", "systemd-resolved"):
            w = unitd / "multi-user.target.wants"
            w.mkdir(parents=True, exist_ok=True)
            l = w / (svc + ".service")
            if l.exists() or l.is_symlink():
                l.unlink()
            l.symlink_to("/usr/lib/systemd/system/%s.service" % svc)
        # A resolv.conf that resolved will manage; also a real one for the very first moments.
        (tree / "etc/resolv.conf").write_text("nameserver 172.30.0.1\nnameserver 1.1.1.1\n")

        # = 3c3. A BOOT SELF-TEST (TEMPORARY DIAGNOSTIC) ===============================
        # On a bare boot (no daemon share) the leg's oneshot cannot run waydroid init, so cage cannot
        # start the session - which makes cage's failure invisible offline. This unit runs `waydroid init`
        # (the guest has internet via the qemu user net) and then cage with FULL stderr, writing
        # /var/log/wtest.log, so a plain boot reveals exactly why cage exits. It is gated on
        # /etc/easyvm-wtest existing, which the solve path removes once cage is right.
        wtest_unit = (
            "[Unit]\nDescription=easyvm waydroid/cage self-test (diagnostic)\nAfter=network-online.target\n"
            "Wants=network-online.target\nConditionPathExists=/etc/easyvm-wtest\n[Service]\nType=oneshot\n"
            "TimeoutStartSec=0\nExecStart=/usr/local/bin/easyvm-wtest\n[Install]\nWantedBy=multi-user.target\n"
        )
        wtest = (
            "#!/bin/sh\n"
            "exec >/var/log/wtest.log 2>&1\n"
            "set -x\n"
            "date; uname -r\n"
            "dmesg | tail -5\n"
            "modprobe binder_linux devices=binder,hwbinder,vndbinder || true\n"
            "ls -l /dev/binder* /dev/dri 2>&1\n"
            "systemctl restart waydroid-container || true; sleep 3\n"
            "echo ===INIT===\n"
            "if [ ! -f /var/lib/waydroid/waydroid.cfg ]; then waydroid init 2>&1 | tail -30; fi\n"
            "echo ===STATUS1===\nwaydroid status 2>&1\n"
            "echo ===CAGE===\n"
            "mkdir -p /run/cage; chmod 700 /run/cage\n"
            "XDG_RUNTIME_DIR=/run/cage WLR_BACKENDS=drm WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman "
            "timeout 25 dbus-run-session -- cage -- waydroid show-full-ui 2>&1 | head -60\n"
            "echo ===STATUS2===\nwaydroid status 2>&1\n"
            "echo ===DONE===\n"
        )
        (tree / "usr/local/bin").mkdir(parents=True, exist_ok=True)
        _wt = tree / "usr/local/bin/easyvm-wtest"
        _wt.write_text(wtest)
        _wt.chmod(0o755)
        (tree / "etc/systemd/system/easyvm-wtest.service").write_text(wtest_unit)
        _wg = tree / "etc/systemd/system/multi-user.target.wants"
        _wg.mkdir(parents=True, exist_ok=True)
        _wl = _wg / "easyvm-wtest.service"
        if _wl.exists() or _wl.is_symlink():
            _wl.unlink()
        _wl.symlink_to("/etc/systemd/system/easyvm-wtest.service")
        (tree / "etc/easyvm-wtest").write_text("diagnostic on\n")

        # = 3d. THE BOOT ONESHOT (BAKED IN, SO NO DISK SURGERY IS NEEDED) ==============
        # `tools/disk-config.py` edits the disk with guestfish/fsmod AFTER the pull, and on THIS disk
        # (Debian cloud, ESP + root) that edit left the disk UNBOOTABLE (MEASURED on CI:
        # "BdsDxe: ... No bootable option or device was found"). So the oneshot is baked into the base
        # image here instead: at boot it fetches the leg's bootstrap from the DAEMON SHARE and runs it as
        # root, once. The stage publishes the bootstrap + the agent to the share BEFORE boot, so this
        # fetches them; nothing edits the disk after it is published.
        oneshot = (
            "#!/bin/sh\n"
            "# easyvm: fetch the leg's bootstrap from the daemon share and run it as root, once.\n"
            "set -u\n"
            "mount -o remount,rw / 2>/dev/null || true\n"
            "URL=http://172.30.0.1:8080/shared/debian-waydroid-bootstrap.sh\n"
            "LOG=/var/log/easyvm-bootstrap.log\n"
            "MARK=/run/easyvm-seed-done\n"
            "[ -e $MARK ] && exit 0\n"
            "# wait for the network (the bridge) up to ~3 minutes, logging everything to the serial console\n"
            "i=0; while [ $i -lt 90 ]; do curl -fsS -o /tmp/eb.sh \"$URL\" && break; i=$((i+1)); sleep 2; done\n"
            "if [ ! -s /tmp/eb.sh ]; then echo 'easyvm oneshot: could not fetch bootstrap' >/dev/console; exit 1; fi\n"
            "mkdir -p /var/log; : > $LOG\n"
            "sh /tmp/eb.sh 2>&1 | tee -a $LOG > /dev/console\n"
            "rc=$?\n"
            "echo \"easyvm oneshot: bootstrap exit $rc\" > /dev/console\n"
        )
        (tree / "usr/local/bin").mkdir(parents=True, exist_ok=True)
        ob = tree / "usr/local/bin/easyvm-bootstrap"
        ob.write_text(oneshot)
        ob.chmod(0o755)
        oneshot_unit = (
            "[Unit]\nDescription=easyvm bootstrap from the daemon share\nAfter=network.target\n"
            "ConditionPathExists=!/run/easyvm-seed-done\n[Service]\nType=oneshot\n"
            "TimeoutStartSec=0\nEnvironment=PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
            "ExecStart=/usr/local/bin/easyvm-bootstrap\nStandardOutput=journal+console\n"
            "StandardError=journal+console\n[Install]\nWantedBy=multi-user.target\n"
        )
        (unitd / "easyvm-bootstrap.service").write_text(oneshot_unit)
        bw = unitd / "multi-user.target.wants"
        bw.mkdir(parents=True, exist_ok=True)
        lb = bw / "easyvm-bootstrap.service"
        if lb.exists() or lb.is_symlink():
            lb.unlink()
        lb.symlink_to("/etc/systemd/system/easyvm-bootstrap.service")

        # = 4. MAKE THE GENERIC KERNEL THE ONE GRUB BOOTS ==============================
        # `update-grub`/`grub-mkconfig` CANNOT run in this chroot: `grub-probe /` needs /proc and
        # /dev mounted, which this container cannot do (MEASURED: "cannot find a device for /
        # (is /dev mounted?)"). So grub.cfg is WRITTEN BY HAND (from Python, with the real UUIDs read
        # off the disk) with one menuentry for the generic kernel. The ESP's /EFI/debian/grub.cfg
        # already does `search.fs_uuid <uuid> ; set prefix=... ; configfile /boot/grub/grub.cfg`, so
        # replacing /boot/grub/grub.cfg is enough.
        #
        # THE TWO IDENTIFIERS ARE READ OFF THE DISK, NOT GUESSED:
        #   FSUUID   the root filesystem UUID (`debugfs show_super_stats`), which the ESP grub.cfg's
        #            search.fs_uuid names - the ORIGINAL, preserved by rebuild's -U.
        #   PARTUUID the GPT partition UUID of the root partition, which the ORIGINAL cmdline's
        #            `root=PARTUUID=` names. `root=UUID=` would work too, so this is belt-and-braces.
        import re as _re2
        r = seed.run(["debugfs", "-R", "show_super_stats", "%s?offset=%d" % (base, root.start_byte)],
                     check=False)
        m = _re2.search(r"Filesystem UUID:\s*([0-9a-fA-F-]{36})", r.stdout or "")
        fsuuid = m.group(1) if m else ""
        # GROWING THE PARTITION WITH sgdisk ASSIGNS A NEW PARTUUID, so `root=PARTUUID=` (read from the
        # ORIGINAL grub.cfg) no longer names it (MEASURED: the guest dropped to an initramfs shell with
        # "PARTUUID=... does not exist"). The FILESYSTEM UUID is preserved by `mke2fs -U`, so boot by
        # `root=UUID=<fsuuid>` - stable regardless of the partition-table rewrite. Every later boot uses
        # the same preserved fs UUID.
        if not fsuuid:
            raise SystemExit("[build-base] could not read the filesystem UUID for grub.cfg")
        gen = sorted(p for p in (tree / "boot").glob("vmlinuz-*") if "cloud" not in p.name)
        if not gen:
            raise SystemExit("[build-base] no generic vmlinuz in /boot")
        genver = gen[0].name.replace("vmlinuz-", "")
        if not (tree / "boot" / ("initrd.img-" + genver)).exists():
            raise SystemExit("[build-base] no initrd for the generic kernel %s" % genver)
        grub = (
            "# easyvm base-debian-waydroid: boot the GENERIC kernel (it has the binder module "
            "waydroid needs).\n"
            'set default="0"\nset timeout=3\n'
            "menuentry 'Debian GNU/Linux (easyvm waydroid)' --class debian --class gnu-linux "
            "--class gnu --class os {\n"
            "    load_video\n    insmod gzio\n    insmod part_gpt\n    insmod ext2\n"
            "    search --no-floppy --fs-uuid --set=root %s\n"
            "    linux /boot/vmlinuz-%s root=UUID=%s rw console=tty0 "
            "console=ttyS0,115200 consoleblank=0\n"
            "    initrd /boot/initrd.img-%s\n}\n" % (fsuuid, genver, fsuuid, genver)
        )
        (tree / "boot/grub/grub.cfg").write_text(grub)
        log("grub.cfg -> boots the generic kernel %s (root=UUID=%s)" % (genver, fsuuid))

        # PURGE THE CLOUD KERNEL by its EXACT package name (a `linux-image-cloud-*` glob made dpkg
        # error out - MEASURED). Its vmlinuz may stay as an orphan file; the menu does not name it.
        script2 = r"""
set -x
for p in $(dpkg-query -W -f='${Package}\n' 'linux-image-cloud-*' 2>/dev/null); do
    apt-get purge -y "$p" 2>&1 | tail -2 || true
done
# remove the orphan cloud vmlinuz/initrd so nothing stale is left in /boot
rm -f /boot/vmlinuz-*cloud* /boot/initrd.img-*cloud* /boot/config-*cloud* /boot/System.map-*cloud* || true
ls -la /boot/vmlinuz-* 2>/dev/null || true
"""
        r2 = chroot_run(tree, script2)
        log("purge-cloud output tail:\n" + ((r2.stdout or "") + (r2.stderr or ""))[-900:])
        # THE GENERIC KERNEL MUST BE THE ONLY ONE LEFT.
        gens = sorted(p for p in (tree / "boot").glob("vmlinuz-*") if "cloud" not in p.name)
        if not gens:
            raise SystemExit("[build-base] no generic vmlinuz after purge")
        log("generic kernel to boot: %s (initrd present)" % genver)

        # = 5. REPACK IN PLACE, KEEPING THE UUID ========================================
        # Write a new ext4 of the partition's size IN PLACE at its offset, keeping the ORIGINAL
        # filesystem UUID so GRUB's `root=UUID=` still matches (MEASURED in seed.py: a new UUID makes
        # GRUB stop at `no such device`). This mirrors seed.rebuild's core without its sshd probes.
        import re as _re
        want_uuid = ""
        r = seed.run(["debugfs", "-R", "show_super_stats", "%s?offset=%d" % (base, root.start_byte)],
                     check=False)
        m = _re.search(r"Filesystem UUID:\s*([0-9a-fA-F-]{36})", r.stdout or "")
        if m:
            want_uuid = m.group(1)
        fs_size_1k = root.bytes // 1024
        argv = ["mke2fs", "-q", "-F", "-t", "ext4",
                "-E", "offset=%d" % root.start_byte, "-d", str(tree), str(base), str(fs_size_1k)]
        if want_uuid:
            argv[1:1] = ["-U", want_uuid]
            log("keeping filesystem UUID %s" % want_uuid)
        log("writing a new ext4 of %d MiB at byte %d" % (root.bytes >> 20, root.start_byte))
        seed.run(argv)

        # VERIFY the new image carries waydroid and cage AT THE PARTITION OFFSET (a real read-back).
        for probe in ("/usr/bin/waydroid", "/usr/bin/cage"):
            rr = seed.run(["debugfs", "-R", "stat %s" % probe,
                           "%s?offset=%d" % (base, root.start_byte)], check=False)
            if "Type:" not in (rr.stdout or ""):
                raise SystemExit("[build-base] the composed image has no %s" % probe)

        log("converting back to %s" % out_qcow2)
        seed.run(["qemu-img", "convert", "-O", "qcow2", str(base), str(out_qcow2)])
        log("DONE -> %s" % out_qcow2)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--in", dest="inp", default="/root/debian13.qcow2")
    a = ap.parse_args()
    build(pathlib.Path(a.inp), pathlib.Path(a.out))


if __name__ == "__main__":
    main()
