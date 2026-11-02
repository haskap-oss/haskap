#!/bin/bash
# Invoked only after native-app confirmation. Preserve disks and data.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin}"
export LIMA_HOME="${LIMA_HOME:-$HOME/Library/Application Support/Haskap/lima}"
STATUS="$(limactl list --format '{{.Name}}|{{.Status}}')"
RUNNING=0
while IFS='|' read -r name state; do
  [ "$name" != haskap ] || [ "$state" != Running ] || RUNNING=1
done <<<"$STATUS"
if [ "$RUNNING" = 0 ]; then
  printf '%s\n' 'Haskap VM is already stopped. Data was preserved.'
  exit 0
fi
bash "$ROOT/setup-macos.sh" stop --no-browser
limactl stop --tty=false haskap
printf '%s\n' 'Haskap backend and VM stopped. Memory released; data preserved.'
