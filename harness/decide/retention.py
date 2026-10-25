# harness/decide/retention.py
# Purpose: Proposes archived runs, leftover worktrees and working copies for deletion, and deletes exactly a shown plan.
# Used by: harness.cli (`harness prune`; a new run's copy place, prune_siblings).
# plan, worktree_plan, copy_plan and sibling_plan select and delete nothing; delete removes exactly
# what a returned Plan names. `harness prune` prints the plan and deletes that same Plan only with
# --delete, so nothing goes without being shown first. Off by default with no configuration
# that turns it on: retention runs only when a person runs it. The one exception is Haskap's own
# extra working copies (sibling_plan): made by Haskap while another run held a repository's copy,
# each is removed when the next run of that repository starts, once nothing needs it.
# Archive policies, and what each is wrong about: older_than (age; blind to a run's worth),
# keep_newest (count; bounds the directory, but what is kept depends on how much was run),
# larger_than (size; prunes the few outliers). None knows what a run is worth, which is why
# `protect` exists and every selection is a proposal. Never proposed: runs named in protect,
# runs whose archive.json has no readable summary, and runs whose status may still be
# approved (PUBLISHABLE by default).

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from harness.record.statuses import PUBLISHABLE
from harness.runtime.repo_copy import WORKTREE_DIR

# Never proposed for deletion, whatever a policy says. A run that could not be
# summarised is the one most likely to be interesting (it is the shape of an
# artifact this version does not understand), and deleting what you cannot
# read is how you stop being able to find out why.
ALWAYS_PROTECT_UNREADABLE = True


# One run, worktree or working copy a policy proposes removing, with its size, age, status
# and the reason.
@dataclass(frozen=True)
class Candidate:
    run_id: str
    path: Path
    bytes: int
    age_days: float
    status: str
    reason: str


# What would be deleted (candidates), what was spared and why (protected), and how many
# entries were scanned.
@dataclass
class Plan:
    candidates: list[Candidate] = field(default_factory=list)
    protected: list[tuple[str, str]] = field(default_factory=list)
    scanned: int = 0

    # The total size of the candidates.
    @property
    def bytes(self) -> int:
        return sum(c.bytes for c in self.candidates)


# Returns: Bytes in the run directory's top-level files (0 when it cannot be listed).
def _size(run_dir: Path) -> int:
    total = 0
    try:
        for entry in run_dir.iterdir():
            if entry.is_file():
                total += entry.stat().st_size
    except OSError:
        return 0
    return total


# Returns: When the archive was written, from its marker's `ts` (POSIX seconds), or None (the
#   run is then kept as newest). Not the directory's mtime: a confined process can set file
#   times (Landlock does not govern metadata), which could make a recent run look old.
def _recorded_time(run_dir: Path) -> float | None:
    raw = (_read_marker(run_dir) or {}).get("ts")
    try:
        return datetime.fromisoformat(str(raw)).timestamp()
    except (TypeError, ValueError):
        return None


# Returns: The run's archive.json as a dict, or None when it is missing, unreadable or not an object.
def _read_marker(run_dir: Path) -> dict | None:
    try:
        raw = json.loads((run_dir / "archive.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


# Selects archived runs for deletion; deletes nothing.
# Inputs: older_than_days, keep_newest and larger_than_mb are the policies (any one selects
#   a run); protect names runs to spare; protect_statuses are statuses never proposed
#   (default PUBLISHABLE: pruning one would delete the record `harness publish` checks);
#   now overrides the current time.
# Returns: A Plan. With no policy, nothing is selected. Age comes from the marker's recorded
#   time (a run without one counts as newest, age 0); runs without a readable summary are
#   protected. A missing archive root gives an empty plan.
def plan(
    *,
    archive_root: Path,
    older_than_days: float | None = None,
    keep_newest: int | None = None,
    larger_than_mb: float | None = None,
    protect: Sequence[str] = (),
    # Everything a person may still approve: pruning one would delete the
    # record `harness publish` checks the candidate against.
    protect_statuses: Iterable[str] = PUBLISHABLE,
    now: float | None = None,
) -> Plan:
    now = time.time() if now is None else now
    root = Path(archive_root)
    out = Plan()
    protected_ids = set(protect)
    protected_statuses = set(protect_statuses)

    try:
        found = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        return out            # no archive is not an error; there is nothing to prune
    # Newest first by recorded time; a run with none counts as newest (kept).
    recorded = {d: _recorded_time(d) for d in found}
    dirs = sorted(found, key=lambda d: (recorded[d] is None, recorded[d] or 0.0),
                  reverse=True)

    out.scanned = len(dirs)
    if older_than_days is None and keep_newest is None and larger_than_mb is None:
        return out

    for index, d in enumerate(dirs):
        when = recorded[d]
        age_days = (now - when) / 86400 if when is not None else 0.0

        marker = _read_marker(d)
        summary = (marker or {}).get("summary") or {}
        status = str(summary.get("status") or "")

        if d.name in protected_ids:
            out.protected.append((d.name, "named on the command line"))
            continue
        # Both shapes of "cannot describe": no marker at all, and a marker
        # without a summary. Either way this version cannot say what the
        # run was, and a policy that deletes on age alone would remove exactly
        # the runs whose format is least understood.
        if ALWAYS_PROTECT_UNREADABLE and not summary:
            out.protected.append(
                (d.name,
                 ("no readable archive.json; refusing to delete what this "
                  "version cannot describe")))
            continue
        if status in protected_statuses:
            out.protected.append((d.name, f"status {status!r} is protected"))
            continue

        size = _size(d)
        reasons = []
        if older_than_days is not None and age_days > older_than_days:
            reasons.append(f"{age_days:.0f} days old (limit {older_than_days:g})")
        if keep_newest is not None and index >= keep_newest:
            reasons.append(f"#{index + 1} newest (keeping {keep_newest})")
        if larger_than_mb is not None and size > larger_than_mb * 1e6:
            reasons.append(f"{size / 1e6:.1f}MB (limit {larger_than_mb:g}MB)")
        if not reasons:
            continue

        out.candidates.append(Candidate(
            run_id=d.name, path=d, bytes=size, age_days=age_days,
            status=status or "(no summary)", reason="; ".join(reasons)))
    return out


# Returns: Every existing directory a worktree could be in: the configured worktree root and
#   <copy>/<WORKTREE_DIR> for each directory under copy_root (a run puts its worktrees inside
#   its working copy, and a killed run leaves them there).
def worktree_roots(*, configured: Path, copy_root: Path) -> list[Path]:
    roots = [Path(configured)]
    try:
        roots += [d / WORKTREE_DIR for d in Path(copy_root).iterdir() if d.is_dir()]
    except OSError:
        pass
    return [r for r in roots if r.is_dir()]


# Proposes the worktrees left behind by runs that are no longer going (a SIGKILLed run never
#   runs the `finally` that removes its own). The directory name carries the run id
#   (harness.runtime.git_ops.worktrees_by_run). A worktree holds no committed result (its
#   branch outlives the directory), so removing one discards a copy, not the work.
# Inputs: live_run_ids are runs to spare (harness.cli passes heartbeat.live_runs); with none,
#   every worktree found is proposed.
# Returns: A Plan.
def worktree_plan(*, worktree_root: Path | Iterable[Path],
                  live_run_ids: Iterable[str] = ()) -> Plan:
    from harness.runtime.git_ops import worktrees_by_run

    live = set(live_run_ids)
    out = Plan()
    roots = ([Path(worktree_root)] if isinstance(worktree_root, (str, Path))
             else [Path(r) for r in worktree_root])
    by_run: dict[str, list[Path]] = {}
    for root in roots:
        for run_id, paths in worktrees_by_run(root).items():
            by_run.setdefault(run_id, []).extend(paths)
    out.scanned = sum(len(v) for v in by_run.values())
    for run_id, paths in sorted(by_run.items()):
        if run_id in live:
            out.protected.append((run_id, "this run is still going"))
            continue
        for path in paths:
            out.candidates.append(Candidate(
                run_id=path.name, path=path, bytes=_size_tree(path),
                age_days=0.0, status=run_id,
                reason="left by a run that is no longer going"))
    return out


# Returns: Bytes of every file under `path`, symlinks not followed; unreadable entries skipped.
def _size_tree(path: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path, onerror=lambda _e: None):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                continue
    return total


# Proposes working copies not provably in use. Only a copy whose lock holder is provably gone,
#   or that has no lock, is a candidate: a lock held by a live run, or one this process cannot
#   evaluate (unreadable, another host, a pid it may not signal), protects the copy, and that
#   protection cannot be released. A copy holding harness/* branches the origin's HEAD does not
#   contain (every candidate branch when the origin is missing) is also protected, because
#   nothing is pushed and that branch is the only place the work exists; naming it in
#   `release` lifts this second protection. A copy whose branches cannot be read is
#   protected the same way.
# Returns: A Plan.
def copy_plan(*, copy_root: Path, release: Sequence[str] = ()) -> Plan:
    from harness.runtime.repo_copy import (
        CopyError,
        candidate_branches,
        head_of,
        is_in_use,
        lock_holder,
        origin_of,
        unmerged_branches,
    )

    out = Plan()
    root = Path(copy_root)
    try:
        dirs = sorted(d for d in root.iterdir() if d.is_dir())
    except OSError:
        return out

    out.scanned = len(dirs)
    for d in dirs:
        in_use = is_in_use(d)
        if in_use is True:
            holder = lock_holder(d) or {}
            out.protected.append(
                (d.name, (f"held by run {holder.get('run_id', '?')} "
                          f"(pid {holder.get('pid', '?')})")))
            continue
        if in_use is None:
            out.protected.append(
                (d.name, ("a lock this process cannot evaluate; refusing to "
                          "guess that the run behind it is gone")))
            continue
        # Against the *origin's* HEAD, not the copy's. The copy's HEAD sits on
        # whichever branch was checked out at the end of the last run, which
        # makes that branch look merged into itself, so the accepted work,
        # the one branch this protection exists for, would be the only one
        # unprotected. An origin that has gone missing leaves every branch in
        # the unmerged set, which protects the copy.
        origin = origin_of(d)
        base = head_of(origin) if origin else ""
        try:
            unmerged = (unmerged_branches(d, base) if base
                        else candidate_branches(d))
        except CopyError:
            # Unreadable is not empty: what it holds cannot be told, so it is kept.
            if d.name not in set(release):
                out.protected.append(
                    (d.name, ("its branches could not be read, so whether it holds work the "
                              f"origin does not have cannot be told; pass --release {d.name} "
                              "to delete it anyway")))
                continue
            out.candidates.append(Candidate(
                run_id=d.name, path=d, bytes=_size_tree(d), age_days=0.0,
                status="not in use", reason=("released by name; its branches could not be "
                                             "read, so what it destroys is unknown")))
            continue
        if unmerged and d.name not in set(release):
            out.protected.append(
                (d.name, (f"{len(unmerged)} branch(es) hold work the origin "
                          f"does not have, e.g. {unmerged[0]}; pass "
                          f"--release {d.name} to delete it anyway")))
            continue
        reason = "no live run holds this copy"
        if unmerged:
            reason = (f"released by name; this destroys {len(unmerged)} "
                      f"branch(es): {', '.join(sorted(unmerged))}")
        out.candidates.append(Candidate(
            run_id=d.name, path=d, bytes=_size_tree(d), age_days=0.0,
            status="not in use", reason=reason))
    return out


# Proposes the extra working copies of origin (<key>-2 to <key>-99 under copy_root, made while
#   another run held its copy: harness.runtime.repo_copy.place_for) that nothing needs: copy_plan's
#   candidates among them (no live run holds it; no branch holds work the origin does not have),
#   less each copy a run under runs_root recorded as its own (harness.runtime.workcopy_state)
#   when that run has no outcome yet or its last outcome a resume continues or a person approves
#   (statuses RESUMABLE, RESUMABLE_WITH_APPROVAL, PUBLISHABLE). The first copy (<key>) is never
#   proposed: the next run reuses it.
# Returns: A Plan (protected: the extra copies kept, with why).
def sibling_plan(*, origin: Path, copy_root: Path, runs_root: Path) -> Plan:
    import re

    from harness.record.jsonl import read_jsonl
    from harness.record.statuses import RESUMABLE, RESUMABLE_WITH_APPROVAL
    from harness.runtime import workcopy_state
    from harness.runtime.repo_copy import key_for

    root = Path(copy_root).expanduser().resolve()
    extra = re.compile(re.escape(key_for(origin)) + r"-([2-9]|[1-9][0-9])")
    keep = RESUMABLE | RESUMABLE_WITH_APPROVAL | set(PUBLISHABLE)
    needed: dict[str, str] = {}
    try:
        run_dirs = [d for d in Path(runs_root).iterdir() if d.is_dir()]
    except OSError:
        run_dirs = []
    for d in run_dirs:
        try:
            copy = Path(str((workcopy_state.recorded(d).get("copy") or {}).get("path") or ""))
        except Exception:  # noqa: BLE001 - an unreadable record names no copy
            copy = Path()
        if copy.parent != root or not extra.fullmatch(copy.name):
            continue
        try:
            ends = [e.get("status") for e in read_jsonl(d / "audit.jsonl") if e.get("event") == "ticket_outcome"]
        except (OSError, ValueError):
            ends = []
        if not ends or ends[-1] in keep:
            needed.setdefault(copy.name, d.name)
    full = copy_plan(copy_root=root)
    out = Plan()
    out.protected = [(n, why) for n, why in full.protected if extra.fullmatch(n)]
    for c in full.candidates:
        if not extra.fullmatch(c.path.name):
            continue
        if c.path.name in needed:
            out.protected.append((c.path.name, (f"run {needed[c.path.name]} can still continue or be "
                                                "approved from it")))
        else:
            out.candidates.append(c)
    out.scanned = len(out.candidates) + len(out.protected)
    return out


# Removes the extra working copies of origin that nothing needs (sibling_plan); except, the one
#   at keep (the place a run is about to take).
# Returns: The names removed.
def prune_siblings(*, origin: Path, copy_root: Path, runs_root: Path, keep: Path | None = None) -> list[str]:
    p = sibling_plan(origin=origin, copy_root=copy_root, runs_root=runs_root)
    if keep is not None:
        p.candidates = [c for c in p.candidates if Path(c.path).resolve() != Path(keep).resolve()]
    return delete(p)[0]


# Returns: The proposal as text for a person to read before agreeing to it.
def format_plan(p: Plan, *, archive_root: Path) -> str:
    lines = [f"archive: {archive_root}", f"scanned: {p.scanned} run(s)"]
    if not p.candidates:
        lines.append("nothing selected for deletion")
    else:
        lines.append(f"would delete {len(p.candidates)} run(s), "
                     f"{p.bytes / 1e6:.1f}MB:")
        for c in sorted(p.candidates, key=lambda c: -c.bytes):
            lines.append(f"  {c.run_id:<24} {c.bytes / 1e6:>6.2f}MB  "
                         f"{c.status:<22} {c.reason}")
    if p.protected:
        lines.append(f"protected ({len(p.protected)}):")
        for run_id, why in p.protected:
            lines.append(f"  {run_id:<24} {why}")
    return "\n".join(lines)


# Removes exactly the directories the plan names (shutil.rmtree each), so what is removed is
#   what was shown; it never recomputes the selection.
# Returns: (deleted ids, [(id, error)] for each OSError; the rest are still attempted).
def delete(p: Plan) -> tuple[list[str], list[tuple[str, str]]]:
    import shutil

    deleted: list[str] = []
    failed: list[tuple[str, str]] = []
    for c in p.candidates:
        try:
            shutil.rmtree(c.path)
            deleted.append(c.run_id)
        except OSError as exc:
            failed.append((c.run_id, str(exc)))
    return deleted, failed
