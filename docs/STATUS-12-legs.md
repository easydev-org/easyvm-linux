# STATUS OF THE TWELVE INSTALL LEGS (updated as each is proved in CI)

## AS OF 9179539 / 3bfdb1d / 054d67c

Eleven were `completed/success` on 9179539 or the commit that fixed them; endeavour was
in its install phase on 054d67c when this was written. See the table below for each
leg's own run conclusion.

EVERY CLAIM BELOW IS A RUN'S OWN CHECK CONCLUSION OR A FRAME FROM ITS ARTIFACT - not a pod run.

## GREEN, ON A COMMIT THAT STILL CONTAINS THE FIX

| leg | run conclusion | the fix that made it green | evidence |
|---|---|---|---|
| kubuntu | success | lib refactor kept its behaviour | `commits/269a931` |
| anduinos | success | `_next_is_lit`, alt+tab instead of a click | `commits/269a931` |
| mx | success | its three-page loop now `await`s `wait_for_page` | `commits/269a931` |
| nixos | success | finish check called two deleted names; summary compared over its keyboard section | `commits/269a931` |
| popos | success | 60s card probe, current frame checked before any retry | `commits/269a931` |
| mint | success | `INSTALLATION COMPLETE (0.0000)` | `commits/269a931` |
| cachyos | success | **`move` instead of 40 clicks** - the clicks had opened Firefox | `commits/269a931` and `b3bf915` |
| ubuntu | success | timezone compared over its title row (the map IS the zone) | `commits/df029b5` |

## FIXED AND IN FLIGHT (a run is on the commit, result not yet read)

| leg | the fault, with its measurement | commit |
|---|---|---|
| manjaro | the wizard opens FLOATING; Shape test restored, picture compared only after `meta_l+pgup` | `9179539` **success** |
| pearos | (1) blank frames never compared; (2) card vs Calamares rectangles; (3) the arrow was clicked at pixel value 8; (4) the dock's tooltip was in the compared strip | `3bfdb1d` **success** |
| ubuntu | its twelve-page loop did not `await` its waits; timezone compared over its title row | `9179539` **success** |
| zorin | the installer fetches language packs for HOURS on a runner that has network; its own `Skip` is pressed, bounded | `9179539` **success** |

## THE CLASSES OF FAULT FOUND, AND THE TESTS THAT NOW GUARD THEM

These are in `tests/test_walk_translation.py` and each one names the run that cost it:

- `test_no_leg_uses_a_name_it_never_binds` - a refactor that deletes a definition and leaves the
  call site. Caught `complete_score`/`COMPLETE_RECT` (nixos, run 46487374454) and `np` (popos,
  run 46487361250) before a runner spends an ISO pull.
- `test_every_wait_for_page_is_awaited` - a coroutine that is never awaited RETURNS AT ONCE, so
  the wait does not happen. Caught ubuntu (run 46487361263), mx, endeavour.
- `lib/walk.py: _blank` - a frame that has drawn nothing is never compared to a page. Caught
  pearos, whose dark cards made black a 0.0076 "match".

## THE ONE INSTRUCTION STILL OUTSTANDING

When all twelve are green, re-cut every reference picture from that leg's own CI recording.
Recorded with its reasoning in `docs/AFTER-ALL-GREEN-recut-references-from-ci.md`. Several of the
rectangles above (nixos' SUMMARY_RECT/LOCATION_RECT, manjaro's page rects, pearos' two rects,
ubuntu's TIMEZONE_RECT) exist BECAUSE the pictures were cut on a pod and carry that pod's locale,
timezone or geometry; they can be deleted once the pictures are the runner's.

## THE LAST TWO FIXES, AND WHAT EACH WAS MEASURED ON

    endeavour   run 46501661106   keyboard 0.0107, and the frame IS the keyboard page: the LEFT
                                  LIST SCROLLS TO THE SELECTION, so the picture (list at its top)
                                  and the runner (list scrolled to `English (US)`) differ in which
                                  rows are visible. Compared over the key drawing instead:
                                  0.0107 -> 0.0000 on that exact frame.

    pearos      run 46496562686   welcome 0.0341 with the page itself correct; 40,000 of its
                                  57,569 differing pixels were BELOW y=990 - THE DOCK. The
                                  pointer had been parked on it (tooltip) and the icons highlight.
                                  The Calamares rectangle now stops at y=960:
                                  0.0341 -> 0.0037 on that exact frame.

    zorin       run 46490255177   `Downloading language packs (203:48 remaining)` for 47 minutes,
                                  while the GREEN run of the same code said `Copying installation
                                  logs...` and took seconds. The installer's own `Skip` is pressed
                                  at most twice.
