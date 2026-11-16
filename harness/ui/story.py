# harness/ui/story.py
# Purpose: Shapes a run's records into the run page's candidates, milestones and timeline.
# Used by: harness.ui.execution, harness.ui.process_graph, harness.ui.reader,
#   harness.ui.run_graph, harness.ui.server.
#
# A run as a person follows it: candidates to review, milestones, a timeline. The reader
# already has every fact (reader.live_view); this module shapes them for the three
# places the run page shows them, each fact in one place. Candidates: every change of
# every round with its own tests, regression check, reviews and what became of it.
# Milestones: the run's major steps in plain states. Timeline: one entry per operation
# that happened (an agent's work, a check, a decision, a stop); low-level events fold
# into the operation they belong to, and protocol calls (PROTOCOL_TOOLS) are not counted
# as tool use. Every entry keeps the identities of the records it came from (role,
# builder id, candidate id); the page turns them into names. build() returns these
# together with the rounds, the outcome summary, the repair baselines and the candidate
# in focus. Read only.

from __future__ import annotations

import contextlib
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from harness.record import events
from harness.ui import check_words, pause_words

# States a milestone or a check is in.
NOT_STARTED, RUNNING, PASSED, FAILED = "not_started", "running", "passed", "failed"
SKIPPED, INTERRUPTED, NOT_APPLICABLE = "skipped", "interrupted", "not_applicable"
WAITING, DONE = "waiting", "done"

# What each state is called and its tone, served to the page in /api/meta
# (``step_states``) so the page holds no copy of it.
STATE_TABLE = {
    NOT_STARTED: {"label": "Not started", "tone": ""},
    RUNNING: {"label": "Running", "tone": "run"},
    PASSED: {"label": "Passed", "tone": "ok"},
    FAILED: {"label": "Failed", "tone": "err"},
    SKIPPED: {"label": "Skipped", "tone": ""},
    INTERRUPTED: {"label": "Interrupted", "tone": "warn"},
    NOT_APPLICABLE: {"label": "Not applicable", "tone": ""},
    WAITING: {"label": "Waiting for you", "tone": "warn"},
    DONE: {"label": "Completed", "tone": ""},
    # A finished check or specialist whose result is not a pass (harness.ui.execution).
    "warning": {"label": "Finished: not a pass", "tone": "warn"},
}

# Tool calls that are the agent protocol, not work on the repository.
PROTOCOL_TOOLS = frozenset({"finish", "think", "message", "FinishTool", "ThinkTool"})


# Why the regression check (revert-and-rerun) did not apply to a change, by the
# reason Haskap recorded (``efficacy_exempted``): what it was, then why, in the
# words every place that says it uses. Never a failure.
EXEMPTION = {
    "loop_measured": ("not run per increment", "the loop measures the change itself"),
    "no_suite_at_base": ("not applicable", "the base commit has no test suite to compare against"),
    "already_failing": ("exempted", "the bug is already covered by tests that were failing before"),
    "approved_removal": ("not applicable", "the change removes what you approved removing"),
    "report_loop": ("not applicable",
                    ("this is a report loop's research code: its measurements and their replication "
                     "decide, not a test suite")),
}


# Returns {"reason", "head", "why"} for one recorded regression-check exemption (with up
# to four already-failing tests named for "already_failing").
def exemption_words(reason: str, already_failing: Sequence[str] = ()) -> dict:
    head, why = EXEMPTION.get(reason, ("not applicable", "Haskap recorded an exemption"))
    if reason == "already_failing" and already_failing:
        why += " (" + ", ".join(list(already_failing)[:4]) + ")"
    return {"reason": reason, "head": head, "why": why}


# Returns the changes whose regression check Haskap exempted, by (round, candidate id),
# matched by branch to the build that made each (a loop records its iteration as the
# round); each value is exemption_words plus "tests_not_required".
def exemptions(audit: Sequence[events.AuditEvent]) -> dict[tuple, dict]:
    by_branch = {e.branch: (int(e.round or 0), e.candidate_id) for e in audit
                 if isinstance(e, events.Build) and e.branch}
    out: dict[tuple, dict] = {}
    for e in audit:
        if isinstance(e, events.EfficacyExempted):
            key = by_branch.get(e.branch) or (int(e.round or 0), "")
            out[key] = {**exemption_words(e.reason, e.already_failing),
                        "tests_not_required": bool(e.tests_not_required)}
    return out


# Collects every check by (check, round, candidate, reviewer role): start, end, outcome,
# detail, duration, Python environment and provenance; a retry replaces the earlier attempt
# here (the audit keeps both).
# Returns: the dict of check records. The recorded outcome is replaced, and kept as
#   "recorded_outcome", where the record says it decided nothing: an exempted regression
#   check ends "exempted", a suite that collected nothing where no tests were required
#   ends "not_required", a check of a build a pause cut short ends "not_reached". With
#   run_dir, due_view.mark_checks marks a milestone loop's not-yet-due tests (an error
#   there leaves the checks as recorded). "earlier_package_set" marks results recorded
#   on a package set a run_python_superseded record names.
def _checks(audit: Sequence[events.AuditEvent], run_dir: Path | None = None) -> dict[tuple, dict]:
    out: dict[tuple, dict] = {}
    for e in audit:
        if not isinstance(e, events.CheckStarted | events.CheckEnded):
            continue
        key = (e.check, int(e.round or 0), e.candidate_id or "",
               e.reviewer_role.value if e.reviewer_role else "")
        rec = out.setdefault(key, {"check": e.check, "round": key[1], "candidate_id": key[2],
                                   "builder_id": e.builder_id or "", "role": key[3],
                                   "start": "", "end": "", "outcome": "", "detail": "",
                                   "duration_ms": None})
        # A check started again (a retry) begins a fresh record under its key.
        if isinstance(e, events.CheckStarted):
            out[key] = {**rec, "start": e.ts.isoformat(), "end": "", "outcome": "", "detail": "",
                        "duration_ms": None, "provenance": {}}
        else:
            out[key] = {**rec, "end": e.ts.isoformat(), "outcome": e.outcome, "detail": e.detail,
                        "duration_ms": e.duration_ms,
                        # The Python environment it ran on (harness.runtime.run_python):
                        # which, and its package set's digest; and whether that
                        # set changed while it ran.
                        "environment": {k: (e.environment or {}).get(k, "")
                                        for k in ("env", "packages")} if e.environment else {},
                        "environment_changed": bool(e.environment_after),
                        "earlier_package_set": bool(e.environment_after),
                        # What was executed and how it ended (harness.record
                        # .check_provenance), redacted again for the page; {} when
                        # not recorded (an older run).
                        "provenance": _shown_provenance(e.provenance)}
    # Recorded on a package set its environment no longer has: from an
    # earlier package set, said by `run_python_superseded`.
    for e in audit:
        if isinstance(e, events.RunPythonSuperseded):
            for x in e.evidence:
                key = (x.get("check"), int(x.get("round") or 0), x.get("candidate_id") or "",
                       x.get("reviewer_role") or "")
                if key in out and (out[key].get("environment") or {}).get("packages") \
                        == x.get("packages"):
                    out[key]["earlier_package_set"] = True
    exempt = exemptions(audit)
    for key, rec in out.items():
        x = exempt.get((key[1], key[2]))
        if key[0] == "efficacy" and rec["end"] and x and rec["outcome"] in ("unverified", "could_not_run"):
            # The check record's outcome as the page shows it; never a span's.
            rec |= {"outcome": "exempted", "recorded_outcome": rec["outcome"], "exemption": x}
        elif key[0] == "tests" and rec["end"] and x and x.get("tests_not_required") \
                and rec["outcome"] == "collected_nothing":
            # No tests, and the record says none were required of it: not a failure.
            rec |= {"outcome": "not_required", "recorded_outcome": rec["outcome"], "exemption": x}
    # The regression check of a build a pause cut short decides nothing: not
    # reached, with what was recorded kept (harness.ui.pause_words).
    cut = pause_words.paused_builds(audit)
    for key, rec in out.items():
        if rec["end"] and (key[1], key[2]) in cut and pause_words.undecided(key[0], rec["outcome"]):
            rec |= {"outcome": "not_reached", "recorded_outcome": rec["outcome"], "cut_by_pause": True}
    if run_dir is not None:
        from harness.ui import due_view

        with contextlib.suppress(Exception):     # the checks as recorded, never a failed page
            due_view.mark_checks(out, Path(run_dir))
    return out


# Returns a builder's stop reason as a person reads it: spending limits in words, a raw
# exception as plain_failure's sentence, a "<classify kind>: <text>" reason without its
# kind; anything else unchanged.
def plain_stop(reason: str) -> str:
    import re
    if reason.startswith("MaxBudgetReached"):
        # "... limit ($0.8333); accumulated cost $0.8653." The number ends
        # before the sentence's full stop.
        lim = re.search(r"limit \(\$(\d+(?:\.\d+)?)\)", reason)
        spent = re.search(r"cost \$(\d+(?:\.\d+)?)", reason)
        return ("it reached its spending limit"
                + (f" of {_usd(float(lim.group(1)))}" if lim else "")
                + (f" (it had spent {_usd(float(spent.group(1)))})" if spent else "")
                + " before it finished")
    stage = re.match(r"stage '(\w+)' exceeded its USD ceiling", reason)
    if stage:
        return f"the {stage.group(1)} stage's spending limit was reached"
    if reason.startswith("run exceeded its USD ceiling"):
        return "the run's spending limit was reached"
    if is_raw_failure(reason):
        return plain_failure(reason)["text"]
    # A failure recorded as "<its kind>: <what it was>" (harness.subscription.
    # classify): what it was, without the kind's identifier.
    from harness.subscription import classify

    kinds = (classify.EXHAUSTED, classify.LIMITED, classify.RATE_UNKNOWN, classify.AUTH,
             classify.UNSUPPORTED, classify.REFUSED, classify.OUTAGE, classify.AMBIGUOUS,
             classify.ROLE)
    head, sep, rest = reason.partition(": ")
    if sep and head in kinds and rest.strip():
        return rest.strip()
    return reason


_RAW_FAILURE = None
# What a provider's exception says, by the words it always uses, most specific
# first: (pattern, kind, words). The failure's own kind and provider code are
# used when the run recorded them (``plain_failure``'s ``cause``); this is for
# a record that carries only the exception's text.
_FAILURE_WORDS = (
    ((r"insufficient balance|no resource package|insufficient_quota|exceeded your current quota"
      r"|credit balance is too low|balance used up"), "balance", "balance used up"),
    (r"ContextWindowExceeded|context window|prompt is too long|maximum context length",
     "context", "the prompt was too large for the model's context window"),
    (r"AuthenticationError|invalid x-api-key|incorrect api key|\b401\b|unauthori[sz]ed",
     "auth", "key rejected"),
    (r"RateLimitError|rate limit|\b429\b", "rate", "rate limited"),
    (r"NotFoundError|model_not_found|model not found|does not exist|\b404\b",
     "unavailable", "model not available on this connection"),
    ((r"ServiceUnavailable|InternalServerError|APIConnectionError|Timeout|overloaded|bad gateway"
      r"|\b50[0234]\b|\b529\b"), "outage", "the provider's service failed or did not answer"),
    (r"BadRequestError|PermissionDenied|\b400\b|\b403\b", "refused", "the provider refused the request"),
)


# Tells whether text is an exception as Python prints it (a class chain such as
# "ConversationRunError: ... litellm.RateLimitError: ...") rather than a sentence.
# Side effects: Compiles and caches the pattern in the module global _RAW_FAILURE on first use.
def is_raw_failure(text: str) -> bool:
    import re

    global _RAW_FAILURE
    if _RAW_FAILURE is None:
        _RAW_FAILURE = re.compile(r"^\s*[\w.]*(?:Error|Exception)\b|litellm\.|Traceback \(most recent")
    return bool(text) and bool(_RAW_FAILURE.search(text))


UNEXPECTED = "something failed unexpectedly; Troubleshooting has the details"


# Returns text for a line on the page: a raw exception becomes plain_failure's sentence
# (UNEXPECTED by default); anything else is cut to limit characters.
def calm(text: str, limit: int = 300) -> str:
    text = str(text or "")
    return plain_failure(text, default=UNEXPECTED)["text"] if is_raw_failure(text) else text[:limit]


# Words a failed call as a short sentence for the run page.
# Inputs: cause is the failure the run's chain recorded for this call (kind, provider
#   code, route); without it, the text is matched against _FAILURE_WORDS, and on a Z.ai
#   route a documented Z.ai business code in the text is classified as the cause. model
#   gives the route when cause names none.
# Returns: {"text", "kind", "words", "connection"}. Exception class names and messages
#   never reach the text; the technical text stays in the records.
def plain_failure(raw: str, *, cause: dict | None = None, model: str = "",
                  default: str = "the model call failed") -> dict:
    import re

    from harness import providers
    from harness.subscription import continuation
    from harness.ui import run_troubleshooting as ts

    route = str((cause or {}).get("route") or "")
    if not route:
        a = providers.adapter_of(model) if model else None
        route = a.id if a is not None else ""
    conn = ts.connection_of(route) if route else ""
    if not cause and route in ("glm", "glm-coding"):
        # Z.ai's own business code, when the text carries one: its documented
        # meaning on this route, not the words around it.
        from harness.providers import zai

        if zai.error_of(raw or "")[0] in zai.CODES:
            f = zai.classify(zai.status_of(raw or ""), raw, route=route)
            cause = {"kind": f.kind, "code": f.code, "label": f.label}
    if cause:
        a = providers.adapter(route)
        kind, words = continuation.what_stopped(
            cause, bool(a is not None and a.route == providers.SUBSCRIPTION))
    else:
        kind, words = "failed", default
        for pattern, k, w in _FAILURE_WORDS:
            if re.search(pattern, raw or "", re.IGNORECASE):
                kind, words = k, w
                break
    text = f"{conn}: {words}." if conn else words[:1].upper() + words[1:] + "."
    return {"text": text, "kind": kind, "words": words, "connection": conn}


# Returns a dollar amount with 2 decimals, or 4 below one cent.
def _usd(x: float) -> str:
    return f"${x:.2f}" if x >= 0.01 or x == 0 else f"${x:.4f}"


# Returns: The reason the gate's tests check passed as not applicable (its detail after
#   "tests: not applicable — "), "" when it did not say so.
def _tests_not_applicable(findings) -> str:
    for f in findings or ():
        d = str(f.get("detail") or "") if isinstance(f, dict) else ""
        if d.startswith("tests: not applicable") and f.get("passed") \
                and f.get("check") == "required_check:tests":
            return d.removeprefix("tests: not applicable").lstrip(" \u2014-:") or "not applicable"
    return ""


# Returns a candidate's (state, reasons): as the pipeline recorded it in
# candidate_statuses (recorded), or for a record without that event, by the same rules
# over build b and candidate c. stopped is the builder's stop reason; the flags say
# which failed checks do not count (an exempted regression check, waived tests).
def _standing(recorded: dict | None, b, c, stopped: str, *, exempted: bool = False,
              no_tests: bool = False, tests_waived: bool = False) -> tuple[str, list[str]]:
    if recorded is not None:
        return recorded["state"], [
            "incomplete: " + plain_stop(r.split("(", 1)[1].rstrip(")")) if r.startswith(
                "incomplete: the builder stopped before finishing (") else r
            for r in recorded["reasons"]]
    failed, reasons = False, []
    if c.tests_passed is False and not tests_waived:
        failed = True
        # A suite that collected nothing did not fail: it found nothing to run.
        reasons.append("tests: " + (", ".join(b.failing_tests) if b and b.failing_tests
                                    else NO_TESTS if no_tests else "the suite failed"))
    if c.efficacy_outcome in ("unverified", "could_not_run") and not exempted:
        failed = True
        reasons.append("regression check: " + (c.efficacy_detail or c.efficacy_outcome))
    if c.approved is False:
        reasons.append("review: a reviewer blocked it")
    if stopped:
        reasons.append("incomplete: " + plain_stop(stopped))
    state = ("failed_check" if failed else "blocked" if c.approved is False
             else "incomplete" if stopped else "eligible" if c.approved else "")
    return state, reasons


# Returns execution.loop_verdict(audit, b): the loop's own verdict on build b, or None.
def _loop_verdict(audit: list, b) -> tuple[str, str] | None:
    from harness.ui.execution import loop_verdict

    return loop_verdict(audit, b)


# Returns {(round, candidate id): words} for a milestone loop's candidates whose
# verifications were all milestone ones: the loop reviews only at its final
# verification, so their reviews are not missing; the words say where they are and
# whether this run reached it. {} without run_dir or when the judgements cannot be read.
def _reviews_at(run_dir: Path | None) -> dict[tuple[int, str], str]:
    if run_dir is None:
        return {}
    from harness.ui import due_view

    try:
        js = due_view.judgements(Path(run_dir))
    except Exception:  # noqa: BLE001 - unreadable records: nothing is excused
        return {}
    reached = any(j.get("final") is True for j in js)
    by: dict[tuple[int, str], list] = {}
    for j in js:
        by.setdefault((int(j["round"]), str(j["candidate_id"])), []).append(j)
    words = ("Reviewed at the final verification, not at each milestone" if reached else
             "Reviews are at the final verification, which this run has not reached")
    return {k: f"{words} (verified here as milestone {v[-1]['milestone']})"
            if v[-1].get("milestone") else words
            for k, v in by.items() if all(j.get("final") is False for j in v)}


# Returns: a check's provenance record as the page shows it: its command, argv and evidence
#   path redacted again (harness.record.check_provenance.redact), the rest as recorded; {}
#   for none.
def _shown_provenance(p: dict | None) -> dict:
    from harness.record import check_provenance

    if not p:
        return {}
    out = dict(p)
    out["command"] = check_provenance.redact(str(p.get("command") or ""))
    out["argv"] = [check_provenance.redact(str(a)) for a in p.get("argv") or []]
    return out


# Builds every candidate of every round, each with only its own evidence, as the dicts
# the run page reads (lv.candidates; "key" is "r<round>:<candidate id>").
# Inputs: checks is _checks's result; outputs maps (role, builder id, round) to each
#   agent's answer; execution (harness.ui.execution) says how each stands once the run
#   is over (one still being checked when it stopped was interrupted; a loop's build
#   carries the loop's verdict). With run_dir, reviews of the wrong tree are marked
#   invalid and a candidate built by an earlier run gets that run's builder answer.
# Returns: the list of candidate dicts (state, reasons, tests, regression, reviews,
#   gate, dependency, reproduction, ...).
def candidates(view, audit: Sequence[events.AuditEvent], checks: dict, outputs: dict,
               agents: dict | None = None, execution: dict | None = None,
               run_dir: Path | None = None) -> list[dict]:
    from harness.ui import dependency_view as _dependency_view
    from harness.ui import taken_up_said
    from harness.ui.execution import reproduction_said

    reviews_at = _reviews_at(run_dir)
    # Reviews of another tree than their candidate's commit: invalid
    # (harness.review.tree_binding), shown as such.
    wrong_tree: set = set()
    if run_dir is not None:
        try:
            from harness.review import tree_binding

            wrong_tree = tree_binding.invalid_verdicts(run_dir)
        except Exception:  # noqa: BLE001 - the page without it, never a failed page
            wrong_tree = set()

    told = {c["key"]: c for r in (execution or {}).get("rounds") or [] for c in r["candidates"]}
    over = bool(execution) and not (execution.get("run") or {}).get("live", True)
    builds = {(e.round, e.candidate_id): e for e in audit if isinstance(e, events.Build)}
    recorded = {(e.round, s["candidate_id"]): s for e in audit
                if isinstance(e, events.CandidateStatuses) for s in e.statuses}
    stops = {(a["round"], a["builder_id"]): a.get("stop_reason") or a.get("error") or "the agent stopped"
             for a in (agents or {}).values()
             if a["role"] == "builder" and str(a["status"]) in ("errored", "stuck")}
    stops.update({(e.round, e.builder_id): e.incomplete for e in audit
                  if isinstance(e, events.Build) and e.incomplete})
    reruns = {(e.round, e.candidate_id, e.role.value): e for e in audit
              if isinstance(e, events.EvidenceRerun)}
    audit_list = list(audit)
    looped = any(isinstance(e, events.LoopStarted | events.LoopDecision) for e in audit_list)
    out = []
    for r in view.rounds:
        decided = bool(r.synthesis_action)
        for c in r.candidates:
            b = builds.get((r.number, c.candidate_id))
            tests = checks.get(("tests", r.number, c.candidate_id, ""), {})
            eff = checks.get(("efficacy", r.number, c.candidate_id, ""), {})
            gated = bool(r.gate_branch and r.gate_branch == c.branch and r.gate_passed is not None)
            # In a loop the gate runs on every candidate its verdict judges:
            # one the loop refused is not the run's (the execution model's word).
            if str((told.get(f"r{r.number}:{c.candidate_id}") or {}).get("state") or "") in (
                    "loop_not_verified", "loop_not_selected"):
                gated = False
            # The change the final checks judged is the one taken forward,
            # and the only one approval can be about.
            standing, reasons = _standing(recorded.get((r.number, c.candidate_id)), b, c,
                                          stops.get((r.number, c.builder_id), ""),
                                          exempted=eff.get("outcome") == "exempted",
                                          no_tests=tests.get("outcome") == "collected_nothing",
                                          # Not required, or (a milestone loop) failing only in
                                          # tests not yet due (harness.ui.due_view): not a failure.
                                          tests_waived=tests.get("outcome") in ("not_required",
                                                                                "not_yet_due"))
            if b is not None and b.stopped_by:
                # Saved through a budget stop: checked, never reviewed.
                standing = "incomplete" if b.snapshot == "checkpoint" else "unreviewed"
                reasons = [*reasons, "saved when the run stopped: " + plain_stop(b.stopped_by)]
            # Selected, or what kept it from being: a candidate that failed a
            # required check is not "not selected".
            state = ("no_change" if c.no_change_needed else "selected" if c.selected or gated
                     else standing if standing and standing != "eligible"
                     else "eligible" if decided or standing == "eligible"
                     else "in_review" if c.reviewers or c.approved is not None else "checking")
            mine = told.get(f"r{r.number}:{c.candidate_id}") or {}
            # A loop's build is judged by the loop's own verdict, not by reviews
            # and a coordinator: said as that, never "interrupted".
            # The execution model's (it reads the loop's own candidate record).
            told_state = str(mine.get("state") or "")
            verdict = ((told_state, (mine.get("reasons") or [""])[-1]) if told_state.startswith("loop_")
                       else _loop_verdict(audit_list, b) if looped and over and b is not None
                       and state not in ("selected", "no_change") else None)
            if verdict is not None and state in ("selected", "no_change"):
                verdict = None
            if verdict is not None:
                reasons = [*reasons, verdict[1]]
                mine = {**mine, "missing": []}
                if state in ("in_review", "checking", "interrupted") or (
                        state in ("eligible", "failed_check") and told_state == verdict[0]):
                    # (Eligible after a gate the loop's verdict then refused, or
                    # a build the loop never offered, such as a reproduction:
                    # the execution model's state, as Activity says it.)
                    state = verdict[0]
            if over and state in ("in_review", "checking"):
                # The run is over: nothing is being checked or reviewed now.
                state = mine.get("state") or "interrupted"
                why = [m for m in mine.get("missing") or [] if m["state"] != "skipped"]
                if why:
                    reasons = [*reasons, "not finished when the run stopped: " + ", ".join(
                        f"{m['label'].lower()} {('interrupted' if m['state'] == 'interrupted' else 'not reached')}"
                        for m in why)]
            reviews = []
            for rv in c.reviewers:
                rerun = reruns.get((r.number, c.candidate_id, rv.role))
                reviews.append({"role": rv.role, "verdict": rv.verdict, "model": rv.model,
                                "reasoning": rv.reasoning, "findings": rv.findings,
                                "evidence_claim": rv.evidence_claim,
                                "evidence_outcome": rv.evidence_outcome,
                                "evidence_detail": rerun.detail if rerun else "",
                                **({"invalid": "examined the wrong tree: a Haskap defect"}
                                   if (r.number, c.candidate_id, getattr(rv.role, "value", rv.role))
                                   in wrong_tree else {})})
            out.append({
                "key": f"r{r.number}:{c.candidate_id}", "round": r.number,
                "candidate_id": c.candidate_id, "builder_id": c.builder_id, "branch": c.branch,
                # Judged here without being built here: the run whose build made
                # it, its commit, its build's id there (harness.record.taken_up_candidate).
                "built_in": getattr(c, "built_in", ""), "commit": getattr(c, "commit", ""),
                "build_candidate_id": getattr(c, "build_candidate_id", ""),
                "model": c.model, "approach": c.approach, "state": state,
                "reasons": reasons, "parent": b.parent_ref if b else "",
                "loop_verdict": verdict[1] if verdict else "",
                # A composed plan's candidate: the loop that built it, the one
                # it was handed to, what it descends from.
                "workflow": mine.get("workflow"),
                # The loop role that made it, when it is not a builder (the Investigator).
                "made_by": mine.get("made_by") or "",
                "made_what": mine.get("made_what") or "change",
                "snapshot": b.snapshot if b else "", "lineage": list(b.lineage) if b else [],
                # Saved through a budget stop: reviews were not started, by design.
                "reviews_skipped": (("spending limit reached" if "spending limit" in plain_stop(
                    b.stopped_by) else "the run paused before them") if b and b.stopped_by else ""),
                "set_aside": list(b.set_aside) if b else [],
                "flagged_files": list(b.flagged_files) if b else [],
                "set_aside_dir": b.set_aside_dir if b else "",
                "files": list(c.files), "lines_changed": c.lines_changed,
                "no_change_needed": c.no_change_needed, "abstain_reason": c.abstain_reason,
                "tests": {"passed": c.tests_passed,
                          # Collected nothing: it found no tests, which is not a failing test.
                          "found_none": tests.get("outcome") in ("collected_nothing", "not_required"),
                          # None were required of it (the record says so): neutral.
                          "not_required": tests.get("outcome") == "not_required",
                          "failing": list(b.failing_tests) if b else [],
                          # A milestone loop's suite: the failures its verification counted
                          # (due) and those a later milestone builds (harness.ui.due_view).
                          "passed_where_due": tests.get("outcome") == "not_yet_due",
                          "due_failed": list((tests.get("due") or {}).get("due_failed") or []),
                          "not_yet_due": list((tests.get("due") or {}).get("not_yet_due") or []),
                          # False once the run can no longer reach that milestone: "not reached".
                          "reachable": (tests.get("due") or {}).get("reachable", True),
                          "flaky": c.flaky_suspected, "output": tests.get("detail", ""),
                          "duration_ms": tests.get("duration_ms"),
                          # The suite run's provenance record ({}: not recorded).
                          "provenance": tests.get("provenance") or {},
                          # The final checks' reading of the tests when they found them
                          # not applicable (pipeline.tests_without_suite): their reason, the
                          # same on Approve as in the gate ("" otherwise).
                          "not_applicable": _tests_not_applicable(r.gate_findings)
                          if gated else ""},
                "regression": {"outcome": c.efficacy_outcome, "detail": c.efficacy_detail
                               or eff.get("detail", ""),
                               # Exempted by Haskap, with why (never a failure).
                               **({"exempted": eff["exemption"]} if eff.get("exemption") else {})},
                "reviews": reviews, "approved": c.approved,
                # Existing tests it modified or removed, as the build recorded them.
                "changed_tests": list(b.changed_tests) if b else [],
                "expected_reviews": 2,
                # A milestone of a loop that reviews at its final verification.
                "reviews_at": reviews_at.get((r.number, c.candidate_id), "") or (
                    # A composed plan: the reviews and final checks run
                    # at the run's final verdict only, on its final candidate.
                    "Reviewed only at the run's final verdict, on its final candidate"
                    + (f"; this build was handed on to {mine['workflow']['handed_to']}"
                       if mine["workflow"].get("handed_to") else "")
                    if mine.get("workflow") and not c.reviewers else ""),
                "gate": ({"passed": r.gate_passed,
                                                  "failures": list(r.gate_failures),
                                                  "findings": list(r.gate_findings),
                                                  # Each failed check by what it came to.
                                                  "kinds": check_words.gate_kinds(
                                                      r.gate_findings, r.gate_failures)}
                                                 if gated else None),
                # A candidate built by an earlier run of the lineage: its builder's
                # answer in that run's record (harness.ui.taken_up_said).
                "builder_said": outputs.get(("builder", c.builder_id, r.number)) or (
                    taken_up_said.builder_said(run_dir, getattr(c, "built_in", ""), c.builder_id,
                                               getattr(c, "build_candidate_id", ""), r.number)
                    if getattr(c, "built_in", "") else None),
                # What of its round did not run, and why (the execution model's).
                "missing": list(mine.get("missing") or []) if over else [],
                "observations": list(c.unrelated_observations),
                "injection_reported": c.injection_attempt_reported,
                # The dependency check that applies to it: on its revision, on an
                # earlier one with the same manifests, or none.
                "dependency": _dependency_view.for_candidate(audit, r.number, c.candidate_id),
                # Fix a bug's reproduction (tests only, on the original
                # version): its tests failing is what it is for, and it is never
                # reviewed or offered (harness.ui.execution).
                "reproduction": bool(mine.get("reproduction")),
                # What Haskap's check of it recorded, in the page's words.
                **({"reproduction_said": reproduction_said(mine.get("reproduction_result"))}
                   if mine.get("reproduction") else {}),
            })
    return out


_WHAT = {"failed_check": None, "blocked": "was blocked by review",
         "unreviewed": "was saved when the run stopped, not reviewed",
         "incomplete": "stopped before finishing", "eligible": "was eligible",
         "check_incomplete": "could not finish a required check, so it cannot be approved",
         "selected": "was selected", "no_change": "found nothing to change"}


NO_TESTS = "no tests were found to run"


# Returns one clause for a candidate from its state and first reason ("failed its
# tests", "was selected", ...), or "".
def _what(c: dict) -> str:
    if c["state"] != "failed_check":
        return _WHAT.get(c["state"], "")
    first = (c["reasons"] or [""])[0]
    return ("found no tests to run" if first == "tests: " + NO_TESTS
            else "failed its tests" if first.startswith("tests:")
            # A check that never ran did not fail (efficacy outcome could_not_run).
            else "cannot be approved: its regression check could not run"
            if first.startswith("regression check:")
            and ((c.get("regression") or {}).get("outcome") == "could_not_run"
                 or "could not run" in first)
            else "failed the regression check" if first.startswith("regression check:")
            else "failed the secret scan" if first.startswith("secret scan:")
            else "failed a required check")


_STOP = {"escalated_round_cap": "Round limit reached", "budget_exceeded": "Spending limit reached",
         "escalated_deadline": "Time limit reached", "escalated_gate": "Final checks failed",
         "escalated_request_bound": "An agent used all its requests",
         "paused_scope": "Paused before sending, work saved",
         "escalated_undecided": "No candidate was selected",
         "escalated_no_valid_branch": "The coordinator named no candidate",
         "interrupted": "Stopped", "awaiting_approval": "Ready for your review",
         "awaiting_review": "Ready for your review",
         "ready_for_pr": "Ready", "no_change_needed": "No change needed",
         "ticket_invalid": "The task did not pass its checks"}


# Summarises how the run stopped: the recorded stopping reason as a head (a token pause
# named as such, a budget stop with its stage) and the last round's candidates, each with
# a clause the page puts a builder's name in front of.
# Returns: {"head", "round", "candidates"}.
def outcome_summary(status: str, cands: list[dict], budget_stage: str = "",
                    run_dir: Path | None = None) -> dict:
    last = max((c["round"] for c in cands), default=0)
    head = _STOP.get(status, "")
    if status == "escalated_request_bound" and (said := pause_words.token_words(run_dir)):
        # Paused at a token limit (harness.ui.token_pause), not at its requests.
        head = said[:1].upper() + said[1:]
    if status == "budget_exceeded" and budget_stage:
        head += f" (the {budget_stage} stage)"
    return {"head": head, "round": last,
            "candidates": [{"builder_id": c["builder_id"], "candidate_id": c["candidate_id"],
                            "state": c["state"], "what": _what(c)}
                           for c in cands if c["round"] == last and _what(c)]}


# Returns each round's coordinator decision (action, rationale, instructions), its
# selected candidate's key and its candidates' keys.
def rounds(view, cands: list[dict], outputs: dict) -> list[dict]:
    out = []
    for r in view.rounds:
        mine = [c for c in cands if c["round"] == r.number]
        decision = outputs.get(("synthesizer", "", r.number)) or {}
        out.append({"number": r.number, "action": r.synthesis_action,
                    "rationale": r.synthesis_rationale,
                    "instructions": decision.get("instructions", "") if isinstance(decision, dict) else "",
                    "selected": next((c["key"] for c in mine if c["state"] == "selected"), ""),
                    "candidates": [c["key"] for c in mine]})
    return out


# Returns the key of the candidate a person is asked about: the last one selected, else
# the last candidate, else "".
def focus_key(cands: list[dict]) -> str:
    chosen = [c for c in cands if c["state"] == "selected"]
    if chosen:
        return chosen[-1]["key"]
    return cands[-1]["key"] if cands else ""


# Lists the run's major steps in order (task, research, each round, final checks,
# approval, publication: labelled by the Git state reached, a prepared commit, a pushed
# branch or a pull request), each {"id", "label", "state", "detail"} with a state from
# STATE_TABLE.
# Inputs: held is the record's restriction when it can only be read
#   (reader.record_restriction): its approval and publication do not apply.
def milestones(view, audit: Sequence[events.AuditEvent], agents: dict, live: bool,
               status: str, publication: dict, run_state: str,
               held: dict | None = None) -> list[dict]:
    names = {e.EVENT for e in audit}
    stopped = run_state in ("stopped", "interrupted")
    out = []

    # Appends one milestone to the list.
    def add(mid, label, state, detail=""):
        out.append({"id": mid, "label": label, "state": state, "detail": detail})

    if "ticket_rejected" in names:
        add("task", "Task accepted", FAILED, "the task did not pass its checks")
    elif "ticket_validated" in names:
        add("task", "Task accepted", PASSED)
    else:
        add("task", "Task accepted", RUNNING if live else INTERRUPTED if stopped else NOT_STARTED)
    research = [a for a in agents.values() if a["role"] == "rnd_compare"]
    approaches = [e for e in audit if isinstance(e, events.Approaches)]
    # A composed plan's research hands its approaches on as the first loop's
    # plan (harness.loop.handoff), never to builders directly.
    handed = next((e for e in audit if isinstance(e, events.LoopHandoff)
                   and e.outcome == "handed" and int(e.from_phase) == -1), None)
    if approaches and handed is not None:
        add("research", "Approaches proposed", PASSED,
            f"{len(approaches[-1].approaches)} proposed, handed on as the plan of "
            + _blueprint_name(handed.to_blueprint))
    elif approaches:
        a = approaches[-1]
        add("research", "Approaches proposed", PASSED,
            f"{len(a.approaches)} proposed, " + (
                "1 given to the builder" if len(a.offered or []) == 1
                else f"{len(a.offered or [])} given to builders"))
    elif research and not research[-1]["ended"]:
        add("research", "Approaches proposed", RUNNING if live else INTERRUPTED)
    elif research:
        add("research", "Approaches proposed", FAILED)
    else:
        add("research", "Approaches proposed", NOT_STARTED if live or stopped else NOT_APPLICABLE)
    # A round is done once decided, once a later round began, or, in a loop
    # (which records no synthesis), once its build was recorded and the run
    # went on past it to its end.
    last = max((r.number for r in view.rounds), default=0)
    looped = any(isinstance(e, events.LoopStarted) for e in audit)
    built = {int(e.round or 0) for e in audit if isinstance(e, events.Build | events.BuildAbstained)}
    for r in view.rounds:
        if r.synthesis_action or r.gate_passed is not None:
            add(f"round{r.number}", f"Round {r.number}", DONE, r.synthesis_action)
        elif r.number < last or (looped and not live and r.number in built):
            add(f"round{r.number}", f"Round {r.number}", DONE)
        else:
            add(f"round{r.number}", f"Round {r.number}", RUNNING if live else INTERRUPTED)
    gates = [e for e in audit if isinstance(e, events.Gate)]
    # The final checks begin only once a round takes a change forward, so a
    # run stopped before that did not interrupt them: they never started.
    reached = bool(view.rounds) and (view.rounds[-1].synthesis_action in ("select", "merge")
                                     or view.rounds[-1].gate_passed is not None)
    if gates:
        g = gates[-1]
        rest = [f for f in g.failures if f != "human_approval"]
        add("checks", "Final checks", FAILED if rest else PASSED, ", ".join(rest))
    else:
        add("checks", "Final checks", NOT_STARTED if live else
            (INTERRUPTED if reached else NOT_STARTED) if stopped else NOT_APPLICABLE)
    pub = publication.get("state")
    # Approved only on the record: given before the run (the gate's finding)
    # or by the publisher. A configuration that did not ask for approval is
    # not an approval (harness.record.truthful).
    from harness.record import truthful

    before = truthful.approval_before_run(
        [{"event": "gate", "findings": g.findings, "failures": g.failures} for g in gates])
    if before == "recorded" or pub in ("published", "pushed", "prepared", "in_progress") \
            or publication.get("approved_by"):
        add("approval", "Your approval", PASSED)
    elif held is not None and not live:
        # A historical record cannot be approved: not waiting, not applicable.
        add("approval", "Your approval", NOT_APPLICABLE, "historical record: " + str(held.get("reason") or ""))
    elif status == "ready_for_pr":
        add("approval", "Your approval", WAITING,
            "not asked for before the run by this configuration; approving opens the draft PR")
    elif status in ("awaiting_approval", "awaiting_review"):
        add("approval", "Your approval", WAITING)
    else:
        add("approval", "Your approval", NOT_STARTED if live or stopped else NOT_APPLICABLE)
    if pub in ("published", "pushed", "prepared"):
        # The Git state reached, in the words every view uses (harness.github.record.state_words).
        add("publish", publication.get("words") or "Published", PASSED,
            f"#{publication.get('pr_number', '')}" if pub == "published" else "")
    elif pub == "in_progress":
        add("publish", str(publication.get("words") or "Publishing").rstrip("…"), RUNNING)
    elif pub == "failed":
        add("publish", "Draft pull request", FAILED, publication.get("error", ""))
    elif held is not None and not live:
        add("publish", "Draft pull request", NOT_APPLICABLE, "historical record")
    else:
        add("publish", "Draft pull request", NOT_STARTED if live or stopped or status in (
            "awaiting_approval", "ready_for_pr") else NOT_APPLICABLE)
    return out


# Returns a workflow's display name, or its id when it cannot be looked up.
def _blueprint_name(blueprint: str) -> str:
    try:
        from harness.workflow import blueprints as bp

        found = bp.blueprints().get(blueprint)
    except Exception:  # noqa: BLE001 - said by its id
        found = None
    return str(getattr(found, "name", "") or blueprint)


# Returns the restriction of a finished record that can only be read, or None (also
# when live, without run_dir, or when it cannot be read).
def _held(run_dir: Path | None, live: bool) -> dict | None:
    if live or run_dir is None:
        return None
    from harness.ui import reader

    try:
        held = reader.record_restriction(Path(run_dir))
    except Exception:  # noqa: BLE001 - unreadable here: said by the run page itself
        return None
    return held if held and held.get("read_only") else None


# Returns the names of the helper agents a run's saved definition declares under another
# agent ("<lead>--<profile>", harness.workflow.agents.child_id), by agent id: each its
# profile's name ("Research helper"); {} when the definition cannot be read.
def _helper_names(run_dir: Path | None) -> dict[str, str]:
    if run_dir is None:
        return {}
    try:
        from harness.runtime.agent_profiles import BY_ID
        from harness.workflow import definition as wfdef

        declared = ((wfdef.load_saved(Path(run_dir)) or {}).get("parameters") or {}).get("agents") or {}
    except Exception:  # noqa: BLE001 - names only: the role's own name stands
        return {}
    return {aid: BY_ID[a["profile"]].name for aid, a in declared.items()
            if "--" in str(aid) and isinstance(a, dict) and a.get("profile") in BY_ID}


# Returns: The label of the workflow step whose model slot is agent_id (harness.workflow.composed
#   run_names, from the run's saved definition); "" for any other agent or when it cannot be read.
def _step_label(run_dir: Path | None, agent_id: str) -> str:
    if run_dir is None or not agent_id:
        return ""
    try:
        from harness.workflow import composed
        from harness.workflow import definition as wfdef

        names = composed.run_names(wfdef.load_saved(Path(run_dir))) or {}
    except Exception:  # noqa: BLE001 - names only: the role's own name stands
        return ""
    return str((names.get("agents") or {}).get(agent_id) or "")


# Builds one Activity entry per operation, in the order they began (at the same moment,
# an event before an agent or check), each agent entry naming the agents that worked
# alongside it.
# Inputs: execution, the run's execution model, places a Haskap fault (and adds the
#   interrupted operation when it recorded no start) and adds the work a stop left
#   undone as one entry at the end; run_dir lets a pause name a token limit.
# Returns: the sorted entries followed by that final entry, if any.
def timeline(audit: Sequence[events.AuditEvent], agents: dict, checks: dict,
             publication: dict, execution: dict | None = None,
             run_dir: Path | None = None) -> list[dict]:
    from harness.ui import execution as shared

    audit_list = list(audit)
    # The test engineer's work sent back by the fixed rules, and what was kept.
    sent_back = [e for e in audit_list if isinstance(e, events.AcceptanceTestsSentBack)]
    written = next((e for e in audit_list if isinstance(e, events.AcceptanceTests)), None)
    te_starts = sorted(a["first_ts"] or "" for a in agents.values() if a["role"] == "test_engineer")
    builds = {(e.round, e.builder_id): e for e in audit if isinstance(e, events.Build)}
    abstained = {(e.round, e.builder_id): e for e in audit if isinstance(e, events.BuildAbstained)}
    verdicts = {(e.round, e.candidate_id, e.role.value): e for e in audit
                if isinstance(e, events.Verdict)}
    # A reviewer's answer that was not a review (``review_invalid``) belongs
    # to the call of that reviewer and round that began last before it: that
    # call is said as not accepted, never with the round's verdict. A retried
    # one only when the retry is a call of its own (began after it). Its
    # branch names the candidate when a build recorded it.
    not_accepted: dict[int, Any] = {}
    cand_of = {e.branch: e.candidate_id for e in audit_list if isinstance(e, events.Build)}
    for e in audit_list:
        if isinstance(e, events.ReviewInvalid):
            at, cand = e.ts.isoformat(), cand_of.get(e.branch)
            same = [a for a in agents.values() if a["role"] == e.role.value
                    and int(a["round"] or 0) == int(e.round or 0)
                    and (not cand or not a["candidate_id"] or a["candidate_id"] == cand)]
            before = [a for a in same if (a["first_ts"] or "") <= at]
            if before and (e.outcome != "retried" or any((a["first_ts"] or "") > at for a in same)):
                not_accepted[id(max(before, key=lambda a: a["first_ts"] or ""))] = e
    synth = {e.round: e for e in audit if isinstance(e, events.Synthesis)}
    branch_to_candidate = {e.branch: e.candidate_id for e in audit if isinstance(e, events.Build)}
    approaches = [e for e in audit if isinstance(e, events.Approaches)]
    # A loop's research calls answer the loop's own questions, not approaches.
    looped = any(isinstance(e, events.LoopStarted) for e in audit_list)
    deps = {e.round: e for e in audit if isinstance(e, events.DependencyCheck)}
    # The connection and model of each role's calls that ended on an error, in
    # order: a refusal's headline names the model and the plan it was refused on.
    refused_on: dict[tuple, list[tuple[str, str]]] = {}
    for e in audit:
        if isinstance(e, events.PlanCall) and e.outcome == "error":
            refused_on.setdefault((e.role, e.builder_id or "", int(e.round or 0)), []).append(
                (getattr(e, "route", "") or "", e.model))
    from harness.ui import plain as plain_words

    fault = ((execution or {}).get("run") or {}).get("fault")

    # Returns the headline's plain words for an agent's provider refusal, naming the model
    # and connection of the refused call the text mentions (else the first refused call).
    def error_plain(a: dict) -> str:
        said = a.get("error") or a.get("stop_reason") or ""
        tried = refused_on.get((a["role"], a["builder_id"], int(a["round"] or 0))) or [("", a.get("model", ""))]
        # The call whose model the text names, else the first refused one.
        route, model = next(((r, m) for r, m in tried if m and m.split("/")[-1] in said), tried[0])
        return plain_words.refusal(said, route=route, model=model)
    out: list[dict[str, Any]] = []

    # A loop's verdict on each build, as the execution model read it from the
    # loop's own record (harness.ui.execution.loop_verdict).
    loop_said = {(c["round"], c["candidate_id"]): (c["reasons"] or [""])[-1]
                 for rr in (execution or {}).get("rounds") or [] for c in rr["candidates"]
                 if str(c.get("state") or "").startswith("loop_")}
    helpers = _helper_names(run_dir) if any(a.get("agent") for a in agents.values()) else {}
    for a in agents.values():
        role, r = a["role"], a["round"]
        result: dict[str, Any] = {}
        if role == "builder":
            b, ab = builds.get((r, a["builder_id"])), abstained.get((r, a["builder_id"]))
            if b:
                result = {"files": len(b.files), "lines": b.lines_changed,
                          "candidate_id": b.candidate_id,
                          **({"loop": loop_said[(r, b.candidate_id)]}
                             if (r, b.candidate_id) in loop_said else {})}
            elif ab:
                result = {"no_change": ab.abstain_reason, "candidate_id": ab.candidate_id}
        elif role.endswith("reviewer") and id(a) in not_accepted:
            bad = not_accepted[id(a)]
            result = {"invalid": {"outcome": bad.outcome, "attempt": bad.attempt,
                                  "verdict": str((bad.response or {}).get("verdict") or ""),
                                  "reasons": [str(x) for x in bad.reasons]}}
        elif role.endswith("reviewer"):
            v = verdicts.get((r, a["candidate_id"], role))
            if v:
                result = {"verdict": v.verdict}
        elif role == "synthesizer":
            s = synth.get(r)
            if s:
                result = {"action": s.action,
                          "candidates": [branch_to_candidate.get(b, b) for b in s.branches]}
        elif role == "rnd_compare" and approaches:
            result = {"approaches": len(approaches[-1].approaches),
                      "offered": len(approaches[-1].offered or [])}
        elif role == "rnd_compare" and a["ended"] and not looped:
            # Its answer recorded no approaches: said as that, never as proposed.
            result = {"approaches": 0, "offered": 0}
        if role == "rnd_compare" and result.get("approaches") is not None:
            # Haskap sent its answer back (a placeholder, no approaches) during this call.
            end = a["last_ts"] or "9999"
            back = [e for e in audit_list if isinstance(e, events.RepairRequested)
                    and (a["first_ts"] or "") <= e.ts.isoformat() <= end]
            if back:
                result["sent_back"] = len(back)
        elif role == "dependency_check" and (deps.get(r) or deps):
            # Its call records no round; its result does (the round it judged).
            # The first result after the call began: with a round sent back by
            # the final checks there is one per round, and the latest is not this one.
            dep = deps.get(r) or next((e for e in audit_list
                                       if isinstance(e, events.DependencyCheck)
                                       and e.ts.isoformat() >= (a["first_ts"] or "")), None)
            if dep is not None:
                # What it said, so a refusal reads as what it asked for; the
                # round, candidate and place it examined (harness.ui.dependency_view).
                from harness.ui import dependency_view

                result = {"approved": dep.approved, "specs": list(dep.specs),
                          "risk": dep.risk, "findings": list(dep.findings),
                          "unknown_packages": list(dep.unknown_packages),
                          "outcome": dependency_view.outcome_of(dep),
                          "round": int(dep.round or 0), "candidate_id": dep.candidate_id,
                          "where": dependency_view.where(dep),
                          "reasons": dependency_view.reasons(dep),
                          "notes": dependency_view.notes(dep)}
        elif role in shared.SPECIALIST_ROLES:
            # Finished is not passed: the result the specialist recorded.
            sp = shared.specialist_of(audit_list, role, int(r or 0), a["candidate_id"] or "",
                                         a["first_ts"] or "")
            if sp is not None:
                result = {"specialist": sp}
        elif role == "test_engineer":
            result = _test_design_result(a, sent_back, written, te_starts)
        tools = [t for t in a["tools"] if t["tool"] not in PROTOCOL_TOOLS]
        # Every tool call it made: the reader keeps only the recent ones.
        uses = a.get("tool_uses_all", len(tools))
        out.append({
            "id": "agent:" + ":".join(str(x) for x in a["id"]), "kind": "agent",
            # A loop fan-out's helper, run under its lead's role, by its own name.
            **({"agent_name": helpers[a["agent"]]} if a.get("agent") in helpers else {}),
            "role": role, "builder_id": a["builder_id"], "candidate_id": a["candidate_id"]
            or result.get("candidate_id", ""), "round": r or int(result.get("round") or 0),
            "start": a["first_ts"], "end": a["last_ts"] if a["ended"] else "",
            "state": ("running" if a["status"] == "running" else "failed"
                      if a["status"] in ("errored", "stuck") else "interrupted"
                      if a["status"] == "cut" else _finished_state(result)),
            # A pause's words without the exception's class name.
            "error": (re.sub(r"^(ScopePaused|PlanPaused): ", "", a["error"] or "")
                      if a["status"] == "paused" else a["error"]),
            "stop_reason": a.get("stop_reason", ""),
            # Paused with its work saved (a limit, or its request bound): not done.
            **({"paused": True} if a["status"] == "paused" else {}),
            # The headline's words for a provider's refusal; ``error`` keeps its text.
            "error_plain": error_plain(a) if a["status"] in ("errored", "stuck") else "",
            "failure": a.get("failure") or {},
            "result": result, "tool_uses": uses,
            "tools": [{"tool": t["tool"], "summary": t["summary"], "ts": t["ts"],
                       "span_id": t.get("span_id", "")} for t in a["tools"]
                      if t["tool"] != "finish"],
            "said": [t["summary"] for t in a["tools"] if t["tool"] == "message"],
            "output": a["output"], "model": a["model"], "cost_usd": a["cost_usd"],
            "tokens": a.get("tokens", 0), "elapsed_s": a["elapsed_s"],
            "conversation_id": a.get("conversation_id", ""),
        })
    # Fix a bug's reproduction builds: tests only, on the original
    # version, where they are meant to fail (harness.ui.execution.loop_rows).
    repro = {(c["round"], c["candidate_id"]): c.get("reproduction_result")
             for rr in (execution or {}).get("rounds") or []
             for c in rr["candidates"] if c.get("reproduction")}
    for c in checks.values():
        # A finished check as the shared model states it (an error is a failed
        # entry here: the fault, when there is one, is placed by the model).
        done = {"completed": "done", "interrupted": "failed"}
        state = shared.check_state(c["check"], c["outcome"])
        entry = {"id": f"check:{c['check']}:{c['round']}:{c['candidate_id']}:{c['role']}",
                 "kind": "check", **c,
                 "state": "running" if not c["end"] else done.get(state, state)}
        if c["end"] and (c["round"], c["candidate_id"]) in repro:
            # A reproduction build's checks say what Haskap's check of it
            # recorded (execution.reproduction_said): "failed as expected" only
            # when its run on the original version recorded the failure; a
            # refused one says it was never run there.
            said = shared.reproduction_said(repro[(c["round"], c["candidate_id"])]).get(
                {"tests": "tests", "efficacy": "regression"}.get(c["check"], ""))
            entry.update(state="done", expected="reproduction")
            if said is not None:
                # A refused or unreproduced one is said once, as its check's
                # finding (a failed check); this line only places its tests.
                entry.update(said=said.get("activity") or said["label"])
        out.append(entry)
    # An investigation's application, started once on the revision it reads
    # (the execution model's "app" step, from its base ``app_launch``): its
    # Activity line, in the state the Graph shows.
    base_launches = iter([e for e in audit_list if isinstance(e, events.AppLaunch)
                          and not e.candidate_id])
    for x in (execution or {}).get("executions") or []:
        if x.get("kind") != "operation" or x.get("step") != "app":
            continue
        e = next(base_launches, None)
        out.append({"id": x["id"], "kind": "check", "check": "app_launch", "round": 0,
                    "candidate_id": "", "builder_id": "", "role": "", "start": x["start"],
                    "end": x["end"], "outcome": x["outcome"], "duration_ms": None,
                    "revision": (e.revision if e is not None else "")[:12], "base": True,
                    "detail": "; ".join(e.problems) if e is not None and e.problems else "",
                    "state": {"completed": "done", "running": "running"}.get(
                        x["state"], x["state"])})
    phrases = {"run_start": "run_start", "ticket_validated": "task_accepted",
               "ticket_rejected": "task_rejected", "round_start": "round",
               "gate": "gate", "ticket_outcome": "outcome", "run_interrupted": "stopped",
               "budget_exceeded": "budget", "builder_dropped": "builder_dropped",
               "review_failed": "review_failed", "selection_refused": "selection_refused",
               "escalated": "escalated", "run_failed": "run_failed",
               "commit_failed": "commit_failed", "stage_skipped": "skipped",
               "candidate_selected": "selected", "coordinator_concern": "concern",
               "billing_transition": "billing",
               "chain_transition": "chain", "blueprint_condition": "workflow",
               "acceptance_tests_sent_back": "sent_back", "gate_sent_back": "gate_sent_back",
               "acceptance_tests_repaired": "tests_corrected",
               # A record with no ``stage_skipped`` for the document stage:
               # its rule, evaluated as not holding, is shown as that skip.
               "documentation_rule": "skipped",
               # What the Documentation role changed, and what Haskap checked
               # and ran itself and did not run.
               "documentation_update": "documentation"}
    doc_skips = any(isinstance(e, events.StageSkipped)
                    and getattr(e.stage, "value", str(e.stage)) == "document" for e in audit)
    # A run that ended paused at a plan limit stopped on the plan, not on money.
    plan_stop = [e.status for e in audit if isinstance(e, events.TicketOutcome)][-1:] == ["paused_limit"]
    # A loop's recorded ending (harness.ui.context_view.OUTCOME_WORDS), when it has one.
    ends = [e for e in audit if isinstance(e, events.LoopOutcome)]
    loop_kind = ends[-1].kind if ends else ""
    # Not how a paused run ended, nor an earlier loop's that handed its work
    # on to the next (harness.ui.pause_words).
    run_status = ([e.status for e in audit if isinstance(e, events.TicketOutcome)] or [""])[-1]
    if ends and pause_words.loop_ending_applies(run_status, ends[-1].status):
        from harness.ui.context_view import outcome_words

        loop_ended = outcome_words(loop_kind, ends[-1].blueprint, ends[-1].status,
                                   ends[-1].detail)
    else:
        loop_ended = ""
    # ... and one that paused because a connection needs the person's credentials
    # (a refused key, a signed-out account, an expired plan) says that, not a limit.
    credentials = any(isinstance(e, events.ChainExhausted) and e.reason == "credentials"
                      for e in audit)
    # ... and one whose connections were turned off in Model providers says that, with the
    # agent that paused by its own name (a workflow step's label, not its engine role).
    from harness.subscription.continuation import turned_off_of

    stopped = [e for e in audit if isinstance(e, events.ChainExhausted) and e.reason == "credentials"]
    turned_off = turned_off_of(list(stopped[-1].entries)) if stopped else []
    paused_agent = _step_label(run_dir, stopped[-1].agent_id) if stopped else ""
    from harness.subscription.continuation import paused_on_connection

    dropped = plan_stop and paused_on_connection(audit)
    from harness.ui import dependency_view

    # The dependency check's answers the final checks used without asking again.
    reused = {id(e) for _i, e in dependency_view.reused(audit_list)}
    # Specialist results no call of this run made (kept on resume).
    from harness.ui import execution as _execution

    kept = {id(e): origin for _i, e, origin in _execution.uncalled_specialists(audit_list)
            if int(e.round or 0)}         # an investigation's (round 0) has its own step
    for i, e in enumerate(audit):
        if id(e) in kept:
            sp = _execution.specialist_result(e)
            out.append({"id": f"event:{i}", "kind": "event", "event": "specialist",
                        "start": e.ts.isoformat(), "end": "", "round": int(e.round or 0),
                        "candidate_id": e.candidate_id, "builder_id": "",
                        "role": getattr(e.role, "value", str(e.role)), "record": i,
                        "state": {"completed": "done"}.get(sp["state"], sp["state"]),
                        "result": {"specialist": sp},
                        "kept_from": dependency_view.short_run(kept[id(e)]) if kept[id(e)] else ""})
            continue
        if id(e) in reused:
            # In its round, from its record, as Review says it: never "not reached".
            oc, how = dependency_view.outcome_of(e), dependency_view.account(audit_list, e)
            out.append({"id": f"event:{i}", "kind": "event", "event": "dependency",
                        "start": e.ts.isoformat(), "end": "", "round": int(e.round or 0),
                        "candidate_id": e.candidate_id, "builder_id": "",
                        "role": "dependency_check", "record": i,
                        "state": {"approved": "done", "incomplete": "warning"}.get(oc, "failed"),
                        "what": dependency_view.reused_summary(audit_list, e),
                        "result": {"outcome": oc, "approved": e.approved, "specs": list(e.specs),
                                   "round": int(e.round or 0), "where": dependency_view.where(e),
                                   "account": how, "reasons": dependency_view.reasons(e),
                                   "notes": dependency_view.notes(e)}})
            continue
        kind = phrases.get(e.EVENT)
        if not kind:
            continue
        entry = {"id": f"event:{i}", "kind": "event", "event": kind, "start": e.ts.isoformat(),
                 "end": "", "round": int(getattr(e, "round", 0) or 0),
                 "candidate_id": getattr(e, "candidate_id", "") or "",
                 "builder_id": getattr(e, "builder_id", "") or "", "role": "",
                 "record": i}
        if isinstance(e, events.Gate):
            rest = [f for f in e.failures if f != "human_approval"]
            entry.update(passed=e.passed, failures=rest,
                         awaiting=(not e.passed and not rest),
                         candidate_id=branch_to_candidate.get(e.branch, ""),
                         state="done" if not rest else "failed",
                         # Each failed check by what it came to (harness.ui.check_words).
                         kinds=check_words.gate_kinds(e.findings, e.failures))
        elif isinstance(e, events.TicketOutcome):
            ended = check_words.ending(e.status, audit_list)
            paused = pause_words.ending(e.status, audit_list, run_dir=run_dir)
            # Its ending in the run's own state (harness.record.operations): only a
            # success is "done"; an investigation's report whose inspections did not
            # all complete cleanly is a warning (check_words.report_ending).
            entry.update(status=e.status, state=_ending_state(e.status, ended),
                         # A gate ending on which nothing refused the change, in its words.
                         **({"said": ended["said"]} if ended else {}),
                         # A pause, said as one (harness.ui.pause_words).
                         **({"said": paused, "paused": True} if paused else {}),
                         **({"credentials": True} if credentials and e.status == "paused_limit"
                            else {}),
                         # A loop's ending in its own words (the header's), not the
                         # build workflow's ("out of revisions").
                         **({"loop": loop_ended} if loop_ended else {}))
        elif isinstance(e, events.DocumentationUpdate):
            from harness.ui.reader import _documentation_words

            # "doc" carries the counts the Review tab states its documentation result from
            # (page/trust.js docStates), so "0 of 0" is never read as a check.
            links, refs, ex = e.links or {}, e.references or {}, e.examples or {}
            entry.update(role="documentation", what=_documentation_words(e),
                         state={"refused": "warning", "failed": "failed"}.get(e.outcome, "done"),
                         doc={"outcome": e.outcome, "files": list(e.files),
                              "refused_files": list(e.refused_files),
                              "links_checked": int(links.get("checked") or 0),
                              "links_broken": len(links.get("broken") or []),
                              "refs_checked": int(refs.get("checked") or 0),
                              "refs_missing": len(refs.get("missing") or []),
                              "examples": {k: ex[k] for k in (
                                  "found", "executed", "passed", "failed", "unavailable",
                                  "not_executed_by_class", "reference_checked", "syntax_checked",
                                  "checks_failed", "code_blocks", "code_blocks_parsed",
                                  "code_blocks_unparsed") if k in ex},
                              "corrected": bool(e.corrected)})
        elif isinstance(e, events.DocumentationRule):
            if e.applies or doc_skips:
                continue
            entry.update(stage="document", stage_label=_SKIP_SAID["document"], state="skipped",
                         role="documentation", condition="the documentation rule does not hold"
                         + (f": {e.detail}" if e.detail else ""))
        elif isinstance(e, events.StageSkipped):
            stage = getattr(e.stage, "value", str(e.stage))
            if stage not in _SKIP_SAID:
                continue
            # A step the run recorded as not applying, with the rule's reason.
            entry.update(stage=stage, stage_label=_SKIP_SAID[stage], condition=e.condition,
                         state="skipped", role=getattr(e.role, "value", str(e.role or "")))
        elif isinstance(e, events.BudgetExceeded | events.RunFailed | events.ReviewFailed
                        | events.BuilderDropped | events.CommitFailed | events.Escalated):
            if isinstance(e, events.BudgetExceeded) and plan_stop:
                entry.update(plan=True, **({"credentials": True} if credentials else {}),
                             **({"turned_off": turned_off} if turned_off else {}),
                             # A dropped connection, not a limit (the page says so).
                             **({"connection": True} if not credentials and dropped else {}))
            if isinstance(e, events.Escalated) and e.reason == "request_bound":
                # The pause itself is said once, by the outcome's row in the
                # pause's own glyph: not a second row, and never a done one.
                continue
            if isinstance(e, events.Escalated) and loop_ended:
                # A loop handed its recorded outcome to the person: a warning
                # with its words, as the header says it, never a failure of its own.
                entry.update(state="warning" if loop_kind != "external_blocker" else "failed",
                             loop=loop_ended)
                out.append(entry)
                continue
            if isinstance(e, events.RunFailed) and e.outcome == "refused":
                # The run declined to start on its own checks: its reason, not a fault.
                entry.update(state="warning", refused=True, outcome=e.outcome,
                             detail=calm(e.detail, 600))
                out.append(entry)
                continue
            if isinstance(e, events.RunFailed):
                from harness.record.statuses import AGENT_RUN_FAILURES

                # An agent's outcome (or one at its request bound), not a fault.
                if e.outcome in AGENT_RUN_FAILURES or e.outcome == "request_bound":
                    entry.update(agent=True, outcome=e.outcome)
                elif fault is not None:
                    # Where Haskap failed, as the execution model places it.
                    entry.update(where=fault.get("operation_label") or "",
                                 exact=bool(fault.get("exact")), basis=fault.get("basis") or "",
                                 operation=fault.get("execution") or "",
                                 round=int(fault.get("round") or 0),
                                 candidate_id=fault.get("candidate_id") or "")
            said = getattr(e, "detail", "") or getattr(e, "error", "") or getattr(e, "reason", "")
            if isinstance(e, events.BudgetExceeded):
                # Agents and stages by name; the record keeps the ids.
                from harness.ui.run_troubleshooting import budget_text

                said = budget_text(said)
            entry.update(state="failed", detail=calm(said))
            refused = _round_refused(audit, i, e) if isinstance(e, events.BudgetExceeded) \
                and not plan_stop else None
            if refused is not None:
                # A round not begun on its expected cost: nothing was sent, so it
                # is a pause (or a stop) before sending, never a failure.
                from harness.record.budget import usd

                pause = pause_words.is_pause(run_status)
                entry.update(state="paused" if pause else "stopped", paused=pause, said=(
                    ("Paused" if pause else "Stopped") + " before sending: the next round's "
                    f"expected cost ({usd(refused.estimate_usd)}) is more than what is left "
                    f"({usd(max(refused.left_usd, 0.0))})"))
        elif isinstance(e, events.BlueprintCondition):
            # A delegated workflow's requirement, checked by Haskap from the
            # delegation records: met (with the helpers that contributed) or not.
            from harness.workflow import blueprints as _bp

            try:
                name = _bp.blueprint(e.blueprint).name
            except _bp.BlueprintError:
                name = e.blueprint
            entry.update(state="done" if e.met else "failed", blueprint=e.blueprint,
                         blueprint_name=name, met=e.met, corrected=e.corrected,
                         required=e.required, contributions=len(e.helpers),
                         helpers=[{"node": h.get("node"), "agent": h.get("agent"),
                                   "model": h.get("model")} for h in e.helpers][:8],
                         role=getattr(e.role, "value", str(e.role)), detail=e.detail)
        elif isinstance(e, events.BillingTransition):
            entry.update(state="done" if e.billed_to in ("api_fallback", "plan") else "failed",
                         billed_from=e.billed_from, billed_to=e.billed_to, reason=e.reason,
                         role=e.role.value, model=e.model, allowance_usd=e.allowance_usd,
                         detail=e.detail[:300])
            if e.reason == "credentials_refused":
                # The pause for a connection that needs the person: by the agent's name, and
                # said as turned off when that is what its connections were.
                entry.update(**({"agent_name": paused_agent} if paused_agent else {}),
                             **({"turned_off": turned_off} if turned_off else {}))
        elif isinstance(e, events.ChainTransition):
            # An agent's call moved on to the next connection of its chain: said with the
            # agent, both connections by name and why the earlier one was left. An entry
            # that was ruled out without running is in the usage details, not here.
            if e.outcome != "switched":
                continue
            from harness.subscription import continuation

            w = continuation.transition_words(e.model_dump(mode="json"))
            cause = e.cause if isinstance(e.cause, dict) else {}
            entry.update(state="done", agent_name=w["agent_name"],
                         from_name=w["from"], to_name=w["to"], from_model=w["from_model"],
                         to_model=w["to_model"], cause=w["what"], reset_at=w["reset_at"],
                         paid=w["paid"],
                         # A refusal of the model on this account, said plainly; the
                         # provider's text stays in the record (``detail``).
                         cause_plain=plain_words.refusal(str(cause.get("detail") or ""),
                                                         route=e.from_route, model=e.from_model),
                         detail=str(cause.get("detail") or "")[:600])
        elif isinstance(e, events.GateSentBack):
            # The final checks refused the change only on its dependencies,
            # with rounds left: the next round is its revision, not the end.
            entry.update(state="done", next_round=e.next_round, failures=list(e.failures),
                         findings=list(e.findings), detail=calm(e.instructions, 600),
                         candidate_id=e.candidate_id or branch_to_candidate.get(e.branch, ""))
        elif isinstance(e, events.AcceptanceTestsRepaired):
            # The test engineer's one correction turn: which tests, why they were
            # sent, the criteria they name (unchanged), or why it was refused.
            entry.update(state="done", role="test_engineer", fixed=list(e.fixed),
                         rejected=e.rejected, at_gate=e.at_gate,
                         corrections=[{k: c.get(k) for k in ("test", "kind", "why", "criteria",
                                                             "changed", "base_after")}
                                      for c in e.corrections if isinstance(c, dict)])
        elif isinstance(e, events.AcceptanceTestsSentBack):
            # The test engineer's tests, read by fixed rules, sent back once:
            # why, by criterion (harness.decide.test_first).
            entry.update(state="done", role="test_engineer", **sent_back_words(e))
        elif isinstance(e, events.SelectionRefused):
            entry.update(state="failed", detail=e.detail[:300])
        elif isinstance(e, events.CandidateSelected):
            # A failed coordinator call is a fallback, and shown as one.
            entry.update(basis=e.basis, detail=e.detail[:300],
                         state="interrupted" if e.basis == "fallback" else "done")
        elif isinstance(e, events.CoordinatorConcern):
            entry.update(detail=e.concern[:300], state="interrupted")
        elif isinstance(e, events.RunInterrupted):
            if any(isinstance(x, events.TicketOutcome) and x.status == "interrupted"
                   for x in audit_list):
                # The outcome's row already says the run was stopped: one row.
                continue
            entry.update(state="stopped")
        else:
            entry.update(state="done")
        out.append(entry)
    # A loop's decisions, checkpoints, sessions, handoffs and restores,
    # in words built from each record; a run of measurements is one entry.
    from harness.ui import context_view

    out.extend(context_view.timeline_entries(audit_list))
    out.extend(_publication_entries(publication, run_dir))
    out.extend(_revision_entries(audit_list, run_dir))
    out.extend(_board_entries(run_dir))
    out.extend(_interruption_entries(run_dir))
    tail = _execution_entries(out, execution)
    out.sort(key=lambda x: (x.pop("sort_at", None) or x["start"] or "",
                            0 if x["kind"] == "event" else 1))
    _concurrent(out)
    return out + tail


# Returns the shared board's typed posts as ordinary Activity entries, across run lineage.
def _board_entries(run_dir: Path | None) -> list[dict]:
    if run_dir is None:
        return []
    from harness.record import board

    return [{"id": p["id"], "kind": "board", "state": "done", "start": p["at"], "end": p["at"],
             "round": 0, "candidate_id": "", "builder_id": "", "role": p["author"],
             "board_kind": p["kind"], "text": p["text"], "data": p.get("data"),
             "artifact": p.get("artifact") or "", "step": p["step"]}
            for p in board.listing(run_dir)]


# Returns notices, requests and their decisions as ordinary Activity entries.
def _interruption_entries(run_dir: Path | None) -> list[dict]:
    if run_dir is None:
        return []
    from harness.record import interruptions

    waiting = {r["request_id"] for r in interruptions.pending(run_dir)}
    out = []
    for rec in interruptions.history(run_dir):
        event = rec.get("event")
        if event not in ("person_notice", "person_request", "person_decision"):
            continue
        rid = str(rec.get("id") or rec.get("request_id") or rec.get("decision_id") or "")
        text = (rec.get("text") if event == "person_notice" else rec.get("question")
                if event == "person_request" else rec.get("answer") or rec.get("action"))
        out.append({"id": rid, "kind": "interruption",
                    "state": "waiting" if rid in waiting else "done",
                    "start": rec.get("at") or "", "end": rec.get("at") or "",
                    "round": 0, "candidate_id": "", "builder_id": "",
                    "role": rec.get("agent") or rec.get("by") or "person",
                    "interruption_kind": event.removeprefix("person_"), "level": rec.get("level") or "",
                    "text": str(text or ""), "details": rec.get("details"),
                    "approval_kind": rec.get("approval_kind") or ""})
    return out


# Returns the Activity entries of a run's Git work: each step its publication record holds
# (harness.github.record.journal_entries: prepared, pushed, pull request opened, refused,
# failed, tried again, marked ready, merged, declined) at the time it recorded, then the
# operation running now (from the time it was authorized) or a stop the record shows no
# failure for. An entry whose record has no time shows none; it is placed after the step
# before it ("sort_at", removed when sorted). Without run_dir (or a readable record), the
# publication state alone as one entry, with no time.
# Inputs: publication is harness.github.record.publication_state()'s answer.
def _publication_entries(publication: dict, run_dir: Path | None) -> list[dict]:
    from harness.github import record

    state = publication.get("state")
    # Decisions that sent nothing (changes requested, a revision started, rejected) are
    # entries of a record that published nothing too.
    decided = (publication.get("approval") or {}).get("state") in ("changes_requested",
                                                                   "rejected")
    if state not in ("published", "pushed", "prepared", "failed", "in_progress") and not decided:
        return []
    try:
        records = record.read_publication(run_dir.name) if run_dir is not None else []
    except (OSError, ValueError):
        records = []
    steps = record.journal_entries(records)
    if state not in ("published", "pushed", "prepared", "failed", "in_progress"):
        steps = [s for s in steps if s["step"] in _DECISION_STEPS]
    # The feedback and reason as recorded, beside the entry of the decision (by time).
    said = {(str(r.get("ts") or ""), r.get("event")): str(r.get("feedback") or r.get("reason") or "")
            for r in records if r.get("event") in ("changes_requested", "rejected")}
    out, last = [], ""

    # Appends one entry; one with no recorded time sorts just after the last timed one.
    def entry(n, st, start, words, **extra):
        nonlocal last
        last = start or last
        out.append({"id": f"publication:{n}", "kind": "publication", "state": st,
                    "start": start, "sort_at": start or (last + "~" if last else "~"),
                    "end": "", "round": 0, "candidate_id": "", "builder_id": "", "role": "",
                    "pr_number": extra.pop("pr_number", publication.get("pr_number")),
                    "git_state": extra.pop("git_state", publication.get("git_state")),
                    "words": words, "error": "", "recovery": "", **extra})

    for n, s in enumerate(steps):
        entry(n, s["state"], s["ts"], s["words"], step=s["step"], pr_number=s["pr_number"],
              git_state=s["git_state"], error=s["error"], recovery=s["recovery"],
              operation=s["operation"],
              **({"feedback": said.get((s["ts"], s["step"]), "")[:2000]}
                 if s["step"] in ("changes_requested", "rejected") else {}))
    if state not in ("published", "pushed", "prepared", "failed", "in_progress"):
        return out
    if state == "in_progress":
        # Running now: since its authorization was recorded.
        auth = next((r for r in reversed(records) if r.get("event") == "authorized"), {})
        entry(len(out), "running", str(auth.get("ts") or ""),
              str(publication.get("words") or ""), step="running")
    elif state == "failed" and not (steps and steps[-1]["state"] == "failed"):
        # A stop with no failure recorded (the publisher ended mid-way), or a record that
        # cannot be read: said as the state says it, with no time (none was recorded).
        err = str(publication.get("error") or "")
        entry(len(out), "failed", "", err[:1].upper() + err[1:], step="stopped", error=err,
              recovery=publication.get("recovery", ""))
    elif not steps:
        entry(0, "done", "", str(publication.get("words") or ""))
    return out


# The publication record's decision steps that sent nothing to GitHub (journal_entries).
_DECISION_STEPS = ("changes_requested", "revision_started", "rejected")
# At most this many items of each list of a revision plan are named in its Activity entry.
_PLAN_ITEMS = 3


# Returns: The items xs of a revision plan list in one short phrase ("a; b; c and 2 more").
def _plan_list(xs) -> str:
    items = [calm(str(x), 90) for x in (xs or []) if str(x).strip()]
    head = "; ".join(items[:_PLAN_ITEMS])
    return head + (f" and {len(items) - _PLAN_ITEMS} more" if len(items) > _PLAN_ITEMS else "")


# Returns: A revision plan (harness.agents.schemas.RevisionPlanOut) in one compact line: what
#   must change, what stays, the tests to update and to run again.
def plan_words(plan: dict) -> str:
    parts = [(label, _plan_list(plan.get(key))) for label, key in (
        ("change", "must_change"), ("keep", "must_stay_unchanged"),
        ("update tests", "tests_to_update"), ("run again", "tests_to_rerun"))]
    return " · ".join(f"{label}: {text}" for label, text in parts if text)


# Returns the Activity entries of a revision, in words built from its records (kind
#   "revision", with "event", "words", "state", "feedback" and "plan" where they apply):
#   for the run revised, the Task Planner's revision plan, its refusal or failure, and a
#   revision that did not start (its revision journal, harness.record.revision); for a
#   revision run, the revision it makes from which candidate with the feedback, its plan, and
#   the baseline commit checked in the working copy (its audit records). The decisions
#   themselves (changes requested, revision started, rejected) are the publication record's
#   entries (_publication_entries). Nothing here is a Git step.
def _revision_entries(audit_list: list, run_dir: Path | None) -> list[dict]:
    from harness.record import revision

    out: list[dict] = []

    # Appends one entry.
    def entry(n, ev, start, state, words, **extra):
        out.append({"id": f"revision:{ev}:{n}", "kind": "revision", "event": ev, "state": state,
                    "start": start, "end": "", "round": 0, "candidate_id": "",
                    "builder_id": "", "role": "", "words": words, **extra})

    rows: list[dict] = []
    if run_dir is not None:
        with contextlib.suppress(OSError, ValueError):
            rows = revision.read(run_dir)
    for n, r in enumerate(rows):
        ev, ts = r.get("event"), str(r.get("ts") or "")
        # The number a person is shown: the first revision asked for is Revision 1.
        rv = revision.shown_number(r.get("revision"))
        num = f" {rv}" if rv else ""
        if ev == "revision_planned":
            plan = r.get("plan") if isinstance(r.get("plan"), dict) else {}
            entry(n, ev, ts, "done", f"The Task Planner planned Revision{num}"
                  + (": " + plan_words(plan) if plan_words(plan) else ""), plan=plan,
                  role="spec")
        elif ev == "revision_plan_failed":
            entry(n, ev, ts, "failed", "The Task Planner did not plan the revision: "
                  + (calm(str(r.get("error") or ""), 300) or "no plan was recorded"), role="spec")
        elif ev == "revision_not_started":
            entry(n, ev, ts, "warning" if r.get("kind") == "budget" else "failed",
                  "The revision did not start: " + (calm(str(r.get("error") or ""), 300)
                                                   or "no reason was recorded"))
    for i, e in enumerate(audit_list):
        if isinstance(e, events.RevisionStarted):
            b = e.baseline or {}
            entry(i, e.EVENT, e.ts.isoformat(), "done",
                  f"Revision {revision.shown_number(e.revision)} started from candidate "
                  f"{str(b.get('commit') or '')[:12] or 'unknown'} of run {e.parent_run_id}, "
                  "with your requested changes", feedback=e.feedback[:2000],
                  parent_run_id=e.parent_run_id, candidate_id=str(b.get("candidate_id") or ""))
        elif isinstance(e, events.RevisionPlanned):
            entry(i, e.EVENT, e.ts.isoformat(), "done", f"The Task Planner planned Revision "
                  f"{revision.shown_number(e.revision)}" + (": " + plan_words(e.plan) if plan_words(e.plan) else ""),
                  plan=e.plan, role="spec")
        elif isinstance(e, events.RevisionBaseline):
            entry(i, e.EVENT, e.ts.isoformat(), "done" if e.verified else "failed",
                  (f"The revision starts from commit {e.commit[:12]}, checked in the working copy"
                   if e.verified else "The revision's starting commit was not found as reviewed: "
                   + calm(e.detail, 300)), candidate_id=e.candidate_id)
    return out


# How an ending that is not a success reads in Activity, by the state the
# run is left in (harness.record.operations.STATE_OF_STATUS): never the
# green "done" of a success.
_ENDING_STATE = {"stopped": "stopped", "blocked": "blocked", "failed": "failed"}
# Endings left "stopped" that wait for the person rather than ended by a stop.
_PAUSED_ENDINGS = ("paused_scope", "paused_budget", "paused_limit", "paused_by_owner",
                   "escalated_request_bound", "escalated_deadline")


# Returns: The round_admission that refused the round a budget stop `stop` (audit[at]) ended:
#   the last one before it, for the same round and not admitted; else None.
def _round_refused(audit: Sequence, at: int, stop) -> Any:
    last = next((audit[j] for j in range(at - 1, -1, -1)
                 if isinstance(audit[j], events.RoundAdmission)), None)
    if last is None or last.admitted or int(last.round) != int(stop.round or last.round):
        return None
    return last


# Returns the Activity state of a run's ticket_outcome: "warning" for a report that is
# not a clean result or a loop below its target, "paused" for a pause with the work
# saved, "done" for a success, else the run's own state (stopped, blocked, failed).
def _ending_state(status: str, ended: dict | None) -> str:
    from harness.record import operations

    if (ended and ended.get("report")) or status == "target_unmet":
        return "warning"
    if status in _PAUSED_ENDINGS:
        return "paused"
    st = operations.STATE_OF_STATUS.get(status)
    return "done" if st in (None, operations.COMPLETED) else _ENDING_STATE.get(st, "warning")


# Returns a finished agent's Activity state from what its result recorded: the
# specialist's state, "warning" for an answer Haskap did not accept or a dependency
# check that could not complete, "failed" for a dependency check that did not approve,
# else "done".
def _finished_state(result: dict) -> str:
    sp = result.get("specialist")
    if sp:
        return {"completed": "done"}.get(sp["state"], sp["state"])
    if result.get("rejected") or result.get("action") == "cannot_decide" \
            or result.get("approaches") == 0 or result.get("invalid"):
        return "warning"           # an answer Haskap did not accept is no block and no pass
    if result.get("outcome") == "incomplete":
        return "warning"           # the dependency check could not complete: not a refusal
    if result.get("approved") is False:
        return "failed"            # the dependency check did not approve
    return "done"


# Returns an acceptance_tests_sent_back record as the page shows it: the problems the
# fixed rules found by criterion, those that name no criterion, the attempt, and a
# short detail (lists and texts capped).
def sent_back_words(e) -> dict:
    criteria = [{"id": str(c.get("id") or ""), "status": str(c.get("status") or ""),
                 "note": str(c.get("note") or "")[:300],
                 "tests": [str(t) for t in (c.get("tests") or [])][:6],
                 "problems": [str(p)[:400] for p in (c.get("problems") or [])][:6]}
                for c in e.criteria]
    return {"criteria": criteria, "problems": [str(p)[:400] for p in e.problems][:30],
            "general": [str(p)[:400] for p in e.general][:10], "attempt": e.attempt,
            "detail": calm("; ".join(e.problems[:3]), 600)}


# Returns what one call of the test engineer came to: sent back by the fixed rules,
# the correction it was asked for, a send-back known only from "revised", or tests not
# used ("rejected").
def _test_design_result(a: dict, sent_back: list, written, starts: Sequence[str] = ()) -> dict:
    start, end = a.get("first_ts") or "", (a.get("last_ts") or "") if a.get("ended") else ""
    out: dict = {}
    for e in sent_back:
        at = e.ts.isoformat()
        if end and end <= at and not out.get("sent_back"):
            out["sent_back"] = len(e.criteria) or len(e.problems)
        elif start and start >= at:
            out["correction"] = True
            out["corrects"] = len(e.criteria) or len(e.problems)
    if not sent_back and written is not None and written.revised and len(starts) >= 2:
        # A record without ``acceptance_tests_sent_back``: that a send-back
        # happened (``revised``) is known, why is not.
        if start == starts[-1]:
            out["correction"] = True
        elif start == starts[-2]:
            out["sent_back_unrecorded"] = True
    if written is not None and written.rejected and not out.get("sent_back"):
        out["rejected"] = calm(written.rejected, 300)
    return out


# The stages a recorded skip is shown for in Activity, by name.
_SKIP_SAID = {"compare": "Research", "dependency_check": "Dependency check",
              "acceptance": "Browser acceptance",
              "inspection": "Visual inspection", "synthesize": "Coordinator",
              "escalate": "Escalation summary", "document": "Documentation"}


# Adds, from the execution model, the operation a Haskap fault interrupted when the
# record holds no entry for it (appended to out).
# Returns: for a finished run, the work the stop left undone as one "not_reached" entry
#   for the end of the timeline; [] when there is none or the run is live.
def _execution_entries(out: list[dict], execution: dict | None) -> list[dict]:
    if not execution:
        return []
    run = execution.get("run") or {}
    fault = run.get("fault")
    ids = {o["id"] for o in out}
    if fault and fault.get("execution") and fault["execution"] not in ids:
        x = next((y for y in execution.get("executions") or [] if y["id"] == fault["execution"]), {})
        at = _before(fault.get("at") or "")
        out.append({"id": fault["execution"], "kind": "check" if x.get("kind") == "check" else "agent",
                    "check": x.get("check", ""), "role": x.get("role", ""),
                    "round": int(x.get("round") or 0), "candidate_id": x.get("candidate_id", ""),
                    "builder_id": x.get("builder_id", ""), "start": at, "end": "",
                    "state": "interrupted", "outcome": "", "detail": "", "duration_ms": None,
                    "inferred": not fault.get("exact"), "basis": fault.get("basis", ""),
                    "where": fault.get("operation_label", "")})
    left = execution.get("incomplete") or []
    if not left or run.get("live"):
        return []
    ends = [o["end"] or o["start"] for o in out if o.get("start")]
    # Last: after everything that happened, what did not.
    return [{"id": "event:not_reached", "kind": "event", "event": "not_reached",
                    "start": max(ends) if ends else "", "end": "", "round": 0,
                    "candidate_id": "", "builder_id": "", "role": "", "state": "skipped",
                    # Left undone by a pause, said so (harness.ui.pause_words).
                    "paused": pause_words.is_pause(run.get("status") or ""),
                    "steps": [{"round": x["round"], "label": x["label"], "state": x["state"],
                               "step": x["step"]} for x in left]}]


# Returns a moment one microsecond before iso (iso itself when it is not a valid time).
def _before(iso: str) -> str:
    from datetime import datetime, timedelta

    try:
        return (datetime.fromisoformat(iso) - timedelta(microseconds=1)).isoformat()
    except (TypeError, ValueError):
        return iso


# Sets on each agent entry "alongside": the other agent entries (helpers left out) whose
# time overlaps its own.
# Side effects: Changes out in place.
def _concurrent(out: list[dict]) -> None:
    work = [o for o in out if o["kind"] == "agent" and o.get("start")]
    for o in work:
        end = o.get("end") or "9999"
        o["alongside"] = [p["id"] for p in work if p is not o and p["start"] < end
                          and (p.get("end") or "9999") > o["start"]
                          and p.get("role") != "helper"]


# Builds the run page's story of a run: candidates, rounds, outcome summary, repair
# baselines, the candidate in focus, milestones and the timeline.
# Inputs: view is the reader's run view, audit its events and agents its agent records;
#   execution and run_dir add what only the execution model and the run's files say.
# Returns: {"candidates", "rounds", "summary", "baselines", "focus", "milestones",
#   "timeline"}. A loop's summary carries the loop's own words
#   instead of its builds' candidates.
def build(view, audit, agents: dict, live: bool, status: str, publication: dict,
          run_state: str, execution: dict | None = None, run_dir: Path | None = None) -> dict:
    checks = _checks(audit, run_dir)
    outputs = {(a["role"], a["builder_id"], a["round"]): a["output"] for a in agents.values()}
    cands = candidates(view, audit, checks, outputs, agents, execution, run_dir)
    stops = [e for e in audit if isinstance(e, events.BudgetExceeded)]
    summary = outcome_summary(status, cands, stops[-1].stage if stops else "", run_dir)
    ended = [e for e in audit if isinstance(e, events.LoopOutcome)]
    if not ended and any(isinstance(e, events.LoopStarted | events.LoopDecision) for e in audit):
        # A loop not ended here (paused, stopped, resumed later): its builds' own
        # checks are not its verdict either.
        summary = {**summary, "candidates": []}
    if ended:
        # A loop's verdict is its recorded outcome, not its builds' own checks
        # (a report loop's research code may have no tests at all).
        from harness.ui import context_view

        summary = {**summary, "candidates": [], "loop": context_view.activity_words(
            ended[-1], previous=[e for e in audit if isinstance(e, events.Measurement)],
            run_dir=run_dir)}
    return {"candidates": cands, "rounds": rounds(view, cands, outputs),
            "summary": summary,
            "baselines": [{"round": e.round, "candidate_id": e.candidate_id, "commit": e.commit,
                           "chosen_by": e.chosen_by, "detail": e.detail}
                          for e in audit if isinstance(e, events.RepairBaseline)],
            "focus": focus_key(cands),
            "milestones": milestones(view, audit, agents, live, status, publication, run_state,
                                     held=_held(run_dir, live)),
            "timeline": timeline(audit, agents, checks, publication, execution, run_dir)}
