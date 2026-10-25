# harness/subscription/request_budget.py
# Purpose: Works out the default request limit of a new run or a resume, and the line that shows it.
# Used by: harness.cli, harness.record.resume_preview, harness.ui.scope_view, harness.ui.server.
# Every run has a hard model-request limit (``request_limit``), shown before it
# starts. Its default never passes the ceiling (Settings, Execution;
# ``harness.runtime.request_settings``, 500 unless changed). A new run's default is
# its workflow's expected use (``harness.workflow.estimate.expected_requests``) plus
# the margin (50% unless changed), rounded up to tens and at least
# ``request_settings.MINIMUM``; the fallback (100 unless changed) when the workflow's
# calls cannot be listed. A resume's default is what is left of the task's
# authorization (the most any run of its lineage was given on top of what the
# lineage had used when it started) less what every run of the lineage used, from
# their ledgers; no more than its work plan's upper estimate when the plan bounds
# the rest. When nothing is left the resume needs a larger budget from the person.
# Three figures are kept apart: the expected use, the default derived from it, and
# the worst case (every loop to its bound, every optional step, each call at its own
# bound); a resume's are of what is left only (``remaining``). A limit above the
# default plus ``ask_above_pct`` (100% unless changed) needs "Approve the larger
# budget" (``--approve-larger-budget``); one above the ceiling is refused. Requests
# are counted, never priced.

from __future__ import annotations

import math
from pathlib import Path


# The most model requests one run may be given (Settings, Execution).
def ceiling() -> int:
    from harness.runtime import request_settings

    return request_settings.current().ceiling


# The largest limit a run with default ``default`` may be given without "Approve the
# larger budget": the default plus ``ask_above_pct``, rounded up, at most the ceiling.
# Returns: None when ``default`` is None.
def approve_above(default: int | None) -> int | None:
    from harness.runtime import request_settings

    if default is None:
        return None
    s = request_settings.current()
    return min(s.ceiling, math.ceil(int(default) * (100 + s.ask_above_pct) / 100))


# ``definition``'s expected model requests (``estimate.expected_requests``), or None
# when it is not a readable definition or the estimate fails.
def expected(definition: dict | None) -> dict | None:
    if not isinstance(definition, dict):
        return None
    try:
        from harness.workflow import definition as wd
        from harness.workflow import estimate

        if definition.get("version") not in wd.READABLE:
            return None
        return estimate.expected_requests(definition.get("parameters") or {})
    except Exception:  # noqa: BLE001 - no reliable estimate: the fallback applies
        return None


# A readable definition's parameters (versions in ``definition.READABLE``), or None.
def _params(definition: dict | None) -> dict | None:
    from harness.workflow import definition as wd

    if not isinstance(definition, dict) or definition.get("version") not in wd.READABLE:
        return None
    params = definition.get("parameters")
    return params if isinstance(params, dict) else None


# The most model requests ``definition``'s calls may make (``estimate.worst_case``),
# optionally from ``progress``; None for an unreadable definition.
def worst_case(definition: dict | None, config, progress: dict | None = None) -> int | None:
    from harness.workflow import estimate

    params = _params(definition)
    return None if params is None else estimate.worst_case(params, config, progress=progress)


# A new run's default limit and how it was reached: the expected use plus the
# margin, else the fallback; never above the ceiling and at least 1.
# Returns: {limit, kind "new", derived, ceiling, expected, worst_case, margin_pct,
#   fallback, approve_above, lineage_used 0, basis, enforcement}.
def for_new_run(definition: dict | None, config) -> dict:
    from harness.runtime import request_settings

    s = request_settings.current()
    top = s.ceiling
    exp = expected(definition)
    worst = worst_case(definition, config) if exp is not None else None
    if exp is None:
        derived = s.fallback
        basis = f"no reliable estimate for this workflow, so the fallback of {derived}"
    else:
        # In tens: a figure that reads as the allowance it is, not a count.
        derived = max(request_settings.MINIMUM,
                      math.ceil(exp["requests"] * (100 + s.margin_pct) / 1000) * 10)
        basis = f"about {exp['requests']} expected for this workflow, plus {s.margin_pct}%"
    limit = max(1, min(derived, top))
    if derived > top:
        basis += f", held to the most a run can be given ({top})"
    return {"limit": limit, "kind": "new", "derived": derived, "ceiling": top,
            "expected": exp["requests"] if exp else None, "worst_case": worst,
            "margin_pct": s.margin_pct,
            "fallback": exp is None, "approve_above": approve_above(limit),
            "lineage_used": 0, "basis": basis, "enforcement": _enforcement(definition)}


# What the task was authorized to use in all: the largest ``lineage_used + limit``
# over every ``request_limit_set`` its runs recorded (a first run's allowance, a
# larger budget approved for a resume). None when no run recorded one; an unreadable
# run is skipped.
def _authorized(origin: Path) -> int | None:
    from harness.record import lineage
    from harness.record.jsonl import read_jsonl

    best = None
    for d in lineage.dirs(origin):
        try:
            rows = list(read_jsonl(d / "audit.jsonl"))
        except Exception:  # noqa: BLE001,S112 - a run that cannot be read says nothing
            continue
        for e in rows:
            got = e.get("limit") if e.get("event") == "request_limit_set" else None
            if isinstance(got, int) and not isinstance(got, bool) and got > 0:
                total = int(e.get("lineage_used") or 0) + got
                best = total if best is None else max(best, total)
    return best


# What a resume is expected to send, and at most: {"expected", "worst_case"} (None
# where unknown). A resume whose run ended sends its work plan's calls; one whose
# workflow goes on also sends the workflow's rest from how far its lineage got
# (``estimate.progress_of``), never the whole workflow again.
def remaining(plan: dict | None, origin: Path, definition: dict | None, config) -> dict:
    from harness.workflow import estimate

    est = (plan or {}).get("estimate") or {}
    if plan and not plan.get("rest_open"):
        return {"expected": est.get("requests_expected"), "worst_case": est.get("requests_high")}
    params = _params(definition)
    try:
        prog = estimate.progress_of(origin)
        rest = estimate.expected_requests(params, progress=prog)["requests"] \
            if params is not None else None
    except Exception:  # noqa: BLE001 - unknown: the line says so
        prog, rest = None, None
    worst = worst_case(definition, config, prog) if rest is not None else None
    extra, extra_hi = est.get("requests_extra") or 0, est.get("requests_extra_high") or 0
    return {"expected": None if rest is None else rest + int(extra),
            "worst_case": None if worst is None else worst + int(extra_hi)}


# What is left of the task's authorization when this is called: what ``origin``'s
# lineage was authorized in all (``_authorized``, else ``authorized``) less what its runs
# used, from their ledgers (a reservation not yet settled counts at its grant). A run
# of the lineage whose requests were not counted (no ledger) is never 0: it counts at
# the request limit it recorded, the most it was allowed; with none recorded nothing
# is known to be left ("left" 0: a resume needs a limit the person gives it).
# Returns: {"authorized" (None when no run recorded a limit and none is given), "used",
#   "open" (the part of "used" reserved and not settled), "left" (None when
#   "authorized" is None), "runs" (the runs of the lineage), "unknown" (run ids with
#   no count), "unbounded" (those with no recorded limit either), "unreported"}.
def task_count(origin: Path | str, authorized: int | None = None) -> dict:
    from harness.subscription import request_ledger

    origin = Path(origin)
    used = request_ledger.lineage_used(origin)
    authorized = _authorized(origin) or authorized
    unknown = [r for r in used["runs"] if r["requests"] is None]
    unbounded = [r["run_id"] for r in unknown if r.get("limit") is None]
    counted = used["requests"] + sum(int(r["limit"]) for r in unknown if r.get("limit") is not None)
    left = None if authorized is None else 0 if unbounded else max(0, authorized - counted)
    return {"authorized": authorized, "used": counted,
            "open": sum(int(r.get("open") or 0) for r in used["runs"]), "left": left,
            "runs": len(used["runs"]), "unknown": [r["run_id"] for r in unknown],
            "unbounded": unbounded, "unreported": used["unreported"]}


# A resume's default limit: what is left of the task's authorization (a new run's
# default when none was recorded), or the work plan's upper estimate when the plan
# bounds the rest and fits in what is left; never above the ceiling. A lineage run
# with no count is counted at the limit it recorded; when one recorded none, nothing
# is known to be left and the limit is 0.
# Returns: {limit, kind ("plan" or "rest"), derived, basis, approve_above, ceiling,
#   authorized, lineage_used, lineage_unknown, unreported, enforcement, expected,
#   worst_case}; the counts are ``task_count``'s.
def for_resume(plan: dict | None, origin: Path | str, definition: dict | None, config) -> dict:
    origin = Path(origin)
    top = ceiling()
    task = task_count(origin)
    if task["authorized"] is None:
        task = task_count(origin, authorized=for_new_run(definition, config)["limit"])
    authorized, counted, left = task["authorized"], task["used"], task["left"]
    unknown, unbounded, unreported = task["unknown"], task["unbounded"], task["unreported"]
    est = (plan or {}).get("estimate") or {}
    high = est.get("requests_high")
    common = {"ceiling": top, "authorized": authorized, "lineage_used": counted,
              "lineage_unknown": unknown,
              "unreported": unreported, "enforcement": _enforcement(definition),
              **remaining(plan, origin, definition, config)}
    if plan and not plan.get("rest_open") and high is not None and int(high) <= left:
        limit = max(1, min(int(high), top))
        basis = ("the work plan's upper estimate" if int(high) <= top
                 else f"the {top} set in Settings → Execution (the plan's upper estimate is {high})")
        return {"limit": limit, "kind": "plan", "derived": int(high), "basis": basis,
                "approve_above": approve_above(limit), **common}
    limit = min(left, top)
    basis = (f"what is left of this task's {authorized} after the {counted} its runs "
             "used" + (f" ({unreported} of them counted without a report, as the most "
                       "they could have been)" if unreported else ""))
    if unknown:
        basis += (f"; {len(unknown)} of its runs kept no count of their requests, "
                  + (f"so nothing is known to be left ({', '.join(unbounded)} recorded no "
                     "request limit): give the resume a limit yourself" if unbounded else
                     "each counted at the request limit it recorded"))
    if plan and not plan.get("rest_open") and high is not None:
        basis += f"; its work plan may need up to {high}"
    if left > top:
        basis += f", held to the most a run can be given ({top})"
    return {"limit": limit, "kind": "rest", "derived": None, "basis": basis,
            "approve_above": approve_above(limit), **common}


# The budget line's words for the best-effort routes this run's agents may use
# (``request_enforcement.note``); every such route when they cannot be listed.
def _enforcement(definition: dict | None) -> str:
    from harness.subscription import request_enforcement

    return request_enforcement.note(request_enforcement.providers_of(definition))


# A resume's expected use for the line, where the basis does not say it ("" otherwise).
def _figures(info: dict) -> str:
    exp = info.get("expected")
    if isinstance(exp, int) and info.get("kind") in ("plan", "rest"):
        return f"; about {exp} expected" + (" for the rest" if info["kind"] == "rest" else "")
    return ""


# The worst case as what happens then, never beside the limit (a figure above it
# would read as what the run may use); "" when either figure is unknown.
def _worst(info: dict, n) -> str:
    worst = info.get("worst_case")
    if not isinstance(worst, int) or not isinstance(n, int):
        return ""
    if worst > n:
        whose = "the rest of this task" if info.get("kind") in ("plan", "rest") else "this workflow"
        return (f" If every loop ran to its bound, {whose} could need up to {worst} requests; "
                f"the run pauses before sending past {n}, and more can be approved then.")
    return f" At most {worst} even in the worst case."


# The one line the preview and the page show for ``info`` (from ``for_new_run`` or
# ``for_resume``), set ``by`` the default or by someone named.
def line(info: dict, by: str = "default") -> str:
    n = info.get("limit")
    note = f" {info['enforcement']}" if info.get("enforcement") else ""
    if by == "default":
        ask, top = info.get("approve_above"), info.get("ceiling")
        how = "change it with --request-limit" + (
            f", above {ask} with --approve-larger-budget too"
            if isinstance(ask, int) and isinstance(top, int) and ask < top else "")
        most = f"; at most {top} per run" if isinstance(top, int) else ""
        tail = _worst(info, n) + note
        return (f"Request limit: {n} (default: {info.get('basis')}{_figures(info)}{most}; {how})"
                + (f".{tail}" if tail else ""))
    return f"Request limit: {n} (set by {by}).{note}" if note else f"Request limit: {n} (set by {by})"


__all__ = ("approve_above", "ceiling", "expected", "for_new_run", "for_resume", "line",
           "remaining", "task_count", "worst_case")
