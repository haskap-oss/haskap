#!/usr/bin/env bash
# setup.sh
# Purpose: Installs Haskap and what it uses on this computer, then starts it and opens it in the browser.
# Used by: the person installing Haskap (./setup.sh) and the Makefile's setup target.
# Haskap: install it on this computer, start it, and open it in the
# browser: on the first run, its setup page makes you the owner (your Gmail
# address, a Haskap password and a Gmail app password, then a code emailed to
# you); once you are, it opens the sign-in page. Safe to run again: what is
# done is found done and left alone, and an interrupted run continues where
# it stopped.
#
#   ./setup.sh                 install what is missing, start Haskap, open it in the browser
#   ./setup.sh status          what is installed and set up, and whether Haskap runs
#   ./setup.sh stop            stop the Haskap this script started (runs keep going)
#   ./setup.sh install entry:<id>   install one catalog entry (entries:all: every one)
#   ./setup.sh --required-only  what Haskap cannot start without: no catalog entry
#   ./setup.sh --size medium    install one size: light, medium or full (what the desktop app asks)
#   ./setup.sh check --json    only the checks of this computer, as JSON; installs nothing
#   ./setup.sh link            a new setup link (the owner's setup) for the running Haskap
#   ./setup.sh recover-owner   a link that sets a new password for the owner
#   ./setup.sh --help          every option
#
# This script installs what is missing on this computer (system packages
# with apt and sudo, on Debian and Ubuntu), makes Haskap's own Python environment
# (.venv, with a pinned uv it downloads and checks), then hands over to
# `harness setup`, which installs the runtimes, Google Chrome, the document
# readers and, where this computer's git is too old, Haskap's own git, and
# starts Haskap (harness/setup_cli.py). sudo is used for system packages and for
# Incus's one-time setup (initialising it, the incus group) only.
set -euo pipefail
umask 022

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PY_VERSION=3.12
# Landlock ABI the sandbox needs (MIN_CONFINEMENT in harness/record/events.py).
MIN_LANDLOCK=6

# Prints its arguments as one line.
say() { printf '%s\n' "$*"; }
# Prints its arguments to stderr after a blank line and exits with status 1.
fail() {
	release_setup_lock
	printf '\n%s\n' "$*" >&2
	exit 1
}
# Takes back what taking the setup lock (take_setup_lock) made, when setup stops: the lock
# folder it took (the stand-in for flock), and the state folders this run made for the lock
# while nothing else is in them, so a run that stops before it installs anything leaves
# nothing behind. rm -d removes only an empty folder: what a run saved there stays.
release_setup_lock() {
	[ -z "${SETUP_LOCK_MINE:-}" ] || rm -rf "$SETUP_LOCK_MINE"
	SETUP_LOCK_MINE=""
	[ -n "${STATE_MADE:-}" ] || return 0
	rm -f "$STATE_DIR/setup.lock"
	local p="$STATE_DIR"
	while rm -d "$p" 2>/dev/null && [ "$p" != "$STATE_MADE" ]; do p="$(dirname "$p")"; done
	STATE_MADE=""
}

# Prints the --help text.
usage() {
	cat <<'EOF'
Usage: ./setup.sh [COMMAND] [OPTIONS]

Installs Haskap and everything it uses on this computer, starts it in the
background and opens it in the browser. On the first run the page sets up
the owner, the only person who can sign in: your Gmail address, a Haskap
password and a Gmail app password (Google creates it so Haskap can send your
sign-in codes from that Gmail account); a code emailed to you finishes it.
Run again before that is done, it continues the unfinished setup. Afterwards
it opens the sign-in page.
System packages and Incus (which runs steps in instances of their own) are
installed with sudo, which asks for your password once. Run it again at any
time: finished steps are kept, and a part that is missing or damaged is
installed again.
Catalog entries (the open-source projects Haskap plans with): setup installs
the most popular ones (by their GitHub stars) and those Haskap's own agents
need, saying how many and their total size first; entries already installed
are kept. Install the others from the
Catalog's Install button, say yes when Haskap asks to install one a plan needs,
or run ./setup.sh install entry:<id>; ./setup.sh install entries:all installs
every one. --required-only installs no entry.

Commands:
  (none)             install what is missing, start Haskap, open it in the browser
  status [--json]    what is installed and set up, and whether Haskap is running
  check [--json]     only check this computer (Linux and its machine, the sandbox: Landlock
                     and bubblewrap, the system packages, Google Chrome, memory, free disk
                     space, Incus); installs nothing, never asks for sudo, works before
                     anything is installed
  stop               stop the Haskap this script started; runs keep going
  link               print a new setup link (the owner's setup) for the running Haskap
  recover-owner      print a link, for a browser on this computer, that sets a new
                     password for the owner after a code emailed to the owner
                     (it can also repair the mail settings)
  install NAME...    install one part again: node, codex, kimi-code, claude-code,
                     copilot, antigravity (the model clients), chrome, documents (the document
                     readers), tool-search (the search model for the catalog's
                     skills), voice (the speech engine for voice input), machine-map
                     (the map in Settings, Machines), ffmpeg,
                     git (Haskap's own git, built where this computer's is too old),
                     incus and ansible (for machines)
                     (claude-code --wait SECONDS: first wait for its running sessions)
                     entry:<id> (one catalog entry, exactly as pinned; harness entries list
                     names them), entries:popular (the ones setup installs),
                     entries:all (every catalog entry not installed yet)

Options (with no command):
  --port N           serve on port N (default: the one used before, else 8765)
  --no-browser       print the address; open no browser
  --no-start         install only; start nothing
  --required-only    install only what Haskap cannot start without (no catalog entry)
  --size SIZE        install exactly one size (what is installed already is kept):
                       light   the model clients (Codex, Claude Code, the Kimi Code CLI, the
                               GitHub Copilot CLI, Node), a few catalog entries hand-picked by
                               the Haskap team that need only a model connection, the entries
                               Haskap's own agents need, voice input with its lightest
                               speech model, and the map of your machines
                       medium  also the everyday catalog entries of every shelf, the document
                               readers and tool search
                       full    every catalog entry
                     (docs/install/sizes.md)
                     config/install_sizes.json says each one's size. Without --size, setup
                     installs every tool, the popular catalog entries and those Haskap's
                     own agents need.
  --experiments      also install the Experiments: Crews, voice calls in a group chat and
                     custom entries, still being shaped (docs/guides/experiments.md)
  --restart          restart a running Haskap for this checkout when it is idle
EOF
}

# ------------------------------------------------------------------ arguments

COMMAND=run
ARGS=()
if [ $# -gt 0 ]; then
	case "$1" in
	run | status | stop | link | recover-owner | install | check) COMMAND="$1"; shift ;;
	help | -h | --help) usage; exit 0 ;;
	esac
fi
for a in "$@"; do
	case "$a" in
	-h | --help) usage; exit 0 ;;
	*) ARGS+=("$a") ;;
	esac
done

# The options of the default command, checked before anything is installed.
# SIZE: the size --size asks for (empty: the default installation).
SIZE=""
if [ "$COMMAND" = run ]; then
	i=0
	while [ "$i" -lt "${#ARGS[@]}" ]; do
		case "${ARGS[$i]}" in
		--no-browser | --no-start | --required-only | --restart | --experiments) ;;
		--size | --size=*)
			n="${ARGS[$i]#--size}"
			n="${n#=}"
			if [ -z "$n" ]; then
				i=$((i + 1))
				n="${ARGS[$i]-}"
			fi
			case "$n" in
			light | medium | full) SIZE="$n" ;;
			*) fail "--size needs one of light, medium or full, for example: ./setup.sh --size medium" ;;
			esac
			;;
		--port | --port=*)
			n="${ARGS[$i]#--port}"
			n="${n#=}"
			if [ -z "$n" ]; then
				i=$((i + 1))
				n="${ARGS[$i]-}"
			fi
			case "$n" in
			'' | *[!0-9]*) fail "--port needs a port number, for example: ./setup.sh --port 8800" ;;
			esac
			if [ "${#n}" -gt 5 ] || [ "$((10#$n))" -lt 1 ] || [ "$((10#$n))" -gt 65535 ]; then
				fail "--port needs a port number from 1 to 65535, for example: ./setup.sh --port 8800"
			fi
			;;
		*) fail "Unknown option: ${ARGS[$i]}. ./setup.sh --help lists the options. Nothing was changed." ;;
		esac
		i=$((i + 1))
	done
	if [ -n "$SIZE" ]; then
		for a in "${ARGS[@]}"; do
			[ "$a" != --required-only ] ||
				fail "--size and --required-only cannot be used together: --required-only installs no catalog entry. Nothing was changed."
		done
	fi
fi
# check takes --json only.
if [ "$COMMAND" = check ]; then
	for a in "${ARGS[@]}"; do
		[ "$a" = --json ] || fail "Unknown option for check: $a. It takes --json only. Nothing was changed."
	done
fi

# INT and TERM handler: says how to continue and exits with status 130.
interrupted() {
	release_setup_lock
	say ""
	say "Interrupted. Run ./setup.sh again: it continues where it stopped."
	exit 130
}
trap interrupted INT TERM

PY="$ROOT/.venv/bin/python"

# True when .venv's Python exists and can import harness.cli.
installed() {
	# resvg_py: the logo renderer (harness.ui.brand), so a .venv without it installs again.
	[ -x "$PY" ] && "$PY" -I -c 'import harness.cli, resvg_py' >/dev/null 2>&1
}

# status, stop, link, recover-owner and install change nothing here before handing over.
if [ "$COMMAND" != run ] && [ "$COMMAND" != check ]; then
	installed || fail "Haskap is not installed in $ROOT yet. Run ./setup.sh first."
	exec "$PY" -m harness.cli setup "$COMMAND" "${ARGS[@]}"
fi

# ------------------------------------------------------------------ this computer

# The machines config/toolchains.yaml pins tools for (toolchains.PLATFORMS).
MACHINE="$(uname -m)"
# Behind the Linux desktop app (which sets HASKAP_LINUX_DESKTOP=1) setup never runs sudo: the
# app has no terminal to ask for a password. A missing system package stops setup saying what
# to run in a terminal, and Incus (optional) is left for later.
NO_SUDO=0
[ "${HASKAP_LINUX_DESKTOP:-}" != 1 ] || NO_SUDO=1

# Landlock: read the ABI from the kernel when a Python is at hand, else go by
# the kernel's version. Haskap checks the ABI itself again once installed.
# Prints the Landlock ABI number (0 when there is none).
landlock_abi() {
	if command -v python3 >/dev/null 2>&1; then
		python3 -I -c 'import ctypes
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long
print(max(0, libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0), ctypes.c_uint32(1))))' 2>/dev/null && return
	fi
	local k
	k="$(uname -r | cut -d- -f1)"
	if [ "$(printf '%s\n6.12\n' "$k" | sort -V | head -n1)" = 6.12 ]; then echo "$MIN_LANDLOCK"; else echo 0; fi
}

# Commands setup and Haskap need, and the Debian/Ubuntu package for each (the desktop
# package's Depends, desktop/electron/package.json, names the same packages).
NEED_CMDS=(git curl tar sha256sum ss bwrap gpgv)
NEED_PKGS=(git curl tar coreutils iproute2 bubblewrap gpgv)
# Sets missing_cmds and missing_pkgs: the commands this computer lacks and their packages.
find_missing() {
	local i
	missing_pkgs=()
	missing_cmds=()
	for i in "${!NEED_CMDS[@]}"; do
		if ! command -v "${NEED_CMDS[$i]}" >/dev/null 2>&1; then
			missing_cmds+=("${NEED_CMDS[$i]}")
			missing_pkgs+=("${NEED_PKGS[$i]}")
		fi
	done
	# The certificates curl and git check https downloads with (a minimal Debian or Ubuntu
	# image has none, and curl then fails as if offline).
	if [ -r /etc/debian_version ] && [ ! -s /etc/ssl/certs/ca-certificates.crt ]; then
		missing_cmds+=("the CA certificates")
		missing_pkgs+=(ca-certificates)
	fi
	# The pinned Node links libatomic, which a minimal Debian or Ubuntu lacks: without it
	# Node installs but cannot start, and every Node entry fails in npm ci.
	if [ -r /etc/debian_version ] && ! compgen -G "/usr/lib/*/libatomic.so.1" >/dev/null &&
		! compgen -G "/lib/*/libatomic.so.1" >/dev/null && [ ! -e /usr/lib/libatomic.so.1 ]; then
		missing_cmds+=("libatomic (for Node)")
		missing_pkgs+=(libatomic1)
	fi
}

# The AppArmor note for a bubblewrap that cannot make a sandbox: printed when this Ubuntu
# restricts unprivileged user namespaces, else nothing.
apparmor_note() {
	if [ -r /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] &&
		[ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)" = 1 ]; then
		printf '%s' "
This Ubuntu restricts unprivileged user namespaces through AppArmor. Ubuntu's
release notes describe two ways to allow them: an AppArmor profile for bwrap
(Ubuntu 25.04 and later ship one, bwrap-userns-restrict), or turning the
restriction off for the whole system:
  echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/60-apparmor-namespace.conf
  sudo sysctl --system
Choose what suits this computer; setup changes neither."
	fi
}

# One value from config/toolchains.yaml: pin SECTION KEY.
# A key in SECTION's block for this machine (aarch64:, as harness.runtime.toolchains.declared
# reads it) is taken before the section's own key of that name.
pin() {
	awk -v s="$1:" -v k="$2:" -v m="$MACHINE:" '
		/^[^ #]/ { here = ($1 == s); mine = 0 }
		here && /^  [^ #]/ { mine = ($1 == m) }
		here && mine && /^    [^ #]/ && $1 == k { v = $2; found = 1; exit }
		here && !mine && /^  [^ #]/ && $1 == k && !base { base = 1; v = $2 }
		END { if (found || base) { gsub(/"/, "", v); print v } }' config/toolchains.yaml
}

# >>> haskap-roots: where Haskap keeps its data, the same rule as
# harness.paths.data_dir() and harness.runtime.toolchains.install_root() (held
# together by tests/installation/test_setup_roots.py): <checkout>/haskap-data,
# or $HASKAP_HOME, or $HASKAP_DATA_HOME (each relative to this checkout); the
# isolation layout under $XDG_DATA_HOME only with HASKAP_LAYOUT=xdg.
# Prints $HASKAP_<X> for haskap_env X (empty when unset).
haskap_env() {
	local name="HASKAP_$1"
	printf '%s' "${!name-}"
}
# Prints its argument with a leading ~ expanded to $HOME.
expand_home() { case "$1" in "~") printf '%s' "$HOME" ;; "~/"*) printf '%s' "$HOME/${1#\~/}" ;; *) printf '%s' "$1" ;; esac; }
# Prints its argument without leading and trailing whitespace.
trim() { local v="$1"; v="${v#"${v%%[![:space:]]*}"}"; printf '%s' "${v%"${v##*[![:space:]]}"}"; }
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
layout="$(trim "${HASKAP_LAYOUT:-}" | tr '[:upper:]' '[:lower:]')"
if [ "$layout" = xdg ]; then
	HASKAP_ROOT_DIR="$DATA_HOME/haskap"
elif [ -n "$(trim "${HASKAP_HOME:-}")" ]; then
	HASKAP_ROOT_DIR="$(expand_home "$(trim "$HASKAP_HOME")")"
	case "$HASKAP_ROOT_DIR" in /*) ;; *) HASKAP_ROOT_DIR="$ROOT/$HASKAP_ROOT_DIR" ;; esac
	HASKAP_ROOT_DIR="$(realpath -m -s "$HASKAP_ROOT_DIR")"
else
	HASKAP_ROOT_DIR="$ROOT/haskap-data"
fi
DATA_ROOT="$(expand_home "$(trim "$(haskap_env DATA_HOME)")")"
if [ -n "$DATA_ROOT" ]; then
	case "$DATA_ROOT" in /*) ;; *) DATA_ROOT="$ROOT/$DATA_ROOT" ;; esac
	DATA_ROOT="$(realpath -m -s "$DATA_ROOT")"
fi
DATA_ROOT="${DATA_ROOT:-$HASKAP_ROOT_DIR}"
TOOLCHAINS="$(expand_home "$(trim "$(haskap_env TOOLCHAINS)")")"
TOOLCHAINS="${TOOLCHAINS:-$DATA_ROOT/toolchains}"
# <<< haskap-roots
# Haskap's state folder (harness.paths.state_dir()), where setup writes its progress for the
# desktop app (harness/setup_progress.py).
if [ "$layout" = xdg ]; then
	STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/haskap"
else
	STATE_DIR="$HASKAP_ROOT_DIR/state"
fi
# With --size: writes the progress file the desktop app reads (harness/setup_progress.py's
# format) for setup's own part, Haskap and its Python environment, before Python runs: $1 its
# state (active or done), its bytes so far the size of .venv. The other parts are written by
# `harness setup run --size`; the app takes each part's size from config/install_sizes.json.
write_progress() {
	[ -n "$SIZE" ] || return 0
	local file="$STATE_DIR/setup-progress.json" have=0 now
	printf -v now '%(%s)T' -1
	if [ -d .venv ] && command -v du >/dev/null 2>&1; then
		have="$(du -sb .venv 2>/dev/null | cut -f1)" || have=0
	fi
	mkdir -p -m 700 "$STATE_DIR" 2>/dev/null || return 0
	printf '{"format": 1, "size": "%s", "state": "installing", "started": %s, "updated": %s, "parts": [{"id": "haskap", "name": "Haskap and its Python environment", "state": "%s", "bytes": 0, "done_bytes": %s, "failed": 0}], "done_bytes": %s, "total_bytes": 0, "percent": 0}\n' \
		"$SIZE" "$now" "$now" "$1" "${have:-0}" "${have:-0}" >"$file.$$" 2>/dev/null &&
		mv -f "$file.$$" "$file" 2>/dev/null || rm -f "$file.$$" 2>/dev/null || true
}

# Prints the items of a list in config/toolchains.yaml (SECTION KEY: [a, b]), space-separated.
pins() {
	awk -v s="$1:" -v k="$2:" '
		/^[^ #]/ { here = ($1 == s) }
		here && $1 == k { sub(/^[^:]*:[ \t]*/, ""); sub(/#.*/, ""); gsub(/[][,"]/, " "); print; exit }' config/toolchains.yaml
}

# Haskap runs git MIN_GIT or later (MIN_VERSION in harness/runtime/host_git.py). Where this
# computer's git is older (Ubuntu 24.04: 2.43), `harness setup` builds Haskap's own git from its
# pinned, checked source (harness/runtime/own_git.py) unless it is built; the build needs the
# packages config/toolchains.yaml names (git: build_packages), installed here with apt.
MIN_GIT=2.45.1
GIT_VERSION="$(pin git version)"
GIT_HOME="$TOOLCHAINS/git-$GIT_VERSION"
# Prints the version of this computer's git (nothing when it has none).
git_have() { git --version 2>/dev/null | awk '{ print $3 }' || true; }
# True when Haskap's own git must be built here (this computer's is older than MIN_GIT, or
# missing, and Haskap's is not built yet).
git_build_needed() {
	local have
	have="$(git_have)"
	[ -n "$GIT_VERSION" ] &&
		[ "$(printf '%s\n%s\n' "$MIN_GIT" "${have:-0}" | sort -V | head -n1)" != "$MIN_GIT" ] &&
		! { [ -x "$GIT_HOME/bin/git" ] && [ "$(cat "$GIT_HOME/.haskap-sha256" 2>/dev/null)" = "$(pin git sha256)" ]; }
}
# Prints the packages building git needs that are not installed, space-separated.
git_build_missing() {
	local p
	for p in $(pins git build_packages); do
		dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'ok installed' || printf '%s ' "$p"
	done
}

# True when $1 is one of this setup's options.
has_arg() { local a; for a in "${ARGS[@]}"; do [ "$a" = "$1" ] && return 0; done; return 1; }
# True when this Debian or Ubuntu has Incus in its own archive (Debian 13+, Ubuntu 24.04+).
incus_packaged() {
	[ -r /etc/os-release ] || return 1
	local id major
	id="$(. /etc/os-release && printf '%s' "$ID")"
	major="$(. /etc/os-release && printf '%s' "${VERSION_ID%%.*}")"
	case "$id:$major" in
	debian:1[3-9] | debian:[2-9][0-9] | ubuntu:2[4-9] | ubuntu:[3-9][0-9]) return 0 ;;
	esac
	return 1
}

# ------------------------------------------------------------------ check

# Prints $1 as a JSON string: backslashes and quotes escaped, a line break as a space, other
# control characters removed.
json_str() {
	local s="${1//\\/\\\\}"
	s="${s//\"/\\\"}"
	s="$(printf '%s' "$s" | tr '\n\t' '  ' | tr -d '\000-\037')"
	printf '"%s"' "$s"
}
# Prints a number of bytes as a person reads it: "124 GB", "6.9 GB", "512 MB".
bytes_said() {
	awk -v n="${1:-0}" 'BEGIN { if (n >= 10e9) printf "%.0f GB", n / 1e9;
		else if (n >= 1e9) printf "%.1f GB", n / 1e9; else printf "%.0f MB", n / 1e6 }'
}
# Prints the free bytes where Haskap installs its tools and entries (the toolchains folder, or
# the nearest folder above it that exists), or nothing when df cannot say.
free_bytes() {
	local p="$TOOLCHAINS"
	while [ ! -e "$p" ] && [ "$p" != / ]; do p="$(dirname "$p")"; done
	# (No df, or df failing, is "cannot say": set -e and pipefail must not end setup here.)
	df -P -B1 "$p" 2>/dev/null | awk 'NR == 2 { print $4 }' || true
}

# Prints one install size's needs_bytes from config/install_sizes.json (the free
# space that size needs, working room included), or nothing when it cannot be read.
size_needs_bytes() {
	awk -v s="  \"$1\": {" '$0 == s { here = 1 }
		here && /"needs_bytes":/ { gsub(/[^0-9]/, ""); print; exit }' \
		config/install_sizes.json 2>/dev/null || true
}

# Stops before anything is installed when the disk where Haskap installs does
# not hold what this run installs: the size --size chose, the default
# installation (about Medium: every tool and the popular entries), or with
# --required-only only Haskap and its Python environment. What is installed
# already counts towards it, so running setup again on a full disk whose
# Haskap is installed goes on. The Experiments' download counts too.
disk_preflight() {
	local size="$SIZE" said need free have=0 smaller=""
	if has_arg --required-only; then
		said="what Haskap cannot start without"
		need=1000000000
	else
		[ -n "$size" ] || size=medium
		case "$size" in
		light) said="Light"; smaller="--required-only installs no catalog entry and needs far less" ;;
		medium) said="Medium"; smaller="./setup.sh --size light needs about $(bytes_said "$(size_needs_bytes light)")" ;;
		full) said="Full"; smaller="./setup.sh --size medium needs about $(bytes_said "$(size_needs_bytes medium)")" ;;
		esac
		[ -n "$SIZE" ] || said="the default installation (about Medium)"
		need="$(size_needs_bytes "$size")"
		if has_arg --experiments; then
			local extra
			extra="$(awk '/^ "experiments": \{/ { here = 1 }
				here && /"bytes":/ { gsub(/[^0-9]/, ""); print; exit }' \
				config/install_sizes.json 2>/dev/null || true)"
			[ -z "$extra" ] || [ -z "$need" ] || need=$((need + extra))
		fi
	fi
	free="$(free_bytes)"
	# No figure, no refusal: setup goes on and the install itself says so if
	# the disk fills (as check's disk row warns instead of failing).
	[ -n "$free" ] && [ -n "$need" ] || return 0
	[ "$free" -lt "$need" ] || return 0
	# Already installed counts: measured only when the free space alone is
	# short, so a first install pays no walk over a large toolchains folder.
	if command -v du >/dev/null 2>&1; then
		# (du fails when neither folder exists yet; pipefail would stop setup.)
		have="$(du -sb "$TOOLCHAINS" .venv 2>/dev/null | awk '{ s += $1 } END { print s + 0 }')" || have=0
	fi
	[ $((free + have)) -ge "$need" ] && return 0
	fail "Not enough free disk space to install Haskap ($said): it needs about $(bytes_said "$need") free where it installs ($TOOLCHAINS), and this computer has $(bytes_said "$free") free there.
Free some space${smaller:+, or install less: $smaller}, then run ./setup.sh again. Nothing was changed."
}

# One setup at a time: two runs would race the same .venv, uv home and
# progress file. The lock is held on an open file descriptor for the whole
# run (the harness setup it hands over to inherits it; the Haskap it starts
# in the background does not), so it is released however setup ends, an
# interrupt included. flock is util-linux, present wherever ss and the other
# system commands are; without it a lock folder with this run's pid stands
# in, and a folder whose pid is gone is taken over.
SETUP_LOCKDIR=""
SETUP_LOCK_MINE=""
STATE_MADE=""
take_setup_lock() {
	# The highest folder of STATE_DIR this run makes (release_setup_lock), if any.
	local up="$STATE_DIR"
	while [ ! -e "$up" ] && [ "$up" != / ]; do STATE_MADE="$up"; up="$(dirname "$up")"; done
	mkdir -p -m 700 "$STATE_DIR" 2>/dev/null ||
		fail "Setup could not make its state folder ($STATE_DIR). Check that its parent folder can be written, then run ./setup.sh again."
	if command -v flock >/dev/null 2>&1; then
		if ! { exec 9>>"$STATE_DIR/setup.lock"; } 2>/dev/null; then
			fail "Setup could not open its lock file ($STATE_DIR/setup.lock). Check that the folder can be written, then run ./setup.sh again."
		fi
		flock -n 9 ||
			fail "Setup is already running for this Haskap. Wait for it to finish, then run ./setup.sh again if you still need to. Nothing was changed."
		return 0
	fi
	SETUP_LOCKDIR="$STATE_DIR/.setup.lockdir"
	if ! mkdir "$SETUP_LOCKDIR" 2>/dev/null; then
		local pid=""
		pid="$(cat "$SETUP_LOCKDIR/pid" 2>/dev/null || true)"
		case "$pid" in '' | *[!0-9]*) pid="" ;; esac
		if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
			fail "Setup is already running for this Haskap. Wait for it to finish, then run ./setup.sh again if you still need to. Nothing was changed."
		fi
		rm -rf "$SETUP_LOCKDIR"
		mkdir "$SETUP_LOCKDIR" 2>/dev/null ||
			fail "Setup is already running for this Haskap. Wait for it to finish, then run ./setup.sh again if you still need to. Nothing was changed."
	fi
	SETUP_LOCK_MINE="$SETUP_LOCKDIR"
	printf '%s\n' "$$" >"$SETUP_LOCKDIR/pid" 2>/dev/null || true
}

# ./setup.sh check [--json]: the checks setup makes of this computer before it installs
# anything, each as ok, fail (required: setup cannot go on) or warn (optional), with what to
# do. Installs nothing and never runs sudo; needs nothing setup installs (no .venv). The
# desktop app's first start shows it ("Check this computer").
# Prints: with --json one JSON object {"format", "ok", "checks": [{"id", "name", "state",
#   "required", "value", "detail"}], "machine", "memory_bytes", "free_bytes",
#   "min_needs_bytes", "missing_packages"}; else one line per check.
# Returns: 0 with --json (the result is in the JSON); else 1 when a required check fails.
check_report() {
	local rows=() ok=true state value detail name abi probe os_name kb mem free need pkgs=()
	# Adds one check: id name state required value detail.
	row() {
		rows+=("{\"id\": $(json_str "$1"), \"name\": $(json_str "$2"), \"state\": $(json_str "$3"), \"required\": $4, \"value\": $(json_str "$5"), \"detail\": $(json_str "$6")}")
		[ "$3" != fail ] || [ "$4" != true ] || ok=false
		CHECK_LINES+=("$(printf '%-4s %s: %s%s' "$( [ "$3" = ok ] && echo ok || { [ "$3" = warn ] && echo '!' || echo '!!'; } )" "$2" "$5" "${6:+ ($6)}")")
	}
	CHECK_LINES=()
	os_name="$( [ -r /etc/os-release ] && . /etc/os-release && printf '%s' "${PRETTY_NAME:-}" || true)"

	# Linux, its machine, and not root.
	case "$MACHINE" in x86_64) name="Linux on x86-64" ;; aarch64) name="Linux on ARM64" ;; *) name="Linux on $MACHINE" ;; esac
	value="${os_name:-$(uname -s) $(uname -r)}"
	if [ "$(uname -s)" != Linux ]; then
		row system "Linux" fail true "$(uname -s)" "Haskap runs on Linux only (x86_64 or aarch64, kernel 6.12 or newer)."
	elif [ "$MACHINE" != x86_64 ] && [ "$MACHINE" != aarch64 ]; then
		row system "$name" fail true "$value" "Haskap runs on x86_64 or aarch64 Linux only."
	elif [ "$(id -u)" = 0 ]; then
		row system "$name" fail true "$value" "Run Haskap as your own user, not as root."
	else
		row system "$name" ok true "$value" ""
	fi

	# The sandbox: Landlock and bubblewrap.
	abi="$(landlock_abi)"
	if [ "${abi:-0}" -lt "$MIN_LANDLOCK" ]; then
		row sandbox "Sandbox" fail true "Landlock ABI ${abi:-0}" "Haskap's sandbox needs Landlock ABI $MIN_LANDLOCK, which Linux 6.12 and newer provide; this kernel ($(uname -r)) provides ABI ${abi:-0}. Ubuntu 24.04: install the hardware-enablement kernel (sudo apt install linux-generic-hwe-24.04) and restart. Debian 12: install a kernel from bookworm-backports, or upgrade to Debian 13."
	elif ! command -v bwrap >/dev/null 2>&1; then
		row sandbox "Sandbox" fail true "bubblewrap missing" "Landlock ABI $abi works; bubblewrap is not installed (see System packages)."
	elif ! probe="$(bwrap --ro-bind / / --unshare-pid --dev /dev --proc /proc true 2>&1)"; then
		row sandbox "Sandbox" fail true "bubblewrap cannot make a sandbox" "${probe##*$'\n'}$(apparmor_note)"
	else
		row sandbox "Sandbox" ok true "works" "Landlock ABI $abi and bubblewrap"
	fi

	# The system packages setup needs (and, where this computer's git is too old, those
	# building Haskap's own git needs).
	find_missing
	pkgs=("${missing_pkgs[@]}")
	if command -v git >/dev/null 2>&1 && git_build_needed; then
		# shellcheck disable=SC2207
		pkgs+=($(git_build_missing))
	fi
	if [ ${#pkgs[@]} -eq 0 ]; then
		row packages "System packages" ok true "installed" ""
	elif command -v apt-get >/dev/null 2>&1 && [ -r /etc/debian_version ]; then
		row packages "System packages" fail true "${pkgs[*]} missing" "Install them in a terminal with: sudo apt install ${pkgs[*]} (reinstalling the Haskap package installs those it depends on), then check again."
	else
		row packages "System packages" fail true "${pkgs[*]} missing" "Install them with this system's package manager, then check again."
	fi

	# Google Chrome, for the browser roles (a system package: never installed by the app).
	if command -v google-chrome >/dev/null 2>&1 || command -v google-chrome-stable >/dev/null 2>&1 ||
		[ -e /opt/google/chrome/chrome ]; then
		row chrome "Google Chrome" ok false "found" "for browser checks"
	else
		row chrome "Google Chrome" warn false "not installed" "Optional. Only needed for browser checks. Install it later from google.com/chrome."
	fi

	# Memory.
	kb="$(awk '/^MemTotal:/ { print $2 }' /proc/meminfo 2>/dev/null || true)"
	mem=$(( ${kb:-0} * 1024 ))
	# (in the binary units memory is sold and reported in: 64 GB of memory is 2^36 bytes)
	row memory "Memory" ok false "$(awk -v n="$mem" 'BEGIN { printf "%.0f GB", n / 1073741824 }')" ""

	# Free disk space where Haskap installs, against what its smallest size needs
	# (config/install_sizes.json, scripts/install_sizes.py).
	free="$(free_bytes)"
	need="$(grep -o '"min_needs_bytes": *[0-9]*' config/install_sizes.json 2>/dev/null | grep -o '[0-9]*$' || true)"
	if [ -z "$free" ]; then
		row disk "Free disk space" warn true "not known" "The free space here could not be read."
	elif [ -n "$need" ] && [ "$free" -lt "$need" ]; then
		row disk "Free disk space" fail true "$(bytes_said "$free")" "Haskap's smallest size (Light) needs about $(bytes_said "$need") free. Free some space, then check again."
	else
		row disk "Free disk space" ok true "$(bytes_said "$free")" ""
	fi

	# Incus (optional).
	if command -v incus >/dev/null 2>&1; then
		row incus "Incus" ok false "installed" "Runs steps in machines of their own"
	else
		row incus "Incus" warn false "not installed" "Optional. Only needed to run steps in machines of their own. Install it later with sudo apt install incus."
	fi

	# The logo renderer: every favicon and icon is drawn from harness/ui/assets/haskap-oss.svg
	# by resvg-py (harness.ui.brand), a Python package in requirements.lock; it needs no
	# system library. Before the first ./setup.sh there is no .venv to check yet.
	if [ ! -x "$PY" ]; then
		row logo "Logo renderer" warn false "not installed yet" "./setup.sh installs it with Haskap's Python packages."
	elif probe="$("$PY" -I -c 'import io, resvg_py; from PIL import Image
svg = open("harness/ui/assets/haskap-oss.svg", encoding="utf-8").read()
im = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg, width=32, height=32, skip_system_fonts=True))))
assert im.size == (32, 32), im.size
print("resvg-py " + resvg_py.__version__)' 2>&1)"; then
		row logo "Logo renderer" ok true "$probe" "draws the favicons and icons from the logo"
	else
		row logo "Logo renderer" fail true "missing or broken" "${probe##*$'\n'} Run ./setup.sh again: it reinstalls Haskap's Python packages from requirements.lock."
	fi

	if has_arg --json; then
		local joined="" r p list=""
		for r in "${rows[@]}"; do joined="${joined:+$joined, }$r"; done
		for p in "${pkgs[@]}"; do list="${list:+$list, }$(json_str "$p")"; done
		printf '{"format": 1, "ok": %s, "checks": [%s], "machine": %s, "memory_bytes": %s, "free_bytes": %s, "min_needs_bytes": %s, "missing_packages": [%s]}\n' \
			"$ok" "$joined" "$(json_str "$MACHINE")" "$mem" "${free:-null}" "${need:-null}" "$list"
		return 0
	fi
	printf '%s\n' "Checking this computer (nothing is installed)" "${CHECK_LINES[@]}"
	[ "$ok" = true ]
}

if [ "$COMMAND" = check ]; then
	check_report
	exit
fi

# ------------------------------------------------------------------ run

# The version, from pyproject.toml (PEP 440) in its display form, as
# harness.display_version writes it: 0.1.0a1 is 0.1.0-alpha.1.
VERSION="$(awk -F'"' '/^\[/ { p = ($0 == "[project]") } p && /^version *=/ { print $2; exit }' pyproject.toml 2>/dev/null || true)"
if [[ "$VERSION" =~ ^([0-9][0-9.]*)(a|b|rc)([0-9]+)$ ]]; then
	case "${BASH_REMATCH[2]}" in a) pre=alpha ;; b) pre=beta ;; *) pre=rc ;; esac
	VERSION="${BASH_REMATCH[1]}-$pre.${BASH_REMATCH[3]}"
fi
say "Haskap ${VERSION:-(version unknown)} setup in $ROOT"
say ""
say "Checking this computer"

[ "$(uname -s)" = Linux ] ||
	fail "Haskap runs on Linux only (x86_64 or aarch64, kernel 6.12 or newer). This computer runs $(uname -s)."
case "$MACHINE" in
x86_64 | aarch64) ;;
*) fail "Haskap runs on x86_64 or aarch64 Linux only. This computer is $MACHINE." ;;
esac
[ "$(id -u)" != 0 ] ||
	fail "Run ./setup.sh as your own user, not as root. It asks for sudo only to install system packages and set Incus up."

abi="$(landlock_abi)"
abi_said="Landlock ABI $abi"
command -v python3 >/dev/null 2>&1 || abi_said="Landlock (by the kernel's version)"
if [ "${abi:-0}" -lt "$MIN_LANDLOCK" ]; then
	fail "Haskap's sandbox needs Landlock ABI $MIN_LANDLOCK, which Linux 6.12 and newer provide.
This kernel ($(uname -r)) provides ABI ${abi:-0}.
  Ubuntu 24.04: install the hardware-enablement kernel (sudo apt-get install linux-generic-hwe-24.04) and restart.
  Debian 12: install a kernel from bookworm-backports, or upgrade to Debian 13.
Nothing was changed."
fi

take_setup_lock
disk_preflight

find_missing

# Runs a command with its output added to the file $1 (to the terminal when $1 is
# empty). When the command fails, prints the last 40 lines of that file to stderr.
# Returns: the command's status.
quietly() {
	local log="$1" rc=0 lines from
	shift
	if [ -z "$log" ]; then
		"$@"
		return
	fi
	"$@" >>"$log" 2>&1 || rc=$?
	if [ "$rc" -ne 0 ]; then
		mapfile -t lines <"$log"
		from=$((${#lines[@]} > 40 ? ${#lines[@]} - 40 : 0))
		[ ${#lines[@]} -eq 0 ] || printf '%s\n' "${lines[@]:from}" >&2
	fi
	return "$rc"
}

# Installs system packages with sudo and apt (sudo's only other use is Incus's setup),
# or stops saying what to run. apt's own output goes to a temporary log: on
# failure its last lines are shown and the log is kept; on success it is removed.
# Inputs: $1 what needs them (said when apt is not there), then the packages.
apt_install() {
	local why="$1"
	shift
	command -v apt-get >/dev/null 2>&1 && [ -r /etc/debian_version ] ||
		fail "Install these with your system's package manager, then run ./setup.sh again:
  $*   ($why)
Setup installs system packages itself on Debian and Ubuntu only."
	[ "$NO_SUDO" = 0 ] ||
		fail "Haskap needs these system packages, which are not installed: $*   ($why)
The app never asks for your password, so install them in a terminal:
  sudo apt install $*
(reinstalling the Haskap package installs those it depends on), then start Haskap again."
	command -v sudo >/dev/null 2>&1 ||
		fail "Installing $* needs sudo, which this computer does not have. As root, run
  apt-get update && apt-get install -y $*
then run ./setup.sh again."
	say "  Installing $* with apt (sudo asks for your password)"
	sudo -v ||
		fail "sudo did not accept a password here (above), so nothing was installed. Run ./setup.sh
again in a terminal, or as root run
  apt-get update && apt-get install -y $*
then run ./setup.sh again."
	local log
	log="$(mktemp "${TMPDIR:-/tmp}/haskap-apt.XXXXXX" 2>/dev/null)" || log=""
	quietly "$log" sudo apt-get -o DPkg::Lock::Timeout=120 update -qq ||
		apt_failed "$log" "apt could not update its package lists (above). Check the connection, then run ./setup.sh again."
	quietly "$log" sudo env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends "$@" ||
		apt_failed "$log" "apt could not install $* (above). Run ./setup.sh again once apt works."
	[ -z "$log" ] || rm -f "$log"
}

# Stops with the message $2, naming apt's log $1 when apt wrote anything there;
# an empty log is removed.
apt_failed() {
	if [ -s "$1" ]; then
		fail "$2 All of apt's output: $1"
	fi
	[ -z "$1" ] || rm -f "$1"
	fail "$2"
}

if [ ${#missing_pkgs[@]} -gt 0 ]; then
	apt_install "for the commands: ${missing_cmds[*]}" "${missing_pkgs[@]}"
fi

if ! probe="$(bwrap --ro-bind / / --unshare-pid --dev /dev --proc /proc true 2>&1)"; then
	fail "bubblewrap cannot make a sandbox here: ${probe##*$'\n'}$(apparmor_note)
Haskap itself was not installed; run ./setup.sh again once bubblewrap works."
fi
say "  Linux $(uname -r) on $MACHINE, $abi_said, bubblewrap works"

if git_build_needed; then
	have_git="$(git_have)"
	say ""
	say "git: ${have_git:-version unknown} is older than $MIN_GIT, which Haskap needs; setup builds git $GIT_VERSION for Haskap from its checked source"
	# shellcheck disable=SC2207
	git_pkgs=($(git_build_missing))
	if [ ${#git_pkgs[@]} -gt 0 ]; then
		apt_install "to build git $GIT_VERSION for Haskap" "${git_pkgs[@]}"
	fi
fi
# ------------------------------------------------------------------ Incus

# Incus runs a step in an instance of its own on this PC, or on another machine
# (harness/machines). Setup installs it from Debian's or Ubuntu's own package,
# initialises it once (incus admin init --minimal: a storage pool and a bridge) and
# adds you to the incus group, whose members each get a restricted project of their
# own (never incus-admin, which would be root's power). All through sudo, asked once.
# Haskap is then started in that group at once (sg), so no signing out is needed.
# Skipped with --required-only, where the system has no Incus package of its own, and
# behind the desktop app (NO_SUDO), which says Incus is optional and how to add it.
INCUS_GROUP_NEW=0
if [ "$NO_SUDO" = 1 ]; then
	command -v incus >/dev/null 2>&1 ||
		say "Incus: not installed (optional: only needed to run steps in machines of their own; install it later with sudo apt install incus)"
elif ! has_arg --required-only && command -v apt-get >/dev/null 2>&1 && incus_packaged; then
	say ""
	if ! command -v incus >/dev/null 2>&1; then
		say "Incus: not installed; setup installs it so steps can run in instances of their own"
		apt_install "to run steps in instances of their own (Incus)" incus
	fi
	if [ ! -e /var/lib/incus/storage-pools/default ] &&
		! { sudo -v && [ -n "$(sudo incus storage list --format csv 2>/dev/null)" ]; }; then
		say "  Setting Incus up once (incus admin init --minimal)"
		sudo incus admin init --minimal ||
			fail "Incus could not be set up (above). Run ./setup.sh again; or start Haskap with
  ./setup.sh --required-only
and set Incus up later."
	fi
	if [ ! -S /var/lib/incus/unix.socket.user ]; then
		sudo systemctl enable --now incus-user.socket >/dev/null 2>&1 || true
	fi
	if ! id -nG "${USER:-$(id -un)}" | tr ' ' '\n' | grep -qx incus; then
		say "  Giving you your own Incus project (the incus group)"
		sudo usermod -aG incus "${USER:-$(id -un)}" ||
			fail "You could not be added to the incus group (above). Run ./setup.sh again."
		INCUS_GROUP_NEW=1
	fi
	say "Incus: $(incus --version 2>/dev/null || echo installed), yours through the incus group"
fi

# ------------------------------------------------------------------ uv

UV_VERSION="$(pin uv version)"
UV_URL="$(pin uv url)"
UV_SHA="$(pin uv sha256)"
UV_HOME="$TOOLCHAINS/uv-$UV_VERSION-$MACHINE-linux"
UV="$UV_HOME/$(pin uv binary)"
[ -n "$UV_VERSION" ] && [ -n "$UV_URL" ] && [ -n "$UV_SHA" ] ||
	fail "config/toolchains.yaml has no complete uv pin; this checkout looks damaged (git status shows what changed)."

write_progress active
say ""
if [ -x "$UV" ] && [ "$(cat "$UV_HOME/.haskap-sha256" 2>/dev/null)" = "$UV_SHA" ]; then
	say "uv $UV_VERSION: installed"
else
	say "uv $UV_VERSION: downloading, then checking it against its pinned sha256"
	mkdir -p "$TOOLCHAINS"
	tmp="$(mktemp -d "$TOOLCHAINS/.uv-$UV_VERSION.XXXXXX")"
	trap 'rm -rf "$tmp"' EXIT
	progress=-sS
	[ ! -t 1 ] || progress=--progress-bar
	curl -fL --retry 3 --retry-all-errors --connect-timeout 15 --max-time 600 --proto '=https' --tlsv1.2 "$progress" -o "$tmp/uv.tar.gz" "$UV_URL" ||
		fail "Downloading uv failed ($UV_URL). Check the connection and run ./setup.sh again."
	got="$(sha256sum "$tmp/uv.tar.gz" | cut -d' ' -f1)"
	[ "$got" = "$UV_SHA" ] ||
		fail "The uv download does not match its pinned sha256 (expected $UV_SHA, got $got). It was not used. Run ./setup.sh again; if it persists, the download is being altered."
	mkdir "$tmp/home"
	tar -xzf "$tmp/uv.tar.gz" -C "$tmp/home"
	printf '%s\n' "$UV_SHA" >"$tmp/home/.haskap-sha256"
	# A copy that does not check out is replaced whole; the swap is a rename.
	[ ! -e "$UV_HOME" ] || mv "$UV_HOME" "$tmp/replaced"
	mv "$tmp/home" "$UV_HOME"
	rm -rf "$tmp"
	trap - EXIT
	say "  checked and installed in $UV_HOME"
fi

# ------------------------------------------------------------------ Python environment

say ""
if [ -x "$PY" ] && "$PY" -c "import sys; sys.exit(sys.version_info[:2] != (${PY_VERSION/./, }))" 2>/dev/null; then
	say "Python environment: .venv (Python $PY_VERSION)"
else
	if [ -e .venv ]; then
		say "Python environment: .venv does not run Python $PY_VERSION; repairing it in place"
	else
		say "Python environment: making .venv (Python $PY_VERSION; uv downloads it when this computer has none)"
	fi
	"$UV" venv --quiet --python "$PY_VERSION" --allow-existing .venv
fi
write_progress active
# What is installed is recorded by the digest of what it was installed from,
# so a rerun after a change (a pull, an upgrade) installs again, and an
# unchanged one does not. The checkout's own path too: Haskap's editable install
# names it, so a checkout that was moved or copied elsewhere installs it again
# for where it is now.
want="$({ cat requirements.lock pyproject.toml; printf '%s\n' "$ROOT"; } | sha256sum | cut -d' ' -f1)"
if [ "$(cat .venv/.haskap-installed 2>/dev/null)" = "$want" ] && installed; then
	say "Python packages: installed"
else
	say "Python packages: installing from requirements.lock, each checked against its hash"
	# The lock is the whole resolved set (make lock resolves it, with the versions
	# config/lock-overrides.txt holds), so .venv is made exactly that set, as the
	# desktop app's runtimes are (desktop/electron/stage_runtime.py,
	# desktop/macos/runtime/bootstrap.py): sync installs it as it is, without
	# resolving again, and removes what an earlier install left that the lock no
	# longer holds.
	"$UV" pip sync --quiet --python "$PY" --require-hashes requirements.lock ||
		fail "Installing the Python packages failed (above). Run ./setup.sh again: what was downloaded is kept."
	# Haskap itself, editable, built offline by the build tools the lock holds.
	"$UV" pip install --quiet --python "$PY" --no-deps --no-build-isolation -e . ||
		fail "Installing Haskap into .venv failed (above). Run ./setup.sh again."
	printf '%s\n' "$want" >.venv/.haskap-installed
	say "  installed"
fi
# Haskap's native programs (each folder of harness/platform/<system>/ with a Cargo.toml:
# harness/platform/linux/command-check is the exec check's supervisor) are built when Rust's
# cargo is here, as the desktop app's
# build builds them (desktop/electron/build.cjs); one whose Cargo.toml names other systems
# is skipped. Without cargo, or when one does not build, Haskap uses its Python equivalent
# (harness.runtime.execve_guard), so setup goes on either way.
native_os=linux
[ "$(uname -s)" = Darwin ] && native_os=macos
for manifest in harness/platform/*/*/Cargo.toml; do
	[ -e "$manifest" ] || continue
	only="$(grep -E '^[[:space:]]*platforms[[:space:]]*=' "$manifest" || true)"
	if [ -n "$only" ] && ! printf '%s' "$only" | grep -q "\"$native_os\""; then
		continue
	fi
	# Already staged beside the source (harness/platform/bin: the desktop app's, or the Docker
	# backend image's own build stage): nothing to build.
	bin="$(sed -n '/^\[\[bin\]\]/,/^name/s/^name[[:space:]]*=[[:space:]]*"\(.*\)"/\1/p' "$manifest")"
	if [ -n "$bin" ] && [ -x "harness/platform/bin/$bin" ]; then
		say "Native program ${manifest%/Cargo.toml}: staged"
		continue
	fi
	if ! command -v cargo >/dev/null 2>&1; then
		say "Native programs: Rust's cargo is not installed; their Python equivalents are used"
		break
	fi
	# (In the project's own folder, so its .cargo/config.toml applies: the sandbox helpers are
	# static.)
	if (cd "${manifest%/Cargo.toml}" && cargo build --quiet --release --locked) >/dev/null 2>&1; then
		say "Native program ${manifest%/Cargo.toml}: built"
	else
		say "Native program ${manifest%/Cargo.toml}: did not build; its Python equivalent is used"
	fi
done
write_progress done

# ------------------------------------------------------------------ haskap-data

# Everything Haskap keeps lives in haskap-data in this checkout (or
# $HASKAP_HOME): settings and credentials (config/, 0700), state and runtime
# homes (state/, 0700), caches, projects, working copies, run records,
# tickets, the run archive, managed clones and the pinned runtimes. It is
# ignored by git: back it up with the checkout.

# ------------------------------------------------------------------ the rest

say ""
# Joined the incus group just now, or earlier in a session that started before: this
# session does not have it yet, so Haskap starts in it through sg (no signing out). A
# Haskap already running without it is restarted once it is idle, so it has it too.
if id -nG "${USER:-$(id -un)}" 2>/dev/null | tr ' ' '\n' | grep -qx incus &&
	! id -nG | tr ' ' '\n' | grep -qx incus && command -v sg >/dev/null 2>&1; then
	[ "$INCUS_GROUP_NEW" = 0 ] || has_arg --restart || ARGS+=(--restart)
	exec sg incus -c "$(printf '%q ' "$PY" -m harness.cli setup run "${ARGS[@]}")"
fi
exec "$PY" -m harness.cli setup run "${ARGS[@]}"
