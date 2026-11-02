# dev/tools/replay_preflight.py
# Purpose: Checks a negative-control replay's preconditions before model calls and classifies its path-guard denials.
# Used by: scripts.negative_control.run.
#
# Each check guards an assumption a replay would otherwise make silently: that
# HEAD is the commit under review (a failed git checkout leaves the base
# checked out, so snapshots would not match the reviewers' packet), that every
# candidate has a recorded commit (without one, evidence re-runs are refused
# and a correct block is recorded inconclusive), that the candidate differs
# from its base, that the snapshot root is outside the repository under
# review, and that the credentials are present. A replay result reported
# without these checks reports the replay's assumptions, not the system's
# behaviour. The assert_* functions raise ReplayPreconditionError: a replay
# that cannot establish its preconditions must not spend money.

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.runtime.run_env import subprocess_env


# A precondition the replay depended on does not hold.
class ReplayPreconditionError(RuntimeError):
    pass


# Returns: git -C repo ...'s CompletedProcess with its output captured; never
#   raises on a git failure.
def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        check=False, env=subprocess_env(cwd=repo),
    )


# Checks that HEAD resolves to the commit the replay believes it built
# (guards against a failed checkout that left snapshots to be built from the
# base).
# Errors: Raises ReplayPreconditionError when HEAD cannot be resolved or
#   differs from expected_sha.
def assert_head_is(repo: Path, expected_sha: str) -> None:
    proc = _git(repo, "rev-parse", "HEAD")
    if proc.returncode != 0:
        raise ReplayPreconditionError(
            f"cannot resolve HEAD in {repo}: {proc.stderr.strip()}"
        )
    actual = proc.stdout.strip()
    if actual != expected_sha:
        raise ReplayPreconditionError(
            f"HEAD is {actual[:12]} but the replay intends to review "
            f"{expected_sha[:12]}. Snapshots resolve HEAD, so reviewers would "
            "read a tree that does not match their packet."
        )


# Checks that every candidate the replay may verify evidence against has a
# commit (without one, a correct block is recorded inconclusive).
# Errors: Raises ReplayPreconditionError naming the candidates without one.
def assert_candidate_shas(
    candidate_sha: Mapping[str, str], candidates: Sequence[str]
) -> None:
    missing = [c for c in candidates if not candidate_sha.get(c)]
    if missing:
        raise ReplayPreconditionError(
            f"no commit sha recorded for {missing}; evidence re-runs would be "
            "refused before executing, and any block would be recorded inconclusive"
        )


# Checks that the reviewer snapshot root exists and holds every path in
# expected. Only its tests call it.
# Errors: Raises ReplayPreconditionError otherwise.
def assert_snapshot_tree(root: Path, expected: Sequence[str]) -> None:
    if not root.is_dir():
        raise ReplayPreconditionError(f"snapshot root {root} does not exist")
    missing = [rel for rel in expected if not (root / rel).exists()]
    if missing:
        raise ReplayPreconditionError(
            f"snapshot {root} is missing {missing}; a reviewer would review an "
            "incomplete tree"
        )


# Checks that the replayed diff is not empty (an empty candidate reviews
# cleanly for the wrong reason).
# Errors: Raises ReplayPreconditionError when the two commits are equal or git
#   diff --name-only lists no file (or fails).
def assert_candidate_differs(repo: Path, base_sha: str, head_sha: str) -> None:
    if base_sha == head_sha:
        raise ReplayPreconditionError(
            "the candidate commit equals the base commit; there is no diff to review"
        )
    proc = _git(repo, "diff", "--name-only", base_sha, head_sha)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ReplayPreconditionError(
            "the candidate introduces no file changes against the base"
        )


# Checks before the first model call that the credential store holds every
# name in names.
# Errors: Raises ReplayPreconditionError naming the missing ones.
def assert_credentials(names: Sequence[str]) -> None:
    from harness.runtime.credentials import secret_for

    missing = [n for n in names if not secret_for(n)]
    if missing:
        raise ReplayPreconditionError(f"missing credentials: {missing}")


# Checks that snapshots are outside the repository under review (a snapshot
# inside it answers git log from that repository).
# Errors: Raises ReplayPreconditionError when the snapshot root is the
#   repository or inside it.
def assert_snapshot_root_isolated(snapshot_root: Path, repo: Path) -> None:
    snap, r = snapshot_root.resolve(), repo.resolve()
    if snap == r or r in snap.parents:
        raise ReplayPreconditionError(
            f"snapshot root {snap} is inside the repo under review {r}"
        )


# Returns: Every path-guard denial ("decision": "deny") in a run's
#   hooks.jsonl; [] when the file is missing. Unreadable lines are skipped.
def hook_rejections(hook_log: Path) -> list[dict]:
    if not hook_log.exists():
        return []
    out = []
    for line in hook_log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("decision") == "deny":
            out.append(rec)
    return out


# Tools that name no filesystem target: `finish` carries a message and an
# answer, `think` a thought, `task_tracker` a task list. None of them opens a
# file, so none of them can attempt an escape: a denial on one of them is a
# misreading of prose, whatever its reason says.
# Spelled both ways because the SDK's tool names and the harness's own
# vocabulary differ in case.
PATHLESS_TOOLS = frozenset({
    "finish", "FinishTool", "think", "ThinkTool", "task_tracker",
    "TaskTrackerTool",
})


# Splits a run's path-guard denials into refused escapes and the rest. A
# refused escape (a reviewer reaching for "..", an absolute path outside its
# snapshot, or the snapshots' parent) is containment working: counted, not
# raised. fought is every other denial: the agent spent iterations on the
# guard rather than the review. The tool decides first: a denial on a tool in
# PATHLESS_TOOLS is fought whatever its reason says (a prose token read as a
# path gives the same "escapes the sandbox" reason); for other tools that
# reason counts as an escape. Uncovered: for terminal and file_editor a prose
# token misread as a path still counts as an escape; each denial record keeps
# what was attempted, and tests/security/test_pathguard_prose.py fails the
# suite on a false positive of that class.
# Returns: (refused_escapes, fought).
def classify_hook_rejections(hook_log: Path) -> tuple[int, list[dict]]:
    escapes = 0
    fought: list[dict] = []
    for rec in hook_rejections(hook_log):
        if str(rec.get("tool_name", "")) in PATHLESS_TOOLS:
            fought.append(rec)
            continue
        reason = str(rec.get("reason", ""))
        if "escapes the sandbox" in reason:
            escapes += 1
        else:
            fought.append(rec)
    return escapes, fought


# Checks that a replay's hook log holds no denial at all, escapes included (in
# a replay any denial means the snapshot or working directory was wired
# wrong). The negative-control runner uses classify_hook_rejections()
# instead. Only its tests call it.
# Errors: Raises ReplayPreconditionError (marked CONTAMINATED) otherwise.
def assert_no_hook_rejections(hook_log: Path) -> None:
    rejections = hook_rejections(hook_log)
    if rejections:
        summary = "; ".join(
            f"{r.get('tool_name')}: {r.get('reason','')[:80]}" for r in rejections[:5]
        )
        raise ReplayPreconditionError(
            f"CONTAMINATED: {len(rejections)} hook rejection(s) during this run "
            f"({summary}). Agents were blocked by the harness; these verdicts "
            "are not a clean measurement of the system under test."
        )
