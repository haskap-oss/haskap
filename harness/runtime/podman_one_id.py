# harness/runtime/podman_one_id.py
# Purpose: The OCI runtime Haskap's container daemon (harness.runtime.podman_engine) is given:
#   the pinned crun behind a step that changes two things in each container's configuration before
#   crun makes it, for every container the daemon starts (a build's RUN steps and a run's
#   containers alike): a change of a file's owner is answered as done (errno 0) and not made, by
#   the container's seccomp filter. In that daemon this account is the only id (mapped to root),
#   so every file there is already owned by the one owner there is, and a real change to any
#   other id can only fail (EINVAL), which would stop what a Docker host runs: Debian's packages
#   give files to their own users and groups as they install (dbus, fontconfig), and programs
#   chown what they make. A container, or a command run in one, that asks for another user (an
#   image's USER, --user) runs as that one owner too, with that user's folder and environment:
#   crun could not become a user this namespace does not have (setresgid: EINVAL). It may then do
#   what the container's own root may (--cap-drop and no-new-privileges hold as ever). A container
#   whose filter is off (--security-opt seccomp=unconfined, --privileged) keeps it off. A kind
#   node (kind's node image: /kind/version and the runc its
#   containerd runs at /usr/local/sbin/runc), which kind starts privileged, gets two things more
#   so Kubernetes' pods start in it: Haskap's runc step (adapters/_shared/injail/kind_runc.sh,
#   copied beside this file as KIND_RUNC_FILE) bound over its runc, and its own runc's folder
#   bound where that step runs it (KIND_REAL: a folder, as runc runs a sealed copy of itself
#   through an overlay of its own folder, which a single file bound there would not show); and a filter of its own answering a change of owner as done,
#   everything else allowed (its containerd unpacks the pods' images, whose files have owners
#   this namespace does not have: "failed to Lchown"; its pods' filters stack on it). The node
#   image itself is unchanged. Standard library only; copied into the daemon's work folder and
#   run by the system python inside its sandbox.
# Used by: harness.runtime.podman_engine (configs: [engine.runtimes]), tests/entries/
#   test_podman_engine.py.
#
#   python3 -I podman_one_id.py REAL_CRUN [crun arguments...]

from __future__ import annotations

import json
import os
import sys

# The calls that change a file's owner.
CHOWN = ("chown", "chown32", "fchown", "fchown32", "fchownat", "lchown", "lchown32")
# Where a kind node image has the runc its containerd runs, and the file that marks a kind node
# image (kind reads it as the node's version).
KIND_RUNC = "/usr/local/sbin/runc"
KIND_MARK = "/kind/version"
# Where the node's own runc's folder is bound for Haskap's runc step (kind_runc.sh runs the
# runc there).
KIND_REAL = "/usr/local/libexec/haskap"
# Haskap's runc step for a kind node, beside this file (podman_engine.configs writes it).
KIND_RUNC_FILE = "kind_runc.sh"


# Returns: OCI configuration ``oci`` with its seccomp filter answering CHOWN as done; unchanged
#   when it has no filter.
def one_id(oci: dict) -> dict:
    seccomp = (oci.get("linux") or {}).get("seccomp")
    if not seccomp:
        return oci
    rules = []
    for rule in seccomp.get("syscalls") or ():
        names = [n for n in rule.get("names") or () if n not in CHOWN]
        if names:
            rules.append({**rule, "names": names})
    rules.append({"names": list(CHOWN), "action": "SCMP_ACT_ERRNO", "errnoRet": 0})
    seccomp["syscalls"] = rules
    return oci


# Returns: OCI process ``process`` (a container's own, or a command's run in one) as the one id
#   there is where it asks for another user or group; unchanged when it asks for none.
def one_user(process: dict) -> dict:
    user = process.get("user") or {}
    if user.get("uid") or user.get("gid"):
        process["user"] = {**{k: v for k, v in user.items() if k != "additionalGids"},
                           "uid": 0, "gid": 0}
    return process


# Returns: OCI configuration ``oci`` (of the container made from bundle folder ``bundle``) given
#   what a kind node needs on this daemon (see the header) when its root is a kind node image's
#   and Haskap's runc step ``step`` (a file here) is given; unchanged otherwise.
def kind_node(oci: dict, bundle: str, step: str) -> dict:
    root = (oci.get("root") or {}).get("path") or ""
    if not root or not step or not os.path.isfile(step):
        return oci
    root = os.path.join(bundle, root)
    if not (os.path.isfile(root + KIND_MARK) and os.path.isfile(root + KIND_RUNC)
            and not os.path.islink(root + KIND_RUNC)):
        return oci
    mounts = oci.setdefault("mounts", [])
    if any(m.get("destination") in (KIND_RUNC, KIND_REAL) for m in mounts):
        return oci
    # Run by the node (whatever mode the file was written with: a machine's agent writes it).
    if os.stat(step).st_mode & 0o555 != 0o555:
        os.chmod(step, 0o755)
    # The node's own runc's folder first (the image's, before the step covers its runc).
    mounts.append({"destination": KIND_REAL, "type": "bind",
                   "source": root + os.path.dirname(KIND_RUNC),
                   "options": ["rbind", "ro", "rprivate"]})
    mounts.append({"destination": KIND_RUNC, "type": "bind", "source": step,
                   "options": ["rbind", "ro", "rprivate"]})
    linux = oci.setdefault("linux", {})
    if not linux.get("seccomp"):
        linux["seccomp"] = {"defaultAction": "SCMP_ACT_ALLOW", "syscalls": [
            {"names": list(CHOWN), "action": "SCMP_ACT_ERRNO", "errnoRet": 0}]}
    return oci


# Returns: The file ``args`` (crun's arguments) read a command to run in a container from, or "".
def process_of(args: list[str]) -> str:
    if "exec" not in args:
        return ""
    for i, a in enumerate(args):
        if a in ("--process", "-p") and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--process="):
            return a.split("=", 1)[1]
    return ""


# Rewrites the JSON file at ``path`` as ``change`` gives it; leaves one it cannot read.
def rewrite(path: str, change) -> None:
    try:
        with open(path, encoding="utf-8") as fh:
            was = json.load(fh)
    except (OSError, ValueError):
        return
    tmp = path + ".haskap"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(change(was), fh)
    os.replace(tmp, path)


# Returns: The bundle folder ``args`` (crun's arguments) creates a container from, or "".
def bundle_of(args: list[str]) -> str:
    if not any(a in ("create", "run") for a in args):
        return ""
    for i, a in enumerate(args):
        if a in ("--bundle", "-b") and i + 1 < len(args):
            return args[i + 1]
        if a.startswith("--bundle="):
            return a.split("=", 1)[1]
    return os.getcwd()


def main(argv: list[str]) -> int:
    real, args = argv[0], argv[1:]
    bundle, command = bundle_of(args), process_of(args)
    if bundle:
        step = os.path.join(os.path.dirname(os.path.abspath(__file__)), KIND_RUNC_FILE)

        def change(oci: dict) -> dict:
            if oci.get("process"):
                oci["process"] = one_user(oci["process"])
            return kind_node(one_id(oci), bundle, step)

        rewrite(os.path.join(bundle, "config.json"), change)
    elif command:
        rewrite(command, one_user)
    os.execv(real, [real, *args])
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
