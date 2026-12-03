"""TURN A LIVE ISO INTO A BOOTABLE PERSISTENT DISK THAT STARTS easyvm-agent BY ITSELF.

= ROUTE 2, AND WHY IT IS THE ONE THAT WORKS ================================================

A live ISO boots into a **read-only squashfs** overlaid by a writable tmpfs. It has no root
filesystem to install an agent into, so "boot the live and run an agent at boot" needs a WRITABLE
layer that casper (Ubuntu/Debian's live machinery) mounts on top of the squashfs at boot.

casper ALREADY HAS that mechanism, and it is the `persistent` kernel parameter together with a
filesystem labelled `casper-rw`. With `persistent` on the command line, casper's initramfs finds that
partition and mounts it as the overlay's `upperdir` / `workdir`:

    /cow/upper   <- the writable layer casper stacks over the squashfs
    /cow/work    <- overlayfs's work directory

So the agent only has to exist at `/upper/usr/local/bin/easyvm-agent` INSIDE that partition, plus the
unit enabled at `/upper/etc/systemd/system/multi-user.target.wants/easyvm-agent.service`, and it runs
at boot - WITHOUT repacking the squashfs or rebuilding the initramfs.

= THE WHOLE BUILD, IN ONE PLACE ============================================================

    1. take the live ISO as published (`iso-ubuntu-desktop` is the ISO itself, not a tar)
    2. copy it to `disk.raw`, then EXTEND the file by one MiB (GPT alignment) + the tail the caller asks
    3. `sgdisk` adds ONE `casper-rw` ext4 partition at the end of the disk's EXISTING GPT. An Ubuntu
       ISO is isohybrid: its GPT already names the ISO9660 data, the appended EFI image and a gap -
       `sgdisk` keeps every one of those entries and the 432-byte isohybrid boot code in LBA0, which
       is what BIOS and UEFI both start from. (VERIFIED: sgdisk leaves LBA0[0:432] byte-identical.)
    4. the partition is built as `casper-rw` (mke2fs -d from an `upper/` tree: agent + enabled unit)
       and written at the partition's byte offset - no mount, no CAP_SYS_ADMIN
    5. `boot/grub/grub.cfg` and every `boot/isolinux/*.cfg` get `persistent` added to each kernel line,
       and xorriso rebuids the ISO part IN PLACE with `-boot_image any replay`, keeping the El Torito
       catalog + hybrid MBR the source had

= WHY `mke2fs -d` AND NOT A MOUNT =========================================================

The build runs in a container with no CAP_SYS_ADMIN (a `container:` job cannot mount), so the
filesystem is built with `mke2fs -d <dir>` (e2fsprogs builds the tree AS the fs is created - it needs
no mount) and inspected with `debugfs`. Both are in the client image already; neither mounts anything.

= WHY THE PERSISTENCE LABEL IS `casper-rw` ================================================

20.04+ casper defaults to looking for a `writable` label, but its own `root_persistence_label` prefers
`casper-rw` when only that one exists, and every casper back to the feature's introduction accepts it.
The old label is therefore the one that works on the most versions; it is what `mkusb` writes too.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

# THE AGENT BINARY THE BUILD FILLS IN is passed as a path; this is the release asset's name, named
# here so the workflow and this module agree on what "the agent" is.
AGENT_BINARY = "easyvm-agent-linux-amd64"

PERSISTENCE_LABEL = "casper-rw"

# THE UNIT: easyvm-agent as root, restarted forever, wanted by multi-user. Taken from the agent's own
# README (init/easyvm-agent.service), because a unit written twice is two places to disagree.
AGENT_UNIT = """[Unit]
Description=easyvm-agent - HTTP agent for host-side control (runs as root)
After=network.target

[Service]
User=root
Environment=AGENT_PORT=47590
ExecStart=/usr/local/bin/easyvm-agent -port 47590
Restart=always
RestartSec=1

[Install]
WantedBy=multi-user.target
"""

# THE PROOF, RUN INSIDE THE LIVE SESSION - and it is written to `/`, which is the OVERLAY, so it lands
# in this partition's `upper/easyvm-proof.txt`. Nothing here talks to the network or the host: the
# agent's own unit is what it reports on, and a file that survives on the ext4 is the persistence proof
# AND the "the unit ran" proof at once. MEASURED need: the v0.0.5-rc daemon has NO `agent` command, so
# a host-side /healthz probe cannot be the witness; an in-guest record read back with debugfs can.
PROOF_SCRIPT = """#!/bin/sh
# easyvm live-persistence proof: runs at boot, after easyvm-agent.service, inside the live overlay.
out=/easyvm-proof.txt
: > "$out"
i=0
while [ $i -lt 30 ]; do
    [ "$(systemctl is-active easyvm-agent.service 2>/dev/null)" = active ] && break
    i=$((i+1)); sleep 2
done
{
    echo "boot=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    # THE ROOT IS AN OVERLAY in a casper live session; an installed ext4 is not.
    echo "root_mount=$(grep -m1 ' / ' /proc/mounts)"
    echo "agent_active=$(systemctl is-active easyvm-agent.service 2>&1)"
    pid=$(systemctl show easyvm-agent.service -p MainPID --value 2>/dev/null)
    echo "agent_pid=$pid"
    [ -n "$pid" ] && echo "agent_exe=$(readlink /proc/$pid/exe 2>&1)"
} >> "$out" 2>&1
sync
"""

PROOF_UNIT = """[Unit]
Description=easyvm live-persistence proof (writes /easyvm-proof.txt)
After=easyvm-agent.service network.target

[Service]
Type=oneshot
ExecStart=/usr/local/bin/easyvm-proof.sh

[Install]
WantedBy=multi-user.target
"""


def _log(msg: str) -> None:
    print("  live-disk: %s" % msg, flush=True)


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def require_tools() -> None:
    """Fail with a sentence, not a traceback, if this build host is missing one of its tools."""
    missing = [t for t in ("sgdisk", "mke2fs", "debugfs", "xorriso") if shutil.which(t) is None]
    if missing:
        raise SystemExit(
            "live-disk: this build needs %s. Run it in a container that has them (gdisk, e2fsprogs, "
            "xorriso) - see .github/workflows/live-disk-poc.yml." % ", ".join(missing))


# --------------------------------------------------------------------------- the ISO's configs

# The tokens that begin a kernel command line, in GRUB (`linux`, `linuxefi`) and isolinux (`append`).
_LINUX_LINE = re.compile(r"^(\s*)(linux|linuxefi|append)\s+(.*)$", re.M)


def _add_persistent(text: str) -> tuple[str, int]:
    """Add `persistent` to every kernel command line in one GRUB/isolinux config. Returns (text, n)."""
    n = 0

    def repl(m: re.Match) -> str:
        nonlocal n
        indent, keyword, rest = m.group(1), m.group(2), m.group(3)
        if re.search(r"(^|\s)persistent(\s|$)", rest):
            return m.group(0)  # already there: leave the line alone
        if "---" in rest:
            # keep isolinux's trailing `---` (end-of-options marker) at the end
            head, _, tail = rest.partition("---")
            new = head.rstrip() + " persistent ---" + tail
        else:
            new = rest.rstrip() + " persistent"
        n += 1
        return "%s%s %s" % (indent, keyword, new)

    return _LINUX_LINE.sub(repl, text), n


def _list_isolinux_cfgs(iso: pathlib.Path) -> list[str]:
    try:
        out = _run(["xorriso", "-osirrox", "on", "-indev", str(iso),
                    "-find", "/boot/isolinux", "-name", "*.cfg", "-exec", "lsdl", "--"]).stdout
    except subprocess.CalledProcessError:
        return []
    rels = []
    for line in out.splitlines():
        # `lsdl` prints `<mode> <nlink> <uid> <gid> <size> <date> '<path>'` - the path is QUOTED at the
        # END of the line, not the start. `-find` may also print the parent dir first; only *.cfg wins.
        m = re.search(r"'([^']+\.cfg)'", line)
        if m:
            rels.append(m.group(1).lstrip("/"))
    return rels


def patch_iso(src: pathlib.Path, dst: pathlib.Path, work: pathlib.Path) -> int:
    """Write `dst`: a copy of the live ISO `src` whose kernel lines carry `persistent`.

    THE ISO IS REBUILT TO A NEW FILE, NOT EDITED IN PLACE, AND THAT IS THE ONLY WAY THAT KEEPS ITS
    GPT. `xorriso -dev <iso> -commit` (multi-session in place) refuses on these ISOs:

        libisofs: FAILURE : Cannot set up GPT ... GPT partitions 0 and 1 overlap

    because the append a persistence partition needs turns the session into one that overlaps the
    original GPT extents. A FULL rebuild (`-indev src -outdev dst ... -boot_image any replay`) instead
    lays the ISO out fresh and REPLAYS the source's own boot record - MEASURED on the real Ubuntu
    ISO: the rebuilt file keeps its protective MBR, its GPT (ISO9660 + Appended2 + Gap1 entries), the
    BIOS + UEFI El Torito images, the 432-byte LBA0 isohybrid boot code (byte-identical hash), and
    `CD001` at sector 16. So the rebuild is safe, and it also compacts the file a little.

    Returns the number of kernel lines that gained `persistent`.
    """
    candidates = ["boot/grub/grub.cfg", "boot/grub/loopback.cfg"] + _list_isolinux_cfgs(src)
    scratch = work / "iso-cfg"

    total = 0
    maps: list[str] = []
    for rel in candidates:
        dest = scratch / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            _run(["xorriso", "-osirrox", "on", "-indev", str(src), "-extract", "/" + rel, str(dest)])
        except subprocess.CalledProcessError:
            continue  # this ISO has no such file
        text = dest.read_text(errors="replace")
        new, n = _add_persistent(text)
        if n:
            dest.write_text(new)
            maps += ["-map", str(dest), "/" + rel]
            total += n
            _log("patched /%s (%d kernel line(s) get `persistent`)" % (rel, n))
    if not total:
        raise SystemExit(
            "live-disk: found NO kernel command line to add `persistent` to - this ISO's boot layout "
            "(no grub.cfg / isolinux *.cfg with a `linux`/`append` line) is not one this builder knows. "
            "Nothing was changed.")
    # FULL REBUILD TO `dst`, replaying the source's boot record. The configs are remapped; every other
    # node (the squashfs, the EFI image, the boot catalog) is copied from `src` unchanged.
    _run(["xorriso", "-indev", str(src), "-outdev", str(dst), *maps,
          "-boot_image", "any", "replay", "-commit"])
    _log("ISO rebuilt to %s; %d kernel line(s) now say `persistent`" % (dst.name, total))
    return total


# --------------------------------------------------------------------------- the persistence fs

def build_upper(root: pathlib.Path, agent_bytes: bytes) -> None:
    """Lay out casper's `upper/` with the agent, its enabled unit, and the proof oneshot."""
    bin_dir = root / "upper/usr/local/bin"
    bin_dir.mkdir(parents=True)
    agent = bin_dir / "easyvm-agent"
    agent.write_bytes(agent_bytes)
    agent.chmod(0o755)
    proof = bin_dir / "easyvm-proof.sh"
    proof.write_text(PROOF_SCRIPT)
    proof.chmod(0o755)

    svc_dir = root / "upper/etc/systemd/system"
    svc_dir.mkdir(parents=True)
    (svc_dir / "easyvm-agent.service").write_text(AGENT_UNIT)
    (svc_dir / "easyvm-proof.service").write_text(PROOF_UNIT)

    wants = svc_dir / "multi-user.target.wants"
    wants.mkdir(parents=True)
    # Absolute symlinks, exactly what `systemctl enable` creates.
    (wants / "easyvm-agent.service").symlink_to("/etc/systemd/system/easyvm-agent.service")
    (wants / "easyvm-proof.service").symlink_to("/etc/systemd/system/easyvm-proof.service")
    _log("upper/ laid out: agent + enabled easyvm-agent.service + the boot proof")


def _mkfs_casper_rw(image: pathlib.Path, size_bytes: int, upper: pathlib.Path) -> None:
    """A `casper-rw` ext4 `size_bytes` big, seeded from `upper/` (mke2fs -d; builds without a mount)."""
    with open(image, "wb") as f:
        f.truncate(size_bytes)
    _run(["mke2fs", "-q", "-F", "-t", "ext4", "-L", PERSISTENCE_LABEL,
          "-d", str(upper), str(image)])
    _log("casper-rw ext4 built: %d MiB, label %s" % (size_bytes >> 20, PERSISTENCE_LABEL))


def _add_partition(disk: pathlib.Path, tail_mib: int) -> tuple[int, int]:
    """Extend `disk` by `tail_mib` and add ONE `casper-rw` partition to its existing GPT.

    Returns (start_byte, size_bytes).

    THE EXTRA MiB IS GPT ALIGNMENT + THE RELOCATED BACKUP HEADER. sgdisk aligns the new partition to
    1 MiB and moves the backup GPT to the new end of the disk; the leading MiB this trims off the tail
    is more than the 34 sectors a primary and backup table need. The ISO itself is not touched: sgdisk
    rewrites only the partition table (LBA1) and the protective MBR's entries, and leaves LBA0's first
    432 bytes - the isohybrid boot code a BIOS jumps to - byte-identical (measured).
    """
    iso_bytes = disk.stat().st_size
    with open(disk, "r+b") as f:
        f.truncate(iso_bytes + (1 << 20) + tail_mib * (1 << 20))
    # `-e` MOVES THE BACKUP GPT TO THE NEW END OF THE DISK FIRST. Without it, sgdisk refuses to place a
    # partition past the OLD backup header (which sat in the ISO's last sectors) - it answered
    # `Could not create partition 4 ... not saving changes`. With the backup relocated, `0:0:+<tail>`
    # takes the next free number, after the last partition, in the space the truncate just added.
    _run(["sgdisk", "-e", str(disk)])
    # `-n 0:0:+<tail>`: partition number AUTO (the next free), start AUTO (after the last partition),
    # size the tail. `-t 8300` is "Linux filesystem"; `-c` names it (blkid reads the name too).
    _run(["sgdisk", "-n", "0:0:+%dM" % tail_mib, "-t", "0:8300", "-c", "0:" + PERSISTENCE_LABEL,
          str(disk)])
    # The partition sgdisk just added is the LAST one in the table.
    info = _run(["sgdisk", "-p", str(disk)]).stdout
    rows = [ln for ln in info.splitlines() if re.match(r"^\s+\d+\s+\d+\s+\d+\s+", ln)]
    last = rows[-1].split()
    start, end = int(last[1]), int(last[2])
    start_byte = start * 512
    size_bytes = (end - start + 1) * 512
    _log("partition added: sector %d..%d (%d MiB) label %s"
         % (start, end, size_bytes >> 20, PERSISTENCE_LABEL))
    return start_byte, size_bytes


# --------------------------------------------------------------------------- the whole build

def read_proof(disk: pathlib.Path) -> str | None:
    """Read `/easyvm-proof.txt` out of the disk's casper-rw `upper/`, or None if it is not there.

    THIS IS THE BOOT PROOF'S WITNESS, read from the HOST after the guest is powered off. The live
    session's `/` is the overlay whose upper layer is this partition's `upper/`, so a file the guest
    writes to `/` lands here - which is both "the unit ran in the guest" and "persistence mounted".
    A disk whose partition has no such file never booted the live session, or never ran the unit.
    """
    import tempfile

    p = _run(["sgdisk", "-p", str(disk)]).stdout
    row = next((ln for ln in p.splitlines() if PERSISTENCE_LABEL in ln), None)
    if row is None:
        return None
    m = re.match(r"^\s*\d+\s+(\d+)\s+(\d+)", row)
    start_byte = int(m.group(1)) * 512
    with tempfile.NamedTemporaryFile(suffix=".img", dir=disk.parent, delete=False) as tmp:
        part = pathlib.Path(tmp.name)
    try:
        with open(disk, "rb") as src, open(part, "wb") as dst:
            src.seek(start_byte)
            shutil.copyfileobj(src, dst, 1 << 20)
        try:
            return _run(["debugfs", "-R", "cat /upper/easyvm-proof.txt", str(part)]).stdout
        except subprocess.CalledProcessError:
            return None
    finally:
        part.unlink(missing_ok=True)


def build(iso: pathlib.Path, out: pathlib.Path, agent: pathlib.Path, *, tail_mib: int = 4096,
          work: pathlib.Path | None = None) -> pathlib.Path:
    """Take a live ISO + an agent binary and write `out`: a bootable, persistent live disk."""
    require_tools()
    iso = pathlib.Path(iso).resolve()
    out = pathlib.Path(out).resolve()
    agent = pathlib.Path(agent).resolve()
    if not iso.exists():
        raise SystemExit("live-disk: no ISO at %s" % iso)
    if not agent.exists():
        raise SystemExit("live-disk: no agent binary at %s" % agent)
    scratch = pathlib.Path(work or (out.parent / "live-disk-work"))
    scratch.mkdir(parents=True, exist_ok=True)

    # 1. REBUILD THE ISO FIRST, with `persistent` on its kernel lines, TO A TEMP FILE. This is done
    # BEFORE the partition is appended: xorriso's rebuild writes the whole ISO, so appending first
    # would be destroyed. The rebuild preserves the source's boot record (see `patch_iso`).
    patched_iso = scratch / "patched.iso"
    patch_iso(iso, patched_iso, scratch)

    # 2. THE DISK IS THAT PATCHED ISO, EXTENDED. The front stays the exact bytes a firmware and an El
    # Torito reader already understand; only its kernel lines changed.
    _log("copying the patched ISO to %s" % out)
    shutil.copyfile(patched_iso, out)
    patched_iso.unlink(missing_ok=True)

    # 3. THE EXISTING GPT GROWS ONE ENTRY (extend + `sgdisk -e` + a new partition).
    start_byte, size_bytes = _add_partition(out, tail_mib)

    # 4. THE PARTITION, SEEDED FROM `upper/`, WRITTEN AT ITS OFFSET.
    upper_root = scratch / "upper-root"
    shutil.rmtree(upper_root, ignore_errors=True)
    build_upper(upper_root, agent.read_bytes())
    part_image = scratch / "casper-rw.img"
    _mkfs_casper_rw(part_image, size_bytes, upper_root)
    with open(out, "r+b") as dst, open(part_image, "rb") as src:
        dst.seek(start_byte)
        left = size_bytes
        while left:
            chunk = src.read(min(1 << 20, left))
            if not chunk:
                break
            dst.write(chunk)
            left -= len(chunk)
    part_image.unlink(missing_ok=True)
    _log("casper-rw content written at byte %d" % start_byte)

    _log("DONE: %s (%d MiB)" % (out, out.stat().st_size >> 20))
    return out


def verify_disk(disk: pathlib.Path) -> dict:
    """Read the built disk back and prove its three load-bearing facts. Returns them."""
    import tempfile

    facts: dict = {}
    # (a) the partition table has a casper-rw partition
    p = _run(["sgdisk", "-p", str(disk)]).stdout
    facts["partition"] = [ln.strip() for ln in p.splitlines() if PERSISTENCE_LABEL in ln]
    if not facts["partition"]:
        raise SystemExit("live-disk: built disk has NO %s partition\n%s" % (PERSISTENCE_LABEL, p))

    # (b) the ext4 partition is labelled casper-rw and CONTAINS the agent + enabled unit
    start_line = facts["partition"][0]
    m = re.match(r"^\d+\s+(\d+)\s+(\d+)", start_line)
    start_byte = int(m.group(1)) * 512
    # `blkid -p` on an offset is not a thing; instead read the superblock label via dumpe2fs on a
    # byte-range slice, using debugfs which can open a file with `-b`? Simpler: trust sgdisk for the
    # offset and check the FS by extracting the partition image and inspecting it with debugfs.
    with tempfile.NamedTemporaryFile(suffix=".img", dir=disk.parent, delete=False) as tmp:
        part = pathlib.Path(tmp.name)
    try:
        with open(disk, "rb") as src, open(part, "wb") as dst:
            src.seek(start_byte)
            shutil.copyfileobj(src, dst, 1 << 20)
        label = _run(["debugfs", "-R", "show_super_stats", str(part)]).stdout
        facts["label"] = PERSISTENCE_LABEL in label
        ls = _run(["debugfs", "-R", "ls -l /upper/usr/local/bin", str(part)]).stdout
        facts["agent"] = "easyvm-agent" in ls
        svc = _run(["debugfs", "-R",
                    "stat /upper/etc/systemd/system/multi-user.target.wants/easyvm-agent.service",
                    str(part)]).stdout
        facts["enabled"] = "systemd/system/easyvm-agent.service" in svc
        proof = _run(["debugfs", "-R",
                      "stat /upper/etc/systemd/system/multi-user.target.wants/easyvm-proof.service",
                      str(part)]).stdout
        facts["proof_enabled"] = "systemd/system/easyvm-proof.service" in proof
    finally:
        part.unlink(missing_ok=True)

    # (c) the ISO config now says `persistent`, and it is still a bootable ISO
    scratch = disk.parent / "live-verify"
    scratch.mkdir(exist_ok=True)
    cfg = scratch / "grub.cfg"
    try:
        _run(["xorriso", "-osirrox", "on", "-indev", str(disk),
              "-extract", "/boot/grub/grub.cfg", str(cfg)])
        facts["persistent_in_grub"] = "persistent" in cfg.read_text(errors="replace")
    except subprocess.CalledProcessError:
        facts["persistent_in_grub"] = False
    torito = _run(["xorriso", "-indev", str(disk), "-report_el_torito", "plain"]).stdout
    facts["el_torito"] = "El Torito boot img" in torito
    return facts
