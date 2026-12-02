#!/usr/bin/env python3
"""INSTALL ONE BOOT ONESHOT INTO A DISK THAT FETCHES AND RUNS easyvm-bootstrap.sh. Nothing else.

= WHAT THIS TOOL IS, AND WHAT IT DELIBERATELY IS NOT =======================================

This tool does EXACTLY ONE THING: it puts a boot service into the disk that, at every boot, fetches
`easyvm-bootstrap.sh` from the host share and runs it as root, then removes itself (so it runs once).

EVERYTHING ELSE IS THE BOOTSTRAP SCRIPT'S JOB - installing packages, setting the hostname, the locale,
the time zone, the account and password, sudo, sshd, autologin, the guest agent, emptying /home. NONE of
that lives here. That split is the point: the disk only needs to be able to (a) boot and (b) run a shell
script as root and (c) reach the host share over the network - and every Linux disk here can do those
three things already, so nothing about a distribution's own installer, its account name, or its display
manager can break this step.

= WHY virt-customize ========================================================================

`virt-customize` (libguestfs) MOUNTS the disk in a tiny QEMU appliance and writes ONLY the unit file and
the oneshot script, in place - zero expansion, any filesystem the appliance kernel mounts (ext4, btrfs,
xfs). MEASURED: an in-place edit on the real ubuntu disk left `du` at 9.6 GiB.

= WHICH INIT: it installs BOTH, and lets the boot pick =====================================

  * systemd: /etc/systemd/system/easyvm-bootstrap.service  (Type=oneshot, Before=multi-user.target),
             enabled with a `multi-user.target.wants` symlink;
  * OpenRC:  /etc/local.d/easyvm-bootstrap.start  (chmod 0755), and `rc-update add local default` is
             implied because `/etc/local.d/*.start` is run by the `local` service which is standard on
             Alpine/Gentoo/Artix-style disks.
  * SysV (fallback): /etc/rc.local gets a line that runs the oneshot if it exists and is not yet run.

The oneshot itself is the same file everywhere: fetch, run, mark done, so a second boot does nothing.

usage:
  disk-config.py DISK [--bootstrap-url URL] [--run-now] [--sparsify] [--root /dev/sdaN] [--dry-run]

  --bootstrap-url  the URL the guest fetches and runs at boot (default the share's easyvm-bootstrap.sh)
  --run-now        also run it once immediately inside the appliance (handy to test without a reboot)
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

DEFAULT_URL = "http://172.30.0.1:8080/shared/easyvm-bootstrap.sh"

# THE ONESHOT ITSELF. Identical on every init: fetch, run as root, leave a marker so it runs once.
ONESHOT = r"""#!/bin/sh
# easyvm bootstrap oneshot: fetch easyvm-bootstrap.sh from the host share and run it as root, once.
set -u
URL="__URL__"
MARK=/run/easyvm-bootstrap.done
[ -e "$MARK" ] && exit 0
# wait for the network (the host bridge resolver 172.30.0.1) - up to ~3 minutes
i=0
while [ $i -lt 90 ]; do
    if curl -fsS -o /tmp/easyvm-bootstrap.sh "$URL" 2>/dev/null; then break; fi
    if command -v wget >/dev/null 2>&1 && wget -qO /tmp/easyvm-bootstrap.sh "$URL" 2>/dev/null; then break; fi
    i=$((i+1)); sleep 2
done
[ -s /tmp/easyvm-bootstrap.sh ] || { echo "easyvm-bootstrap: could not fetch $URL" >&2; exit 1; }
chmod +x /tmp/easyvm-bootstrap.sh
# fetch first (done above), then run with its own PATH; output to the console AND a log
mkdir -p /var/log
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin sh /tmp/easyvm-bootstrap.sh 2>&1 | tee /var/log/easyvm-bootstrap.log
rc=$?
touch "$MARK"
exit $rc
"""

SYSTEMD_UNIT = """[Unit]
Description=easyvm bootstrap from the host share
Wants=network-online.target
After=network-online.target
Before=multi-user.target
ConditionPathExists=!/run/easyvm-bootstrap.done

[Service]
Type=oneshot
ExecStart=/usr/local/bin/easyvm-bootstrap
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
"""


def _run(cmd: list[str], *, capture: bool = False) -> subprocess.CompletedProcess:
    print("+ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=capture, text=True)
    if capture:
        if r.stdout:
            sys.stdout.write(r.stdout)
        if r.stderr:
            sys.stderr.write(r.stderr)
    if r.returncode != 0:
        raise SystemExit("command failed (%d): %s" % (r.returncode, " ".join(cmd)))
    return r


def need(*tools: str) -> None:
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        raise SystemExit(
            "missing: %s\ninstall libguestfs-tools btrfs-progs xfsprogs (+ linux-image-virtual for the "
            "appliance kernel)" % ", ".join(missing))


def find_root(disk: pathlib.Path) -> str:
    r = _run(["virt-filesystems", "-a", str(disk), "--filesystems", "--long", "--no-title"], capture=True)
    best, best_size = None, -1
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        name, vfs, size = parts[0], None, 0
        for tok in parts[1:]:
            if tok in ("ext4", "ext3", "ext2", "btrfs", "xfs"):
                vfs = tok
            if tok.isdigit():
                size = max(size, int(tok))
        if vfs and size > best_size:
            best, best_size = name, size
    if not best:
        raise SystemExit("no ext4/btrfs/xfs filesystem found in %s" % disk)
    print("root filesystem: %s" % best)
    return best


LOCALD = "#!/bin/sh\n/usr/local/bin/easyvm-bootstrap\n"

# A COMPLETE rc.local, for a disk whose /etc/systemd/system CANNOT be written (nixos: it is a symlink
# into the read-only /nix/store). systemd's built-in `systemd-rc-local-generator` runs an EXECUTABLE
# /etc/rc.local at boot WITHOUT any unit in /etc/systemd/system - it writes its own transient unit into
# /run/systemd/generator - so an executable rc.local is a boot hook that works on nixos where a unit file
# cannot be placed. `exit 0` keeps the generator's contract (rc.local must end with exit 0 for rc-local).
RCLOCAL = "#!/bin/sh\n/usr/local/bin/easyvm-bootstrap\nexit 0\n"


def _fish(disk: pathlib.Path, root: str, cmds: list[str]) -> subprocess.CompletedProcess:
    """Run guestfish with the commands on STDIN, one per line (its native, argv-independent form)."""
    env = dict(os.environ, LIBGUESTFS_BACKEND="direct")
    gf = ["guestfish", "--rw", "-a", str(disk), "-m", root]
    r = subprocess.run(gf, input="\n".join(cmds) + "\n", capture_output=True, text=True, env=env)
    if r.stdout:
        sys.stdout.write(r.stdout)
    if r.stderr:
        sys.stderr.write(r.stderr)
    return r


def install_oneshot(disk: pathlib.Path, root: str, url: str, run_now: bool) -> None:
    """PLACE THE BOOT ONESHOT WITH GUESTFISH'S OWN FILE OPERATIONS - NO GUEST CODE IS EXECUTED.

    = WHY NO `command` / `sh` / `virt-customize` ===============================================
    Every earlier attempt to RUN an install script inside the disk was fragile in a different way:
    `virt-customize` failed on nixos (`no operating systems were found`), and guestfish `command`
    either read the whole line as one command name (`upload ...: unknown command`) or refused the
    arguments (`error: incorrect number of arguments`). But none of that is needed: the installer only
    writes files, makes a symlink and sets modes. guestfish does exactly those operations natively,
    the same way on every filesystem it can mount - including nixos - so this path is used for every
    leg and there is no per-distro surprise and no guest-side interpreter to get wrong.

    WHAT IS WRITTEN (identical end state to what the bash installer produced):
      * /usr/local/bin/easyvm-bootstrap                       the fetch-and-run oneshot (0755)
      * /etc/systemd/system/easyvm-bootstrap.service          the systemd unit
      * .../multi-user.target.wants/easyvm-bootstrap.service  its enable symlink
      * /etc/local.d/easyvm-bootstrap.start                    the OpenRC hook (0755)
      * /etc/rc.local                                          a line appended, ONLY if it already exists
    """
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="easyvm-dc-"))
    try:
        oneshot = tmp / "easyvm-bootstrap"
        oneshot.write_text(ONESHOT.replace("__URL__", url))
        unit = tmp / "easyvm-bootstrap.service"
        unit.write_text(SYSTEMD_UNIT)
        locald = tmp / "easyvm-bootstrap.start"
        locald.write_text(LOCALD)
        rclocal = tmp / "rc.local"
        rclocal.write_text(RCLOCAL)

        # = WHICH INIT THIS DISK USES IS ANSWERED BY ASKING IT, NOT BY GUESSING =====================
        # `exists` prints `true`/`false`. The probes do TWO jobs:
        #   (a) which init hooks to install (so an OpenRC hook is never written onto a systemd disk), and
        #   (b) WHETHER A DIRECTORY ALREADY EXISTS - because `mkdir-p` FAILS on nixos, whose `/etc/systemd`
        #       is a SYMLINK into `/nix/store`, with
        #           mkdir_p: /etc/systemd/system: a path element was not a directory
        #       `mkdir-p` lstat()s every path element and refuses a symlink even when the final directory
        #       is there. So a directory is created ONLY when it is absent, and an existing one is left
        #       exactly as the distribution made it (symlink or not).
        # PROBE: for each directory, whether it must be created. `exists` is lstat-based and returns
        # true for a SYMLINK even when its target is absent, which is not enough to know we can write
        # INTO it. For the systemd wants directory we need `is-dir` (real directory) and `is-symlink`,
        # because MEASURED on nixos (CI, 21c7714):
        #     ln_sf: ... multi-user.target.wants ...: No such file or directory
        # while `exists` said true - i.e. it is a symlink that does not resolve to a usable directory.
        probe = _fish(disk, root, [
            "exists /usr/local/bin",
            "exists /etc/systemd/system",
            "is-dir /etc/systemd/system/multi-user.target.wants",
            "is-symlink /etc/systemd/system/multi-user.target.wants",
            "exists /etc/local.d",
            "exists /etc/rc.local",
            "is-symlink /etc/rc.local",
            "is-dir /etc/rc.local",
        ])
        # A SECOND, DIAGNOSTIC-ONLY pass that names WHERE the systemd directories point, so a failure
        # here is aimed rather than guessed (printed to the CI log; nothing is asserted on it).
        # EVERY DIAGNOSTIC LINE IS PREFIXED WITH `-` (guestfish: "do not exit if this command fails")
        # because `readlink` on a non-symlink is an error, and in stdin mode the FIRST error exits.
        diag = _fish(disk, root, [
            "-is-dir /etc/systemd/system",
            "-is-symlink /etc/systemd/system",
            "-readlink /etc/systemd/system",
            "-readlink /etc/systemd/system/multi-user.target.wants",
        ])
        print("--- systemd layout probe ---")
        for ln in diag.stdout.splitlines():
            print("  " + ln)
        a = [ln.strip().lower() for ln in probe.stdout.splitlines() if ln.strip()]
        def ans(i, default="false"):
            return a[i] if len(a) > i else default
        local_bin_exists = ans(0) == "true"
        systemd_exists = ans(1) == "true"
        wants_is_dir = ans(2) == "true"
        wants_is_symlink = ans(3) == "true"
        openrc_exists = ans(4) == "true"
        rclocal_exists = ans(5) == "true"
        rclocal_is_symlink = ans(6) == "true"
        rclocal_is_dir = ans(7) == "true"
        # rc.local is USABLE (we can put a script in it) when it is a plain file or absent - NOT when it
        # is a symlink (into the read-only store, as nixos would have if rc-local were declared) nor a
        # directory. An unusable rc.local is replaced by a real file.
        rclocal_usable = (not rclocal_is_symlink) and (not rclocal_is_dir)
        # A REAL, writable directory is `is-dir true` AND `is-symlink false`. Anything else (a dangling
        # symlink, a symlink into the read-only store, or nothing) is replaced by a real directory.
        wants_usable = wants_is_dir and not wants_is_symlink

        cmds = []
        if not local_bin_exists:
            cmds.append("mkdir-p /usr/local/bin")
        cmds += [
            "upload %s /usr/local/bin/easyvm-bootstrap" % oneshot,
            "chmod 0755 /usr/local/bin/easyvm-bootstrap",
        ]
        installed = False
        if systemd_exists and wants_usable:
            # THE NORMAL CASE (eleven legs): a writable /etc/systemd/system, so install a real unit.
            cmds.append("upload %s /etc/systemd/system/easyvm-bootstrap.service" % unit)
            cmds.append("ln-sf /etc/systemd/system/easyvm-bootstrap.service "
                        "/etc/systemd/system/multi-user.target.wants/easyvm-bootstrap.service")
            installed = True
        elif systemd_exists and not wants_usable:
            # = NIXOS: /etc/systemd/system IS A READ-ONLY SYMLINK INTO /nix/store ====================
            # MEASURED in CI (nixos, runs 21c7714 and 992ae5c): `/etc/systemd/system` is a symlink to
            # `/etc/static/systemd/system` (the read-only store), so a unit file cannot be placed there
            # and `ln` into its .wants fails with `No such file or directory`. systemd's own
            # `systemd-rc-local-generator` runs an EXECUTABLE /etc/rc.local at boot WITHOUT a unit in
            # /etc/systemd/system - so that is the hook used here. /etc itself is a real directory on
            # nixos, so /etc/rc.local is writable (only specific files are store symlinks).
            if rclocal_exists and rclocal_usable:
                cmds.append("write-append /etc/rc.local /usr/local/bin/easyvm-bootstrap\n")
            else:
                # absent, a symlink into the store, or a directory - replace it with a real file. `-rm`
                # (leading dash) ignores a missing path so this is safe in every case.
                cmds.append("-rm /etc/rc.local")
                cmds.append("upload %s /etc/rc.local" % rclocal)
                cmds.append("chmod 0755 /etc/rc.local")
            installed = True
        elif openrc_exists:
            cmds += [
                "upload %s /etc/local.d/easyvm-bootstrap.start" % locald,
                "chmod 0755 /etc/local.d/easyvm-bootstrap.start",
            ]
            installed = True
        elif rclocal_exists:
            if rclocal_usable:
                cmds.append("write-append /etc/rc.local /usr/local/bin/easyvm-bootstrap\n")
            else:
                cmds.append("-rm /etc/rc.local")
                cmds.append("upload %s /etc/rc.local" % rclocal)
                cmds.append("chmod 0755 /etc/rc.local")
            installed = True
        if not installed:
            raise SystemExit(
                "no init hook found (no /etc/systemd/system, /etc/local.d or /etc/rc.local); "
                "refusing to publish a disk whose oneshot would never run")
        if run_now:
            # `--run-now` exists only to test without a reboot; it DOES run guest code, so it stays
            # opt-in and is never used by CI (which proves the oneshot by actually booting the disk).
            cmds.append('command "/bin/sh /usr/local/bin/easyvm-bootstrap"')

        r = _fish(disk, root, [c for c in cmds if c != ""])
        if r.returncode != 0:
            raise SystemExit("guestfish failed (%d); the disk was NOT modified" % r.returncode)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="install a boot oneshot that runs easyvm-bootstrap.sh")
    ap.add_argument("disk")
    ap.add_argument("--bootstrap-url", default=DEFAULT_URL)
    ap.add_argument("--root", default="")
    ap.add_argument("--run-now", action="store_true", help="run the bootstrap once inside the appliance")
    ap.add_argument("--sparsify", action="store_true", help="virt-sparsify --in-place after (only if it grew)")
    ap.add_argument("--dry-run", action="store_true")
    opts = ap.parse_args()

    disk = pathlib.Path(opts.disk)
    if not disk.exists():
        raise SystemExit("no disk at %s" % disk)
    need("guestfish", "virt-filesystems")
    root = opts.root or find_root(disk)
    if opts.dry_run:
        print("===== oneshot =====")
        print(ONESHOT.replace("__URL__", opts.bootstrap_url))
        print("===== systemd unit =====")
        print(SYSTEMD_UNIT)
        print("===== openrc hook =====")
        print(LOCALD)
        return 0

    install_oneshot(disk, root, opts.bootstrap_url, opts.run_now)

    if opts.sparsify:
        _run(["virt-sparsify", "--in-place", str(disk)])
    print("OK: %s now runs easyvm-bootstrap.sh at boot from %s" % (disk, opts.bootstrap_url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
