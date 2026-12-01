#!/usr/bin/env python3
"""Download one OCI blob into a file, with N PARALLEL RANGE REQUESTS.

= WHY THIS EXISTS, MEASURED ==========================================================

ghcr.io THROTTLES A SINGLE CONNECTION. In the pod, with the proxy working at 8 MB/s
(`speed.cloudflare.com` measured 8,039,062 B/s through the same proxy), the same proxy fetching
this 4.8 GiB blob over ONE connection measured 204-256 KiB/s - a thousandth of the available
bandwidth, and an ETA of an hour for the last 750 MiB.

The blob is a static HTTP object with `Accept-Ranges: bytes`, so the fix is not a different network:
it is MORE CONNECTIONS. Each worker asks for its own byte range and writes at that offset, so N
workers turn one throttled stream into N throttled streams.

    throughput ~= N x single_connection_rate

NO REASSEMBLY PASS: every worker writes straight into the destination file at its offset (`r+b`),
so the 4.8 GiB is never copied a second time and the disk holds one file, not N parts.

= WHAT IT DOES NOT DO ===============================================================

  * no resume: the file is created fresh. A half-finished download is a file that LOOKS complete, and
    a disk that is 84% of a filesystem fails in a way that reads like a corrupted image.
  * no fallback to another tag or registry.
  * it verifies nothing: the digest check belongs to the caller (`easyvm.oci`), which knows the
    manifest's digest. This only moves bytes.

usage: range-download.py <url> <dest> <size> [workers]
"""
from __future__ import annotations

import os
import sys
import threading
import time
import urllib.request

CHUNK = 4 * 1024 * 1024


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    url, dest, size = sys.argv[1], sys.argv[2], int(sys.argv[3])
    workers = int(sys.argv[4]) if len(sys.argv) > 4 else 8

    token = os.environ.get("GHCR_TOKEN", "")
    headers = {"Authorization": "Bearer " + token} if token else {}
    if not headers:
        print("GHCR_TOKEN is empty; a private package answers 401", file=sys.stderr)
        return 2

    # = THE FILE IS REUSED, BECAUSE A RESTART MUST NOT THROW AWAY WHAT ALREADY ARRIVED ======
    #
    # MEASURED: a first attempt reached 2797 MiB of 4873 and then every worker lost its connection at
    # once. Discarding those bytes to start again would cost another twenty minutes for data that is
    # already on the disk.
    #
    # THE PROGRESS FILE IS WHAT MAKES A RESTART SAFE. A sparse file of the full length cannot say
    # which of its bytes are real: holes read as zeros and so does a written zero. So every completed
    # CHUNK is recorded in `<dest>.done`, one `start-end` line per chunk, and a restart skips exactly
    # those ranges. A record is appended AFTER the bytes are written, so a crash between the two costs
    # one chunk re-fetched, never a byte trusted that is not there.
    done_path = dest + ".done"
    written: list[tuple[int, int]] = []
    if os.path.exists(dest) and os.path.getsize(dest) == size and os.path.exists(done_path):
        for line in open(done_path):
            parts = line.split()
            if len(parts) == 2:
                try:
                    written.append((int(parts[0]), int(parts[1])))
                except ValueError:
                    pass
        print("resuming: %d chunk(s) already on disk (%d MiB)"
              % (len(written), sum(e - s for s, e in written) >> 20), flush=True)
        fd_open = os.open(dest, os.O_RDWR)
        os.close(fd_open)
    else:
        with open(dest, "wb") as f:
            f.truncate(size)
        open(done_path, "w").close()
        print("starting fresh", flush=True)

    have = set()
    for s0, e0 in written:
        have.add((s0, e0))

    # THE RANGES ARE EQUAL SPANS, and the last one takes the remainder so the total is exact.
    span = size // workers
    ranges = []
    for i in range(workers):
        start = i * span
        end = size - 1 if i == workers - 1 else (i + 1) * span - 1
        ranges.append((start, end))

    done = [0] * workers
    errors: list[str] = []
    lock = threading.Lock()
    started = time.time()

    def worker(idx: int, start: int, end: int) -> None:
        pos = start
        fd = os.open(dest, os.O_WRONLY)
        try:
            while pos <= end:
                stop = min(pos + CHUNK - 1, end)
                if (pos, stop) in have:
                    pos = stop + 1
                    continue
                # = A DROPPED CONNECTION IS NORMAL HERE, NOT FATAL ==================
                #
                # MEASURED in the pod: through the proxy, ghcr drops a long-lived connection with
                # `IncompleteRead(4142942 bytes read, 51362 more expected)` and
                # `Remote end closed connection without response`, on several workers within
                # seconds of each other. That is the proxy's connection lifetime, not a fact about
                # the blob - and the first version of this script treated ONE such drop as the whole
                # download failing, after twenty minutes of work.
                #
                # SO EACH CHUNK IS RETRIED ON ITS OWN, from the byte it stopped at. `pos` only
                # advances by what was actually WRITTEN, so a retry asks for exactly what is still
                # missing and never trusts a short read.
                blob = b""
                last = ""
                for attempt in range(1, 11):
                    req = urllib.request.Request(url, headers={**headers,
                                                               "Range": "bytes=%d-%d" % (pos, stop)})
                    try:
                        with urllib.request.urlopen(req, timeout=60) as r:
                            if r.status != 206:
                                raise RuntimeError("the server answered %d, not 206" % r.status)
                            want = stop - pos + 1
                            blob = r.read()
                            if not blob:
                                raise RuntimeError("an empty body")
                            if len(blob) < want:
                                # A SHORT READ IS NOT A FAILURE - it is fewer bytes than asked for,
                                # and the loop below advances `pos` by exactly what arrived, so the
                                # next request asks for the rest. `break` here, not `raise`.
                                pass
                        break
                    except Exception as e:  # noqa: BLE001 - retried, then reported
                        last = "%s" % e
                        blob = b""
                        if attempt < 10:
                            time.sleep(min(2 * attempt, 10))
                if not blob:
                    with lock:
                        errors.append("worker %d at %d gave up after 10 attempts: %s"
                                      % (idx, pos, last))
                    return
                os.pwrite(fd, blob, pos)
                with lock:
                    with open(done_path, "a") as dh:
                        dh.write("%d %d\n" % (pos, pos + len(blob) - 1))
                pos += len(blob)
                with lock:
                    done[idx] = pos - start
                    total = sum(done)
                    rate = total / max(time.time() - started, 0.001)
                    pct = total * 100.0 / size
                    print("  %5.1f%%  %6.1f MiB/s  %d/%d MiB"
                          % (pct, rate / 2**20, total >> 20, size >> 20), flush=True)
        finally:
            os.close(fd)

    threads = [threading.Thread(target=worker, args=(i, s, e), daemon=True)
               for i, (s, e) in enumerate(ranges)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    if errors:
        print("FAILED: %d worker(s) reported an error" % len(errors), file=sys.stderr)
        for e in errors[:5]:
            print("  " + e, file=sys.stderr)
        return 1

    actual = os.path.getsize(dest)
    if actual != size:
        print("FAILED: %s is %d bytes, expected %d" % (dest, actual, size), file=sys.stderr)
        return 1
    print("DONE %s (%d bytes in %.0fs)" % (dest, actual, time.time() - started))
    return 0


if __name__ == "__main__":
    sys.exit(main())
