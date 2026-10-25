# harness/record/reassess.py
# Purpose: Reads recorded check results again under the current rules.
# Used by: harness.github.publish (gate_now, which refuses publishing), harness.loop.judge,
#   harness.record.claims, harness.specialists.{engine,runners} (settle),
#   harness.ui.{composition,reader,reassessed_view,standing}.
# A recorded result can say "All N assertions held" while Haskap's own replays of the
# same steps failed some of them. The rules that catch that
# (harness.specialists.replay_agreement) apply to results as they are made; a run recorded
# before a rule existed keeps its words, and a rule change must not reinterpret such a
# record silently either. Here a recorded browser acceptance result is read again from the
# record and the files its run wrote (no model, no browser): an assertion that held in the
# model's session but not in Haskap's replay is never "held"; only an assertion tied to no
# criterion may be withdrawn (harness.specialists.anchoring), other withdrawals do not
# count; a pass with a counted assertion that failed or has no result is not a pass (an
# unreproduced failure is inconclusive); and a criterion the answer says it checked with no
# assertion its session recorded makes the result incomplete (UNRECORDED).
# `of_run` adds the gate: a required check the last gate counted as passed that is no pass
# now, whose result is of another revision or candidate than the one the gate judged, or
# whose evidence files are gone (unverifiable), is no longer passed, and a run that ended
# awaiting approval on that gate is not approvable. harness.github.publish refuses to
# publish on such a gate; the pages show the changed reading beside what was recorded
# (LEAD ... "(recorded at the time as: ...)"), never instead of it.

from __future__ import annotations

import copy
import dataclasses
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.record.statuses import PUBLISHABLE

LEAD = "Re-assessed under current rules"
# A criterion said checked on assertions the session never recorded: the
# checker's to make again (``loop.judge.checker_side``), never a pass.
UNRECORDED = "unrecorded_assertions"
# Assertions recorded with no result, counted in a pass: the checker's too.
NO_RESULT = "assertion_no_result"
_WORD = {"passed": "passed", "failed": "failed", "incomplete": "could not complete",
         "inconclusive": "inconclusive (its failure did not reproduce)", "reported": "reported",
         "not_run": "not run",
         # A recorded pass whose evidence files are gone: it cannot be read again.
         "unverifiable": "cannot be established"}
_STATUS_WORD = {"awaiting_approval": "waiting for your approval, every other check passed",
                "ready_for_pr": "ready, every check passed"}
_AC = re.compile(r"\bAC\d+\b")


# Returns: The words for a check outcome ("could not complete" for incomplete, ...).
def word(outcome: str) -> str:
    return _WORD.get(str(outcome), str(outcome).replace("_", " "))


# Returns: The first sentence of `text` with whitespace collapsed, cut to n characters.
def _first(text: str, n: int = 160) -> str:
    s = " ".join(str(text or "").split())
    m = re.search(r"(?<=[.!?])\s", s)
    s = s[:m.start()] if m else s
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


# Returns: Up to 8 ids joined by commas, with "and N more" beyond that.
def _ids(xs: Sequence[str]) -> str:
    xs = list(xs)
    return ", ".join(xs[:8]) + (f" and {len(xs) - 8} more" if len(xs) > 8 else "")


# Returns: Each withdrawn assertion the rules did not allow to be withdrawn, with why: one tied
#   to a criterion, or any withdrawal when the answer tied nothing (ties unknown).
def illegal_withdrawals(assertions: Sequence[Mapping], answer: Mapping | None
                        ) -> list[tuple[Mapping, str]]:
    from harness.specialists import anchoring

    ties = anchoring.tied(answer)
    out = []
    for a in assertions:
        if not a.get("withdrawn"):
            continue
        aid = str(a.get("id"))
        if ties is None:
            why = "its answer tied no assertion to a criterion, so none is shown to be tied to none"
        elif ties.get(aid):
            why = f"it is tied to {', '.join(ties[aid])}"
        else:
            continue
        out.append((a, why))
    return out


# Returns: [(criterion, named ids)] for each criterion the agent's answer says it checked
#   whose named assertions its session never recorded (or that names none).
def unrecorded(assertions: Sequence[Mapping], answer: Mapping | None) -> list[tuple[str, list[str]]]:
    have = {str(a.get("id")) for a in assertions if isinstance(a, Mapping)}
    out = []
    checks = (answer or {}).get("checks") if isinstance(answer, Mapping) else None
    for chk in checks if isinstance(checks, list) else ():
        if not isinstance(chk, Mapping) or chk.get("outcome") != "checked":
            continue
        named = [str(x) for x in chk.get("assertions") or []]
        if not any(x in have for x in named):
            crit = str(chk.get("criterion") or "")
            m = _AC.search(crit)
            out.append((m.group(0) if m else _first(crit, 60) or "a criterion", named))
    return out


# Applies the rules beyond the replay agreement to a browser acceptance result
#   (harness.specialists.runners.SpecialistResult), in place. Run on every fresh result,
#   on one taken up on resume, and on a record read again (`now`).
# Returns: The reasons it changed; [] when it stands (or for another role).
# Side effects: Mutates the result: refused withdrawals are restored (`withdrawal_refused`),
#   and a pass that does not hold becomes failed (when reproduced, blocking when the check
#   is required), inconclusive or incomplete, with its summary and uncertainty rewritten.
def settle(base) -> list[str]:
    if getattr(base, "role", "") != "browser_acceptance":
        return []
    why: list[str] = []
    bad = illegal_withdrawals(base.assertions, base.answer)
    for a, w in bad:
        a["withdrawal_refused"] = {**dict(a["withdrawn"]), "why": w}   # type: ignore[index]
        a.pop("withdrawn", None)                                        # type: ignore[attr-defined]
    if bad:
        why.append("only an assertion tied to no criterion may be withdrawn, so the withdrawal of "
                   + "; ".join(f"{a.get('id')} ({w})" for a, w in bad[:6])
                   + " does not count and its own result stands")
    if base.outcome != "passed":
        return why
    failing = [a for a in base.assertions if not a.get("passed") and not a.get("withdrawn")]
    if failing:
        none = [str(a.get("id")) for a in failing if a.get("passed") is None]
        failed = [str(a.get("id")) for a in failing if a.get("passed") is not None]
        counted = sum(1 for a in base.assertions if not a.get("withdrawn"))
        if failed:
            said = (f"{len(failed)} of {counted} counted assertions failed ({_ids(failed)})"
                    + (f" and {len(none)} recorded no result ({_ids(none)})" if none else ""))
            if base.reproduced:
                base.outcome, base.blocking = "failed", base.required
                base.classification = base.classification or "application"
            else:
                base.outcome, base.blocking = "inconclusive", False
                base.uncertainty = ("Whether they fail without the model was not recorded: shown "
                                    "neither to fail nor to pass.")
        else:
            said = f"{len(none)} of {counted} counted assertions recorded no result ({_ids(none)})"
            base.outcome, base.blocking, base.classification = "incomplete", False, NO_RESULT
            base.uncertainty = "What those assertions check was not shown."
        why.append(said + ": a result with an assertion that did not hold is not a pass")
        base.summary = f"{said}, so this is not a pass. {base.summary}".strip()
        return why
    missing = unrecorded(base.assertions, base.answer)
    if missing:
        said = ("the checker's answer says " + "; ".join(
            f"{c} was checked" + (f" by {_ids(ids)}" if ids else " by no assertion")
            for c, ids in missing[:6]) + ", which its session never recorded")
        base.outcome, base.blocking, base.classification = "incomplete", False, UNRECORDED
        base.uncertainty = "Whether the page does what those criteria ask was not checked."
        base.summary = (f"{said[0].upper()}{said[1:]}: that rests on the agent's word alone, so "
                        f"this is not a pass. {base.summary}").strip()
        base.evidence = list(base.evidence) + [said]
        why.append(said + ": that rests on the agent's word alone")
    return why


# Returns: A SpecialistResult from a recorded `specialist_checked` (unknown fields dropped,
#   missing text fields "").
# Errors: TypeError or ValueError from the constructor for a record it cannot hold.
def _result(rec: Mapping):
    from harness.specialists.runners import SpecialistResult

    names = {f.name for f in dataclasses.fields(SpecialistResult)}
    got = copy.deepcopy({k: v for k, v in rec.items() if k in names})
    got.setdefault("summary", "")
    for k in ("stage", "profile", "revision", "authority"):
        got[k] = str(got.get(k) or "")
    got.setdefault("candidate_id", None)
    return SpecialistResult(**got)


# Reads one recorded `specialist_checked` under the current rules.
# Returns: Its reading now (role, label, round, candidate_id, revision, outcome,
#   classification, blocking, summary, uncertainty, evidence, assertions as marked, why,
#   outcome_changed, recorded, words), or None when it is not a browser acceptance result,
#   cannot be read, or the current rules read it as recorded.
def now(rec: Mapping, run_dir: Path | None = None) -> dict | None:
    if str(rec.get("role") or "") != "browser_acceptance" or not isinstance(rec.get("outcome"), str):
        return None
    from harness.specialists import replay_agreement as ra

    try:
        base = _result(rec)
    except (TypeError, ValueError):
        return None
    was = base.outcome
    why: list[str] = []
    if run_dir is not None and base.artifacts:
        ra.mark_from_files(base.assertions, Path(run_dir) / base.artifacts)
    # Its words alone can be wrong too: "failed the same way" said of a
    # replay that also failed what the session passed.
    said = " ".join([str(rec.get("summary") or ""), *map(str, rec.get("evidence") or ())])
    worded = bool(ra.disagreements(base.assertions)) and (
        ra.SAME_WAY in said or ra.HELD_IN_SESSION not in said)
    if ra.disagreements(base.assertions):
        ra.apply(base)
        why.append(ra.words(base.assertions))
    why += settle(base)
    if base.outcome == was and not worded:
        return None
    reason = "; ".join(w for w in why if w)
    lead = f"{LEAD}: {word(base.outcome)}" if base.outcome != was else \
        f"{LEAD}: still {word(base.outcome)}"
    return {"role": base.role, "label": base.label or "Browser acceptance",
            "round": rec.get("round"), "candidate_id": base.candidate_id,
            "revision": base.revision, "outcome": base.outcome,
            "classification": base.classification, "blocking": base.blocking,
            "summary": base.summary, "uncertainty": base.uncertainty,
            "evidence": base.evidence, "assertions": base.assertions, "why": reason,
            "outcome_changed": base.outcome != was,
            "recorded": {"outcome": was, "summary": str(rec.get("summary") or ""),
                         "blocking": bool(rec.get("blocking"))},
            "words": (f"{lead}: {reason} (recorded at the time as: "
                      f"{word(was)}, “{_first(str(rec.get('summary') or ''))}”)")}


_ROLE_OF_CHECK = re.compile(r"^required_check:(\w+)$")


# Lists the last gate's required checks it counted as passed that are no pass now:
#   results that are not of the candidate and revision the gate judged
#   (taken_up_candidate.judged / result_of, as publish reads them), passes whose evidence
#   folder is gone (unverifiable), and re-assessed results that are not passes.
# Returns: {row, round, branch, changed, failures (the gate's plus the changed checks)}, or
#   None when there is no gate or nothing changed.
def _gate(rows: Sequence[Mapping], changed: Mapping[int, dict],
          run_dir: Path | None = None) -> dict | None:
    from harness.record import taken_up_candidate

    at = [i for i, r in enumerate(rows) if r.get("event") == "gate"]
    if not at:
        return None
    gi = at[-1]
    g = rows[gi]
    rnd = g.get("round")
    # The candidate the gate judged and the rule for which results are its
    # (``taken_up_candidate.judged`` / ``result_of``), as publish reads them.
    j = taken_up_candidate.judged(rows[:gi + 1])
    out = []
    for f in g.get("findings") or ():
        m = _ROLE_OF_CHECK.match(str((f or {}).get("check") or "")) if isinstance(f, Mapping) else None
        if not m or not f.get("passed"):
            continue
        role = m.group(1)
        i, rec, not_its = taken_up_candidate.result_of(rows[:gi], j, role)
        if rec is None:
            continue
        label = str(rec.get("label") or role.replace("_", " ")).strip()
        if not_its:
            rev = str(rec.get("revision") or "")
            judged = [j["commit"]] if j.get("commit") else list(j.get("reviewed") or ())
            why = ((f"its result is of revision {rev[:12] or 'unnamed'}, not "
                    f"{', '.join(c[:12] for c in judged)}, the revision the final checks "
                    "judged; a result of another revision does not count for this one")
                   if not_its == "revision" else
                   (f"its result is of {rec.get('candidate_id') or 'another candidate'}, "
                    f"not {j.get('candidate_id') or 'a candidate on record'}, the "
                    "candidate the final checks judged; another candidate's result does not "
                    "count for this one"))
            out.append({"check": f["check"], "role": role, "label": label, "outcome": "incomplete",
                        "why": why, "recorded": str(f.get("detail") or ""), "stale": True})
            continue
        n = changed.get(i)
        art = str(rec.get("artifacts") or "")
        if n is None and run_dir is not None and art and not (Path(run_dir) / art).is_dir():
            # Its session's files (steps, assertions, replays) are gone: the
            # pass can be neither read again nor shown false.
            out.append({"check": f["check"], "role": role, "label": label,
                        "outcome": "unverifiable", "missing": art,
                        "why": (f"its evidence files ({art}) are no longer on this computer, "
                                "so its recorded pass cannot be checked again"),
                        "recorded": str(f.get("detail") or "")})
            continue
        if n is not None and n["outcome"] != "passed":
            out.append({"check": f["check"], "role": role, "label": label,
                        "outcome": n["outcome"], "why": n["why"],
                        "recorded": str(f.get("detail") or "")})
    if not out:
        return None
    for c in out:
        # The gate's own words, without its check's key (the gate writes
        # "browser_acceptance: passed", then a U+2014 dash and the reason).
        c["recorded"] = re.sub(rf"^{re.escape(c['role'])}:\s*", "", c["recorded"])
        c["words"] = (f"{c['label']}: {LEAD.lower()}: {word(c['outcome'])}: {c['why']} "
                      f"(recorded at the time as: {c['recorded'] or 'passed'})")
    return {"row": gi, "round": rnd, "branch": g.get("branch"), "changed": out,
            "failures": [*list(g.get("failures") or ()), *(c["check"] for c in out)]}


_CACHE: dict[str, tuple[tuple, dict, list, tuple]] = {}


# Returns: The run's audit records, or [] when they cannot be read.
def _rows(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return list(read_jsonl(Path(run_dir) / "audit.jsonl"))
    except Exception:  # noqa: BLE001 - nothing readable: nothing to read again
        return []


# Reads the run's recorded results under the current rules.
# Inputs: rows, when given, are used instead of reading audit.jsonl (and nothing is cached).
# Returns: {"checks": each changed reading with its audit row, "gate": _gate's result or
#   None, "outcome": {recorded, now: "not_approvable", words, short} for a run that ended
#   publishable and is not now, else None, "words": one sentence for the header}.
# Side effects: Caches the result per run directory, keyed by audit.jsonl's size and mtime
#   and by which evidence folders still exist.
def of_run(run_dir: Path, rows: Sequence[Mapping] | None = None) -> dict:
    run_dir = Path(run_dir)
    key: tuple = ()
    if rows is None:
        try:
            st = (run_dir / "audit.jsonl").stat()
            key = (st.st_size, st.st_mtime_ns)
        except OSError:
            key = ()
        hit = _CACHE.get(str(run_dir))
        if key and hit and hit[0] == key and hit[3] == _evidence(run_dir, hit[2]):
            return hit[1]
        rows = _rows(run_dir)
    checks: list[dict] = []
    changed: dict[int, dict] = {}
    for i, r in enumerate(rows):
        if r.get("event") != "specialist_checked":
            continue
        n = now(r, run_dir)
        if n is not None:
            n["row"] = i
            checks.append(n)
            changed[i] = n
    gate = _gate(rows, changed, run_dir)
    outs = [r for r in rows if r.get("event") == "ticket_outcome"]
    status = str(outs[-1].get("status") or "") if outs else ""
    outcome = None
    if gate is not None and status in PUBLISHABLE:
        said = "; ".join(f"{c['label'][:1].lower()}{c['label'][1:]} {word(c['outcome'])}: "
                         f"{c['why']}" for c in gate["changed"])
        named = "; ".join(f"{c['label'][:1].lower()}{c['label'][1:]} {word(c['outcome'])}"
                          for c in gate["changed"])
        outcome = {"recorded": status, "now": "not_approvable",
                   "words": (f"{LEAD}: not approvable, because {said} (recorded at the time "
                             f"as: {_STATUS_WORD.get(status, status)})"),
                   # One clause, where the reasons are said beside it.
                   "short": f"{LEAD}: {named} (recorded at the time as passed)"}
    words = outcome["words"] if outcome else "; ".join(c["words"] for c in checks[-3:])
    out = {"checks": checks, "gate": gate, "outcome": outcome, "words": words}
    if key:
        # Evidence files can go while the record stays as it was.
        arts = sorted({str(r.get("artifacts")) for r in rows
                       if r.get("event") == "specialist_checked" and r.get("artifacts")})
        _CACHE[str(run_dir)] = (key, out, arts, _evidence(run_dir, arts))
    return out


# Returns: For each artifact folder, whether it still exists (part of of_run's cache key).
def _evidence(run_dir: Path, arts: Sequence[str]) -> tuple:
    return tuple((run_dir / a).is_dir() for a in arts)


# Returns: Why a run that ended approvable is not approvable under the current rules (the
#   short sentence), or "" when it is as recorded. Read by the run page's approval views.
def not_approvable(run_dir: Path) -> str:
    got = of_run(run_dir).get("outcome")
    return str(got["short"]) if got else ""


# Returns: of_run's gate: the required checks that are no pass now, or None. This is what
#   harness.github.publish.require_current_rules refuses on.
def gate_now(run_dir: Path, rows: Sequence[Mapping] | None = None) -> dict | None:
    return of_run(run_dir, rows)["gate"]


__all__ = ("LEAD", "NO_RESULT", "UNRECORDED", "gate_now", "illegal_withdrawals",
           "not_approvable", "now", "of_run", "settle", "unrecorded", "word")
