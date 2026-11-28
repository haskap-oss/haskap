#!/bin/sh
# adapters/_shared/machines/prepare_ssh.sh
# Purpose: Sets a Debian or Ubuntu machine up for Haskap without Incus, as root (the Ansible
#   playbook beside it, setup_ssh.yml, runs it): each step runs there in the same bubblewrap
#   sandbox as on the person's own computer, as a user of its own:
#   1. refuses a machine systemd did not boot (a Docker container, such as RunPod's,
#      Vast.ai's or Modal's): a step's memory limit is a systemd user scope, and such a container
#      usually refuses the user namespaces bubblewrap needs too;
#   2. installs what a step's sandbox needs from the distribution: python3, bubblewrap, xvfb, git,
#      CA certificates, and dbus-user-session (the user manager's bus that sets a scope's limit);
#   3. makes the unprivileged user steps run as (no password, no sudo, in no group but its own);
#      a user of that name that already exists is used only when it is unprivileged too;
#   4. lets the person's SSH keys (the public keys their SSH agent holds) log in as that user;
#   5. keeps that user's systemd manager running between logins (loginctl enable-linger), so a
#      step's memory and process limit is a scope there.
#   Nothing else is changed: no sysctl, no AppArmor profile, no sandbox setting is weakened.
# Usage: prepare_ssh.sh STEPS_USER KEYS_BASE64
# Used by: setup_ssh.yml (ansible.builtin.script).
# Running it again is safe: what is done is left as it is, and the keys are written again.
set -eu

STEPS="$1"; KEYS="$2"
case "$STEPS" in haskap-*) ;; *) echo "not Haskap's user name: $STEPS" >&2; exit 2;; esac
[ "$(id -u)" = 0 ] || { echo "prepare_ssh.sh runs as root" >&2; exit 2; }

pid1="$(cat /proc/1/comm 2>/dev/null || true)"
if [ ! -d /run/systemd/system ]; then
  echo "This machine's first process is ${pid1:-unknown}, not systemd, so it is a container" \
       "(as RunPod, Vast.ai and Modal give), not a machine Haskap can run steps on" >&2
  exit 6
fi

. /etc/os-release
case "$ID" in
  debian|ubuntu) ;;
  *) echo "Haskap sets up Debian or Ubuntu machines; this is $ID" >&2; exit 3 ;;
esac
export DEBIAN_FRONTEND=noninteractive
need=""
for pkg in python3 bubblewrap xvfb ca-certificates git dbus-user-session; do
  dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "ok installed" || need="$need $pkg"
done
if [ -n "$need" ]; then
  apt-get update -q
  # shellcheck disable=SC2086
  apt-get install -y -q --no-install-recommends $need
fi

if id "$STEPS" >/dev/null 2>&1; then
  [ "$(id -u "$STEPS")" != 0 ] || { echo "$STEPS is root here" >&2; exit 7; }
  for g in $(id -nG "$STEPS"); do
    case "$g" in
      "$STEPS") ;;
      *) echo "$STEPS is in the group $g here; Haskap's user must be in none but its own" >&2
         exit 7 ;;
    esac
  done
else
  useradd -m -U -s /bin/sh "$STEPS"
fi
passwd -l "$STEPS" >/dev/null
home="$(getent passwd "$STEPS" | cut -d: -f6)"
install -d -m 0700 -o "$STEPS" -g "$STEPS" "$home/.ssh"
umask 077
printf %s "$KEYS" | base64 -d | grep -E '^(ssh-|ecdsa-|sk-)' > "$home/.ssh/authorized_keys.new" \
  || { rm -f "$home/.ssh/authorized_keys.new"; echo "no SSH key was given" >&2; exit 2; }
chown "$STEPS:$STEPS" "$home/.ssh/authorized_keys.new"
mv "$home/.ssh/authorized_keys.new" "$home/.ssh/authorized_keys"

loginctl enable-linger "$STEPS"
systemctl start "user@$(id -u "$STEPS").service"
echo "Haskap's user $STEPS is ready"
