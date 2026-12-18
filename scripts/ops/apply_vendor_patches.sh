#!/usr/bin/env bash
# Apply the local patches we carry on top of vendored submodules.
#
#   scripts/ops/apply_vendor_patches.sh          # apply (idempotent)
#   scripts/ops/apply_vendor_patches.sh --check  # report only
#
# Patches live in vendor/patches/<submodule>-<topic>.patch and are plain
# `diff -u` output with a/<path> b/<path> labels relative to the submodule
# root. Each entry below names the submodule directory and its patch file.
# The submodule working tree stays "modified" after applying (the parent
# repo tracks the patch file, not the modified submodule content).
set -euo pipefail
WS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CHECK=0; [ "${1:-}" = "--check" ] && CHECK=1
rc=0
apply_one() {  # $1=submodule dir (relative to WS)  $2=patch (relative to WS)
  local sub="$WS/$1" patch="$WS/$2"
  if git -C "$sub" apply --reverse --check -p1 "$patch" >/dev/null 2>&1; then
    echo "[ok]      $1: $2 already applied"; return 0
  fi
  if ! git -C "$sub" apply --check -p1 "$patch" >/dev/null 2>&1; then
    echo "[FAIL]    $1: $2 does not apply cleanly (submodule at $(git -C "$sub" rev-parse --short HEAD))"; rc=1; return 0
  fi
  if [ "$CHECK" = 1 ]; then echo "[missing] $1: $2 not applied (run without --check)"; rc=1; return 0; fi
  git -C "$sub" apply -p1 "$patch" && echo "[applied] $1: $2"
}
# No vendored patches are currently applied. (The swe-pruner integration is not
# supported in this release, so its patch and submodule are not included.)
exit $rc
