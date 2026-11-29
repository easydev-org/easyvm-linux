#!/usr/bin/env python3
"""Write the prepare.py and python-install workflow for every install leg that has an install.py.

= WHY THIS EXISTS AS A SCRIPT AND NOT EIGHT COPIES ====================================

    Each leg's prepare.py differs in FOUR VALUES - the vendor URL, the sha256 pin, the byte count and
    the tag - and in nothing else. Eight copies of a 200-line file is eight places for one of those
    values to drift, which is exactly what happened between anduinos' and nixos' `assets` maps: a tag
    was renamed in one file and the pair disagreed for a day. The template is the one pearos' leg
    proved (run 46192210178: prepare, install and live all green).

= THE CATALOGUE IS THE SOURCE OF THE FOUR VALUES ======================================

    `artifacts-publish.yml` has carried a sha256 for every ISO since a 404 page arrived with a 200,
    so the pin is read from there rather than retyped. A leg whose row is missing is a leg this
    script REFUSES, because a prepare with a guessed digest is a prepare that publishes anything.

= AND THE TAG IS RE-PUBLISHED AS A FILE ===============================================

    Every `iso-*` tag in the package today is a `.tar` holding the ISO, which is what
    `artifacts-publish.yml` used to publish, and a guest whose firmware reads a tar as a CD-ROM
    answers `BdsDxe: failed to load Boot0002 "UEFI QEMU DVD-ROM" ... : Not Found`. The template
    downloads from the vendor and checks the pin. When the vendor refuses (Cloudflare rate-limited
    pearos' mirror for an hour), it unpacks the tag this organisation already holds and checks the
    SAME pin - a one-time migration, not a compatibility layer: once the tag is a file, `tarfile`
    says so and only the vendor path runs.

Usage:
    python3 .github/write-prepares.py            # every leg with an install.py
    python3 .github/write-prepares.py manjaro    # one
"""

from __future__ import annotations

import os
import pathlib
import re
import sys

# distro -> (the tag the install reads, the file name the install asks for)
LEGS = {
    "manjaro":   ("iso-manjaro-kde",     "manjaro.iso"),
    "mint":      ("iso-mint-cinnamon",   "mint.iso"),
    "zorin":     ("iso-zorin-core",      "zorin.iso"),
    "mx":        ("iso-mx-xfce",         "mx.iso"),
    "popos":     ("iso-popos-desktop",   "popos.iso"),
    "cachyos":   ("iso-cachyos-desktop", "cachyos.iso"),
    "endeavour": ("iso-endeavouros",     "endeavour.iso"),
    "kubuntu":   ("iso-kubuntu-desktop", "kubuntu.iso"),
}

PREPARE = '''#!/usr/bin/env python3
"""{distro} — PREPARE: fetch the ISO from upstream, verify it, publish the FILE.

= A TAG IS THE FILE NOW ===============================================================

    `{tag}` in the package is a `.tar` holding an ISO - what `artifacts-publish.yml` used to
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

URL = {url!r}
SHA256 = {sha!r}
SIZE = {size}

FILENAME = {filename!r}
TAG = {tag!r}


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
            with urllib.request.urlopen(req, timeout=300) as r, \\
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
    digests = await push_many(registry, [(TAG, dest)])
    for tag, digest in digests.items():
        log_step("published", "%s -> %s" % (tag, digest))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="prepare.py")
    ap.add_argument("--work", default=os.environ.get("EASYVM_WORK", "/work"))
    a = ap.parse_args()
    asyncio.run(prepare(pathlib.Path(a.work)))
'''

WORKFLOW = '''name: {distro}-python

# {distro} INSTALL AS A PYTHON WALKTHROUGH. prepare re-publishes the ISO as a FILE; install drives
# the installer with the script translated from `{distro}/steps/install.walk`.
#
# THE PREPARE HALF IS NOT OPTIONAL. Every `iso-*` tag in the package is a `.tar` holding an ISO, and
# a guest whose firmware reads a tar as a CD-ROM answers
# `BdsDxe: failed to load Boot0002 "UEFI QEMU DVD-ROM" ... : Not Found`.

on:
  workflow_dispatch:
    inputs:
      disks_repository:
        description: "the ghcr package that holds the ISOs"
        default: "easydev-org/easyvm-linux"

concurrency:
  group: {distro}-python
  cancel-in-progress: true

permissions:
  contents: read
  packages: write
  checks: write

jobs:
  prepare:
    runs-on: ubuntu-24.04
    timeout-minutes: 90
    container:
      image: ghcr.io/easydev-org/easyvm-client:${{{{ vars.EASYVM_CLIENT_TAG || 'v0.0.5' }}}}
      credentials:
        username: ${{{{ github.actor }}}}
        password: ${{{{ secrets.GITHUB_TOKEN }}}}
    steps:
      - uses: actions/checkout@v4
      - name: fetch, verify and publish the ISO
        uses: easydev-org/easyactions/log-stream@main
        with:
          token: ${{{{ github.token }}}}
          name: {distro}-prepare
          interval: "10"
          max_bytes: "60000"
          command: |
            set -eu
            export GITHUB_TOKEN="${{{{ github.token }}}}"
            export EASYVM_PUBLISH_REPOSITORY="${{{{ inputs.disks_repository }}}}"
            cd "$GITHUB_WORKSPACE"
            PYTHONUNBUFFERED=1 python3 {distro}/steps/prepare.py --work "$GITHUB_WORKSPACE"

  install:
    needs: prepare
    if: |
      always() && needs.prepare.result == 'success'
    uses: easydev-org/easyvm/.github/workflows/stage-python.yml@v0.0.5-rc
    secrets: inherit
    with:
      daemon_image_tag: v0.0.5-rc
      client_image_tag: v0.0.5
      group: {distro}-python
      disks_repository: ${{{{ inputs.disks_repository }}}}
      disk_gb: "128"
      user: vmuser
      password: admin1
      stages: |
        [
          {{
            "name": "{out}-install",
            "script": "{distro}/steps/install.py",
            "assets": {{"{iso}": "{tag}"}},
            "pull": "",
            "out": "{out}.qcow2",
            "publish": "{out}",
            "seed": "",
            "timeout": 150
          }}
        ]
'''


def catalogue(root: pathlib.Path) -> dict[str, tuple[str, str, str]]:
    """tag -> (url, sha256, size) from the publisher's own catalogue."""
    text = (root / ".github/workflows/artifacts-publish.yml").read_text()
    rows: dict[str, tuple[str, str, str]] = {}
    for line in text.splitlines():
        m = re.search(r'tag: "([^"]+)".*?url: "([^"]+)", sha: "([^"]*)"(?:, size: "(\d+)")?', line)
        if m:
            rows[m.group(1)] = (m.group(2), m.group(3), m.group(4) or "")
    return rows


def main(argv: list[str]) -> int:
    root = pathlib.Path(".").resolve()
    rows = catalogue(root)
    want = argv[1:] or list(LEGS)
    bad = 0
    for distro in want:
        tag, filename = LEGS[distro]
        if tag not in rows:
            print("SKIP %-10s no catalogue row for %s" % (distro, tag))
            bad += 1
            continue
        url, sha, size = rows[tag]
        if not sha or not size:
            # A PREPARE WITH A GUESSED DIGEST PUBLISHES ANYTHING, so this refuses rather than writes.
            print("SKIP %-10s the catalogue row has no sha256/size for %s" % (distro, tag))
            bad += 1
            continue
        leg = root / distro
        if not (leg / "steps/install.py").exists():
            print("SKIP %-10s has no install.py yet" % distro)
            bad += 1
            continue
        (leg / "steps/prepare.py").write_text(PREPARE.format(
            distro=distro, tag=tag, filename=filename, url=url, sha=sha, size=int(size)))
        out = "linux-" + distro
        (root / ".github/workflows" / ("%s-install-python.yml" % distro)).write_text(
            WORKFLOW.format(distro=distro, tag=tag, iso=filename, out=out))
        print("ok   %-10s prepare.py + workflow  (%s, %s bytes, sha %s...)"
              % (distro, tag, size, sha[:12]))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))