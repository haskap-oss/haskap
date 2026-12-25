#!/bin/bash
# desktop/macos/build_dmg.sh
# Purpose: Builds the Mac app's .dmg (and .zip) from a source checkout in one command, first setting
#   up what the build needs where it is missing: the Mac counterpart of `make deb` and `make exe`.
# Used by: `make dmg` (Makefile), the Mac job of .github/workflows/desktop-build.yml, and
#   tests/platform/macos/test_build_dmg.py.
#
#   build_dmg.sh                the .dmg and .zip for this Mac's processor (Apple silicon or Intel)
#   build_dmg.sh --no-install   say what the build lacks and stop, installing nothing
#
# What the build needs, and what this script does when one is missing (only then):
#   * The checkout's .venv with the logo renderer (resvg-py and Pillow, each checked against its
#     hash in requirements.lock): the build draws the app's icons with it, and stages the app's own
#     Python with it (Apple's python3 is too old). Made with the uv that config/toolchains.yaml pins
#     for this Mac, checked against its sha256, and that uv's own Python 3.12: never Homebrew's.
#     ./setup.sh, which makes .venv on Linux, does not run on a Mac.
#   * desktop/electron/node_modules: npm ci, the build's pinned packages.
#   * Node 22.18 or later (nodejs.org), Rust's cargo (rustup.rs) and Apple's Command Line Tools
#     (Rust links with them): not installed here; it says so and stops.
# Only the build needs these: the installed app needs none of them. The .dmg is written to
# desktop/electron/dist. Nothing is published, and nothing is signed with an Apple Developer ID.
# Written for the bash 3.2 and the awk that come with macOS.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ELECTRON="$ROOT/desktop/electron"
PY="$ROOT/.venv/bin/python"
PY_VERSION=3.12
NODE_NEEDED=22.18
INSTALL=1
WORK=""

# Prints its arguments as a line.
say() { printf '%s\n' "$*"; }

# Prints a message and stops with status 1.
fail() { printf '\n%s\n' "$*" >&2; exit 1; }

# Removes this script's temporary folder, however it ends.
cleanup() { [ -z "$WORK" ] || rm -rf "$WORK"; }
trap cleanup EXIT

# Prints key $2 of declaration $1 in config/toolchains.yaml for this Mac ($TAG): its own block's
# value, else the declaration's.
pin() {
	awk -v s="$1:" -v k="$2:" -v m="$TAG:" '
		/^[^ #]/ { here = ($1 == s); mine = 0 }
		here && /^  [^ #]/ { mine = ($1 == m) }
		here && mine && /^    [^ #]/ && $1 == k { v = $2; found = 1; exit }
		here && !mine && /^  [^ #]/ && $1 == k && !base { base = 1; v = $2 }
		END { if (found || base) { gsub(/"/, "", v); print v } }' "$ROOT/config/toolchains.yaml"
}

# Prints the lines of requirements.lock that pin the packages named, each with its hashes.
lock_lines() {
	local name
	for name in "$@"; do
		awk -v start="$name==" 'index($0, start) == 1 { p = 1 } p { print; n = 1 }
			p && !/\\$/ { exit } END { exit !n }' "$ROOT/requirements.lock" ||
			fail "requirements.lock pins no $name. Nothing was built."
	done
}

# Returns: 0 when .venv has a Python the build can use with the logo renderer in it.
venv_ready() {
	[ -x "$PY" ] && "$PY" -I -c 'import sys, resvg_py, PIL; sys.exit(sys.version_info < (3, 10))' \
		>/dev/null 2>&1
}

# Makes .venv (or adds the logo renderer to the one there), with the pinned uv.
make_venv() {
	local url sha uv
	url="$(pin uv url)" sha="$(pin uv sha256)"
	uv="$WORK/uv/$(pin uv binary)"
	[ -n "$url" ] && [ -n "$sha" ] || fail "config/toolchains.yaml pins no uv for $TAG. Nothing was built."
	curl -fsSL --proto '=https' --retry 3 -o "$WORK/uv.tar.gz" "$url" ||
		fail "Downloading uv did not finish (above). Run this again."
	printf '%s  %s\n' "$sha" "$WORK/uv.tar.gz" | shasum -a 256 -c - >/dev/null 2>&1 ||
		fail "The uv that was downloaded is not the one config/toolchains.yaml pins. Nothing was installed."
	mkdir -p "$WORK/uv"
	tar -xzf "$WORK/uv.tar.gz" -C "$WORK/uv"
	if [ ! -x "$PY" ]; then
		"$uv" venv --quiet --python "$PY_VERSION" --python-preference only-managed "$ROOT/.venv" ||
			fail "Making .venv failed (above). Run this again."
	fi
	lock_lines resvg-py pillow >"$WORK/brand.txt"
	"$uv" pip install --quiet --python "$PY" --require-hashes --only-binary :all: -r "$WORK/brand.txt" ||
		fail "Installing resvg-py and Pillow failed (above). Run this again."
	venv_ready || fail "The logo renderer does not start in $ROOT/.venv. Remove that folder if it is not yours to keep, then run this again."
}

case "${1:-}" in
"") ;;
--no-install) INSTALL=0 ;;
*) fail "Usage: desktop/macos/build_dmg.sh [--no-install]" ;;
esac

[ "$(uname -s)" = Darwin ] ||
	fail "make dmg builds the Mac app on a Mac (electron-builder builds each system's package on that system)."
case "$(uname -m)" in
arm64) TAG=darwin-arm64 ;;
x86_64) TAG=darwin-x64 ;;
*) fail "Haskap has no Mac app for this processor ($(uname -m))." ;;
esac
say "Building the Haskap app for this Mac ($TAG)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/haskap-dmg.XXXXXX")"

# What only the person can install, all said at once and before anything is downloaded.
[ ! -x "$HOME/.cargo/bin/cargo" ] || PATH="$PATH:$HOME/.cargo/bin"
yours=""
have="$(node --version 2>/dev/null | sed 's/^v//' || true)"
if [ -z "$have" ]; then
	yours="$yours  - Node $NODE_NEEDED or later: https://nodejs.org"$'\n'
elif ! printf '%s\n' "$have" | awk -F. -v need="$NODE_NEEDED" '
	{ split(need, n, "."); exit !($1 > n[1] || ($1 == n[1] && $2 >= n[2])) }'; then
	yours="$yours  - Node $NODE_NEEDED or later (this Mac has $have): https://nodejs.org"$'\n'
fi
command -v cargo >/dev/null 2>&1 || yours="$yours  - Rust's cargo: https://rustup.rs"$'\n'
xcode-select -p >/dev/null 2>&1 || yours="$yours  - Apple's Command Line Tools: xcode-select --install"$'\n'

# What this script installs itself.
need_venv="" need_npm="" ours=""
venv_ready || { need_venv=1; ours="$ours  - Python $PY_VERSION with the logo renderer, in .venv"$'\n'; }
[ -d "$ELECTRON/node_modules" ] || { need_npm=1; ours="$ours  - The build's npm packages (npm ci)"$'\n'; }
if [ -n "$yours" ] || { [ "$INSTALL" = 0 ] && [ -n "$ours" ]; }; then
	[ -z "$ours" ] || ours="The build needs these too, which this script installs itself:"$'\n'"$ours"
	[ -z "$yours" ] || yours="Install these first, then run this again:"$'\n'"$yours"
	fail "$yours${ours}Nothing was built."
fi
if [ -n "$need_venv" ]; then
	say "Making .venv: Python $PY_VERSION with the logo renderer"
	make_venv
fi
if [ -n "$need_npm" ]; then
	say "Installing the build's npm packages"
	(cd "$ELECTRON" && npm ci) || fail "npm ci failed (above). Run this again."
fi

# The build itself, with .venv's Python first: build.cjs runs `python3` to stage the app's own
# Python, and Apple's is older than it needs.
(cd "$ELECTRON" && PATH="$ROOT/.venv/bin:$PATH" \
	CSC_IDENTITY_AUTO_DISCOVERY="${CSC_IDENTITY_AUTO_DISCOVERY:-false}" node build.cjs macos) ||
	fail "The build failed (above)."

# (The newest .dmg: an earlier version's may still be there.)
dmg=""
for f in "$ELECTRON"/dist/*.dmg; do
	[ -f "$f" ] || continue
	if [ -z "$dmg" ] || [ "$f" -nt "$dmg" ]; then dmg="$f"; fi
done
[ -n "$dmg" ] || fail "The build finished but wrote no .dmg to desktop/electron/dist."
say ""
say "Built $dmg"
say "Install it with:  open \"$dmg\"  and drag Haskap OSS to Applications."
say "It has no Apple Developer ID, so macOS may refuse it the first time: System Settings, Privacy & Security, Open Anyway."
