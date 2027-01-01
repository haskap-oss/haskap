# harness/runtime/host_git.py
# Purpose: The one way the harness runs git: its own binary, dangerous settings pinned off, confined in agent-writable repositories.
# Used by: adapters.bandit_adapter.runner, harness.checks.efficacy,
#   harness.checks.remeasure, harness.checks.repo_target, harness.config and 21 other modules.
# The one way the harness runs git. Repositories it touches can hold content it did not
# write (the working copy and its worktrees are agent-writable; a managed clone holds what
# GitHub has), and git run there can execute that content through PATH, hooks, or config
# naming a command (fsmonitor, external diff, credential helper, filters, merge drivers,
# signing programs). Pinning keys off is only a denylist, so the boundary is by whose
# repository it is. run_confined and run_confined_bytes: an agent-writable repository; git
# runs under confine.py (Landlock: writes only beneath the paths the caller names, reads only
# the repository, what the caller names and the system's programs, no network, no key or token
# in its environment), so whatever the repository makes git run is limited the same way. run and out:
# a repository whose config the harness wrote; they do not neutralise filters, drivers or
# signing settings, so they must not be used in an agent-writable repository. A commit
# leaves an agent-writable repository by a fetch into a harness-owned one (git_ops.freeze,
# cleanroom); tests/security/test_git_boundary.py checks that git-upload-pack runs nothing
# the served repository's config names. Both paths: Haskap's own git where setup built one
# (harness.runtime.own_git), else git from the harness's own PATH, at least MIN_VERSION,
# SAFE_CONFIG on the command line, inherited GIT_* variables removed except _KEEP, no
# global or system config, no lazy fetch, no terminal prompt. Callers add DIFF_FLAGS to
# every diff they read.

from __future__ import annotations

import contextlib
import os
import re
import secrets
import select
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO

from harness.runtime.run_env import subprocess_env

# Pinned on every call (-c overrides repository config): no hooks, no fsmonitor, no
# external diff, no credential helper, plain ssh. Submodules are never diffed or
# summarised by a child git (diff.submodule=diff starts `git diff` in the submodule
# without the caller's DIFF_FLAGS, so a diff driver command the submodule's own config
# names would run). file:// is allowed for the local fetches and clones between the
# harness's own repositories. Filters, merge drivers and signing programs are not
# covered here; see the module comment.
SAFE_CONFIG = (
    "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
    "-c", "diff.external=", "-c", "credential.helper=", "-c", "core.sshCommand=ssh",
    "-c", "diff.submodule=short", "-c", "status.submoduleSummary=false",
    "-c", "protocol.file.allow=always",
    # A file is taken for unchanged only when all the system says of it is as it was: an agent's own settings could
    # have git pass by one as long as before with its old time put back.
    "-c", "core.trustctime=true", "-c", "core.checkStat=default", "-c", "core.ignoreStat=false",
)

# Flags for every diff whose text is read, hashed or shown.
DIFF_FLAGS = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--default-prefix")

# `git hash-object -t tree /dev/null`: attributes read from here are none.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


# What stands before the command that compares two commits (diff, diff-tree). No .gitattributes counts, neither one of the
# change nor the person's: one there could have git say of a file only that it differs. (--attr-source is git's since 2.41,
# before MIN_VERSION. What a repository's own info/attributes and settings still make git call binary is read by
# harness.runtime.changed.) And a path is written as it is, not in git's own way for one that holds an é, which no rule
# about paths knows.
AS_IT_IS = (f"--attr-source={EMPTY_TREE}", "-c", f"core.attributesFile={os.devnull}", "-c", "core.quotePath=false")


# Identity is a GIT_* setting the harness means to pass on (the sandbox sets
# it so commits work without ~/.gitconfig), and so are the user's own CA
# bundle settings. Everything else (GIT_DIR, GIT_EXEC_PATH,
# GIT_SSH_COMMAND, GIT_CONFIG_*) could send git elsewhere.
_KEEP = frozenset({"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                   "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                   "GIT_SSL_CAINFO", "GIT_SSL_CAPATH"})

# No global or system config, either. The user's ~/.gitconfig is not
# agent-writable, but it can still reroute what the harness does:
# `url.<x>.insteadOf` and `pushInsteadOf` rewrite even an explicit push URL,
# so the approved commit could go to a remote nobody named; `http.extraHeader`
# adds headers to the authenticated push; `http.proxy` sends it through a
# proxy. The harness's git takes its settings from the command line and the
# repository it is in, and a proxy from the ordinary https_proxy variables.
# Nor a lazy fetch: a repository an agent wrote can declare itself a partial
# clone whose "promisor" remote names a command, which git would run to fetch
# any object missing there. Haskap never relies on one.
_ISOLATED = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_NO_LAZY_FETCH": "1"}


# Each mechanism above, and the first git release that has it. A git older
# than the newest of them would run without one (an older git ignores
# GIT_NO_LAZY_FETCH, reads ~/.gitconfig past GIT_CONFIG_GLOBAL, or takes
# core.fsmonitor=false for the name of a hook to run), so it is not run at
# all (``version_problem``). Sources: docs/reference/security.md, "Git".
MECHANISMS = (
    ((2, 9, 0), "core.hooksPath, and an empty credential.helper clearing the helpers"),
    ((2, 12, 0), "protocol.<name>.allow"),
    ((2, 32, 0), "GIT_CONFIG_GLOBAL (no global config read)"),
    ((2, 36, 0), "core.fsmonitor=false read as off, not as a hook's name"),
    ((2, 45, 0), "GIT_NO_LAZY_FETCH (no promisor command run for a missing object)"),
    ((2, 45, 1), ("upload-pack refusing a lazy fetch, and local clones checked for "
                  "ownership (CVE-2024-32004)")),
)
MIN_VERSION = max(v for v, _ in MECHANISMS)
_versions: dict[tuple, tuple[int, ...] | None] = {}


# Raised when the git found is missing a protection Haskap relies on (too old or of
# unknown version); nothing was run.
class GitUnsafe(RuntimeError):
    pass


# Reads the version of the git binary at path.
# Returns: The version as a tuple of ints, or None when the file is missing or the output
#   does not match "git version X.Y[.Z]".
# Side effects: Runs path --version in /, with a minimal environment and no global or
#   system config; caches the answer per (path, device, inode, mtime, size) in _versions.
def _version_of(path: str) -> tuple[int, ...] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
    if key not in _versions:
        try:
            said = subprocess.run([path, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=30, check=False, cwd="/", stdin=subprocess.DEVNULL,
                                  env={"PATH": "/usr/bin:/bin", "LC_ALL": "C",
                                       **_ISOLATED}).stdout
        except (OSError, subprocess.SubprocessError):
            said = ""
        m = re.match(r"git version (\d+)\.(\d+)(?:\.(\d+))?", said.strip())
        _versions[key] = tuple(int(x or 0) for x in m.groups()) if m else None
    return _versions[key]


# Returns: The version the git at path reports, as text ("2.43.0"), or "" when it says none.
# Side effects: May run git --version through _version_of.
def version_text(path: str) -> str:
    return ".".join(map(str, _version_of(path) or ()))


# Says why the harness's git (or the one at path) cannot be run.
# Returns: "" when it is MIN_VERSION or later; otherwise a sentence naming the missing
#   protections, an unknown version, or "git is not installed".
# Side effects: May run git --version through _version_of.
def version_problem(path: str | None = None) -> str:
    try:
        path = path or _found()
    except FileNotFoundError:
        return "git is not installed"
    have = _version_of(path)
    need = ".".join(map(str, MIN_VERSION))
    if have is None:
        return (f"{path} did not say which version of git it is, and git {need} or later is "
                "needed")
    if have >= MIN_VERSION:
        return ""
    missing = "; ".join(why for v, why in MECHANISMS if have < v)
    from harness import desktop_host

    if desktop_host.kind() is not None:
        # The desktop image builds its own git; a rebuild repairs it (harness.desktop_host).
        return desktop_host.say("", "rebuild",
                                f"git {'.'.join(map(str, have))} ({path}) is older than {need}, "
                                f"which Haskap needs so that nothing a repository says can run a "
                                f"command: it lacks {missing}")
    return (f"git {'.'.join(map(str, have))} ({path}) is older than {need}, which Haskap needs "
            f"so that nothing a repository says can run a command: it lacks {missing}. "
            "Run ./setup.sh, which builds Haskap's own git where this one is too old, or "
            f"install git {need} or later")


# Returns {"GIT_ALLOW_PROTOCOL": "file"} in a local-only process (HASKAP_LOCAL_ONLY: the
# test suite, the demo), else {}. With it, git itself refuses any URL that is not file://.
def _transport_limits() -> dict[str, str]:
    from harness.paths import local_only

    return {"GIT_ALLOW_PROTOCOL": "file"} if local_only() else {}


# Raised by out (and by callers' own wrappers) when a git command exits non-zero.
class GitError(RuntimeError):
    pass


# Returns the git Haskap runs: its own build when installed (harness.runtime.own_git: setup
# builds one only where the git on PATH is older than MIN_VERSION), else the git on the
# harness's own PATH (os.environ, never a repository's). On Windows a Git for Windows on PATH
# that is MIN_VERSION or later comes before Haskap's own MinGit, which setup installs only where
# there is none: it has the bash and tools a Bun build's scripts run in
# (harness.entries.install._windows_build_shell), which MinGit has not. Either is
# version-checked by git_binary.
# Errors: FileNotFoundError when there is none.
def _found() -> str:
    from harness.runtime import own_git

    own = own_git.binary()
    if own is not None and sys.platform == "win32":
        try:
            system = on_path()
        except FileNotFoundError:
            system = ""
        if system and not version_problem(system):
            return system
    return str(own) if own is not None else on_path()


# Returns the path of git on the harness's own PATH (os.environ, never a repository's).
# Errors: FileNotFoundError when there is none.
def on_path() -> str:
    found = shutil.which("git", path=os.environ.get("PATH", ""))
    if not found:
        raise FileNotFoundError("git is not installed")
    if sys.platform == "darwin" and Path(found).resolve() == Path("/usr/bin/git"):
        # /usr/bin/git is Apple's developer-tool selector. It writes an xcrun
        # cache outside a confined call's declared paths. Use the real installed
        # tool instead; git_binary still checks its normal minimum version.
        actual = Path("/Library/Developer/CommandLineTools/usr/bin/git")
        if actual.is_file() and os.access(actual, os.X_OK):
            return str(actual)
    return found


# Returns the git to run: the one on the harness's PATH, checked against MIN_VERSION.
# Errors: FileNotFoundError when there is no git; GitUnsafe when it is too old or its version
#   is unknown. The command the caller wanted is not run in either case.
# Side effects: May run git --version (cached).
def git_binary() -> str:
    found = _found()
    why = version_problem(found)
    if why:
        raise GitUnsafe(f"Haskap will not run git: {why}.")
    return found


# Returns env without any GIT_* variable except the identity and CA settings in _KEEP.
def _without_git_vars(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if not k.startswith("GIT_") or k in _KEEP}


FROZEN_SUFFIX = ".frozen"


# Makes frozen candidate ``repo`` (git_ops.freeze) readable again: only the harness writes it, but an agent
# process can still change the modes of what it can reach, which would make git fail to read it. Any other
# repository is left alone. Side effects: harness.record.reclaim.restore_tree.
def within_reach(repo: Path | str) -> None:
    if str(repo).endswith(FROZEN_SUFFIX):
        from harness.record.reclaim import restore_tree

        restore_tree(repo, root=Path(repo).parent)


# Returns: ``got``, a git's whose output was read as bytes, with it as text: UTF-8, what is none of it replaced, and every
#   other character as git gave it. (Python's own way to read a program's text makes a line feed of a lone carriage return:
#   what follows one in a file an agent wrote would be no line of the patch any more, and pass by whoever reads its lines.)
def as_text(got: subprocess.CompletedProcess) -> subprocess.CompletedProcess:
    got.stdout, got.stderr = (x.decode("utf-8", "replace") for x in (got.stdout, got.stderr))
    return got


# Returns: The environment of a git with Haskap's own rights (see run).
def _own_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    return {**_without_git_vars(subprocess_env()), "GIT_TERMINAL_PROMPT": "0", **_ISOLATED, **_transport_limits(),
            **(extra_env or {})}


# Runs git -C repo with SAFE_CONFIG pinned, for a repository whose config the harness wrote.
# Inputs: extra_env is added last (it may set GIT_* variables); binary=True returns stdout
#   and stderr as bytes, for a caller that writes file content back unchanged; input is given
#   to git on its standard input (bytes with binary).
# Returns: The CompletedProcess. Text is as as_text has it, so every reader of the same
#   diff decodes it the same way. A non-zero exit is not raised.
# Errors: FileNotFoundError, GitUnsafe through git_binary; subprocess.TimeoutExpired after
#   timeout seconds.
# Side effects: Starts git (unconfined, with the harness's authority). For a path ending in
#   FROZEN_SUFFIX, first restores file modes under it (harness.record.reclaim.restore_tree).
# The environment is subprocess_env() without GIT_* variables (except _KEEP), with
# GIT_TERMINAL_PROMPT=0, _ISOLATED and, in a local-only process, file:// as the only transport.
def run(repo: Path | str, *args: str, extra_env: dict[str, str] | None = None, timeout: int = 600,
        binary: bool = False, input: bytes | str | None = None) -> subprocess.CompletedProcess:
    within_reach(repo)
    got = subprocess.run(
        [git_binary(), "-C", str(repo), *SAFE_CONFIG, *args],
        capture_output=True, check=False, timeout=timeout, input=input.encode() if isinstance(input, str) else input,
        env=_own_env(extra_env))
    return got if binary else as_text(got)


# Linux: the folders of "/" that hold the system's own programs and settings, which git and a program a
# repository names (git-lfs in /usr/bin) need. Every other folder of "/" is kept from them.
_SYSTEM = frozenset({"bin", "etc", "lib", "lib32", "lib64", "libx32", "nix", "opt", "proc", "sbin",
                     "snap", "sys", "usr"})
# Devices confine gives every program, of no use to git: other programs' shared memory, and the terminals.
_NO_DEVICES = ("/dev/shm", "/dev/pts", "/dev/ptmx", "/dev/tty")


# Returns: The folders the git at ``git`` is installed in, where they are not the system's: a git under the
#   person's home (or Homebrew's) needs its own parts, and only them where its folder holds the home itself.
def _git_places(git: str) -> list[str]:
    out = []
    home = os.path.realpath(Path.home())
    for at in dict.fromkeys((os.path.abspath(git), os.path.realpath(git))):
        prefix = os.path.dirname(os.path.dirname(at))
        if prefix == "/" or prefix.split("/")[1] in _SYSTEM:
            continue
        if home == prefix or home.startswith(prefix + "/"):
            out += [at, *(os.path.join(prefix, *part) for part in (("libexec", "git-core"), ("share", "git-core")))]
        else:
            out.append(prefix)
    return out


# What a git in ``repo`` (and whatever that repository makes it start) may not read, and what it may.
# Inputs: readable and hidden are the caller's own; persons says the repository is the person's own.
# Returns: (hidden, readable) for confine.command.
# A repository an agent wrote names programs (filters, textconv, drivers), and what they print is put into
# files, diffs and commits that agents and the person's reviewers read. So on Linux they read only the
# repository, what the caller names, the system, the toolchains, and what git and confine need themselves; on
# macOS and Windows confine denies every other read of its own accord. The person's own list of ignored files
# (and attributes) counts in every repository, as git has it. A folder the caller names is read where it
# leads: it must be one no agent can put a link at.
def _reads(repo: Path | str, git: str, readable: Sequence[Path | str], hidden: Sequence[Path | str],
           persons: bool) -> tuple[list[str], list[str]]:
    from harness.runtime import own_git

    may = [str(Path(repo).resolve()), *(str(p) for p in readable), *own_git.read_roots()]
    if sys.platform != "linux":
        return [str(p) for p in hidden], may
    if persons and not hidden:
        return [], []
    from harness.runtime import confine, confined_driver, sandbox, toolchains

    try:
        tops = [f"/{n}" for n in os.listdir("/") if n not in _SYSTEM and not os.path.islink(f"/{n}")]
    except OSError:
        tops = ["/home", "/root", "/run", "/tmp", "/var", "/mnt", "/media", "/srv"]
    kept_out = [*tops, *_NO_DEVICES, *confined_driver.scope(), *map(str, sandbox.secret_paths()),
                *(str(p) for p in hidden)]
    settings = Path.home() / ".config" / "git"
    may += [*_git_places(git), str(toolchains.install_root()), str(confine.CONFINE_PY.parent),
            sys.prefix, sys.base_prefix, str(settings / "ignore"), str(settings / "attributes")]
    return list(dict.fromkeys(kept_out)), [p for p in dict.fromkeys(may) if os.path.exists(p)]


# Returns: The environment of a confined git: what confine passes on to any untrusted program and nothing else,
#   so no key, token or socket of the person's is in it, not even in the process that confines it.
def _confined_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    from harness.runtime import confine

    env = subprocess_env()
    if sys.platform == "linux":
        env = confine.untrusted_environment(env)
    return {**_without_git_vars(env), "GIT_TERMINAL_PROMPT": "0", **_ISOLATED, **_transport_limits(),
            **(extra_env or {})}


# Returns: The folders outside itself that the files of repository ``root`` send git to: a .git that points elsewhere,
#   a git folder shared with others, borrowed objects.
def _sent_to(root: Path) -> list[str]:
    asked = [os.path.realpath(root / ".git")] if (root / ".git").is_symlink() else []
    return asked + _named(root, ((".git", ""), (".git/commondir", ".git"),
                                 (".git/objects/info/alternates", ".git/objects"), ("objects/info/alternates", "objects")))


# The files of a git folder that name others it keeps parts of itself in, each with the folder its lines start from.
_GIT_FOLDERS = (("commondir", ""), ("objects/info/alternates", "objects"))


# Returns: The folders that the ``files`` ([(file, the folder its lines start from)]) in ``root`` name.
def _named(root: Path, files: Sequence[tuple[str, str]]) -> list[str]:
    from harness.runtime import anchored

    asked = []
    for rel, base in files:
        try:
            text = os.fsdecode(anchored.read_bytes(root, rel, 65536) or b"")
        except (OSError, ValueError):
            continue
        asked += [os.path.realpath(root / base / line.removeprefix("gitdir:").strip())
                  for line in text.splitlines()[:20] if line.strip() and "\0" not in line]
    return asked


# Returns: Whether ``place`` is in one of the folders ``given``.
def _within(place: str, given: Sequence[str]) -> bool:
    return any(place == g or place.startswith(g.rstrip(os.sep) + os.sep) for g in given)


# Returns: Words for a git that failed in ``repo`` whose own files send it to a folder it was not given (a .git that
#   points elsewhere, borrowed objects); "" when they do not. ``may`` is what it was given.
def _sent_elsewhere(repo: Path | str, may: Sequence[Path | str]) -> str:
    root = Path(repo).resolve()
    given = [os.path.realpath(p) for p in (root, *may)]
    for place in _sent_to(root):
        if not _within(place, given):
            return (f"\nThis repository keeps a part of itself in {place}, outside its own folder, and Haskap lets "
                    "git read only the working copy itself.\n")
    return ""


# What git reads by itself in every folder of a working copy; what it reads at the top of a git folder (HEAD, FETCH_HEAD and
# the like are in capitals), and the folders in one that it reads files of.
_IN_FOLDERS = frozenset({".git", ".gitignore", ".gitattributes", ".gitmodules", ".mailmap"})
_GIT_FILES = re.compile(r"[A-Z_]+|index|config|config\.worktree|packed-refs|commondir|gitdir|shallow")
_GIT_PARTS = frozenset({"branches", "info", "logs", "modules", "objects", "rebase-apply", "rebase-merge", "refs", "reftable",
                        "remotes", "sequencer", "worktrees"})


# Returns: Whether what stands at ``place`` (a link followed only with ``links``) is a named pipe.
def _is_pipe(place: str, links: bool = True) -> bool:
    with contextlib.suppress(OSError, ValueError):
        return stat.S_ISFIFO(os.stat(place, follow_symlinks=links).st_mode)
    return False


# Returns: Where a named pipe stands that git opens in ``repo`` or in a folder ``repo`` sends it to (of ``may``), or "":
#   what it reads in a git folder, .gitignore, .gitattributes and the like in every folder, and what a config names. git
#   waits at one for as long as nobody writes to it. None is opened here, and no link leads out of those folders.
def _pipe_at(repo: Path | str, may: Sequence[Path | str]) -> str:
    root = Path(repo).resolve()
    given = [os.path.realpath(p) for p in (root, *may)]
    tops = [(str(root), not os.path.lexists(root / ".git"))]
    tops += [(place, True) for place in _sent_to(root) if _within(place, given)]
    seen = set()
    for top, its in tops:               # (Grows by the folders that links in a git folder lead to.)
        if (top, its) in seen:
            continue
        seen.add((top, its))
        if its:
            tops += [(place, True) for place in _named(Path(top), _GIT_FOLDERS) if _within(place, given)]
        for at, folders, files in os.walk(top):
            parts = [p for p in at[len(top):].split(os.sep) if p]
            gits = its or ".git" in parts
            inner = parts if its else parts[parts.index(".git") + 1:] if gits else []
            for name in folders if gits else ():
                if os.path.islink(os.path.join(at, name)):
                    place = os.path.realpath(os.path.join(at, name))
                    tops += [(place, True)] if _within(place, given) else []
            for name in files:
                # (A folder a link leads to may be any part of a git folder: all in it counts.)
                read = (its or not _GIT_PARTS.isdisjoint(inner) or not inner and _GIT_FILES.fullmatch(name)
                        ) if gits else name in _IN_FOLDERS
                # (In a git folder git goes where a link leads; it reads no .gitignore that is one.)
                if read and _is_pipe(os.path.join(at, name), links=gits):
                    return os.path.join(at, name)
    gits = [Path(top) if its else Path(top) / ".git" for top, its in sorted(seen)]
    return _pipe_in_config([g for g in gits if g.is_dir()], root, given)


# Returns: The named pipe that a config of the git folders ``gits``, or one it includes, names (a list of ignored files or
#   attributes, another config), or "". ``given``: the folders git was given. Git itself reads the configs out, from what
#   was read of them here, so nothing is waited for.
def _pipe_in_config(gits: Sequence[Path], root: Path, given: Sequence[str]) -> str:
    from harness.runtime import anchored

    files = [str(g / name) for g in gits for name in ("config", "config.worktree")]
    for n, file in enumerate(files):    # (Grows by what they include.)
        if n >= 30:
            break
        at = os.path.realpath(file)
        try:
            text = anchored.read_bytes(os.path.dirname(at), os.path.basename(at), 1 << 20) if _within(at, given) else None
        except (OSError, ValueError):
            continue
        listed = run("/", "config", "--file", "-", "--no-includes", "--list", "-z", binary=True, input=text).stdout if text else b""
        for key, _, value in (os.fsdecode(x).partition("\n") for x in listed.split(b"\0")):
            for folder in (os.path.dirname(at), str(root)):
                place = os.path.join(folder, value)
                if value and _is_pipe(place) and _within(os.path.realpath(place), given):
                    return place
            if value and key.startswith(("include.", "includeif.")):
                files.append(os.path.join(os.path.dirname(at), value))
    return ""


# Ends ``git`` with everything it started: asked first, so that a git takes its lock files (.git/index.lock) away with it
# and the next one can run, then whatever is left at once.
def _ended(git: subprocess.Popen) -> None:
    from harness.runtime import switchgate

    left = switchgate.ask_to_end(git)
    switchgate.kill_tree(git)
    for pid, start in left.items():     # (One whose parent was gone before it.)
        switchgate._kill_same(pid, start)


# Returns: What tells whether anything ``git`` started did something between two looks: each of its threads with the time
#   it had a processor and all else the system says of it. None where the system does not say (any but Linux).
def _did(git: subprocess.Popen) -> dict[str, bytes] | None:
    from harness.runtime import switchgate

    if sys.platform != "linux":
        return None
    out = {}
    # (Not what confines it, which looks around now and then.)
    for pid in switchgate.below(git.pid) or [git.pid]:
        for said in (*Path(f"/proc/{pid}/task").glob("*/stat"), *Path(f"/proc/{pid}/task").glob("*/schedstat")):
            with contextlib.suppress(OSError):
                out[str(said)] = said.read_bytes()
    return out


# How long a git may run before Haskap looks whether a pipe holds it up; each look waits twice as long as the last.
# (Looking first would cost every git in a big project a walk of all its folders, and miss a pipe made meanwhile.)
LOOK_AFTER_S = 2.0
# How long a git beside a pipe must have done nothing at all to be one that waits at it.
STILL_S = 1.0


# Watches one confined git in ``repo`` that may read ``may`` for a named pipe the repository holds (_pipe_at) and git waits at.
# ``wait`` is how long after the last look the next one is due.
class _Watch:

    def __init__(self, repo, may) -> None:
        self.repo, self.may = repo, may
        self.wait = self._look = LOOK_AFTER_S
        self._at, self._was = "", None

    # Returns: The words that say where the pipe is that ``git`` waits at; "" for a git at work, as far as is known. ``late``:
    #   its time is over. ``told``: what it printed has not been read yet, so that it may wait for that.
    def held_up(self, git: subprocess.Popen, late: bool, told: bool = False) -> str:
        if self._at and not told and (late or _did(git) == self._was):
            return f"{self._at} is a named pipe, and git would wait at it without an end. Delete it, then try again."
        if not late:
            # (A pipe alone says little: git may never come to it, or be at work elsewhere for long.)
            self._at = "" if self._at else _pipe_at(self.repo, self.may)
            if self._at:
                self._was, self.wait = _did(git), STILL_S
            else:
                self._look *= 2
                self.wait = self._look
        return ""


# The most memory one git in an agent's repository may have of its own: a quarter of this computer's, within these.
LEAST_MEMORY, MOST_MEMORY = 1 << 30, 4 << 30


# Holds ``git``, just started in a repository an agent wrote, and all it starts to that much memory each: a file there that has
# no end (a link to /dev/zero, a hole of terabytes) would be read until this computer has none left. (What git maps of the
# repository's own packs does not count. Linux alone can set it for another program.)
def _hold_to_memory(git: subprocess.Popen) -> None:
    if sys.platform != "linux":
        return
    import resource

    most = min(max(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 4, LEAST_MEMORY), MOST_MEMORY)
    # (ProcessLookupError: it has ended already.)
    with contextlib.suppress(OSError, ValueError):
        resource.prlimit(git.pid, resource.RLIMIT_DATA, (most, most))


# Runs ``argv``, a confined git in ``repo`` that may read ``may``, in _confined_env as subprocess.run does, but ends one
# that waits at a named pipe the repository holds (_Watch). ``persons``: as run_confined's; any other is held to some memory.
# Returns: Its CompletedProcess, its output as bytes; for one ended so, git's own code for a failure, and stderr says where the pipe is.
# Errors: subprocess.TimeoutExpired after ``timeout`` seconds.
def _run_past_pipes(argv, repo, may, extra_env=None, *, timeout: float, persons: bool = False, **how) -> subprocess.CompletedProcess:
    ends, watch = time.monotonic() + timeout, _Watch(repo, may)
    with subprocess.Popen(argv, env=_confined_env(extra_env), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, **how) as git:
        if not persons:
            _hold_to_memory(git)
        while True:
            try:
                out, err = git.communicate(timeout=min(watch.wait, max(ends - time.monotonic(), 0)))
                return subprocess.CompletedProcess(argv, git.returncode, out, err)
            except subprocess.TimeoutExpired as exc:
                late = time.monotonic() >= ends
                if why := watch.held_up(git, late):
                    _ended(git)
                    return subprocess.CompletedProcess(argv, 128, b"", f"\n{why}\n".encode())
                if late:
                    # (With what it started: a git under a shell would go on after its shell is gone.)
                    _ended(git)
                    raise subprocess.TimeoutExpired(argv, timeout, exc.output, exc.stderr) from None
            except BaseException:
                _ended(git)
                raise


# Runs git in a repository an agent can write, under the same Landlock confinement as an agent.
# Inputs: writable is the only set of paths git (and anything the repository makes it run:
#   a filter, a driver, a signing program) may change, plus the devices confine.py allows;
#   the caller names them from its own knowledge of the copy, never by asking git in it.
#   readable are further places it may read (what is writable is readable too): the git folder of a
#   linked worktree, a bundle or patch from elsewhere, named the same way. hidden are places it may
#   not read. persons=True: the repository is the person's own, which no agent can write: it may be
#   spread over folders Haskap does not know (a worktree, borrowed objects), so on Linux its git
#   reads what the person can. extra_env is added last (who a commit is by); the repository's
#   programs see it.
# Returns: The CompletedProcess, its text as as_text has it. Exit 126 is
#   confine.py refusing: it could not confine the process and ran nothing. Where git failed and the
#   repository points to a folder nobody named, or git waited at a named pipe, stderr says so.
# Errors: ConfinementRefused through confine_check.require_confined when this host cannot
#   confine git (not Linux, Landlock ABI too old, no seccomp network filter or user
#   notification, or git too old); GitUnsafe or FileNotFoundError through git_binary;
#   subprocess.TimeoutExpired.
# Side effects: Starts confine.py with --no-network around git, tied to this process (parent).
# No network: confine.py refuses non-local sockets with seccomp and TCP with Landlock. What it may
# read: _reads; its environment: _confined_env.
def run_confined(repo: Path | str, *args: str, writable: Sequence[Path | str] = (),
                 timeout: int = 600, hidden: Sequence[Path | str] = (),
                 readable: Sequence[Path | str] = (), persons: bool = False,
                 extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return as_text(_confined(repo, args, writable, timeout, hidden, readable, persons, extra_env))


# run_confined with stdout and stderr as raw bytes: a blob's exact content (binary, CRLF,
# any encoding). Same confinement, errors and side effects as run_confined.
def run_confined_bytes(repo: Path | str, *args: str, writable: Sequence[Path | str] = (),
                       timeout: int = 600, readable: Sequence[Path | str] = (),
                       persons: bool = False) -> subprocess.CompletedProcess:
    return _confined(repo, args, writable, timeout, (), readable, persons, None)


# Runs one git command for run_confined and run_confined_bytes, its output as bytes.
def _confined(repo, args, writable, timeout, hidden, readable, persons, extra_env):
    argv, cwd, may = _confined_start(repo, args, writable, hidden, readable, persons)
    got = _run_past_pipes(argv, repo, [*may, *writable], extra_env, timeout=timeout, persons=persons, cwd=cwd)
    return _with_reason(got, repo, [*may, *writable], persons)


# Returns: (the words that start git confined, the folder it starts in or None for this process's own, what it may read).
#   It is to be given _confined_env.
def _confined_start(repo, args, writable, hidden, readable, persons) -> tuple[list[str], str | None, list[str]]:
    from harness.runtime import confine, confine_check

    confine_check.require_confined("git")
    git = git_binary()
    kept_out, may = _reads(repo, git, readable, hidden, persons)
    argv = confine.command([git, "-C", str(repo), *SAFE_CONFIG, *args],
                           [str(p) for p in writable], parent=os.getpid(), hidden=kept_out,
                           readable=may, ways_down=True)
    return argv, str(Path(repo).resolve()) if sys.platform in ("darwin", "win32") else None, may


# Runs git in ``repo`` and gives what it prints as it comes: for what may be too large to hold (a file's content of any
#   size). ``asked`` is its standard input. By ``run`` (a repository whose settings Haskap wrote), or, ``confined``, by
#   run_confined, ``readable`` as there.
# Yields: Its standard output, bytes. What is left of it when the caller is done is not read.
# Errors: GitError when git failed, or took longer than ``timeout`` seconds, though the caller read to the end, or when it
#   waited at a named pipe (said in place of what the caller made of that); otherwise as run and run_confined.
@contextlib.contextmanager
def reading(repo: Path | str, *args: str, asked: bytes = b"", confined: bool = False,
            readable: Sequence[Path | str] = (), timeout: int = 600) -> Iterator[IO[bytes]]:
    watch = None
    if confined:
        argv, cwd, may = _confined_start(repo, args, (), (), readable, False)
        env, watch = _confined_env(None), _Watch(repo, may)
    else:
        within_reach(repo)
        argv, cwd = [git_binary(), "-C", str(repo), *SAFE_CONFIG, *args], None
        env = _own_env()
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as said:
        given.write(asked)
        given.seek(0)
        proc = subprocess.Popen(argv, stdin=given, stdout=subprocess.PIPE, stderr=said, cwd=cwd, env=env)
        if confined:
            _hold_to_memory(proc)
        ends, over, held = time.monotonic() + timeout, threading.Event(), []

        # Ends git once it waits at a pipe (``held`` then says so) or its time is over, unless ``over`` comes first.
        def look() -> None:
            while not over.wait(min(watch.wait if watch else timeout, max(ends - time.monotonic(), 0))):
                late = time.monotonic() >= ends
                if proc.poll() is not None:
                    return
                if watch and (why := watch.held_up(proc, late, told=_has_more(proc.stdout))):
                    held.append(why)
                if held or late:
                    _ended(proc)
                    return

        looks = threading.Thread(target=look, name="git-reading", daemon=True)
        looks.start()
        whole = False
        try:
            yield proc.stdout
            whole = not proc.stdout.read(1)
        except BaseException as exc:
            proc.kill()
            over.set()
            looks.join()
            if held and isinstance(exc, Exception):
                raise GitError(held[0]) from None
            raise
        finally:
            over.set()
            looks.join()
            proc.stdout.close()
            code = proc.wait()
        if held:
            raise GitError(held[0])
        if whole and code:
            said.seek(0)
            raise GitError(f"git {' '.join(args)} failed in {repo}: {said.read(2000).decode('utf-8', 'replace').strip()}")


# Returns: Whether ``out``, a program's output, holds something nobody has read yet. (Not known on Windows: no.)
def _has_more(out: IO[bytes]) -> bool:
    if sys.platform == "win32":
        return False
    with contextlib.suppress(OSError, ValueError):
        look = select.poll()
        look.register(out, select.POLLIN)
        return any(how & select.POLLIN for _fd, how in look.poll(0))
    return False


# Returns: ``got`` with the reason added to its stderr when git failed for a folder it was not given.
def _with_reason(got: subprocess.CompletedProcess, repo, may, persons: bool) -> subprocess.CompletedProcess:
    if got.returncode and not persons:
        got.stderr += _sent_elsewhere(repo, may).encode()
    return got


# Runs several git commands in one repository an agent can write, one after another in a single confined process on
# Linux: what confines a command costs far more than such a command itself.
# Inputs: each of ``commands`` is what run_confined takes as args; ``timeout`` is for all of them together; readable and
#   writable (nothing, unless named) and extra_env as run_confined's.
# Returns: Each command's CompletedProcess as run_confined gives one, in order; stderr is of all of them together. The
#   first that fails is the last that ran: what follows it has its exit code and no output.
# Errors: As run_confined.
# Not for a command that may run a program of the repository's (a filter at an add or a status of its files, a signing
# program at a commit) together with one whose answer counts: that program can write to the same output, where an
# answer ends too, in git's place.
def run_confined_each(repo: Path | str, *commands: Sequence[str], timeout: int = 600,
                      readable: Sequence[Path | str] = (), writable: Sequence[Path | str] = (),
                      extra_env: dict[str, str] | None = None) -> list[subprocess.CompletedProcess]:
    if sys.platform != "linux":
        out: list[subprocess.CompletedProcess] = []
        for c in commands:
            last = out[-1] if out else None
            out.append(subprocess.CompletedProcess(last.args, last.returncode, "", last.stderr) if last and last.returncode
                       else run_confined(repo, *c, timeout=timeout, readable=readable, writable=writable, extra_env=extra_env))
        return out
    from harness.runtime import confine, confine_check

    confine_check.require_confined("git")
    git = git_binary()
    kept_out, may = _reads(repo, git, readable, (), False)
    # (After each command's output, a line only this start knows and how it ended.)
    mark = f"\0haskap-{secrets.token_hex(16)}"
    said = "printf '\\0%s %d\\0' " + shlex.quote(mark[1:])
    script = "".join(f"{shlex.join([git, '-C', str(repo), *SAFE_CONFIG, *c])}; code=$?; "
                     f"{said} $code; [ $code = 0 ] || exit $code\n" for c in commands)
    argv = confine.command(["/bin/sh", "-c", script], [str(p) for p in writable], parent=os.getpid(),
                           hidden=kept_out, readable=may, ways_down=True)
    proc = as_text(_with_reason(_run_past_pipes(argv, repo, [*may, *writable], extra_env, timeout=timeout), repo, may, False))
    out, rest = [], proc.stdout
    for _ in commands:
        text, found, rest = rest.partition(mark + " ")
        code, _, rest = rest.partition("\0")
        # (One that never got to say how it ended, as when nothing could be confined, failed.)
        ended = int(code) if found and code.isdigit() else proc.returncode or 1
        out.append(subprocess.CompletedProcess(argv, ended, text, proc.stderr))
    return out


# Runs git through run and returns its stdout (not stripped).
# Inputs: check=False returns stdout even on a non-zero exit; kw goes to run.
# Errors: GitError on a non-zero exit when check; anything run raises.
def out(repo: Path | str, *args: str, check: bool = True, **kw) -> str:
    proc = run(repo, *args, **kw)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout
