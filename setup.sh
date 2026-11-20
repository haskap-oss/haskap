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
#   ./setup.sh link            a new setup link (the owner's setup) for the running Haskap
#   ./setup.sh recover-owner   a link that sets a new password for the owner
#   ./setup.sh --help          every option
#
# This script installs what is missing on this computer (system packages
# with apt and sudo, on Debian and Ubuntu), makes Haskap's own Python environment
# (.venv, with a pinned uv it downloads and checks), then hands over to
# `harness setup`, which installs the runtimes, Google Chrome, the CAD
# tools and, where this computer's git is too old, Haskap's own git, and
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
fail() { printf '\n%s\n' "$*" >&2; exit 1; }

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
installed with sudo, which asks for your password once. The
first run also downloads the pinned CAD wheels and viewer, which takes a few
minutes. Run it again at any time: finished steps are kept, and a part that is
missing or damaged is installed again.
Catalog entries (the open-source projects Haskap plans with): setup installs
the most popular ones (by their GitHub stars), saying how many and their total
size first; entries already installed are kept. Install the others from the
Catalog's Install button, say yes when Haskap asks to install one a plan needs,
or run ./setup.sh install entry:<id>; ./setup.sh install entries:all installs
every one. --required-only installs no entry.

Commands:
  (none)             install what is missing, start Haskap, open it in the browser
  status [--json]    what is installed and set up, and whether Haskap is running
  stop               stop the Haskap this script started; runs keep going
  link               print a new setup link (the owner's setup) for the running Haskap
  recover-owner      print a link, for a browser on this computer, that sets a new
                     password for the owner after a code emailed to the owner
                     (it can also repair the mail settings)
  install NAME...    install one part again: node, codex, kimi-code, claude-code, pnpm, chrome,
                     cad (the CAD tools), documents (the document readers),
                     git (Haskap's own git, built where this computer's is too old)
                     tool-search (the search model for the catalog's skills)
                     (claude-code --wait SECONDS: first wait for its running sessions)
                     entry:<id> (one catalog entry, exactly as pinned; harness entries list
                     names them), entries:popular (the ones setup installs),
                     entries:all (every catalog entry not installed yet)

Options (with no command):
  --port N           serve on port N (default: the one used before, else 8765)
  --no-browser       print the address; open no browser
  --no-start         install only; start nothing
  --required-only    install only what Haskap cannot start without (no catalog entry)
  --restart          restart a running Haskap for this checkout when it is idle
EOF
}

# ------------------------------------------------------------------ arguments

COMMAND=run
ARGS=()
if [ $# -gt 0 ]; then
	case "$1" in
	run | status | stop | link | recover-owner | install) COMMAND="$1"; shift ;;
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
if [ "$COMMAND" = run ]; then
	i=0
	while [ "$i" -lt "${#ARGS[@]}" ]; do
		case "${ARGS[$i]}" in
		--no-browser | --no-start | --required-only | --restart) ;;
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
			;;
		*) fail "Unknown option: ${ARGS[$i]}. ./setup.sh --help lists the options. Nothing was changed." ;;
		esac
		i=$((i + 1))
	done
fi

# INT and TERM handler: says how to continue and exits with status 130.
interrupted() {
	say ""
	say "Interrupted. Run ./setup.sh again: it continues where it stopped."
	exit 130
}
trap interrupted INT TERM

export OPENHANDS_SUPPRESS_BANNER=1
PY="$ROOT/.venv/bin/python"

# True when .venv's Python exists and can import harness.cli.
installed() {
	[ -x "$PY" ] && "$PY" -I -c 'import harness.cli' >/dev/null 2>&1
}

# status, stop, link, recover-owner and install change nothing here before handing over.
if [ "$COMMAND" != run ]; then
	installed || fail "Haskap is not installed in $ROOT yet. Run ./setup.sh first."
	exec "$PY" -m harness.cli setup "$COMMAND" "${ARGS[@]}"
fi

# ------------------------------------------------------------------ this computer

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
# The machines config/toolchains.yaml pins tools for (toolchains.PLATFORMS).
MACHINE="$(uname -m)"
case "$MACHINE" in
x86_64 | aarch64) ;;
*) fail "Haskap runs on x86_64 or aarch64 Linux only. This computer is $MACHINE." ;;
esac
[ "$(id -u)" != 0 ] ||
	fail "Run ./setup.sh as your own user, not as root. It asks for sudo only to install system packages and set Incus up."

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

# Commands setup and Haskap need, and the Debian/Ubuntu package for each.
NEED_CMDS=(git curl tar sha256sum ss bwrap gpgv)
NEED_PKGS=(git curl tar coreutils iproute2 bubblewrap gpgv)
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
	quietly "$log" sudo apt-get update -qq ||
		apt_failed "$log" "apt could not update its package lists (above). Check the connection, then run ./setup.sh again."
	quietly "$log" sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "$@" ||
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
	more=""
	if [ -r /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] &&
		[ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns)" = 1 ]; then
		more="
This Ubuntu restricts unprivileged user namespaces through AppArmor. Ubuntu's
release notes describe two ways to allow them: an AppArmor profile for bwrap
(Ubuntu 25.04 and later ship one, bwrap-userns-restrict), or turning the
restriction off for the whole system:
  echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/60-apparmor-namespace.conf
  sudo sysctl --system
Choose what suits this computer; setup changes neither."
	fi
	fail "bubblewrap cannot make a sandbox here: ${probe##*$'\n'}${more}
Haskap itself was not installed; run ./setup.sh again once bubblewrap works."
fi
say "  Linux $(uname -r) on $MACHINE, $abi_said, bubblewrap works"

# ------------------------------------------------------------------ uv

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
have_git="$(git --version 2>/dev/null | awk '{ print $3 }' || true)"
if [ -n "$GIT_VERSION" ] &&
	[ "$(printf '%s\n%s\n' "$MIN_GIT" "${have_git:-0}" | sort -V | head -n1)" != "$MIN_GIT" ] &&
	! { [ -x "$GIT_HOME/bin/git" ] && [ "$(cat "$GIT_HOME/.haskap-sha256" 2>/dev/null)" = "$(pin git sha256)" ]; }; then
	say ""
	say "git: ${have_git:-version unknown} is older than $MIN_GIT, which Haskap needs; setup builds git $GIT_VERSION for Haskap from its checked source"
	git_pkgs=()
	for p in $(pins git build_packages); do
		dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'ok installed' || git_pkgs+=("$p")
	done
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
# Skipped with --required-only, and where the system has no Incus package of its own.
INCUS_GROUP_NEW=0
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
if ! has_arg --required-only && command -v apt-get >/dev/null 2>&1 && incus_packaged; then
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
	if ! id -nG "$USER" | tr ' ' '\n' | grep -qx incus; then
		say "  Giving you your own Incus project (the incus group)"
		sudo usermod -aG incus "$USER" ||
			fail "You could not be added to the incus group (above). Run ./setup.sh again."
		INCUS_GROUP_NEW=1
	fi
	say "Incus: $(incus --version 2>/dev/null || echo installed), yours through the incus group"
fi

UV_VERSION="$(pin uv version)"
UV_URL="$(pin uv url)"
UV_SHA="$(pin uv sha256)"
UV_HOME="$TOOLCHAINS/uv-$UV_VERSION-$MACHINE-linux"
UV="$UV_HOME/$(pin uv binary)"
[ -n "$UV_VERSION" ] && [ -n "$UV_URL" ] && [ -n "$UV_SHA" ] ||
	fail "config/toolchains.yaml has no complete uv pin; this checkout looks damaged (git status shows what changed)."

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
	curl -fL --retry 3 --proto '=https' --tlsv1.2 "$progress" -o "$tmp/uv.tar.gz" "$UV_URL" ||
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
# The OpenHands SDK is installed from its pinned upstream copy,
# system_upstream/openhands-sdk (the repository keeps only its record): fetched
# at the recorded commit and used only when its tree hash is the record's. A
# copy already unchanged is left alone.
SDK=system_upstream/openhands-sdk
sdk_line="$("$PY" -I scripts/upstream_restore.py --system openhands-sdk)" ||
	fail "The OpenHands SDK could not be put in $SDK at its pinned commit (above). A copy that is missing or changed is fetched from GitHub: check the connection and run ./setup.sh again. If it says GitHub served a different tree, nothing was installed from it: report it."
say "OpenHands SDK: ${sdk_line#openhands-sdk: }"
# What is installed is recorded by the digest of what it was installed from,
# so a rerun after a change (a pull, an upgrade) installs again, and an
# unchanged one does not.
LOCAL_PACKAGES=("$SDK/openhands-sdk" "$SDK/openhands-tools" "$SDK/openhands-workspace"
	"$SDK/openhands-agent-server")
# The checkout's own path too: Haskap's editable install names it, so a checkout
# that was moved or copied elsewhere installs it again for where it is now.
want="$({ cat requirements.lock config/lock-excludes.txt pyproject.toml "$SDK/.haskap-upstream.json" "${LOCAL_PACKAGES[@]/%//pyproject.toml}"; printf '%s\n' "$ROOT"; } | sha256sum | cut -d' ' -f1)"
if [ "$(cat .venv/.haskap-installed 2>/dev/null)" = "$want" ] && installed; then
	say "Python packages: installed"
else
	say "Python packages: installing from requirements.lock, each checked against its hash"
	# config/lock-excludes.txt: packages a dependency asks for that are not
	# installed (they are not in the lock), and are removed if an earlier
	# install put them in .venv.
	"$UV" pip install --quiet --python "$PY" --require-hashes -r requirements.lock \
		--excludes config/lock-excludes.txt ||
		fail "Installing the Python packages failed (above). Run ./setup.sh again: what was downloaded is kept."
	"$UV" pip uninstall --quiet --python "$PY" -r config/lock-excludes.txt ||
		fail "Removing the packages in config/lock-excludes.txt from .venv failed (above)."
	# The SDK's packages are built from a copy of the pinned tree, not in it (a
	# build, or Python's bytecode, would write into it), and installed into .venv
	# like any other package; Haskap itself is installed editable.
	sdk_build="$(mktemp -d "${TMPDIR:-/tmp}/haskap-sdk.XXXXXX")"
	for p in "${LOCAL_PACKAGES[@]}"; do cp -R "$p" "$sdk_build/"; done
	"$UV" pip install --quiet --python "$PY" --no-deps --no-build-isolation \
		"${LOCAL_PACKAGES[@]/#$SDK/$sdk_build}" -e . ||
		{ rm -rf "$sdk_build"; fail "Installing Haskap into .venv failed (above). Run ./setup.sh again."; }
	rm -rf "$sdk_build"
	printf '%s\n' "$want" >.venv/.haskap-installed
	say "  installed"
fi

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
if id -nG "$USER" 2>/dev/null | tr ' ' '\n' | grep -qx incus &&
	! id -nG | tr ' ' '\n' | grep -qx incus && command -v sg >/dev/null 2>&1; then
	[ "$INCUS_GROUP_NEW" = 0 ] || has_arg --restart || ARGS+=(--restart)
	exec sg incus -c "$(printf '%q ' "$PY" -m harness.cli setup run "${ARGS[@]}")"
fi
exec "$PY" -m harness.cli setup run "${ARGS[@]}"
