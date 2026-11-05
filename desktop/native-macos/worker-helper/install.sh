#!/bin/sh
# Install or update the Haskap native worker identity helper (needs administrator rights).
#   sudo desktop/native-macos/worker-helper/install.sh            install / update
#   desktop/native-macos/worker-helper/install.sh --dry-run       show the plan only
# Runs the stdlib installer on the root-owned system Python; see install.py.
set -eu
here=$(cd "$(dirname "$0")" && pwd -P)
exec /usr/bin/python3 -I "$here/install.py" install "$@"
