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
