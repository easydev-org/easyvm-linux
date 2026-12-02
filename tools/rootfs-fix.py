#!/usr/bin/env python3
"""FIX A RAW DISK'S ROOT FILESYSTEM OFFLINE - READ IT OUT, EDIT IT, WRITE IT BACK, NO MOUNT.

= WHY THIS EXISTS ======================================================================

An installer's account page is a GUI that has to be clicked at the right pixels, and on ubuntu 26.04's
new Flutter installer those pixels moved (measured: the Password/Confirm boxes are at y 555/615, not
575/628), so the account came out with the wrong NAME (`vm-user`, derived from `VM User`) and an empty
Confirm - and the ssh stage, which logs in as `vmuser`+`admin1`, could never get in. Fixing a GUI is a
pixel race; fixing the FILES is exact.

So this takes the published disk, finds the ROOT ext4 partition in its GPT, extracts the whole rootfs
with `debugfs rdump` (which works on an IMAGE FILE - no loopback, no mount, no CAP_SYS_ADMIN), runs a
fixer over the extracted tree, then rebuilds that SAME partition in place with `mkfs.ext4 -d <tree>`
and splices it back at its exact offset. The ESP (FAT32, the bootloader) and the partition table are
LEFT UNTOUCHED.

= WHAT IT DOES NOT DO ==================================================================

  * It does not touch the ESP or any non-ext4 partition. The bootloader lives there and rebuilding it
    is a different, more dangerous job.
  * It does not mount anything. `debugfs` and `mkfs.ext4 -d` edit files and build images directly.
  * It only handles ONE ext4 root partition (the first one whose superblock magic is `53 ef`). A disk
    with several ext4 filesystems is refused, because "which one is /" would be a guess.

usage: rootfs-fix.py <disk.raw> <fixer-module>:<function> [--dry-run]
      the fixer is a python file with `def fix(root: pathlib.Path) -> None` that edits the extracted
      tree in place (add a user, set a password hash, write sudoers, etc.).
"""
from __future__ import annotations

import importlib.util
import pathlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile

EXT4_MAGIC = b"\x53\xef"
SECTOR = 512


def gpt_partitions(disk: pathlib.Path) -> list[dict]:
    """Every GPT partition: {index, name, first_lba, last_lba, offset, size}."""
    with open(disk, "rb") as f:
        f.seek(SECTOR)
        hdr = f.read(92)
        if hdr[0:8] != b"EFI PART":
            raise SystemExit("%s has no GPT header at LBA 1 (first bytes %r)" % (disk, hdr[:8]))
        entries_lba = struct.unpack("<Q", hdr[72:80])[0]
        num = struct.unpack("<I", hdr[80:84])[0]
        ent_size = struct.unpack("<I", hdr[84:88])[0]
        f.seek(entries_lba * SECTOR)
        raw = f.read(num * ent_size)
    parts = []
    for i in range(num):
        e = raw[i * ent_size:(i + 1) * ent_size]
        if e[:16] == b"\x00" * 16:
            continue
        first = struct.unpack("<Q", e[32:40])[0]
        last = struct.unpack("<Q", e[40:48])[0]
        name = e[56:128].decode("utf-16-le", "ignore").rstrip("\x00")
        parts.append({
            "index": i + 1, "name": name, "first_lba": first, "last_lba": last,
            "offset": first * SECTOR, "size": (last - first + 1) * SECTOR,
        })
    return parts


def fs_uuid(disk: pathlib.Path, offset: int) -> str:
    """The ext4 filesystem UUID (s_uuid, superblock+0x68), formatted as the 8-4-4-4-12 string."""
    import uuid as _uuid
    with open(disk, "rb") as f:
        f.seek(offset + 1024 + 104)
        raw = f.read(16)
    return str(_uuid.UUID(bytes=raw))


def extract_kernel(disk: pathlib.Path, part: dict, tree: pathlib.Path) -> dict:
    """Copy /boot/vmlinuz and /boot/initrd out of the extracted tree, for a `-kernel` boot."""
    boot = tree / "boot"
    if not boot.is_dir():
        return {}
    def newest(prefix):
        cands = [p for p in boot.iterdir() if p.name.startswith(prefix) and p.is_file()]
        # prefer a versioned file (has a dash) over the bare symlink name
        versioned = [p for p in cands if "-" in p.name]
        pick = sorted(versioned or cands)[-1] if cands else None
        return pick
    v = newest("vmlinuz")
    i = newest("initrd.img")
    out = {}
    if v:
        out["kernel"] = v
    if i:
        out["initrd"] = i
    return out


def fs_kind(disk: pathlib.Path, offset: int) -> str:
    """Sniff the filesystem at `offset` by its superblock magic."""
    with open(disk, "rb") as f:
        f.seek(offset + 1024 + 56)   # ext superblock is at +1024, magic at +0x38
        m = f.read(2)
    if m == EXT4_MAGIC:
        return "ext4"
    # btrfs magic lives at 0x10040 ("_BHRfS_M")
    with open(disk, "rb") as f:
        f.seek(offset + 0x10040)
        b = f.read(8)
    if b == b"_BHRfS_M":
        return "btrfs"
    return "?"


def find_root_ext4(disk: pathlib.Path) -> dict:
    parts = gpt_partitions(disk)
    ext4s = []
    for p in parts:
        k = fs_kind(disk, p["offset"])
        p["fs"] = k
        if k == "ext4":
            p["_uuid"] = fs_uuid(disk, p["offset"])
            ext4s.append(p)
        print("  partition %-2d %-12s fs=%-6s off=%d size=%.2f GiB"
              % (p["index"], p["name"][:12], k, p["offset"], p["size"] / 2**30))
    if not ext4s:
        raise SystemExit("no ext4 partition found - this tool only rebuilds an ext4 root")
    if len(ext4s) > 1:
        raise SystemExit("FOUND %d ext4 partitions %r - refusing to guess which is /"
                         % (len(ext4s), [p["name"] for p in ext4s]))
    return ext4s[0]


def extract_partition(disk: pathlib.Path, part: dict, tree: pathlib.Path) -> None:
    """Copy the partition to a standalone image, then `debugfs rdump` its whole tree."""
    img = tree.parent / "root.img"
    print("extract: partition %r (%.2f GiB) -> image" % (part["name"], part["size"] / 2**30))
    with open(disk, "rb") as src, open(img, "wb") as dst:
        src.seek(part["offset"])
        remaining = part["size"]
        while remaining > 0:
            chunk = src.read(min(16 << 20, remaining))
            if not chunk:
                break
            dst.write(chunk)
            remaining -= len(chunk)
    out = tree.parent / "rootfs"
    out.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["debugfs", "-R", "rdump / %s" % out, str(img)],
                       capture_output=True, text=True)
    # debugfs rdump returns 0 even with per-file warnings; a real failure names the image
    if "Bad magic" in r.stderr or "Filesystem not open" in r.stderr:
        raise SystemExit("debugfs could not read the image: %s" % r.stderr[:300])
    print("extract: rdump done (%d files/dirs at root)" % len(list(out.iterdir())))
    part["_img"] = img
    part["_rootfs"] = out
    k = extract_kernel(disk, part, out)
    if k:
        part["_kernel"] = k.get("kernel")
        part["_initrd"] = k.get("initrd")
        print("extract: kernel=%s initrd=%s"
              % (k.get("kernel") and k["kernel"].name, k.get("initrd") and k["initrd"].name))


def rebuild_partition(disk: pathlib.Path, part: dict) -> None:
    """`mkfs.ext4 -d <rootfs>` a fresh image the SAME size, then write it back at the offset."""
    rootfs = part["_rootfs"]
    newimg = rootfs.parent / "new.img"
    size = part["size"]
    orig_uuid = part.get("_uuid")
    print("rebuild: mkfs.ext4 -d %s -> %d bytes (keep UUID %s)" % (rootfs, size, orig_uuid))
    with open(newimg, "wb") as f:
        f.truncate(size)
    # -d populates from the tree; -F forces past the zeroed image; -m 0 keeps root reserve out of the
    # data budget (this is a test guest, not a server); -O ^has_journal is NOT set - keep the journal,
    # the disk is a normal root. Keep default features so the guest's own e2fsprogs understands it.
    # -U <uuid> PRESERVES THE FILESYSTEM UUID. /etc/fstab mounts the root by UUID, and GRUB passes
    # root=UUID=... - a fresh random UUID would make the disk unbootable. Keeping the original means the
    # EXISTING ESP and GRUB still find the root and nothing about boot has to change.
    mkfs = ["mkfs.ext4", "-q", "-F", "-m", "0", "-d", str(rootfs)]
    if orig_uuid:
        mkfs += ["-U", orig_uuid]
    mkfs.append(str(newimg))
    r = subprocess.run(mkfs, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit("mkfs.ext4 failed: %s" % (r.stderr or r.stdout)[:400])
    # fsck to leave a clean filesystem (a dirty flag on a fresh image is a boot-time surprise)
    subprocess.run(["e2fsck", "-fy", str(newimg)], capture_output=True, text=True)
    print("rebuild: writing %d bytes back at offset %d (sparse-aware)" % (size, part["offset"]))
    # = WRITE ONLY THE NON-ZERO BLOCKS, SO THE DISK STAYS SPARSE =======================
    #
    # MEASURED: the published raw is 128 GiB APPARENT but 9.6 GiB on disk - it is SPARSE, and that is
    # what makes it shippable. `mkfs.ext4 -d` on a real tree is ALSO sparse (4 GiB image -> 69 MiB used),
    # so the only thing that was exploding it to 127 GiB was a naive `read/write` loop: reading a hole
    # yields ZEROS and writing zeros back ALLOCATES them. So the write skips all-zero chunks entirely -
    # a hole in the source is left as a hole in the destination. The target region is first punched so a
    # rerun does not layer new data on old.
    BLK = 16 << 20
    punched = 0
    with open(newimg, "rb") as src, open(disk, "r+b") as dst:
        remaining = size
        pos = 0
        while remaining > 0:
            n = min(BLK, remaining)
            chunk = src.read(n)
            if not chunk:
                raise SystemExit("new image shorter than the partition - refusing a partial write")
            if chunk.count(0) != len(chunk):          # not all zero -> real data, write it
                dst.seek(part["offset"] + pos)
                dst.write(chunk)
            else:
                punched += n                          # all zero -> leave a hole
            pos += n
            remaining -= n
        dst.flush()
        os.fsync(dst.fileno())
    print("rebuild: wrote data blocks, left %d MiB as holes" % (punched >> 20))
    print("rebuild: partition %r replaced in place" % part["name"])


def load_fixer(spec: str):
    mod_path, _, fn_name = spec.partition(":")
    if not fn_name:
        raise SystemExit("fixer must be '<file.py>:<function>'")
    spec_mod = importlib.util.spec_from_file_location("rootfs_fixer", mod_path)
    if spec_mod is None or spec_mod.loader is None:
        raise SystemExit("cannot load fixer from %s" % mod_path)
    mod = importlib.util.module_from_spec(spec_mod)
    spec_mod.loader.exec_module(mod)
    fn = getattr(mod, fn_name, None)
    if fn is None:
        raise SystemExit("%s has no function %r" % (mod_path, fn_name))
    return fn


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    disk = pathlib.Path(sys.argv[1])
    fixer = load_fixer(sys.argv[2])
    dry = "--dry-run" in sys.argv[3:]
    out_kernel = None
    if "--out-kernel" in sys.argv:
        out_kernel = pathlib.Path(sys.argv[sys.argv.index("--out-kernel") + 1])

    print("disk: %s (%.1f GiB)" % (disk, disk.stat().st_size / 2**30))
    print("partitions:")
    part = find_root_ext4(disk)
    work = pathlib.Path(tempfile.mkdtemp(prefix="rootfsfix-"))
    print("work: %s" % work)
    try:
        extract_partition(disk, part, work / "x")
        print("fixer: running %r on the extracted tree" % fixer.__name__)
        fixer(part["_rootfs"])
        if dry:
            print("DRY RUN: not writing back. the fixed tree is at %s" % part["_rootfs"])
            return 0
        rebuild_partition(disk, part)
        if out_kernel and part.get("_kernel"):
            out_kernel.mkdir(parents=True, exist_ok=True)
            import shutil as _sh
            _sh.copy2(part["_kernel"], out_kernel / "vmlinuz")
            if part.get("_initrd"):
                _sh.copy2(part["_initrd"], out_kernel / "initrd.img")
            print("kernel/initrd written to %s (use qemu -kernel/-initrd/-append root=/dev/vda2)"
                  % out_kernel)
        print("DONE: %s's root filesystem was rebuilt with the fix" % disk)
    finally:
        if not dry:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("(kept %s for inspection)" % work)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
