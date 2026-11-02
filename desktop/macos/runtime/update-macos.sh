#!/bin/bash
# Explicit user-confirmed update; never invoked as part of normal startup.
set -euo pipefail
[ "${1:-}" = --confirmed-no-active-runs ] || {
  printf '%s\n' 'Finish active runs, then use the app’s Rebuild Backend action and confirm.' >&2
  exit 2
}
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
printf '%s\n' 'Stopping the existing backend; its data is preserved.'
bash "$ROOT/setup-macos.sh" stop --no-browser
printf '%s\n' 'Building this app’s bundled backend and UI.'
bash "$ROOT/setup-macos.sh" build --no-browser
if [ "${2:-}" = --required-only ]; then
  exec bash "$ROOT/setup-macos.sh" run --no-browser --required-only
fi
exec bash "$ROOT/setup-macos.sh" run --no-browser
