# tests/support/readguard.py
# Purpose: Holds the person's own data out of the test suite's sight (not only out of its reach) with a mount namespace.
# Used by: scripts/run_tests.py and tests/conftest.py (start pytest through `command`),
#   tests/infra/test_read_guard.py, tests/infra/test_read_guard_listing.py; the launcher runs as
#   `python -I -S readguard.py SPEC`, then `--` and ARGV.
# tests/support/realhome.py refuses and reports changes to the person's Haskap places; it does not
# stop reads. Without this guard a test, a stand-in or a child process following a path that a
# record or an exported variable named could open the real haskap-data, a live instance's run
# records (~/haskap-live*), the provider CLIs' sign-ins (~/.codex, ~/.claude...) or the person's
# credentials.
# So every pytest process the runner starts (scripts/run_tests.py), and a plain pytest
# (tests/conftest.py starts itself again through this), runs in a mount namespace of its own in
# which the person's home directory is an empty tmpfs of its own. Only what the suite needs is bound
# back into it: the checkout (read-write; it may live under the home directory), the virtual
# environment's interpreter (read-only, with the symbolic links that lead to it), the run's
# temporary root and caches when they are there. The home is hidden whole, not file by file: a
# program on the host that replaces a file there (written beside it, then renamed over it, as
# Claude Code does with ~/.claude.json) changes nothing inside, where a mount on the file itself
# would stay on the old one and let the new one show. What a program writes there (the agent SDK's
# ~/.openhands) stays in the namespace, and goes with it.
# The person's places outside the home directory, or inside what is bound back
# (<checkout>/haskap-data, XDG folders kept elsewhere), are empty read-only tmpfs mounts
# (directories) or /dev/null (files), as are all of them when the home directory itself holds
# something the suite needs and cannot be hidden. The pinned toolchains ./setup.sh installed under
# <checkout>/haskap-data/toolchains are bound back, read-only. Only the places `plan` names are
# hidden: Haskap's own folders, HOME_SECRETS, harness.runtime.sandbox.secret_paths and other mounts
# of the same filesystems; every other path on the host stays readable.
# The launcher imports only the standard library and tests/support/mounts.py (itself
# standard library only). It unshares a user and a mount namespace (the user stays
# itself: its uid and gid map to themselves), makes the mounts with mount(2) while it holds the
# namespace's capabilities, takes its working directory again through them, closes inherited
# descriptors that reach a hidden place, and executes ARGV, which loses the capabilities: no test
# can unmount a mask, and one made in a nested namespace is locked by the kernel. Not bubblewrap:
# what bubblewrap starts may not create the namespaces the agents' sandbox needs (the bwrap
# AppArmor profile), and the suite starts that sandbox in many tests.
# Inside, `verify` checks the masks positively (the home directory is the tmpfs the launcher
# mounted there; each other place is a tmpfs or /dev/null mounted exactly there, holding only what
# was bound back), and `exposed` checks that the provider sign-ins and credentials under the
# account's home directory are absent or empty, whatever the spec says; the session refuses to
# start otherwise.

from __future__ import annotations

import json
import os
import sys

ENV = "HASKAP_TEST_READGUARD"          # the spec, as JSON, set for the processes inside
# The provider CLIs' own homes and the person's credentials, under the home
# directory (harness.runtime.sandbox.secret_paths names the rest).
HOME_SECRETS = (".codex", ".claude", ".claude.json", ".claude.json.backup", ".kimi", ".config/kimi",
                ".local/share/kimi", ".zai", ".ssh", ".git-credentials", ".config/gh",
                ".config/git/credentials", ".netrc", ".docker/config.json", ".gnupg",
                ".local/share/keyrings", ".aws", ".config/gcloud", ".azure", ".npmrc", ".pypirc",
                ".config/openai", ".anthropic", ".config/claude", ".cache/claude", ".cache/claude-cli-nodejs",
                ".cache/codex")
HOME_TAG = "haskap-readguard-home"     # the source of the home's tmpfs: this one, not any tmpfs
XDG_BASES = ((None, ""), ("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
             ("XDG_STATE_HOME", ".local/state"), ("XDG_CACHE_HOME", ".cache"))


# `p` made absolute with ~ expanded and links resolved.
def _real(p) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(p))))


# Whether `path` is `root` or lies under it.
def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# The account's home directory (pwd), not $HOME, which a test or a shell may point elsewhere.
def _account_home() -> str:
    import pwd

    return pwd.getpwuid(os.getuid()).pw_dir


# The symbolic links met on the way to `path`, component by component, as (link, target), each link
# named by a path without links in it (at most 40).
def _symlinks(path: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    parts = [p for p in os.path.abspath(path).split("/") if p]
    cur = "/"
    while parts and len(out) < 40:
        name = parts.pop(0)
        if name in (".", ""):
            continue
        if name == "..":
            cur = os.path.dirname(cur)
            continue
        nxt = os.path.join(cur, name)
        if not os.path.islink(nxt):
            cur = nxt
            continue
        target = os.readlink(nxt)
        out.append((nxt, target))
        parts[:0] = [p for p in target.split("/") if p]
        if target.startswith("/"):
            cur = "/"
    return out


# ---------------------------------------------------------------- outside: what is hidden

# Decodes the octal escapes of a mountinfo field.
def _unescape(text: str) -> str:
    import re

    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


# (device, root within it, mount point) of each mount, in order, from `mountinfo` or this process's
# /proc/self/mountinfo; [] when unreadable.
def _host_mounts(mountinfo: str | None = None) -> list[tuple[str, str, str]]:
    if mountinfo is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
                mountinfo = f.read()
        except OSError:
            return []
    out = []
    for line in mountinfo.splitlines():
        parts = line.partition(" - ")[0].split()
        if len(parts) > 4:
            out.append((parts[2], _unescape(parts[3]), _unescape(parts[4])))
    return out


# The mount `path` is reached through: the deepest mount point above it, the last mounted there.
def _holder(path: str, mounts: list[tuple[str, str, str]]):
    best = None
    for m in mounts:
        if _within(path, m[2]) and (best is None or len(m[2]) >= len(best[2])):
            best = m
    return best


# Where else what `path` holds is reached by name: the same filesystem mounted again (a bind mount
# of /home elsewhere, a subvolume mounted twice). Each is the path at which the other mount shows
# `path`, or that mount's own point where it shows only a part of it.
def other_views(path: str, mounts: list[tuple[str, str, str]] | None = None) -> list[str]:
    mounts = _host_mounts() if mounts is None else mounts
    held = _holder(path, mounts)
    if held is None:
        return []
    dev, root, point = held
    inner = os.path.normpath(os.path.join(root, os.path.relpath(path, point)))
    out: list[str] = []
    for m in mounts:
        if m is held or m[0] != dev:
            continue
        if _within(inner, m[1]):
            alt = os.path.normpath(os.path.join(m[2], os.path.relpath(inner, m[1])))
        elif _within(m[1], inner):
            alt = m[2]
        else:
            continue
        if alt != path and _holder(alt, mounts) is m and alt not in out:
            out.append(alt)
    return out


# Works out the spec the launcher applies.
# Returns: {"home", "home_keep", "links", "dirs", "files", "keep"}: the home directory hidden whole,
#   the folders bound back into it ([path, "rw" or "ro"]: the checkout and `writable` read-write, the
#   folders holding what is `needed` read-only, `keep` read-only) and the symbolic links on the way
#   to them, made again; then the places hidden outside it or inside what was bound back (existing
#   ones only, resolved, none inside another) and what is bound back read-only inside those.
# A place holding something `needed` is never hidden: a home directory that does is not hidden
# whole (home is then ""), and its places are hidden one by one. Where the filesystem holding a
# hidden place is mounted again elsewhere, the place seen there is hidden too (other_views;
# `mounts`: the mount table, this process's by default). With `environ` None, the process
# environment is read and sandbox.secret_paths added.
def plan(*, checkout: str, needed: list[str], keep: list[str], environ=None, home: str | None = None,
         writable: list[str] = (), mounts: list[tuple[str, str, str]] | None = None) -> dict:
    from harness.runtime.legacy_names import LEGACY, NEW

    env = os.environ if environ is None else environ
    home = _real(home or _account_home())
    names = (NEW, LEGACY)                # Haskap's own folders, by name, and their earlier name
    cands = [os.path.join(checkout, "haskap-data")]
    for name in ("HASKAP_HOME", "HASKAP_DATA_HOME"):
        value = (env.get(name) or "").strip()
        if value:
            cands.append(value if os.path.isabs(value) else os.path.join(checkout, value))
    bases = []
    for var, default in XDG_BASES:
        bases.append(os.path.join(home, default) if default else home)
        if var and env.get(var):
            bases.append(env[var])
    for base in dict.fromkeys(bases):
        try:
            entries = os.listdir(base)
        except OSError:
            continue
        cands += [os.path.join(base, n) for n in entries if n.startswith(names)]
    cands += [os.path.join(home, rel) for rel in HOME_SECRETS]
    if environ is None:
        # Where this environment keeps Haskap's own secrets (outside the
        # places above when it names others): named to be hidden, which test
        # mode allows (harness.paths.reference_only).
        from harness.paths import reference_only
        from harness.runtime.sandbox import secret_paths

        with reference_only():
            cands += [str(p) for p in secret_paths()]
    raw = [str(n) for n in (checkout, *writable, *needed) if n]
    need = [_real(n) for n in raw]
    rw = [_real(w) for w in (checkout, *writable) if w]
    kept_all = [_real(k) for k in keep if k and os.path.isdir(k)]
    # The home directory, whole, unless it holds (or is) something needed.
    home_keep: list[list[str]] = []
    links: list[list[str]] = []
    if os.path.isdir(home) and not any(_within(home, n) for n in need):
        inside = [(n, "rw" if n in rw else "ro") for n in need if _within(n, home) and os.path.exists(n)]
        inside += [(k, "ro") for k in kept_all if _within(k, home)]
        inside = [(n if os.path.isdir(n) else os.path.dirname(n), mode) for n, mode in inside]
        for n, mode in sorted(dict(sorted(inside, key=lambda x: x[1] == "rw")).items(), key=lambda x: len(x[0])):
            if not any(_within(n, k) for k, _ in home_keep):
                home_keep.append([n, mode])
        for r in (*raw, *keep):
            for link, target in _symlinks(r):
                if (_within(link, home) and link != home and [link, target] not in links
                        and not any(_within(link, k) for k, _ in home_keep)):
                    links.append([link, target])
    else:
        home = ""
    bound = [k for k, _ in home_keep]

    # Whether `r` is under the hidden home and outside what is bound back.
    def hidden_already(r: str) -> bool:     # under the hidden home, outside what is bound back
        return bool(home) and _within(r, home) and not any(_within(r, k) for k in bound)

    # The same places reached by another name: another mount of the
    # filesystem holding them (`other_views`), each hidden as they are.
    shown_twice = [*([home] if home else []), *(
        _real(c) for c in cands if os.path.lexists(c) and not hidden_already(_real(c)))]
    for place in shown_twice:
        cands += other_views(place, mounts)
    dirs: list[str] = []
    files: list[str] = []
    for c in cands:
        if not os.path.lexists(c):
            continue
        r = _real(c)
        if not os.path.exists(r) or any(_within(n, r) for n in need) or hidden_already(r):
            continue
        (dirs if os.path.isdir(r) else files).append(r)
    dirs = sorted(set(dirs), key=len)
    dirs = [d for i, d in enumerate(dirs) if not any(_within(d, o) for o in dirs[:i])]
    files = sorted({f for f in files if not any(_within(f, d) for d in dirs)})
    kept = sorted({k for k in kept_all if not hidden_already(k)
                   and any(_within(k, d) and k != d for d in dirs)})
    return {"home": home, "home_keep": home_keep, "links": links, "dirs": dirs, "files": files,
            "keep": kept}


# The git folders of a checkout that is a linked worktree (its .git a file, "gitdir: <path>"): its
# own folder under the main repository's .git/worktrees/ and that repository's .git (its
# "commondir"), which git reads to answer anything about the checkout (git check-ignore, git
# ls-files). They lie outside the checkout, under the hidden home; a checkout whose .git is a
# folder of its own needs nothing more.
# Returns: those folders, resolved; [] for any other checkout.
def git_dirs(checkout: str) -> list[str]:
    try:
        with open(os.path.join(checkout, ".git"), encoding="utf-8") as fh:
            line = fh.readline().strip()
    except OSError:
        return []                       # a folder (IsADirectoryError) or none
    if not line.startswith("gitdir:"):
        return []
    gitdir = line.split(":", 1)[1].strip()
    gitdir = _real(gitdir if os.path.isabs(gitdir) else os.path.join(checkout, gitdir))
    out = [gitdir]
    try:
        with open(os.path.join(gitdir, "commondir"), encoding="utf-8") as fh:
            common = fh.readline().strip()
    except OSError:
        return out
    common = _real(common if os.path.isabs(common) else os.path.join(gitdir, common))
    return [common] if _within(gitdir, common) else [*out, common]


# The plan for this checkout and this process's environment: the interpreter needed (and a linked
# worktree's git folders, git_dirs), read-only; the temporary roots and caches writable, the
# toolchains it found (tests.support.claude_fixture.toolchains_root) kept.
def host_plan(checkout: str, *, tmp: str = "") -> dict:
    from tests.support.claude_fixture import toolchains_root

    writable = [tmp, os.environ.get("HASKAP_TEST_TMP", ""), os.environ.get("HASKAP_TEST_CACHE", ""),
                os.environ.get("TMPDIR", ""), "/tmp"]
    needed = [sys.prefix, sys.base_prefix, sys.executable, os.path.dirname(_real(sys.executable)),
              *git_dirs(checkout)]
    return plan(checkout=checkout, needed=needed, writable=writable, keep=[str(toolchains_root())])


# `argv` started in the guarded namespace: this file run by the interpreter with -I -S and the spec.
def command(argv: list[str], spec: dict) -> list[str]:
    return [sys.executable, "-I", "-S", os.path.abspath(__file__), json.dumps(spec), "--", *argv]


# Whether this computer can make the namespace (a /bin/true probe).
# Returns: "" when it can, else why not.
def usable() -> str:
    import subprocess

    if not sys.platform.startswith("linux") or not hasattr(os, "unshare"):
        return "the read guard needs Linux namespaces (Python 3.12's os.unshare)"
    probe = subprocess.run(command(["/bin/true"], {"dirs": [], "files": [], "keep": []}),
                           capture_output=True, text=True, check=False, timeout=30)
    return "" if probe.returncode == 0 else (probe.stderr.strip() or "the namespace could not be made")


# ---------------------------------------------------------------- inside: is it so?

# Checks the session: verify of the spec it was started with, then of the person's places named
# again now (their account's home directory, not $HOME, which a test may point elsewhere, and the
# checkout's data), and exposed. A spec exported by hand that leaves one out does not pass.
# Returns: the problems found; empty when the session is guarded.
def started_problems(checkout: str, *, home: str | None = None) -> list[str]:
    problems = verify()
    if problems:
        return problems
    home = home or _account_home()
    spec = json.loads(os.environ[ENV])
    bound = spec.get("home_keep", [])
    again = plan(checkout=checkout, needed=[sys.prefix, sys.base_prefix, sys.executable,
                                            *(k for k, mode in bound if mode == "ro")],
                 writable=[k for k, mode in bound if mode == "rw"], keep=spec.get("keep", []),
                 environ={}, home=home)
    return verify(again) + exposed(home)


# The provider sign-ins and credentials under `home` that can be read here: each must be absent or
# empty, whatever a spec bound back.
# Returns: one problem per readable, non-empty place.
def exposed(home: str) -> list[str]:
    out = []
    for rel in HOME_SECRETS:
        p = os.path.join(home, rel)
        try:
            shown = os.listdir(p) if os.path.isdir(p) else os.path.getsize(p)
        except OSError:
            continue                    # absent (or unreadable): nothing to read
        if shown:
            out.append(f"{p} is not masked")
    return out


# (mount point, filesystem type, source) of each mount, in order; [] when unreadable.
def _mount_lines() -> list[tuple[str, str, str]]:
    import re

    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        left, _, right = line.partition(" - ")
        parts, fields = left.split(), right.split()
        if len(parts) > 4:
            point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[4])
            out.append((point, (fields or [""])[0], fields[1] if len(fields) > 1 else ""))
    return out


# Mount point to filesystem type (the last mount at a point wins).
def _mounts() -> dict[str, str]:
    return {point: fstype for point, fstype, _ in _mount_lines()}


# Mount point to its source (the last mount at a point wins).
def _sources() -> dict[str, str]:
    return {point: source for point, _, source in _mount_lines()}


# The id of the mount `path` is reached through (the same file is reached through a mount and
# through what it hides alike: only this tells them apart); "" when it cannot be opened.
def _mount_id(path: str) -> str:
    try:
        fd = os.open(path, os.O_PATH | getattr(os, "O_BINARY", 0))
    except OSError:
        return ""
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as f:
            return next((ln.split()[1] for ln in f if ln.startswith("mnt_id:")), "")
    except OSError:
        return ""
    finally:
        os.close(fd)


# What of the spec's places is still visible here (the spec from HASKAP_TEST_READGUARD unless
# given).
# Returns: empty when the home directory is the namespace's own tmpfs (by its source) with what was
#   bound back in it, the working directory is seen through the masks, and every other place is
#   masked (a read-only tmpfs holding only what was bound back, or a /dev/null mount on a file);
#   otherwise one problem per place.
def verify(spec: dict | None = None) -> list[str]:
    if spec is None:
        try:
            spec = json.loads(os.environ.get(ENV) or "")
        except ValueError:
            return ["not started in the read guard's namespace"]
    mounts = _mounts()
    problems = []
    home = spec.get("home") or ""
    if home:
        # The home's own tmpfs (a home directory kept on a tmpfs is not it),
        # and the way to what was bound back.
        if _sources().get(home) != HOME_TAG:
            problems.append(f"{home} is not masked")
        for path in [k for k, _ in spec.get("home_keep", [])] + [link for link, _ in spec.get("links", [])]:
            if not os.path.lexists(path):
                problems.append(f"{path} was not bound back")
    if _mount_id(".") != _mount_id(os.getcwd()):
        problems.append(f"the working directory {os.getcwd()} is not the one seen through the masks")
    for d in spec.get("dirs", []):
        if mounts.get(d) != "tmpfs":
            problems.append(f"{d} is not masked")
            continue
        try:
            names = set(os.listdir(d))
        except OSError as exc:
            problems.append(f"{d}: {exc}")
            continue
        allowed = {os.path.relpath(k, d).split("/")[0] for k in spec.get("keep", []) if _within(k, d)}
        if names - allowed:
            problems.append(f"{d} shows {sorted(names - allowed)[:3]}")
        if os.access(d, os.W_OK):
            problems.append(f"{d} is writable")
    for f in spec.get("files", []):
        try:
            if f not in mounts or os.path.getsize(f):
                problems.append(f"{f} is not masked")
        except OSError:
            continue                    # gone: nothing to read
    return problems


# ---------------------------------------------------------------- the launcher

# The mount id an open descriptor is on, or "".
def _fd_mount(fd: int) -> str:
    try:
        with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as f:
            return next((ln.split()[1] for ln in f if ln.startswith("mnt_id:")), "")
    except OSError:
        return ""


# Closes each open descriptor (past stdin, stdout and stderr) on a place in `hidden` that is not
# reached through its mask: opened before the masks were made, it reads what they hide.
# Returns: the descriptors closed.
def _close_ways_in(hidden: list[str]) -> list[int]:
    closed = []
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd < 3:
            continue
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        place = target.removesuffix(" (deleted)")
        if not any(_within(place, h) for h in hidden if h):
            continue
        if target != place or _fd_mount(fd) != _mount_id(place):
            try:
                os.close(fd)
                closed.append(fd)
            except OSError:
                pass
    return closed


# Enters the new user and mount namespaces, makes the private mounts the spec names, takes the
# working directory again, closes inherited ways into hidden places, exports the spec in
# HASKAP_TEST_READGUARD and executes `argv` in place of this process.
# Errors: OSError (from tests/support/mounts.py's error helper) when a mount fails; os.execv does not return.
def _launch(spec: dict, argv: list[str]) -> None:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from tests.support import mounts as pm

    uid, gid = os.getuid(), os.getgid()
    cwd = os.getcwd()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="utf-8") as f:
            f.write(text)
    # Nothing made here reaches the host's namespace.
    if pm._libc.mount(b"none", b"/", None, pm._MS_REC | (1 << 18), None) != 0:   # MS_PRIVATE
        raise pm._err("making the mounts private")
    keep = {k: os.open(k, os.O_PATH | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)) for k in spec.get("keep", [])}
    home = spec.get("home") or ""
    if home:
        # The home directory, whole: what is bound back is opened first, as it is now.
        back = [(k, mode, os.open(k, os.O_PATH | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)))
                for k, mode in spec.get("home_keep", [])]
        if pm._libc.mount(HOME_TAG.encode(), home.encode(), b"tmpfs", pm._MS_NOSUID | pm._MS_NODEV,
                          b"mode=0700,size=256m") != 0:
            raise pm._err(f"masking {home}")
        for k, mode, fd in back:
            os.makedirs(k, exist_ok=True)
            if pm._libc.mount(f"/proc/self/fd/{fd}".encode(), k.encode(), None,
                              pm._MS_BIND | pm._MS_REC, None) != 0:
                raise pm._err(f"binding {k} back")
            if mode != "rw":
                pm._read_only(k, recursive=True)
            os.close(fd)
        for link, target in spec.get("links", []):
            os.makedirs(os.path.dirname(link), exist_ok=True)
            os.symlink(target, link)
    for d in spec.get("dirs", []):
        if pm._libc.mount(b"tmpfs", d.encode(), b"tmpfs", pm._MS_NOSUID | pm._MS_NODEV,
                          b"mode=0755,size=64k") != 0:
            raise pm._err(f"masking {d}")
    for k, fd in keep.items():
        os.makedirs(k, exist_ok=True)
        if pm._libc.mount(f"/proc/self/fd/{fd}".encode(), k.encode(), None,
                          pm._MS_BIND | pm._MS_REC, None) != 0:
            raise pm._err(f"binding {k} back")
        pm._read_only(k, recursive=True)
        os.close(fd)
    for d in spec.get("dirs", []):
        pm._read_only(d, recursive=False)
    for f in spec.get("files", []):
        if pm._libc.mount(b"/dev/null", f.encode(), None, pm._MS_BIND, None) != 0:
            raise pm._err(f"masking {f}")
        pm._read_only(f, recursive=False)
    # The working directory was taken before the mounts, on what they now
    # hide: taken again by its name, it is the one seen through them.
    try:
        os.chdir(cwd)
    except OSError:
        os.chdir("/")
    # So was every descriptor this process was handed open: one on a hidden
    # place still reaches what the mask hides (`openat`, /proc/self/fd/N).
    _close_ways_in([home, *spec.get("dirs", []), *spec.get("files", [])] if home else
                   [*spec.get("dirs", []), *spec.get("files", [])])
    os.environ[ENV] = json.dumps(spec)
    os.execv(argv[0], argv)


if __name__ == "__main__":
    if len(sys.argv) < 4 or sys.argv[2] != "--":
        sys.exit("usage: readguard.py SPEC -- ARGV...")
    try:
        _launch(json.loads(sys.argv[1]), sys.argv[3:])
    except OSError as exc:
        sys.exit(f"readguard: {exc}")
