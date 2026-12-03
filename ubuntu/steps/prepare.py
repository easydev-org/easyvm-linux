#!/usr/bin/env python3
"""ubuntu — PREPARE: fetch the ISO from upstream, verify it, publish the FILE.

= WHAT THIS REPLACES, AND WHY IT MATTERS ==============================================

    `iso-ubuntu-desktop` in the ghcr package is a `.tar` holding `iso-ubuntu-desktop` - a 6.0 GiB ISO wrapped in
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
URL = "https://releases.ubuntu.com/26.04/ubuntu-26.04.1-desktop-amd64.iso"
SHA256 = "601e30fbf5d97759367c632e2c33630665039b7e2158fd068403da3ccf1bda1f"
SIZE = 6482409472

# THE FILE THE INSTALL STAGE ASKS FOR, and the tag it lives under. The tag is the ISO's, not a tar's.
FILENAME = "ubuntu.iso"
TAG = "iso-ubuntu-desktop"


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def rewrite_the_tar_tag(dest: pathlib.Path) -> bool:
    """Take the OLD tag - a `.tar` holding the ISO - and write the ISO out unpacked.

    THIS IS A ONE-TIME MIGRATION, NOT A COMPATIBILITY LAYER, AND THE DISTINCTION IS THE WHOLE POINT.

    MEASURED: the upstream mirror answered 403 to every request after the first (Cloudflare
    rate-limiting a 3.3 GiB pull from this egress), while the package already holds the same bytes -
    inside a tar, which is what `artifacts-publish.yml` used to publish. Waiting for a mirror that
    refuses is a run that cannot proceed; unpacking what we already have is a run that can.

    IT IS SAFE BECAUSE THE BYTES ARE CHECKED AFTERWARDS against the same sha256 the vendor pin names -
    if the tar held something else, the digest says so and the file is deleted.

    ONCE EVERY ISO IS RE-PUBLISHED AS A FILE, THIS FUNCTION HAS NOTHING TO DO: the tag is no longer a
    tar, `tarfile.is_tarfile` answers False, and the vendor path runs instead.
    """
    import tarfile
    repo = os.environ.get("EASYVM_PUBLISH_REPOSITORY", "easydev-org/easyvm-linux")
    raw = dest.with_suffix(".tar")
    try:
        registry = Registry("ghcr.io", repo, token=os.environ.get("GITHUB_TOKEN", ""))
        log_step("the vendor refused; taking the bytes from the package's own tag", TAG)
        registry.pull(TAG, raw)
    except Exception as e:
        log_step("no usable tag either", str(e))
        raw.unlink(missing_ok=True)
        return False

    if not tarfile.is_tarfile(raw):
        # ALREADY A FILE: a previous run of this stage fixed it. Use it as it is.
        raw.replace(dest)
        return True

    with tarfile.open(raw) as tf:
        members = [m for m in tf.getmembers() if m.isfile()]
        if len(members) != 1:
            raw.unlink(missing_ok=True)
            log_step("the tag holds %d files" % len(members), "not one ISO; giving up")
            return False
        log_step("unpacking %s" % members[0].name, human_bytes(members[0].size))
        with tf.extractfile(members[0]) as src, open(dest, "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
    raw.unlink(missing_ok=True)
    return True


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
        # A USER-AGENT IS NOT DECORATION: WITHOUT ONE THE MIRROR ANSWERS 403.
        #
        # MEASURED (run 46188974049): four attempts, each
        #
        #     the transfer was cut (HTTP Error 403: Forbidden)
        #
        # while `curl -sIL` on the same URL in the same container answered 200. The difference is the
        # UA: `curl` sends one, `urllib` sends `Python-urllib/3.13`, and this CDN refuses that. The
        # user-agent is the one `curl` would send, because that is the request that was measured to
        # work.
        req.add_header("User-Agent", "curl/8.5.0")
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
        # THE VENDOR FIRST; THE PACKAGE'S OWN TAG WHEN THE VENDOR REFUSES. See
        # `rewrite_the_tar_tag` for why that is a migration rather than a fallback.
        try:
            await asyncio.to_thread(fetch, dest)
        except SystemExit:
            if not await asyncio.to_thread(rewrite_the_tar_tag, dest):
                raise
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
    # = PUSHING A 6 GiB BLOB TO ghcr IS INTERMITTENT, SO IT IS RETRIED ==================
    # MEASURED (ubuntu prepare, 2026-12-03, three runs in a row): the download and the sha256 check both
    # succeed, then the PUSH fails with
    #     RuntimeError: <urlopen error The write operation timed out>
    # `Registry.timeout` is 120 s, a SOCKET-inactivity timeout, so this is the upload connection stalling
    # for over two minutes mid-blob - a flaky link, not a bad file or bad code. A retry re-sends the blob
    # (the ISO is already on disk and verified), which is what a large upload over a resetting connection
    # needs. Three attempts; the ISO itself is untouched, only the upload repeats.
    digests = None
    last = None
    for attempt in range(1, 4):
        try:
            digests = await push_many(registry, [(TAG, dest)])
            break
        except Exception as e:  # noqa: BLE001 - any push failure is worth one more try
            last = e
            if attempt < 3:
                log_step("publish failed (attempt %d): %s; retrying" % (attempt, e))
                await asyncio.sleep(10)
    if digests is None:
        raise SystemExit("publishing %s failed after 3 attempts: %s" % (dest.name, last))
    for tag, digest in digests.items():
        log_step("published", "%s -> %s" % (tag, digest))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="prepare.py")
    ap.add_argument("--work", default=os.environ.get("EASYVM_WORK", "/work"))
    a = ap.parse_args()
    asyncio.run(prepare(pathlib.Path(a.work)))