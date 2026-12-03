#!/usr/bin/env python3
"""BUILD A PERSISTENT LIVE DISK FROM A LIVE ISO - the `prepare`-side half of the live-disk proof.

    python3 scripts/build-live-disk.py --iso <ubuntu.iso> --out disk.raw --agent <agent> [--tail-mib N]

= WHERE THIS RUNS, AND WHY ==================================================================

It needs `sgdisk` (gdisk), `mke2fs`/`debugfs` (e2fsprogs) and `xorriso` - and it must NOT need root
or CAP_SYS_ADMIN, because the pipeline builds inside a `container:` job that cannot mount. Neither
this script nor `lib/livedisk.py` mounts anything: the partition is built with `mke2fs -d` and read
with `debugfs`, and the ISO is rebuilt with xorriso. So it runs in any Debian that has those packages,
which is what `.github/workflows/live-disk-poc.yml` installs.

= IT VERIFIES ITS OWN OUTPUT, BECAUSE A BUILDER THAT ONLY SAYS "DONE" PROVES NOTHING ==========

After writing the disk it reads it back (`lib/livedisk.verify_disk`) and checks the four facts the boot
proof depends on: a casper-rw partition exists, its ext4 is labelled casper-rw, the agent + enabled
unit are inside its `upper/`, and the ISO's grub.cfg now says `persistent`. A build that cannot show
those is a failure HERE, before a 5-minute live boot is spent discovering it.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from lib import livedisk  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iso", required=True, type=pathlib.Path)
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("--agent", required=True, type=pathlib.Path)
    ap.add_argument("--tail-mib", type=int, default=4096)
    ap.add_argument("--work", type=pathlib.Path, default=None)
    a = ap.parse_args()

    livedisk.build(a.iso, a.out, a.agent, tail_mib=a.tail_mib, work=a.work)
    facts = livedisk.verify_disk(a.out)
    print("verify: %s" % json.dumps(facts, indent=2), flush=True)

    bad = [k for k in ("partition", "label", "agent", "enabled", "persistent_in_grub", "el_torito")
           if not facts.get(k)]
    if bad:
        print("::error::live disk FAILED verification: %s" % ", ".join(bad), file=sys.stderr)
        return 1
    print("LIVE-DISK-OK: %s (%d MiB)" % (a.out, a.out.stat().st_size >> 20), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
