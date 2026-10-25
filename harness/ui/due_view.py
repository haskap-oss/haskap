# harness/ui/due_view.py
# Purpose: Reads which failing tests and criteria of a milestone loop's verifications were not yet due.
# Used by: harness.ui.story, harness.ui.reader, harness.ui.completeness_view, harness.ui.run_graph,
#   harness.ui.troubleshooting.
#
# A milestone loop's verifications, with what was not yet due at each. The engine judges
# a milestone on the criteria of the milestones verified so far and the current one
# (harness.loop.due); a required test of a later milestone runs, and its failure is
# recorded as not yet due, never a repair and never a pass. Activity, Review, Graph, the
# completeness report and Troubleshooting read it here, so they say "Not yet due"
# instead of "failed" for such a test. The source of that split is "recorded" (the state
# version written after the verification holds facts.not_yet_due) or "unknown" (that
# state cannot be read or has no facts.not_yet_due): then nothing is excused, failures
# stay failures and the pages say whether it was due is not recorded. "Not yet due" holds
# only while the run can still reach that milestone: when the run ended for good (its outcome
# is no pause or stop a resume continues, harness.record.statuses) after a verification that
# was not final, that last verification is "reachable" False, and its criteria not yet due are
# said as unverified: not reached, and approval accepts them as not independently verified.
# A run that is not a milestone loop has no verifications here. Read only; reads are cached per run while
# audit.jsonl and state/index.jsonl are unchanged.

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.loop import due

# Words for each source, said beside "Not yet due".
SOURCE_WORDS = {
    "recorded": "as the loop recorded when it verified the milestone",
    "unknown": "whether it was due is not recorded for this verification",
}
_CACHE: dict[tuple, tuple[list[dict], list[Mapping]]] = {}


# Returns (mtime_ns, size) of path, or (0, 0) when it cannot be read.
def _stamp(path: Path) -> tuple:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


# Returns (the run's verifications, its raw audit rows).
# Side effects: Caches both per run until audit.jsonl or state/index.jsonl changes; the
#   cache is cleared when it holds more than 64 entries.
def _read(run_dir: Path) -> tuple[list[dict], list[Mapping]]:
    run_dir = Path(run_dir)
    key = (str(run_dir), _stamp(run_dir / "audit.jsonl"), _stamp(run_dir / "state" / "index.jsonl"))
    if key not in _CACHE:
        from harness.ui import reader

        raw = reader._raw_audit(run_dir)
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[key] = (_reached(_judgements(run_dir, raw), raw), raw)
    return _CACHE[key]


# Returns: Whether the run whose audit rows are raw ended for good: it recorded its end with an
#   outcome no resume continues (harness.record.statuses RESUMABLE, RESUMABLE_WITH_APPROVAL).
#   A run still under way, or paused or stopped and resumable, can still reach a later milestone.
def ended_for_good(raw: Sequence[Mapping]) -> bool:
    from harness.record import statuses

    if not any(r.get("event") == "run_end" for r in raw):
        return False
    status = next((str(r.get("status") or "") for r in reversed(raw)
                   if r.get("event") == "ticket_outcome"), "")
    return status not in statuses.RESUMABLE | statuses.RESUMABLE_WITH_APPROVAL


# Returns: js with "reachable" set on each: False only on the last one, when it was not final and
#   the run ended for good (ended_for_good); its milestone can no longer be reached.
def _reached(js: list[dict], raw: Sequence[Mapping]) -> list[dict]:
    for j in js:
        j["reachable"] = True
    if js and js[-1].get("final") is not True and ended_for_good(raw):
        js[-1]["reachable"] = False
    return js


# Returns one entry per completeness record of a milestone loop, in log order:
# {"index", "round", "candidate_id", "source", "final", "focus", "milestone",
# "not_yet_due": [{"test", "criteria", "result", "why", "sources"}], "criteria_not_due",
# "due_failed", "sources"} (see _union); [] for a run that is not a milestone loop.
def judgements(run_dir: Path) -> list[dict]:
    return _read(run_dir)[0]


# Judges each completeness record of raw against the state version written after it
# (the first later record that names a state_version).
# Returns: the judgements list; [] when the run never started a loop and has no state/.
#   A verification whose state cannot be read is "unknown" when the run plans
#   milestones and skipped otherwise; one whose state has no milestones is skipped.
def _judgements(run_dir: Path, raw: Sequence[Mapping]) -> list[dict]:
    from harness.loop import state

    if not any(r.get("event") == "loop_started" for r in raw) and not (run_dir / "state").is_dir():
        return []
    out: list[dict] = []
    milestone_loop = False
    for i, r in enumerate(raw):
        if r.get("event") != "completeness":
            continue
        # The state version the loop wrote after this verification: the first
        # later record that names one (its loop decision, a ledger change).
        ver = next((int(x["state_version"]) for x in raw[i + 1:]
                    if isinstance(x.get("state_version"), int) and x.get("state_version")), None)
        doc = None
        if ver is not None:
            try:
                doc = state.read(run_dir, ver)
            except Exception:  # noqa: BLE001 - unreadable: said as unknown, never guessed
                doc = None
        row = {"index": i, "round": int(r.get("round") or 0),
               "candidate_id": str(r.get("candidate_id") or ""), "source": "unknown",
               "final": None, "focus": None, "milestone": "", "not_yet_due": [],
               "criteria_not_due": []}
        if doc is None:
            if milestone_loop or _plans_milestones(run_dir):
                milestone_loop = True
                out.append(_union({**row, "due_failed": []}, r, _run_failures(raw, i)))
            continue
        ms = [m for m in doc.get("milestones") or () if isinstance(m, Mapping)]
        if not ms:
            continue                       # not a milestone loop: every test is due
        milestone_loop = True
        j = _judged(row, r, doc, ms)
        out.append(_union(j, r, _run_failures(raw, i)))
    return out


# Where a verification's failing test is recorded, said beside it.
SOURCE_OF = {"completeness": "the completeness record", "acceptance_run": "the acceptance test run"}


# Returns the failing or result-less tests of the acceptance_tests_run of the
# verification's candidate after the last build before raw[i]; suspected test defects
# are not counted.
def _run_failures(raw: Sequence[Mapping], i: int) -> list[str]:
    cand = str(raw[i].get("candidate_id") or "")
    for x in reversed(raw[:i]):
        if x.get("event") == "build":
            break
        if x.get("event") == "acceptance_tests_run" and str(x.get("candidate_id") or "") == cand:
            sus = x.get("suspected") or {}
            return [str(t) for t, v in (x.get("results") or {}).items()
                    if v not in ("passed", "xfailed", "skipped") and t not in sus]
    return []


# Merges a verification's failing tests from the completeness record (failed or no
# result) and the acceptance test run, each with where it is recorded ("sources").
# Returns: j with "not_yet_due" (given sources), "due_failed" (every other failing test;
#   a test only the run records is due) and "sources" set; j is changed in place.
def _union(j: dict, completeness: Mapping, run_failed: Sequence[str]) -> dict:
    acc = completeness.get("acceptance") if isinstance(completeness.get("acceptance"), Mapping) else {}
    recorded = [str(t) for t in [*(acc.get("failed") or ()), *(acc.get("unknown") or ())]]
    sources: dict[str, list[str]] = {}
    for t in recorded:
        sources.setdefault(t, []).append("completeness")
    for t in run_failed:
        sources.setdefault(t, []).append("acceptance_run")
    # A test only the acceptance run records was never judged by the rule:
    # counted as due (it blocks), never excused.
    later = {x["test"] for x in j["not_yet_due"]}
    j["not_yet_due"] = [{**x, "sources": sources.get(x["test"], ["completeness"])}
                        for x in j["not_yet_due"]]
    j["due_failed"] = [t for t in sources if t not in later]
    j["sources"] = sources
    return j


# Tells whether the latest readable state version of the run has milestones (a
# verification whose own state cannot be read still belongs to a milestone loop).
# Returns: False when the state index cannot be read.
def _plans_milestones(run_dir: Path) -> bool:
    from harness.loop import state

    # Returns the state document of index entry v, or None when that version cannot be read
    # (an earlier version is then tried).
    def readable(v) -> dict | None:
        # An unreadable version (changed after it was written, gone, not
        # JSON): None, and an earlier one is read instead.
        try:
            doc = state.read(run_dir, int(v.get("version") or 0))
        except (state.StateError, OSError, ValueError, TypeError, AttributeError):
            return None
        return doc if isinstance(doc, dict) else None

    try:
        index = state.versions(run_dir)
    except (state.StateError, OSError):    # no readable index: not known to be a milestone loop
        return False
    doc = next(filter(None, map(readable, reversed(index))), None)
    return bool(doc is not None and doc.get("milestones"))


# Fills row from the state doc written after one verification.
# Inputs: ms are the state's milestones; only milestones with a requirement that is not
#   Haskap's own ledger item count.
# Returns: the filled row: "final" when every counted milestone is verified; "focus" is
#   facts.focus or, without it, the criteria of the verified milestones and the current
#   one. Without facts.not_yet_due the source is "unknown" and nothing is not yet due;
#   otherwise "recorded", with the recorded tests and, unless final, the completeness
#   record's criteria that due.criterion_due rules out.
def _judged(row: dict, completeness: Mapping, doc: Mapping, ms: list[Mapping]) -> dict:
    from harness.loop import ledger

    lg = doc.get("ledger") or {"items": []}
    facts = doc.get("facts") or {}
    builder = [m for m in ms if any(not ledger.haskap_item(lg, str(r))
                                    for r in m.get("requirement_ids") or ())]
    final = not any(m.get("status") != "verified" for m in builder)
    current = next((m for m in builder if m.get("status") != "verified"), None)
    if isinstance(facts.get("focus"), list):
        focus = [str(x) for x in facts["focus"]]
    else:
        done = {str(r) for m in builder if m.get("status") == "verified"
                for r in m.get("requirement_ids") or ()}
        mine = {str(r) for r in (current or {}).get("requirement_ids") or ()}
        focus = [x for x in ledger.ids(lg, kind="criterion") if x in done | mine]
    constraints = [c for c in doc.get("constraints") or () if isinstance(c, Mapping)]
    if not ("not_yet_due" in facts and isinstance(facts.get("not_yet_due"), list)):
        # No ``facts.not_yet_due`` in this state: whether anything was not yet
        # due is not on record, and nothing is excused.
        return {**row, "source": "unknown", "final": final, "focus": focus,
                "milestone": str((current or {}).get("id") or ""), "not_yet_due": [],
                "criteria_not_due": []}
    source = "recorded"
    later = [dict(x) for x in facts["not_yet_due"] if isinstance(x, Mapping) and x.get("test")]
    not_due = [str(c.get("id")) for c in completeness.get("criteria") or ()
               if isinstance(c, Mapping) and c.get("id")
               and not due.criterion_due(str(c["id"]), focus=focus, final=final,
                                         constraints=constraints)]
    return {**row, "source": source, "final": final, "focus": focus,
            "milestone": str((current or {}).get("id") or ""), "not_yet_due": later,
            "criteria_not_due": [] if final else not_due}


# Returns a recorded time as datetime.isoformat says it (a final "Z" as "+00:00").
# It avoids str.replace because the UI's read-only AST test takes any .replace() call
# for Path.replace.
def _iso(ts: object) -> str:
    t = str(ts or "")
    return t[:-1] + "+00:00" if t.endswith("Z") else t


# Tells whether two recorded times name the same moment after _iso.
def _same_ts(raw_ts: object, ts: str) -> bool:
    return _iso(raw_ts) == _iso(ts)


# Finds the verification that judged what one record produced (an acceptance_tests_run,
# a check_ended or a build, found by event, time and, if given, check): the first
# completeness after it with no other build between. A "tests" check is recorded before
# its build, so that build is passed over first.
# Returns: the judgement, or None when the record is not found or no milestone
#   verification judged it.
def judgement_for(run_dir: Path, *, event: str, ts: str, check: str = "") -> dict | None:
    js, raw = _read(run_dir)
    if not js:
        return None
    by_index = {j["index"]: j for j in js}
    index = next((k for k, r in enumerate(raw) if r.get("event") == event
                  and (not check or r.get("check") == check) and _same_ts(r.get("ts"), ts)), None)
    if index is None:
        return None
    start = index
    if event == "check_ended" and check == "tests":
        start = next((k for k in range(index + 1, len(raw)) if raw[k].get("event") == "build"), index)
    for k in range(start + 1, len(raw)):
        ev = raw[k].get("event")
        if ev == "completeness":
            return by_index.get(k)
        if ev == "build":
            return None
    return None


# Returns the failing tests named by the first build record at or after ts_after
# (compared as ISO strings), or [] when none.
def failing_tests_of_build(run_dir: Path, ts_after: str) -> list[str]:
    _js, raw = _read(run_dir)
    after = _iso(ts_after)
    for r in raw:
        if r.get("event") == "build" and _iso(r.get("ts")) >= after:
            return [str(t) for t in r.get("failing_tests") or ()]
    return []


# The words for a later milestone's tests and criteria: "not yet due" while the run can still reach
# that milestone, "not reached" once it ended for good (a judgement's "reachable" False).
NOT_REACHED_WHY = "the run ended before the milestone that checks it"


# Returns: "not reached" for a judgement or due record d whose milestone can no longer be reached
#   ("reachable" False), else "not yet due".
def later_word(d: Mapping | None) -> str:
    return "not reached" if (d or {}).get("reachable") is False else "not yet due"


# Returns {test: why} of a verification's not-yet-due tests (not reached: why the run ended first).
def deferred(j: Mapping | None) -> dict[str, str]:
    if (j or {}).get("reachable") is False:
        return {str(x["test"]): f"not reached: {NOT_REACHED_WHY}"
                for x in (j or {}).get("not_yet_due") or () if isinstance(x, Mapping)}
    return {str(x["test"]): str(x.get("why") or "not yet due")
            for x in (j or {}).get("not_yet_due") or () if isinstance(x, Mapping)}


# Returns (due, later): the failing tests a verification counted, and those it recorded
# as not yet due (a parametrised case matches by its function name).
def split(failing: Sequence[str], j: Mapping | None) -> tuple[list[str], list[str]]:
    later_ids = deferred(j)
    due_, later = [], []
    for t in failing:
        base = str(t).split("[", 1)[0]
        (later if t in later_ids or base in later_ids else due_).append(str(t))
    return due_, later


# Marks a milestone loop's failed acceptance_tests and tests check records in checks
# with what the verification that judged them counted.
# Side effects: Sets rec["due"] ({"milestone", "source", "due_failed", "not_yet_due",
#   "reachable"}) in
#   place; a record whose every failure was not yet due gets outcome "not_yet_due" with
#   "recorded_outcome" keeping "failed"; an unknown verification gets source "unknown"
#   and keeps its outcome.
def mark_checks(checks: Mapping[tuple, dict], run_dir: Path) -> None:
    js, _raw = _read(run_dir)
    if not js:
        return
    for rec in checks.values():
        if rec.get("check") not in ("acceptance_tests", "tests") or rec.get("outcome") != "failed" \
                or not rec.get("end"):
            continue
        j = judgement_for(run_dir, event="check_ended", ts=rec["end"], check=rec["check"])
        if j is None:
            continue
        if j["source"] == "unknown":
            rec["due"] = {"milestone": "", "source": "unknown", "due_failed": [], "not_yet_due": []}
            continue
        if rec["check"] == "acceptance_tests":
            # The verification's one account (completeness record and acceptance
            # run together): the same numbers in every view.
            due_, later = list(j["due_failed"]), [x["test"] for x in j["not_yet_due"]]
            if not due_ and not later:
                continue
        else:
            # The change's own suite, as its build recorded it.
            failing = failing_tests_of_build(run_dir, rec["end"])
            if not failing:
                continue
            due_, later = split(failing, j)
        rec["due"] = {"milestone": j["milestone"], "source": j["source"], "due_failed": due_,
                      "not_yet_due": later, "reachable": j.get("reachable", True)}
        if later and not due_:
            rec["recorded_outcome"], rec["outcome"] = rec["outcome"], "not_yet_due"


# Returns a milestone loop's test run in a few words by what was due ("not reached" instead of
# "not yet due" once the run can no longer reach that milestone): "Passed where due;
# N not yet due", "K due tests failed; N not yet due", "Failed; whether it was due is
# not recorded" for an unknown source, or "" for a record with nothing marked.
def words(rec: Mapping) -> str:
    d = rec.get("due") if isinstance(rec.get("due"), Mapping) else None
    if not d:
        return ""
    if d.get("source") == "unknown":
        return "Failed; whether it was due is not recorded"
    n, k = len(d.get("not_yet_due") or ()), len(d.get("due_failed") or ())
    later = f"{n} {later_word(d)}" if n else ""
    if not k:
        return "Passed where due" + (f"; {later}" if later else "")
    return (f"{k} due test{'' if k == 1 else 's'} failed" + (f"; {later}" if later else ""))


# Returns the troubleshooting report's account of a milestone loop's verifications: per
# verification its milestone, round, candidate, final flag, source (and in words), reachable, the
# tests not yet due, the due tests that failed or have no result, and "recorded_in" for
# tests recorded in only one of the completeness record and the acceptance run.
def summary(run_dir: Path) -> list[dict]:
    return [{"milestone": j["milestone"], "round": j["round"], "candidate_id": j["candidate_id"],
             "final": j["final"], "source": j["source"], "reachable": j.get("reachable", True),
             "source_plain": SOURCE_WORDS.get(j["source"], j["source"]),
             "not_yet_due": [x["test"] for x in j["not_yet_due"]],
             "due_failed": list(j.get("due_failed") or ()),
             # Where each is recorded, when not in both the completeness record
             # and the acceptance test run.
             "recorded_in": {t: [SOURCE_OF.get(x, x) for x in xs]
                             for t, xs in (j.get("sources") or {}).items() if len(xs) < 2}}
            for j in judgements(run_dir)]


# Words a milestone loop build's own suite by what its verification counted.
# Returns: ("tests pass where due; N not yet due", "ok") or ("K due test(s) fail; N not
#   yet due", "err"); None when no milestone verification judged it, its source is
#   unknown, failing is empty, or none of its failures was deferred.
def build_tests(run_dir: Path, ts: str, failing: Sequence[str]) -> tuple[str, str] | None:
    j = judgement_for(run_dir, event="build", ts=ts)
    if j is None or j["source"] == "unknown" or not failing:
        return None
    due_, later = split(failing, j)
    if not later:
        return None
    if not due_:
        return f"tests pass where due; {len(later)} {later_word(j)}", "ok"
    return (f"{len(due_)} due test{'' if len(due_) == 1 else 's'} fail"
            f"{'s' if len(due_) == 1 else ''}; {len(later)} {later_word(j)}"), "err"
