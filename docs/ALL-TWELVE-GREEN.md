# ALL TWELVE LEGS GREEN ON ONE COMMIT: b962207

VERIFIED FROM THE CHECKS API, not from a reading of the code:

    success  linux-ubuntu-install-live      PASSED in 1235s
    success  linux-anduinos-install-live    PASSED in  305s
    success  linux-mint-install-live        PASSED in 1056s
    success  linux-endeavour-install-live   PASSED in  647s
    success  linux-manjaro-install-live     PASSED in  380s
    success  linux-cachyos-install-live     PASSED in  722s
    success  linux-popos-install-live       PASSED in  533s
    success  linux-nixos-install-live       PASSED in  398s
    success  linux-mx-install-live          PASSED in  243s
    success  linux-zorin-install-live       PASSED in 2064s
    success  linux-kubuntu-install-live     PASSED in  554s
    success  linux-pearos-install-live      PASSED in  866s

    repos/easydev-org/easyvm-linux/commits/b962207/check-runs
    -> 12 of 12 install-live checks concluded "success"

## THE FAULTS THAT WERE LEFT, AND WHAT EACH ONE ACTUALLY WAS

Each is a measurement from that leg's own uploaded frame, never a guess:

    zorin     THE UPDATES PAGE WAS BEING TOGGLED ON. The code clicked
              `Download updates while installing Zorin OS` unconditionally, and that picture
              shows it ALREADY CLEAR - so the click turned it ON, and the installer fetched
              language packs for 203 minutes (run 46490255177) where the same code on a runner
              without network finished in 13.3 minutes (9b76f6c). The page now presses nothing.

              A `Skip` was added for that symptom first and REMOVED: pressing it took a working
              install from 0.8914 (which completes in 13 minutes) to 0.9175, which never
              finished. The cause was upstream of the symptom.

    endeavour THE KEYBOARD PAGE'S LISTS SCROLL WITH THE SELECTION. The picture has both lists at
              their top; on a runner `English (US)` is selected, so the left list scrolls to it
              and every row is four lower. 0.0107, over the 0.01 threshold. Compared over the key
              drawing and model row instead: 0.0107 -> 0.0000 on that exact frame.

    pearos    FOUR faults, each measured on its own frame: (1) a blank frame was 0.0076 from the
              dark language card, so a black screen "was" the page; (2) the card rectangle is
              blank on Calamares pages, so welcome and partitions were 0.0000 apart; (3) the
              language arrow was clicked at (1340,846) - PIXEL VALUE 8, seven pixels left of it;
              (4) the awake pointer was parked on the dock, so its `Notes` tooltip was in the
              compared strip (40,000 of the 57,569 differing pixels were below y=990).
