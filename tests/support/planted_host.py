# tests/support/planted_host.py
# Purpose: Runs a command on a "host" with files planted where a test cannot write.
# Used by: tests/security/test_host_places.py and tests/security/test_snap_and_path.py (each runs
#   this file by path); test_host_places.py plants test_agent_home.py's and test_credential_dirs.py's
#   files with it.
# Files are planted where SPEC names (the tests use /opt, /srv, /mnt and /run), and in another
# person's home directory. Standard
# library only, plus the mount helpers in tests/support/mounts.py (as
# tests/support/readguard.py). It unshares a user and a mount namespace (the user stays itself)
# and, in it alone:
# * mounts an empty tmpfs on each directory named in `planted` and writes the files given for it
#   (one that holds this checkout or the command's Python keeps its entries, bound back, with the
#   files planted beside them);
# * replaces /home by a tmpfs holding every entry /home had (each bound back, with whatever is
#   mounted under it) and the `homes` given, each with its files: another person's home directory
#   beside the real ones;
# * replaces the account's own home directory (from pwd, whatever $HOME says) the same way, with
#   `account_home`'s files planted beside its entries: the person's files at the path where they
#   really keep them;
# * makes the symbolic links given in `links` (on a tmpfs unless that directory is planted too);
# * makes a directory named in `planted` or `links` that does not exist (a container has no
#   /run/user or /run/secrets) the same way: its deepest existing parent, other than /, is
#   replaced by a tmpfs holding every entry it had, bound back, and the new directory.
# Nothing reaches the host's namespace. The command is then executed in place of this process.
#     python planted_host.py SPEC -- ARGV...
#     SPEC: {"planted": {"/opt": {"rel/path": "text"}}, "homes": {"name": {"rel": "text"}},
#            "account_home": {"rel": "text"}, "links": {"/snap": {"bin/x": "/usr/bin/snap"}}}

from __future__ import annotations

import json
import os
import sys
import tempfile


# Writes each relative path's text under `root`, creating directories.
def _write(root: str, files: dict) -> None:
    for rel, text in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)


# Enters the new user and mount namespaces, plants what `spec` asks for and executes `argv`.
# Errors: OSError (from tests/support/mounts.py's error helper) when a mount fails; os.execv does not return.
def _launch(spec: dict, argv: list[str]) -> None:
    checkout = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.path.insert(0, checkout)
    from tests.support import mounts as pm

    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"),
                       ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
            f.write(text)
    if pm._libc.mount(b"none", b"/", None, pm._MS_REC | (1 << 18), None) != 0:   # MS_PRIVATE
        raise pm._err("making the mounts private")

    # Mounts a small private tmpfs on `d`.
    def tmpfs(d: str) -> None:
        if pm._libc.mount(b"tmpfs", d.encode(), b"tmpfs", pm._MS_NOSUID | pm._MS_NODEV,
                          b"mode=0755,size=1m") != 0:
            raise pm._err(f"mounting a tmpfs on {d}")

    # Replaces `where` by a tmpfs with its entries bound back and `files` and `dirs` (name to files)
    # planted beside them.
    def beside(where: str, files: dict, dirs: dict) -> None:
        stage = tempfile.mkdtemp(prefix="planted-homes-")
        tmpfs(stage)
        for entry in os.listdir(where):
            if entry in dirs or entry in {r.split("/")[0] for r in files}:
                continue
            if os.path.isdir(os.path.join(where, entry)):
                os.mkdir(os.path.join(stage, entry))
            else:
                open(os.path.join(stage, entry), "w", encoding="utf-8").close()
            if pm._libc.mount(os.path.join(where, entry).encode(),
                              os.path.join(stage, entry).encode(), None,
                              pm._MS_BIND | pm._MS_REC, None) != 0:
                raise pm._err(f"binding {where}/{entry} back")
        for name, sub_files in dirs.items():
            os.mkdir(os.path.join(stage, name), 0o755)
            _write(os.path.join(stage, name), sub_files)
        _write(stage, files)
        if pm._libc.mount(stage.encode(), where.encode(), None, pm._MS_BIND | pm._MS_REC, None) != 0:
            raise pm._err(f"showing the planted {where}")

    # Makes directory `d` exist where this computer has none (a container has no /run/user or
    # /run/secrets): its deepest existing parent is replaced (beside) with the missing
    # component added, then the rest is made on that tmpfs.
    def ensure(d: str) -> None:
        if os.path.isdir(d):
            return
        parent = os.path.dirname(d)
        while not os.path.exists(parent):
            parent = os.path.dirname(parent)
        if parent == "/":
            raise FileNotFoundError(f"{d} does not exist and is not made beside the root")
        first = os.path.relpath(d, parent).split(os.sep)[0]
        beside(parent, {}, {first: {}})
        os.makedirs(d, exist_ok=True)

    # What the command needs to start: the checkout and the Python it runs. A planted
    # directory holding one of them (the desktop app's backend has its checkout at
    # /opt/haskap) keeps its entries, bound back, with the files planted beside them.
    needed = [os.path.realpath(p) for p in (checkout, argv[0], sys.executable)]

    for d, files in spec.get("planted", {}).items():
        ensure(d)
        real = os.path.realpath(d)
        if any(n == real or n.startswith(real.rstrip("/") + "/") for n in needed):
            beside(d, files, {})
            continue
        tmpfs(d)
        _write(d, files)
    # Symbolic links planted the same way: a snap's layout (/snap/bin/<tool>
    # -> /usr/bin/snap).
    for d, links in spec.get("links", {}).items():
        if d not in spec.get("planted", {}):
            ensure(d)
            tmpfs(d)
        for rel, target in links.items():
            os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
            os.symlink(target, os.path.join(d, rel))
    mine = spec.get("account_home") or {}
    if mine:
        import pwd

        beside(os.path.realpath(pwd.getpwuid(uid).pw_dir), mine, {})
    homes = spec.get("homes") or {}
    if homes:
        beside("/home", {}, homes)
    os.execv(argv[0], argv)


if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        sys.exit("usage: planted_host.py SPEC -- ARGV...")
    try:
        _launch(json.loads(sys.argv[1]), sys.argv[3:])
    except OSError as exc:
        sys.exit(f"planted_host: {exc}")
