#!/usr/bin/env python3
"""CONFIGURE A PUBLISHED DISK OFFLINE, IN PLACE, WITH NO EXPANSION AND NO CONSOLE.

= WHY virt-customize AND NOT rdump+mkfs ==============================================

MEASURED on the real ubuntu disk: `debugfs rdump` extracts the whole rootfs to a directory and
`mkfs.ext4 -d` writes it back - but that copies every file BYTE FOR BYTE, so a 4 GiB swap.img that is
99% zero and a 128 GiB disk that was 9.6 GiB SPARSE both come back as ~15-16 GiB of real blocks, and the
zstd artifact grows from 4.8 GiB to 7.8 GiB. The disk still boots, but it is 60% bigger for nothing.

`virt-customize` (libguestfs) MOUNTS the disk inside a tiny QEMU appliance and edits ONLY the files named,
in place. MEASURED: after renaming an account on the same ubuntu disk, `du` stayed 9.6 GiB and the zstd
artifact stayed 4.8 GiB - zero expansion. That is the whole reason this tool exists.

= WHAT IT CHANGES, AND WHY =============================================================

The ssh stage logs in as `vmuser`/`admin1`, period. A fresh installer disk may have the account under a
different name - MEASURED from ubuntu 26.04's Flutter installer: it derives the username from the display
name `VM User` and creates **`vm-user`**, not `vmuser` - and an empty password confirmation, so no
`vmuser` exists and the login can never succeed. Rather than race the installer's pixels, the FILES are
set here:

  * the human account (uid 1000) is RENAMED to `vmuser` (or created if absent), home moved;
  * `vmuser` and `root` get the password `admin1` (sha512-crypt, hashed on the HOST so any guest FS works);
  * `/etc/sudoers.d/90-easyvm`: `vmuser ALL=(ALL) NOPASSWD: ALL` (0440);
  * sshd drop-in: password auth on, root login on; `ssh.service` enabled via a wants-symlink;
  * OPTIONALLY a **systemd oneshot** that fetches a seeder script from the host share and runs it at boot
    as root - which removes the console/tty/OCR from the configure path entirely.

= IT WORKS ON ext4, btrfs, xfs - ANY FILESYSTEM libguestfs' APPLIANCE KERNEL CAN MOUNT =====
(e2fsprogs for ext4, btrfs-progs for btrfs, xfsprogs for xfs are installed alongside libguestfs-tools;
the appliance kernel does the actual mount, so the HOST needs no filesystem code and no CAP_SYS_ADMIN.)

usage:
  disk-config.py DISK [--user vmuser] [--password admin1] [--hostname NAME]
                      [--boot-seed-url URL] [--firstboot SCRIPT]
                      [--sparsify] [--no-password] [--dry-run]

  DISK is a raw/qcow2 image. The tool finds the root filesystem itself (the largest ext4/btrfs/xfs
  partition) unless --root is given as `/dev/sdaN`.
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import subprocess
import sys
import tempfile


def _run(cmd: list[str], *, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    print("+ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=capture, text=True)
    if capture and r.stdout:
        sys.stdout.write(r.stdout)
    if capture and r.stderr:
        sys.stderr.write(r.stderr)
    if check and r.returncode != 0:
        raise SystemExit("command failed (%d): %s" % (r.returncode, " ".join(cmd)))
    return r


def need(*tools: str) -> None:
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        raise SystemExit(
            "missing tool(s): %s\n"
            "install libguestfs-tools (Debian/Ubuntu: apt install libguestfs-tools btrfs-progs xfsprogs)\n"
            "and a kernel for the appliance (apt install linux-image-virtual) if libguestfs-test-tool fails."
            % ", ".join(missing))


def find_root(disk: pathlib.Path) -> str:
    """The device of the largest ext4/btrfs/xfs filesystem in `disk`, as guestfish sees it (/dev/sdaN)."""
    r = _run(["virt-filesystems", "-a", str(disk), "--filesystems", "--long", "--no-title"], check=True)
    best = None
    best_size = -1
    for line in r.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        name = parts[0]
        vfs = None
        size = 0
        for tok in parts[1:]:
            if tok in ("ext4", "ext3", "ext2", "btrfs", "xfs"):
                vfs = tok
            if tok.isdigit():
                size = max(size, int(tok))
        if vfs and size > best_size:
            best, best_size = name, size
    if not best:
        raise SystemExit("no ext4/btrfs/xfs filesystem found in %s - is this the right disk?" % disk)
    print("root filesystem: %s (%d bytes)" % (best, best_size))
    return best


def sha512_crypt(password: str) -> str:
    r = subprocess.run(["openssl", "passwd", "-6", password], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.startswith("$6$"):
        raise SystemExit("openssl passwd -6 failed: %s" % (r.stderr or r.stdout)[:200])
    return r.stdout.strip()


def guest_script(opts: argparse.Namespace, pw_hash: str | None) -> str:
    """The bash that runs AS ROOT INSIDE THE GUEST (via `virt-customize --run`)."""
    lines = ["set -eu",
             "USER=%r" % opts.user,
             "HOSTNAME_=%r" % (opts.hostname or "")]
    # --- the account: rename whatever uid-1000 user exists, or create vmuser ---
    lines += [
        'cur=$(awk -F: \'$3==1000 {print $1; exit}\' /etc/passwd || true)',
        'if [ -n "$cur" ] && [ "$cur" != "$USER" ]; then',
        '  echo "renaming account $cur -> $USER"',
        '  sed -i "s/^$cur:/$USER:/" /etc/passwd /etc/group || true',
        '  sed -i "s/^$cur:/$USER:/" /etc/shadow || true',
        '  if [ -d "/home/$cur" ] && [ ! -e "/home/$USER" ]; then mv "/home/$cur" "/home/$USER"; fi',
        '  sed -i "s#/home/$cur#/home/$USER#g" /etc/passwd || true',
        'elif [ -z "$cur" ]; then',
        '  echo "creating account $USER"',
        '  mkdir -p /home/$USER',
        '  echo "$USER:x:1000:1000::/home/$USER:/bin/bash" >> /etc/passwd',
        '  echo "$USER:x:1000:" >> /etc/group',
        'fi',
        'mkdir -p /home/$USER',
    ]
    if pw_hash:
        # set the password by editing shadow directly (no PAM in a chroot), for both the account and root
        lines += [
            'HASH=%r' % pw_hash,
            'if grep -q "^$USER:" /etc/shadow; then',
            '  sed -i "s|^$USER:[^:]*:|$USER:$HASH:|" /etc/shadow',
            'else',
            '  echo "$USER:$HASH:0:0:99999:7:::" >> /etc/shadow',
            'fi',
            'sed -i "s|^root:[^:]*:|root:$HASH:|" /etc/shadow',
            'chmod 640 /etc/shadow || true',
        ]
    # --- sudo ---
    lines += [
        'mkdir -p /etc/sudoers.d',
        'echo "$USER ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/90-easyvm',
        'chmod 0440 /etc/sudoers.d/90-easyvm || true',
        'chown 0:0 /etc/sudoers.d/90-easyvm 2>/dev/null || true',
        'if [ -f /etc/sudoers ] && ! grep -q "@includedir /etc/sudoers.d" /etc/sudoers; then',
        '  printf "@includedir /etc/sudoers.d\\n" | cat - /etc/sudoers > /etc/sudoers.new && mv /etc/sudoers.new /etc/sudoers',
        'fi',
    ]
    # --- sshd ---
    lines += [
        'mkdir -p /etc/ssh/sshd_config.d',
        'printf "PasswordAuthentication yes\\nKbdInteractiveAuthentication no\\nPermitRootLogin yes\\nUsePAM yes\\n" > /etc/ssh/sshd_config.d/99-easyvm.conf',
        'mkdir -p /etc/systemd/system/multi-user.target.wants',
        'if [ -e /lib/systemd/system/ssh.service ] && [ ! -e /etc/systemd/system/multi-user.target.wants/ssh.service ]; then',
        '  ln -s /lib/systemd/system/ssh.service /etc/systemd/system/multi-user.target.wants/ssh.service',
        'fi',
    ]
    # --- hostname file (where writable) ---
    lines += [
        'if [ -n "$HOSTNAME_" ] && [ -w /etc ] && ! mount | grep -q " /etc "; then',
        '  echo "$HOSTNAME_" > /etc/hostname 2>/dev/null || true',
        'fi',
    ]
    # --- boot seed: a systemd oneshot that fetches and runs the seeder at boot (no console) ---
    if opts.boot_seed_url:
        lines += [
            'mkdir -p /usr/local/bin /etc/systemd/system',
            "cat > /usr/local/bin/easyvm-seed-boot <<'BOOTSEED'",
            '#!/bin/sh',
            'u=%s' % opts.boot_seed_url,
            'for i in $(seq 1 90); do',
            '  if curl -fsS -o /tmp/s "$u"; then break; fi',
            '  sleep 2',
            'done',
            'test -s /tmp/s || { echo easyvm-bootseed: fetch failed >&2; exit 0; }',
            'bash /tmp/s %s %s "%s" >/tmp/l 2>&1 || true' % (opts.password or "", opts.user,
                                                              opts.hostname or ""),
            'BOOTSEED',
            'chmod 0755 /usr/local/bin/easyvm-seed-boot',
            "cat > /etc/systemd/system/easyvm-seed.service <<'UNIT'",
            '[Unit]',
            'Description=easyvm seeder from the host share',
            'Wants=network-online.target ssh.service',
            'After=network-online.target ssh.service',
            '[Service]',
            'Type=oneshot',
            'ExecStart=/usr/local/bin/easyvm-seed-boot',
            '[Install]',
            'WantedBy=multi-user.target',
            'UNIT',
            'ln -sf /etc/systemd/system/easyvm-seed.service /etc/systemd/system/multi-user.target.wants/easyvm-seed.service',
        ]
    if opts.firstboot:
        lines += ['if [ -f %r ]; then sh %r || true; fi' % (opts.firstboot, opts.firstboot)]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="configure a published disk offline with virt-customize")
    ap.add_argument("disk")
    ap.add_argument("--user", default="vmuser")
    ap.add_argument("--password", default="admin1")
    ap.add_argument("--hostname", default="")
    ap.add_argument("--root", default="", help="/dev/sdaN to use as root (default: auto-detect)")
    ap.add_argument("--boot-seed-url", default="", help="a URL the guest fetches at boot and runs as root")
    ap.add_argument("--firstboot", default="", help="a script to run once inside the guest")
    ap.add_argument("--no-password", action="store_true", help="do not set the account/root password")
    ap.add_argument("--sparsify", action="store_true", help="run virt-sparsify after (only needed if it grew)")
    ap.add_argument("--dry-run", action="store_true", help="print the guest script and stop")
    opts = ap.parse_args()

    disk = pathlib.Path(opts.disk)
    if not disk.exists():
        raise SystemExit("no disk at %s" % disk)

    need("virt-customize", "virt-filesystems", "openssl")
    root = opts.root or find_root(disk)
    pw_hash = None if opts.no_password else sha512_crypt(opts.password)
    script = guest_script(opts, pw_hash)

    if opts.dry_run:
        print("===== guest script (would run via virt-customize --run) =====")
        print(script)
        return 0

    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
        f.write(script)
        script_path = f.name
    guest_script_path = "/tmp/easyvm-disk-config.sh"
    try:
        # --run executes the (host) script inside the guest as root. --upload places it first.
        # --upload puts the script at guest_script_path, and --run-command then executes it. `--run`
        # is NOT this: `--run <file>` uploads and runs a HOST file itself, so naming a guest path there
        # fails ("No such file or directory") - MEASURED here. --run-command runs a shell command in the
        # guest, so `sh <path>` is the correct pairing with --upload.
        _run(["virt-customize", "-a", str(disk),
              "--mkdir", "/tmp",
              "--upload", "%s:%s" % (script_path, guest_script_path),
              "--run-command", "sh %s" % guest_script_path],
             capture=False)
    finally:
        pathlib.Path(script_path).unlink(missing_ok=True)

    if opts.sparsify:
        _run(["virt-sparsify", "--in-place", str(disk)], capture=False)

    print("OK: %s configured (user=%s, password=%s)"
          % (disk, opts.user, "(unchanged)" if opts.no_password else opts.password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
