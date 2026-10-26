#!/bin/bash
# Start Haskap in a dedicated Linux VM on Intel and Apple Silicon Macs.
# Kept compatible with macOS's bundled Bash 3.2.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Finder does not necessarily inherit Homebrew's PATH.
export PATH="/opt/homebrew/bin:/usr/local/bin:${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}"

say() { printf '%s\n' "$*"; }
fail() { printf 'Haskap: %s\n' "$*" >&2; exit 1; }

usage() {
	cat <<'EOF'
Usage: ./setup-macos.sh [COMMAND] [OPTIONS]

Starts Haskap in an isolated Linux VM, then opens your Mac's browser. The VM
runs at the Mac's own architecture (arm64 on Apple Silicon, x86-64 on Intel)
on Apple's Virtualization.framework, with no CPU emulation, so Haskap's Linux
sandbox stays available at native speed.

Prerequisites (install once yourself):
  brew install lima python

Commands:
  run (default)       build when needed, start Haskap, open the browser
  build               rebuild the desktop image
  doctor              check the VM and Haskap's sandbox prerequisites
  status              show the existing container's status
  stop                stop Haskap; keep its data and the VM
  logs                show Haskap's logs
  link                print a fresh owner setup/sign-in link
  recover-owner       print an owner recovery link

Options include --port N and --no-browser. For every launcher option:
  python3 scripts/desktop.py --help

Only the chosen app port is forwarded. With no --port, an existing VM keeps
its saved port. To change it: stop Haskap, stop its VM with limactl, then run
this launcher with --port N. The stopped VM is updated without deleting data.

The first run downloads Ubuntu and installs Docker inside the VM. No Mac
folders, SSH agent, or Docker socket are shared with Haskap. Its data stays
in the VM across stops and rebuilds. Do not delete the VM to stop the app.
EOF
}

for arg in "$@"; do
	case "$arg" in -h | --help | help) usage; exit 0 ;; esac
done

[ "$(uname -s)" = Darwin ] || fail "This launcher is for macOS. Use setup-windows.ps1 on Windows or setup.sh on Linux."
[ "$(id -u)" != 0 ] || fail "Run this as your own Mac account, without sudo."

command -v python3 >/dev/null 2>&1 || fail "Python 3.10 or later is needed on the Mac. Run: brew install python"
PY="$(command -v python3)"
"$PY" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' ||
	fail "Python 3.10 or later is needed. Run: brew install python"
SUPPORT="$ROOT/desktop/macos_bootstrap.py"
[ -f "$SUPPORT" ] || fail "The macOS bootstrap helper is missing. Extract the complete Haskap folder again."
# Parse the complete argument list with the shared launcher's own parser.
# Invalid options and options-before-status must never provision a VM.
VALIDATED="$("$PY" -I "$SUPPORT" arguments "$ROOT/scripts/desktop.py" "$@")" || exit $?
IFS='|' read -r COMMAND REQUESTED_PORT <<<"$VALIDATED"
command -v limactl >/dev/null 2>&1 ||
	fail "Lima is missing. Run: brew install lima python"
if ! limactl --version | "$PY" -I "$SUPPORT" check-lima; then
	fail "Could not find a compatible Lima 2.0+ installation. Check the error above."
fi

# Use a separate Lima home so an unrelated VM's global mounts or forwarded
# SSH agent cannot be inherited. Explicit LIMA_HOME is supported, but its
# global configuration must be empty for the same reason.
export LIMA_HOME="${LIMA_HOME:-$HOME/Library/Application Support/Haskap/lima}"
case "$LIMA_HOME" in /*) ;; *) fail "LIMA_HOME must be an absolute path." ;; esac
for config in default.yaml override.yaml base.yaml; do
	[ ! -e "$LIMA_HOME/_config/$config" ] ||
		fail "The Lima home has global configuration ($config), which can add host mounts. Use Haskap's default private Lima home or a fresh LIMA_HOME. Nothing was changed."
done

case "$COMMAND" in
	run | build | doctor) START_VM=1 ;;
	*) START_VM=0 ;;
esac

# The guest's architecture is the Mac's own: never an emulated one.
case "$(uname -m)" in
	arm64) GUEST_ARCH=aarch64 ;;
	x86_64) GUEST_ARCH=x86_64 ;;
	*) fail "This Mac's architecture ($(uname -m)) is not supported." ;;
esac

if [ "$START_VM" = 1 ]; then
	# Port forwarding needs Lima's guest agent for the guest's architecture,
	# which Lima ships for the host's own. Inspect Lima's inventory instead of
	# assuming the files are installed at a Homebrew-specific location.
	if ! limactl info | "$PY" -I -c 'import json, sys; sys.exit(sys.argv[1] not in json.load(sys.stdin).get("guestAgents", []))' "$GUEST_ARCH"; then
		fail "Lima's $GUEST_ARCH guest agent is missing. Run: brew reinstall lima"
	fi
	if ! limactl info | "$PY" -I -c 'import json, sys; sys.exit("vz" not in json.load(sys.stdin).get("vmTypes", []))'; then
		fail "This Lima cannot use Apple's Virtualization.framework (vz). Run: brew upgrade lima (macOS 13 or later)."
	fi
	INSTANCES="$(limactl list --format '{{.Name}}|{{.Status}}|{{.Arch}}|{{.VMType}}')" ||
		fail "Lima could not list its VMs. Check the error above."
	FOUND=0
	VM_STATUS=""
	while IFS='|' read -r name status arch vmtype; do
		[ "$name" = haskap ] || continue
		FOUND=1
		[ "$arch" = "$GUEST_ARCH" ] && [ "$vmtype" = vz ] ||
			fail "The existing haskap VM is $arch $vmtype, not a native $GUEST_ARCH vz VM. Nothing was changed. Stop it, then move its folder ($LIMA_HOME/haskap) aside or delete it with: LIMA_HOME=\"$LIMA_HOME\" limactl delete haskap"
		VM_STATUS="$status"
	done <<<"$INSTANCES"
	if [ "$FOUND" = 0 ]; then
		SELECTED_PORT="${REQUESTED_PORT:-8765}"
		say "Creating Haskap's private $GUEST_ARCH Linux VM (first run can take a while)."
		# Render a private temporary template instead of granting forwards to
		# every guest service. Its base template locator is Lima-managed.
		VM_TMP="$(mktemp -d "${TMPDIR:-/tmp}/haskap-lima.XXXXXX")" ||
			fail "Could not create the temporary VM template."
		trap 'rm -rf "$VM_TMP"' EXIT
		if ! limactl template yq template:_images/ubuntu-26.04 '.images | to_json' |
			"$PY" -I "$SUPPORT" render-template "$ROOT/desktop/lima.yaml" "$VM_TMP/lima.yaml" "$SELECTED_PORT" "$GUEST_ARCH"; then
			fail "Could not resolve a checked Ubuntu image. Update Lima and retry; no unchecked fallback image was used."
		fi
		limactl start --tty=false --name=haskap --mount-none --timeout=45m "$VM_TMP/lima.yaml" ||
			fail "The VM did not finish starting. Run this launcher again to continue. If its pinned Ubuntu image is no longer available, upgrade Lima first. VM data was kept."
		rm -rf "$VM_TMP"
		trap - EXIT
	else
		# Parse with Lima's own YAML evaluator; never treat grep as a YAML
		# security check. This also catches manually added mounts.
		# GUEST_ARCH is one of the two fixed names above (Lima disables yq's env).
		SAFE="$(limactl template yq "$LIMA_HOME/haskap/lima.yaml" '(.arch == "'"$GUEST_ARCH"'") and (.vmType == "vz") and (((.mounts // []) | length) == 0) and (.ssh.forwardAgent != true) and (.ssh.forwardX11 != true)')" ||
			fail "Lima could not validate the existing haskap VM configuration. Update Lima and retry."
		[ "$SAFE" = true ] ||
			fail "The haskap VM has host mounts, forwarded SSH/X11, or an incompatible architecture. Refusing to start it; keep its data and inspect its Lima configuration."
		if ! limactl template yq "$LIMA_HOME/haskap/lima.yaml" '.images | to_json' |
			"$PY" -I "$SUPPORT" check-images "$GUEST_ARCH"; then
			fail "The existing VM's guest image configuration is not verified. Keep its data and inspect its Lima configuration; nothing was started."
		fi
		# Lima parses and fills its own YAML. The helper validates one app
		# port plus a catch-all ignore and rejects independent socket/static
		# forwards that a dynamic ignore rule would not protect.
		FORWARD_CONFIG="$(limactl template yq "$LIMA_HOME/haskap/lima.yaml" '.portForwards | to_json')" ||
			fail "Lima could not inspect the VM's port forwarding. Update Lima and retry."
		SAVED_PORT="$(printf '%s' "$FORWARD_CONFIG" | "$PY" -I "$SUPPORT" forward-port)" || exit $?
		SELECTED_PORT="${REQUESTED_PORT:-$SAVED_PORT}"
		if [ "$SELECTED_PORT" != "$SAVED_PORT" ]; then
			[ "$VM_STATUS" = Stopped ] ||
				fail "The VM currently forwards port $SAVED_PORT. To change it safely: run ./setup-macos.sh stop, then LIMA_HOME=\"$LIMA_HOME\" limactl stop haskap, then ./setup-macos.sh run --port $SELECTED_PORT. Your data is kept."
			# Edit only a stopped VM, using Lima's own YAML writer. An app
			# container that was not stopped is still refused by desktop.py.
			limactl edit --tty=false haskap --set ".portForwards[0].guestPort = $SELECTED_PORT | .portForwards[0].hostPort = $SELECTED_PORT | .portForwards[0].guestPortRange = [$SELECTED_PORT, $SELECTED_PORT] | .portForwards[0].hostPortRange = [$SELECTED_PORT, $SELECTED_PORT]" ||
				fail "Could not update the stopped VM's app port. Its data was kept."
			UPDATED_CONFIG="$(limactl template yq "$LIMA_HOME/haskap/lima.yaml" '.portForwards | to_json')" ||
				fail "Could not verify the stopped VM's updated app port. Its data was kept."
			UPDATED_PORT="$(printf '%s' "$UPDATED_CONFIG" | "$PY" -I "$SUPPORT" forward-port)" || exit $?
			[ "$UPDATED_PORT" = "$SELECTED_PORT" ] ||
				fail "Lima did not save the requested app port. The VM was left stopped and its data was kept."
		fi
		case "$VM_STATUS" in
			Running) ;;
			Stopped) limactl start --tty=false --timeout=45m haskap ;;
			*) fail "The haskap VM is $VM_STATUS. Check limactl list before retrying." ;;
		esac
	fi
	# Keep a stopped container's recreation on the same single forwarded port
	# even when the user omits --port on subsequent launches.
	set -- "$@" --port "$SELECTED_PORT"
fi

exec "$PY" -I "$ROOT/scripts/desktop.py" --backend lima "$@"
