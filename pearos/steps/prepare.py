#!/usr/bin/env python3
"""pearos — PREPARE: fetch the ISO from upstream, verify it, publish the FILE.

= WHAT THIS REPLACES, AND WHY IT MATTERS ==============================================

    `iso-pearos` in the ghcr package is a `.tar` holding `iso-pearos` - a 3.2 GiB ISO wrapped in
    another file of the same size. MEASURED in the cluster pod: the tag's content starts with a tar
    header, so `python3` reading it as an ISO found no `CD001` at sector 16 and the guest's firmware
    answered

        BdsDxe: failed to load Boot0002 "UEFI QEMU DVD-ROM" ... : Not Found

    - a run that looked like a broken ISO and was a wrapper.

    A TAG IS THE FILE NOW. This stage downloads the ISO from the vendor, checks its sha256 against the
    pin, and pushes THAT FILE - so the consumer gets an ISO, byte for byte.

= THE PIN IS IN THE REPOSITORY ========================================================

    It comes from `artifacts-publish.yml`'s catalogue, where every ISO has carried a sha256 since the
    day a 404 page arrived with a 200. A download that does not match is DELETED rather than kept:
    a wrong file that stays on disk is "already complete" on the next run.

= PREPARE TALKS TO UPSTREAM AND NOTHING ELSE DOES =====================================

    The install stage reads ghcr and never falls back to the vendor, so a leg's bytes are what this
    organisation published.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import sys
import urllib.request

from easyvm.assets import push_many
from easyvm.oci import Registry
from easyvm.progress import Every, human_bytes, progress, step as log_step

# THE CATALOGUE ROW FOR THIS DISTRIBUTION, from artifacts-publish.yml.
URL = "https://iso.pearos.xyz/iso/pearOS-NiceC0re-2026.11-x86_64.iso"
SHA256 = "9f3cab6015c99cf013d4a0d62a04312809c6a2d21999a00463ebbb6ea125452c"
SIZE = 3467685888

# THE FILE THE INSTALL STAGE ASKS FOR, and the tag it lives under. The tag is the ISO's, not a tar's.
FILENAME = "pearos.iso"
TAG = "iso-pearos"


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def fetch(dest: pathlib.Path, *, attempts: int = 4) -> pathlib.Path:
    """Download the ISO, RESUMING from a `.part` across resets.

    `curl --retry` RETRIES FROM BYTE ZERO, and on a mirror that resets every few minutes that is the
    same failure five times - the measurement `scripts/mirror-one.sh` records. A `Range:` request on
    the partial file is a retry that makes progress.
    """
    part = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, attempts + 1):
        have = part.stat().st_size if part.exists() else 0
        if have == SIZE:
            part.replace(dest)
            return dest
        if have > SIZE:
            part.unlink()
            have = 0
        log_step("download %s" % dest.name, "attempt %d/%d from %s"
                 % (attempt, attempts, human_bytes(have)))
        req = urllib.request.Request(URL)
        req.add_header("Range", "bytes=%d-" % have if have else "bytes=0-")
        started = __import__("time").monotonic()
        throttled = Every(percent=2.0, seconds=15.0)
        try:
            with urllib.request.urlopen(req, timeout=300) as r, \
                    open(part, "ab" if r.status == 206 else "wb") as f:
                got = have
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    progress(dest.name, got, SIZE, started=started, it=throttled)
        except Exception as e:
            log_step("the transfer was cut", "%s - the partial file keeps %s"
                     % (e, human_bytes(part.stat().st_size if part.exists() else 0)))
            continue
        if part.stat().st_size == SIZE:
            part.replace(dest)
            return dest
        log_step("resuming", "%s of %s" % (human_bytes(part.stat().st_size), human_bytes(SIZE)))
    raise SystemExit("%d attempts and the file is %s of %s"
                     % (attempts, human_bytes(part.stat().st_size if part.exists() else 0),
                        human_bytes(SIZE)))


async def prepare(work: pathlib.Path) -> None:
    """Fetch, verify, publish - and the published thing is an ISO, not a tar."""
    work = pathlib.Path(work)
    dest = work / FILENAME

    if not dest.exists():
        await asyncio.to_thread(fetch, dest)
    log_step("verify %s" % dest.name, human_bytes(dest.stat().st_size))
    got = await asyncio.to_thread(_sha256, dest)
    if got != SHA256:
        # DELETED, so the next run cannot treat a wrong file as "already complete".
        dest.unlink(missing_ok=True)
        raise SystemExit("sha256 is %s, the pin is %s" % (got, SHA256))
    log_step("sha256 matches", got[:16] + "...")

    repo = os.environ.get("EASYVM_PUBLISH_REPOSITORY", "easydev-org/easyvm-linux")
    registry = Registry("ghcr.io", repo, token=os.environ.get("GITHUB_TOKEN", ""))
    log_step("publish", "%s -> %s" % (dest.name, TAG))
    digests = await push_many(registry, [(TAG, dest)])
    for tag, digest in digests.items():
        log_step("published", "%s -> %s" % (tag, digest))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="prepare.py")
    ap.add_argument("--work", default=os.environ.get("EASYVM_WORK", "/work"))
    a = ap.parse_args()
    asyncio.run(prepare(pathlib.Path(a.work)))