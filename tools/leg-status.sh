#!/usr/bin/env bash
# Per-round status for the twelve legs, with an explicit summary that CANNOT count an
# unfinished leg as a pass.
#
# usage: tools/leg-status.sh <sha7>
#
# A round is "complete" only when every one of the twelve has a conclusion. Until then it prints
# the pending legs by name, so "10 success, 1 failure, 1 still running" can never be read or
# reported as "11 pass".
set -u
sha="${1:?usage: tools/leg-status.sh <sha7>}"
raw=$(gh api "repos/easydev-org/easyvm-linux/commits/$sha/check-runs?per_page=100" \
  -q '.check_runs[]|select(.name|endswith("-install-live"))|"\(.conclusion//.status)\t\(.name)"' 2>/dev/null)

if [ -z "$raw" ]; then
  echo "$sha: no install-live checks yet"
  exit 0
fi

printf '%s\n' "$raw" | sed 's/-install-live//; s/linux-//' | sort -k2

succ=$(printf '%s\n' "$raw" | grep -c '^success' || true)
fail=$(printf '%s\n' "$raw" | grep -c '^failure' || true)
run=$(printf '%s\n' "$raw" | grep -cE '^(in_progress|queued|pending|waiting)' || true)
total=$(printf '%s\n' "$raw" | grep -c . || true)

echo "----"
echo "$sha: $succ success, $fail failure, $run not finished (of 12)"
missing=$((12 - total))
if [ "$total" -eq 12 ] && [ "$run" -eq 0 ]; then
  if [ "$fail" -eq 0 ]; then echo "ROUND COMPLETE: 12/12 PASS"; else echo "ROUND COMPLETE: $fail FAILED"; fi
else
  echo "ROUND NOT FINISHED - still running: $(printf '%s\n' "$raw" | awk -F'\t' '$1 ~ /in_progress|queued|pending/{sub(/-install-live/,"",$2); sub(/linux-/,"",$2); printf "%s ", $2}')"
  [ "$missing" -gt 0 ] && echo "$missing leg(s) have NO check yet (not dispatched or not started)"
fi
