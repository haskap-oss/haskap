# adapters/bernstein_adapter/shim/haskap_bernstein_own.py
# Purpose: What Bernstein writes for its agents and for itself in a working copy, which is no part of what a run changed:
#   * files that are its own or Haskap's wherever they are (OWN);
#   * two that the project or a task may have too, told apart by what they hold (kept): CLAUDE.md, in whose place it puts
#     one agent's orders, and .claude/scheduled_tasks.json, where it has its agents look at themselves every few minutes.
#   Bernstein keeps both out of git in each agent's worktree, and with them what a task asked an agent to write in
#   CLAUDE.md. So what Bernstein wrote there is noted as it is written (written), and when the agent's branch is merged,
#   what the agent wrote is put on it, on top of the project's own text (settled).
# Used by: haskap_bernstein_guard.py (written, settled), haskap_bernstein_run.py, haskap_bernstein_compete.py,
#   adapters/bernstein_adapter/pull_request.py, tests/entries/test_bernstein_own_files.py.

from __future__ import annotations

import difflib
import json
import os
import posixpath
import stat
import subprocess
import tempfile
from pathlib import Path

ORDERS, TIMES = "CLAUDE.md", ".claude/scheduled_tasks.json"
SHARED = (ORDERS, TIMES)
# (The skills: what its adapters/skills_injector.py writes for an agent, each a file where a skill is a folder.)
OWN = (".sdd", ".claude/settings.local.json", ".claude/mcp.json",
       *(f".claude/skills/bernstein-{n}.md" for n in ("completion-protocol", "signal-check", "test-runner", "commit-protocol")))
# How the orders it writes begin and end (its core/git/worktree_claude_md.py), and its own times (core/agents/spawner_core.py).
BEGINS, ENDS = "# Bernstein Agent: ", "- Review changes with `git diff` before committing."
SELF_CHECK = ("hc-", "Self-check: Are you making progress on your assigned tasks?")
# Where its agents work, the start of their branches, and the note of the orders it wrote, in the worktree's own git folder.
WORKTREES, BRANCHES, NOTE = ".sdd/worktrees", "agent/", "haskap-orders"
MOST = 8 << 20


# Returns: Whether ``path`` of the project is one of OWN, or in one.
def is_own(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in OWN)


# Returns: What file ``path`` (of SHARED) is without what Bernstein wrote in it: ``now`` is what it holds, ``own`` what the
#   project had there, ``orders`` what Bernstein had written, where that is known; None for no file.
def kept(path: str, now: bytes | None, own: bytes | None, orders: bytes | None = None) -> bytes | None:
    if now is None:
        return None
    return _times(now, own) if path == TIMES else _orders(now, own, orders)


def _orders(now: bytes, own: bytes | None, orders: bytes | None) -> bytes | None:
    text = now.decode("utf-8", "surrogateescape").splitlines(keepends=True)
    at = next((i for i, x in enumerate(text) if x.startswith(BEGINS)), None)
    if at is None:
        return now
    if orders is None:
        end = next((i for i in range(len(text) - 1, at, -1) if text[i].rstrip() == ENDS), len(text) - 1)
        new = [*text[:at], *text[end + 1:]]
    else:
        was = orders.decode("utf-8", "surrogateescape").splitlines()
        # (By its words alone: a last line without its end is the same line once something follows it.)
        steps = difflib.SequenceMatcher(None, was, [x.rstrip("\r\n") for x in text], autojunk=False)
        new = [x for how, _, _, a, b in steps.get_opcodes() if how in ("insert", "replace") for x in text[a:b]]
    more = "".join(new).strip("\r\n")
    if not more.strip():
        return own
    before = (own or b"").decode("utf-8", "surrogateescape").rstrip("\r\n")
    return ((before + "\n\n" if before else "") + more + "\n").encode("utf-8", "surrogateescape")


def _times(now: bytes, own: bytes | None) -> bytes | None:
    def read(data: bytes | None) -> dict:
        try:
            got = json.loads(data or b"{}")
        except (ValueError, RecursionError):
            return {}
        return got if isinstance(got, dict) and isinstance(got.get("tasks", []), list) else {}

    def its(one) -> bool:
        return isinstance(one, dict) and str(one.get("id")).startswith(SELF_CHECK[0]) \
            and str(one.get("prompt")).startswith(SELF_CHECK[1])

    doc, had = read(now), read(own)
    tasks = doc.get("tasks", [])
    left = [x for x in tasks if not its(x)]
    if len(left) == len(tasks):
        return now
    if not left:
        return own
    before = had.get("tasks", [])
    return (json.dumps({**had, **doc, "tasks": [*before, *(x for x in left if x not in before)]}, indent=2) + "\n").encode()


# ---- In a repository of a run's

# Returns: What git ``args`` say in ``cwd``, None when they fail.
def _git(cwd: Path, *args: str, give: bytes | None = None, env: dict | None = None) -> bytes | None:
    got = subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, input=give, capture_output=True,
                         env={**os.environ, **(env or {})}, check=False)
    return got.stdout if got.returncode == 0 else None


# Returns: (the kind, the contents) of ``path`` in commit ``at``, ("", None) for none there.
def _held(repo: Path, at: str, path: str) -> tuple[str, bytes | None]:
    row = (_git(repo, "ls-tree", "-z", at, "--", path) or b"").split(b"\0")[0]
    mode, _, rest = row.decode("utf-8", "replace").partition(" ")
    sha = rest.partition("\t")[0].partition(" ")[2]
    return (mode, _git(repo, "cat-file", "blob", sha)) if mode in ("100644", "100755", "120000") else ("", None)


# Returns: (the name in commit ``at`` of the file that ``path`` is, or that the link there leads to; its kind; its contents).
def _file(repo: Path, at: str, path: str) -> tuple[str, str, bytes | None]:
    mode, data = _held(repo, at, path)
    if mode == "120000" and data is not None:
        to = posixpath.normpath(posixpath.join(posixpath.dirname(path), os.fsdecode(data)))
        mode, data = _held(repo, at, to)
        if mode in ("100644", "100755"):
            return to, mode, data
        return path, "", None
    return path, mode or "100644", data


# Returns: What is in file ``path``, None for none, a link, or one that is too large.
def _read(path: Path) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    with open(fd, "rb") as f:
        return f.read() if stat.S_ISREG((st := os.fstat(fd)).st_mode) and st.st_size <= MOST else None


def _note(worktree: Path) -> Path | None:
    got = _git(worktree, "rev-parse", "--absolute-git-dir")
    return Path(os.fsdecode(got.rstrip(b"\n"))) / NOTE if got else None


# Notes the orders Bernstein just wrote in ``worktree``, and has git there look at no change of a file of times of the
#   project's own, which Bernstein writes over next.
def written(worktree: Path) -> None:
    data, at = _read(worktree / ORDERS), _note(worktree)
    if data is not None and at is not None:
        # (No link that another agent could have put there is written through.)
        fd, new = tempfile.mkstemp(dir=at.parent)
        with open(fd, "wb") as f:
            f.write(data)
        os.replace(new, at)
    _git(worktree, "update-index", "--skip-worktree", TIMES)


# Makes branch ``branch`` of ``repo`` hold of SHARED what its agent wrote there, and nothing of Bernstein's, before it is
#   merged. ``start``: a commit from before its work, None for where it left the branch that is checked out.
def settled(repo: Path, branch: str, start: str | None = None) -> None:
    tree = repo / WORKTREES / branch.removeprefix(BRANCHES) if branch.startswith(BRANCHES) else None
    if tree is not None and not (tree / ".git").is_file():
        tree = None
    tip = (_git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}") or b"").decode().strip()
    start = start or (_git(repo, "merge-base", "HEAD", branch) or b"").decode().strip()
    if not tip or not start:
        return
    note = _note(tree) if tree is not None else None
    orders, rows = _read(note) if note is not None else None, []
    for path in SHARED:
        at, mode, own = _file(repo, start, path)
        now_at, _, held = _file(repo, tip, path)
        if at != path and _held(repo, tip, path)[0] != "120000":
            # (A link of the project's to its text, which Bernstein put its orders in place of.)
            rows.append(("120000", _held(repo, start, path)[1], path))
        now = held
        if tree is not None and (path == TIMES or orders is not None):
            there = _read(tree / path)
            # (One the agent took away is gone.)
            now = there if there is not None or path == ORDERS and not os.path.lexists(tree / path) else held
        # (What the branch has of it goes before what the project had, unless Bernstein's own is in it.)
        was = own
        if held is not None and now_at == at and kept(path, held, own) == held:
            was = held
        want = kept(path, now, was, orders if path == ORDERS else None)
        if want != (held if now_at == at else own):
            rows.append((mode, want, at))
    if rows:
        _put(repo, tree, branch, tip, rows)


# Commits ``rows``, [(kind, contents or None for none, name)], on ``branch`` of ``repo``, which is at ``tip``; ``tree``: the
#   worktree it is checked out in, None for ``repo`` itself.
def _put(repo: Path, tree: Path | None, branch: str, tip: str, rows: list) -> None:
    at = tree or repo
    git = Path(os.fsdecode((_git(at, "rev-parse", "--absolute-git-dir") or b"").rstrip(b"\n")))
    index = {"GIT_INDEX_FILE": str(git / f"{NOTE}-index")}
    given = b""
    for mode, data, path in rows:
        sha = (_git(at, "hash-object", "-w", "--stdin", give=data) or b"").decode().strip() if data is not None else "0" * 40
        given += f"{mode if data is not None else 0} {sha}\t".encode() + os.fsencode(path) + b"\0"
    try:
        new = None
        if _git(at, "read-tree", tip, env=index) is not None and \
                _git(at, "update-index", "-z", "--index-info", give=given, env=index) is not None and \
                (made := _git(at, "write-tree", env=index)):
            words = f"Update {rows[-1][2]}" if any(d is not None for _, d, _ in rows) else f"Remove {rows[-1][2]}"
            new = _git(at, "commit-tree", made.decode().strip(), "-p", tip, "-m", words)
        if new and _git(at, "update-ref", "-m", "commit: Haskap", f"refs/heads/{branch}", new.decode().strip(), tip) is not None:
            if tree is None:
                _git(at, "checkout", "-q", "-f", branch)
                return
            # (What its agent has checked out goes on from it, with Bernstein's own still out of git's sight.)
            _git(at, "update-index", "-z", "--index-info", give=given)
            if hidden := [p for _, d, p in rows if d is not None and p in SHARED]:
                _git(at, "update-index", "--skip-worktree", *hidden)
    finally:
        Path(index["GIT_INDEX_FILE"]).unlink(missing_ok=True)
