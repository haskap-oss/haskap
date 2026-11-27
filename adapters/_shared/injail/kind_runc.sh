#!/bin/sh
# adapters/_shared/injail/kind_runc.sh
# Purpose: The runc a kind node's containerd runs on Haskap's container daemon
#   (harness.runtime.podman_engine: rootless Podman in a user namespace with this account's one
#   id mapped, as root). harness.runtime.podman_one_id binds it over the node image's own
#   /usr/local/sbin/runc, and that runc's folder at /usr/local/libexec/haskap, where this runs
#   it (the upstream node image is run unchanged: two bind mounts). Before the node's runc makes a Kubernetes pod's container (`create`, `run`:
#   the bundle's config.json) or runs a process in one (`exec --process FILE`), two things the
#   one id cannot give are changed in that file, as runc's own rootless specs have them:
#   * /dev/pts is mounted without its gid= option (containerd's specs give gid=5, the tty
#     group, which this namespace does not have: "error mounting devpts ... gid=5: invalid
#     argument"); its terminals are then the one group's, the only group there is;
#   * the process runs as 0:0, this account (a pod's user, as the pause image's 65535, is an id
#     this namespace does not have: "cannot setgid to unmapped gid"), as Haskap's docker shim
#     gives this account's own --user (injail/docker_user.sh); every file there is this
#     account's already.
#   The file is containerd's compact JSON; nothing else in it changes. Every argument is passed
#   unchanged. POSIX sh and sed only (every kind node image has them).
# Used by: harness.runtime.podman_one_id (bound into each kind node), harness.runtime.
#   podman_engine (configs: written beside it), tests/entries/test_podman_engine.py.

real="${HASKAP_KIND_REAL_RUNC:-/usr/local/libexec/haskap/runc}"
spec=""; prev=""; make=0
for a do
  case "$prev" in
    --bundle|-b) spec="$a/config.json" ;;
    --process|-p) spec="$a" ;;
  esac
  case "$a" in
    --bundle=*) spec="${a#--bundle=}/config.json" ;;
    --process=*) spec="${a#--process=}" ;;
    create|run) make=1 ;;
  esac
  prev="$a"
done
if [ -z "$spec" ] && [ "$make" = 1 ]; then spec=config.json; fi
if [ -n "$spec" ] && [ -f "$spec" ]; then
  sed -i \
    -e 's/\("type":"devpts"[^]]*\),"gid=[0-9]*"/\1/g' \
    -e 's/\("type":"devpts"[^]]*\[\)"gid=[0-9]*",\{0,1\}/\1/g' \
    -e 's/"user":{"uid":[0-9]*,"gid":[0-9]*/"user":{"uid":0,"gid":0/' \
    -e 's/"additionalGids":\[[0-9,]*\]/"additionalGids":[0]/' \
    "$spec" || true
fi
exec "$real" "$@"
