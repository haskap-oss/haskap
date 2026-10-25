# harness/record/lineage.py
# Purpose: Resolves a run's lineage: the run and every run it continues, nearest first.
# Used by: harness.agents.{resume_lineage,resume_notes,sdk_stages}, harness.cli,
#   harness.decide.execution_evidence, harness.delegation, harness.loop.engine,
#   harness.record.{claims,escalation_facts,resume_needs,run_build,taken_up,work_plan},
#   harness.research.{dependency_search,evidence_gate,search_switch,search_usage},
#   harness.runtime.{sandbox,workcopy_state}, harness.specialists.{documentation,engine},
#   harness.subscription.{continuation,planning_requests,request_budget,request_ledger},
#   harness.ui.{context_view,process_graph,reader,run_graph,server,taken_up_said},
#   harness.workflow.estimate.
# The one resolver of "the runs this run continues": every lineage walk (the graph, the
# context view, the evidence, the working copy, successors) uses it, with one limit
# (LIMIT) and the same places (the archive included), so what the Graph tab shows is
# what a resume reads, and no decision reads only the run directly before.
# The edge is `run_start.resumed_from`, read from the run's records up to its first
# `run_start`; `run_resumed` events are never read as an edge. The process graph also
# follows a start adopted on a newer commit (`newer_base_adopted.from_run_id`, with
# walk(newer_base=True)) where a run resumes nothing; no resume decision does.
# A run named in a record is looked for beside the run that names it, then in the other
# registered places of the same installation (its runs folder and archive), never in
# another Haskap installation's data (harness.runtime.own_data.refusal). A name that is
# not a plain folder name is never followed. Read only.

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

# Far beyond any real chain; a bound so a damaged record cannot loop. The one
# limit: every reader of a lineage stops at the same run.
LIMIT = 64
_NAME = re.compile(r"[A-Za-z0-9][\w.-]*")
# Each installation's places (its runs folder and archive), as registered.
_PLACES: list[tuple[Path, ...]] = []
_LOCK = threading.Lock()


# Returns: The path with "~" expanded and every symlink resolved.
def _real(p: Path | str) -> Path:
    return Path(os.path.realpath(os.path.expanduser(str(p))))


# Registers the places one installation keeps runs in (its runs folder and archive), so a
#   lineage walk from a run in one of them also looks in the others. Called at start by
#   harness.cli (through register_config) and by the UI server.
# Side effects: Adds the resolved group to the process-wide _PLACES list (under _LOCK).
def register(*places: Path | str | None) -> None:
    group = tuple(dict.fromkeys(_real(p) for p in places if p))
    if not group:
        return
    with _LOCK:
        if group not in _PLACES:
            _PLACES.append(group)


# Registers the configuration's runs folder and archive (an archive root that cannot be
#   resolved is skipped).
def register_config(config) -> None:
    places = [getattr(config, "runs_root", None)]
    with contextlib.suppress(Exception):
        places.append(config.resolved_archive_root)
    register(*places)


# Returns: `folder` first, then the other registered places grouped with it: where a run
#   beside it may also be.
def places_of(folder: Path | str) -> tuple[Path, ...]:
    here = _real(folder)
    with _LOCK:
        groups = [g for g in _PLACES if here in g]
    return tuple(dict.fromkeys([Path(folder), *(p for g in groups for p in g if p != here)]))


# Returns: True for a plain folder name: not ".", "..", no "/", and matching _NAME.
def _plain(name: str) -> bool:
    return bool(name) and name not in (".", "..") and "/" not in name \
        and _NAME.fullmatch(name) is not None


# Yields the run's audit.jsonl records in order, up to and including its `run_start`
#   unless `whole`. Lines that are not JSON objects are skipped; an unreadable file yields nothing.
def _rows(run_dir: Path, *, whole: bool):
    with contextlib.suppress(OSError), open(Path(run_dir) / "audit.jsonl", "rb") as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                yield e
                if not whole and e.get("event") == "run_start":
                    return


# Returns: The run's first `run_start` record, or {}.
def start_of(run_dir: Path | str) -> dict:
    return next((e for e in _rows(Path(run_dir), whole=False) if e.get("event") == "run_start"), {})


# Returns: The run `run_dir` continues (its run_start.resumed_from), or "".
def origin_of(run_dir: Path | str) -> str:
    return str(start_of(run_dir).get("resumed_from") or "")


# Returns: (previous run id, how): resumed_from with "resumed"; else, with newer_base, the
#   first `newer_base_adopted.from_run_id` with "newer_base"; ("", how) when there is none.
def _edge(run_dir: Path, newer_base: bool) -> tuple[str, str]:
    if not newer_base:
        return origin_of(run_dir), "resumed"
    rows = list(_rows(run_dir, whole=True))
    start = next((e for e in rows if e.get("event") == "run_start"), {})
    if start.get("resumed_from"):
        return str(start["resumed_from"]), "resumed"
    return next((str(e.get("from_run_id") or "") for e in rows
                 if e.get("event") == "newer_base_adopted"), ""), "newer_base"


# Returns: root/name when name is a run id that does not lie or resolve in another Haskap
#   installation's data, else None. Existence is not checked.
def _in_place(name: str, root: Path) -> Path | None:
    from harness.runtime import own_data

    d = own_data.run_named(root, name)
    return None if d is None or own_data.refusal(d) else d


# Returns: True when the name is unusable in any of the places (not a run name) or what it
#   names there exists and is another installation's.
def _foreign(name: str, places: Iterable[Path]) -> bool:
    from harness.runtime import own_data

    for root in places:
        d = own_data.run_named(root, name)
        if d is None or (os.path.lexists(d) and own_data.refusal(d)):
            return True
    return False


# Returns: The run directory `name` in `near` (a runs folder), in the places grouped with
#   it or in extra_roots, whose audit.jsonl exists and which is not another installation's;
#   None when the name is not plain or no such run exists.
def find(name: str, near: Path | str, *, extra_roots: Iterable[Path] = ()) -> Path | None:
    if not _plain(str(name or "")):
        return None
    from harness.runtime import own_data

    for root in dict.fromkeys([*places_of(near), *(Path(r) for r in extra_roots if r)]):
        d = Path(root) / name
        if (d / "audit.jsonl").is_file() and not own_data.refusal(d):
            return d
    return None


# Walks the lineage from run_dir.
# Returns: [(run_dir, ""), (previous run, how), ...] nearest first, each run once, at most
#   `limit` entries, where how is "resumed" or (with newer_base) "newer_base". A run named
#   but not found is listed last at the path where it would be (its folder may still
#   hold what a reader needs), unless that place is another installation's. The walk
#   stops at a name that is not plain or was already seen.
def walk(run_dir: Path | str, *, newer_base: bool = False, extra_roots: Iterable[Path] = (),
         limit: int = LIMIT) -> list[tuple[Path, str]]:
    run_dir = Path(run_dir)
    extra = tuple(Path(r) for r in extra_roots if r)
    out = [(run_dir, "")]
    seen = {run_dir.name}
    cur = run_dir
    while len(out) < limit:
        prev, how = _edge(cur, newer_base)
        if not _plain(prev) or prev in seen:
            break
        seen.add(prev)
        found = find(prev, cur.parent, extra_roots=extra)
        if found is None:
            if not _foreign(prev, (*places_of(cur.parent), *extra)):
                out.append((cur.parent / prev, how))
            break
        out.append((found, how))
        cur = found
    return out


# Returns: run_dir and the runs it continues, nearest first, each once (walk without newer_base).
def dirs(run_dir: Path | str, *, extra_roots: Iterable[Path] = (), limit: int = LIMIT) -> list[Path]:
    return [d for d, _ in walk(run_dir, extra_roots=extra_roots, limit=limit)]


# Returns: The runs run_dir continues, nearest first, without run_dir itself.
def before(run_dir: Path | str, **kw) -> list[Path]:
    return dirs(run_dir, **kw)[1:]


# Returns: The run run_dir directly continues, where it is (or would be), or None.
def parent(run_dir: Path | str) -> Path | None:
    got = dirs(run_dir, limit=2)
    return got[1] if len(got) > 1 else None


# Returns: run_id (a run of runs_root or of a place grouped with it) and the runs it
#   continues, nearest first; just [runs_root/run_id] when its own record is not found;
#   [] for a name that is not a run id or is another installation's run.
def of(runs_root: Path | str, run_id: str, *, extra_roots: Iterable[Path] = ()) -> list[Path]:
    if not _plain(str(run_id or "")) or _in_place(run_id, Path(runs_root)) is None:
        return []
    start = find(run_id, runs_root, extra_roots=extra_roots)
    return dirs(start, extra_roots=extra_roots) if start is not None else [Path(runs_root) / run_id]


# Returns: The first run of run_dir's lineage: the nearest recorded run_start.root_run (so
#   it stays the same when older runs' records are later moved or removed), else the
#   furthest run found. It keys the tree's journal operations, delegation claims and
#   Python environment.
def root(run_dir: Path | str) -> str:
    chain = dirs(run_dir)
    for d in chain:
        got = str(start_of(d).get("root_run") or "")
        if _plain(got):
            return got
    return chain[-1].name


# Returns: The root a run about to start records: its own id, or the root of the run it resumes.
def tree_root(runs_root: Path | str, run_id: str, resumed_from: str = "") -> str:
    chain = of(runs_root, resumed_from) if resumed_from else []
    return root(chain[0]) if chain else run_id


# Returns: True when a run's last `run_failed` record has outcome "refused" and no role
#   ever started.
def refused_to_start(rows: Iterable[dict]) -> bool:
    rows = list(rows)
    failed = [e for e in rows if e.get("event") == "run_failed"]
    worked = any(e.get("event") == "role_started" for e in rows)
    return bool(failed) and failed[-1].get("outcome") == "refused" and not worked


# Returns: The ids of runs, beside run_dir and in the places grouped with it, whose
#   run_start names run_dir as resumed_from, sorted; runs that refused to start are left
#   out unless include_refused.
def successors(run_dir: Path | str, *, include_refused: bool = False) -> list[str]:
    run_dir = Path(run_dir)
    out: set[str] = set()
    for root_ in places_of(run_dir.parent):
        try:
            names = [p.name for p in root_.iterdir()]
        except OSError:
            continue
        for name in names:
            if name == run_dir.name or name in out or not _plain(name) \
                    or origin_of(root_ / name) != run_dir.name:
                continue
            # Read first, judged after: only a run that names this one.
            d = _in_place(name, root_)
            if d is None:
                continue
            if not include_refused and refused_to_start(_rows(d, whole=True)):
                continue
            out.add(name)
    return sorted(out)


# Finds the nearest run of the lineage for which `has(run_dir)` gives a truthy answer: the
#   run that last reached that point, whatever an older run recorded there.
# Returns: (run directory, answer), or (None, None) when none (or run_dir is None).
#   Exceptions raised by `has` are suppressed and count as no answer.
def nearest(run_dir: Path | str | None, has: Callable[[Path], object], *,
            include_self: bool = True) -> tuple[Path | None, object]:
    if run_dir is None:
        return None, None
    chain = dirs(run_dir)
    for d in chain if include_self else chain[1:]:
        got = None
        with contextlib.suppress(Exception):
            got = has(d)
        if got:
            return d, got
    return None, None


__all__ = ("LIMIT", "before", "dirs", "find", "nearest", "of", "origin_of", "parent",
           "places_of", "refused_to_start", "register", "register_config", "root",
           "start_of", "successors", "tree_root", "walk")
