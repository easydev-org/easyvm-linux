#!/usr/bin/env python3
"""debian-waydroid PREPARE - build the base image ON THE RUNNER and publish it as `base-debian-waydroid`.

= WHY THIS RUNS IN CI AND NOT AS A PRE-PUBLISHED BLOB ==================================

The base image is a Debian 13 cloud qcow2 + the GENERIC kernel (binder) + waydroid + cage + the boot
oneshot + networking, built by `scripts/build-base.py` (rdump -> chroot apt -> mke2fs in place). Building
it HERE means the whole pipeline - build, publish, boot, prove - runs on a GitHub runner with KVM and a
real network, so the recipe is reproducible from the repository and does not depend on a hand-built blob.

The image is published to THIS repository's ghcr package as `base-debian-waydroid`, and the leg's
`assets: {"disk.raw": "base-debian-waydroid"}` pulls it in the SAME run.

Contract: `async def prepare(work)` (stage-python calls it with `--work $WORK`). It also accepts
`--work` on argv for a direct `python3 prepare.py --work /tmp`.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import subprocess
import sys
import urllib.request

# The builder lives in scripts/ (shared with a manual local build); import its `build()`.
REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
import build_base  # noqa: E402

from easyvm.oci import Registry  # noqa: E402
from easyvm.assets import push_many  # noqa: E402
from easyvm.progress import say  # noqa: E402

CLOUD_URL = ("https://cloud.debian.org/images/cloud/trixie/latest/"
             "debian-13-genericcloud-amd64.qcow2")
TAG = "base-debian-waydroid"


def _download(dest: pathlib.Path) -> None:
    if dest.exists() and dest.stat().st_size > 200_000_000:
        say("%s already present (%d bytes)" % (dest.name, dest.stat().st_size))
        return
    say("downloading %s" % CLOUD_URL)
    with urllib.request.urlopen(CLOUD_URL, timeout=300) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    say("downloaded %s (%d bytes)" % (dest.name, dest.stat().st_size))


def _need_tools() -> None:
    """The builder needs debugfs/mke2fs/e2fsck (e2fsprogs), sgdisk (gdisk), qemu-img, chroot."""
    import shutil
    have = {t: bool(shutil.which(t)) for t in ("debugfs", "mke2fs", "e2fsck", "sgdisk", "qemu-img",
                                               "chroot")}
    missing = [t for t, ok in have.items() if not ok]
    if not missing:
        return
    pkgs = []
    if any(t in missing for t in ("debugfs", "mke2fs", "e2fsck")):
        pkgs.append("e2fsprogs")
    if "sgdisk" in missing:
        pkgs.append("gdisk")
    if "qemu-img" in missing:
        pkgs.append("qemu-utils")
    say("installing tools: %s (pkgs: %s)" % (" ".join(missing), " ".join(pkgs)))
    # IN THE stage-python JOB CONTAINER THIS RUNS AS ROOT with apt; a plain runner needs sudo. Try
    # without sudo first, then with - and report what is still missing rather than dying silently.
    apt = ["apt-get", "install", "-y", "-qq"]
    for pre in ([], ["sudo"]):
        subprocess.run((pre + ["apt-get", "update", "-qq"]), check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(pre + apt + pkgs, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if all(shutil.which(t) for t in missing):
            break
    still = [t for t in missing if not shutil.which(t)]
    if still:
        raise SystemExit("[prepare] could not install/ find tools: %s" % " ".join(still))
    say("tools ready")


async def prepare(work: pathlib.Path) -> None:
    work = pathlib.Path(work)
    _need_tools()
    cloud = work / "debian13.qcow2"
    _download(cloud)
    out = work / "base-debian-waydroid.qcow2"
    say("building the base image (chroot apt: generic kernel + waydroid + cage)")
    # build() is synchronous (subprocess + chroot); run it off the loop.
    await asyncio.to_thread(build_base.build, cloud, out)
    say("built %s (%d MiB)" % (out.name, out.stat().st_size >> 20))

    # PUBLISH as `disk.raw` (the asset key the leg pulls) under the tag.
    publish = work / "disk.raw"
    if publish.exists() or publish.is_symlink():
        publish.unlink()
    os.link(out, publish) if os.stat(out).st_dev == os.stat(work).st_dev else \
        subprocess.run(["cp", str(out), str(publish)], check=True)
    repo = os.environ.get("EASYVM_PUBLISH_REPOSITORY", "easydev-org/easyvm-linux")
    reg = Registry("ghcr.io", repo, token=os.environ.get("GITHUB_TOKEN", ""))
    say("publishing %s -> %s" % (publish.name, TAG))
    digests = None
    last = None
    for attempt in range(1, 4):
        try:
            digests = await push_many(reg, [(TAG, publish)])
            break
        except Exception as e:  # noqa: BLE001
            last = e
            say("publish failed (attempt %d): %s" % (attempt, e))
            await asyncio.sleep(10)
    if digests is None:
        raise SystemExit("publishing %s failed: %s" % (TAG, last))
    say("published %s" % TAG)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default=os.environ.get("EASYVM_WORK", "."))
    a = ap.parse_args()
    asyncio.run(prepare(pathlib.Path(a.work)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
