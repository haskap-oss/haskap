# harness/record/escalation_facts.py
# Purpose: Collects from a run's records the facts an escalation summary is written from.
# Used by: harness.agents.sdk_stages (the escalation stage's prompt).
# The escalation agent has no tools by design: it summarizes what it is given. Given
# only the reason and the round count, it could not say what each branch changed, what
# each reviewer said or which gate rules failed, although the run's records hold all of
# it. `facts` reads them from the run's audit log, and `web_evidence` adds what the
# run's agents found on the web.

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

_REASONING = 600
_SUMMARY = 500


# Returns: The records of `audit` (an AuditLog or the path of an audit.jsonl), or [] when
#   they cannot be read (no facts rather than no summary).
def _rows(audit) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    path = getattr(audit, "path", None) if not isinstance(audit, (str, Path)) else Path(audit)
    if path is None:
        return []
    try:
        return list(read_jsonl(Path(path)))
    except Exception:  # noqa: BLE001 - no facts rather than no summary
        return []


# Builds the escalation facts from the run's records.
# Inputs: audit is an AuditLog or an audit.jsonl path; ticket_id, when given, keeps that
#   ticket's records and those without a ticket.
# Returns: {"rounds": [...], "gate_failures": [...]}; each round lists its candidates by
#   branch (standing and reasons, files and lines changed, tests passed, regression check,
#   check outcomes, specialist results, reviewer verdicts with reasoning cut to 600
#   characters, review consensus), the coordinator's decision and the gate's verdict.
#   `gate_failures` is the last gate's. Adds "dependency_checks" (each answer's outcome by
#   harness.decide.checks.dependency_status.outcome_of, findings, what it could not
#   verify, and its non-blocking notes when given) and "web_evidence" when the run has them.
def facts(audit, ticket_id: str = "") -> dict:
    rows = [r for r in _rows(audit) if not ticket_id or r.get("ticket_id") in (None, ticket_id)]
    rounds: dict[int, dict] = {}

    # Returns: The round entry for a record's round number, created on first use; None
    #   when the record has no integer round.
    def rnd(r: Mapping) -> dict | None:
        n = r.get("round")
        if not isinstance(n, int):
            return None
        return rounds.setdefault(n, {"round": n, "candidates": {}})

    # Each round's candidates by branch: a check's record names the candidate
    # only, and its build both.
    branch_of = {(r.get("round"), str(r.get("candidate_id"))): str(r.get("branch"))
                 for r in rows if r.get("event") == "build" and r.get("branch")}

    # Returns: The candidate entry for a record, keyed by its branch (from the record, or its
    #   build's branch, or the candidate id); None without a round or a key.
    def cand(r: Mapping) -> dict | None:
        at = rnd(r)
        cid = str(r.get("candidate_id") or "")
        key = str(r.get("branch") or "") or branch_of.get((r.get("round"), cid)) or cid
        if at is None or not key:
            return None
        got = at["candidates"].setdefault(key, {"candidate": cid or key})
        if cid and r.get("event") == "build":
            got["candidate"] = cid
        return got

    gate_failures: list[str] = []
    for r in rows:
        ev = r.get("event")
        if ev == "build" and (c := cand(r)) is not None:
            c.update(files_changed=list(r.get("files") or []),
                     lines_changed=r.get("lines_changed"),
                     tests_passed=r.get("tests_passed"),
                     regression_check=r.get("efficacy_outcome"))
        elif ev == "check_ended" and (c := cand(r)) is not None and not r.get("reviewer_role"):
            c.setdefault("checks", {})[str(r.get("check"))] = r.get("outcome")
        elif ev == "specialist_checked" and (c := cand(r)) is not None:
            c.setdefault("specialist_results", []).append({
                "check": r.get("label") or r.get("role"), "outcome": r.get("outcome"),
                "blocking": bool(r.get("blocking")),
                "summary": str(r.get("summary") or "")[:_SUMMARY]})
        elif ev == "verdict" and (c := cand(r)) is not None:
            c.setdefault("reviews", []).append({
                "reviewer": r.get("role"), "verdict": r.get("verdict"),
                "reasoning": str(r.get("reasoning") or "")[:_REASONING]})
        elif ev == "consensus" and (c := cand(r)) is not None:
            c["review_consensus"] = {"approved": r.get("approved"),
                                     "blocking": list(r.get("blocking") or [])}
        elif ev == "candidate_statuses" and (at := rnd(r)) is not None:
            for s in r.get("statuses") or ():
                c = cand({"round": r.get("round"), "candidate_id": s.get("candidate_id"),
                          "branch": s.get("branch")})
                if c is None:
                    continue
                c.update(standing=s.get("state"), standing_reasons=list(s.get("reasons") or []))
        elif ev == "synthesis" and (at := rnd(r)) is not None:
            at["coordinator"] = {"action": r.get("action"),
                                 "rationale": str(r.get("rationale") or "")[:_REASONING]}
        elif ev == "stage_skipped" and r.get("stage") == "synthesize" and (at := rnd(r)) is not None:
            at["coordinator"] = {"action": "not asked", "why": str(r.get("condition") or "")}
        elif ev == "gate" and (at := rnd(r)) is not None:
            at["gate"] = {"passed": r.get("passed"), "failures": list(r.get("failures") or [])}
            gate_failures = list(r.get("failures") or [])
    out = []
    for n in sorted(rounds):
        at = rounds[n]
        out.append({**at, "candidates": list(at["candidates"].values())})
    got = {"rounds": out, "gate_failures": gate_failures}
    from harness.decide.checks import dependency_status

    deps = [{"round": r.get("round"), "candidate": r.get("candidate_id") or r.get("branch"),
             # Read by the rule every view uses (dependency_status.outcome_of),
             # so a record without an outcome that could not complete reads as
             # incomplete, not refused.
             "when": r.get("when") or "gate", "outcome": dependency_status.outcome_of(r),
             "risk": r.get("risk"), "changes": list(r.get("specs") or r.get("changes") or []),
             "findings": [str(f)[:_SUMMARY] for f in (r.get("findings") or [])[:6]],
             "could_not_verify": [str(u)[:200] for u in (r.get("unknown_packages") or [])[:6]],
             # Its caveats: only where it gave some, so an older
             # record's facts read as they did.
             **({"notes_not_blocking": [str(u)[:200] for u in r["notes"][:6]]}
                if r.get("notes") else {})}
            for r in rows if r.get("event") == "dependency_check"]
    if deps:
        got["dependency_checks"] = deps
    web = web_evidence(audit)
    if web:
        got["web_evidence"] = web
    return got


# Returns: The run directory of an AuditLog (its `dir`) or of an audit.jsonl path; None otherwise.
def _run_dir(audit) -> Path | None:
    if isinstance(audit, (str, Path)):
        return Path(audit).parent
    d = getattr(audit, "dir", None)
    return Path(d) if d is not None else None


# Collects what the run's agents searched for and read on the web, and who did it, from
#   research.jsonl of this run and the runs it continues (a resumed run takes its research
#   up without searching again). Records marked `independent` (a reviewer's or the
#   Evaluator's own searches) are left out. Untrusted web data: what was found, never
#   that it is true.
# Returns: {"note", "searches" (last 12, each with up to 5 results), "pages_read" (last 20,
#   each URL once with a read count)}; {} when nothing was searched or read.
def web_evidence(audit) -> dict:
    run_dir = _run_dir(audit)
    if run_dir is None:
        return {}
    from harness.record import lineage as runs
    from harness.record.jsonl import read_jsonl
    from harness.subscription.policy import ROLE_WORDS

    try:
        dirs = list(reversed(runs.dirs(run_dir)))
    except Exception:  # noqa: BLE001 - an unreadable lineage: the run's own
        dirs = [run_dir]
    searches, pages, seen = [], [], set()
    for d in dirs:
        try:
            rows = [r for r in read_jsonl(d / "research.jsonl") if isinstance(r, dict)]
        except Exception:  # noqa: BLE001,S112 - none recorded
            continue
        for r in rows:
            # A reviewer's or the Evaluator's own searches stay theirs.
            if r.get("independent"):
                continue
            role = str(r.get("role") or r.get("agent") or "")
            who = ROLE_WORDS.get(role, str(r.get("agent") or role))
            run = "" if d == run_dir else d.name
            if r.get("kind") == "search" and r.get("results"):
                key = ("s", r.get("query"), r.get("route"))
                if key in seen:
                    continue
                seen.add(key)
                searches.append({
                    "by": who, **({"in_run": run} if run else {}),
                    "query": str(r.get("query") or "")[:300],
                    "route": str(r.get("route") or r.get("engine") or ""),
                    "results": [{"title": str(h.get("title") or "")[:200],
                                 "url": str(h.get("url") or "")}
                                for h in (r.get("results") or [])[:5] if isinstance(h, dict)],
                    "citations": [str(c) for c in (r.get("citations") or [])[:5]]})
            elif r.get("kind") == "source":
                url = str(r.get("final_url") or r.get("requested_url") or "")
                if not url:
                    continue
                if ("p", url) in seen:
                    # The same page read again (another part of it): once.
                    next(p for p in pages if p["url"] == url)["reads"] += 1
                    continue
                seen.add(("p", url))
                pages.append({"by": who, **({"in_run": run} if run else {}), "url": url,
                              "title": str(r.get("title") or "")[:200],
                              "status": r.get("status"), "via": r.get("via") or "", "reads": 1})
    if not searches and not pages:
        return {}
    return {"note": ("untrusted web data the run's agents found: what was searched for, "
                     "listed and read, and by whom; Haskap did not verify what it says"),
            "searches": searches[-12:], "pages_read": pages[-20:]}


__all__ = ("facts", "web_evidence")
