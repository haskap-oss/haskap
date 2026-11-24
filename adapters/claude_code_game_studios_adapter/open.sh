#!/usr/bin/env bash
# adapters/claude_code_game_studios_adapter/open.sh
# Purpose: Opens the game studio in the working copy a run's host works in: the template's own
#   .claude/ folder (its skills' files, scripts, genre sheets, templates and rules, without its
#   settings.json and status line) beside the project's files, ignored by git so none of it is in
#   the run's change, and the project's own project.yaml when there is none. Nothing of the
#   project's is replaced.
# Used by: the host agent, as its brief says (pack.workdir puts this file in the run's copy of the
#   pinned source); tests/entries/test_game_studios_pack.py.
#
#   bash <the run's copy>/haskap-open.sh            # in the working copy
#   bash <the run's copy>/haskap-open.sh --studio   # its engine references and registries too

set -eu
STUDIO=$(cd "$(dirname "$0")" && pwd)
MODE=${1:-}

# Copies file $1 of the template to $2 in the working copy when there is none.
keep() {
  [ -e "$2" ] && return 0
  mkdir -p "$(dirname "$2")"
  cp "$STUDIO/$1" "$2"
}

if [ -L .claude ]; then
  echo "open: .claude is a link here; the studio was not opened" >&2
  exit 1
fi
mkdir -p .claude
for part in "$STUDIO"/.claude/*; do
  name=$(basename "$part")
  case "$name" in settings.json|statusline.sh) continue ;; esac
  if [ -d "$part" ]; then
    mkdir -p ".claude/$name"
    (cd "$part" && find . -type f) | while IFS= read -r f; do
      keep ".claude/$name/$f" ".claude/$name/$f"
    done
  else
    keep ".claude/$name" ".claude/$name"
  fi
done
# The browser its checks use (PAGE_SHOT_BROWSER, set for the run): the pinned headless shell on
# the PATH, without a sandbox of its own, which the run's sandbox does not allow inside it.
printf '#!/bin/sh\nexec chrome-headless-shell --no-sandbox "$@"\n' > .claude/haskap-browser
chmod 755 .claude/haskap-browser
[ -e .claude/.gitignore ] || printf '*\n' > .claude/.gitignore
keep project.yaml project.yaml
if [ "$MODE" = "--studio" ]; then
  if [ ! -e docs/engine-reference ]; then
    (cd "$STUDIO" && find docs/engine-reference -type f) | while IFS= read -r f; do keep "$f" "$f"; done
    printf '*\n' > docs/engine-reference/.gitignore
  fi
  keep design/registry/entities.yaml design/registry/entities.yaml
  keep docs/registry/architecture.yaml docs/registry/architecture.yaml
  keep docs/architecture/tr-registry.yaml docs/architecture/tr-registry.yaml
fi
echo "open: the game studio is in .claude/ (git ignores it); its settings are in project.yaml"
