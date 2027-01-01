# harness/runtime/root_move.py
# Purpose: The root marker of Haskap's data folder, and repairing what a moved checkout breaks (git worktrees, Claude Code session folders).
# Used by: harness.cli, harness.setup_cli, harness.runtime.storage, harness.runtime.own_data.
# Haskap keeps everything it owns in one folder (harness.paths.haskap_home:
# <checkout>/haskap-data unless HASKAP_HOME names another): config/ and state/ (ensure_home
# makes them and the folder 0700), cache/ and the data kinds. This module owns two things
# beside them. The root marker, .haskap-root.json: an id, the path the folder was last used
# at, and every earlier one. When the folder is found at another path at the next start
# (note_location), the earlier path is recorded; remote URLs and linked worktrees that
# name it in the working copies, projects and clones are repaired with confined git, then
# checked with git worktree list and git status; and the Claude Code session folders,
# which Claude Code names after the directory a session ran in, are renamed to follow it.
# A folder copied (the old path still holds a marker with the same id) gets a new id.
# The marker also says when the folder was made ("born"): on another disk it is made anew,
# and every folder in it, also where its path stays the same. What tells a project's folder
# in it from another one is noted again then (harness.entries.project_names.home_made_anew).
# Records are not rewritten: they keep the earlier path and are read through
# harness.paths.current_path, which maps it here (relocation_pairs). Second,
# startup_problem refuses to start on an empty HASKAP_HOME folder while this checkout's
# own folder holds the data.
# ensure_home, note_location, relocation_pairs and startup_problem do nothing under the
# isolation (xdg) layout or inside a sandbox (HASKAP_SANDBOX=1); inside a sandbox
# relocation_pairs returns the pairs the supervisor handed over.

from __future__ import annotations

import contextlib
import ctypes
import errno
import json
import os
import re
import socket
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from harness import paths
from harness.runtime import file_lock, storage

MARKER = ".haskap-root.json"
POINTER = ".haskap-moved.json"
LOCK = ".haskap-root.lock"
KIND = "root"
OURS = frozenset({MARKER, POINTER, LOCK})
# Folders that hold git repositories, whose worktrees are repaired.
GIT_KINDS = ("copies", "projects", "clones")
# Runtime homes (in state/) whose Claude Code names its session folders after
# the directory a session runs in (``<home>/work``).
CLAUDE_HOMES = ("claude-code", "glm-coding")
SANDBOX_MARKER = "HASKAP_SANDBOX"


# Tells whether this process runs inside Haskap's sandbox (HASKAP_SANDBOX=1).
def _sandboxed() -> bool:
    return os.environ.get(SANDBOX_MARKER) == "1"


# Fsyncs a directory so a rename in it is durable (file_lock.fsync_dir).
def _fsync_dir(path: Path) -> None:
    file_lock.fsync_dir(path)


# Replaces path with data atomically and durably.
# Errors: OSError through open, write, fsync, replace or the directory fsync; the temporary
#   file is then left behind.
# Side effects: Writes .<name>.<pid>.tmp beside path, fsyncs it, renames it over path and
#   fsyncs the directory.
# The temporary file is opened with O_NOFOLLOW, so a symlink planted at its name is
# refused; os.replace replaces a symlink at path rather than writing through it. mode
# applies only when the temporary file is created (and is reduced by the umask); a
# leftover temporary file of the same name keeps its mode. A single os.write call is made
# and its count is not checked.
def _write_durable(path: Path, data: bytes, mode: int = 0o600) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.NOFOLLOW, mode)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    file_lock.replace(tmp, path)
    _fsync_dir(path.parent)


# Renames src to dst without replacing an existing dst.
# Errors: OSError (EEXIST when dst exists, or renameat2's errno).
# Uses renameat2(RENAME_NOREPLACE) through libc, which is atomic. Where libc, the kernel or
# the filesystem lacks it (ENOSYS, EINVAL) it falls back to an lexists check and os.rename,
# which is not atomic: a dst created between the two is replaced. On Windows os.rename is
# already that, atomically (MoveFileExW without MOVEFILE_REPLACE_EXISTING: FileExistsError).
def _rename_noreplace(src: Path, dst: Path) -> None:
    if sys.platform == "win32":
        os.rename(src, dst)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renameat2", None)
    if fn is not None:
        if fn(-100, os.fsencode(src), -100, os.fsencode(dst), 1) == 0:
            return
        err = ctypes.get_errno()
        if err not in (errno.ENOSYS, errno.EINVAL):
            raise OSError(err, os.strerror(err), str(dst))
    if os.path.lexists(dst):
        raise OSError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    os.rename(src, dst)


# ------------------------------------------------------------------ the marker

# Returns the root marker's path in home (default: this process's Haskap home).
def marker_path(home: Path | None = None) -> Path:
    return (home or paths.haskap_home()) / MARKER


# Reads the root marker of home (default: this process's).
# Returns: The marker dict, or None when it is missing, unreadable, not JSON, not an
#   object, or has no string "path".
def read_marker(home: Path | None = None) -> dict | None:
    try:
        data = json.loads(marker_path(home).read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("path"), str) else None


# Writes the marker as sorted, indented JSON, atomically and durably (_write_durable, 0600).
def _write_marker(home: Path, data: dict) -> None:
    _write_durable(home / MARKER, json.dumps(data, indent=1, sort_keys=True).encode())


# Returns a new marker for home: version 1, a fresh id, creation time, path, host, no
# earlier paths, plus extra.
def _new_marker(home: Path, **extra) -> dict:
    return {"version": 1, "id": uuid.uuid4().hex, "created_at": time.time(), "path": str(home),
            "host": socket.gethostname(), "previous": [], **extra}


# Tells whether home holds anything Haskap keeps.
# Returns: False when home cannot be listed or holds only this module's files and empty
#   folders. True for any other file, a symlink, a folder with content, or a folder that
#   cannot be listed.
def holds_data(home: Path) -> bool:
    try:
        children = list(home.iterdir())
    except OSError:
        return False
    for child in children:
        if child.name in OURS:
            continue
        if child.is_symlink() or not child.is_dir():
            return True
        try:
            if any(True for _ in child.iterdir()):
                return True
        except OSError:
            return True
    return False


# Holds an exclusive flock on <home>/.haskap-root.lock for the duration of the with block.
# Errors: OSError through open or flock.
# Side effects: Creates the lock file (0600 less the umask) if missing; blocks until free.
@contextlib.contextmanager
def _locked(home: Path):
    fd = os.open(home / LOCK, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Makes Haskap's folder when it is missing and brings its marker up to date.
# Returns: The folder, or None under the xdg layout or inside a sandbox (nothing is done).
# Errors: OSError through mkdir; through note_location.
# Side effects: Creates the folder, config/ and state/ and sets each to 0700 (a failing
#   chmod is ignored); then note_location() (marker write, repairs after a move).
# harness.cli calls it after startup_problem() found nothing in the way.
def ensure_home() -> Path | None:
    if paths.layout() == "xdg" or _sandboxed():
        return None
    home = paths.haskap_home()
    file_lock.mkdir_private(home, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(home, 0o700)
    if sys.platform == "win32":
        # Windows has no 0700: the folder is given an access list that lets in only this user
        # (and SYSTEM and the Administrators), whatever it would inherit where it is.
        from harness.platform.windows import windows_sandbox

        windows_sandbox.make_owner_only(str(home))
    for d in (paths.config_dir(), paths.state_dir()):
        file_lock.mkdir_private(d, parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(d, 0o700)
    note_location()
    return home


# Brings the root marker up to date and repairs what names an earlier path of the folder.
# Inputs: log, when given, receives one line describing a move or copy.
# Returns: The marker dict; None under the xdg layout, inside a sandbox, or when the folder
#   does not exist.
# Errors: OSError through the lock or the marker write; through repair_after_relocation.
# Side effects: Under the folder's lock: writes a new marker when it is missing or
#   malformed (an unreadable marker is replaced, losing its history). When the recorded
#   path is neither the folder's path nor its resolved path, records the earlier path,
#   gives a copied folder a new id, runs repair_after_relocation (confined git, session
#   folder renames), writes the marker and clears the relocation cache. At the first start in
#   a folder made anew: _note_made.
def note_location(log: Callable[[str], None] | None = None) -> dict | None:
    if paths.layout() == "xdg" or _sandboxed():
        return None
    home = paths.haskap_home()
    if not home.is_dir():
        return None
    with _locked(home):
        m = read_marker(home)
        here = str(home)
        if m is None:
            m = _new_marker(home)
            _write_marker(home, m)
            _note_made(home, m)
            return m
        spellings = {here, str(home.resolve())}
        if m["path"] in spellings:
            _note_made(home, m)
            return m
        old = m["path"]
        now = time.time()
        copied = (read_marker(Path(old)) or {}).get("id") == m.get("id") and Path(old) != home
        m.setdefault("previous", []).append({"path": old, "until": now})
        m["path"] = here
        if copied:
            # The folder was copied, not moved: this copy is an installation
            # of its own from now on.
            m["copied_from"] = {"id": m.get("id"), "path": old}
            m["id"] = uuid.uuid4().hex
        report = repair_after_relocation(home, old)
        m.setdefault("relocations", []).append({"from": old, "to": here, "at": now,
                                                "copied": copied, **report})
        _write_marker(home, m)
        _PAIRS_CACHE.clear()
        _note_made(home, m)
        if log is not None:
            log(f"Haskap's folder was {'copied' if copied else 'moved'} from {old} to {here}; "
                f"{report['repositories']} repositories and {report['worktrees']} worktrees "
                "checked at the new place"
                + (": " + "; ".join(report["problems"][:3]) if report["problems"] else "."))
        return m


# Notes in the marker ``m`` of ``home`` when that folder was made, where the disk says it, and when that is another time
# than before, which project folders are in it now. (Where that cannot be noted yet, the next start tries again.)
def _note_made(home: Path, m: dict) -> None:
    from harness.platform import native

    made = native.part("paths").born(os.fspath(home))
    if made is None or made == m.get("born"):
        return
    from harness.entries import project_names

    with contextlib.suppress(OSError):
        project_names.home_made_anew()
        m["born"] = made
        _write_marker(home, m)


# Returns Claude Code's session folder name for a working directory: every character
# other than ASCII letters and digits replaced with "-".
def _slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


# Maps each Claude Code runtime home (claude-code, glm-coding) to its (old, new) session
# folder name for <state>/<home>/work.
# Returns: Only the homes whose name changes and whose old and new names are each at
#   most 200 characters; longer names are not moved.
def _claude_session_moves(old_state: str, new_state: str) -> dict[str, tuple[str, str]]:
    out = {}
    for name in CLAUDE_HOMES:
        old_slug = _slug(f"{old_state}/{name}/work")
        new_slug = _slug(f"{new_state}/{name}/work")
        if old_slug != new_slug and len(old_slug) <= 200 and len(new_slug) <= 200:
            out[name] = (old_slug, new_slug)
    return out


# Lists, sorted, every directory under root that has a .git directory of its own (not a
# symlink, not a worktree's .git file).
# Symlinks are not followed; a .git directory is not descended into, but nested
# repositories are found.
def _repos(root: Path) -> list[Path]:
    out = []
    for here, subdirs, _files in os.walk(root, followlinks=False):
        if ".git" in subdirs and not os.path.islink(os.path.join(here, ".git")):
            out.append(Path(here))
        subdirs[:] = [d for d in subdirs if d != ".git"]
    return sorted(out)


_URL_LINE = re.compile(r"(?m)^\s*(?:url|pushurl)\s*=\s*(.*?)\s*$")


# Tells whether value is one of the earlier paths in olds or lies under one (below it by "/",
# or on Windows by its own separator too).
def _names_old(value: str, olds) -> bool:
    return any(value == o or value.startswith((o + "/", o + os.sep)) for o in olds)


# Returns a path git wrote (a worktree it lists, a worktree's recorded gitdir) in this
# system's own form: on Windows git writes "C:/..." with forward slashes, while the folder's
# earlier paths are recorded with backslashes, so it is normalised before it is compared
# with or mapped through them. Elsewhere the path is returned unchanged.
def _from_git(path: str) -> str:
    return os.path.normpath(path) if os.name == "nt" else path


# Returns: The text of file rel of repository repo ("" when it is no plain file there): no link
#   and no pipe in its place or on the way is followed, since a run may have written the repository.
def _own_text(repo: Path, rel: str) -> str:
    from harness.runtime import anchored

    try:
        return (anchored.read_bytes(repo, rel, 1_000_000) or b"").decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


# Returns: {the folder repo's worktree <name> is recorded in: its name}, from .git/worktrees/<name>/gitdir.
def _recorded(repo: Path) -> dict[str, str]:
    where = repo / ".git" / "worktrees"
    try:
        names = [] if where.is_symlink() else sorted(os.listdir(where))
    except OSError:
        return {}
    found = {n: _from_git(_own_text(repo, f".git/worktrees/{n}/gitdir").strip()) for n in names}
    return {os.path.dirname(at): n for n, at in found.items() if os.path.isabs(at) and os.path.basename(at) == ".git"}


# Whether folder wt is repo's worktree name: it lies in the repository itself, or by its own word too: its
#   .git file (no link) names repo's .git/worktrees/<name>, now or at an earlier place (pairs maps those). What a repository
#   says alone is not believed: a run may have written it, and it could name any folder of the person's.
def _is_worktree(repo: Path, wt: str, name: str, pairs) -> bool:
    if os.path.realpath(wt).startswith(str(repo.resolve()) + os.sep):
        return True
    text = _own_text(Path(wt), ".git").strip()
    if not text.startswith("gitdir:"):
        return False
    says = os.path.join(wt, _from_git(text.removeprefix("gitdir:").strip()))
    return os.path.realpath(storage.map_path(says, pairs)) == str((repo / ".git" / "worktrees" / name).resolve())


# Checks every repository under root after a move, with confined git.
# Inputs: olds are the earlier paths of the folder; persons says the repositories are the person's own
#   (host_git.run_confined); pairs map each earlier path to the new one.
# Returns: (problems, {"repositories": count, "worktrees": linked worktrees seen}).
# Errors: through harness.runtime.host_git.run_confined (ConfinementRefused, GitUnsafe).
# Side effects: Runs git worktree repair (writable: the repository alone) in each
#   repository, then git worktree list and git status in each repository and worktree
#   (no writable paths; a worktree may read the repository's .git). Reads .git/config.
# A problem is a failed git command, a registered worktree in an earlier place, missing or not
# the repository's by its own word (_is_worktree: nothing is run or read there), or a remote url/pushurl that still names an earlier place. A repository whose repair or
# list fails is not checked further.
def _git_check(root: Path, olds: list[str], persons: bool = False,
               pairs: list[tuple[str, str]] = ()) -> tuple[list[str], dict]:
    from harness.runtime import host_git

    problems: list[str] = []
    summary = {"repositories": 0, "worktrees": 0}
    for repo in _repos(root):
        summary["repositories"] += 1
        names = _recorded(repo)
        theirs = [wt for wt, name in names.items() if _is_worktree(repo, wt, name, pairs)]
        # (git worktree repair fails on them, and says it less clearly.)
        strange = [wt for wt in names if wt not in theirs and not _names_old(wt, olds) and Path(wt).is_dir()]
        if strange:
            problems += [f"{repo} registers {wt}, which is not a worktree of it" for wt in strange]
            continue
        repair = host_git.run_confined(repo, "worktree", "repair", writable=(repo,), readable=theirs,
                                       persons=persons)
        if repair.returncode != 0:
            problems.append(f"{repo}: git worktree repair failed: "
                            f"{(repair.stderr or repair.stdout).strip()[:200]}")
            continue
        listed = host_git.run_confined(repo, "--no-optional-locks", "worktree", "list",
                                       "--porcelain", readable=theirs, persons=persons)
        if listed.returncode != 0:
            problems.append(f"{repo}: git worktree list failed: {listed.stderr.strip()[:200]}")
            continue
        trees = [_from_git(line[len("worktree "):]) for line in listed.stdout.splitlines()
                 if line.startswith("worktree ")]
        for wt in trees:
            if _names_old(wt, olds):
                problems.append(f"{repo} registers {wt}, which is in the earlier place")
                continue
            if not Path(wt).is_dir():
                problems.append(f"{repo} registers {wt}, which does not exist")
                continue
            if Path(wt).resolve() != repo.resolve():
                if wt not in theirs:
                    problems.append(f"{repo} registers {wt}, which is not a worktree of it")
                    continue
                summary["worktrees"] += 1
            # A linked worktree's history is in the repository's own .git, which a native
            # policy (Windows, macOS) does not let it read unless named: named from the
            # repository being checked, read only, not from the worktree's .git pointer.
            st = host_git.run_confined(Path(wt), "--no-optional-locks", "status", "--porcelain",
                                       readable=(repo,), persons=persons)
            if st.returncode != 0:
                problems.append(f"git status fails in {wt}: "
                                f"{(st.stderr or st.stdout).strip()[:200]}")
        problems += [f"{repo}: remote {u} is in the earlier place"
                     for u in (m.group(1).strip().strip('"')
                               for m in _URL_LINE.finditer(_own_text(repo, ".git/config")))
                     if _names_old(u, olds)]
    return problems, summary


# Repairs every repository under root that names an earlier place, then checks them.
# Inputs: olds are the earlier paths; pairs map each earlier path to the new one; changed,
#   when given, receives [repository, key, old url, new url] per rewritten remote; persons as
#   _git_check's.
# Returns: (repositories, worktrees, problems), the counts from _git_check.
# Errors: through harness.runtime.host_git.run_confined (ConfinementRefused, GitUnsafe).
# Side effects: Rewrites remote.*.url and remote.*.pushurl values under an earlier path in
#   the repository's local config, and runs git worktree repair with the new paths of
#   linked worktrees whose recorded gitdir names an earlier place and whose new parent
#   exists. All git runs are confined; only the repository is writable.
def _git_repair(root: Path, olds: list[str], pairs: list[tuple[str, str]],
                changed: list | None = None, persons: bool = False) -> tuple[int, int, list[str]]:
    from harness.runtime import host_git

    problems: list[str] = []
    for repo in _repos(root):
        # Remotes naming a moved place (a working copy's origin is a managed
        # clone or a project here): named where they are now.
        listed = host_git.run_confined(repo, "config", "--local", "--get-regexp",
                                       r"^remote\..*\.(url|pushurl)$", persons=persons)
        for line in listed.stdout.splitlines():
            key, _, url = line.partition(" ")
            now = storage.map_path(url, pairs)
            if now != url:
                if changed is not None:          # what it was, kept in the marker
                    changed.append([str(repo), key, url, now])
                done = host_git.run_confined(repo, "config", "--local", key, now,
                                             writable=(repo,), persons=persons)
                if done.returncode != 0:
                    problems.append(f"{repo}: {key} could not be set to {now}: "
                                    f"{(done.stderr or done.stdout).strip()[:200]}")
        moved = []
        for target, name in _recorded(repo).items():
            now = storage.map_path(target, pairs)
            if now != target and Path(now).is_dir() and _is_worktree(repo, now, name, pairs):
                moved.append(now)
        if moved:
            done = host_git.run_confined(repo, "worktree", "repair", *moved, writable=(repo,), readable=moved,
                                         persons=persons)
            if done.returncode != 0:
                problems.append(f"{repo}: git worktree repair failed: "
                                f"{(done.stderr or done.stdout).strip()[:200]}")
    found, summary = _git_check(root, olds, persons, pairs)
    return summary["repositories"], summary["worktrees"], problems + found


# Puts right what names the folder's earlier path old, at its current path home.
# Returns: {"repositories", "worktrees", "problems", "sessions", "remotes"}: counts, problem
#   lines, renamed session folders, rewritten remotes.
# Errors: through _git_repair (ConfinementRefused, GitUnsafe from confined git).
# Side effects: When the data root is home or inside it, repairs the git repositories in
#   the copies, projects and clones folders (_git_repair). When the state folder is
#   inside home, renames each Claude Code runtime's projects/<old slug> session folder to
#   the new slug when the new one does not exist (_rename_noreplace; a failure becomes a
#   problem). Records are not touched.
def repair_after_relocation(home: Path, old: str) -> dict:
    pairs = [(old, str(home))]
    olds = [old]
    report = {"repositories": 0, "worktrees": 0, "problems": [], "sessions": [], "remotes": []}
    data = paths.data_dir()
    if data == home or home in data.parents:
        for kind in GIT_KINDS:
            root = paths.default_location(kind)
            if root.is_dir():
                # (A run writes the copies alone.)
                r, w, problems = _git_repair(root, olds, pairs, report["remotes"], persons=kind != "copies")
                report["repositories"] += r
                report["worktrees"] += w
                report["problems"] += problems
    state = paths.state_dir()
    if home in state.parents:
        old_state = storage.map_path(str(state), [(str(home), old)])
        for name, (old_slug, new_slug) in _claude_session_moves(old_state, str(state)).items():
            projects = state / name / "config" / "projects"
            if name == "claude-code":
                from harness.subscription import signin_home

                if (state / name / signin_home.OWN).is_dir():
                    projects = state / name / signin_home.OWN / "projects"
            src, dst = projects / old_slug, projects / new_slug
            if src.is_dir() and not os.path.lexists(dst):
                try:
                    _rename_noreplace(src, dst)
                    report["sessions"].append(f"{name}: {old_slug} -> {new_slug}")
                except OSError as exc:
                    report["problems"].append(f"{src}: {exc.strerror or exc}")
    return report


_PAIRS_CACHE: dict = {}


# Returns each earlier path of this folder paired with its current path, longest first.
# Returns: Inside a sandbox, the "relocated" pairs the supervisor handed over (or []).
#   [] under the xdg layout or when the marker cannot be stat'ed.
# Side effects: Caches the pairs keyed by the marker's inode, mtime and size.
def relocation_pairs() -> list[tuple[str, str]]:
    if _sandboxed():
        return storage._handed("relocated") or []
    if paths.layout() == "xdg":
        return []
    home = paths.haskap_home()
    try:
        st = (home / MARKER).stat()
        sig = ("rel", str(home), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    if _PAIRS_CACHE.get("rel-sig") == sig:
        return _PAIRS_CACHE["rel"]
    m = read_marker(home) or {}
    pairs = []
    for prev in m.get("previous") or []:
        p = str((prev or {}).get("path") or "")
        if p and p != str(home):
            pairs.append((p, str(home)))
    pairs.sort(key=lambda x: len(x[0]), reverse=True)
    _PAIRS_CACHE.update({"rel-sig": sig, "rel": pairs})
    return pairs


# ------------------------------------------------------------------ startup

# Tells why Haskap must not start.
# Returns: A message when the layout is custom, HASKAP_HOME names a folder without data,
#   and this checkout's default folder is another one that holds data; None otherwise
#   (always None under the xdg layout or inside a sandbox).
def startup_problem() -> str | None:
    if paths.layout() == "xdg" or _sandboxed():
        return None
    home = paths.haskap_home()
    if holds_data(home):
        return None
    default = paths.default_home()
    if paths.layout() == "custom" and default is not None and default != home \
            and holds_data(default):
        return (f"HASKAP_HOME names {home}, which is empty, and this checkout's data is in "
                f"{default}. Unset HASKAP_HOME to use it.")
    return None
