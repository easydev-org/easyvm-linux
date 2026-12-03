#!/usr/bin/env python3
"""kubuntu — PREPARE: fetch the ISO from upstream, verify it, publish the FILE.

= A TAG IS THE FILE NOW ===============================================================

    `iso-kubuntu-desktop` in the package is a `.tar` holding an ISO - what `artifacts-publish.yml` used to
    publish. MEASURED in the cluster pod on pearos' tag: the content begins with a tar header, so
    reading it as an ISO finds no `CD001` at sector 16 and the guest's firmware answers

        BdsDxe: failed to load Boot0002 "UEFI QEMU DVD-ROM" ... : Not Found

    - a run that looks like a broken ISO and is a wrapper. This stage pushes THE FILE.

= THE PIN COMES FROM THE REPOSITORY ===================================================

    `artifacts-publish.yml` has carried a sha256 for every ISO since the day a 404 page arrived with
    a 200. A download that does not match is DELETED rather than kept, because a wrong file that
    stays on disk is "already complete" on the next run.

= AND IT IS THE ONLY STAGE THAT TALKS TO THE VENDOR ===================================

    The install stage reads ghcr and never falls back upstream, so a leg's bytes are what this
    organisation published. When the vendor refuses this stage unpacks the tag it already holds and
    checks the SAME pin - see `rewrite_the_tar_tag`.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import time
import urllib.request

from easyvm.assets import push_many
from easyvm.oci import Registry
from easyvm.progress import Every, human_bytes, progress, step as log_step

URL = 'https://cdimage.ubuntu.com/kubuntu/releases/26.04/release/kubuntu-26.04.1-desktop-amd64.iso'
SHA256 = '831e4d4bb85098339ba43d3502cd6619b27e76daf37246a084cd68a6413090b8'
SIZE = 5072990208

FILENAME = 'kubuntu.iso'
TAG = 'iso-kubuntu-desktop'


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

    A ONE-TIME MIGRATION, NOT A COMPATIBILITY LAYER. MEASURED on pearos: the vendor answered 403 to
    every request after the first (a CDN rate-limiting a 3 GiB pull from one egress), while the
    package already held the same bytes inside the tar the old publisher wrote. Waiting for a mirror
    that refuses is a stage that cannot proceed.

    IT IS SAFE BECAUSE THE BYTES ARE CHECKED AFTERWARDS against the same sha256 the pin names: a tar
    that held something else has a different digest, and `prepare` deletes it.

    ONCE EVERY ISO IS A FILE, THIS HAS NOTHING TO DO: `tarfile.is_tarfile` answers False and only
    the vendor path runs.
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
        raw.replace(dest)                 # a previous run of this stage already made it a file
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
        log_step("download %s" % dest.name,
                 "attempt %d/%d from %s" % (attempt, attempts, human_bytes(have)))
        req = urllib.request.Request(URL)
        # A USER-AGENT IS NOT DECORATION: WITHOUT ONE SOME MIRRORS ANSWER 403.
        # MEASURED on pearos' mirror: four attempts, each `HTTP Error 403: Forbidden`, while `curl`
        # on the same URL in the same container answered 200. The difference is the UA.
        req.add_header("User-Agent", "curl/8.5.0")
        req.add_header("Range", "bytes=%d-" % have if have else "bytes=0-")
        started = time.monotonic()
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
    # = PUSHING A MULTI-GiB BLOB TO ghcr IS INTERMITTENT, SO IT IS RETRIED ==============
    # MEASURED (ubuntu prepare, 2026-12-03, three runs in a row): download and sha256 both succeed, then
    # the PUSH fails with `RuntimeError: <urlopen error The write operation timed out>`. `Registry.timeout`
    # is a 120 s SOCKET-inactivity timeout, so this is the upload stalling mid-blob - a flaky link, not a
    # bad file or bad code. Three attempts, re-sending only the upload (the ISO is already on disk and
    # verified).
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
