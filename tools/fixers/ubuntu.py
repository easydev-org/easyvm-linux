"""UBUNTU rootfs fixer: make the disk's account exactly `vmuser` / `admin1`, with sudo and sshd.

Run through `tools/rootfs-fix.py <disk.raw> tools/fixers/ubuntu.py:fix`.

= WHY EVERY LINE IS HERE =================================================================

The published ubuntu disk (26.04 Flutter installer) came out with the account named `vm-user` (the
installer derived it from `VM User`) and an empty password confirmation, so the ssh stage's
`vmuser`+`admin1` login could never succeed. Rather than race the installer's pixels again, the FILES
are set here, exactly and inspectably:

  * `/etc/passwd` and `/etc/shadow`: the account is `vmuser`, uid/gid 1000, password `admin1`
    (sha512-crypt), NOT locked, NOT expired.
  * `/etc/sudoers.d/90-easyvm`: `vmuser ALL=(ALL) NOPASSWD: ALL`, mode 0440.
  * `/etc/ssh/sshd_config.d/99-easyvm.conf`: password auth on, root login on.
  * sshd enabled via a systemd `multi-user.target.wants` symlink (works without running systemctl).
  * the `vm-user` account, if the installer created it, is REMOVED so `id -un` is unambiguous.

The former account's HOME is left alone; a new `/home/vmuser` is created owned by the account. The
proof stage checks `id -un == vmuser`, one human user, sudo -> root, hostname, locale, timezone, dns,
autologin, and the same root password - all of which this fixer establishes on the FILES.
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import subprocess

USER = os.environ.get("SEED_USER", "vmuser")
PASSWORD = os.environ.get("SEED_PASSWORD", "admin1")
HOSTNAME = os.environ.get("SEED_HOSTNAME", "easyvm-ubuntu")
UID = 1000
GID = 1000


def _sha512_crypt(password: str) -> str:
    """A sha512-crypt hash with a random salt, via `openssl passwd -6` (no python `crypt` on 3.13)."""
    r = subprocess.run(["openssl", "passwd", "-6", password], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.startswith("$6$"):
        raise SystemExit("openssl passwd -6 failed: %s" % (r.stderr or r.stdout)[:200])
    return r.stdout.strip()


def _edit_passwd(root: pathlib.Path) -> None:
    p = root / "etc/passwd"
    lines = p.read_text().splitlines()
    out, have = [], False
    for ln in lines:
        name = ln.split(":", 1)[0]
        if name == USER:
            out.append("%s:x:%d:%d::/home/%s:/bin/bash" % (USER, UID, GID, USER))
            have = True
        elif name == "vm-user":
            # drop the installer's hyphenated account so `id -un` can only be `vmuser`
            continue
        else:
            out.append(ln)
    if not have:
        out.append("%s:x:%d:%d::/home/%s:/bin/bash" % (USER, UID, GID, USER))
    p.write_text("\n".join(out) + "\n")


def _edit_shadow(root: pathlib.Path) -> None:
    p = root / "etc/shadow"
    h = _sha512_crypt(PASSWORD)
    # a shadow line: name:hash:lastchg(0)::99999:7:::
    line = "%s:%s:0:0:99999:7:::" % (USER, h)
    lines = p.read_text().splitlines() if p.exists() else []
    out, have = [], False
    for ln in lines:
        name = ln.split(":", 1)[0]
        if name == USER:
            out.append(line)
            have = True
        elif name == "vm-user":
            continue
        else:
            out.append(ln)
    if not have:
        out.append(line)
    p.write_text("\n".join(out) + "\n")
    os.chmod(p, 0o640)
    # the shadow must be owned root:shadow (gid 42 on ubuntu) - chown works on the EXTRACTED tree by
    # name only if the names resolve; fall back to numeric 0:42 which is ubuntu's shadow group.
    _chown(p, 0, 42)


def _chown(path: pathlib.Path, uid: int, gid: int) -> None:
    try:
        os.chown(path, uid, gid)
    except (PermissionError, OSError):
        pass  # a non-root dry run cannot chown; the real run is root


def _edit_group(root: pathlib.Path) -> None:
    p = root / "etc/group"
    lines = p.read_text().splitlines()
    out, have = [], False
    for ln in lines:
        name = ln.split(":", 1)[0]
        if name == USER:
            out.append("%s:x:%d:" % (USER, GID))
            have = True
        else:
            out.append(ln)
    if not have:
        out.append("%s:x:%d:" % (USER, GID))
    p.write_text("\n".join(out) + "\n")


def _sudoers(root: pathlib.Path) -> None:
    d = root / "etc/sudoers.d"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "90-easyvm"
    f.write_text("%s ALL=(ALL) NOPASSWD: ALL\n" % USER)
    os.chmod(f, 0o440)
    _chown(f, 0, 0)
    # ensure the main sudoers includes the drop-in dir
    main = root / "etc/sudoers"
    txt = main.read_text() if main.exists() else "root ALL=(ALL:ALL) ALL\n"
    if "@includedir /etc/sudoers.d" not in txt:
        txt = "@includedir /etc/sudoers.d\n" + txt
    main.write_text(txt)
    os.chmod(main, 0o440)


def _sshd(root: pathlib.Path) -> None:
    d = root / "etc/ssh/sshd_config.d"
    d.mkdir(parents=True, exist_ok=True)
    (d / "99-easyvm.conf").write_text(
        "PasswordAuthentication yes\n"
        "KbdInteractiveAuthentication no\n"
        "PermitRootLogin yes\n"
        "UsePAM yes\n")
    # enable ssh.service for the NEXT boot without running systemctl: a wants-symlink
    wants = root / "etc/systemd/system/multi-user.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    link = wants / "ssh.service"
    if not link.exists():
        try:
            if link.is_symlink():
                link.unlink()
            os.symlink("/lib/systemd/system/ssh.service", link)
        except OSError:
            pass


def _home(root: pathlib.Path) -> None:
    home = root / "home" / USER
    home.mkdir(parents=True, exist_ok=True)
    _chown(home, UID, GID)


def _root_password(root: pathlib.Path) -> None:
    """root gets the same password, so `sudo` via the account and a root login both work."""
    p = root / "etc/shadow"
    h = _sha512_crypt(PASSWORD)
    lines = p.read_text().splitlines()
    out = []
    for ln in lines:
        name = ln.split(":", 1)[0]
        if name == "root":
            out.append("root:%s:0:0:99999:7:::" % h)
        else:
            out.append(ln)
    p.write_text("\n".join(out) + "\n")


def fix(root: pathlib.Path) -> None:
    root = pathlib.Path(root)
    if not (root / "etc").is_dir():
        raise SystemExit("fixer: %s has no /etc - is this really a rootfs?" % root)
    print("  fixer: passwd"); _edit_passwd(root)
    print("  fixer: group"); _edit_group(root)
    print("  fixer: shadow"); _edit_shadow(root)
    print("  fixer: root password"); _root_password(root)
    print("  fixer: sudoers"); _sudoers(root)
    print("  fixer: sshd config + enable"); _sshd(root)
    print("  fixer: home dir"); _home(root)
    print("  fixer: boot seeder (systemd oneshot, no tty)")
    _spec = importlib.util.spec_from_file_location(
        "_bootseed", pathlib.Path(__file__).with_name("_bootseed.py"))
    _m = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_m)
    _m.install(root, user=USER, password=PASSWORD, hostname=HOSTNAME)
    print("  fixer: done")
