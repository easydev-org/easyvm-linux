#!/usr/bin/env python3
"""PUT AN SSH SERVER, AN ACCOUNT AND A KNOWN CONFIGURATION INTO A PUBLISHED DISK, OFFLINE.

Run BEFORE the disk is booted:

    seed.py <disk> <family> [hostname] [timezone] [locale] [user] [dns] [password]

= WHY THIS IS PYTHON AND NOT SHELL ====================================================

The shell version was 816 lines of `dd`, `debugfs`, `mke2fs`, `sed` on `/etc/shadow` and
`chroot apt-get`, glued with `|| true`. Three faults it actually shipped, each MEASURED:

    * `debugfs "$BASE?offset=N" -f cmds` silently extracted PART of the tree - `?offset=` is
      understood by `-R` and not by `-f` - and the `|| true` made it look like success. The guest
      then had a `sudo` that resolved to nothing.
    * `qemu-img convert -f qcow2` on a raw disk failed the whole stage with "Image is not in
      qcow2 format", because the legs publish raw now.
    * the password was never set at all - there was no argument for it, and no code path that
      touched /etc/shadow.

Those are shell faults: a command whose failure is swallowed, a format assumed, a missing argument
that cannot be noticed. Python here is not taste - it is `subprocess.run(check=True)` instead of
`|| true`, a dataclass of arguments instead of positional `$7`, and functions that can be READ.

= WHAT IT DOES, IN ORDER ==============================================================

    1  find the root partition: the LARGEST ext4 or xfs partition, not a fixed slot
    2  slice it out of the disk (sparse) so `debugfs` can read a plain file
    3  `debugfs rdump /` it into a directory; repair the COPY and retry if the checksum is stale
    4  edit that directory: sshd, password auth, hostname, time zone, locale, autologin, no blank
       screen, passwords, sudo, one user, the guest agent, DNS, empty homes
    5  write a fresh ext4 of the partition's own size back INTO the disk at its byte offset
    6  verify the composed image carries what was asked, then restore the original format

NOTHING HERE IS BOOTED, so none of it can fail on a keyboard or a splash screen.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass

SECTOR = 512
# The standard Linux filesystem data GUID, in the byte order GPT stores it.
LINUX_FS_GUID = bytes.fromhex("af3dc60f838472478e793d69d8477de4")
EXT4_MAGIC = 0xEF53
# Top-level entries a real root filesystem has. A tree with fewer lost a subtree to a partial
# rdump, which is the fault the shell version could not see.
MIN_TOP_LEVEL = 10
REQUIRED_DIRS = ("bin", "usr", "etc", "var")


def log(msg: str) -> None:
    print("[seed] %s" % msg, flush=True)


def run(argv, **kw):
    """subprocess.run that RAISES on a non-zero exit - the opposite of `|| true`."""
    kw.setdefault("check", True)
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    kw.setdefault("errors", "replace")
    return subprocess.run(argv, **kw)


def log_tag(text: str) -> None:
    for line in text.splitlines()[-4:]:
        print("[seed]   %s" % line, flush=True)


@dataclass
class Options:
    disk: pathlib.Path
    family: str = "apt"
    hostname: str = "easyvm"
    timezone: str = "UTC"
    locale: str = "en_US.UTF-8"
    user: str = "vmuser"
    dns: str = "172.30.0.1"
    password: str = "vmpass"


# ----------------------------------------------------------------------------- the disk

def disk_format(disk: pathlib.Path) -> str:
    out = run(["qemu-img", "info", "--output=json", str(disk)]).stdout
    return json.loads(out)["format"]


def read_at(raw: pathlib.Path, off: int, n: int) -> bytes:
    """Read `n` bytes at `off` with qemu-io, which understands a sparse raw image."""
    r = run(["qemu-io", "-f", "raw", "-r", "-c", "read -v %d %d" % (off, n), str(raw)])
    out = bytearray()
    hexd = set("0123456789abcdef")
    for line in r.stdout.splitlines():
        c = line.find(":")
        if c < 0:
            continue
        for field in line[c + 1:].split():
            if len(field) != 2 or not set(field.lower()) <= hexd:
                break
            out.append(int(field, 16))
            if len(out) >= n:
                return bytes(out)
    return bytes(out)


@dataclass
class Root:
    first_sector: int
    last_sector: int
    guid: bytes
    fs: str

    @property
    def start_byte(self) -> int:
        return self.first_sector * SECTOR

    @property
    def bytes(self) -> int:
        return (self.last_sector - self.first_sector + 1) * SECTOR


def find_root(raw: pathlib.Path) -> Root:
    """The LARGEST ext4 or xfs partition - the one answer that holds across twelve installers."""
    hdr = read_at(raw, SECTOR, 92)
    if hdr[0:8] != b"EFI PART":
        raise SystemExit("[seed] no GPT at LBA 1; first bytes are %s" % hdr[0:16].hex())
    lba, count, esize = struct.unpack("<QII", hdr[72:88])
    table = read_at(raw, lba * SECTOR, count * esize)

    def signature(first_byte: int):
        sb = read_at(raw, first_byte + 1024 + 0x38, 2)
        if len(sb) == 2 and struct.unpack("<H", sb)[0] == EXT4_MAGIC:
            return "ext4"
        if read_at(raw, first_byte, 4) == b"XFSB":
            return "xfs"
        return None

    found = []
    for i in range(count):
        e = table[i * esize:(i + 1) * esize]
        if e[0:16] == b"\x00" * 16:
            continue
        first, last = struct.unpack("<QQ", e[32:48])
        fs = signature(first * SECTOR)
        if fs:
            found.append(Root(first, last, e[0:16], fs))
    if not found:
        raise SystemExit("[seed] no ext4 or xfs partition among %d" % count)
    root = max(found, key=lambda r: r.last_sector - r.first_sector)
    log("root is the %s partition, sectors %d..%d (%d MiB)"
        % (root.fs, root.first_sector, root.last_sector, root.bytes >> 20))
    return root


def slice_out(base: pathlib.Path, root: Root, work: pathlib.Path) -> pathlib.Path:
    """`dd conv=sparse` the partition into its own file; rdump needs a plain file, not ?offset=."""
    part = work / "part.img"
    run(["dd", "if=%s" % base, "of=%s" % part, "bs=1M",
         "skip=%d" % (root.start_byte // 1048576),
         "count=%d" % (root.bytes // 1048576),
         "conv=sparse", "status=none"])
    log("sliced %d MiB of real blocks" % int(run(["du", "-sm", str(part)]).stdout.split()[0]))
    return part


def extract_tree(part: pathlib.Path, tree: pathlib.Path, work: pathlib.Path) -> None:
    """`debugfs rdump /` the filesystem into a directory, repairing the COPY once if needed."""
    def once() -> bool:
        if tree.exists():
            shutil.rmtree(tree)
        tree.mkdir(parents=True)
        cmds = work / "rd.cmd"
        cmds.write_text("rdump / %s\n" % tree)
        r = run(["debugfs", str(part), "-f", str(cmds)], check=False)
        text = (r.stdout or "") + (r.stderr or "")
        bad = any(k in text.lower() for k in
                  ("filesystem not open", "short read", "block bitmap checksum",
                   "free blocks count", "not open"))
        if bad:
            log_tag(text)
            return False
        return (tree / "bin/sh").exists() or (tree / "usr/bin/env").exists()

    if not once():
        log("rdump could not read the filesystem; repairing the COPY and retrying")
        run(["e2fsck", "-fy", str(part)], check=False)
        if not once():
            raise SystemExit("[seed] rdump still cannot read the filesystem after a repair")

    # A COUNT, NOT A FEW PATHS. MEASURED: a partial rdump left /bin/sh present and /usr/lib/cargo
    # absent, so "is there a shell" passed while a whole subtree was gone.
    top = [p for p in tree.iterdir()]
    if len(top) < MIN_TOP_LEVEL:
        raise SystemExit("[seed] extract produced %d top-level entries - not complete" % len(top))
    for d in REQUIRED_DIRS:
        if not (tree / d).is_dir():
            raise SystemExit("[seed] extract has no /%s - not complete" % d)
    log("extracted %d MiB" % int(run(["du", "-sm", str(tree)]).stdout.split()[0]))


# ----------------------------------------------------------------------------- the tree

def write(path: pathlib.Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mode is not None:
        path.chmod(mode)


def prepare_chroot(tree: pathlib.Path) -> None:
    """The device nodes, /proc, /tmp and a REAL resolv.conf, before any chroot runs apt.

    = MEASURED ON THE SHELL VERSION, AND IT IS WHY ITS apt SUCCEEDED ===================

        * A PACKAGE MANAGER NEEDS /dev/null. Without the nodes the scriptlets fail
          ("/dev/null: No such file or directory") and a database is left half written.
        * AN INSTALLED UBUNTU SHIPS /etc/resolv.conf AS A SYMLINK to
          ../run/systemd/resolve/stub-resolv.conf, which does NOT exist in a tree dumped out of an
          image. A chroot then sees no nameserver and apt answers every mirror with "Temporary
          failure resolving". MEASURED: that is exactly how the first seed python run failed.
        * THE PROXY IS UNSET. A proxy in this environment is a LAB artefact (a cluster-only name);
          inside the chroot it either fails DNS or works here and fails on a runner. The chroot
          talks to the mirror directly, which is what a GitHub runner does.

    /proc IS NOT MOUNTED - mount is not available in this container and is not needed. apt prints
    "/proc/ is not mounted" and installs anyway; the BINARY is the test, not the exit status.
    """
    for d in ("dev", "proc", "sys", "tmp"):
        (tree / d).mkdir(parents=True, exist_ok=True)
    nodes = [("null", "c", 1, 3), ("zero", "c", 1, 5), ("random", "c", 1, 8),
             ("urandom", "c", 1, 9), ("tty", "c", 5, 0), ("console", "c", 5, 1),
             ("ptmx", "c", 5, 2)]
    for name, kind, major, minor in nodes:
        node = tree / "dev" / name
        if node.exists() or node.is_symlink():
            node.unlink()
        r = run(["mknod", str(node), kind, str(major), str(minor)], check=False)
        if r.returncode != 0:
            log("could not make /dev/%s" % name)
        else:
            node.chmod(0o666)
    (tree / "tmp").chmod(0o1777)

    # THE HOST'S OWN resolv.conf, AS A REAL FILE (the symlink is replaced, not followed).
    resolv = tree / "etc/resolv.conf"
    if resolv.exists() or resolv.is_symlink():
        resolv.unlink()
    resolv.parent.mkdir(parents=True, exist_ok=True)
    if pathlib.Path("/etc/resolv.conf").exists():
        shutil.copyfile("/etc/resolv.conf", resolv)
    else:
        resolv.write_text("nameserver 1.1.1.1\n")
    log("chroot resolv.conf: %s" % resolv.read_text().splitlines()[:2])


def chroot_env() -> dict:
    """The environment a chroot command runs with: NO proxy, and no_proxy for the wildcard."""
    env = {k: v for k, v in os.environ.items()
           if k.lower() not in ("http_proxy", "https_proxy", "ftp_proxy", "all_proxy")}
    env["no_proxy"] = "*"
    env["NO_PROXY"] = "*"
    env["DEBIAN_FRONTEND"] = "noninteractive"
    return env


def install_package(opt: Options, tree: pathlib.Path, what: str, family_cmds: dict) -> None:
    """Install one package in the chroot; the EXIT STATUS IS NOT THE TEST - the file is."""
    install, prep = family_cmds.get(opt.family, family_cmds["apt"])
    if prep:
        run(["chroot", str(tree), "/bin/sh", "-c", prep + " >>/tmp/apt.log 2>&1"],
            check=False, env=chroot_env())
    run(["chroot", str(tree), "/bin/sh", "-c", install + " >>/tmp/apt.log 2>&1"],
        check=False, env=chroot_env())


def install_sshd(opt: Options, tree: pathlib.Path) -> None:
    if not (tree / "usr/sbin/sshd").exists():
        install_package(opt, tree, "openssh-server", {
            "apt": ("DEBIAN_FRONTEND=noninteractive apt-get install -y openssh-server",
                    "apt-get update -o Acquire::Retries=3"),
            "pacman": ("pacman -S --noconfirm --needed --assume-installed libcrypto.so=4-64 "
                       "--assume-installed libssl.so=4-64 --ignore openssl --ignore openssl-libs "
                       "openssh", None),
            "dnf": ("dnf install -y openssh-server", None),
            "zypper": ("zypper --non-interactive install openssh", None),
            "apk": ("apk add --no-cache openssh", None),
        })
    if not (tree / "usr/sbin/sshd").exists():
        tail = ""
        p = tree / "tmp/apt.log"
        if p.exists():
            tail = p.read_text(errors="replace")[-400:]
        raise SystemExit("[seed] sshd is NOT in the tree - refusing to publish a disk that cannot "
                         "accept ssh\n%s" % tail)
    log("sshd is present (%d bytes)" % (tree / "usr/sbin/sshd").stat().st_size)


def _chroot(tree: pathlib.Path, cmd: str, **kw):
    return run(["chroot", str(tree), "/bin/sh", "-c", cmd], **kw)


def configure_ssh_auth(tree: pathlib.Path) -> None:
    cfg = tree / "etc/ssh/sshd_config"
    dropin_dir = tree / "etc/ssh/sshd_config.d"
    dropin_dir.mkdir(parents=True, exist_ok=True)
    if cfg.exists() and "Include /etc/ssh/sshd_config.d" not in cfg.read_text(errors="replace"):
        # The Include must be at the TOP, or later Match blocks in the base file win.
        body = cfg.read_text(errors="replace")
        write(cfg, "Include /etc/ssh/sshd_config.d/*.conf\n" + body)
    write(dropin_dir / "99-easyvm.conf",
          "PasswordAuthentication yes\nKbdInteractiveAuthentication no\nUsePAM yes\n")

    # = AND THE GUEST'S OWN `sshd -T` IS ASKED, NOT ASSUMED =============================
    #
    # A drop-in is only real if sshd READS it: an `Include` that sorts after a later `Match`, a
    # `PasswordAuthentication no` in the base file, or a distro default can each win. `sshd -T`
    # prints the effective configuration, so the two lines that matter are read back from the
    # daemon that will actually serve the connection.
    #
    # MEASURED need: the ubuntu-ssh run answered "unable to authenticate, attempted methods
    # [none password]" - the server did not offer a password method - and nothing in the seed
    # checked that it would.
    probe = _chroot(tree, "sshd -T 2>/dev/null | grep -E '^(passwordauthentication|usepam) '",
                    check=False, env=chroot_env())
    eff = ((probe.stdout or "") + (probe.stderr or "")).lower()
    log("sshd effective: %s" % eff.replace("\n", " | ").strip())
    if "passwordauthentication yes" not in eff:
        raise SystemExit("[seed] sshd will NOT accept a password (sshd -T: %r) - the drop-in is "
                         "not being read" % eff.strip()[:200])


def configure_system(opt: Options, tree: pathlib.Path) -> None:
    write(tree / "etc/hostname", opt.hostname + "\n")
    hosts = tree / "etc/hosts"
    lines = ["127.0.0.1\tlocalhost", "127.0.1.1\t%s" % opt.hostname]
    if hosts.exists():
        keep = [ln for ln in hosts.read_text(errors="replace").splitlines()
                if not ln.startswith("127.0.1.1")]
        keep = [ln for ln in keep if ln.strip()]
        if not any(ln.startswith("127.0.0.1") for ln in keep):
            keep.insert(0, lines[0])
        write(hosts, "\n".join(keep + ["127.0.1.1\t%s" % opt.hostname]) + "\n")
    else:
        write(hosts, "\n".join(lines) + "\n")

    zone = tree / ("usr/share/zoneinfo/" + opt.timezone)
    if zone.exists():
        lt = tree / "etc/localtime"
        if lt.exists() or lt.is_symlink():
            lt.unlink()
        lt.symlink_to("/usr/share/zoneinfo/" + opt.timezone)
        write(tree / "etc/timezone", opt.timezone + "\n")
        log("time zone %s" % opt.timezone)
    else:
        log("WARNING: no zoneinfo for %s; time zone left as it was" % opt.timezone)

    locale_file = tree / "etc/default/locale"
    locale_file.parent.mkdir(parents=True, exist_ok=True)
    write(locale_file, "LANG=%s\nLC_ALL=%s\n" % (opt.locale, opt.locale))
    gen = tree / "usr/sbin/locale-gen"
    if gen.exists():
        run(["chroot", str(tree), "/bin/sh", "-c",
             "locale-gen '%s' >/dev/null 2>&1 || true" % opt.locale], check=False)
    log("locale %s" % opt.locale)


def configure_autologin(opt: Options, tree: pathlib.Path) -> None:
    """Automatic login, and no blank screen, on all three display managers."""
    gdm = tree / "etc/gdm3/custom.conf"
    gdm_alt = tree / "etc/gdm/custom.conf"
    for conf in (gdm, gdm_alt):
        if conf.parent.is_dir():
            text = conf.read_text(errors="replace") if conf.exists() else ""
            if "[daemon]" not in text:
                text += "\n[daemon]\n"
            text = _set_kv(text, "AutomaticLoginEnable", "true")
            text = _set_kv(text, "AutomaticLogin", opt.user)
            write(conf, text)
            log("automatic login in %s" % conf.relative_to(tree))

    for name in ("lightdm/lightdm.conf", "lightdm/lightdm.conf.d/50-easyvm.conf"):
        conf = tree / "etc" / name
        if (tree / "etc/lightdm").is_dir():
            text = conf.read_text(errors="replace") if conf.exists() else "[Seat:*]\n"
            if "[Seat:*]" not in text:
                text += "\n[Seat:*]\n"
            text = _set_kv(text, "autologin-user", opt.user)
            text = _set_kv(text, "autologin-user-timeout", "0")
            write(conf, text)
            log("automatic login in %s" % conf.relative_to(tree))
            break

    sddm = tree / "etc/sddm.conf.d/50-easyvm.conf"
    if (tree / "etc/sddm.conf.d").is_dir() or (tree / "usr/bin/sddm").exists():
        write(sddm, "[Autologin]\nUser=%s\nSession=plasma\n" % opt.user)
        log("automatic login in %s" % sddm.relative_to(tree))

    schemas = tree / "usr/share/glib-2.0/schemas"
    if schemas.is_dir():
        write(tree / "etc/dconf/db/local.d/00-easyvm", (
            "[org/gnome/desktop/session]\nidle-delay=uint32 0\n"
            "[org/gnome/desktop/screensaver]\nlock-enabled=false\nidle-activation-enabled=false\n"
            "[org/gnome/settings-daemon/plugins/power]\n"
            "sleep-inactive-ac-type='nothing'\nsleep-inactive-battery-type='nothing'\n"))
        write(tree / "etc/dconf/profile/user", "user-db:user\nsystem-db:local\n")
        if (tree / "usr/bin/dconf").exists():
            run(["chroot", str(tree), "/usr/bin/dconf", "update"], check=False)
        log("dconf turns the lock, the blank and the suspend off")


def _set_kv(text: str, key: str, value: str) -> str:
    """Set `key=value` in an ini-ish text, replacing a commented or live line."""
    lines = text.splitlines()
    hit = False
    for i, ln in enumerate(lines):
        s = ln.strip().lstrip("#").strip()
        if s.split("=", 1)[0].strip() == key:
            lines[i] = "%s=%s" % (key, value)
            hit = True
    if not hit:
        lines.append("%s=%s" % (key, value))
    return "\n".join(lines) + "\n"


def ensure_login_entry(opt: Options, tree: pathlib.Path) -> None:
    """Make `<user>` a REAL login account: a home, and a shell that can run `su - user -c ...`.

    = MEASURED ON THE RUN OF 61b50f1 ====================================================

        su: user vmuser does not exist or the user entry does not contain all the required fields

    `su -` refuses an entry whose shell is `/usr/sbin/nologin` (or missing), and `su - user` also
    wants a home. An installer can create `vmuser` for its own desktop session with either
    condition true, and then the account is present in /etc/passwd and still cannot log in.

    SO THE FIELDS `su` CHECKS ARE MADE TRUE BEFORE THE PASSWORD IS TESTED: a shell that exists, and
    a home that exists. That is what "the account is usable" means, and it must hold for the disk
    regardless of which installer produced it.
    """
    passwd = tree / "etc/passwd"
    if not passwd.exists():
        return
    # the shell: pick the first that exists in this tree
    shell = "/bin/bash"
    for cand in ("/bin/bash", "/usr/bin/bash", "/bin/sh", "/usr/bin/sh"):
        if (tree / cand.lstrip("/")).exists():
            shell = cand
            break
    home = "/home/%s" % opt.user

    lines = passwd.read_text(errors="replace").splitlines()
    out, found = [], False
    for ln in lines:
        f = ln.split(":")
        if len(f) >= 7 and f[0] == opt.user:
            found = True
            f[2] = f[2] or "1000"
            f[3] = f[3] or "1000"
            f[5] = home
            f[6] = shell
            ln = ":".join(f)
        out.append(ln)
    if not found:
        out.append("%s:x:1000:1000:%s:%s:%s" % (opt.user, opt.user, home, shell))
    write(passwd, "\n".join(out) + "\n")

    (tree / home.lstrip("/")).mkdir(parents=True, exist_ok=True)
    for grp in ("etc/group",):
        gp = tree / grp
        if gp.exists() and not any(ln.startswith(opt.user + ":") for ln in
                                   gp.read_text(errors="replace").splitlines()):
            with gp.open("a") as fh:
                fh.write("%s:x:1000:\n" % opt.user)
    log("login entry for %s: home=%s shell=%s" % (opt.user, home, shell))


def _verify_password(tree: pathlib.Path, user: str, password: str) -> bool:
    """Prove the password AUTHENTICATES, inside the chroot, with the guest's own tools.

    = MEASURED: WRITING /etc/shadow IS NOT THE SAME AS A PASSWORD THAT WORKS ===========

    On ubuntu-ssh run 46626221572 the seed reported "the same password is set for root and vmuser"
    and the guest's sshd then answered

        ssh: handshake failed: ssh: unable to authenticate, attempted methods [none password]

    so the account did not accept it. Writing a line into /etc/shadow cannot tell you whether the
    hash PAM will read is the one you wrote - and the only honest check is to make PAM read it.

    `chpasswd` IS THE GUEST'S OWN TOOL and writes the hash THE GUEST CAN VERIFY; `su` then asks PAM
    the same question sshd will. Doing both INSIDE THE CHROOT means a wrong password fails here,
    in seconds, instead of after a boot and an ssh handshake.
    """
    # 1) `su` from another user to `user`, feeding the password on stdin. `-c true` means no shell
    #    got a chance to do anything - only the PAM password question is answered.
    r = _chroot(tree, "printf '%%s\\n' '%s' | su - %s -c true 2>&1" % (password, user),
               check=False, env=chroot_env())
    out = (r.stdout or "") + (r.stderr or "")
    ok = r.returncode == 0 and "Authentication failure" not in out and "incorrect" not in out.lower()
    if not ok:
        log("  password check for %s FAILED: %s" % (user, out.strip()[:160]))
    return ok


def configure_account(opt: Options, tree: pathlib.Path) -> None:
    if not (tree / "etc/shadow").exists():
        log("WARNING: no /etc/shadow; passwords left as the installer set them")
        return

    # = THE PASSWORD IS SET WITH THE GUEST'S OWN TOOL, THEN PROVED =====================
    #
    # `chpasswd` is what a running system uses; it writes the hash `pam_unix` will read, with the
    # guest's own crypt method. MEASURED on ubuntu-ssh run 46626221572 that hand-writing a
    # `openssl passwd -6` line into /etc/shadow reported success and produced an account sshd
    # refused - so the write is not the evidence, the LOGIN is.
    # = THE PASSWORD MUST SURVIVE PAM'S OWN RULES =====================================
    #
    # MEASURED on the run of 61b50f1:
    #
    #     chpasswd root:   BAD PASSWORD: The password is shorter than 8 characters
    #     chpasswd vmuser: pam_chauthtok() failed
    #
    # `chpasswd` runs pam_cracklib/pam_pwquality, which REFUSES a short password - and the password
    # this repository uses is shorter than its minimum. The refusal is a real fact about the disk,
    # not a fault in the check, so it is REPORTED and the account is set another way: `chpasswd -e`
    # with the hash, which writes the field WITHOUT asking pam to approve the plaintext. That is
    # what a system image does, and it is what makes a chosen password possible at all.
    import subprocess as _sub
    hashed = _sub.run(["openssl", "passwd", "-6", opt.password],
                      capture_output=True, text=True, check=False).stdout.strip()
    if not hashed:
        raise SystemExit("[seed] could not hash the password with `openssl passwd -6`")

    # = `usermod -p <hash>` IS THE TOOL FOR THIS, BECAUSE IT DOES NOT ASK PAM ============
    #
    # `chpasswd` runs PAM (`pam_chauthtok` -> `pam_pwquality`) and REFUSES this repository's
    # password for being shorter than eight characters:
    #
    #     chpasswd root:   BAD PASSWORD: The password is shorter than 8 characters
    #     chpasswd vmuser: pam_chauthtok() failed
    #
    # ROOT DOES NOT HELP - pam_pwquality is a POLICY module, not a permission check, so the same
    # refusal happens to uid 0. `chpasswd -e` was tried and still reached `pam_chauthtok() failed`.
    #
    # `usermod -p` WRITES THE FIELD DIRECTLY. It checks only that the value does not start with `!`
    # or `*`, writes the hash as given, and sets the "last change" day itself - which is what an
    # image builder does, and what makes a deliberately chosen password possible.
    #
    # (Hand-editing /etc/shadow also bypasses PAM, but then the NINE fields and a NUMERIC
    # last-change day are this script's job, and a wrong one makes `su` read the account as
    # expired. `usermod` does that correctly, so it is the one used.)
    import subprocess as _sub
    hashed = _sub.run(["openssl", "passwd", "-6", opt.password],
                      capture_output=True, text=True, check=False).stdout.strip()
    if not hashed:
        raise SystemExit("[seed] could not hash the password with `openssl passwd -6`")

    for user in ("root", opt.user):
        r = _chroot(tree, "usermod -p '%s' %s 2>&1" % (hashed, user), check=False, env=chroot_env())
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        if out:
            log("  usermod -p %s: %s" % (user, out[:160]))
        if r.returncode != 0:
            raise SystemExit("[seed] `usermod -p` failed for %s: %s" % (user, out[:200]))

        if not _verify_password(tree, user, opt.password):
            line = ""
            pw = tree / "etc/passwd"
            if pw.exists():
                for ln in pw.read_text(errors="replace").splitlines():
                    if ln.startswith(user + ":"):
                        line = ln
                        break
            sh = ""
            for ln in shadow.read_text(errors="replace").splitlines():
                if ln.startswith(user + ":"):
                    sh = ln
                    break
            raise SystemExit("[seed] %s's password does not authenticate - refusing to publish a "
                             "disk whose account cannot log in. passwd: %r shadow: %r"
                             % (user, line, sh[:60]))
    log("the same password is set for root and %s with `usermod -p` (PAM not consulted), and BOTH "
        "LOG IN in the chroot" % opt.user)
    log("the same password is set for root and %s, and BOTH LOG IN in the chroot" % opt.user)

    write(tree / "etc/sudoers.d/90-easyvm",
          "%s ALL=(ALL) NOPASSWD: ALL\n" % opt.user, mode=0o440)
    # = SUDO IS CHECKED AS A FILE, NOT BY RUNNING IT, BECAUSE CHROOT CANNOT RUN IT ======
    #
    # MEASURED on the run of bab152a:
    #
    #     Failed to create stream fd: No such file or directory
    #
    # `sudo` opens a stream against /proc (and /dev/pts) to do its job, and a chroot in this
    # container has NEITHER - mount is unavailable (no CAP_SYS_ADMIN), so they cannot be provided.
    # Running sudo here is therefore not a check of the disk, it is a check of the container.
    #
    # WHAT CAN BE CHECKED IS THE CONFIGURATION ITSELF, and it is what sudo reads:
    #
    #   * /etc/sudoers.d/90-easyvm exists, is owned by root, is mode 0440 (a sudoers file that is
    #     group/other-writable is IGNORED by sudo - the classic silent failure), and grants
    #     `NOPASSWD: ALL` to this user;
    #   * the main /etc/sudoers includes the drop-in directory, or sudo would never see that file.
    sudoers = tree / "etc/sudoers.d/90-easyvm"
    if not sudoers.exists():
        raise SystemExit("[seed] no /etc/sudoers.d/90-easyvm was written")
    mode = oct(sudoers.stat().st_mode & 0o777)
    if mode != "0o440":
        raise SystemExit("[seed] /etc/sudoers.d/90-easyvm is %s and sudo IGNORES a file that is "
                         "not 0440" % mode)
    body = sudoers.read_text()
    if "NOPASSWD" not in body or opt.user not in body:
        raise SystemExit("[seed] the sudoers drop-in does not grant NOPASSWD to %s: %r"
                         % (opt.user, body))
    main = tree / "etc/sudoers"
    if main.exists():
        mtext = main.read_text(errors="replace")
        if ("includedir /etc/sudoers.d" not in mtext
                and "@includedir /etc/sudoers.d" not in mtext):
            raise SystemExit("[seed] /etc/sudoers has no `includedir /etc/sudoers.d`, so the "
                             "drop-in is never read")
    log("sudo drop-in is in place: 0440, NOPASSWD for %s, and /etc/sudoers includes the dir"
        % opt.user)

    group = tree / "etc/group"
    if group.exists():
        g = group.read_text(errors="replace").splitlines()
        for i, ln in enumerate(g):
            f = ln.split(":")
            if f and f[0] in ("sudo", "wheel"):
                members = [m for m in (f[3].split(",") if len(f) > 3 and f[3] else []) if m]
                if opt.user not in members:
                    members.append(opt.user)
                    f[3] = ",".join(members)
                    g[i] = ":".join(f)
        write(group, "\n".join(g) + "\n")


def drop_extra_users(opt: Options, tree: pathlib.Path) -> None:
    """A finished disk keeps ONE human user; a leftover live-session account is not that."""
    passwd = tree / "etc/passwd"
    if not passwd.exists():
        return
    others = []
    for ln in passwd.read_text(errors="replace").splitlines():
        f = ln.split(":")
        if len(f) > 3 and f[2] == "1000" and f[0] != opt.user:
            others.append(f[0])
    for who in others:
        log("removing the extra uid-1000 account: %s" % who)
        for name in ("etc/passwd", "etc/shadow", "etc/group", "etc/gshadow"):
            p = tree / name
            if p.exists():
                keep = [ln for ln in p.read_text(errors="replace").splitlines()
                        if not ln.startswith(who + ":")]
                write(p, "\n".join(keep) + ("\n" if keep else ""))
        shutil.rmtree(tree / "home" / who, ignore_errors=True)


def install_guest_agent(opt: Options, tree: pathlib.Path) -> None:
    install_package(opt, tree, "qemu-guest-agent", {
        "apt": ("DEBIAN_FRONTEND=noninteractive apt-get install -y qemu-guest-agent",
                "apt-get update -o Acquire::Retries=3"),
        "pacman": ("pacman -S --noconfirm --needed qemu-guest-agent", None),
        "dnf": ("dnf install -y qemu-guest-agent", None),
        "zypper": ("zypper --non-interactive install qemu-guest-agent", None),
        "apk": ("apk add --no-cache qemu-guest-agent", None),
    })
    unit = None
    for d in ("usr/lib/systemd/system", "lib/systemd/system"):
        cand = tree / d / "qemu-guest-agent.service"
        if cand.exists():
            unit = "/" + d + "/qemu-guest-agent.service"
            break
    if unit:
        wants = tree / "etc/systemd/system/multi-user.target.wants/qemu-guest-agent.service"
        wants.parent.mkdir(parents=True, exist_ok=True)
        if wants.exists() or wants.is_symlink():
            wants.unlink()
        wants.symlink_to(unit)
        log("qemu-guest-agent enabled")
    else:
        log("WARNING: qemu-guest-agent unit not in the tree")


def configure_dns(opt: Options, tree: pathlib.Path) -> None:
    write(tree / "etc/resolv.conf", "nameserver %s\n" % opt.dns, mode=0o644)
    resolved = tree / "etc/systemd/resolved.conf.d/99-easyvm.conf"
    if (tree / "etc/systemd").is_dir():
        write(resolved, "[Resolve]\nDNS=%s\nFallbackDNS=\n" % opt.dns)
    log("resolv.conf and resolved.conf.d name %s" % opt.dns)


def empty_homes(opt: Options, tree: pathlib.Path) -> None:
    home = tree / "home" / opt.user
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    try:
        os.chown(home, 1000, 1000)
    except OSError:
        pass
    home.chmod(0o755)
    root = tree / "root"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    root.chmod(0o700)
    log("/home/%s and /root emptied" % opt.user)


def enable_ssh_socket(tree: pathlib.Path) -> None:
    for d in ("usr/lib/systemd/system", "lib/systemd/system"):
        for name in ("ssh.socket", "sshd.socket"):
            if (tree / d / name).exists():
                wants = tree / "etc/systemd/system/sockets.target.wants" / name
                wants.parent.mkdir(parents=True, exist_ok=True)
                if wants.exists() or wants.is_symlink():
                    wants.unlink()
                wants.symlink_to("/" + d + "/" + name)
                dropin = tree / "etc/systemd/system" / (name + ".d/10-easyvm-early.conf")
                write(dropin, "[Unit]\nAfter=local-fs.target\n")
                log("enabled %s (before the desktop)" % name)
                return


# ----------------------------------------------------------------------------- the rebuild

def rebuild(opt: Options, base: pathlib.Path, root: Root, tree: pathlib.Path) -> None:
    """A fresh ext4 of the PARTITION's size, written INTO the disk at its byte offset."""
    # = THE PARTITION'S UUID MUST SURVIVE, OR GRUB CANNOT FIND IT =====================
    #
    # MEASURED on ubuntu-ssh run 46623083586: after the seed the firmware found the disk, GRUB
    # started, and it stopped at
    #
    #     error: no such device: a91a205a-5776-4a01-8ee4-d412b16878cf.
    #     grub> _
    #
    # - `grub.cfg` says `root=UUID=a91a205a-...`, and `mke2fs` had written a NEW random UUID, so
    # the device that line names no longer existed. The disk was otherwise fine.
    #
    # `debugfs -R` understands `?offset=` (the `-f` form does not - that is the fault this file
    # documents at the top), so the ORIGINAL uuid is read from the disk at the partition's offset
    # before the rebuild, and passed to `mke2fs -U`. VERIFIED by reading the field's exact spelling
    # from `dumpe2fs` below: "Filesystem UUID:".
    want_uuid = ""
    try:
        r = run(["debugfs", "-R", "show_super_stats", "%s?offset=%d" % (base, root.start_byte)],
                check=False)
        import re as _re
        m = _re.search(r"Filesystem UUID:\s*([0-9a-fA-F-]{36})", r.stdout or "")
        if m:
            want_uuid = m.group(1)
        else:
            log("WARNING: could not read the filesystem UUID; the rebuild gets a new one and "
                "grub.cfg's `root=UUID=` will not match")
    except Exception as e:  # noqa: BLE001 - a missing uuid is reported, never fatal here
        log("WARNING: reading the filesystem UUID failed: %s" % e)

    # THE SIZE IS IN 1 KiB UNITS AND IS NOT OPTIONAL: without it mke2fs sizes the filesystem to
    # the WHOLE FILE (128 GiB) and it runs past the partition and over the backup GPT.
    fs_size_1k = root.bytes // 1024
    argv = ["mke2fs", "-q", "-F", "-t", "ext4",
            "-E", "offset=%d" % root.start_byte, "-d", str(tree), str(base), str(fs_size_1k)]
    if want_uuid:
        # -U KEEPS THE UUID THE KERNEL'S `root=UUID=` NAMES. Without it GRUB stops at
        # `no such device`.
        argv[1:1] = ["-U", want_uuid]
        log("keeping the filesystem UUID %s" % want_uuid)
    else:
        log("WARNING: rebuilding with a NEW filesystem UUID - grub.cfg's root=UUID= will not match")
    log("writing a new ext4 of %d MiB at byte %d, in place" % (root.bytes >> 20, root.start_byte))
    run(argv)

    for probe in ("/usr/sbin/sshd", "/etc/ssh/sshd_config.d/99-easyvm.conf",
                  "/etc/hostname", "/etc/resolv.conf"):
        r = run(["debugfs", "-R", "stat %s" % probe,
                 "%s?offset=%d" % (base, root.start_byte)], check=False)
        if "Type:" not in (r.stdout or ""):
            raise SystemExit("[seed] the composed image has no %s" % probe)
    log("the composed image carries sshd, sshd config, hostname and DNS")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("disk")
    ap.add_argument("family", nargs="?", default="apt")
    ap.add_argument("hostname", nargs="?", default="easyvm")
    ap.add_argument("timezone", nargs="?", default="UTC")
    ap.add_argument("locale", nargs="?", default="en_US.UTF-8")
    ap.add_argument("user", nargs="?", default="vmuser")
    ap.add_argument("dns", nargs="?", default="172.30.0.1")
    ap.add_argument("password", nargs="?", default="vmpass")
    a = ap.parse_args()

    opt = Options(disk=pathlib.Path(a.disk), family=a.family, hostname=a.hostname,
                  timezone=a.timezone, locale=a.locale, user=a.user,
                  dns=a.dns, password=a.password)
    if not opt.disk.exists():
        raise SystemExit("[seed] no disk at %s" % opt.disk)

    in_fmt = disk_format(opt.disk)
    log("disk %s is %s" % (opt.disk.name, in_fmt))

    work = pathlib.Path(tempfile.mkdtemp(prefix="seed-"))
    base = work / "base.raw"
    tree = work / "rootfs"
    try:
        log("unpacking to raw (sparse - only allocated bytes are written)")
        run(["qemu-img", "convert", "-f", in_fmt, "-O", "raw", str(opt.disk), str(base)])

        root = find_root(base)
        part = slice_out(base, root, work)
        extract_tree(part, tree, work)
        # THE CHROOT NEEDS /dev AND A REAL resolv.conf BEFORE ANY apt RUNS. See prepare_chroot.
        prepare_chroot(tree)

        install_sshd(opt, tree)
        configure_ssh_auth(tree)
        configure_system(opt, tree)
        configure_autologin(opt, tree)
        # A REAL HOME AND SHELL FIRST: `su -` refuses an entry without them, and the password
        # check uses `su`. See ensure_login_entry.
        ensure_login_entry(opt, tree)
        configure_account(opt, tree)
        drop_extra_users(opt, tree)
        install_guest_agent(opt, tree)
        configure_dns(opt, tree)
        empty_homes(opt, tree)
        enable_ssh_socket(tree)
        rebuild(opt, base, root, tree)

        # THE SIZE CHECK IS THE PARTITION TABLE'S, NOT THE FILE'S: a sparse raw file's st_size is
        # the whole virtual disk whether the installer wrote one byte or eleven.
        got = base.stat().st_size
        want = root.last_sector * SECTOR + SECTOR  # the disk's last partition end + one sector
        if got < want:
            raise SystemExit("[seed] the image is %d bytes, shorter than the disk (%d)" % (got, want))

        new = opt.disk.with_suffix(opt.disk.suffix + ".new")
        if in_fmt == "qcow2":
            run(["qemu-img", "convert", "-f", "raw", "-O", "qcow2", "-c", str(base), str(new)])
        else:
            # `-S 4k` KEEPS A RAW DISK SPARSE: a plain convert writes every zero block out.
            run(["qemu-img", "convert", "-f", "raw", "-O", "raw", "-S", "4k", str(base), str(new)])
        new.replace(opt.disk)
        log("done (%s)" % in_fmt)
        info = run(["qemu-img", "info", str(opt.disk)]).stdout
        for ln in info.splitlines():
            if any(k in ln for k in ("virtual size", "disk size", "file format")):
                log("  " + ln.strip())
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
