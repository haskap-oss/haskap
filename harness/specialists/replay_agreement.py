# harness/specialists/replay_agreement.py
# Purpose: Compares Haskap's paced replay of a browser session with the session, assertion by assertion.
# Used by: harness.specialists.engine, harness.specialists.runners, harness.specialists.selector_fix,
#   harness.loop.judge, harness.record.truthful and 3 other modules.

# Browser acceptance's assertions are measured in the session the model drove and again in
# Haskap's replay of the recorded steps, without the model, in a fresh session (runners
# replays a session whose assertions all held too, and calls it NOT_REPLAYED when that
# replay cannot run). Comparing only the session's failures would leave unsaid a replay that
# failed what the session passed, and the result would read as all assertions held. So each
# replay is compared on every assertion (note): one that held in the session and not in a
# replay carries the replay's result in a["replay"] and is a disagreement, never "held".
# apply() keeps a result with a disagreement from being a pass.
# A replay sent back to back can fail for timing alone, so the session records the pause
# before each step (gap_ms, browser_worker) and replays wait it, capped at PACE_CAP_S
# (pace). A disagreement in a paced replay is a failure (CLASSIFICATION, the builder's to
# repair); one only in an unpaced replay (steps without gap_ms) makes a pass incomplete
# (UNPACED_CLASSIFICATION, the checker's).

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

# A failure in Haskap's replay at the session's recorded pace, of what held
# in the model's session: a failure, the builder's to repair.
CLASSIFICATION = "replay_disagreement"
# Failing only in a replay without the session's pace (its steps record none):
# incomplete, the checker's, never the builder's.
UNPACED_CLASSIFICATION = "replay_unpaced"
# A session whose assertions all held, and whose replay could not run.
NOT_REPLAYED = "replay_not_run"
UNPACED = "replayed without the session's pacing (the session recorded none)"
# The longest pause a replay waits before one step, whatever the session took.
PACE_CAP_S = 5.0
# Said wherever a disagreement is said; ``truthful`` reads it.
HELD_IN_SESSION = "which held in the model's session"
SAME_WAY = "replaying the recorded steps without the model failed the same way"
# Haskap's replays of the candidate's recorded steps, by the folder each
# writes under the session's artifacts (``runners.browser_acceptance``,
# ``runners.correct_recorded``, ``selector_fix.correct``). ``replay-base``
# and ``base-control`` run on the base revision and are not compared.
SOURCES = {"replay": "the replay of its recorded steps",
           "replay-names": "the replay made for the page's names",
           "corrected": "the replay with the corrected selectors"}
EARLIER_PREFIX = "replay-earlier-"


# Returns the first eight ids joined by commas, with "and N more" for the rest.
def _ids(xs: Iterable[str]) -> str:
    xs = list(xs)
    return ", ".join(xs[:8]) + (f" and {len(xs) - 8} more" if len(xs) > 8 else "")


# Computes the wait before each recorded step of a replay.
# Returns: (waits in seconds, pacing record). When every step has a numeric gap_ms, each wait
#   is that pause (negative as 0) capped at PACE_CAP_S, and the record is {"applied": True,
#   "cap_s", "steps", "waited_s"}; otherwise all waits are 0 and the record is
#   {"applied": False, "why": UNPACED}. No steps counts as unpaced.
def pace(steps: Sequence[Mapping]) -> tuple[list[float], dict]:
    gaps = [st.get("gap_ms") for st in steps]
    if not steps or not all(isinstance(g, (int, float)) for g in gaps):
        return [0.0] * len(steps), {"applied": False, "why": UNPACED}
    waits = [min(max(float(g), 0.0) / 1000, PACE_CAP_S) for g in gaps]
    return waits, {"applied": True, "cap_s": PACE_CAP_S, "steps": len(steps),
                   "waited_s": round(sum(waits), 1)}


# Whether a replay's pacing record says the session's pauses were applied.
def _paced(replayed: Mapping | None) -> bool:
    return bool(((replayed or {}).get("pacing") or {}).get("applied"))


# Returns one evidence sentence on how Haskap's replay was paced, or that it did not run
# (a start failure or no assertions).
def pacing_words(replayed: Mapping | None) -> str:
    replayed = replayed or {}
    if replayed.get("start_failure") or not replayed.get("assertions"):
        return "Haskap's replay of the recorded steps did not run"
    p = replayed.get("pacing") or {}
    if p.get("applied"):
        return (f"Haskap's replay, without the model, waited the session's recorded pause before "
                f"each step (each capped at {p.get('cap_s', PACE_CAP_S):g} s; "
                f"{p.get('waited_s', 0):g} s in all)")
    return f"Haskap's replay, without the model: the steps were {UNPACED}"


# Compares one replay (runners.replay's answer) with the session's assertions, in place.
# Inputs: by names the replay (a SOURCES key); skip holds ids whose result is this replay's
#   own. An assertion with "corrected" is compared only by the "corrected" replay.
# Returns: the ids marked. Each assertion that held in the session, has no "replay" mark yet,
#   and that the replay failed or recorded no result for gets replay = {by, passed (False,
#   or None for no result), paced, actual (when it has a result)}. A replay that did not
#   start or recorded no assertions marks nothing.
def note(assertions: Sequence[dict], replayed: Mapping | None, *, by: str,
         skip: Iterable[str] = ()) -> list[str]:
    replayed = replayed or {}
    if replayed.get("start_failure") or not replayed.get("assertions"):
        return []
    got = {str(x.get("id")): x for x in replayed["assertions"] if isinstance(x, Mapping)}
    skip = {str(s) for s in skip}
    out = []
    for a in assertions:
        aid = str(a.get("id"))
        if aid in skip or not a.get("passed") or a.get("replay"):
            continue
        if a.get("corrected") and by != "corrected":
            continue          # its result is the corrected replay's
        r = got.get(aid)
        if r is not None and r.get("passed"):
            continue
        a["replay"] = {"by": by, "passed": None if r is None else False,
                       "paced": _paced(replayed),
                       **({"actual": str(r.get("actual"))[:300]} if r is not None else {})}
        out.append(aid)
    return out


# Returns the assertions that held in the session and not in a replay (a "replay" mark whose
# passed is not True), withdrawn ones excluded.
def disagreements(assertions: Sequence[Mapping]) -> list[Mapping]:
    return [a for a in assertions if a.get("passed") and isinstance(a.get("replay"), Mapping)
            and a["replay"].get("passed") is not True and not a.get("withdrawn")]


# Returns the disagreements in words: the ids the replay failed and those it recorded no
# result for; "" without disagreements.
def _said(assertions: Sequence[Mapping]) -> str:
    dis = disagreements(assertions)
    failed = [str(a["id"]) for a in dis if a["replay"].get("passed") is False]
    none = [str(a["id"]) for a in dis if a["replay"].get("passed") is None]
    return " and ".join(([f"failed {_ids(failed)}"] if failed else [])
                        + ([f"recorded no result for {_ids(none)}"] if none else []))


# Returns the disagreements found by a replay at the session's recorded pace.
def paced_disagreements(assertions: Sequence[Mapping]) -> list[Mapping]:
    return [a for a in disagreements(assertions) if a["replay"].get("paced")]


# Returns (" at the session's recorded pace", "") when there are disagreements and all were
# in a paced replay; otherwise ("", the unpaced note).
def _pace_said(assertions: Sequence[Mapping]) -> tuple[str, str]:
    dis = disagreements(assertions)
    if dis and all(a["replay"].get("paced") for a in dis):
        return " at the session's recorded pace", ""
    return "", f"; the steps were {UNPACED}"


# Returns the disagreement in one clause containing HELD_IN_SESSION; "" without one.
def words(assertions: Sequence[Mapping]) -> str:
    said = _said(assertions)
    if not said:
        return ""
    at, unpaced = _pace_said(assertions)
    return f"Haskap's replay without the model{at} {said}, {HELD_IN_SESSION}{unpaced}"


# Returns what the replay showed of the session's failures: SAME_WAY when there is no
# disagreement, else that it reproduced the failures and also failed what the session held.
def same_way_words(assertions: Sequence[Mapping]) -> str:
    said = _said(assertions)
    if not said:
        return SAME_WAY
    at, unpaced = _pace_said(assertions)
    return ("replaying the recorded steps without the model reproduced its failures, and it "
            f"also {said}{at}, {HELD_IN_SESSION}{unpaced}")


# Returns one evidence line per disagreement: what held in the session and what Haskap's
# replay (named by SOURCES) found.
def evidence(assertions: Sequence[Mapping]) -> list[str]:
    return [f"assertion {a['id']} ({a.get('kind')} {a.get('selector') or ''}) held in the model's "
            f"session; in {SOURCES.get(a['replay'].get('by'), 'a replay')} by Haskap, without the "
            "model, it "
            + (f"failed: expected {a.get('expected')!r}, found {a['replay'].get('actual', '')!r}"
               if a["replay"].get("passed") is False else "recorded no result")
            for a in disagreements(assertions)]


# Applies a result's replay disagreements to it, in place.
# Inputs: base is a SpecialistResult whose assertions note() has marked.
# Returns: base. Without disagreements it is unchanged. Otherwise the evidence gets one line
#   per disagreement (SAME_WAY dropped), and: a paced disagreement on a result not already
#   failed makes it failed with CLASSIFICATION, blocking when its profile is blocking
#   (base.required); else a passed result becomes incomplete, not blocking, with
#   UNPACED_CLASSIFICATION; else the summary gets the disagreement clause once.
def apply(base):
    dis = disagreements(base.assertions)
    if not dis:
        return base
    from harness.specialists import selector_fix

    w = words(base.assertions)
    paced = paced_disagreements(base.assertions)
    base.evidence = [e for e in base.evidence if e != SAME_WAY] + [
        e for e in evidence(base.assertions) if e not in base.evidence]
    held = sum(1 for a in base.assertions if a.get("passed")) - len(dis)
    at, unpaced = _pace_said(base.assertions)
    whole = (f"{held} of {len(base.assertions)} assertions held in the model's session and in "
             f"Haskap's replay; {len(dis)} held in the model's session only "
             f"({_ids(str(a['id']) for a in dis)}): Haskap's replay of the same steps without the "
             f"model{at} {_said(base.assertions)}{unpaced}.")
    if paced and base.outcome != "failed":
        was = base.outcome
        base.outcome, base.classification = "failed", CLASSIFICATION
        base.blocking = base.required
        base.summary = (whole + " A failure at the session's recorded pace is a failure."
                        + ("" if was == "passed" else " " + base.summary)
                        + (selector_fix.summary_words(base) if was == "passed" else ""))
        base.uncertainty = ""
    elif base.outcome == "passed":
        base.outcome, base.blocking = "incomplete", False
        base.classification = UNPACED_CLASSIFICATION
        base.summary = (whole + " The two disagree, so this is not a pass."
                        + selector_fix.summary_words(base))
        base.uncertainty = ("Whether the page does what those assertions check was not shown: "
                            "the model's session and Haskap's replay disagree, and that replay "
                            "could not wait the session's own pace.")
    elif HELD_IN_SESSION not in base.summary:
        base.summary = base.summary.rstrip() + f" {w}: a disagreement, not counted as held."
    return base


# ------------------------------------------------------------ from the files
# The same comparison read from the run's own replay files, for a record whose assertions
# carry no replay marks (harness.record.truthful) or one taken up on a resume.

# Returns the assertion dicts a replay file holds (a list, or a dict's "assertions"); None
# when the file cannot be read or parsed or holds neither.
def _load(path: Path) -> list[dict] | None:
    import json

    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    rows = got if isinstance(got, list) else got.get("assertions") if isinstance(got, dict) else None
    return [x for x in rows or () if isinstance(x, dict)] if rows is not None else None


# Returns a replay folder's pacing.json; the unpaced record when it is missing or unreadable,
# {} when it holds something other than an object.
def _pacing(d: Path) -> dict:
    import json

    try:
        got = json.loads((d / "pacing.json").read_text())
    except (OSError, ValueError):
        return {"applied": False, "why": UNPACED}          # no pacing record: unpaced
    return got if isinstance(got, dict) else {}


# Reads each replay of the candidate's steps under a session's artifact folder.
# Returns: folder name -> {"assertions", "pacing"} for each SOURCES folder and each
#   replay-earlier-<run> folder with a readable, non-empty assertions.json. Earlier
#   sessions' ids become "earlier:<run>:<id>", the form runners._carry gives them.
def on_disk(art: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    art = Path(art)
    for src in SOURCES:
        got = _load(art / src / "assertions.json")
        if got:
            out[src] = {"assertions": got, "pacing": _pacing(art / src)}
    for d in sorted(art.glob(EARLIER_PREFIX + "*")) if art.is_dir() else ():
        got = _load(d / "assertions.json")
        run_id = d.name.removeprefix(EARLIER_PREFIX)
        if got:
            out[d.name] = {"assertions": [{**x, "id": f"earlier:{run_id}:{x.get('id')}"}
                                          for x in got], "pacing": _pacing(d)}
    return out


# Runs note() for each replay on disk under art (on_disk), in place; an earlier session's
# replay counts as by="replay". Used for a result recorded before replay marks existed or
# taken up from the run being resumed.
# Returns: the ids marked.
def mark_from_files(assertions: Sequence[dict], art: Path) -> list[str]:
    out: list[str] = []
    for src, got in on_disk(art).items():
        out += note(assertions, got, by="replay" if src.startswith(EARLIER_PREFIX) else src)
    return out


# Returns the disagreements a recorded result's assertions and its replay files show, as
# [{id, by, passed, paced, actual}], including marks already recorded. Works on copies.
def recorded_disagreements(assertions: Sequence[Mapping], art: Path) -> list[dict]:
    rows = [dict(a) for a in assertions if isinstance(a, Mapping)]
    mark_from_files(rows, art)
    return [{"id": str(a["id"]), **dict(a["replay"])} for a in disagreements(rows)]


# Compares a browser acceptance result taken up from the run being resumed with the replay
# files copied with it (under run_dir/base.artifacts), and applies the disagreements.
# Returns: the words for its take-up record when new marks were made, else "".
# Side effects: changes base in place (note, apply).
def taken_up(base, run_dir: Path) -> str:
    if base.role != "browser_acceptance" or not base.artifacts:
        return ""
    was = base.outcome
    if not mark_from_files(base.assertions, Path(run_dir) / base.artifacts):
        return ""
    apply(base)
    return f"{words(base.assertions)}; it was recorded as {was}"


__all__ = ("CLASSIFICATION", "HELD_IN_SESSION", "NOT_REPLAYED", "PACE_CAP_S", "SAME_WAY", "UNPACED",
           "UNPACED_CLASSIFICATION", "apply", "disagreements", "evidence", "mark_from_files",
           "note", "on_disk", "pace", "paced_disagreements", "pacing_words",
           "recorded_disagreements", "same_way_words", "taken_up", "words")
