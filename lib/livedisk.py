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


def _find_casper_rw(disk: pathlib.Path) -> tuple[int, int] | None:
    """Find the casper-rw partition in the disk's GPT, reading the table DIRECTLY (not via sgdisk).

    sgdisk refuses the overlapping isohybrid tables these ISOs carry, so the table is parsed here: the
    primary header at LBA 1 names the entry array, and the entry whose name is `casper-rw` gives the
    partition's first/last LBA. Returns (start_byte, size_bytes), or None.
    """
    import struct
    with open(disk, "rb") as f:
        f.seek(512)
        hdr = f.read(92)
        if hdr[0:8] != b"EFI PART":
            return None
        entries_lba = struct.unpack("<Q", hdr[72:80])[0]
        n_ent = struct.unpack("<I", hdr[80:84])[0]
        ent_size = struct.unpack("<I", hdr[84:88])[0]
        f.seek(entries_lba * 512)
        entries = f.read(n_ent * ent_size)
    for i in range(n_ent):
        e = entries[i * ent_size:(i + 1) * ent_size]
        if e[0:16] == b"\x00" * 16:
            continue
        name = e[56:128].decode("utf-16-le", "replace").rstrip("\x00")
        if name == PERSISTENCE_LABEL:
            first = struct.unpack("<Q", e[32:40])[0]
            last = struct.unpack("<Q", e[40:48])[0]
            return first * 512, (last - first + 1) * 512
    return None


def _read_partition(disk: pathlib.Path, start_byte: int, size_bytes: int) -> pathlib.Path:
    """Copy one partition out of the disk to a temp file (debugfs reads the copy, not the whole disk)."""
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".img", dir=disk.parent, delete=False) as tmp:
        part = pathlib.Path(tmp.name)
    with open(disk, "rb") as src, open(part, "wb") as dst:
        src.seek(start_byte)
        left = size_bytes
        while left:
            chunk = src.read(min(1 << 20, left))
            if not chunk:
                break
            dst.write(chunk)
            left -= len(chunk)
    return part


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


def _list_boot_cfgs(iso: pathlib.Path) -> list[str]:
    """Every `.cfg` in the ISO that might carry a kernel line, wherever this distro keeps it.

    THE PATHS DIFFER PER DISTRO, MEASURED: ubuntu/kubuntu keep `boot/grub/grub.cfg`; mint keeps its
    real menu in `/isolinux/*.cfg` and its `boot/grub/grub.cfg` is a small stub; zorin/popos similar.
    Guessing a fixed path list missed mint's lines entirely. So the WHOLE ISO is searched for `*.cfg`
    and each is opened; the ones with a kernel line are patched, the rest are skipped.
    """
    try:
        out = _run(["xorriso", "-osirrox", "on", "-indev", str(iso),
                    "-find", "/", "-name", "*.cfg", "-exec", "lsdl", "--"]).stdout
    except subprocess.CalledProcessError:
        return []
    rels = []
    for line in out.splitlines():
        # `lsdl` prints `... <size> <date> '<path>'` - the path is QUOTED at the END of the line.
        m = re.search(r"'([^']+\.cfg)'", line)
        if m and "-r" in line.split("'")[0].split()[0]:
            rels.append(m.group(1).lstrip("/"))
    return rels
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
    candidates = _list_boot_cfgs(src)
    # ALSO ALWAYS TRY THE WELL-KNOWN GRUB PATHS, in case the `-find` glob missed one (some xorriso
    # builds print the parent dir but not files, or the file has no `.cfg`... the latter never happens).
    for rel in ("boot/grub/grub.cfg", "boot/grub/loopback.cfg"):
        if rel not in candidates:
            candidates.append(rel)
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


def _protective_mbr_fix(disk: pathlib.Path) -> None:
    """Make MBR entry 0 a PROTECTIVE 0xee covering the disk, covering the whole file.

    Some isohybrid ISOs (mint, zorin, pop-os) carry a protective entry of type 0x00 or a hybrid entry
    that overlaps the GPT - which `sgdisk` refuses to read (`Invalid partition data!`). Rewriting entry
    0 as the spec's protective 0xee (start 1, size whole disk) is what a normal GPT-bearing disk looks
    like, and it does not touch LBA0's boot code or the GPT itself. The other three MBR slots (the
    isohybrid EFI pointer) are left as-is.
    """
    import struct
    size = disk.stat().st_size
    with open(disk, "r+b") as f:
        mbr = bytearray(f.read(512))
        e = bytearray(16)
        e[0] = 0
        e[1:4] = bytes([0x00, 0x02, 0x00])       # CHS start (conventional 0/2/0)
        e[4] = 0xEE                               # protective
        e[5:8] = bytes([0xFF, 0xFF, 0xFF])        # CHS end
        e[8:12] = struct.pack("<I", 1)            # start LBA
        e[12:16] = struct.pack("<I", min(size // 512 - 1, 0xFFFFFFFF))
        mbr[446:462] = e
        f.seek(0)
        f.write(bytes(mbr))


def _add_partition(disk: pathlib.Path, tail_mib: int) -> tuple[int, int]:
    """Extend `disk` by `tail_mib` and add ONE `casper-rw` partition to its existing GPT.

    Returns (start_byte, size_bytes).

    = WHY A TARGETED ENTRY APPEND AND NOT `sgdisk -n` ====================================

    The five casper ISOs split into TWO GPT styles, MEASURED from their first MiB:

        ubuntu, kubuntu   ISO9660 [64 .. N]   + Appended2 [N+1 ..]   -> NON-overlapping
        mint, zorin, popos ISOHybrid [0/64 .. N]  with ISOHybrid1 [x .. y] INSIDE it  -> OVERLAPPING

    `sgdisk -e` relocates the backup GPT and `-n` adds a partition, but on the OVERLAPPING style sgdisk
    refuses the existing table outright (`Problem: partitions 2 and 1 overlap ... Aborting write`). The
    overlap is a `-isohybrid-gpt-basdat` artifact: the ISO's whole-disk entry and the EFI image entry
    genuinely overlap in the TABLE, though not on disk.

    Those ISOs do not boot from the GPT entries at all - they boot from the isohybrid MBR's boot code
    (LBA0) and the El Torito catalog (MEASURED on mint: catalog at LBA 2112, bootable 0x88). So the
    table can be edited WITHOUT re-validating it: write the new entry into a FREE slot, rewrite the
    primary and backup entry arrays + headers, and leave every existing entry and every byte of the ISO
    (including its overlapping entries) exactly as they were. This works for BOTH styles and never asks
    sgdisk to bless a table it dislikes.

    The file is extended first; the new partition fills the added tail. Its LBA range starts one sector
    past the old last usable, which is past the old backup GPT that the extension now leaves mid-disk -
    so the backup header is MOVED to the new end (the spec permits relocating it; the primary is
    authoritative at boot).
    """
    import struct
    import zlib

    old_size = disk.stat().st_size
    new_size = old_size + (1 << 20) + tail_mib * (1 << 20)
    with open(disk, "r+b") as f:
        f.truncate(new_size)

    with open(disk, "rb") as f:
        head = f.read(2 * 1024 * 1024)
    if head[512:520] != b"EFI PART":
        raise SystemExit("live-disk: %s has no GPT; only isohybrid GPT ISOs are supported" % disk)
    hdr = head[512:512 + 92]
    entries_lba = struct.unpack("<Q", hdr[72:80])[0]
    n_ent = struct.unpack("<I", hdr[80:84])[0]
    ent_size = struct.unpack("<I", hdr[84:88])[0]
    old_alt = struct.unpack("<Q", hdr[32:40])[0]
    total_sectors = new_size // 512

    def read_entries():
        with open(disk, "rb") as f:
            f.seek(entries_lba * 512)
            return bytearray(f.read(n_ent * ent_size))

    entries = read_entries()
    # a FREE slot is an all-zero entry; if the table is full, fail rather than overwrite one.
    slot = next((i for i in range(n_ent) if entries[i * ent_size:(i + 1) * ent_size] == b"\x00" * ent_size),
                None)
    if slot is None:
        raise SystemExit("live-disk: the ISO's GPT has no free entry slot for casper-rw")

    # THE NEW PARTITION starts one sector past the old backup GPT, so it does not overlap the old table
    # (which the extension left mid-disk). It ends one sector before the new backup GPT at the tail.
    part_first = old_alt + 1 + 32  # +32 entries sectors, to clear the relocated backup region
    part_sectors = total_sectors - 34 - part_first  # 34 = backup header + entry array
    if part_sectors <= 0:
        raise SystemExit("live-disk: not enough tail space for casper-rw")
    part_last = part_first + part_sectors - 1

    import uuid
    e = bytearray(ent_size)
    e[0:16] = uuid.UUID("0FC63DAF-8483-4772-8E79-3D69D8477DE4").bytes_le  # Linux filesystem data
    e[16:32] = uuid.uuid4().bytes_le
    e[32:40] = struct.pack("<Q", part_first)
    e[40:48] = struct.pack("<Q", part_last)
    e[48:56] = struct.pack("<Q", 0)
    name = PERSISTENCE_LABEL.encode("utf-16-le")
    e[56:56 + len(name)] = name
    entries[slot * ent_size:(slot + 1) * ent_size] = e

    entries_crc = zlib.crc32(bytes(entries)) & 0xFFFFFFFF

    def build_header(my_lba: int, alt_lba: int, entries_start: int, last_usable: int) -> bytes:
        h = bytearray(hdr)
        h[16:20] = b"\x00\x00\x00\x00"
        h[24:32] = struct.pack("<Q", my_lba)
        h[32:40] = struct.pack("<Q", alt_lba)
        h[48:56] = struct.pack("<Q", last_usable)
        h[72:80] = struct.pack("<Q", entries_start)
        h[88:92] = struct.pack("<I", entries_crc)
        crc = zlib.crc32(bytes(h[:16]) + b"\x00\x00\x00\x00" + bytes(h[20:92])) & 0xFFFFFFFF
        h[16:20] = struct.pack("<I", crc)
        return bytes(h)

    # PRIMARY: header at LBA1, entries at their original LBA (unchanged location), covering the new
    # disk. last_usable = one before the new backup entries.
    new_backup_hdr_lba = total_sectors - 1
    new_backup_entries_lba = new_backup_hdr_lba - ((n_ent * ent_size + 511) // 512)
    last_usable = new_backup_entries_lba - 1
    primary = build_header(my_lba=1, alt_lba=new_backup_hdr_lba,
                           entries_start=entries_lba, last_usable=last_usable)
    # BACKUP: header at the very end, entries just before it, pointing back at LBA1.
    backup = build_header(my_lba=new_backup_hdr_lba, alt_lba=1,
                          entries_start=new_backup_entries_lba, last_usable=last_usable)

    with open(disk, "r+b") as f:
        f.seek(512)                       # primary header
        f.write(primary)
        f.seek(entries_lba * 512)         # primary entries
        f.write(bytes(entries))
        f.seek(new_backup_entries_lba * 512)   # backup entries
        f.write(bytes(entries))
        f.seek(new_backup_hdr_lba * 512)       # backup header
        f.write(backup)

    _protective_mbr_fix(disk)
    start_byte = part_first * 512
    size_bytes = part_sectors * 512
    _log("partition added (targeted entry append): sector %d..%d (%d MiB) label %s"
         % (part_first, part_last, size_bytes >> 20, PERSISTENCE_LABEL))
    return start_byte, size_bytes


# --------------------------------------------------------------------------- the whole build

def read_proof(disk: pathlib.Path) -> str | None:
    """Read `/easyvm-proof.txt` out of the disk's casper-rw `upper/`, or None if it is not there.

    THIS IS THE BOOT PROOF'S WITNESS, read from the HOST after the guest is powered off. The live
    session's `/` is the overlay whose upper layer is this partition's `upper/`, so a file the guest
    writes to `/` lands here - which is both "the unit ran in the guest" and "persistence mounted".
    A disk whose partition has no such file never booted the live session, or never ran the unit.
    """
    found = _find_casper_rw(disk)
    if not found:
        return None
    part = _read_partition(disk, *found)
    try:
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
    """Read the built disk back and prove its load-bearing facts. Returns them."""
    facts: dict = {}
    # (a) the partition table has a casper-rw partition (read directly: sgdisk refuses some isohybrids)
    found = _find_casper_rw(disk)
    if not found:
        raise SystemExit("live-disk: built disk has NO %s partition in its GPT" % PERSISTENCE_LABEL)
    start_byte, size_bytes = found
    facts["partition"] = "casper-rw at byte %d, %d MiB" % (start_byte, size_bytes >> 20)

    # (b) the ext4 partition is labelled casper-rw and CONTAINS the agent + enabled units
    part = _read_partition(disk, start_byte, size_bytes)
    try:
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
    grub_ok = False
    for rel in ("/boot/grub/grub.cfg", "/boot/grub/loopback.cfg"):
        try:
            _run(["xorriso", "-osirrox", "on", "-indev", str(disk),
                  "-extract", rel, str(cfg)])
            if "persistent" in cfg.read_text(errors="replace"):
                grub_ok = True
                break
        except subprocess.CalledProcessError:
            continue
    facts["persistent_in_grub"] = grub_ok
    torito = _run(["xorriso", "-indev", str(disk), "-report_el_torito", "plain"]).stdout
    facts["el_torito"] = "El Torito boot img" in torito
    return facts
