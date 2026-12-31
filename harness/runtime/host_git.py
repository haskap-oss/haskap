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
# runs under confine.py (Landlock: writes only beneath the paths the caller names, no
# network), so whatever the repository makes git run is limited the same way. run and out:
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

import os
import secrets
import shlex
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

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
)

# Flags for every diff whose text is read, hashed or shown.
DIFF_FLAGS = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames")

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
    import re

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


# Runs git -C repo with SAFE_CONFIG pinned, for a repository whose config the harness wrote.
# Inputs: extra_env is added last (it may set GIT_* variables); binary=True returns stdout
#   and stderr as bytes, for a caller that writes file content back unchanged; input is given
#   to git on its standard input (bytes with binary).
# Returns: The CompletedProcess. Text is UTF-8 with undecodable bytes replaced, so every
#   reader of the same diff decodes it the same way. A non-zero exit is not raised.
# Errors: FileNotFoundError, GitUnsafe through git_binary; subprocess.TimeoutExpired after
#   timeout seconds.
# Side effects: Starts git (unconfined, with the harness's authority). For a path ending in
#   FROZEN_SUFFIX, first restores file modes under it (harness.record.reclaim.restore_tree).
# The environment is subprocess_env() without GIT_* variables (except _KEEP), with
# GIT_TERMINAL_PROMPT=0, _ISOLATED and, in a local-only process, file:// as the only transport.
def run(repo: Path | str, *args: str, extra_env: dict[str, str] | None = None, timeout: int = 600,
        binary: bool = False, input: bytes | str | None = None) -> subprocess.CompletedProcess:
    text = {} if binary else {"text": True, "encoding": "utf-8", "errors": "replace"}
    if str(repo).endswith(FROZEN_SUFFIX):
        # A frozen candidate (git_ops.freeze): only the harness writes it, but an agent
        # process can still change the modes of what it can reach, which would make git
        # fail to read it. Access is restored first (harness.record.reclaim).
        from harness.record.reclaim import restore_tree

        restore_tree(repo, root=Path(repo).parent)
    return subprocess.run(
        [git_binary(), "-C", str(repo), *SAFE_CONFIG, *args],
        capture_output=True, check=False, timeout=timeout, input=input, **text,
        env={**_without_git_vars(subprocess_env()), "GIT_TERMINAL_PROMPT": "0",
             **_ISOLATED, **_transport_limits(), **(extra_env or {})})


# Runs git in a repository an agent can write, under the same Landlock confinement as an agent.
# Inputs: writable is the only set of paths git (and anything the repository makes it run:
#   a filter, a driver, a signing program) may change, plus the devices confine.py allows;
#   the caller names them from its own knowledge of the copy, never by asking git in it.
#   hidden and readable are confine.command's read scope (an agent's own, for a tool that
#   reads history for it); by default reads are not restricted. extra_env is added last
#   (who a commit is by); the repository's programs see it.
# Returns: The CompletedProcess, text decoded as UTF-8 with replacement. Exit 126 is
#   confine.py refusing: it could not confine the process and ran nothing.
# Errors: ConfinementRefused through confine_check.require_confined when this host cannot
#   confine git (not Linux, Landlock ABI too old, no seccomp network filter or user
#   notification, or git too old); GitUnsafe or FileNotFoundError through git_binary;
#   subprocess.TimeoutExpired.
# Side effects: Starts confine.py with --no-network around git, tied to this process (parent).
# No network: confine.py refuses non-local sockets with seccomp and TCP with Landlock. Reads
# are restricted only when hidden is given.
def run_confined(repo: Path | str, *args: str, writable: Sequence[Path | str] = (),
                 timeout: int = 600, hidden: Sequence[Path | str] = (),
                 readable: Sequence[Path | str] = (),
                 extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    from harness.runtime import confine, confine_check, own_git

    confine_check.require_confined("git")
    native = sys.platform in ("darwin", "win32")   # reads denied by default there
    read_scope = [*readable, *own_git.read_roots()] if hidden else []
    if native:
        # Native policies deny reads by default. The caller chose this
        # repository and every writable metadata root; do not follow its .git
        # pointer to invent authority over another folder.
        read_scope = [str(Path(repo).resolve()), *readable, *own_git.read_roots()]
    # Haskap's own git stays readable under a read scope that hides the toolchains.
    argv = confine.command([git_binary(), "-C", str(repo), *SAFE_CONFIG, *args],
                           [str(p) for p in writable], parent=os.getpid(), hidden=hidden,
                           readable=read_scope, ways_down=True)
    return subprocess.run(
        argv, capture_output=True, check=False, timeout=timeout,
        text=True, encoding="utf-8", errors="replace",
        **({"cwd": str(Path(repo).resolve())} if native else {}),
        env={**_without_git_vars(subprocess_env()), "GIT_TERMINAL_PROMPT": "0",
             **_ISOLATED, **_transport_limits(), **(extra_env or {})})


# Runs several git commands that only read (nothing is writable) in one repository an agent can write, one after another
# in a single confined process on Linux: what confines a command costs far more than such a command itself.
# Inputs: each of ``commands`` is what run_confined takes as args; ``timeout`` is for all of them together.
# Returns: Each command's CompletedProcess as run_confined gives one, in order; stderr is of all of them together. The
#   first that fails is the last that ran: what follows it has its exit code and no output.
# Errors: As run_confined.
def run_confined_each(repo: Path | str, *commands: Sequence[str],
                      timeout: int = 600) -> list[subprocess.CompletedProcess]:
    if sys.platform != "linux":
        return [run_confined(repo, *c, timeout=timeout) for c in commands]
    from harness.runtime import confine, confine_check

    confine_check.require_confined("git")
    # (After each command's output, a line only this start knows and how it ended.)
    mark = f"\0haskap-{secrets.token_hex(16)}"
    said = "printf '\\0%s %d\\0' " + shlex.quote(mark[1:])
    script = "".join(f"{shlex.join([git_binary(), '-C', str(repo), *SAFE_CONFIG, *c])}; code=$?; "
                     f"{said} $code; [ $code = 0 ] || exit $code\n" for c in commands)
    argv = confine.command(["/bin/sh", "-c", script], [], parent=os.getpid(), ways_down=True)
    proc = subprocess.run(argv, capture_output=True, check=False, timeout=timeout,
                          text=True, encoding="utf-8", errors="replace", env={
                              **_without_git_vars(subprocess_env()), "GIT_TERMINAL_PROMPT": "0",
                              **_ISOLATED, **_transport_limits()})
    out, rest = [], proc.stdout
    for _ in commands:
        text, found, rest = rest.partition(mark + " ")
        code, _, rest = rest.partition("\0")
        # (One that never got to say how it ended, as when nothing could be confined, failed.)
        ended = int(code) if found and code.isdigit() else proc.returncode or 1
        out.append(subprocess.CompletedProcess(argv, ended, text, proc.stderr))
    return out


# run_confined with stdout and stderr as raw bytes: a blob's exact content (binary, CRLF,
# any encoding). Same confinement, errors and side effects as run_confined.
def run_confined_bytes(repo: Path | str, *args: str, writable: Sequence[Path | str] = (),
                       timeout: int = 600) -> subprocess.CompletedProcess:
    from harness.runtime import confine, confine_check, own_git

    confine_check.require_confined("git")
    native = sys.platform in ("darwin", "win32")   # reads denied by default there
    argv = confine.command([git_binary(), "-C", str(repo), *SAFE_CONFIG, *args],
                           [str(p) for p in writable], parent=os.getpid(),
                           readable=[str(Path(repo).resolve()), *own_git.read_roots()] if native else (),
                           ways_down=True)
    return subprocess.run(
        argv, capture_output=True, check=False, timeout=timeout,
        **({"cwd": str(Path(repo).resolve())} if native else {}),
        env={**_without_git_vars(subprocess_env()), "GIT_TERMINAL_PROMPT": "0",
             **_ISOLATED, **_transport_limits()})


# Runs git through run and returns its stdout (not stripped).
# Inputs: check=False returns stdout even on a non-zero exit; kw goes to run.
# Errors: GitError on a non-zero exit when check; anything run raises.
def out(repo: Path | str, *args: str, check: bool = True, **kw) -> str:
    proc = run(repo, *args, **kw)
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed in {repo}: {proc.stderr.strip()}")
    return proc.stdout
