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
# = A PATH THAT FINDS curl/wget ON NIXOS ====================================================
# The unit sets this too, but a script must not assume its caller did. /run/current-system/sw/bin is
# where nixos exposes curl/wget/date; on Debian-like systems it does not exist and is harmless.
PATH="/run/current-system/sw/bin:$PATH"
export PATH
URL="__URL__"
# THE LOG IS PUSHED BACK TO THE SHARE WHILE THE BOOTSTRAP RUNS, because on a disk whose bootstrap
# FAILS to bring sshd up (nixos, when nixos-rebuild fails) the guest is unreachable and its own
# /var/log/easyvm-bootstrap.log cannot be read at all. POSTing the log to `<URL>.log` on the same
# share the script was fetched from means the CI host can read it back at http://.../shared/... .log
# no matter what the guest's ssh does. The POST is the SAME endpoint the disk-config step already uses
# to publish the bootstrap (daemon:8080/shared/<name>), so nothing new is required of the daemon.
LOGURL="$URL.log"
MARK=/run/easyvm-bootstrap.done
[ -e "$MARK" ] && exit 0
# = PROVE THE ONESHOT ITSELF RAN, BEFORE ANY FETCH ==========================================
# The first thing it does is POST a one-line "started" to the share, so the CI host can tell two
# very different failures apart: (a) the oneshot never ran at all (rc.local not executed by this
# init), or (b) it ran but could not fetch the bootstrap (network). Without this, a 25-minute
# `i/o timeout` looks the same whether the script started or not. It retries ~60 s while the network
# comes up; if the file appears on the share, the oneshot ran.
i=0
while [ $i -lt 30 ]; do
    echo "easyvm oneshot: started on $(uname -n 2>/dev/null) at $(date -u 2>/dev/null)" \
        | curl -fsS --data-binary @- "$LOGURL" >/dev/null 2>&1 && break
    i=$((i+1)); sleep 2
done
# wait for the network (the host bridge resolver 172.30.0.1) - up to ~3 minutes
i=0
while [ $i -lt 90 ]; do
    if curl -fsS -o /tmp/easyvm-bootstrap.sh "$URL" 2>/dev/null; then break; fi
    if command -v wget >/dev/null 2>&1 && wget -qO /tmp/easyvm-bootstrap.sh "$URL" 2>/dev/null; then break; fi
    i=$((i+1)); sleep 2
done
[ -s /tmp/easyvm-bootstrap.sh ] || { echo "easyvm-bootstrap: could not fetch $URL" >&2; exit 1; }
chmod +x /tmp/easyvm-bootstrap.sh
mkdir -p /var/log
LOG=/var/log/easyvm-bootstrap.log
: >"$LOG"
# RUN IT IN THE BACKGROUND SO A HEARTBEAT CAN UPLOAD THE LOG WHILE IT WORKS. `tee -a` to the console
# keeps the on-screen progress that the recording captures; the file is what the heartbeat sends.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin sh /tmp/easyvm-bootstrap.sh 2>&1 | tee -a "$LOG" &
child=$!
while kill -0 "$child" 2>/dev/null; do
    curl -fsS --data-binary @"$LOG" "$LOGURL" >/dev/null 2>&1 || true
    sleep 15
done
wait "$child"; rc=$?
# FINAL UPLOAD, after the run has finished (or died), so the last lines are always on the share.
curl -fsS --data-binary @"$LOG" "$LOGURL" >/dev/null 2>&1 || true
touch "$MARK"
exit $rc
"""

SYSTEMD_UNIT = """[Unit]
Description=easyvm bootstrap from the host share
# = NO DEPENDENCY ON network-online.target ==================================================
# ON NIXOS a wait-online unit is not guaranteed (no NetworkManager-wait-online, no
# systemd-networkd-wait-online unless configured), so `After=network-online.target` can order this
# service after a target that never becomes active in the way expected. The oneshot already waits for
# the network ITSELF (it retries the fetch for ~3 minutes), so ordering on the target is unnecessary.
# `DefaultDependencies=yes` still pulls in the normal boot ordering.
After=network.target
ConditionPathExists=!/run/easyvm-bootstrap.done

[Service]
Type=oneshot
# A ONESHOT THAT MAY TAKE MINUTES (the bootstrap installs packages) - keep it out of any start timeout
# that would kill it half-done.
TimeoutStartSec=0
# = A PATH THAT WORKS ON BOTH DEBIAN-LIKE AND NIXOS ==========================================
# NixOS keeps curl/wget/date in /nix/store and exposes them through /run/current-system/sw/bin, and a
# unit's default PATH does NOT include it - MEASURED: a `#!/bin/sh` oneshot that calls `curl` finds
# nothing there. So the unit hands the process a PATH that names the nixos profile AND the usual dirs.
# The oneshot ALSO prepends it itself, so the script cannot depend on this line being right.
Environment=PATH=/run/current-system/sw/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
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
    lines = r.stdout.splitlines()
    # = A BTRFS ROOT IS A SUBVOLUME, NOT THE WHOLE DEVICE =============================
    # MEASURED on manjaro/anduinos (CI, run 36366e6): virt-filesystems lists
    #     /dev/sda2                  btrfs  -  <size>
    #     btrfsvol:/dev/sda2/@       btrfs  -  -      <- the real root subvolume
    #     btrfsvol:/dev/sda2/@home   btrfs  -  -      <- not the root
    # Mounting the whole `/dev/sda2` mounts the DEFAULT subvolume, which on these disks is NOT `@`, so
    # /etc is missing and the probe finds no init hook. The root subvolume `.../@` (or `@root`/`root`) is
    # the one whose /etc is the system's. So a btrfs root subvolume is preferred when one is named.
    for want in ("@", "@root", "root", "@nixos"):
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            name = parts[0]
            if name.startswith("btrfsvol:") and name.endswith("/" + want):
                # A SUBVOLUME IS MOUNTED WITH `subvol=`, NOT BY NAME: guestfish `-m` takes a device.
                # `-m btrfsvol:/dev/sda2/@` is rejected (`'btrfsvol' could not be mounted`), and the bare
                # device mounts the DEFAULT subvolume (not @ on these disks). So build `/dev/sda2:/:subvol=@`.
                inner = name[len("btrfsvol:"):]           # /dev/sda2/@
                dev, sub = inner.rsplit("/", 1)            # (/dev/sda2, @)
                print("root filesystem: %s (btrfs subvol %s)" % (dev, sub))
                return "%s:/:subvol=%s" % (dev, sub)
    best, best_size = None, -1
    for line in lines:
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


def _have_easyfsmod() -> bool:
    """True when the `easyfsmod` LIBRARY imports - the appliance is pulled at run time, not baked.

    Keeping the 8 GiB appliance OUT of every image is the decoupling: `easyfsmod` reads a LOCAL appliance
    (it never pulls), so the disk-config step PULLS it from ghcr into its own work dir (`_ensure_appliance`)
    right before editing. This check only asks whether the thin driver library is installed; if it is not
    (a plain checkout without the client image), the guestfish path is used.
    """
    try:
        import easyfsmod  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 - not installed -> guestfish fallback
        return False


def _have_docker_image(image: str) -> bool:
    """True when `docker` is usable (a daemon is reachable) AND it can see the image.

    The RUNTIME-IMAGE path runs `easyfsmod:debian` as a CONTAINER. That needs a docker daemon in the job's
    container - which GitHub gives ONLY if the job mounts the host's /var/run/docker.sock (stage-python
    does, for the disk-config step). If docker is absent, the in-process easyfsmod path is used instead, so
    nothing breaks where the image cannot be run.
    """
    try:
        r = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True)
    except Exception:  # noqa: BLE001 - no docker CLI
        return False
    return r.returncode == 0


def _docker_edit(disk: pathlib.Path, fs: str, url: str, run_now: bool,
                 image: str) -> None:
    """EDIT THE DISK BY RUNNING THE easyfsmod RUNTIME IMAGE AS A CONTAINER - fsmod kept OUT of the job image.

    The runtime image `ghcr.io/easydev-org/easyfsmod:debian` carries qemu-system + the debian appliance disk
    + kernel BAKED IN, so nothing is pulled and the client image does not grow. The target disk, a payload
    dir and a work dir are shared with the container by `--volumes-from $HOSTNAME` - REUSING THIS
    CONTAINER'S OWN VOLUMES, so the paths inside the container equal the paths here (the host docker sees a
    `-v /github/workspace` path that the client container does not). The disk is edited at the SAME path
    (--source and --output are the same raw file), sparse preserved, in place.

    THE OPERATIONS go through `--op-file`: one shell line per line, run inside the appliance with the target
    mounted at /mnt. EVERYTHING (probe + install, the SAME init-hook logic as install_oneshot_fsmod) lives
    in that script, so this single container run does the whole edit - no host<->agent chatter from here.
    """
    hostname = os.environ.get("HOSTNAME") or subprocess.run(
        ["hostname"], capture_output=True, text=True).stdout.strip()
    # = THE PAYLOAD MUST LIVE IN A VOLUME THE HOST DOCKER SEES ====================================
    # `-v /tmp/x:/dock` DOES NOT WORK: /tmp/x is a path INSIDE this job container, and the docker daemon
    # runs on the HOST, which does not see this container's /tmp. MEASURED: `/dock/ops.sh: No such file`.
    # The disk's own directory (the workspace) IS a volume shared into every container by `--volumes-from`,
    # and its path is the same inside and out - so the payload is placed there, next to the disk.
    tmp = pathlib.Path(tempfile.mkdtemp(prefix=".easyvm-dock-", dir=str(disk.parent)))
    try:
        files = tmp / "files"
        files.mkdir()
        (files / "easyvm-bootstrap").write_text(ONESHOT.replace("__URL__", url))
        (files / "easyvm-bootstrap.service").write_text(SYSTEMD_UNIT)
        (files / "easyvm-bootstrap.start").write_text(LOCALD)
        (files / "rc.local").write_text(RCLOCAL)

        # = THE INSTALL SCRIPT, RUN INSIDE THE APPLIANCE WITH THE TARGET AT /mnt ==================
        # It mirrors install_oneshot_fsmod exactly, in POSIX sh, because it runs where the disk is (the
        # appliance), not here. `-e` FOLLOWS a store symlink into /nix/store - absent in the appliance - so
        # "systemd exists" counts `-L` too, which is the nixos "store-managed systemd" case.
        ops = r'''
set -eu
m=/mnt
test -e "$m/etc" || { echo "FATAL: no /mnt/etc (wrong partition mounted)"; exit 3; }
sys_exists=no; sys_link=no
{ [ -L "$m/etc/systemd/system" ] && sys_link=yes; } || true
{ [ -e "$m/etc/systemd/system" ] || [ "$sys_link" = yes ]; } && sys_exists=yes || true
openrc=no; { [ -e "$m/etc/local.d" ] && openrc=yes; } || true
rc_exists=no; rc_link=no; rc_dir=no
{ [ -e "$m/etc/rc.local" ] && rc_exists=yes; } || true
{ [ -L "$m/etc/rc.local" ] && rc_link=yes; } || true
{ [ -d "$m/etc/rc.local" ] && rc_dir=yes; } || true
rc_usable=no; { [ "$rc_link" = no ] && [ "$rc_dir" = no ] && rc_usable=yes; } || true
echo "probe: sys_exists=$sys_exists sys_link=$sys_link openrc=$openrc rc_exists=$rc_exists rc_usable=$rc_usable"
mkdir -p "$m/usr/local/bin"
cp %FILES%/easyvm-bootstrap "$m/usr/local/bin/easyvm-bootstrap"
chmod 0755 "$m/usr/local/bin/easyvm-bootstrap"
installed=no
if [ "$sys_exists" = yes ] && [ "$sys_link" = no ]; then
  mkdir -p "$m/etc/systemd/system/multi-user.target.wants"
  cp %FILES%/easyvm-bootstrap.service "$m/etc/systemd/system/easyvm-bootstrap.service"
  ln -sf /etc/systemd/system/easyvm-bootstrap.service \
    "$m/etc/systemd/system/multi-user.target.wants/easyvm-bootstrap.service"
  installed=yes
elif [ "$sys_exists" = yes ] && [ "$sys_link" = yes ]; then
  u=/usr/local/lib/systemd/system
  mkdir -p "$m$u/multi-user.target.wants"
  cp %FILES%/easyvm-bootstrap.service "$m$u/easyvm-bootstrap.service"
  ln -sf "$u/easyvm-bootstrap.service" "$m$u/multi-user.target.wants/easyvm-bootstrap.service"
  if [ "$rc_exists" = yes ] && [ "$rc_usable" = yes ]; then :; else
    rm -f "$m/etc/rc.local"; cp %FILES%/rc.local "$m/etc/rc.local"; chmod 0755 "$m/etc/rc.local"
  fi
  installed=yes
elif [ "$openrc" = yes ]; then
  mkdir -p "$m/etc/local.d"; cp %FILES%/easyvm-bootstrap.start "$m/etc/local.d/easyvm-bootstrap.start"
  chmod 0755 "$m/etc/local.d/easyvm-bootstrap.start"; installed=yes
elif [ "$rc_exists" = yes ]; then
  if [ "$rc_usable" = yes ]; then printf '%s\n' /usr/local/bin/easyvm-bootstrap >> "$m/etc/rc.local"
  else rm -f "$m/etc/rc.local"; cp %FILES%/rc.local "$m/etc/rc.local"; chmod 0755 "$m/etc/rc.local"; fi
  installed=yes
fi
[ "$installed" = yes ] || { echo "FATAL: no init hook found"; exit 4; }
''' + ('chroot "$m" /bin/sh /usr/local/bin/easyvm-bootstrap || true\n' if run_now else '') + 'echo INSTALLED-OK\n'
        (tmp / "ops.sh").write_text(ops.replace("%FILES%", str(files)))

        # = NO `-v`: the payload already lives in the WORKSPACE, which --volumes-from shares at the SAME
        # path inside the launched container. MEASURED: `-v /__w/...:/dock` FAILED (`/dock/ops.sh: No such
        # file`) because the docker daemon runs on the HOST, which does not have this container's /__w
        # bind source at that path; but the workspace mount IS carried by --volumes-from, so the SAME
        # absolute path resolves inside the runtime image. So files/ops are addressed by their real path.
        cmd = [
            "docker", "run", "--rm", "--device", "/dev/kvm",
            "--volumes-from", hostname,
            image,
            "--fs", fs, "--source-format", "raw", "--partition", "auto",
            "--source", str(disk), "--output", str(disk),
            "--op-file", str(tmp / "ops.sh"),
        ]
        print("+ " + " ".join(cmd))
        r = subprocess.run(cmd, text=True, capture_output=True)
        sys.stdout.write(r.stdout)
        sys.stderr.write(r.stderr)
        if r.returncode != 0 or "INSTALLED-OK" not in r.stdout:
            raise SystemExit("easyfsmod runtime image failed (%d); disk was NOT modified" % r.returncode)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _ensure_appliance(work: pathlib.Path) -> None:
    """Pull the debian appliance disk + kernel from ghcr into <work>/debian, the names easyfsmod wants:
    easyfsmod-debian.raw + vmlinuz. This is the DECOUPLING from the image: the 8 GiB appliance (107 MiB
    zstd) is fetched at run time, so no image carries a version-pinned copy that drifts from the publish.
    MEASURED: `pull` unfolds a +zstd disk in place (by magic), keeping the name asked for.
    """
    deb = work / "debian"
    deb.mkdir(parents=True, exist_ok=True)
    raw, kern = deb / "easyfsmod-debian.raw", deb / "vmlinuz"
    if raw.exists() and kern.exists():
        return
    from easyvm.oci import Registry
    reg = Registry("ghcr.io", "easydev-org/easyfsmod", token=os.environ.get("GITHUB_TOKEN", ""))
    if not raw.exists():
        got = reg.pull("easyfsmod-debian-disk", deb / "easyfsmod-debian-disk.raw.zst")
        got = pathlib.Path(got)
        if got != raw:
            got.rename(raw)
    if not kern.exists():
        reg.pull("easyfsmod-debian-kernel", kern)
    print("disk-config: appliance pulled -> %s" % deb)


def _disk_fs(disk: pathlib.Path) -> str:
    """The root filesystem TYPE (ext4/btrfs/xfs) of the disk, from virt-filesystems. Defaults to ext4."""
    try:
        r = _run(["virt-filesystems", "-a", str(disk), "--filesystems", "--long", "--no-title"],
                 capture=True)
    except SystemExit:
        return "ext4"
    for line in r.stdout.splitlines():
        parts = line.split()
        for tok in parts[1:]:
            if tok in ("ext4", "ext3", "ext2", "btrfs", "xfs"):
                return {"ext3": "ext4", "ext2": "ext4"}.get(tok, tok)
    return "ext4"


def _fs_init_kind(mount: str, run) -> dict:
    """Ask the mounted target which init hooks it has. `run(cmd)` runs in the appliance, sees the target
    under the mount point. Returns the same booleans guestfish's probe computed, so the SAME install
    logic (systemd / nixos-store / openrc / rc.local) is reused verbatim for either backend."""
    def _test(expr: str) -> bool:
        st, out = run("test %s && echo true || echo false" % expr)
        return out.strip().splitlines()[-1:] == ["true"]

    m = mount
    # = `-e` FOLLOWS SYMLINKS, AND ON NIXOS A STORE SYMLINK POINTS INTO /nix/store - WHICH THE APPLIANCE
    # DOES NOT HAVE =================================================================================
    # MEASURED on the real nixos disk (run 47115664631): /mnt/etc/systemd/system IS a symlink
    # (`-L` true) into the target's /nix/store, but `-e` (which follows it) is FALSE because the
    # appliance's own /nix is a different, empty tree - the link target does not exist in the appliance's
    # view. So "systemd exists" must count a SYMLINK as existing too (we only then decide whether it is
    # writable by testing `-L`): `-e` OR `-L`.
    systemd_is_symlink = _test("-L %s/etc/systemd/system" % m)
    systemd_exists = systemd_is_symlink or _test("-e %s/etc/systemd/system" % m)
    locald_exists = _test("-e %s/etc/local.d" % m)
    rclocal_exists = _test("-e %s/etc/rc.local" % m)
    rclocal_symlink = _test("-L %s/etc/rc.local" % m)
    rclocal_dir = _test("-d %s/etc/rc.local" % m)
    return {
        "systemd_exists": systemd_exists,
        "systemd_is_symlink": systemd_is_symlink,
        "openrc_exists": locald_exists,
        "rclocal_exists": rclocal_exists,
        "rclocal_usable": (not rclocal_symlink) and (not rclocal_dir),
    }


def install_oneshot_fsmod(disk: pathlib.Path, fs: str, url: str, run_now: bool) -> None:
    """WRITE THE BOOT ONESHOT WITH `easyfsmod` (an appliance microvm + easyvm-agent), NOT guestfish.

    easyfsmod mounts the disk in a DEBIAN APPLIANCE (its own kernel + mkfs/mount), finds the root PARTITION
    (`--partition auto` -> the GPT root partition, e.g. /dev/vdb2) and the btrfs ROOT SUBVOLUME
    (@/@root/@rootfs) itself, and mounts the target at /mnt. We then run the SAME init-hook logic as the
    guestfish path, with paths under /mnt (the target is the appliance's /mnt; `chroot /mnt` makes a disk
    path natural for the bootstrap itself). MEASURED on a real manjaro disk (GPT + btrfs @): --partition
    auto mounted @, chroot /mnt wrote a file mode 0755 + symlink, and it persisted across a fresh boot.
    """
    from easyfsmod import Editor
    work = pathlib.Path(tempfile.mkdtemp(prefix="easyvm-fsmod-"))
    try:
        _ensure_appliance(work)
        oneshot = ONESHOT.replace("__URL__", url)
        unit = SYSTEMD_UNIT
        locald = LOCALD
        rclocal = RCLOCAL
        with Editor(str(work), fs=fs, partition="auto") as ed:
            ed.open(str(disk), format="raw")
            ed.mount()
            m = ed.mount_point  # "/mnt"

            def run(line: str):
                return ed.run(line)

            # DIAGNOSTIC: which device auto-resolved to, and does /mnt look like a system root?
            # MEASURED on nixos this is where `no init hook found` would come from if the wrong partition
            # (or the top-level) was mounted - so the answer is printed, not guessed.
            print("  fsmod mount: dev=%r" % getattr(ed, "_resolved_device", "?"))
            print("  /mnt/etc exists: %r" % run("test -e %s/etc && echo yes || echo no" % m)[1].strip())
            print("  /mnt listing: %r" % (run("ls %s 2>/dev/null | tr '\n' ' '" % m)[1].strip()[:200]))
            kind = _fs_init_kind(m, run)
            print("  init probe: %r" % kind)
            systemd_writable = kind["systemd_exists"] and not kind["systemd_is_symlink"]

            def put(path: str, data: str, mode: int = 0o644):
                # write to the mounted target: fsmod write() prefixes the mount point
                ed.write(path, data, mode=mode)

            def mkdir(path: str):
                run("mkdir -p %s%s" % (m, path))

            def ln(target: str, link: str):
                run("ln -sf %s %s%s" % (target, m, link))

            # /usr/local/bin/easyvm-bootstrap (the fetch-and-run oneshot)
            mkdir("/usr/local/bin")
            put("/usr/local/bin/easyvm-bootstrap", oneshot, 0o755)
            installed = False
            if systemd_writable:
                put("/etc/systemd/system/easyvm-bootstrap.service", unit, 0o644)
                mkdir("/etc/systemd/system/multi-user.target.wants")
                ln("/etc/systemd/system/easyvm-bootstrap.service",
                   "/etc/systemd/system/multi-user.target.wants/easyvm-bootstrap.service")
                installed = True
            elif kind["systemd_exists"] and kind["systemd_is_symlink"]:
                # NIXOS: /etc/systemd/system is a store symlink; use /usr/local/lib/systemd/system (the
                # compiled unit search path, not overridden by nixos), plus rc.local as belt.
                unitdir = "/usr/local/lib/systemd/system"
                mkdir(unitdir)
                mkdir(unitdir + "/multi-user.target.wants")
                put(unitdir + "/easyvm-bootstrap.service", unit, 0o644)
                ln(unitdir + "/easyvm-bootstrap.service",
                   unitdir + "/multi-user.target.wants/easyvm-bootstrap.service")
                if not (kind["rclocal_exists"] and kind["rclocal_usable"]):
                    run("rm -f %s/etc/rc.local" % m)
                    put("/etc/rc.local", rclocal, 0o755)
                installed = True
            elif kind["openrc_exists"]:
                put("/etc/local.d/easyvm-bootstrap.start", locald, 0o755)
                installed = True
            elif kind["rclocal_exists"]:
                if kind["rclocal_usable"]:
                    run("printf '%%s\\n' /usr/local/bin/easyvm-bootstrap >> %s/etc/rc.local" % m)
                else:
                    run("rm -f %s/etc/rc.local" % m)
                    put("/etc/rc.local", rclocal, 0o755)
                installed = True
            if not installed:
                raise SystemExit(
                    "no init hook found (no /etc/systemd/system, /etc/local.d or /etc/rc.local); "
                    "refusing to publish a disk whose oneshot would never run")
            if run_now:
                ed.chroot("/bin/sh /usr/local/bin/easyvm-bootstrap")
            ed.umount()
            # rewrite the disk in place (sparse preserved; no virt-sparsify, which is unsafe on btrfs).
            ed.close(str(disk), format="raw", sparse=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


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

        # = GROUND-TRUTH PROBE: LABELLED, ONE COMMAND EACH, SO THE ANSWER IS UNMISTAKABLE ==========
        # Every earlier probe printed a bare list of true/false with readlink/ls errors interleaved, so
        # it was impossible to say which line answered which question. Each answer is now printed as
        # `LABEL = VALUE`, one probe per call, so the layout is read exactly. Read-only; no changes.
        def _one(cmd: str) -> str:
            rr = _fish(disk, root, [cmd])
            out = [ln.strip() for ln in rr.stdout.splitlines() if ln.strip()]
            return out[-1] if out else "(no output)"
        for _label, _cmd in [
            ("usr_is_dir", "is-dir /usr"),
            ("usr_is_symlink", "is-symlink /usr"),
            ("usr_local is_dir", "is-dir /usr/local"),
            ("etc_systemd_system is_symlink", "is-symlink /etc/systemd/system"),
            ("etc_systemd_system exists", "exists /etc/systemd/system"),
            ("usr_lib_systemd_system is_dir", "is-dir /usr/lib/systemd/system"),
            ("readlink etc_systemd_system", "readlink /etc/systemd/system"),
            ("bin/sh exists", "exists /bin/sh"),
            ("readlink bin/sh", "readlink /bin/sh"),
            ("nixos configuration.nix exists", "exists /etc/nixos/configuration.nix"),
            ("nixos-rebuild in profile", "exists /run/current-system/sw/bin/nixos-rebuild"),
            ("sshd in profile", "exists /run/current-system/sw/bin/sshd"),
            ("systemctl in profile", "exists /run/current-system/sw/bin/systemctl"),
            ("curl in profile", "exists /run/current-system/sw/bin/curl"),
            ("ls /nix/var/nix/profiles/system/bin", "ls /nix/var/nix/profiles/system/bin"),
            # = WHICH KERNEL DOES THIS DISK BOOT, AND IS THERE AN LTS FALLBACK? ==================
            # MEASURED on cachyos (CI videos, runs 46935811785 and 46948294892): BOTH the old and the
            # freshly-INSTALLED disk kernel-panic at boot (`Attempted to kill init exitcode=0x00000004`)
            # on GRUB's default `linux-cachyos` entry, while the menu also lists `linux-cachyos-lts`.
            # So the non-LTS kernel is what panics in this QEMU. These probes name the kernels present
            # and the GRUB default, so the boot can be aimed at the LTS entry.
            ("ls /boot", "ls /boot"),
            ("ls /boot/loader/entries", "ls /boot/loader/entries"),
            ("grub default", "cat /etc/default/grub"),
            ("ls /boot/grub", "ls /boot/grub"),
            ("head configuration.nix 30", "head-n 30 /etc/nixos/configuration.nix"),
            ("grep hostName in config", "grep networking.hostName /etc/nixos/configuration.nix"),
            # = WHERE IS nixpkgs? `nixos-rebuild switch` failed with `file 'nixpkgs/nixos' was not found
            # in the Nix search path`, so the channel / nixpkgs source must be found and named in NIX_PATH.
            ("channels dir", "exists /nix/var/nix/profiles/per-user/root/channels"),
            ("channels/nixos", "exists /nix/var/nix/profiles/per-user/root/channels/nixos"),
            ("ls channels", "ls /nix/var/nix/profiles/per-user/root/channels"),
            ("nix-path file", "exists /nix/var/nix/profiles/per-user/root/channels/nixos/nixpkgs"),
            ("etc nixos channel", "readlink /etc/nixos"),
            ("ls /etc/nixos", "ls /etc/nixos"),
            ("nixpkgs in store", "glob-expand /nix/store/*nixpkgs*"),
        ]:
            print("  PROBE %-34s = %s" % (_label, _one(_cmd)))
        # = WHICH INIT THIS DISK USES IS ANSWERED BY ASKING IT, NOT BY GUESSING =====================
        # `exists` prints `true`/`false`. The probes do TWO jobs:
        #   (a) which init hooks to install (so an OpenRC hook is never written onto a systemd disk), and
        #   (b) WHETHER A DIRECTORY ALREADY EXISTS - because `mkdir-p` FAILS on nixos, whose `/etc/systemd`
        #       is a SYMLINK into `/nix/store`, with
        #           mkdir_p: /etc/systemd/system: a path element was not a directory
        #       `mkdir-p` lstat()s every path element and refuses a symlink even when the final directory
        #       is there. So a directory is created ONLY when it is absent, and an existing one is left
        #       exactly as the distribution made it (symlink or not).
        # = WHAT THE PROBE ASKS, AND WHY ==========================================================
        # The decisive fact is whether /etc/systemd/system ITSELF is a symlink. MEASURED on nixos (CI,
        # 16013ab): `is-dir .wants` is TRUE and `is-symlink .wants` is FALSE - because .wants is a real
        # directory INSIDE the store - but `/etc/systemd/system` is a symlink to /etc/static/systemd/system
        # (the read-only store). So `.wants` looks writable while writing into it fails:
        #     ln_sf: ... No such file or directory
        # The right test is therefore `is-symlink /etc/systemd/system`: a symlink there means the whole
        # systemd unit tree is store-managed and cannot take a unit, so the rc.local hook is used instead.
        probe = _fish(disk, root, [
            "exists /usr/local/bin",
            "is-symlink /etc/systemd/system",     # 1: store-managed systemd tree? (nixos: true)
            "exists /etc/systemd/system",          # 2: is there a systemd at all?
            "exists /etc/local.d",                 # 3: OpenRC
            "exists /etc/rc.local",                # 4: rc.local present?
            "is-symlink /etc/rc.local",            # 5: rc.local a store symlink?
            "is-dir /etc/rc.local",                # 6: rc.local a directory?
        ])
        a = [ln.strip().lower() for ln in probe.stdout.splitlines() if ln.strip()]
        def ans(i, default="false"):
            return a[i] if len(a) > i else default
        local_bin_exists = ans(0) == "true"
        systemd_is_symlink = ans(1) == "true"
        systemd_exists = ans(2) == "true"
        openrc_exists = ans(3) == "true"
        rclocal_exists = ans(4) == "true"
        rclocal_is_symlink = ans(5) == "true"
        rclocal_is_dir = ans(6) == "true"
        # A systemd tree we may write a unit into: present, and NOT a store symlink.
        systemd_writable = systemd_exists and not systemd_is_symlink
        # rc.local is usable when it is a plain file or absent - not a symlink nor a directory.
        rclocal_usable = (not rclocal_is_symlink) and (not rclocal_is_dir)

        cmds = []
        if not local_bin_exists:
            cmds.append("mkdir-p /usr/local/bin")
        cmds += [
            "upload %s /usr/local/bin/easyvm-bootstrap" % oneshot,
            "chmod 0755 /usr/local/bin/easyvm-bootstrap",
        ]
        installed = False
        if systemd_writable:
            # THE NORMAL CASE (eleven legs): a writable /etc/systemd/system, so install a real unit.
            cmds.append("upload %s /etc/systemd/system/easyvm-bootstrap.service" % unit)
            cmds.append("ln-sf /etc/systemd/system/easyvm-bootstrap.service "
                        "/etc/systemd/system/multi-user.target.wants/easyvm-bootstrap.service")
            installed = True
        elif systemd_exists and systemd_is_symlink:
            # = NIXOS: /etc/systemd/system IS A READ-ONLY SYMLINK INTO /nix/store ====================
            #
            # MEASURED with the read-only probe (CI, run ba37903) on the real nixos disk:
            #     is-dir /usr/lib/systemd/system        false   (distro units are NOT in /usr/lib)
            #     is-symlink /etc/systemd/system        true  -> /etc/static/systemd/system (store, ro)
            #     is-dir /usr/local                     false   (absent, but creatable)
            #     exists /usr/local/lib/systemd/system  false
            # So the whole /etc/systemd/system tree is the read-only store, and a unit cannot be put
            # there. But systemd's COMPILED unit search path always includes /usr/local/lib/systemd/system
            # (the administrator's directory, man systemd.unit Table 1), and NixOS does not override it.
            # /usr is a real writable directory on nixos (only specific /etc files are store symlinks),
            # so the unit and its multi-user.target.wants symlink are placed there. This is a PURE DISK
            # EDIT: no nixos-rebuild here, and it does NOT rely on systemd-rc-local-generator, which
            # newer systemd has removed.
            unitdir = "/usr/local/lib/systemd/system"
            cmds += [
                "mkdir-p " + unitdir,
                "mkdir-p " + unitdir + "/multi-user.target.wants",
                "upload %s %s/easyvm-bootstrap.service" % (unit, unitdir),
                "ln-sf %s/easyvm-bootstrap.service %s/multi-user.target.wants/easyvm-bootstrap.service"
                % (unitdir, unitdir),
            ]
            # BELT AND SUSPENDERS: also write /etc/rc.local, in case THIS systemd still has the
            # rc-local-generator (older ones do). It is harmless when the generator is absent.
            if not (rclocal_exists and rclocal_usable):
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
    ap.add_argument("--fs", default="", help="root filesystem type for easyfsmod (ext4/btrfs/xfs); auto-detected")
    ap.add_argument("--backend", default="auto", choices=["auto", "docker", "fsmod", "guestfish"],
                    help="disk-edit backend: auto (docker runtime image -> in-process easyfsmod -> guestfish)")
    ap.add_argument("--image", default=os.environ.get("EASYFSMOD_IMAGE", "ghcr.io/easydev-org/easyfsmod:debian"),
                    help="the easyfsmod runtime image used by the docker backend")
    opts = ap.parse_args()

    disk = pathlib.Path(opts.disk)
    if not disk.exists():
        raise SystemExit("no disk at %s" % disk)
    if opts.dry_run:
        print("===== oneshot =====")
        print(ONESHOT.replace("__URL__", opts.bootstrap_url))
        print("===== systemd unit =====")
        print(SYSTEMD_UNIT)
        print("===== openrc hook =====")
        print(LOCALD)
        return 0

    # = EASYFSMOD FIRST (an appliance microvm), guestfish AS THE FALLBACK ==========================
    # MEASURED on a real manjaro disk: easyfsmod mounts a GPT disk's btrfs @ root (--partition auto),
    # chroot /mnt writes the oneshot + unit + symlink, and close() rewrites the disk sparse in place -
    # so it replaces the hand-written guestfish calls AND virt-sparsify (which is unsafe on btrfs). When
    # easyfsmod or its appliance is unavailable (a plain checkout), guestfish still does the job.
    # = THE RUNTIME IMAGE FIRST: fsmod IS KEPT OUT OF THIS JOB'S IMAGE ===========================
    # `docker run easyfsmod:debian` needs a docker daemon (stage-python mounts the host socket for this
    # step) and the image (pre-pulled). The target/payload/work are shared by --volumes-from, so paths are
    # identical inside and out. If docker is unavailable the thin in-process easyfsmod is next, then
    # guestfish - so a plain checkout still works.
    want_docker = opts.backend in ("auto", "docker")
    if want_docker and _have_docker_image(opts.image):
        fs = opts.fs or _disk_fs(disk)
        print("disk-config: editing %s with the easyfsmod runtime image %s (fs=%s, partition auto)"
              % (disk, opts.image, fs))
        _docker_edit(disk, fs, opts.bootstrap_url, opts.run_now, opts.image)
        print("OK: %s now runs easyvm-bootstrap.sh at boot from %s (easyfsmod image)"
              % (disk, opts.bootstrap_url))
        return 0
    if opts.backend == "docker":
        raise SystemExit("--backend docker requested but docker/image %s is unavailable" % opts.image)

    use_fsmod = _have_easyfsmod() and opts.backend in ("auto", "fsmod")
    if use_fsmod:
        fs = opts.fs or _disk_fs(disk)
        print("disk-config: editing %s with easyfsmod (fs=%s, partition auto)" % (disk, fs))
        install_oneshot_fsmod(disk, fs, opts.bootstrap_url, opts.run_now)
        print("OK: %s now runs easyvm-bootstrap.sh at boot from %s (easyfsmod)" % (disk, opts.bootstrap_url))
        return 0
    if opts.backend == "fsmod":
        raise SystemExit("--backend fsmod requested but easyfsmod/appliance is unavailable")

    need("guestfish", "virt-filesystems")
    root = opts.root or find_root(disk)
    install_oneshot(disk, root, opts.bootstrap_url, opts.run_now)

    if opts.sparsify:
        # = `virt-sparsify --in-place` IS NOT SAFE ON BTRFS, SO IT IS SKIPPED THERE =============
        # libguestfs documents that in-place sparsification can corrupt btrfs (it rewrites extents the
        # btrfs metadata still references). MEASURED on cachyos (CI video, run 46935811785): the disk
        # kernel-panicked at boot - `Attempted to kill init exitcode=0x00000004` - i.e. the initramfs
        # could not bring up root, the shape a corrupted btrfs takes. ext4/xfs sparsify is safe and is
        # still done. The btrfs subvolume root spec contains "subvol="; that is the signal to skip.
        if "subvol=" in root:
            print("skipping virt-sparsify: in-place sparsify is unsafe on btrfs (root=%s)" % root)
        else:
            _run(["virt-sparsify", "--in-place", str(disk)])
    print("OK: %s now runs easyvm-bootstrap.sh at boot from %s" % (disk, opts.bootstrap_url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
