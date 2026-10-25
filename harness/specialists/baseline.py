# harness/specialists/baseline.py
# Purpose: Compares a failed browser assertion with the original code by Haskap's own replays.
# Used by: harness.specialists.engine, harness.specialists.runners, harness.record.claims,
#   harness.ui.execution.

# When a browser acceptance assertion tied to a criterion fails on a candidate, the builder is
# better served knowing whether the original code fails it too. Haskap replays the session's
# recorded steps itself, with no model request: once more on the candidate (beside the run's
# reproduction in replay/), and, for an assertion that failed in both, twice on the run's base
# revision, each on a fresh copy of its tree (removed afterwards) with the same launch. Each
# compared assertion gets a class (CLASSES, classify) and one of five groups the UI shows (group).
#
# The comparison is information for the builder, not a result: nothing here changes the
# candidate's outcome, and its files stay under baseline/, apart from the candidate's replays
# that replay_agreement reads. The record names the candidate revision, base revision and base
# tree it compared. A stop event ends the replay in flight and records the comparison as not
# performed (cancelled).

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

DIR = "baseline"
BY = "haskap_replay"
LIMIT = 3

AT_BASELINE = "also_fails_at_baseline"
INTRODUCED = "introduced_by_change"
NOT_REPRODUCIBLE = "not_reproducible"
NONDETERMINISTIC = "nondeterministic"
UNDETERMINED = "undetermined"
UNAVAILABLE = "unavailable"
NOT_PERFORMED = "not_performed"
CLASSES = (AT_BASELINE, INTRODUCED, NOT_REPRODUCIBLE, NONDETERMINISTIC, UNDETERMINED,
           UNAVAILABLE, NOT_PERFORMED)

# Why a whole comparison (or an item) was not performed.
DISABLED, CANCELLED, LIMITED = "disabled", "cancelled", "limit"

# The five groups the UI shows (group), from the finer classes.
ALSO_FAILS, ONLY_CANDIDATE, INCONCLUSIVE = "also_fails", "only_candidate", "inconclusive"
GROUPS = (ALSO_FAILS, ONLY_CANDIDATE, INCONCLUSIVE, UNAVAILABLE, NOT_PERFORMED)

LEAD = ("Compared with the original code (Haskap's own replays, no model request; "
        "information for the builder, not a result)")


# Returns how many failed assertions per check are compared: HASKAP_BASELINE_REPLAY as a
# non-negative integer (0 switches comparison off), else LIMIT (also when it is not an integer).
def limit() -> int:
    raw = (os.environ.get("HASKAP_BASELINE_REPLAY") or "").strip()
    try:
        return max(0, int(raw)) if raw else LIMIT
    except ValueError:
        return LIMIT


# Returns the failed assertions worth comparing: from this session (id not "earlier:..."), not
# withdrawn, not corrected, not routed to the checker, and tied to a criterion by the answer's
# checks. One that passed in the model's session but failed in Haskap's paced replay counts too.
def targets(assertions: Sequence[Mapping], answer: Mapping | None) -> list[Mapping]:
    from harness.specialists import anchoring, selector_fix

    ties = anchoring.tied(answer) or {}
    out = []
    for a in assertions:
        aid = str(a.get("id") or "")
        # A corrected assertion's steps are not the recorded ones.
        if not aid or aid.startswith("earlier:") or a.get("withdrawn") or a.get("corrected") \
                or a.get("route") == selector_fix.CHECKER or not ties.get(aid):
            continue
        rp = a.get("replay") if isinstance(a.get("replay"), Mapping) else {}
        if not a.get("passed") or (rp.get("paced") and rp.get("passed") is False):
            out.append(a)
    return out


# Returns one assertion's result in one replay: {passed, actual}; {passed: None} when the replay
# recorded nothing for it, with start_failure (the failed phase) when the replay did not start.
def _result_of(replayed: Mapping | None, aid: str) -> dict:
    replayed = replayed or {}
    if replayed.get("start_failure"):
        return {"passed": None, "start_failure": str((replayed["start_failure"] or {}).get(
            "phase") or "start")}
    got = next((x for x in replayed.get("assertions") or () if isinstance(x, Mapping)
                and str(x.get("id")) == aid), None)
    if got is None:
        return {"passed": None}
    return {"passed": bool(got.get("passed")), "actual": str(got.get("actual"))[:300]}


# Returns one assertion's class from its candidate and base replays, in this order: undetermined
# when a candidate replay has no result; not_reproducible when the candidate replays all held;
# nondeterministic when they disagree; unavailable when a base replay did not start; undetermined
# when there is no base result or one is missing; nondeterministic when the base replays
# disagree; else introduced_by_change when they held, also_fails_at_baseline when they failed.
def classify(candidate: Sequence[Mapping], base: Sequence[Mapping]) -> str:
    c = [x.get("passed") for x in candidate]
    if not c or any(v is None for v in c):
        return UNDETERMINED
    if all(c):
        return NOT_REPRODUCIBLE
    if len(set(c)) > 1:
        return NONDETERMINISTIC
    if any(x.get("start_failure") for x in base):
        return UNAVAILABLE
    b = [x.get("passed") for x in base]
    if not b or any(v is None for v in b):
        return UNDETERMINED
    if len(set(b)) > 1:
        return NONDETERMINISTIC
    return INTRODUCED if all(b) else AT_BASELINE


# Returns "held", "failed" or "no result" for a replay's passed value.
def _said(v) -> str:
    return "held" if v is True else "failed" if v is False else "no result"


# Returns one compared assertion in words for the builder and the page, by its classification.
def item_words(it: Mapping, base_revision: str) -> str:
    aid, cls = it["id"], it["classification"]
    rev = f"the original revision {base_revision[:12]}" if base_revision else "the original revision"
    base = it.get("base") or []
    if cls == AT_BASELINE:
        found = next((x.get("actual") for x in base if x.get("actual") is not None), None)
        return (f"{aid} also fails on {rev}" + (f" (found {found!r} there)" if found else "")
                + ": the change did not introduce it, and the candidate still fails it")
    if cls == INTRODUCED:
        return f"{aid} passes on {rev} and fails on the change: introduced by the change"
    if cls == NOT_REPRODUCIBLE:
        return (f"{aid} held in Haskap's replays of the candidate: it failed only in the model's "
                "session and does not reproduce")
    if cls == NONDETERMINISTIC:
        cand = ", ".join(_said(x.get("passed")) for x in it.get("candidate") or [])
        on_base = ", ".join(_said(x.get("passed")) for x in base)
        return (f"{aid} differed between replays (candidate: {cand}"
                + (f"; original: {on_base}" if on_base else "")
                + "): it depends on timing or the environment")
    if cls == NOT_PERFORMED:
        why = ("the comparison was cancelled" if it.get("reason") == CANCELLED
               else "beyond the limit of comparisons per check")
        return f"{aid} was not compared: {why}"
    why = ("the original revision could not be started here"
           if cls == UNAVAILABLE or any(x.get("start_failure") for x in base) else
           "a replay recorded no result for it")
    return f"{aid} was not compared: {why}"


# Returns the group a compared item is shown in: also_fails, only_candidate, unavailable (also an
# older undetermined item whose base replay recorded a start_failure), not_performed, else
# inconclusive.
def group(it: Mapping) -> str:
    cls = str(it.get("classification") or "")
    if cls == AT_BASELINE:
        return ALSO_FAILS
    if cls == INTRODUCED:
        return ONLY_CANDIDATE
    if cls == UNAVAILABLE or (cls == UNDETERMINED and any(
            x.get("start_failure") for x in it.get("base") or () if isinstance(x, Mapping))):
        return UNAVAILABLE
    if cls == NOT_PERFORMED:
        return NOT_PERFORMED
    return INCONCLUSIVE


# Returns up to six ids joined by commas, with "and N more" for the rest.
def _ids(ids: Sequence[str]) -> str:
    return ", ".join(ids[:6]) + (f" and {len(ids) - 6} more" if len(ids) > 6 else "")


_SAID = {ALSO_FAILS: ("also fails", "also fail"), ONLY_CANDIDATE: ("only on this change",) * 2,
         INCONCLUSIVE: ("inconclusive",) * 2,
         UNAVAILABLE: ("not compared (the original code could not be started)",) * 2,
         NOT_PERFORMED: ("not compared",) * 2}


# Returns the comparison in a few words for Activity and the Graph's check details ("On the
# original code: A3 also fails; A5 only on this change"); "" when there is none.
def line(record: Mapping | None) -> str:
    rec = record or {}
    if not rec:
        return ""
    if rec.get("status") == NOT_PERFORMED:
        why = {DISABLED: "switched off", CANCELLED: "cancelled"}.get(str(rec.get("reason")),
                                                                     str(rec.get("reason") or ""))
        return "On the original code: not compared" + (f" ({why})" if why else "")
    by: dict[str, list[str]] = {}
    for it in rec.get("items") or ():
        by.setdefault(group(it), []).append(str(it.get("id")))
    left = [str(x) for x in rec.get("not_compared") or ()]
    if left:
        by.setdefault(NOT_PERFORMED, []).extend(left)
    parts = []
    for g in GROUPS:
        ids = by.get(g) or []
        if ids:
            word = _SAID[g][0 if len(ids) == 1 else 1]
            if g == NOT_PERFORMED and left and rec.get("limit"):
                word += f" (at most {rec.get('limit')} per check)"
            parts.append(f"{_ids(ids)} {word}")
    return "On the original code: " + "; ".join(parts) if parts else ""


# Returns the whole comparison in one line after LEAD, with the assertions not compared beyond
# the limit; "" when no item was compared.
def words(record: Mapping | None) -> str:
    items = list((record or {}).get("items") or [])
    if not items:
        return ""
    said = "; ".join(item_words(it, str(record.get("base_revision") or "")) for it in items)
    left = list(record.get("not_compared") or [])
    return (f"{LEAD}: {said}" + (f"; not compared (at most {record.get('limit')} per check): "
                                 f"{', '.join(left[:8])}" if left else "") + ".")


# Removes a directory tree, ignoring errors; does nothing for None.
def _remove(path: Path | None) -> None:
    import shutil

    if path is not None:
        shutil.rmtree(path, ignore_errors=True)


# Returns the fields every comparison record starts with: by (Haskap's replay), model_requests 0,
# the candidate and base revisions, the base tree, and out_dir relative to run_dir.
def _head(*, candidate_revision: str, base_revision: str, base_tree: str, run_dir: Path,
          out_dir: Path) -> dict:
    from harness.specialists.runners import _rel

    return {"by": BY, "model_requests": 0, "candidate_revision": candidate_revision,
            "base_revision": base_revision, "base_tree": base_tree,
            "artifacts": _rel(out_dir, Path(run_dir))}


# Compares one browser acceptance result's failed linked assertions (targets) with the base revision.
# Inputs: replay defaults to runners.replay; control returns a fresh copy of the base tree per call
#   (None when there is none); most overrides limit(); stop, once set, cancels the comparison.
# Returns: the record, also written to art/baseline/baseline.json: status "performed" (items with
#   their candidate and base results, classification and words; not_compared beyond most; pacing)
#   or "not_performed" (reason disabled or cancelled). {} and nothing written when there is no
#   target, no recorded step or base revision, or the candidate is the base revision.
# Side effects: removes an earlier art/baseline first; runs up to three replays (one on app_dir;
#   two on base trees, only when an assertion failed in both candidate replays); removes each base
#   tree after its replay.
def compare(*, assertions: Sequence[Mapping], answer: Mapping | None, steps: Sequence[Mapping],
            art: Path, app_dir: Path, app: dict | None, control: Callable[[], Path | None] | None,
            candidate_revision: str, base_revision: str, run_dir: Path,
            replay: Callable[..., dict] | None = None, most: int | None = None,
            base_tree: str = "", stop: threading.Event | None = None) -> dict:
    if replay is None:
        from harness.specialists.runners import replay
    most = limit() if most is None else most
    wanted = targets(assertions, answer)
    # Nothing to compare: no linked failure, no steps, or a check of the
    # original code itself (an investigation's, on the base).
    if not wanted or not steps or not base_revision or base_revision == candidate_revision:
        return {}
    out_dir = Path(art) / DIR
    # A comparison made again (on resume) starts from nothing of an earlier one.
    _remove(out_dir if out_dir.is_dir() else None)
    out_dir.mkdir(parents=True, exist_ok=True)
    head = _head(candidate_revision=candidate_revision, base_revision=base_revision,
                 base_tree=base_tree, run_dir=run_dir, out_dir=out_dir)
    ids = [str(a["id"]) for a in wanted]
    if most <= 0:
        record = {**head, "status": NOT_PERFORMED, "reason": DISABLED, "limit": 0, "items": [],
                  "not_compared": [], "targets": ids}
        (out_dir / "baseline.json").write_text(json.dumps(record, indent=1))
        return record
    chosen, rest = wanted[:most], wanted[most:]
    ids = ids[:most]

    # Says whether the comparison was cancelled (stop is set).
    def cut() -> bool:
        return stop is not None and stop.is_set()

    # Returns one replay of the recorded steps on tree, its files under where (with stop when given).
    def again_on(tree: Path, where: Path) -> dict:
        return replay(tree, where, app, list(steps), **({"stop": stop} if stop is not None else {}))

    try:
        first = json.loads((Path(art) / "replay" / "assertions.json").read_text())
        first = {"assertions": first if isinstance(first, list) else first.get("assertions")}
    except (OSError, ValueError, AttributeError):
        first = None
    again = again_on(app_dir, out_dir / "candidate-2") if not cut() else {}
    cand = {aid: [_result_of(first, aid), _result_of(again, aid)] for aid in ids}
    # The base is asked only about what fails in both candidate replays.
    need_base = [aid for aid in ids if all(x.get("passed") is False for x in cand[aid])]
    base: dict[str, list[dict]] = {aid: [] for aid in ids}
    ran_base: list[dict] = []
    if need_base:
        for k in (1, 2):
            if cut():
                break
            tree = control() if control is not None else None
            if tree is None:
                got = {"start_failure": {"phase": "no_base_tree"}}
                ran_base.append({"replay": f"{DIR}/base-{k}", "tree_removed": True})
            else:
                try:
                    got = again_on(tree, out_dir / f"base-{k}")
                finally:
                    _remove(tree)
                ran_base.append({"replay": f"{DIR}/base-{k}", "tree_removed": not tree.exists()})
            for aid in need_base:
                base[aid].append(_result_of(got, aid))
    from harness.specialists import anchoring

    ties = anchoring.tied(answer) or {}
    if cut():
        # Cancelled: nothing of it is read; what ran is removed with its tree.
        items = [{"id": aid, "criteria": list(ties.get(aid) or []),
                  "classification": NOT_PERFORMED, "reason": CANCELLED} for aid in ids]
        for it in items:
            it["words"] = item_words(it, base_revision)
        record = {**head, "status": NOT_PERFORMED, "reason": CANCELLED, "limit": most,
                  "items": items, "not_compared": [str(a["id"]) for a in rest]}
        (out_dir / "baseline.json").write_text(json.dumps(record, indent=1))
        return record
    items = []
    for a in chosen:
        aid = str(a["id"])
        it = {"id": aid, "criteria": list(ties.get(aid) or []),
              "candidate": [{"replay": "replay", **cand[aid][0]},
                            {"replay": f"{DIR}/candidate-2", **cand[aid][1]}],
              "base": [{**d, **r} for d, r in zip(ran_base, base[aid], strict=False)]}
        it["classification"] = classify(it["candidate"], it["base"])
        it["words"] = item_words(it, base_revision)
        items.append(it)
    record = {**head, "status": "performed", "limit": most, "items": items,
              "not_compared": [str(a["id"]) for a in rest],
              "pacing": (again or {}).get("pacing") or {}}
    (out_dir / "baseline.json").write_text(json.dumps(record, indent=1))
    return record


# Returns the comparison record a result's artifacts keep; {} when there is none or it cannot be read.
def on_disk(art: Path) -> dict:
    try:
        got = json.loads((Path(art) / DIR / "baseline.json").read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


__all__ = ("ALSO_FAILS", "AT_BASELINE", "BY", "CANCELLED", "CLASSES", "DIR", "DISABLED",
           "GROUPS", "INCONCLUSIVE", "INTRODUCED", "LEAD", "NONDETERMINISTIC", "NOT_PERFORMED",
           "NOT_REPRODUCIBLE", "ONLY_CANDIDATE", "UNAVAILABLE", "UNDETERMINED", "classify",
           "compare", "group", "item_words", "limit", "line", "on_disk", "targets",
           "words")
