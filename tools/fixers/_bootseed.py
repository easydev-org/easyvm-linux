"""Install a systemd oneshot that fetches the seeder from the host share and runs it - NO TTY.

This is the piece that removes the console entirely: instead of the stage switching VT, logging in and
typing commands (OCR, keystrokes, lost characters), the DISK runs the seeder by itself at boot, as root,
with plain networking. The stage only has to ssh in afterwards and read the marker.

The unit:
  easyvm-seed.service  (oneshot, After=network-online.target, WantedBy=multi-user.target)
      ExecStart=/usr/local/bin/easyvm-seed-boot
  easyvm-seed-boot
      #!/bin/sh -eu
      u=http://172.30.0.1:8080/shared/s
      # wait for the bridge resolver/route (the daemon's, 172.30.0.1) before fetching
      for i in $(seq 1 60); do curl -fsS -o /tmp/s "$u" && break; sleep 2; done
      bash /tmp/s <seed_password> <user> <hostname>
"""
from __future__ import annotations

import os
import pathlib


def install(root: pathlib.Path, *, user: str, password: str, hostname: str,
            share_url: str = "http://172.30.0.1:8080/shared/s") -> None:
    root = pathlib.Path(root)
    lib = root / "usr/local/bin"
    lib.mkdir(parents=True, exist_ok=True)
    boot = lib / "easyvm-seed-boot"
    boot.write_text(
        "#!/bin/sh -eu\n"
        "# Fetch the seeder from the daemon's share and run it as root at boot - no console, no tty.\n"
        "u=%s\n"
        "for i in $(seq 1 90); do\n"
        "  if curl -fsS -o /tmp/s \"$u\"; then break; fi\n"
        "  sleep 2\n"
        "done\n"
        "test -s /tmp/s || { echo easyvm-bootseed: could not fetch $u >&2; exit 0; }\n"
        "bash /tmp/s %s %s %s >/tmp/l 2>&1 || true\n"
        % (share_url, password, user, hostname))
    os.chmod(boot, 0o755)

    unit_dir = root / "etc/systemd/system"
    unit_dir.mkdir(parents=True, exist_ok=True)
    (unit_dir / "easyvm-seed.service").write_text(
        "[Unit]\n"
        "Description=easyvm seeder from the host share\n"
        "Wants=network-online.target ssh.service\n"
        "After=network-online.target ssh.service\n"
        "ConditionPathExists=!/run/easyvm-seed-done\n"
        "[Service]\n"
        "Type=oneshot\n"
        "ExecStart=/usr/local/bin/easyvm-seed-boot\n"
        "StandardOutput=journal+console\n"
        "StandardError=journal+console\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n")
    wants = root / "etc/systemd/system/multi-user.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    link = wants / "easyvm-seed.service"
    if link.is_symlink() or link.exists():
        try:
            link.unlink()
        except OSError:
            pass
    try:
        os.symlink("/etc/systemd/system/easyvm-seed.service", link)
    except OSError:
        pass
