# harness/ui/completeness_view.py
# Purpose: Builds the run page's completeness report and applies it to a run's label and next step.
# Used by: harness.ui.server, harness.ui.run_graph, harness.record.truthful, harness.ui.evidence_view
#   (_judgement).
#
# The run page's completeness report, from the run's completeness record
# (harness.decide.completeness): "3 of 4 acceptance criteria covered", each criterion
# with what covers it (passing tests, checks, the run's records, a reviewer's account)
# in plain words, and those not covered marked so. A run that ended with every check
# passed but a criterion not covered is not labelled "Ready for review" or "Change
# ready": its label says how many criteria are not shown met, its next step names them
# and leaves the decision to the person. A required acceptance check that did not pass
# on the change (a failing or unverified criterion, or a failing acceptance test that
# names none) makes the label "Not ready", also for a record that ended waiting for
# approval with it. Read only.

from __future__ import annotations

import re
from pathlib import Path

from harness.decide.completeness import EXECUTION_RULE, LINK_RULE, needs_words
from harness.record.jsonl import read_jsonl
from harness.record.statuses import PUBLISHABLE

# The decision left to the person when approval is offered.
DECIDE = "Approve it as incomplete, or change the task and run it again."
NO_DESTINATION_DECIDE = ("Approve it as incomplete (nothing is published), or request "
                         "changes.")
REQUIRED_PASSED = "Every required check passed"
# What a person can do with a change a required acceptance check refused.
NOT_READY_DECIDE = ("Correct the change or the task and run it again; an acceptance test that "
                    "asks for more than its criterion is the test engineer's to correct, never "
                    "a reason to weaken the criterion.")

_ROLE = {"security_reviewer": "The security reviewer", "architecture_reviewer":
         "The architecture reviewer"}
# Where a test came from, as the run's records hold it (``origins_of``): a
# required acceptance test is the test engineer's (``acceptance_tests``), one
# of the task's protected files, or a test the task's criteria name in the
# repository; any other is the builder's, written with the change.
_ORIGIN = {"test_engineer": "written by the test engineer before building",
           "protected": "one of the task's protected files, in the repository before building",
           "named": "named by the task, as it was in the repository before building",
           "candidate": "written by the builder with the change"}


# Returns {"test_engineer": files, "protected": files}: the test files the records say
# the test engineer wrote (accepted acceptance_tests and acceptance_tests_repaired
# records; rejected ones left out) and the plan tickets' protected files.
def origins_of(audit: list[dict]) -> dict[str, set[str]]:
    te: set[str] = set()
    protected: set[str] = set()
    for e in audit:
        ev = e.get("event")
        if ev in ("acceptance_tests", "acceptance_tests_repaired") and not e.get("rejected"):
            te |= {str(f) for f in e.get("files") or []}
        elif ev == "plan":
            for t in e.get("tickets") or []:
                if isinstance(t, dict):
                    protected |= {str(f) for f in t.get("protected_files") or []}
    return {"test_engineer": te, "protected": protected}


# Returns where test evidence e came from, in words (_ORIGIN); generic words for a test
# that is not an acceptance test or when origins is None.
def _origin(e: dict, origins: dict[str, set[str]] | None) -> str:
    rel = str(e.get("test") or "").split("::", 1)[0]
    if e.get("origin") != "acceptance":
        return _ORIGIN["candidate"] if e.get("origin") == "candidate" else "a test"
    if origins is None:
        return "an acceptance test"
    if rel in origins["test_engineer"]:
        return _ORIGIN["test_engineer"]
    return _ORIGIN["protected" if rel in origins["protected"] else "named"]
_RESULT = {"passed": "passed", "failed": "failed", "skipped": "was skipped",
           "not_run": "did not run"}


# Returns the evidence suffix for a test the test engineer corrected (when, and why it
# was sent to it); the result beside it is the corrected test's fresh run.
def _corrected(c: dict) -> str:
    where = ("at the final checks, then run again on this change" if c.get("at_gate")
             else f"before round {c.get('round')}")
    return (f"; corrected by the test engineer {where}; sent to it because it "
            f"{c.get('why') or 'was suspected'}")


# Returns one evidence entry of a criterion (a test, a check, an execution record or a
# review) as plain lines; [] for another kind.
def _evidence_lines(e: dict, origins: dict[str, set[str]] | None = None) -> list[str]:
    kind = e.get("kind")
    if kind == "test":
        how = (f"; shares {', '.join(str(t) for t in e.get('terms') or [])} with it"
               if e.get("link") == "terms" else "")
        fixed = _corrected(e["corrected"]) if isinstance(e.get("corrected"), dict) else ""
        if e.get("file"):
            # Its file has an acceptance test file's path: it ran beside it.
            fixed += (f"; it is in {e['file']}, which has the path of an acceptance test file, "
                      "so it ran beside that file under its own name")
        result = ("is suspected to be defective: no result" if e.get("result") == "suspect_test"
                  else _RESULT.get(e.get("result"), "did not run"))
        if e.get("not_counted"):
            fixed += f"; not counted: {e['not_counted']}"
        return [(f"Test {e.get('test')} {result} "
                 f"({_origin(e, origins)}{how}{fixed})")]
    if kind == "check":
        # The suite run's detail repeats its result before the link: said once, first.
        detail = re.sub(r"; (?:passed|failed) \(linked", " (linked", str(e.get("detail") or ""),
                        count=1)
        return [(f"{e.get('name') or 'A check'} {'passed' if e.get('result') == 'passed' else 'failed'}"
                 + (f": {detail}" if detail else "")
                 + (f" (not counted: {e['not_counted']})" if e.get("not_counted") else ""))]
    if kind == "execution":
        name = str(e.get("name") or "The run’s records")
        # The verb agrees with the record's name: "Haskap's protected-input check shows it",
        # "The run's records show it".
        one = " and " not in name and name.endswith((" check", " record"))
        said = {"passed": "shows it" if one else "show it",
                "failed": "shows it was not met" if one else "show it was not met"}.get(
            str(e.get("result")), "holds nothing for this change" if one else "hold nothing for this change")
        return ([f"{name} {said}"
                 + (f": {e['detail']}" if e.get("detail") else "")]
                + [f"Recorded: {f}" for f in e.get("facts") or []])
    if kind == "review":
        who = _ROLE.get(str(e.get("role")), "A reviewer")
        return [f"{who} says it verified this (its account, not a test)"]
    return []


# Said beside a failing test's recorded failure: Haskap shows it and does not
# judge it (no model reads it). A suspected test defect has its own marking
# (harness.specialists.test_defects) and is not listed here.
NOT_JUDGED = ("Haskap did not decide whether the test or the change is at fault: no model "
              "was asked to judge this failure. Read the failure beside the criterion to decide.")


# Returns the recorded failure (acceptance_tests_run.failures) of each failed test that
# is evidence for criterion c, parametrised cases included:
# [{"test", "kind", "cause", "excerpt"}].
def _failures_for(c: dict, failures: dict) -> list[dict]:
    out = []
    for e in c.get("evidence") or []:
        if not isinstance(e, dict) or e.get("kind") != "test" or e.get("result") != "failed":
            continue
        tid = str(e.get("test") or "")
        for key, f in failures.items():
            if isinstance(f, dict) and (key == tid or key.startswith(tid + "[")):
                out.append({"test": key, "kind": str(f.get("kind") or ""),
                            "cause": str(f.get("cause") or ""),
                            "excerpt": str(f.get("excerpt") or "")})
    return out


_VERIFY_WORDS = {"tests": "tests of its behaviour",
                 "measure": "the evaluator's measurement",
                 "cad_check": "Haskap's CAD check of the model's exported geometry",
                 "records:cad_review": "the CAD Reviewer's 3D review (reviewer-judged)",
                 "records:protected": "Haskap's record that the protected inputs are unchanged",
                 "records:scope": "Haskap's record that the change touches only the named files",
                 "records:dependencies": "Haskap's record of the dependency changes",
                 "records:delegation": "the run's delegation records",
                 "records:review": "the reviews recorded for the candidate",
                 "records:replication": "the run's replication measurements",
                 "review_only": "a person's judgement only (never counted as met)"}
_STATUSES = ("covered", "failing", "unverified", "review_only", "uncovered", "not_yet_due",
             "not_applicable")
_LABEL = {"covered": "Covered", "failing": "Failing", "review_only":
          "A reviewer's account only: not shown met",
          "unverified": "No result: its acceptance test did not run to a result on this change",
          "uncovered": "Not covered",
          # Its stated condition does not hold on the change (harness.decide.criterion_checks).
          "not_applicable": "Not applicable: its condition does not hold on this change",
          # A milestone loop's criterion a later milestone builds (harness.ui.due_view):
          # neither met nor failed at this verification.
          "not_yet_due": "Not yet due: a later milestone or the final verification checks it",
          # One the run ended before reaching (harness.ui.due_view "reachable"): not shown met.
          "not_reached": "Not reached: the run ended before the milestone that checks it"}
# A required check did not pass on these: never ready.
BLOCKING = ("failing", "unverified")


# Converts one recorded criterion into the page's form.
# Inputs: failures is the latest acceptance_tests_run.failures; origins comes from origins_of;
#   record is the completeness record c is in (check_available needs its other criteria).
# Returns: {"id", "text", "status", "basis", "label", "kind", "evidence", "notes",
#   "failures", "evidence_state", "evidence_reason", "check_available"}: the evidence state
#   is completeness.evidence_state's (the run page's evidence report gives the same, with
#   the items: harness.ui.evidence_view). An unknown status reads as "uncovered", and a
#   "covered" status whose
#   basis is a review reads as "review_only" (never met). Notes say how the task states
#   it is verified, or how a process/protected criterion was classified. "failures" is
#   filled only for a failing criterion.
def _criterion(c: dict, failures: dict | None = None,
               origins: dict[str, set[str]] | None = None, record: dict | None = None) -> dict:
    status = c.get("status") if c.get("status") in _STATUSES else "uncovered"
    if status == "covered" and c.get("basis") == "review":
        # A record that counts a reviewer's account as covered is read as
        # what it is: a reviewer's account only, never met.
        status = "review_only"
    label = _LABEL[status]
    if status == "review_only" and c.get("basis") == "person":
        label = "Judged by you on Approve"
    if status == "covered" and c.get("basis") == "execution":
        label = "Shown by the run's records"
    notes = [str(n) for n in c.get("notes") or []]
    if c.get("verify_source") == "task" and c.get("verify_by"):
        # What the task states shows it met (harness.decide.criteria_plan).
        parts = [x.strip() for x in str(c["verify_by"]).split("+") if x.strip()]
        notes.insert(0, "The task states what shows it met"
                     + (", every part required: " if len(parts) > 1 else ": ")
                     + " and ".join(_VERIFY_WORDS.get(x, x) for x in parts))
    elif c.get("kind") in ("process", "protected"):
        # How it was classified, by the fixed rule, said beside it.
        process = set(c.get("aspects") or ()) - {"protected", "scope"}
        why = [*([", ".join(c.get("aspects") or [])] if c["kind"] == "process" else []),
               *([f"it says \u201c{c.get('classified_by')}\u201d"] if c.get("classified_by")
                 else [])]
        notes.insert(0, ("About how the work was done" if c["kind"] == "process" and process
                         else "About what the change may touch" if c["kind"] == "process"
                         else "A protected input kept unchanged")
                     + (f" ({'; '.join(why)})" if why else "")
                     + ": shown only by the run's records, never by a test")
    from harness.decide import criterion_checks
    from harness.decide.completeness import criterion_text, evidence_state

    state, reason = evidence_state(status, str(c.get("basis") or ""),
                                   [e for e in c.get("evidence") or [] if isinstance(e, dict)])
    return {"id": str(c.get("id") or ""), "text": criterion_text(c.get("text") or ""),
            "evidence_state": state, "evidence_reason": reason,
            "check_available": bool(record is not None and criterion_checks.claims_for_row(c, record))
            and state not in ("verified_by_check", "not_applicable"),
            "status": status,
            "basis": str(c.get("basis") or ""), "label": label,
            "kind": str(c.get("kind") or "behaviour"),
            "evidence": [x for e in c.get("evidence") or [] if isinstance(e, dict)
                         for x in _evidence_lines(e, origins) if x],
            "notes": notes,
            "failures": _failures_for(c, failures or {}) if status == "failing" else []}


# Returns why one page criterion is not shown met, in a few words.
def _not_met(c: dict) -> str:
    if c["status"] == "failing":
        n = len({f["test"] for f in c["failures"]})
        if not n:
            return "a check naming it failed"
        return f"{'an acceptance test' if n == 1 else f'{n} acceptance tests'} failed"
    if c["status"] == "unverified":
        return "its acceptance test has no result on this change"
    if c["status"] == "not_reached":
        return "not reached: the run ended before the milestone that checks it"
    if c["status"] == "review_only" and c.get("basis") == "person":
        return "you judge it on Approve"
    if c["status"] == "review_only":
        return "only a reviewer's account supports it"
    if c["status"] == "not_yet_due":
        return "not yet due"
    return "no passing test, check or execution record names it"


# Why a criterion of a later milestone is unverified when the run ended before that milestone.
NOT_REACHED = "Not reached: the run ended before the milestone that checks it"


# Returns the due_view judgement of the milestone verification that completeness record
# e was, or None for any other run or when it cannot be read (errors are swallowed).
def _judgement(run_dir: Path, audit: list[dict], e: dict) -> dict | None:
    from harness.ui import due_view

    try:
        idx = next(i for i, r in enumerate(audit) if r is e)
        return next((j for j in due_view.judgements(Path(run_dir)) if j["index"] == idx), None)
    except Exception:  # noqa: BLE001 - the record as it stands, never a failed page
        return None


# Applies a milestone verification j to the page criteria.
# Returns: {test: why} of its not-yet-due tests; {} without j or when its source is unknown.
# Side effects: Changes criteria in place: a criterion j did not count (and not covered)
#   becomes "not_yet_due" with its failures cleared, or, when the run can no longer reach that
#   milestone (j "reachable" False, harness.ui.due_view), "not_reached" (evidence state
#   unverified: not shown met, never failed; approval accepts it as not independently verified); with an unknown source, each failing or
#   unverified criterion gets a note that it is counted as due.
def _not_yet_due(criteria: list[dict], j: dict | None) -> dict[str, str]:
    from harness.ui import due_view

    if not j:
        return {}
    if j.get("source") == "unknown":
        for c in criteria:
            if c["status"] in BLOCKING:
                c["notes"].append(due_view.SOURCE_WORDS["unknown"].capitalize()
                                  + ": it is counted as due.")
        return {}
    for c in criteria:
        if c["id"] in set(j.get("criteria_not_due") or ()) and c["status"] != "covered" \
                and j.get("reachable") is False:
            # The run ended for good before the milestone that checks it: not reached.
            c["status"], c["label"], c["failures"] = "not_reached", _LABEL["not_reached"], []
            c["evidence_state"], c["evidence_reason"] = "unverified", NOT_REACHED
            c["evidence"] = [ln + " (not reached)" if ln.startswith("Test ") and " failed (" in ln
                             else ln for ln in c["evidence"]]
            c["notes"].append(NOT_REACHED + ".")
        elif c["id"] in set(j.get("criteria_not_due") or ()) and c["status"] != "covered":
            c["status"], c["label"], c["failures"] = "not_yet_due", _LABEL["not_yet_due"], []
            c["evidence_state"], c["evidence_reason"], c["check_available"] = (
                "unverified", "Not yet due: a later milestone or the final verification checks it",
                False)
            c["evidence"] = [ln + " (not yet due)" if ln.startswith("Test ") and " failed (" in ln
                             else ln for ln in c["evidence"]]
            c["notes"].append("Not yet due " + (f"at {j['milestone']}, " if j.get("milestone") else "")
                              + due_view.SOURCE_WORDS.get(j.get("source", ""), "") + ".")
    return due_view.deferred(j)


# Returns criterion c with the detail of its review execution evidence recounted from
# the verdicts (execution_evidence.review_row), so a record that counted one consensus
# as "1 of 1 review(s)" where two reviewers passed says the right count; the recorded
# result stands. Any other criterion is returned unchanged.
def _reviews_counted(audit: list[dict], rec: dict, c: dict) -> dict:
    from types import SimpleNamespace

    from harness.decide import execution_evidence as xe

    ev = c.get("evidence") or []
    if not any(isinstance(x, dict) and x.get("kind") == "execution"
               and x.get("name") == xe.REVIEW_NAME for x in ev):
        return c
    out = []
    for x in ev:
        if isinstance(x, dict) and x.get("kind") == "execution" and x.get("name") == xe.REVIEW_NAME:
            row = xe.review_row(audit, ticket_id=str(rec.get("ticket_id") or ""),
                                build=SimpleNamespace(candidate_id=rec.get("candidate_id") or ""),
                                round_no=int(rec.get("round") or 0),
                                each=len(x.get("facts") or []) > 1)
            x = {**x, "detail": row["detail"]}
        out.append(x)
    return {**c, "evidence": out}


# Builds the completeness report for the candidate the run's last gate judged: the last
# completeness record of the last gate's branch and round, or the last one without a gate.
# Returns: None when audit.jsonl cannot be read or holds no such record; else a dict with
#   the counts ("covered", "total", "complete"), "criteria" (each with its acceptance "class"
#   and "class_label"), the not-yet-due criteria and
#   tests and milestone/due_source of a milestone verification, "blocking",
#   "unnamed_failures" (failing tests no criterion names, including due failures only
#   the acceptance run records), "incomplete", "collisions", and the page's "headline",
#   "why", "summary", "sentence", "not_judged", "rule" and source fields.
def of(run_dir: Path) -> dict | None:
    try:
        audit = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError):
        return None
    gates = [e for e in audit if e.get("event") == "gate"]
    found = [e for e in audit if e.get("event") == "completeness"
             and (not gates or (e.get("branch") == gates[-1].get("branch")
                                and e.get("round") == gates[-1].get("round")))]
    if not found:
        return None
    # With the targeted checks recorded since for the same commit
    # (harness.decide.criterion_checks.overlay): what approval reads too.
    from harness.decide import criterion_checks
    from harness.record.taken_up_candidate import judged

    e = dict(criterion_checks.overlay(Path(run_dir), found[-1],
                                      commit=str(judged(audit).get("commit") or "")))
    recorded = found[-1]
    runs = [r for r in audit if r.get("event") == "acceptance_tests_run"
            and r.get("candidate_id") == e.get("candidate_id") and r.get("round") == e.get("round")]
    failures = (runs[-1].get("failures") or {}) if runs else {}
    origins = origins_of(audit)
    criteria = [_criterion(_reviews_counted(audit, e, c), failures, origins, e)
                for c in e.get("criteria") or [] if isinstance(c, dict)]
    # The record as written: the milestone judgement finds it by identity.
    j = _judgement(run_dir, audit, recorded)
    later = _not_yet_due(criteria, j)
    # Each criterion's acceptance class, the one Review and Approve both show
    # (harness.decide.completeness.acceptance_class of its evidence state).
    from harness.decide.completeness import ACCEPTANCE_LABELS, acceptance_class

    for c in criteria:
        c["class"] = acceptance_class(c["evidence_state"])
        c["class_label"] = ACCEPTANCE_LABELS[c["class"]]
    covered = sum(1 for c in criteria if c["status"] == "covered")
    missing = [c for c in criteria if c["status"] not in ("covered", "not_yet_due", "not_applicable")]
    waiting = [c for c in criteria if c["status"] == "not_yet_due"]
    blocking = [c for c in missing if c["status"] in BLOCKING]
    acc = e.get("acceptance") if isinstance(e.get("acceptance"), dict) else {}
    loose = [*(acc.get("failed") or []), *(acc.get("unknown") or [])]
    named = {f["test"].split("[", 1)[0] for c in criteria for f in c["failures"]}
    # A failed test listed only as uncounted evidence of a met criterion still
    # fails the required check (harness.decide.acceptance_gate.problems): it is
    # loose here too, so the page says what the gate and the loop counted.
    loose = [t for t in loose if t.split("[", 1)[0] not in named
             and not any(t in line for c in criteria if c["status"] != "covered"
                         for line in c["evidence"])]
    loose_later = [t for t in loose if t in later or t.split("[", 1)[0] in later]
    loose = [t for t in loose if t not in loose_later]
    # A due failure only the acceptance test run records (harness.ui.due_view):
    # the same account the other views give, so it blocks here too.
    loose += [t for t in (j or {}).get("due_failed") or () if t not in loose
              and t not in named and not any(t in line for c in criteria for line in c["evidence"])]
    summary = f"{covered} of {len(criteria)} acceptance criteria covered"
    if waiting:
        summary += f"; {len(waiting)} not yet due" + (f" at {j['milestone']}" if j and j.get("milestone") else "")
    if missing:
        n = len(missing)
        sentence = (f"{n} acceptance criteri{'on is' if n == 1 else 'a are'} not shown met by a "
                    "passing test, check or the run's records. " + DECIDE)
    elif waiting:
        sentence = ("Every acceptance criterion due at this milestone is covered. "
                    f"{len(waiting)} {'is' if len(waiting) == 1 else 'are'} not yet due: "
                    "a later milestone or the final verification checks "
                    f"{'it' if len(waiting) == 1 else 'them'}, and "
                    f"{'it is' if len(waiting) == 1 else 'they are'} not counted as met.")
    else:
        sentence = "Every acceptance criterion is covered."
    headline, why = "", ""
    if blocking or loose:
        # A required check did not pass on this change: not ready, whatever its
        # status says (a record can end awaiting approval with one).
        n = len(blocking) + len(loose)
        headline = (f"Not ready: {n} required acceptance check{'' if n == 1 else 's'} did not "
                    "pass")
        why = ("A required acceptance check did not pass on this change: "
               + "; ".join([*(f"{c['id']} ({_not_met(c)})" for c in blocking),
                            *(f"{t} failed or has no result" for t in loose)]) + ".")
        rest = [c for c in missing if c["status"] not in BLOCKING]
        if rest:
            why += " Also not shown met: " + "; ".join(f"{c['id']} ({_not_met(c)})" for c in rest) + "."
        why += (" Haskap did not decide whether a failing test or the change is at fault "
                "(no model judged it); each failure is shown under its criterion below.")
    elif missing:
        # The words the Approve tab says for what approval accepts (completeness.needs_words):
        # the record's incomplete criteria after the overlay, none of them failed here.
        needs = [str(x) for x in e.get("incomplete") or []]
        headline = f"Ready for your review: {needs_words(needs or [c['id'] for c in missing])['headline']}"
        why = (f"{REQUIRED_PASSED}, but not every acceptance criterion is shown met. "
               + "Not shown met: " + "; ".join(f"{c['id']} ({_not_met(c)})" for c in missing) + ".")
    return {"covered": covered, "total": len(criteria), "complete": not missing and not waiting,
            # A milestone loop's verification (harness.ui.due_view): what was not yet
            # due there, and where that is read from (recorded or unknown).
            "not_yet_due": [c["id"] for c in waiting], "not_yet_due_tests": loose_later,
            "milestone": (j or {}).get("milestone", ""), "due_source": (j or {}).get("source", ""),
            "headline": headline, "why": why, "not_judged": NOT_JUDGED,
            "incomplete": [c["id"] for c in missing], "criteria": criteria,
            "blocking": [c["id"] for c in blocking], "unnamed_failures": loose,
            "collisions": [{"path": str(x.get("path") or ""), "own_as": str(x.get("own_as") or "")}
                           for x in e.get("collisions") or [] if isinstance(x, dict)],
            "summary": summary, "sentence": sentence,
            "from_definition": e.get("criteria_source") == "definition_of_done",
            "tests_ran": bool(e.get("tests_ran")), "note": str(e.get("note") or ""),
            "rule": LINK_RULE + " " + EXECUTION_RULE}


# Adds the completeness report to a run's view (live view or list row) and adjusts its words.
# Returns: the same view, changed in place.
# Side effects: Sets view["completeness"]. When a required acceptance check did not pass
#   and the status is not publishable, the phase's next step says the change is not
#   ready and the report's sentence offers no approval. When a publishable run has
#   criteria not covered, the eligibility label and next step, the summary head and the
#   approve phase's label say so instead of "Ready for review" or "Change ready".
def apply(view: dict, run_dir: Path) -> dict:
    report = of(run_dir)
    view["completeness"] = report
    status = (view.get("outcome") or {}).get("status") or view.get("status") or (
        view.get("decision") or {}).get("status") or ""
    if report and (report.get("blocking") or report.get("unnamed_failures")) \
            and status not in PUBLISHABLE:
        # Ended not ready on a required acceptance check (harness.decide.
        # acceptance_gate): the next step names it, and the change can still be read.
        ph = view.get("phase")
        if isinstance(ph, dict):
            ph["next"] = (f"{report['why']} The change is not ready; it stays on its branch for "
                          f"you to read. {NOT_READY_DECIDE}")
        # Nothing is offered for approval: the box's sentence says what can be done.
        view["completeness"] = {**report, "sentence": NOT_READY_DECIDE.join(
            report["sentence"].split(DECIDE))}
        return view
    if not report or report["complete"] or status not in PUBLISHABLE:
        return view
    # Whether or not there is somewhere to publish, the change is not "ready"
    # by Haskap's own measure: the label says so, with the required checks'
    # result, and names the criteria. Integrity failures keep their own words.
    el = view.get("eligibility")
    state = el.get("state") if isinstance(el, dict) else None
    code = ((el or {}).get("facts") or {}).get("code") if state else None
    if code and code != "passed" and report["why"].startswith(REQUIRED_PASSED):
        # The gate accepted it, yet the code's own results are not all
        # recorded as passed (harness.ui.reader.code_clause): say that instead.
        report = {**report, "why": str(code) + report["why"][len(REQUIRED_PASSED):]}
    sm = view.get("summary")
    if (state in ("eligible", "no_destination") and isinstance(sm, dict)
            and sm.get("head") == str(el.get("label") or "").rstrip(".")):
        # The summary's first clause is where the run stands, as the header says it.
        sm["head"] = report["headline"]
    if state == "eligible":
        el["label"] = report["headline"]
        el["next"] = f"{report['why']} {DECIDE}"
    elif state == "no_destination":
        el["label"] = report["headline"]
        el["next"] = f"{report['why']} {el.get('next') or ''}".strip()
        # Approved without a destination publishes nothing: the box's own sentence
        # says so.
        view["completeness"] = report = {**report, "sentence": NO_DESTINATION_DECIDE.join(
            report["sentence"].split(DECIDE))}
    ph = view.get("phase")
    if isinstance(ph, dict) and (ph.get("action") == "approve"
                                 or (state == "no_destination" and ph.get("label"))):
        ph["label"] = report["headline"]
        ph["next"] = el["next"] if state in ("eligible", "no_destination") else report["sentence"]
    return view
