#!/usr/bin/env bash
# Show every leg's conclusion on a commit, one line each, plus a summary count.
# usage: tools/leg-status.sh <sha7>
set -u
sha="${1:?usage: tools/leg-status.sh <sha7>}"
gh api "repos/easydev-org/easyvm-linux/commits/$sha/check-runs?per_page=100" \
  -q '.check_runs[]|select(.name|endswith("-install-live"))|"\(.conclusion//.status)\t\(.name)"' 2>/dev/null \
  | sed 's/-install-live//; s/linux-//' | sort -k2
