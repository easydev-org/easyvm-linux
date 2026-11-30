# AFTER ALL TWELVE LEGS ARE GREEN: RE-CUT EVERY REFERENCE PICTURE FROM THE CI RECORDING

= WHAT THE USER ASKED FOR, 2026-11-30 ==================================================

    "在 ci 中完成所有发行版全 green 之后，将所有 leg 的参考图替换成 ci 中 mp4 截取出来的图，
     代替本机的"

AFTER all twelve legs pass in CI, every `page-*.png` in every leg is to be replaced with a frame
taken from THAT LEG'S OWN CI RECORDING (`linux-<distro>-install-video`, an mp4 the daemon writes
at 1280x800), NOT with pictures cut on the pod.

= WHY THIS IS THE REAL FIX, AND NOT A TIDY-UP =========================================

Every geometry fault this session traced back to the same thing: THE PICTURES WERE CUT ON A POD
AND THE LEGS RUN ON A RUNNER, AND THE TWO ARE NOT THE SAME MACHINE.

MEASURED, each of these from a run's own uploaded frames:

    nixos     the window's title bar is at y 296 on a runner and y 280 in the pictures, and the
              window is 34 pixels SHORTER there. A fixed rectangle then compares 16 rows of
              desktop against 16 rows of window.

    nixos     `page-location.png` carries `The numbers and dates locale will be set to
              日本語（日本）.` - the picture is JAPANESE, and no runner offers that.

    manjaro   `page-location.png` shows `Region: America  Zone: New York`; a runner picks the
              zone FROM ITS OWN IP, so the map and both selects differ every time.

    zorin     `page-complete.png` is a dialog over a wallpaper whose CLOUDS AND CLOCK move.

    cachyos   `page-complete.png` is 98.8% pure black over the comparison band, so a progress bar
              and `All done.` are a fraction of a percent apart.

    manjaro   `page-booted.png` is the Hello WELCOME WINDOW, which is not what a finished install
              looks like - the finish is `All done.`.

    pearos    `page-complete.png` did not exist at all, and the leg compared against a desktop
              with the Hello window open.

EVERY ONE of those was worked around with a rectangle, an offset or a constant. Cut from the CI
recording instead, each picture is of the geometry the leg actually runs at, and those
workarounds can be deleted rather than maintained.

= HOW TO DO IT, WHEN IT IS TIME =======================================================

1  A leg's recording is the artifact `linux-<distro>-install-video`, which contains the mp4 plus
   any frames the run saved. DOWNLOAD IT THROUGH THE PROXY:

       export https_proxy=http://mihomo.develop.svc.cluster.local:7890

   WITHOUT THAT THE ZIP TRUNCATES AT ~1.4 MB OFTEN 3-5 MB AND CANNOT BE OPENED. Every round that
   reasoned about a picture it had not actually opened was a round wasted.

2  THE MP4 IS 1280x800 AND THE COMPARISONS ARE AT 1920x1080. `wait_for_page` compares at 1920.

   *** SO THE MP4 CANNOT BE THE SOURCE UNLESS THE DAEMON'S RECORDING SIZE IS CHANGED FIRST, OR
   THE FRAMES ARE TAKEN FROM `page-<name>-best.png`, WHICH THE WAIT WRITES AT 1920. ***

   THIS IS THE ONE THING TO SETTLE BEFORE STARTING. `page-<name>-best.png` is the frame with the
   LOWEST score the wait ever saw - for a page that was reached it is that page, at the size the
   comparison uses, from the run that reached it. For a page that was never reached there is no
   best frame, and the mp4 is the only source.

3  THE FRAME MUST BE THE PAGE'S FIRST APPEARANCE, BEFORE ANY CLICK ON IT. That is the rule the
   pictures already follow and the reason `page-disk.png` had to be replaced on cachyos (its
   round was captured AFTER the `Erase disk` radio was clicked, so it showed a selected radio
   the wait could never see).

4  AFTER REPLACING, RE-DERIVE THE RECTANGLES THAT EXISTED ONLY BECAUSE THE OLD PICTURE WAS WRONG.
   Candidates to remove or re-measure, in the order they were added:

       nixos     WINDOW_OFFSET = 16          (the pictures should now agree with the runner)
       nixos     LOCATION_RECT               (the Japanese line should be gone)
       manjaro   PAGE_RECTS["location"]      (the zone should be the runner's own)
       cachyos   PAGE_RECTS / COMPLETE_RECT  (the black-band problem)
       popos     SHIFT = 2                   (the list-row drift)
       anduinos  COMPLETE_RECT               (the mostly-blank-page problem)
       zorin     COMPLETE_RECT               (the moving wallpaper)

   A RECTANGLE THAT IS NO LONGER NEEDED IS NOT HARMLESS: it hides a fault in the picture, and the
   next picture change will be measured against it.

5  THEN RE-RUN ALL TWELVE AND CONFIRM THEY ARE STILL GREEN. Replacing a reference changes what
   "this page" means; a green run before the swap proves nothing about the run after it.

= THE TEST THAT SHOULD GUARD ALL OF THIS ==============================================

`tests/test_walk_translation.py` already checks that every reference png exists beside its
script. It does not check that a picture came from a runner. Adding that needs a marker per
picture - a small JSON beside each leg recording where each frame came from (leg, run id, and
whether it was `best` or an mp4 frame). That is the difference between a picture that is right
and a picture that happens to match today.
