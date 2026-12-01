# THREE CONSECUTIVE PASSES, PER DISTRIBUTION

A round counts ONLY when all twelve have concluded, and all twelve are `success`.
An in-progress leg or a leg with no check is NOT a pass.

## CODE UNDER TEST (fixed for all three rounds)
    sd-linux   da1590e
    easyvm     56fac87   (acpi / adb / facts / snapshot over the socket; state/stop named)
    client     53886c4   (acpi(), adb(), facts(), snapshot(); contract tests; decode caches)
    images     daemon v0.0.5-rc @ 56fac87 ; client v0.0.5-raw @ 53886c4

## ROUND 1 - da1590e - 12/12 PASS
    ubuntu 1459s  anduinos 408s  mint 885s  endeavour 719s  manjaro 416s  cachyos 762s
    popos 699s    nixos 436s     mx 247s    zorin 1292s     kubuntu 708s  pearos 901s

## ROUND 2 - pending
## ROUND 3 - pending

## SMOKE: DO THE TWELVE PUBLISHED DISKS ACTUALLY BOOT?  - 12/12, EYEBALLED

`success` only means the job finished. Each leg's `last-frame.png` was downloaded and LOOKED AT:

    anduinos   AnduOS desktop, "Welcome Home / Start Setup", taskbar, clock
    cachyos    CachyOS wallpaper lock screen, clock 1:29 AM
    endeavour  EndeavourOS Titan, big clock, "Desktop Session: Plasma (Wayland)"
    kubuntu    KDE Welcome Center + Konqi mascot + full taskbar
    manjaro    "Welcome to Manjaro!" Hello window + taskbar
    mint       Mint greeter, "VM User", top bar reads `vmuser-desktop`
    mx         MX Welcome 25.3 "Infinity" + XFCE panel + CPU/mem meters
    nixos      NixOS snowflake + "VM User" login
    pearos     pearOS "hello" first-run screen
    popos      Pop!_OS lock screen, "VM User", password box
    ubuntu     GNOME login, "VM User", Ubuntu logo
    zorin      "Welcome to Zorin OS 18.1" + Software Updater + taskbar

EVERY ONE is a userspace boot, and each shows the account the install created (`VM User` /
`vmuser-desktop`). zorin's first-run wizard only appears on a fresh, successful install.

### the three bugs this found, none of which the install leg could see

    1  client easyvm/oci.py did not unpack a `+zstd` artifact: 4.9 GiB of zstd BYTES were written
       to `disk.raw`, and the firmware answered `BdsDxe: failed to load ... Not Found`. Fixed:
       `+zstd` on artifactType/layer/`.zst` title -> `zstd -d --sparse`.
    2  smoke.py opened `disk.qcow2` with `format=qcow2`; the published file is `disk.raw`.
    3  smoke.py never captured anything - the artifact was a 393-byte empty zip. It now takes ONE
       screenshot after the 180 s and writes `last-frame.png`; no mp4, because a smoke's verdict is
       the console's `BdsDxe: starting` and the picture is the single last frame.
