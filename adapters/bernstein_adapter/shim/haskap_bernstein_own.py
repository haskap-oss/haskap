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

import collections
import contextlib
import difflib
import itertools
import json
import os
import posixpath
import re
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
# Where its agents work, and the start of their branches. In a worktree's own git folder: the note of the orders it wrote
# (empty once git put the project's own text there again), and what was put on the branch (_put). In the project's: what the
# person is told, and what could not be put on a branch.
WORKTREES, BRANCHES, NOTE, PUT = ".sdd/worktrees", "agent/", "haskap-orders", "haskap-put"
TOLD, LEFT = "haskap-told", "left-by-agents"
MOST = 8 << 20


# Returns: Whether ``path`` of the project is one of OWN, or in one.
def is_own(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in OWN)


# Returns: What file ``path`` (of SHARED) is without what Bernstein wrote in it: ``now`` is what it holds, ``own`` what the
#   project had there, ``orders`` what Bernstein had written, where that is known; None for no file.
def kept(path: str, now: bytes | None, own: bytes | None, orders: bytes | None = None) -> bytes | None:
    if now is None or now == own:
        return now
    return _times(now, own) if path == TIMES else _orders(now, own, orders)


# Returns: The lines of ``data``, each with its end. (Nothing but a line feed ends one: a task's text may hold all else.)
def _lines(data: bytes | None) -> list[str]:
    return re.findall(r"[^\n]*\n|[^\n]+", (data or b"").decode("utf-8", "surrogateescape"))


# Returns: What line ``x`` says, whatever its end and the mark of its list.
def _said(x: str) -> str:
    return re.sub(r"^(\s*)[*+-]\s+", r"\1- ", x.rstrip())


# Returns: Which share of the lines ``of`` that hold something are in ``there``.
def _share(of: list[str], there: list[str]) -> float:
    counts = collections.Counter(filter(None, map(_said, of)))
    return (counts & collections.Counter(map(_said, there))).total() / (counts.total() or 1)


# Returns: ``text`` without the orders in it that are not in ``had`` too, found by how they begin and end.
def _without_orders(text: list[str], had: str) -> list[str]:
    starts, out, at = [i for i, x in enumerate(text) if x.startswith(BEGINS)], [], 0
    for i, after in itertools.pairwise([*starts, len(text)]):
        end = next((n for n in range(after - 1, i, -1) if text[n].rstrip() == ENDS), None)
        # (Without their end, nobody can say where what comes after them begins.)
        if end is not None and "".join(text[i:end + 1]).strip() not in had:
            out += text[at:i]
            at = end + 1
    return [*out, *text[at:]]


# Returns: None where ``now`` is the ``orders`` and what was made of them; where it is a text of its own (written anew in
#   their place, or the project's ``own``, which git put there again, and what was made of it), which share of the project's
#   is in it.
def _anew(now: bytes, own: bytes | None, orders: bytes) -> float | None:
    text, mine = _lines(now), _lines(own)
    # (By what only the orders say: the project's text may have some of it too.)
    had = {_said(x) for x in mine}
    there, share = _share([x for x in _lines(orders) if _said(x) not in had], text), _share(mine, text)
    return share if there == 0 or there < 0.5 and share > there else None


def _orders(now: bytes, own: bytes | None, orders: bytes | None) -> bytes | None:
    text, had = _lines(now), "".join(_lines(own)).strip("\r\n")
    if orders is None:
        new = _without_orders(text, had)
        if len(new) == len(text):
            return now
    else:
        was = _lines(orders)
        if _anew(now, own, orders) is not None:
            return now
        steps = difflib.SequenceMatcher(None, [*map(_said, was)], [*map(_said, text)], autojunk=False)
        new = [x for how, _, _, a, b in steps.get_opcodes() if how in ("insert", "replace") for x in text[a:b]]
    more = "".join(new).strip("\r\n")
    if not more.strip():
        return own
    end = "\r\n" if "\r\n" in ("".join(_lines(own)) or more) else "\n"
    if had and had not in more:
        more = had + end * 2 + more.replace("\r\n", "\n").replace("\n", end)
    return (more + end).encode("utf-8", "surrogateescape")


def _times(now: bytes, own: bytes | None) -> bytes | None:
    def read(data: bytes | None) -> dict:
        try:
            got = json.loads(data or b"{}")
        except ValueError:
            return {}
        return got if isinstance(got, dict) and isinstance(got.get("tasks", []), list) else {}

    def its(one) -> bool:
        return isinstance(one, dict) and str(one.get("id")).startswith(SELF_CHECK[0]) \
            and str(one.get("prompt")).startswith(SELF_CHECK[1])

    try:
        doc, had = read(now), read(own)
        tasks, before = doc.get("tasks", []), had.get("tasks", [])
        left = [x for x in tasks if not its(x) or x in before]
        if len(left) == len(tasks):
            return now
        if not left:
            return own
        return (json.dumps({**had, **doc, "tasks": [*before, *(x for x in left if x not in before)]}, indent=2) + "\n").encode()
    except RecursionError:
        # (Nested so deep, it is none that Bernstein wrote.)
        return now


# ---- In a repository of a run's

# Has git keep what both sides wrote where two agents' branches change the same place of ORDERS, or of the file it is a link
#   to, in ``repo`` with the project at commit ``base``: an addition there costs no agent its other work. It goes before any
#   rule of the project's (gitattributes), and is in no file of its.
def both_sides(repo: Path, base: str) -> None:
    rules = []
    for path in dict.fromkeys((ORDERS, _file(repo, base, ORDERS)[0])):
        if "\n" not in path:
            name = re.sub(r'(["\\])', r"\\\1", re.sub(r"([\\*?\[])", r"\\\1", path))
            rules.append(f'"/{name}" merge=union\n')
    at = _in_git(repo, "info", "--git-common-dir")
    at.mkdir(exist_ok=True)
    _write(at / "attributes", os.fsencode("".join(rules)))


# Notes for the person, once the run is over, where those hold two versions of a line of the project's: what came to
#   ``branch`` of ``repo`` since commit ``base`` changed it twice.
def look_at_both(repo: Path, branch: str, base: str) -> None:
    for path in dict.fromkeys((ORDERS, _file(repo, base, ORDERS)[0])):
        for row in (_git(repo, "rev-list", "--merges", "--parents", f"{base}..{branch}") or b"").decode().splitlines():
            _, one, two, *_ = row.split()
            start = (_git(repo, "merge-base", one, two) or b"").decode().strip()
            sides = [_held(repo, at, path) for at in (one, start, two)]
            if any(mode not in ("100644", "100755") for mode, _ in sides):
                continue
            with tempfile.TemporaryDirectory() as d:
                files = [Path(d) / n for n in ("one", "start", "two")]
                for at, (_, data) in zip(files, sides, strict=True):
                    at.write_bytes(data or b"")
                got = subprocess.run(["git", "merge-file", "-p", "--diff3", *map(str, files)], cwd=d, capture_output=True,
                                     check=False).stdout
            # (Of each place both changed, what was there before; nothing where both only added.)
            if re.search(rb"^\|{7}[^\n]*\n(?!={7}\r?\n)", got, re.MULTILINE):
                tell(repo, f"Two agents changed the same lines of {path}: it holds both versions now, look at it.")
                break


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


def _in_git(at: Path, name: str, which: str = "--absolute-git-dir") -> Path | None:
    got = _git(at, "rev-parse", "--path-format=absolute", which)
    return Path(os.fsdecode(got.rstrip(b"\n"))) / name if got else None


# Writes ``data`` to ``to``. (No link that another agent could have put there is written through.)
def _write(to: Path, data: bytes) -> None:
    fd, new = tempfile.mkstemp(dir=to.parent)
    with open(fd, "wb") as f:
        f.write(data)
    os.replace(new, to)


# Notes the orders Bernstein just wrote in ``worktree``, and has git there look at no change of a file of times of the
#   project's own, which Bernstein writes over next.
def written(worktree: Path) -> None:
    data, at = _read(worktree / ORDERS), _in_git(worktree, NOTE)
    if data is not None and at is not None:
        _write(at, data)
    _git(worktree, "update-index", "--skip-worktree", TIMES)


# Notes that git puts the project's own text in place of the orders in ``worktree`` now, where there is one: from then on
#   its agent reads that, and git alone sees to what becomes of it.
def restored(worktree: Path) -> None:
    at = _in_git(worktree, NOTE)
    if at is not None and at.is_file() and _git(worktree, "cat-file", "-e", f"HEAD:{ORDERS}") is not None:
        _write(at, b"")


# Notes ``sentence`` for the person whose project ``repo`` is the copy of.
def tell(repo: Path, sentence: str) -> None:
    with contextlib.suppress(OSError):
        if (at := _in_git(repo, TOLD, "--git-common-dir")) is not None and sentence not in told(repo):
            with open(at, "a", encoding="utf-8") as f:
                f.write(" ".join(sentence.split()) + "\n")


# Returns: What was noted so, the first of it.
def told(repo: Path) -> list[str]:
    at = _in_git(repo, TOLD, "--git-common-dir")
    lines = (_read(at) or b"").decode("utf-8", "replace").split("\n") if at is not None else []
    return [x[:600] for x in lines if x][:20]


# Keeps what an agent left of ``path`` in ``worktree`` for the run's outputs. Returns: Its name there, "" for nothing.
def _left(worktree: Path, path: str) -> str:
    there, at = _read(worktree / path), _in_git(worktree, LEFT, "--git-common-dir")
    if there is None or at is None:
        return ""
    at.mkdir(exist_ok=True)
    name = f"{worktree.name}-{posixpath.basename(path)}"
    _write(at / name, there)
    return f"{LEFT}/{name}"


# Keeps what an agent left in ``worktree`` of SHARED, where it cannot be put on its branch (``why``), for the run's outputs.
def aside(worktree: Path, why: Exception) -> None:
    for path in SHARED:
        _left(worktree, path)
    tell(worktree, f"What an agent wrote in {ORDERS} or {TIMES} could not be put with the rest of its work ({why!r}): "
                   f"what it left there is in the folder {LEFT} of the run's outputs.")


# Makes branch ``branch`` of ``repo`` hold of SHARED what its agent wrote there, and nothing of Bernstein's, before it is
#   merged. ``start``: a commit from before its work, None for where it left the branch that is checked out. ``tree``: the
#   worktree it is checked out in, where that has another name. Errors: OSError, RuntimeError when that could not be (then
#   the branch is as it was).
def settled(repo: Path, branch: str, start: str | None = None, tree: Path | None = None) -> None:
    if tree is None and branch.startswith(BRANCHES):
        tree = repo / WORKTREES / branch.removeprefix(BRANCHES)
    if tree is not None and not (tree / ".git").is_file():
        tree = None
    tip = (_git(repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}") or b"").decode().strip()
    start = start or (_git(repo, "merge-base", "HEAD", branch) or b"").decode().strip()
    if not tip or not start:
        return
    note = _in_git(tree, NOTE) if tree is not None else None
    orders, rows = _read(note) if note is not None else None, []
    for path in SHARED:
        if path == TIMES or orders != b"":
            try:
                rows += _rows(repo, tree, start, tip, path, orders if path == ORDERS else None)
            except Exception as exc:  # noqa: BLE001 - the rest of its work is merged whatever went wrong here
                tell(repo, f"{path} is as an agent left it: what Bernstein wrote there could not be told from it ({exc!r}).")
                if tree is not None and (there := _read(tree / path)) is not None:
                    rows.append(("100644", there, path))
    if rows:
        _put(repo, tree, branch, tip, rows)


# The same for what an agent left in ``worktree``, which Bernstein is about to delete without having merged it.
def leaving(worktree: Path) -> None:
    repo = worktree.parents[len(Path(WORKTREES).parts)]
    branch = (_git(worktree, "symbolic-ref", "-q", "--short", "HEAD") or b"").decode("utf-8", "replace").strip()
    if branch and _git(repo, "merge-base", "--is-ancestor", branch, "HEAD") is None:
        settled(repo, branch, tree=worktree)


# Returns: What is to be changed of ``path`` on a branch, as _put takes it. ``orders``: those noted in ``tree``, if any.
def _rows(repo: Path, tree: Path | None, start: str, tip: str, path: str, orders: bytes | None) -> list[tuple]:
    rows: list[tuple] = []
    (kind, link), is_now = _held(repo, start, path), _held(repo, tip, path)
    at, mode, own = _file(repo, start, path)
    now_at, _, held = _file(repo, tip, path)
    there = _read(tree / path) if tree is not None else None
    if orders and (tree / path).is_symlink():
        # (The agent made it one.)
        to = os.fsencode(os.readlink(tree / path))
        return [("120000", to, path)] if is_now != ("120000", to) else []
    if is_now[0] == "120000" != kind:
        # (A link an agent put there goes as it is.)
        return []
    if kind == "120000" and is_now[0] != "120000":
        if not orders:
            # (So its agent would have it.)
            return []
        # (A link of the project's, which Bernstein put its orders in place of.)
        rows.append(("120000", link, path))
    if not mode:
        if orders and there is not None and kept(path, there, None, orders) is not None:
            tell(repo, f"What an agent wrote in {path} is left out: it is a link that leads to no file of the project.")
        return rows
    now = held
    if tree is not None and (path == TIMES or orders):
        now = there if there is not None else held
        if there is None and os.path.lexists(tree / path):
            tell(repo, f"What an agent left in place of {path} is left out: it is no file, or too large.")
    # (What the branch has of it goes before what the project had, unless Bernstein's own is in it.)
    was = own
    if held is not None and now_at == at and kept(path, held, own) == held:
        was = _before_it(tree, path, held)
    anew = _anew(now, own, orders) if orders and now is not None and (own or b"").strip() else None
    if orders and there is None and not os.path.lexists(tree / path):
        # An agent that deletes its orders has not seen what the project has there.
        want = own
        if own is not None:
            tell(repo, f"An agent deleted {path}, where it had Bernstein's orders and not your text, so yours stays.")
    elif anew == 0:
        # Nor has one that writes it anew with nothing of the project's text in it.
        want = own
        tell(repo, f"An agent wrote {path} anew, where it had Bernstein's orders and not your text, so yours stays. What it "
                   f"wrote is {_left(tree, path)} in the run's outputs.")
    else:
        want = kept(path, now, was, orders)
        if anew is not None and anew < 1:
            tell(repo, f"An agent put its own version of {path} in place of yours: look at what it took out.")
    if want != (held if now_at == at else own):
        rows.append((mode, want, at, *([was] if path == ORDERS else [])))
    return rows


# Returns: What ``path`` held on the branch of ``tree`` before ``held`` was put there by _put; ``held`` when it was not.
def _before_it(tree: Path | None, path: str, held: bytes) -> bytes | None:
    note = _in_git(tree, PUT) if tree is not None else None
    try:
        was, is_ = json.loads((_read(note) if note is not None else None) or b"[]")
    except ValueError:
        return held
    if path != ORDERS or is_ != _sha(tree, held):
        return held
    return _git(tree, "cat-file", "blob", was) if was else None


# Returns: The name git gives ``data``, which it keeps.
def _sha(at: Path, data: bytes) -> str:
    if (got := _git(at, "hash-object", "-w", "--stdin", give=data)) is None:
        raise RuntimeError("git could not keep it")
    return got.decode().strip()


# Commits ``rows``, [(kind, contents or None for none, name, of ORDERS what it held before that)], on ``branch`` of
#   ``repo``, which is at ``tip``; ``tree``: the worktree it is checked out in, None for ``repo`` itself.
#   Errors: OSError, RuntimeError when it could not.
def _put(repo: Path, tree: Path | None, branch: str, tip: str, rows: list) -> None:
    at = tree or repo
    index = {"GIT_INDEX_FILE": str(_in_git(at, f"{NOTE}-index"))}

    def git(*args: str, **more) -> str:
        if (got := _git(at, *args, **more)) is None:
            raise RuntimeError(f"git {args[0]} failed")
        return got.decode("utf-8", "replace").strip()

    given = b"".join(f"{mode if data is not None else 0} {_sha(at, data) if data is not None else '0' * 40}\t".encode()
                     + os.fsencode(path) + b"\0" for mode, data, path, *_ in rows)
    try:
        git("read-tree", tip, env=index)
        git("update-index", "-z", "--index-info", give=given, env=index)
        last = rows[-1]
        new = git("commit-tree", git("write-tree", env=index), "-p", tip, "-m",
                  f"{'Update' if last[1] is not None else 'Remove'} {last[2]}")
        git("update-ref", "-m", "commit: Haskap", f"refs/heads/{branch}", new, tip)
    finally:
        Path(index["GIT_INDEX_FILE"]).unlink(missing_ok=True)
    if tree is None:
        git("checkout", "-q", "-f", branch)
        return
    # (What its agent has checked out goes on from it, with Bernstein's own still out of git's sight.)
    for _, data, path, *_ in rows:
        if path not in SHARED and data is not None and (there := _read(tree / path)) is not None:
            # (Where CLAUDE.md is a link to it: with what its agent did there itself.)
            had = _held(repo, tip, path)[1]
            _write(tree / path, data if there == had else kept(ORDERS, _read(tree / ORDERS), there, _read(
                _in_git(tree, NOTE))) or data)
    git("update-index", "-z", "--index-info", give=given)
    if hidden := [p for _, d, p, *_ in rows if d is not None and p in SHARED]:
        git("update-index", "--skip-worktree", *hidden)
    for _, data, _, *was in rows:
        if was and data is not None:
            _write(_in_git(tree, PUT), json.dumps([_sha(at, was[0]) if was[0] is not None else "", _sha(at, data)]).encode())
