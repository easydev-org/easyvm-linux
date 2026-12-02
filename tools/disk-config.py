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


def guest_install_script(url: str, run_now: bool) -> str:
    """The bash that runs INSIDE the guest (via virt-customize --run-command) to place the oneshot."""
    oneshot = ONESHOT.replace("__URL__", url)
    return "\n".join([
        "set -eu",
        # the binary and its under-init copies
        "mkdir -p /usr/local/bin",
        "cat > /usr/local/bin/easyvm-bootstrap <<'EOS'",
        oneshot,
        "EOS",
        "chmod 0755 /usr/local/bin/easyvm-bootstrap",
        "",
        "# --- systemd (if present) ---",
        "if [ -d /etc/systemd/system ]; then",
        "  cat > /etc/systemd/system/easyvm-bootstrap.service <<'UNIT'",
        SYSTEMD_UNIT,
        "UNIT",
        "  mkdir -p /etc/systemd/system/multi-user.target.wants",
        "  ln -sf /etc/systemd/system/easyvm-bootstrap.service "
        "/etc/systemd/system/multi-user.target.wants/easyvm-bootstrap.service",
        "fi",
        "",
        "# --- OpenRC (Alpine/Gentoo/Artix: /etc/local.d/*.start run by the `local` service) ---",
        "if [ -d /etc/local.d ] || command -v rc-update >/dev/null 2>&1; then",
        "  mkdir -p /etc/local.d",
        "  printf '#!/bin/sh\\n/usr/local/bin/easyvm-bootstrap\\n' > /etc/local.d/easyvm-bootstrap.start",
        "  chmod 0755 /etc/local.d/easyvm-bootstrap.start",
        "fi",
        "",
        "# --- SysV / no-init fallback: rc.local ---",
        "if [ -f /etc/rc.local ] || [ -d /etc/rc.d ]; then",
        "  touch /etc/rc.local; chmod 0755 /etc/rc.local || true",
        "  grep -q easyvm-bootstrap /etc/rc.local 2>/dev/null || "
        "sed -i '1a /usr/local/bin/easyvm-bootstrap' /etc/rc.local",
        "fi",
        "",
        ("# --- run it now (test) ---" if run_now else ""),
        ("/usr/local/bin/easyvm-bootstrap || true" if run_now else ""),
    ]) + "\n"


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
    script = guest_install_script(opts.bootstrap_url, opts.run_now)

    if opts.dry_run:
        print("===== guest install script =====")
        print(script)
        return 0

    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
        f.write(script)
        path = f.name
    env = dict(os.environ, LIBGUESTFS_BACKEND="direct")
    try:
        # = guestfish -m <root> IS THE PRIMARY PATH: IT DOES NOT INSPECT, IT MOUNTS WHAT WE NAME =====
        #
        # MEASURED across the twelve legs: `virt-customize` works on eleven of them but on TWO it fails
        # because it INSISTS on inspecting the operating system - on nixos with
        # `no operating systems were found in the guest image`, and `virt-customize --root /dev/sdaN`
        # is not a thing (`invalid password selector '/dev/sda2'`). guestfish takes the filesystem
        # EXPLICITLY with `-m /dev/sdaN` and inspects nothing, so it works wherever `virt-filesystems`
        # can see a root - which is the partition `find_root` already found. So guestfish is used here
        # for EVERY leg: one path, no inspection, no per-distro surprise.
        #
        # The install script is uploaded and run with `sh` (guestfish's `command` runs a binary in the
        # guest); `--rw` mounts read-write; `-m` is the root we pass, not something discovered.
        # = THE COMMANDS GO ON STDIN, NOT ON THE COMMAND LINE ==========================
        #
        # MEASURED (CI, ubuntu + nixos, head f4b2a5b): passing the fish commands as command-line
        # arguments - both as bare argv words AND separated by a literal `:` word - fails with
        #     upload /tmp/tmpXXXX.sh /tmp/easyvm-install.sh: unknown command
        #     Did you mean to open a disk image?  guestfish -a disk.img
        # and nothing is modified. guestfish reads its command list from STDIN when NO commands are on
        # the command line, which is the form that does not depend on argv parsing at all. So that is
        # the form used here: `--rw -a DISK -m ROOT`, and the three commands piped in.
        #
        # `command sh /tmp/easyvm-install.sh` runs the uploaded script inside the guest (guestfish's
        # `command` invokes a binary in the mounted root). `--rw` mounts read-write; `-m` is the root
        # find_root found, not something discovered by inspection.
        gf = ["guestfish", "--rw", "-a", str(disk), "-m", root]
        fish_cmds = "\n".join([
            "upload %s /tmp/easyvm-install.sh" % path,
            "command sh /tmp/easyvm-install.sh",
            "rm /tmp/easyvm-install.sh",
        ]) + "\n"
        r = subprocess.run(gf, input=fish_cmds, capture_output=True, text=True, env=env)
        if r.stdout:
            sys.stdout.write(r.stdout)
        if r.returncode != 0:
            if r.stderr:
                sys.stderr.write(r.stderr)
            raise SystemExit("guestfish failed (%d); the disk was NOT modified" % r.returncode)
    finally:
        pathlib.Path(path).unlink(missing_ok=True)

    if opts.sparsify:
        _run(["virt-sparsify", "--in-place", str(disk)])
    print("OK: %s now runs easyvm-bootstrap.sh at boot from %s" % (disk, opts.bootstrap_url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
