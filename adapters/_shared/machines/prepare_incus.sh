#!/bin/sh
# adapters/_shared/machines/prepare_incus.sh
# Purpose: Sets a Debian or Ubuntu machine up for Haskap, as root, the same way whether the
#   Ansible playbook beside it runs it on an existing machine or cloud-init runs it on the first
#   boot of a new one (harness/machines/setup.py renders both):
#   1. installs Incus: the distribution's own package where it has one (Debian 13 or later,
#      Ubuntu 24.04 or later), else Zabbly's LTS 7.0 repository, whose signing key must have
#      the pinned fingerprint, and be the only key in its file, before apt trusts it (both are
#      Incus's documented ways);
#      On a machine with an NVIDIA GPU and driver only (nvidia-smi answers, or
#      /proc/driver/nvidia exists): also NVIDIA's container toolkit from its apt repository, the
#      signing key checked against the pinned fingerprint (the only key in its file), the
#      packages at the pinned version, so a step's instance can ask Incus for
#      nvidia.runtime=true and get the driver's libraries;
#   2. initialises it once (incus admin init --minimal) and has its API listen on the loopback
#      alone (127.0.0.1:8443), so it is reached only through an SSH tunnel;
#   3. makes the "haskap" project, restricted: no network device, unprivileged containers,
#      managed disks only, no low-level options; proxy devices (the way home), GPUs, nesting
#      (for the step's sandbox) and snapshots allowed;
#   4. prepares the image steps start from (haskap-base: python3, bubblewrap, xvfb, git and an
#      unprivileged "haskap" user), built once with network in the default project, then
#      copied into the haskap project; its pin of what it holds (PREPARE_PIN, placement.PREPARE's)
#      kept with it as its user.haskap.prepare property, and an image with another pin (one made
#      before git was added) made again and the old one deleted;
#   5. makes the folder the reverse tunnels' ends live in, owned by the SSH user, 0700;
#   6. makes a one-time Incus trust token for Haskap's client certificate, restricted to the
#      haskap project, and writes it with the join code and the machine's facts to the join file
#      (/var/lib/haskap/join-ID.json, 0600, owned by the SSH user) that Haskap reads over SSH
#      once, then removes.
# Usage: prepare_incus.sh JOIN_ID JOIN_CODE SSH_USER ZABBLY_REPOSITORY ZABBLY_KEY_URL
#          ZABBLY_KEY_FINGERPRINT IMAGE [NVIDIA_REPOSITORY NVIDIA_KEY_URL
#          NVIDIA_KEY_FINGERPRINT NVIDIA_TOOLKIT_VERSION]
# Used by: setup_incus.yml (ansible.builtin.script) and the cloud-init snippet (runcmd).
# Running it again is safe: what is done is left as it is, and a new join file is written.
set -eu

JOIN_ID="$1"; JOIN_CODE="$2"; OWNER="$3"; ZREPO="$4"; ZKEY="$5"; ZFPR="$6"; IMAGE="$7"
NVREPO="${8:-}"; NVKEY="${9:-}"; NVFPR="${10:-}"; NVVER="${11:-}"
case "$JOIN_ID" in j-[0-9a-f]*) ;; *) echo "not a join id: $JOIN_ID" >&2; exit 2;; esac
[ "$(id -u)" = 0 ] || { echo "prepare_incus.sh runs as root" >&2; exit 2; }
id "$OWNER" >/dev/null 2>&1 || { echo "no user $OWNER on this machine" >&2; exit 2; }

# Prints the fingerprint of the one key in the key file $1, or nothing when it holds no key,
# more than one (apt trusts every key in a Signed-By file, so a second key beside the pinned
# one would be trusted too) or a secret key. (A primary key's fpr line follows its pub line;
# its subkeys', bound to it by its own signature, are not counted.)
one_key_fpr() {
  gpg --show-keys --with-colons "$1" 2>/dev/null | awk -F: '
    $1 == "pub" || $1 == "sec" { n++; want = 1; next }
    $1 == "fpr" && want { f = $10; want = 0 }
    END { if (n == 1 && f != "") print f }'
}

. /etc/os-release
major="${VERSION_ID%%.*}"
case "$ID" in
  debian) [ "$major" -ge 13 ] && own=1 || own=0 ;;
  ubuntu) [ "$major" -ge 24 ] && own=1 || own=0 ;;
  *) echo "Haskap sets up Incus on Debian or Ubuntu; this is $ID" >&2; exit 3 ;;
esac
export DEBIAN_FRONTEND=noninteractive

if ! command -v incus >/dev/null 2>&1; then
  apt-get update -q
  if [ "$own" = 0 ]; then
    apt-get install -y -q curl gpg ca-certificates
    mkdir -p /etc/apt/keyrings
    curl -fsSL "$ZKEY" -o /etc/apt/keyrings/zabbly.asc.new
    got="$(one_key_fpr /etc/apt/keyrings/zabbly.asc.new)"
    if [ "$got" != "$ZFPR" ]; then
      rm -f /etc/apt/keyrings/zabbly.asc.new
      echo "Zabbly's signing key is not the pinned one alone (${got:-not one key});" \
           "nothing was installed" >&2
      exit 4
    fi
    mv /etc/apt/keyrings/zabbly.asc.new /etc/apt/keyrings/zabbly.asc
    cat > /etc/apt/sources.list.d/zabbly-incus-lts-7.0.sources <<EOF
Enabled: yes
Types: deb
URIs: $ZREPO
Suites: $VERSION_CODENAME
Components: main
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/zabbly.asc
EOF
    apt-get update -q
  fi
  apt-get install -y -q incus
fi

# NVIDIA's container toolkit, only where there is an NVIDIA GPU with its driver loaded. A host
# without one is left exactly as it was. The join file says whether the toolkit is there.
nvidia_runtime=false
if { command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; } \
   || [ -e /proc/driver/nvidia/version ]; then
  if [ -z "$NVREPO" ] || [ -z "$NVKEY" ] || [ -z "$NVFPR" ] || [ -z "$NVVER" ]; then
    echo "NVIDIA GPU found, but no pinned container toolkit was given; its GPU stays unused" >&2
  else
    if ! command -v curl >/dev/null 2>&1 || ! command -v gpg >/dev/null 2>&1; then
      apt-get update -q
      apt-get install -y -q curl gpg ca-certificates
    fi
    mkdir -p /etc/apt/keyrings
    curl -fsSL "$NVKEY" -o /etc/apt/keyrings/nvidia-container-toolkit.asc.new
    got="$(one_key_fpr /etc/apt/keyrings/nvidia-container-toolkit.asc.new)"
    if [ "$got" != "$NVFPR" ]; then
      rm -f /etc/apt/keyrings/nvidia-container-toolkit.asc.new
      echo "NVIDIA's signing key is not the pinned one alone (${got:-not one key});" \
           "its toolkit was not installed" >&2
      exit 6
    fi
    mv /etc/apt/keyrings/nvidia-container-toolkit.asc.new \
       /etc/apt/keyrings/nvidia-container-toolkit.asc
    # (Its repository is flat, one folder per architecture: $(ARCH) is this machine's.)
    arch="$(dpkg --print-architecture)"
    cat > /etc/apt/sources.list.d/nvidia-container-toolkit.sources <<EOF
Enabled: yes
Types: deb
URIs: $(printf '%s' "$NVREPO" | sed "s/\$(ARCH)/$arch/g")
Suites: /
Architectures: $arch
Signed-By: /etc/apt/keyrings/nvidia-container-toolkit.asc
EOF
    apt-get update -q
    apt-get install -y -q "nvidia-container-toolkit=$NVVER" \
      "nvidia-container-toolkit-base=$NVVER" "libnvidia-container-tools=$NVVER" \
      "libnvidia-container1=$NVVER"
    command -v nvidia-ctk >/dev/null 2>&1 || { echo "nvidia-ctk is missing" >&2; exit 7; }
    nvidia_runtime=true
  fi
fi

if [ -z "$(incus storage list --format csv 2>/dev/null)" ]; then
  incus admin init --minimal
fi
incus config set core.https_address 127.0.0.1:8443
incus config set core.remote_token_expiry 7d

if ! incus project show haskap >/dev/null 2>&1; then
  incus project create haskap \
    -c features.images=true -c features.profiles=true -c features.storage.volumes=true \
    -c restricted=true -c restricted.devices.nic=block -c restricted.devices.disk=managed \
    -c restricted.containers.privilege=unprivileged -c restricted.containers.nesting=allow \
    -c restricted.containers.lowlevel=block -c restricted.virtual-machines.lowlevel=block \
    -c restricted.devices.proxy=allow -c restricted.devices.gpu=allow \
    -c restricted.snapshots=allow
  pool="$(incus storage list --format csv | head -n 1 | cut -d, -f1)"
  incus profile device add default root disk path=/ pool="$pool" --project haskap
fi

# The pin of what haskap-base holds: harness.machines.placement.PREPARE_PIN, the same for
# this PC's image (tests/machines/test_machines.py checks they agree).
PREPARE_PIN="45aa82b1baa96488"
have="$(incus image get-property haskap-base user.haskap.prepare --project haskap 2>/dev/null \
  || true)"
if [ "$have" != "$PREPARE_PIN" ]; then
  old="$(incus image info haskap-base --project haskap 2>/dev/null \
    | sed -n 's/^Fingerprint: *//p' || true)"
  # What an attempt that stopped part way left (set -e ends it at the failing command): its
  # build instance and its build image, so running the script again starts clean.
  for left in $(incus list --format csv --columns n 2>/dev/null | grep '^hx-base-' || true); do
    incus delete --force "$left"
  done
  incus image delete haskap-base-build 2>/dev/null || true
  b="hx-base-$(date +%s)"
  incus launch "$IMAGE" "$b"
  i=0
  until incus exec "$b" -- sh -c 'getent hosts deb.debian.org >/dev/null'; do
    i=$((i + 1)); [ "$i" -gt 120 ] && { incus delete --force "$b"; exit 5; }; sleep 1
  done
  incus exec "$b" -- sh -c 'apt-get update -q && DEBIAN_FRONTEND=noninteractive \
    apt-get install -y -q --no-install-recommends python3 bubblewrap xvfb ca-certificates \
    git nftables iproute2 && apt-get clean && useradd -m -u 1000 -s /bin/sh haskap'
  incus stop "$b"
  incus publish "$b" --alias haskap-base-build user.haskap.prepare="$PREPARE_PIN"
  # Copied into the haskap project, then haskap-base pointed at it: the distributions' Incus
  # 6.0 LTS (Debian 13, Ubuntu 24.04) has no `image copy --reuse`, and --alias fails while the
  # older image holds the name.
  new="$(incus image info haskap-base-build | sed -n 's/^Fingerprint: *//p')"
  [ -n "$new" ] || { echo "the built image has no fingerprint" >&2; exit 5; }
  incus image copy haskap-base-build local: --target-project haskap
  incus image alias delete haskap-base --project haskap 2>/dev/null || true
  incus image alias create haskap-base "$new" --project haskap
  incus image set-property haskap-base user.haskap.prepare "$PREPARE_PIN" --project haskap
  incus image delete haskap-base-build
  incus delete "$b"
  if [ -n "$old" ] && [ "$old" != "$new" ]; then
    incus image delete "$old" --project haskap || true
  fi
fi

install -d -m 0755 -o root -g root /var/lib/haskap
install -d -m 0700 -o "$OWNER" /var/lib/haskap/tunnels

token="$(incus config trust add "haskap-$JOIN_ID" --projects haskap --restricted --quiet)"
gpu=""
if [ -e /dev/nvidia0 ]; then gpu="NVIDIA"; elif [ -e /dev/dri/renderD128 ]; then gpu="DRI"; fi
mem=$(awk '/^MemTotal:/ {print int($2 / 1024)}' /proc/meminfo)
umask 077
f="/var/lib/haskap/join-$JOIN_ID.json"
printf '{"join": "%s", "code": "%s", "token": "%s", "cpus": %s, "memory_mb": %s, "gpu": "%s", "nvidia_runtime": %s, "os": "%s", "incus": "%s", "tunnels": "/var/lib/haskap/tunnels"}\n' \
  "$JOIN_ID" "$JOIN_CODE" "$token" "$(nproc)" "$mem" "$gpu" "$nvidia_runtime" "$PRETTY_NAME" \
  "$(incus version | awk -F': ' '/^Server version/ {print $2}')" > "$f.new"
chown "$OWNER" "$f.new"
mv "$f.new" "$f"
echo "Haskap's join file is ready: $f"
