#!/bin/sh
# Remove the Haskap native worker identity helper exactly as journaled (needs administrator rights).
#   sudo desktop/native-macos/worker-helper/uninstall.sh                       remove
#   sudo desktop/native-macos/worker-helper/uninstall.sh --remove-worker-data  also delete leftover run data
#   desktop/native-macos/worker-helper/uninstall.sh --dry-run                  show the plan only
set -eu
here=$(cd "$(dirname "$0")" && pwd -P)
exec /usr/bin/python3 -I "$here/install.py" uninstall "$@"
