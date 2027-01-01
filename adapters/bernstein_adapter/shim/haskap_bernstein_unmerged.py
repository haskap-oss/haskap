# adapters/bernstein_adapter/shim/haskap_bernstein_unmerged.py
# Purpose: The work of Bernstein's agents that is not in what a run brings back: a branch one of its quality gates or rules
#   refused, or that could not be merged with another agent's. Bernstein calls the task done all the same. What counts is
#   git: each agent's branch of the run is compared with the one the work is merged on. The work of each such branch is put
#   in the run's outputs as a patch, and the person is told which task it was, why, and where its work is. (What the person
#   took back themselves with `bernstein undo` is no such work; its task is only not counted as one that is in the project.)
# Used by: adapters/bernstein_adapter/shim/haskap_bernstein_run.py; tests/entries/test_bernstein_unmerged.py.

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
from pathlib import Path

import haskap_bernstein_own as own

# Where Bernstein has its agents' branches: at work, with what an agent had not committed, and once it deleted one.
REFS = re.compile(r"refs/(?:heads/agent/|heads/salvage/|graveyard/)(.+?)(?:-\d{8}T\d{6}Z(?:-\d+)?)?")
# The folder of the run's outputs for the patches, and how a task is that is done.
FOLDER, DONE = "not-merged", ("done", "closed")


# Returns: {the name git has for an agent's branch in ``repo``: its commit}.
def branches(repo: Path) -> dict[str, str]:
    got = own._git(repo, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/agent", "refs/heads/salvage",
                   "refs/graveyard") or b""
    rows = (x.split(" ", 1) for x in got.decode("utf-8", "replace").splitlines())
    return {name: sha for sha, name in rows if REFS.fullmatch(name)}


# Returns: Whether all of commit ``tip`` is in ``branch`` of ``repo``, and the files where it cannot be put there.
def _is_in(repo: Path, tip: str, branch: str) -> tuple[bool, list[str]]:
    if own._git(repo, "merge-base", "--is-ancestor", tip, branch) is not None:
        return True, []
    got = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", branch, tip], cwd=repo,
                         capture_output=True, check=False)
    tree, *files = got.stdout.decode("utf-8", "replace").strip("\0").split("\0")
    now = (own._git(repo, "rev-parse", f"{branch}^{{tree}}") or b"").decode().strip()
    return got.returncode == 0 and tree == now, [f for f in files if f] if got.returncode == 1 else []


# Returns: {an agent's session: its tasks}, as Bernstein noted them for its runs in ``repo``.
def _tasks_of(repo: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for at in (repo / ".sdd" / "runs").glob("*/journal.jsonl"):
        for row in _rows(at):
            ids = row.get("task_ids") if isinstance(row.get("task_ids"), list) else [row.get("task_id")]
            if row.get("agent_id") and any(ids):
                seen = out.setdefault(str(row["agent_id"]), [])
                seen += [str(i) for i in ids if i and str(i) not in seen]
    return out


def _rows(at: Path) -> list[dict]:
    out = []
    for line in (own._read(at) or b"").decode("utf-8", "replace").split("\n"):
        with contextlib.suppress(ValueError, RecursionError):
            if isinstance(row := json.loads(line), dict):
                out.append(row)
    return out


# Returns: Why Bernstein did not merge the work of ``session``, done for ``tasks``, in words for a sentence; ``clash``: the
#   files where it does not go together with what was merged.
def _why(repo: Path, session: str, tasks: list[str], clash: list[str]) -> str:
    runtime = repo / ".sdd" / "runtime"
    said = [r for r in _rows(runtime / "refused_merges.jsonl") if r.get("session_id") == session]
    why = " ".join(str(said[-1].get("detail") or said[-1].get("reason")).split())[:300].removeprefix("refused: ") if said else ""
    if said and said[-1].get("reason") == "quality-gates-blocked":
        gates = []
        for task in tasks:
            with contextlib.suppress(ValueError, RecursionError, AttributeError, TypeError):
                got = json.loads(own._read(runtime / "gates" / f"{Path(task).name}.json") or b"{}")
                for g in [g for g in got.get("results") or [] if g.get("blocked")]:
                    more = " ".join(str(g.get("details") or "").split())[:200].rstrip(".")
                    gates.append(f"\"{g.get('name')}\"" + (f" ({more})" if more else ""))
        return f"it did not pass Bernstein's quality gate {' and '.join(gates)}" if gates else why
    if clash:
        return "it changes the same places as other work, in " + ", ".join(clash[:5]) + (
            f" and {len(clash) - 5} more" if len(clash) > 5 else "")
    return f"Bernstein did not merge it: {why}" if why else "Bernstein did not merge it"


# Returns: The agents' sessions whose work was merged on ``branch`` of ``repo`` since ``base`` and taken back there (`bernstein
#   undo` has git revert it; nothing in Bernstein does so by itself): every file it changed is as it was before.
def _taken_back(repo: Path, branch: str, base: str) -> list[str]:
    def rows(*words: str) -> list[str]:
        return [x for x in (own._git(repo, *words) or b"").decode("utf-8", "replace").split("\0") if x]

    out = []
    if rows("log", "-z", "--format=%H", "--grep=^This reverts commit ", f"{base}..{branch}"):
        for row in rows("log", "-z", "--merges", "--format=%H %P %s", f"{base}..{branch}"):
            if found := re.fullmatch(r"(\w+) (\w+) \w+ .*\bagent/([\w.-]+).*", row):
                merge, first, session = found.groups()
                files = rows("diff", "--name-only", "--no-renames", "-z", first, merge)
                if files and own._git(repo, "--literal-pathspecs", "diff", "--quiet", first, branch, "--", *files) is not None:
                    out.append(session)
    return out


# Puts in folder FOLDER of ``out`` the work of each agent's branch of ``repo`` that is not in ``branch``, but for those there
#   were ``before`` the run (branches) and a try of a task whose work another one brought. ``tasks``: all of the run's tasks;
#   ``rows``: as they ended (haskap_bernstein_run.ended), of which those without their work get "merged": False, those
#   with a part of it "part" (Bernstein merges what an agent committed, and keeps the rest of its files for itself), and those
#   whose work the person took back "undone".
# Returns: What the person should know of it, a sentence each.
def put_by(repo: Path, branch: str, base: str, before: dict[str, str], tasks: list[dict], rows: list[dict],
           out: Path) -> list[str]:
    ids, left = _tasks_of(repo), []
    for name, tip in branches(repo).items():
        if before.get(name) != tip and not any(tip == t for _, t, _ in left):
            there, clash = _is_in(repo, tip, branch)
            if not there:
                left.append((name, tip, clash))
    # (Of two commits of one agent, where one goes on from the other, the later one.)
    left = [x for x in left if not any(x is not y and own._git(repo, "merge-base", "--is-ancestor", x[1], y[1]) is not None
                                       for y in left)]
    brought = {(i, s) for said in (own._git(repo, "log", "--merges", "--format=%s", f"{base}..{branch}") or b"").decode(
        "utf-8", "replace").splitlines() for s in re.findall(r"\bagent/([\w.-]+)", said) for i in ids.get(s, [])}
    found = []
    for name, tip, clash in left:
        session = REFS.fullmatch(name)[1]
        part = [i for i in ids.get(session, []) if (i, session) in brought]
        mine = [i for i in ids.get(session, []) if i in part or i not in {t for t, _ in brought}]
        start = (own._git(repo, "merge-base", branch, tip) or b"").decode().strip()
        patch = own._git(repo, "diff", "--binary", "--no-renames", "--no-ext-diff", "--no-textconv", start, tip, "--", ".",
                         *(f":(exclude){p}" for p in own.OWN)) if start else None
        if patch == b"" or ids.get(session) and not mine:
            continue
        for row in rows:
            if row["id"] in mine:
                row["merged"] = "part" if row["id"] in part else False
        found.append((name, session, mine, clash, patch, bool(part)))
    undone = {i for session in _taken_back(repo, branch, base) for i in ids.get(session, [])}
    for row in rows:
        if row["id"] in undone and "merged" not in row:
            row["merged"] = "undone"
    said = []
    for name, session, mine, clash, patch, part in found:
        what = {(t.get("role"), " ".join(str(t.get("title") or "").split())) for t in tasks if t.get("id") in mine}
        now = [r for r in rows if (r["role"], r["title"]) in what]
        if now and all(r["status"] in DONE and r.get("merged", True) is True for r in now):
            continue
        titles = [t for _, t in sorted(what, key=str)]
        where = _written(out, "-".join([*titles, session]), patch)
        whose = " and ".join(f"\"{t[:120]}\"" for t in titles) or f"agent {session}"
        why = _why(repo, session, mine, clash) if clash or not part else "its agent ended before it had committed all of it"
        said.append(f"{'Part of the' if part else 'The'} work of {whose} is not in your project: {why}. "
                    + (f"It is the patch {where} in the run's outputs." if where else
                       f"It is on {name.removeprefix('refs/heads/')} in Bernstein's copy of the project, {repo}.")
                    # (Bernstein tells that agent neither whose work it was nor where.)
                    + (" Bernstein had another agent settle it: see whether what that one did is enough." if any(
                        r["title"] in {f"[CONFLICT] {t[:80]}" for t in titles} and r["status"] in DONE
                        and r.get("merged", True) for r in rows) else ""))
    # (An agent that was ended at work.)
    for session, of in ids.items():
        at = repo / own.WORKTREES / session
        titles = [t for t in dict.fromkeys(r["title"] for r in rows if r["id"] in of and r["status"] not in DONE)]
        if titles and (at / ".git").is_file() and own._git(at, "status", "--porcelain"):
            said.append(f"What was begun of {' and '.join(f'"{t[:120]}"' for t in titles)} is in {at}.")
    return said


# Returns: The name in the run's outputs ``out`` of ``patch``, written there under ``name``, with a number where there is one of
#   that name; "" when it could not be.
def _written(out: Path, name: str, patch: bytes | None) -> str:
    if patch is None:
        return ""
    name = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[-100:]
    at, n = out / FOLDER / f"{name}.patch", 1
    try:
        at.parent.mkdir(exist_ok=True)
        while os.path.lexists(at):
            n += 1
            at = at.with_name(f"{name}-{n}.patch")
        own._write(at, patch)
    except OSError:
        return ""
    return f"{FOLDER}/{at.name}"
