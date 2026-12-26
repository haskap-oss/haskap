#!/bin/sh
# adapters/_shared/injail/docker_user.sh
# Purpose: The `docker` a jail with Haskap's container daemon runs (harness.runtime.podman_engine:
#   rootless Podman, in which this account is the one id mapped, as root), in front of the pinned
#   Docker CLI ($HASKAP_DOCKER_CLI). Three things are given as a Docker host would have them:
#   * a container started as this account (`--user "$(id -u):$(id -g)"`, as AI-Scientist-v3
#     starts its agents) would ask the runtime for an id the daemon does not have (crun:
#     setresgid: Invalid argument); there, root is this account, so that --user is given as 0:0
#     and the container's files are this account's, as they would be on a Docker host;
#   * a build (`docker build`, `docker image build`, `docker builder build`) is given the run's
#     way out as its proxy, by Docker's own predefined build arguments (HTTP_PROXY, HTTPS_PROXY,
#     their lower-case forms, NO_PROXY: $HASKAP_CONTAINER_PROXY), so its RUN steps reach what
#     the run may reach as its containers do; one the caller gives itself is kept;
#   * a --tmpfs starts empty (notmpcopyup), as Docker's does: Podman copies what the image or a
#     mount has at that place into it, which fills a small one that is there to hide a folder
#     (crun: write: No space left on device). Its options Podman does not know are left out (it
#     refuses the whole container: unknown mount option): uid= and gid=, since every file there
#     is this account's whatever they say (its mode= is kept), and nr_inodes=, whose place its
#     size= and the container's memory limit take.
#   Every other argument, and every other user, is passed unchanged.
#   Run by the name `kind` (linked as `kind` too), it is in front of the pinned kind
#   ($HASKAP_KIND_CLI) instead: `kind create cluster` is given the way out as containers reach it
#   as its proxy (HTTP_PROXY, HTTPS_PROXY, their lower-case forms: $HASKAP_CONTAINER_PROXY), as
#   for kind behind a proxy on a Docker host; kind passes it to its nodes with NO_PROXY extended
#   by the cluster's own network, subnets and node names, so a node reaches its API server
#   directly and the web through the way out (with the jail's own, or none, a node's kubeadm
#   would send its API server's address to the way out). After `kind create cluster`, `kind
#   export kubeconfig` and `kind get kubeconfig` succeed, the kubeconfig's https://127.0.0.1:PORT
#   is made to reach the cluster from the jail too (its API server's port is published on the
#   daemon's loopback, not the jail's): injail/daemon_ports.py listens there and joins it to
#   that port of the daemon's ($HASKAP_DAEMON_PORTS), as kubectl reaches it on a Docker host.
#   Every other kind command, and every argument, is passed unchanged.
# Used by: harness.entries.broker (_daemon_tools: linked as `docker` in the jail's tools folder),
#   adapters/ai_scientist_v3_adapter/shim/haskap_docker.py, tests/entries/test_docker_user.py.

if [ "${0##*/}" = kind ]; then
  kind="${HASKAP_KIND_CLI:?the kind CLI for Haskap is not named}"
  # Its command: the first two arguments that are not options (or a global option's value).
  first=""; second=""; skip=0
  for a do
    if [ "$skip" = 1 ]; then skip=0; continue; fi
    case "$a" in
      -v|--verbosity) skip=1 ;;
      -*) ;;
      *) if [ -z "$first" ]; then first="$a"; elif [ -z "$second" ]; then second="$a"; break; fi ;;
    esac
  done
  if [ "$first $second" = "create cluster" ] && [ -n "${HASKAP_CONTAINER_PROXY:-}" ]; then
    HTTP_PROXY="$HASKAP_CONTAINER_PROXY"; HTTPS_PROXY="$HASKAP_CONTAINER_PROXY"
    http_proxy="$HASKAP_CONTAINER_PROXY"; https_proxy="$HASKAP_CONTAINER_PROXY"
    export HTTP_PROXY HTTPS_PROXY http_proxy https_proxy
  fi
  case "$first $second" in
    "create cluster"|"export kubeconfig"|"get kubeconfig") ;;
    *) exec "$kind" "$@" ;;
  esac
  "$kind" "$@"
  rc=$?
  if [ "$rc" = 0 ] && [ -S "${HASKAP_DAEMON_PORTS:-}" ]; then
    py=/usr/bin/python3
    [ -x "$py" ] || py=$(command -v python3 || true)
    here=$(dirname "$(readlink -f "$0")")
    if [ -n "$py" ] && [ -f "$here/daemon_ports.py" ]; then
      "$py" -I "$here/daemon_ports.py" --label io.x-k8s.kind.cluster </dev/null >/dev/null 2>&1 \
        || true
    fi
  fi
  exit "$rc"
fi

real="${HASKAP_DOCKER_CLI:?the Docker CLI for Haskap is not named}"
me=$(id -u)
mine=$(id -g)
proxy="${HASKAP_CONTAINER_PROXY:-}"

# Returns (prints): 0:0 for this account's own user (its uid, uid:gid, or a name that is it),
#   else the value as given.
mapped() {
  case "$1" in
    "$me"|"$me:$mine"|"$me:") echo "0:0" ;;
    *) echo "$1" ;;
  esac
}

# Returns (prints): the --tmpfs value $1 (path[:options]) to start empty, without the options
#   Podman refuses.
tmpfs() {
  case "$1" in *:*) left="${1#*:}," ;; *) left="" ;; esac
  kept=""
  while [ -n "$left" ]; do
    one="${left%%,*}"; left="${left#*,}"
    case "$one" in nr_inodes=*|uid=*|gid=*|"") ;; *) kept="$kept${kept:+,}$one" ;; esac
  done
  case ",$kept," in
    *,notmpcopyup,*|*,tmpcopyup,*) ;;
    *) kept="$kept${kept:+,}notmpcopyup" ;;
  esac
  printf '%s\n' "${1%%:*}:$kept"
}

# Returns: 0 when the arguments (all of them) give build argument $1 themselves.
gives() {
  want="$1"; shift
  next=0
  for b do
    if [ "$next" = 1 ]; then
      case "$b" in "$want"|"$want"=*) return 0 ;; esac
      next=0; continue
    fi
    case "$b" in
      --build-arg) next=1 ;;
      --build-arg="$want"|--build-arg="$want"=*) return 0 ;;
    esac
  done
  return 1
}

# The subcommand: the first argument that is not a global option (or its value).
sub=""; prev=""; skip=0
for a do
  if [ "$skip" = 1 ]; then skip=0; continue; fi
  case "$a" in
    -H|--host|--config|--context|-c|-l|--log-level|--tlscacert|--tlscert|--tlskey) skip=1 ;;
    -*) ;;
    *)
      if [ -z "$prev" ] && { [ "$a" = image ] || [ "$a" = builder ] || [ "$a" = container ]; }; then
        prev="$a"; continue
      fi
      sub="$a"; break ;;
  esac
done
build=0
if [ "$sub" = build ] && [ "$prev" != container ] && [ -n "$proxy" ]; then build=1; fi

extra=""
if [ "$build" = 1 ]; then
  for k in HTTP_PROXY HTTPS_PROXY http_proxy https_proxy NO_PROXY no_proxy; do
    gives "$k" "$@" || extra="$extra $k"
  done
fi

take=0
done_build=0
for a do
  shift
  if [ "$take" = 1 ]; then
    set -- "$@" "$(mapped "$a")"
    take=0
    continue
  fi
  if [ "$take" = 2 ]; then
    set -- "$@" "$(tmpfs "$a")"
    take=0
    continue
  fi
  case "$a" in
    -u|--user) set -- "$@" "$a"; take=1 ;;
    --tmpfs) set -- "$@" "$a"; take=2 ;;
    --tmpfs=*) set -- "$@" "--tmpfs=$(tmpfs "${a#--tmpfs=}")" ;;
    --user=*) set -- "$@" "--user=$(mapped "${a#--user=}")" ;;
    -u?*) set -- "$@" "-u$(mapped "${a#-u}")" ;;
    *)
      set -- "$@" "$a"
      if [ "$build" = 1 ] && [ "$done_build" = 0 ] && [ "$a" = build ]; then
        done_build=1
        for k in $extra; do
          case "$k" in
            NO_PROXY|no_proxy) set -- "$@" --build-arg "$k=localhost,127.0.0.1" ;;
            *) set -- "$@" --build-arg "$k=$proxy" ;;
          esac
        done
      fi ;;
  esac
done
exec "$real" "$@"
