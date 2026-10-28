#!/usr/bin/env bash
# scripts/scratch_repo.sh
# Purpose: Compatibility entry point for the optional developer smoke repository tool.
# Used by: Developer commands and source-checkout tests.
set -euo pipefail
DEVELOPER_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$DEVELOPER_ROOT/dev/tools/scratch_repo.sh" "$@"
