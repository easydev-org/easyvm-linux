# STATUS OF THE TWELVE INSTALL LEGS (updated as each is proved in CI)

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
| manjaro | the wizard opens FLOATING; it was waited for by the MAXIMISED picture, so 0.6799 forever. Shape test restored, picture compared only after `meta_l+pgup` | `1240219` |
| pearos | (1) a black frame was 0.0076 from `page-language.png`; (2) the card rect is blank on Calamares pages, so welcome/partitions were 0.0000 apart; (3) the arrow was clicked at pixel value 8 | `36d1efa` |
| ubuntu | also needed its twelve-page loop to `await` its waits (they were not running at all) | `269a931` |
| zorin | long install; reached step 9 (`installing`) and is being waited out | `269a931` |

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
