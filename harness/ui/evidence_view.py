# harness/ui/evidence_view.py
# Purpose: Builds the run page's evidence report: each acceptance criterion's evidence state, the Documentation role's results and the changed files' scope classes.
# Used by: harness.ui.server (the live and run views' "evidence", the approval diff's
#   "evidence", and the targeted check's answer).
# Read from the run's records only: the gated candidate's completeness record
# (harness.decide.completeness) with the targeted checks recorded since
# (harness.decide.criterion_checks.overlay, for the same commit), the documentation_update
# and documentation_rule records, the ticket in the plan record, the build's changed files
# and the gate's findings. Each criterion has one state (completeness.STATES), one
# acceptance class (completeness.acceptance_class: the one classification the Review and
# Approve tabs show) and a one-sentence reason; its evidence says what each item is, where it
# came from and what it showed; a reviewer's account is labelled "claimed" and never makes a
# criterion verified. needs_acknowledgment is the record's incomplete list after the overlay,
# which is what approval must name (harness.github.publish); acceptance says it once. Documentation results say what was
# done with explicit states, with counts only where Haskap counted something; the
# Documentation role's own account is listed apart as its claims. Nothing is run.

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from harness.decide import completeness as cp
from harness.decide import criterion_checks as cc

_ROLE = {"security_reviewer": "security reviewer", "architecture_reviewer": "architecture reviewer"}
_TEST_RESULT = {"passed": "passed", "failed": "failed", "not_run": "no_result", "skipped": "no_result",
                "suspect_test": "no_result"}
_ORIGIN = {"acceptance": "an acceptance test written before building",
           "candidate": "a test written with the change"}
# Example classes that need someone's authorization to run (harness.specialists.doc_examples).
AUTHORIZATION_CLASSES = ("credentials", "external", "consequential")


# Returns: "<n> <word>", with "s" added to word unless n is 1.
def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Returns: One evidence entry of a completeness row in the page's form
#   {"kind", "source", "detail", "result"}; None for an entry of no known kind.
def _item(e: Mapping) -> dict | None:
    k = e.get("kind")
    if e.get("not_counted"):
        result = "not_counted"
    elif k == "test":
        result = _TEST_RESULT.get(str(e.get("result")), "no_result")
    elif k == "review":
        result = "claimed"
    else:
        result = {"no_result": "inconclusive", "not_run": "no_result"}.get(
            str(e.get("result")), str(e.get("result") or "no_result"))
    if k == "test":
        how = ("it names the criterion (covers:)" if e.get("link") == "marker" else
               "it shares " + ", ".join(str(t) for t in e.get("terms") or []) + " with the criterion")
        # (the recorded result word only where it says more than result, which the page
        # shows beside the detail: "skipped" for no_result, not "passed" twice)
        raw = " ".join(str(e.get("result") or "not_run").split("_"))
        detail = (f"{_ORIGIN.get(str(e.get('origin')), 'a test')}; {how}; in Haskap's run on "
                  "the candidate" + (f": {raw}" if raw.split() != result.split("_") else ""))
        if e.get("static"):
            detail += "; it only inspects files or names, so its pass shows no behaviour"
        if e.get("not_counted"):
            detail += f"; not counted: {e['not_counted']}"
        if e.get("targeted") and e.get("ts"):
            detail += f" (run on request {e['ts']})"
        return {"kind": "test", "source": str(e.get("test") or ""), "detail": detail, "result": result}
    if k == "check":
        suite = e.get("name") == cp.SUITE_CHECK
        detail = str(e.get("detail") or "")
        if suite:
            # Its pass or failure is result, shown beside the detail: said once.
            detail = re.sub(r"; (?:passed|failed) \(linked", " (linked", detail, count=1)
        return {"kind": "suite_run" if suite else "page_check",
                "source": "Haskap's suite run" if suite else str(e.get("name") or "a check"),
                "detail": detail
                + (f"; not counted: {e['not_counted']}" if e.get("not_counted") else ""),
                "result": result}
    if k == "execution":
        facts = [str(f) for f in e.get("facts") or []]
        return {"kind": "execution_record", "source": str(e.get("name") or "the run's records"),
                "detail": "; ".join([x for x in [str(e.get("detail") or ""), *facts] if x]),
                "result": result}
    if k == "review":
        who = _ROLE.get(str(e.get("role")), "a reviewer")
        return {"kind": "review", "source": f"the {who}",
                "detail": "Its account lists this criterion as verified; an account, not a check",
                "result": "claimed"}
    if k == "objective":
        said = "; ".join(str(s) for s in e.get("said") or [])
        return {"kind": "targeted_check" if e.get("targeted") else "objective_check",
                "source": str(e.get("source") or "the candidate"),
                "detail": (f"Checks that {said}: " if said else "") + str(e.get("detail") or "")
                + (f" (run on request {e['ts']})" if e.get("targeted") and e.get("ts") else ""),
                "result": result}
    return None


# Returns: One criterion in the page's form (the evidence SHAPE): id, text, state,
#   state_label, reason, status, evidence, check_available, check, targeted, and its
#   acceptance class (_acceptance_fields: class, class_label, verified_how, available,
#   missing, tests, reviewers, verification). A criterion not yet due (later) and not
#   covered reads status not_yet_due, state unverified, with no check offered, whatever its
#   evidence says; one whose milestone the run can no longer reach (unreached) reads status
#   not_reached and state unverified, with that reason (approval accepts it as not independently verified).
# Inputs: linked is the ids of the change's tests that link to the criterion
#   (criterion_checks.linkable; empty when none), so it may be verified by running those tests
#   when no objective form fits it.
def criterion(row: Mapping, record: Mapping, *, targeted: Mapping | None = None,
              gated: bool = True, later: bool = False, linked: Sequence[str] = (),
              unreached: bool = False) -> dict:
    status = str(row.get("status") or "uncovered")
    if later and status not in cp.DONE:
        # A later milestone builds it: neither met nor failed at this verification.
        status = "not_yet_due"
    evidence = [e for e in row.get("evidence") or [] if isinstance(e, Mapping)]
    state, reason = cp.evidence_state(status, str(row.get("basis") or ""), evidence)
    if unreached and status not in cp.DONE:
        # The run ended before the milestone that checks it: unverified, never failed.
        from harness.ui.completeness_view import NOT_REACHED

        status, state, reason = "not_reached", "unverified", NOT_REACHED
    claims = cc.claims_for_row(row, record)
    items = [x for x in (_item(e) for e in evidence) if x is not None]
    check_available = bool(claims) and gated and status != "not_yet_due" \
        and state not in ("verified_by_check", "not_applicable")
    tests = tuple(linked)
    linked = (not claims and gated and bool(tests) and cc.linked_tests_apply(row)
              and status != "not_yet_due")
    return {"id": str(row.get("id") or ""), "text": cp.criterion_text(str(row.get("text") or "")),
            "state": state, "state_label": cp.STATE_LABELS[state], "reason": reason,
            "status": status,
            "evidence": items,
            **_acceptance_fields(state, str(row.get("basis") or ""), evidence, items,
                                 verification=("objective" if check_available else
                                               "linked_tests" if linked else ""),
                                 linked_tests=tests),
            "check_available": check_available,
            "check": ({"label": "; ".join(cc.describe(claims)),
                       "checks": [c["check"] for c in claims]} if claims else None),
            "targeted": ({"ts": str(targeted.get("ts") or ""), "state": state,
                          "result": str(targeted.get("result") or ""),
                          "detail": str(targeted.get("detail") or ""),
                          # Why its tests could not run, when they could not ("" otherwise).
                          "could_not_run": cc.not_run_reason(targeted)} if targeted else None)}


# How each kind of passing evidence verified a criterion (the row's verified_how).
_HOW = {"objective": "objective_check", "test": "test", "check": "check",
        "execution": "records"}
_RESULT_WORDS = {"passed": "passed", "failed": "failed", "claimed": "an account, not a check",
                 "no_result": "no result", "inconclusive": "no result",
                 "not_applicable": "its condition does not hold", "not_counted": "not counted"}


# Returns: A criterion's acceptance class fields (completeness.acceptance_class of its state):
#   class, class_label; verified_how ("" unless verified: objective_check, test, suite,
#   check or records); available (one line per evidence item: what it is and what it
#   showed); missing (what evidence it lacks, "" when verified, failed or not applicable);
#   tests [{id, link, result}] linked to it; reviewers (whose accounts list it); and
#   verification ({"available": True, "kind", "label"} when Haskap can verify it on request,
#   plus "tests" (the ids of the linked tests it would run) for kind linked_tests; else None).
#   Every word comes from the recorded evidence; none from a model's text.
def _acceptance_fields(state: str, basis: str, evidence: Sequence[Mapping],
                       items: Sequence[Mapping], *, verification: str,
                       linked_tests: Sequence[str] = ()) -> dict:
    klass = cp.acceptance_class(state)
    how = ""
    if klass == "verified":
        how = "objective_check" if state == "verified_by_check" else _HOW.get(basis, "records")
        if how == "test" and not any(e.get("kind") == "test" and e.get("result") == "passed"
                                     and not e.get("static") for e in evidence):
            how = "suite"
    tests = [{"id": str(e.get("test") or ""), "link": str(e.get("link") or ""),
              "result": _TEST_RESULT.get(str(e.get("result")), "no_result")}
             for e in evidence if e.get("kind") == "test" and not e.get("not_counted")]
    reviewers = list(dict.fromkeys(_ROLE.get(str(e.get("role")), "a reviewer")
                                   for e in evidence if e.get("kind") == "review"))
    available = []
    for i in items:
        if i["kind"] == "review":
            who = i["source"].removeprefix("the ")
            available.append(f"{who[:1].upper()}{who[1:]}'s account lists it as verified "
                             "(an account, not a check)")
        else:
            available.append(f"{i['source']}: {_RESULT_WORDS.get(i['result'], i['result'])}")
    if klass in ("verified", "failed", "not_applicable"):
        missing = ""
    elif any(e.get("kind") == "test" and e.get("origin") == "acceptance"
             and e.get("result") in ("not_run", "skipped", "suspect_test") for e in evidence):
        missing = "Its acceptance test has no result on this candidate"
    elif tests:
        missing = "No linked test passed in Haskap's run on the candidate"
    elif linked_tests and verification == "linked_tests":
        missing = "Its linked tests have not run on this candidate"
    else:
        missing = "No test, check or record of Haskap shows it"
    return {"class": klass, "class_label": cp.ACCEPTANCE_LABELS[klass], "verified_how": how,
            "available": available, "missing": missing, "tests": tests, "reviewers": reviewers,
            "verification": ({"available": True, "kind": verification,
                              "label": "Run verification",
                              **({"tests": list(linked_tests)}
                                 if verification == "linked_tests" else {})}
                             if verification and klass in ("reviewer_supported", "unverified")
                             else None)}


# Returns: The acceptance block of the evidence SHAPE for its criterion rows: counts per
#   class, needs (the criteria approval must accept as not independently verified: the
#   record's incomplete list after the overlay, without failed ones, which block approval, and
#   without those not yet due at a milestone, which no verification of it needs),
#   headline, line and acknowledgment (completeness.needs_words: the words every page shows;
#   "" and None when needs is empty), summary (the Review tab's one line: "3 of 6 verified;
#   3 criteria need verification", with failed, not yet due (at milestone, when named) and not
#   applicable counts), and
#   verification {available: the needs Haskap can verify now, busy: why it cannot now (""
#   when it can)}.
def acceptance(rows: Sequence[Mapping], incomplete: Sequence[str], *, busy: str = "",
               milestone: str = "") -> dict:
    counts = {k: sum(1 for r in rows if r.get("class") == k) for k in cp.ACCEPTANCE}
    failed = {str(r.get("id")) for r in rows if r.get("class") == "failed"}
    waiting = {str(r.get("id")) for r in rows if r.get("status") == "not_yet_due"}
    needs = [str(x) for x in incomplete if str(x) not in failed | waiting]
    words = cp.needs_words(needs)
    later = sum(1 for r in rows if r.get("status") == "not_yet_due")
    due = len(rows) - counts["not_applicable"] - later
    summary = "; ".join(x for x in (
        f"{counts['verified']} of {due} verified",
        f"{counts['failed']} failed" if counts["failed"] else "", words["headline"],
        f"{later} not yet due" + (f" at {milestone}" if milestone else "") if later else "",
        f"{counts['not_applicable']} not applicable" if counts["not_applicable"] else "") if x)
    return {"total": len(rows), **counts, "needs": needs, **words, "summary": summary,
            "verification": {"available": [r["id"] for r in rows if r.get("verification")
                                            and r["id"] in needs],
                             "busy": busy}}


# Returns: The Documentation role's results for one candidate (the evidence SHAPE's
#   "documentation"): ran, outcome, files, results [{state, count, detail, items}], claims.
def documentation(audit: Sequence[Mapping], *, candidate_id: str, round_no=None) -> dict:
    rules = [e for e in audit if e.get("event") == "documentation_rule"
             and str(e.get("candidate_id") or "") == candidate_id
             and (round_no is None or e.get("round") == round_no)]
    ups = [e for e in audit if e.get("event") == "documentation_update"
           and str(e.get("candidate_id") or "") == candidate_id
           and (round_no is None or e.get("round") == round_no)]
    if not ups:
        why = str(rules[-1].get("detail") or "") if rules and not rules[-1].get("applies") else ""
        return {"ran": False, "outcome": "not_run", "files": [], "detail": why
                or ("the documentation rule did not apply" if rules else
                    "the Documentation role did not run on this change"),
                "results": [], "claims": []}
    u = ups[-1]
    files = [str(f) for f in u.get("files") or []]
    out: list[dict] = []
    if u.get("outcome") in ("updated", "taken_up") and files:
        how = {str(f.get("path")): str(f.get("change") or "") for f in
               ((u.get("account") or {}).get("files") or []) if isinstance(f, Mapping)}
        out.append({"state": "updated", "count": len(files),
                    "detail": "Haskap took these Markdown files from the Documentation role: "
                    + ", ".join(f + (f" ({how[f]})" if how.get(f) else "") for f in files),
                    "items": []})
    links, refs = u.get("links") or {}, u.get("references") or {}
    broken = [*(links.get("broken") or []), *(refs.get("missing") or [])]
    checked = int(links.get("checked") or 0) + int(refs.get("checked") or 0)
    if broken:
        out.append({"state": "links_broken", "count": len(broken),
                    "detail": "Relative links or file references Haskap found broken",
                    "items": [{"file": str(b.get("file") or ""), "line": b.get("line"),
                               "text": str(b.get("target") or b.get("why") or "")[:200]}
                              for b in broken[:20] if isinstance(b, Mapping)]})
    elif checked:
        out.append({"state": "links_verified", "count": checked,
                    "detail": (f"Haskap checked {_counted(int(links.get('checked') or 0), 'relative link')} "
                               f"and {_counted(int(refs.get('checked') or 0), 'file reference')}; "
                               "none broken"),
                    "items": []})
    out += _examples(u.get("examples") or {}) if u.get("outcome") in ("updated", "taken_up") else []
    claims = [{"check": str(c.get("check") or ""), "target": str(c.get("target") or ""),
               "result": str(c.get("result") or ""), "note": str(c.get("note") or "")[:300]}
              for c in ((u.get("account") or {}).get("checks") or []) if isinstance(c, Mapping)]
    return {"ran": True, "outcome": str(u.get("outcome") or ""), "files": files,
            "detail": "", "results": out, "claims": claims}


# Returns: The example results of a documentation_update record's examples, by state, with
#   the items of each (file, line, text).
def _examples(ex: Mapping) -> list[dict]:
    if not ex:
        return [{"state": "examples_not_checked", "count": None,
                 "detail": "Haskap holds no record of checking the examples", "items": []}]
    items = [i for i in ex.get("items") or [] if isinstance(i, Mapping)]
    if not items and not ex.get("found") and not ex.get("code_blocks"):
        return [{"state": "examples_not_applicable", "count": None,
                 "detail": "The changed documentation has no commands or code blocks", "items": []}]
    groups: dict[str, list[Mapping]] = {}
    for i in items:
        if i.get("result") == "failed":
            key = "examples_failed"
        elif i.get("result") == "passed":
            key = "examples_executed"
        elif str(i.get("class") or "") in AUTHORIZATION_CLASSES:
            key = "examples_need_authorization"
        elif i.get("verified") in ("syntax_checked", "reference_checked") and not any(
                c.get("ok") is False for c in i.get("checks") or [] if isinstance(c, Mapping)):
            key = "examples_parsed_not_executed"
        else:
            key = "examples_not_checked"
        groups.setdefault(key, []).append(i)
    words = {"examples_executed": "Run by Haskap in a scratch copy, confined, and exited 0 "
                                  "(their output is not compared with the text)",
             "examples_failed": "Run by Haskap and failed",
             "examples_need_authorization": "Not run: they need credentials, external access "
                                            "or have consequences, which need your authorization",
             "examples_parsed_not_executed": "Checked without running (syntax or file "
                                             "reference), not executed",
             "examples_not_checked": "Neither run nor checked: Haskap runs only safe commands "
                                     "in shell blocks"}
    order = ("examples_failed", "examples_executed", "examples_parsed_not_executed",
             "examples_need_authorization", "examples_not_checked")
    return [{"state": k, "count": len(groups[k]), "detail": words[k],
             "items": [{"file": str(i.get("file") or ""), "line": i.get("line"),
                        "text": str(i.get("text") or "")[:200]} for i in groups[k][:20]]}
            for k in order if k in groups]


# Returns: The scope classes of the changed files (the evidence SHAPE's "scope").
# Inputs: files overrides the build record's changed files (the approval diff's files).
def scope(audit: Sequence[Mapping], record: Mapping, *, files: Sequence[str] | None = None) -> dict:
    from harness.decide import change_scope, criterion_kind

    branch, cid = str(record.get("branch") or ""), str(record.get("candidate_id") or "")
    builds = [e for e in audit if e.get("event") == "build" and e.get("branch") == branch]
    changed = list(files) if files is not None else (
        [str(f) for f in builds[-1].get("files") or []] if builds else [])
    plans = [e for e in audit if e.get("event") == "plan"]
    ticket = ((plans[-1].get("tickets") or [{}])[0] if plans else {}) or {}
    protected = [str(p) for p in ticket.get("protected_files") or []]
    gates = [e for e in audit if e.get("event") == "gate"]
    deny = []
    for f in (gates[-1].get("findings") or []) if gates else []:
        if isinstance(f, Mapping) and f.get("check") == "denylist_paths" and f.get("passed") is False:
            deny += [part.split(" matches ", 1)[0].strip()
                     for part in str(f.get("detail") or "").split("; ") if " matches " in part]
    only: list[str] = []
    for c in record.get("criteria") or []:
        if isinstance(c, Mapping) and "scope" in (c.get("aspects") or ()):
            only += criterion_kind.classify(str(c.get("text") or ""), protected)["scope_paths"]
    return change_scope.classify(
        changed, declared=[*(ticket.get("new_files") or []), *(ticket.get("expected_files") or [])],
        documentation=change_scope.documentation_files(audit, candidate_id=cid,
                                                       round_no=record.get("round")),
        protected=protected, denylisted=deny, only=only)


# Returns: Why the run's criteria cannot be verified now (criterion_checks.verification_busy),
#   "" when they can or the publication record cannot be read (the check itself refuses then).
def _busy(run_dir: Path) -> str:
    try:
        return cc.verification_busy(run_dir)
    except Exception:  # noqa: BLE001 - a report, never a reason the page fails
        return ""


# Builds the evidence report of the run's gated candidate.
# Inputs: files are the approval diff's changed files (default: the build record's); where
#   locates the run's working copy (harness.github.publish.Locations): with it, a criterion
#   a test of the change links to is offered Run verification (criterion_checks.linkable).
# Returns: None when audit.jsonl cannot be read or holds no completeness record; else the
#   evidence SHAPE: candidate, criteria, counts, needs_acknowledgment, acceptance (acceptance()),
#   documentation, scope.
def of(run_dir: Path, *, files: Sequence[str] | None = None, where=None) -> dict | None:
    from harness.record.jsonl import read_jsonl
    from harness.record.taken_up_candidate import judged

    try:
        audit = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError):
        return None
    record = cc.gated_record(audit)
    if record is None:
        return None
    # A milestone verification's criteria not yet due (harness.ui.due_view, the rule
    # the completeness report reads them with); an unknown source counts all as due.
    from harness.ui import completeness_view

    j = completeness_view._judgement(Path(run_dir), audit, record)
    later = (set(j.get("criteria_not_due") or ()) if j and j.get("source") != "unknown"
             else set())
    # Not yet due only while the run can still reach that milestone (due_view "reachable").
    unreached = later if j and j.get("reachable") is False else set()
    later = later - unreached
    who = judged(audit)
    commit = str(who.get("commit") or "")
    record = cc.overlay(Path(run_dir), record, commit=commit)
    targeted = cc.latest_for(Path(run_dir), branch=str(record.get("branch") or ""),
                             round_no=record.get("round"),
                             candidate_id=str(record.get("candidate_id") or ""),
                             commit=commit) if commit else {}
    gated = any(e.get("event") == "gate" for e in audit)
    branch = str(record.get("branch") or "")
    builds = [e for e in audit if e.get("event") == "build" and e.get("branch") == branch]
    changed = list(files) if files is not None else (
        [str(f) for f in builds[-1].get("files") or []] if builds else [])
    rows_in = [c for c in record.get("criteria") or [] if isinstance(c, Mapping)]
    # Criteria a test of the change links to, read from the candidate (only with where).
    linked = (cc.linkable(Path(run_dir), [c for c in rows_in
                                          if not cc.claims_for_row(c, record)], where=where)
              if where is not None and gated and any(cp.is_test_file(f) for f in changed)
              else {})
    rows = [criterion(c, record, targeted=targeted.get(str(c.get("id"))), gated=gated,
                      later=str(c.get("id")) in later, linked=linked.get(str(c.get("id")), ()),
                      unreached=str(c.get("id")) in unreached)
            for c in rows_in]
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in cp.STATES}
    incomplete = [str(x) for x in record.get("incomplete") or []]
    return {"candidate": {"candidate_id": str(record.get("candidate_id") or ""),
                          "branch": str(record.get("branch") or ""), "round": record.get("round"),
                          "commit": commit},
            "criteria": rows, "counts": {**counts, "total": len(rows)},
            "needs_acknowledgment": incomplete,
            "acceptance": acceptance(rows, incomplete, busy=_busy(Path(run_dir)),
                                     milestone=str((j or {}).get("milestone") or "")),
            "documentation": documentation(audit, candidate_id=str(record.get("candidate_id") or ""),
                                           round_no=record.get("round")),
            "scope": scope(audit, record, files=files)}
