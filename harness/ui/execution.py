# harness/ui/execution.py
# Purpose: Builds one execution model of a run (plan, rounds, stages, executions, fault) for every run view.
# Used by: harness.ui.reader, harness.ui.story, harness.ui.run_graph, harness.ui.context_view,
#   harness.ui.troubleshooting, and 3 other modules.
#
# One account of a run's execution: the approved plan and what the records say
# happened, for every place the run page shows it. Graph (harness.ui.run_graph),
# Activity and Review (harness.ui.story, through reader.live_view), the run header and
# Troubleshooting all read this, so they cannot disagree about the run's terminal state
# and why it stopped, which round and candidate every execution belongs to, which
# stages ran and how each ended (completion kept apart from outcome: a reviewer that
# finished and blocked is "blocked"; a specialist is as its recorded result says), and
# what the stop left undone.
# States are evidence-backed (STATES): "skipped" only where the run recorded a
# stage_skipped for that stage (its condition is the reason shown); a step that started
# and has no end on a run that is over is "interrupted"; one with no start is
# "not_reached".
# A Haskap fault (a run_failed whose outcome is not an agent failure, a request bound, a
# budget stop or a refusal) is placed on the operation it interrupted: one recorded as
# started without an end, or the last one that failed with the same error. For an
# operation that recorded no start, it is placed on the operation a temporary copy named
# in the error identifies, said to be inferred. When nothing identifies it, it is placed
# nowhere and a sentence says so. Read only: it reads the run's files and returns a dict.

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from harness.record import events, taken_up_candidate
from harness.ui import specialist_scope

STATES = ("planned", "running", "waiting", "completed", "blocked", "failed", "warning", "paused",
          "interrupted", "not_reached", "skipped", "not_applicable")
STATE_LABEL = {
    "planned": "Planned", "running": "Running", "waiting": "Waiting",
    "completed": "Completed", "blocked": "Finished: blocked", "failed": "Failed",
    "warning": "Finished: not a pass",
    "paused": "Paused, work saved", "interrupted": "Interrupted",
    "not_reached": "Not reached", "skipped": "Skipped",
    # Your approval on a historical record: it cannot be approved, so it is not waiting.
    "not_applicable": "Not applicable",
}

# Each role's step in the plan (the step ids of harness.workflow.definition).
ROLE_STEP = {"spec": "ticket", "planner": "ticket", "rnd_compare": "compare",
             "test_engineer": "test_design", "builder": "build",
             "browser_acceptance": "acceptance", "visual_inspector": "inspection",
             "security_reviewer": "review", "architecture_reviewer": "review",
             "synthesizer": "decide", "dependency_check": "deps", "escalation": "escalate",
             "documentation": "document"}
# Each deterministic check's step.
CHECK_STEP = {"tests": "checks", "efficacy": "checks", "evidence_rerun": "review",
              "acceptance_tests": "acceptance", "app_launch": "acceptance"}
# A ``stage_skipped`` stage as the step it skips.
SKIP_STEP = {"acceptance": "acceptance", "inspection": "inspection", "synthesize": "decide",
             "dependency_check": "deps", "escalate": "escalate", "compare": "compare",
             "review": "review", "test_design": "test_design"}
STEP_LABEL = {
    "ticket": "Task check", "compare": "Research", "research": "Research",
    "test_design": "Acceptance tests written", "build": "Build", "checks": "Tests and checks",
    "acceptance": "Acceptance", "inspection": "Visual inspection", "review": "Review",
    "decide": "Coordinator", "deps": "Dependency check", "gate": "Final checks",
    "escalate": "Escalation summary", "approve": "Your approval",
    # An investigation's and a loop's own steps (harness.workflow.definition).
    "app": "Application started", "report": "Report written", "read": "You read the report",
    "loop": "Loop",
}
LOOP_STEPS = ("build", "checks", "acceptance", "inspection", "review", "decide")
# The order of the steps after the rounds (escalation has no step of its own).
AFTER_STEPS = ("deps", "gate", "escalate", "approve")
CHECK_LABEL = {"tests": "Tests", "efficacy": "Regression check",
               "evidence_rerun": "Evidence re-run",
               "acceptance_tests": "Acceptance tests on a copy",
               "app_launch": "Application start"}
_CHECK_FAILED = ("failed", "error", "unverified", "could_not_run")

# The specialists whose result is a ``specialist_checked`` record of its own
# (harness.specialists.runners): finishing is not passing. Their outcome, said
# in the Review card's words, and the state it puts the finished agent in.
SPECIALIST_ROLES = ("browser_acceptance", "visual_inspector")
SPECIALIST_WORD = {"passed": "Passed", "failed": "Failed", "incomplete": "Could not complete",
                   "inconclusive": "Not reproduced", "reported": "Reported", "not_run": "Not run"}


# Returns (state, word) of a finished specialist from its recorded result: passed or
# reported is "completed"; a failure that blocks (blocking, or authority "blocking") is
# "failed"; an advisory failure, a check that could not complete and one that did not
# reproduce are "warning", never a pass.
def specialist_state(outcome: str, blocking: bool, authority: str = "") -> tuple[str, str]:
    outcome = _s(outcome)
    word = SPECIALIST_WORD.get(outcome, " ".join(outcome.split("_")).capitalize())
    if outcome in ("passed", "reported"):
        return "completed", word
    if outcome == "failed" and (blocking or authority == "blocking"):
        return "failed", word
    if outcome == "failed":
        return "warning", word + " (advisory)"
    return "warning", word


# Returns one specialist_checked record as the result its agent's entry shows: outcome,
# state and word (specialist_state), assertion counts (withdrawn ones not counted), what
# it checked ("scope") and its baseline line.
def specialist_result(e: Any) -> dict:
    state, word = specialist_state(_s(e.outcome), bool(e.blocking), _s(e.authority))
    # Withdrawn by their author: not counted, never failed (harness.ui.check_words).
    counted = [a for a in e.assertions or [] if not a.get("withdrawn")]
    failed = [a for a in counted if not a.get("passed")]
    return {"outcome": _s(e.outcome), "state": state, "word": word, "blocking": bool(e.blocking),
            "authority": _s(e.authority), "summary": _s(e.summary)[:400],
            "label": _s(e.label), "assertions": len(counted),
            "failed_assertions": len(failed), "reproduced": e.reproduced,
            "withdrawn": len(e.assertions or []) - len(counted),
            "round": int(e.round or 0), "candidate_id": _s(e.candidate_id), "ts": _ts(e),
            # What it checked or was shown (harness.ui.specialist_scope).
            "scope": specialist_scope.of(_s(e.role), e.assertions, getattr(e, "answer", None),
                                         e.screenshots),
            # Its failures replayed on the original code, in a few words: information
            # beside the result, never the result (harness.specialists.baseline).
            "baseline": _baseline_line(getattr(e, "baseline", None))}


# Returns the baseline replay line for a specialist record (harness.specialists.baseline.line).
def _baseline_line(record) -> str:
    from harness.specialists import baseline

    return baseline.line(record if isinstance(record, dict) else {})


# Returns the result recorded for one call of a specialist: specialist_result of the
# first specialist_checked of its role, round and candidate at or after the call's
# start; None when there is none or role is not a specialist role.
def specialist_of(audit: list, role: str, rnd: int, candidate_id: str, start: str) -> dict | None:
    if role not in SPECIALIST_ROLES:
        return None
    for e in audit:
        if (isinstance(e, events.SpecialistChecked) and _s(e.role) == role
                and int(e.round or 0) == int(rnd or 0) and _s(e.candidate_id) == _s(candidate_id)
                and (not start or _ts(e) >= start)):
            return specialist_result(e)
    return None


# Returns [(index, record, origin run id)] for each specialist result no call of this
# run made (kept on resume; origin is "" when no resume_take_up names it).
def uncalled_specialists(audit: Sequence[Any]) -> list[tuple[int, Any, str]]:
    called = {(_s(e.role), int(e.round or 0), _s(e.candidate_id)) for e in audit
              if isinstance(e, events.RoleStarted) and _s(e.role) in SPECIALIST_ROLES}
    took = {(_s(getattr(e, "agent_role", "")), int(getattr(e, "round", 0) or 0),
             _s(getattr(e, "candidate_id", ""))): _s(getattr(e, "origin_run_id", ""))
            for e in audit if _s(getattr(e, "EVENT", "")) == "resume_take_up"
            and _s(getattr(e, "kind", "")) == "check"}
    return [(i, e, took.get((_s(e.role), int(e.round or 0), _s(e.candidate_id)), ""))
            for i, e in enumerate(audit) if isinstance(e, events.SpecialistChecked)
            and _s(e.role) in SPECIALIST_ROLES
            and (_s(e.role), int(e.round or 0), _s(e.candidate_id)) not in called]


REVIEW_ROLES = ("security_reviewer", "architecture_reviewer")


# Returns [(index, record)] for each reviewer verdict no call of this run made (its
# review step in its round is that verdict, never "not reached").
def uncalled_verdicts(audit: Sequence[Any]) -> list[tuple[int, Any]]:
    called = {(_s(e.role), int(e.round or 0), _s(e.candidate_id)) for e in audit
              if isinstance(e, events.RoleStarted) and _s(e.role) in REVIEW_ROLES}
    return [(i, e) for i, e in enumerate(audit) if isinstance(e, events.Verdict)
            and _s(e.role) in REVIEW_ROLES
            and (_s(e.role), int(e.round or 0), _s(e.candidate_id)) not in called]


# Returns a finished check's state from its outcome: an evidence re-run is always
# "completed"; exempted or not_required is "skipped"; not_reached stays "not_reached";
# acceptance tests that raised are "interrupted"; a failure, or a suite that collected
# nothing, is "failed"; an application that does not start on the base revision
# ("environment") is "warning"; anything else is "completed".
def check_state(check: str, outcome: str) -> str:
    if check == "evidence_rerun":
        return "completed"         # a re-run's outcome is evidence, never a failure
    if outcome in ("exempted", "not_required"):
        return "skipped"           # Haskap recorded why it did not apply: neither pass nor failure
    if outcome == "not_reached":
        return "not_reached"       # its build was cut short by a pause (harness.ui.pause_words)
    if check == "acceptance_tests" and outcome == "error":
        return "interrupted"       # it raised: the operation did not complete
    if outcome in _CHECK_FAILED or (check == "tests" and outcome == "collected_nothing"):
        return "failed"
    if check == "app_launch" and outcome == "environment":
        return "warning"
    return "completed"

# Temporary trees Haskap makes for one operation each, by the prefix their
# names start with (harness.specialists.engine, harness.decide.completeness):
# a fault whose words name one happened in that operation.
ACCEPTANCE_COPY_PREFIX = "haskap-acceptance-"
COMPLETENESS_COPY_PREFIX = "haskap-completeness-"
_COPY_OPERATION = {ACCEPTANCE_COPY_PREFIX: ("acceptance_tests", "acceptance"),
                   COMPLETENESS_COPY_PREFIX: ("completeness", "gate")}

# How a recorded outcome reads as the run's state.
_RUN_STATE = {
    "awaiting_approval": "waiting", "spec_paused": "waiting",
    "ready_for_pr": "completed", "no_change_needed": "completed", "report_ready": "completed",
    "spec_ticket_written": "completed",
    "paused_limit": "paused", "paused_budget": "paused", "escalated_request_bound": "paused",
    "escalated_deadline": "paused",
    "interrupted": "stopped", "spec_interrupted": "stopped",
    "escalated_gate": "ended", "escalated_round_cap": "ended", "escalated_undecided": "ended",
    "escalated_no_valid_branch": "ended", "budget_exceeded": "paused",
}
_SYNTH_WORDS = {"select": "selected a change", "merge": "merged changes",
                "revise": "asked for another round", "cannot_decide": "could not decide"}


# Returns: An agent call's identity in its records: (role, builder id, candidate id, round),
#   and the agent step's slot when the call is a step's (two steps run at once are two
#   calls, never one started again).
def _call_identity(e) -> tuple:
    base = (e.role.value, e.builder_id or "", e.candidate_id or "", int(e.round or 0))
    return (*base, e.agent) if getattr(e, "agent", "") else base


# Returns v as a string (an enum's value when it is one; "" for None).
def _s(v: Any) -> str:
    return "" if v is None else str(getattr(v, "value", v))


# Returns an event's ts as ISO text ("" when it has none).
def _ts(e: Any) -> str:
    t = getattr(e, "ts", None)
    return t.isoformat() if isinstance(t, datetime) else _s(t)


# Returns the HH:MM of an ISO time where the viewer is (harness.ui.clock), or "" when it does
#   not parse.
def _clock(iso: str) -> str:
    from harness.ui import clock

    return clock.iso_clock(iso)


# Returns the states of a loop blueprint that judge a candidate (action "judge"), or
# {"verify", "final", "judge"} when the blueprint cannot be read.
def _judge_states(blueprint: str) -> frozenset[str]:
    try:
        from harness.workflow import blueprints

        loop = blueprints.blueprint(blueprint).loop
        return frozenset(k for k, st in loop.states.items() if st.action == "judge")
    except Exception:  # noqa: BLE001 - a retired or unknown blueprint
        return frozenset({"verify", "final", "judge"})


# A loop candidate row's recorded outcome (harness.loop.engine: the state's
# ``candidates``) as the page says it; pending (not yet judged) says nothing.
_ROW_VERDICT = {"verified": "loop_verified", "best": "loop_verified",
                "not better": "loop_not_selected", "rejected": "loop_not_selected",
                "demoted": "loop_not_selected", "kept": "loop_not_selected",
                # Diagnose and repair's reproduction (tests only): never offered.
                "reproduction": "loop_not_selected",
                "blocked": "loop_not_verified", "failed": "loop_not_verified",
                "disqualified": "loop_not_verified"}


# Reads the loop's own record of each candidate it built ({candidate id: {"outcome",
# "best", "why", "built_by", ...}}, ids "<candidate>-b<round>") from the latest readable
# state of each loop of the run and of the runs it continues (composition.latest_docs).
# A candidate an earlier loop verified and handed on keeps that loop's verdict with
# "handed_to"; a candidate a later loop built names "descends_from".
# Returns: the rows; {} for a run that is no loop or has none.
def loop_rows(run_dir: Path) -> dict[str, dict]:
    from harness.ui import composition

    out: dict[str, dict] = {}
    docs = composition.latest_docs(run_dir)
    for doc in docs:
        wf = doc.get("workflow") if isinstance(doc.get("workflow"), dict) else {}
        mine = _rows_of(doc)
        for cid, row in mine.items():
            c = row.pop("_row")
            if len(docs) > 1:
                row["composed"] = True
            adopted = c.get("adopted_from") if isinstance(c.get("adopted_from"), dict) else None
            if adopted:
                up = out.get(cid) or {"outcome": "verified", "best": False, "why": "",
                                      "built_by": _s(adopted.get("blueprint"))}
                out[cid] = {**up, "handed_to": _s(wf.get("blueprint"))}
                continue
            row["built_by"] = _s(wf.get("blueprint"))
            row["made_by"] = _maker(row["built_by"], row["agent"], run_dir)
            row["made_what"] = _made_what(row["agent"], run_dir)
            line = [x for x in c.get("lineage") or () if isinstance(x, dict)]
            if line:
                row["descends_from"] = {"candidate_id": _s(line[-1].get("candidate_id")),
                                        "blueprint": _s(line[-1].get("blueprint"))}
            out[cid] = row
    return out


# Returns who made a loop build: an agent step's agent name, else its label (agent
# "step-<id>", from run_dir's saved definition), else the title of the role of
# blueprint whose agent key it is (the Investigator of Computational scientific research)
# when that is not a builder slot (those are named by the run's builders, "Builder A"); ""
# otherwise.
def _maker(blueprint: str, agent: str, run_dir: Path | None = None) -> str:
    from harness.workflow import composed

    if agent.startswith(composed.SLOT_PREFIX) and run_dir is not None:
        # A step's agent by its name (the CAD Builder), as the Graph's card names it.
        step = _step_made(agent, run_dir)
        return str(step.get("agent_name") or step.get("label") or "")
    try:
        from harness.workflow import blueprints

        role = next((r for r in blueprints.blueprint(blueprint).roles if r.key == agent), None)
    except Exception:  # noqa: BLE001 - a retired or unknown blueprint: named as a builder
        return ""
    title = _s(getattr(role, "title", ""))
    return "" if not title or title.lower().startswith("builder") else title


# Returns: the step (of the run's saved agent steps) whose slot is agent, or {} when there is
#   none or the definition cannot be read.
def _step_made(agent: str, run_dir: Path) -> dict:
    from harness.workflow import composed

    try:
        from harness.workflow import definition as wfdef

        params = wfdef.load_saved(Path(run_dir)).get("parameters")
    except Exception:  # noqa: BLE001 - names only: named as a builder
        return {}
    return next((s for s in composed.steps_of(params) if composed.slot_id(str(s.get("id"))) == agent), {})


# Returns: what a candidate of agent is in words: "model" for a step that writes CAD source or a
#   CAD model, else "change".
def _made_what(agent: str, run_dir: Path | None) -> str:
    from harness.workflow import composed

    if not agent.startswith(composed.SLOT_PREFIX) or run_dir is None:
        return "change"
    kinds = {str(o.get("kind")) for o in _step_made(agent, run_dir).get("outputs") or ()
             if isinstance(o, dict)}
    return "model" if kinds & composed.CAD_KINDS else "change"


# Returns a candidate's place in a composed plan from its loop row, as the Review tab
# says it ({"built_by", "handed_to", "descends_from"} in words), or None when its run
# has one loop.
def workflow_of(row: dict | None) -> dict | None:
    if not row or not (row.get("composed") or row.get("handed_to") or row.get("descends_from")):
        return None
    from harness.ui import composition
    from harness.ui.context_view import _blueprint_name

    d = row.get("descends_from") or {}
    return {"built_by": _blueprint_name(_s(row.get("built_by"))),
            "handed_to": _blueprint_name(_s(row.get("handed_to"))) if row.get("handed_to") else "",
            "descends_from": composition.lineage_words([d]) if d else ""}


# Returns one loop's rows (see loop_rows) from its run state doc, each with its state
# row as "_row"; reproduction builds get outcome "reproduction" and their
# reproduction_result.
def _rows_of(doc: dict) -> dict[str, dict]:
    why = {}
    for a in doc.get("attempts") or ():
        if isinstance(a, dict) and a.get("candidate_id") and a.get("why"):
            # A "blocking findings: " that names none (the final checks had
            # failed): the empty clause is left out.
            said = _s(a["why"]).strip()
            if said.rstrip(": ") != "blocking findings":
                why[str(a["candidate_id"])] = said
    best = _s(((doc.get("artifacts") or {}).get("best") or {}).get("candidate_id"))
    # Diagnose and repair's reproduction builds (tests only, run on the
    # original version), also where the row is left pending: its tests
    # failing there is expected.
    facts = doc.get("facts") or {}
    repro = {_s(a.get("candidate_id")) for a in [facts.get("reproduction") or {},
                                                 *(facts.get("reproduction_attempts") or ())]
             if isinstance(a, dict) and a.get("candidate_id")}
    # What Haskap's check recorded of each reproduction (reproduction_result).
    checked = {_s(a.get("candidate_id")): a for a in facts.get("reproduction_attempts") or ()
               if isinstance(a, dict) and a.get("candidate_id")}
    out = {}
    for c in doc.get("candidates") or ():
        if not isinstance(c, dict) or not c.get("candidate_id"):
            continue
        cid, outcome = _s(c.get("candidate_id")), _s(c.get("outcome"))
        if cid in repro and outcome in ("", "pending"):
            outcome = "reproduction"
        out[cid] = {"outcome": outcome, "best": cid == best, "agent": _s(c.get("agent")),
                    "why": _s(c.get("why")) or why.get(cid, "") or (
                        "the reproduction, run on the original version"
                        if outcome == "reproduction" else ""), "_row": c}
        if outcome == "reproduction":
            res = out[cid]["reproduction"] = reproduction_result(checked.get(cid))
            if res["state"] == "refused" and "run on the original" in out[cid]["why"]:
                # Row words that say it ran there, for a reproduction that was
                # refused and never ran.
                out[cid]["why"] = f"the reproduction; refused: {res['why']}"
    return out


# Returns what Haskap's reproduction check recorded of one reproduction build
# (facts.reproduction_attempts): {"state", "measurement_id", "why"}, state being
# "reproduced" (Haskap's run on the original version recorded its tests failing),
# "refused" (never run, no measurement), "not_reproduced" or "pending" (nothing
# recorded). Never inferred from the build's own test run.
def reproduction_result(att: dict | None) -> dict:

    if not isinstance(att, dict):
        return {"state": "pending", "measurement_id": "", "why": ""}
    mid, why = _s(att.get("measurement_id")), _s(att.get("why"))
    if att.get("reproduced") and mid:
        state = "reproduced"
    elif not mid and att.get("refused"):
        state = "refused"
    else:
        state = "not_reproduced"
    return {"state": state, "measurement_id": mid, "why": why}


# Returns the reproduction build's tests and regression check as the run page says them,
# from reproduction_result only: {"tests": {...}, "regression": {...}}, each with
# "state" (passed, failed or skipped), "label", "detail" and sometimes "activity".
# "Failed as expected" is said only when Haskap's run recorded the failure.
def reproduction_said(result: dict | None) -> dict:
    r = result or {"state": "pending", "measurement_id": "", "why": ""}
    why = _s(r.get("why")).rstrip(".")
    if r["state"] == "reproduced":
        return {"tests": {"state": "passed",
                          "label": "The reproduction failed on the original version, as expected",
                          "detail": f"Haskap's run there (measurement {r['measurement_id']}) "
                                    "recorded its tests failing, as the defect makes them."},
                "regression": {"state": "skipped",
                               "label": "Regression check: not applicable to the reproduction",
                               "detail": "It adds tests only, on the original version."}}
    if r["state"] == "refused":
        # (Activity says the refusal itself once, from its finding.)
        return {"tests": {"state": "failed", "label": f"Reproduction refused: {why}",
                          "detail": "Haskap did not run it on the original version.",
                          "activity": "Tests on the reproduction build; it was refused, so "
                                      "Haskap never ran it on the original version"},
                "regression": {"state": "skipped",
                               "label": "Regression check: not run, the reproduction was refused",
                               "detail": ""}}
    if r["state"] == "not_reproduced":
        return {"tests": {"state": "failed",
                          "label": "Not reproduced" + (f": {why}" if why else ""),
                          "detail": (f"Measurement {r['measurement_id']}."
                                     if r.get("measurement_id") else ""),
                          "activity": "Tests on the reproduction build; Haskap's check did not "
                                      "see it fail on the original version"},
                "regression": {"state": "skipped",
                               "label": "Regression check: not run, nothing was reproduced",
                               "detail": ""}}
    return {"tests": {"state": "skipped",
                      "label": "The reproduction: Haskap's run on the original version is not "
                               "recorded yet", "detail": ""},
            "regression": {"state": "skipped",
                           "label": "Regression check: not run on a reproduction build",
                           "detail": "A reproduction adds tests only."}}


# Returns (state, words) of a loop row as a candidate's verdict (_ROW_VERDICT), or None
# for a pending row or the kept best.
def _row_verdict(row: dict) -> tuple[str, str] | None:
    state = _ROW_VERDICT.get(row["outcome"])
    if state is None or (row["outcome"] == "kept" and row["best"]):
        return None
    why = row["why"] or " ".join(row["outcome"].split("_"))
    if state == "loop_verified" and row.get("handed_to"):
        # Handed on: the later loop adopted this same build as its
        # first version; it was not built again.
        from harness.ui.context_view import _blueprint_name

        return state, (f"verified by {_blueprint_name(row.get('built_by', '')) or 'the loop'} and "
                       f"handed on to {_blueprint_name(row['handed_to'])}, which adopted this same "
                       "build as its first version")
    if state == "loop_verified":
        return state, "verified by the loop"
    if state == "loop_not_selected":
        return state, f"not selected by the loop: {why}"
    if not row["why"] and row["outcome"] == "failed":
        return state, "not verified by the loop"      # no reason recorded: none invented
    return state, f"not verified by the loop: {why}"


# Returns a loop build b's verdict as (state, words). When rows (loop_rows) holds the
# loop's own record of the candidate, that row decides; otherwise the loop's decisions
# after the build (before the next build) decide: "loop_verified" when a judge state
# decided "verified", "loop_not_verified" with the reason otherwise or for a non-else
# move that skipped judging. A report loop's build (its workflow has no judge state) that
# its row leaves pending, or no decision judged: "loop_measured" when Haskap measured it
# (_measured). A build left pending or unjudged that a later round's build followed:
# "loop_superseded" (_superseded). A row left pending by a loop that ended: the decisions
# decide, as without a row. None when the loop decided nothing about it.
def loop_verdict(audit: list, b, rows: dict[str, dict] | None = None) -> tuple[str, str] | None:
    lid = taken_up_candidate.loop_id(_s(b.candidate_id), int(b.round or 0))
    row = (rows or {}).get(lid)
    if row is not None:
        # The loop's own record of this candidate decides (a proposal the
        # loop measured and did not select reads "not selected"); a report
        # loop's research code, which no judge state decides, by what Haskap
        # measured on it.
        said = _row_verdict(row)
        if said is not None or row["outcome"] not in ("", "pending"):
            return said
        said = ((None if _judge_states(_s(row.get("built_by"))) else _measured(audit, lid))
                or _superseded(audit, b))
        if said is not None or not _ended_after(audit, b):
            return said
        # Left pending by a loop that has ended: its decisions after the build say why.
    i = next((k for k, e in enumerate(audit) if e is b), None)
    if i is None:
        return None
    after = []
    for e in audit[i + 1:]:
        if isinstance(e, events.Build | events.BuildAbstained):
            break
        if isinstance(e, events.LoopDecision):
            after.append(e)
    if not after:
        return _superseded(audit, b)

    # Returns a decision's reason after its "a -> b: " prefix.
    def why(d) -> str:                # its reason after "a -> b: "
        return _s(d.reason).split(": ", 1)[-1]
    first = after[0]
    judges = _judge_states(_s(first.blueprint))
    judged = next((d for d in after if d.from_state in judges), None)
    if judged is None:
        if _s(first.guard) not in ("else", ""):
            return "loop_not_verified", f"not judged: {why(first)}"
        return (None if judges else _measured(audit, lid)) or _superseded(audit, b)
    if _s(judged.guard).split(" ")[0] == "verified":
        return "loop_verified", f"verified by the loop's verdict in iteration {judged.iteration}"
    return "loop_not_verified", f"not verified by the loop's verdict: {why(judged)}"


# Returns ("loop_superseded", "superseded by round N: the loop built again after it") for a
# loop build b that a later round's build of the same loop followed (no loop ending between
# them), as a repeated step's earlier visits are; None otherwise.
def _superseded(audit: list, b) -> tuple[str, str] | None:
    i = next((k for k, e in enumerate(audit) if e is b), None)
    if i is None:
        return None
    for e in audit[i + 1:]:
        if isinstance(e, events.LoopOutcome):
            return None
        if isinstance(e, events.Build) and int(e.round or 0) > int(b.round or 0):
            return "loop_superseded", f"superseded by round {int(e.round)}: the loop built again after it"
    return None


# Tells whether a loop ending (LoopOutcome) was recorded after build b.
def _ended_after(audit: list, b) -> bool:
    i = next((k for k, e in enumerate(audit) if e is b), None)
    return i is not None and any(isinstance(e, events.LoopOutcome) for e in audit[i + 1:])


# Returns a report loop's build (loop id lid) as Haskap's measurements of it say:
# ("loop_measured", "measured by Haskap: N runs (purposes), all exited 0" or "K failed"), or
# None when Haskap measured nothing on it. Research code is measured, never judged as a change.
def _measured(audit: list, lid: str) -> tuple[str, str] | None:
    ms = [e for e in audit if isinstance(e, events.Measurement) and _s(e.candidate_id) == lid]
    if not ms:
        return None
    bad = sum(1 for m in ms if int(m.exit_code) != 0)
    purposes = ", ".join(dict.fromkeys(_s(m.purpose) for m in ms))
    return "loop_measured", (f"measured by Haskap: {len(ms)} run{'s' if len(ms) != 1 else ''} "
                             f"({purposes}), " + (f"{bad} failed" if bad else "all exited 0"))


# Returns "candidate-a" as "candidate A" ("the change" for an empty id).
def candidate_word(cid: str) -> str:
    cid = _s(cid)
    return ("candidate " + cid.removeprefix("candidate-").upper()) if cid else "the change"


# ------------------------------------------------------------------- the plan

# Lists the approved plan's steps in order, each {"id", "kind", "within", "slot",
# "label", "when", "required"}. "when" is the plan's run rule for a conditional step
# (the stack plan's own, or for a definition without a stack plan the build workflow's
# words), "" for a step that always runs. Without saved steps the build workflow's
# default steps are used; an escalation slot adds an "escalate" step.
def plan_steps(saved: dict | None) -> list[dict]:
    saved = saved or {}
    stack = ((saved.get("stack") or {}).get("plan") or {})
    steps = [s for s in stack.get("steps") or [] if isinstance(s, dict) and s.get("id")]
    stacked = bool(steps)
    if not steps:
        steps = [s for s in saved.get("steps") or [] if isinstance(s, dict) and s.get("id")]
    if not steps:
        from harness.workflow import definition as wf

        steps = [dict(s) for s in wf.STEPS]
    rules: dict[str, str] = {}
    if not stacked:
        with contextlib.suppress(Exception):
            from harness.workflow import presentation

            for sid, w in presentation.BUILD_STEPS.items():
                if callable(w):
                    w = w(1, {})
                if w and w[1]:
                    rules[sid] = w[1]
    parts = {sl.get("id"): sl.get("part") for sl in saved.get("slots") or [] if isinstance(sl, dict)}
    out = []
    for s in steps:
        sid = s["id"]
        when = _s(s.get("when")) if stacked else rules.get(sid, "")
        slot = _s(s.get("slot"))
        out.append({"id": sid, "kind": _s(s.get("kind")), "within": _s(s.get("within")),
                    "slot": slot, "label": STEP_LABEL.get(sid, _s(s.get("label")) or sid),
                    "when": when,
                    # A selected stage stays required, whatever its run rule.
                    "required": (parts.get(slot) != "conditional") if slot else True})
    slots = {sl.get("role"): sl for sl in saved.get("slots") or [] if isinstance(sl, dict)}
    if "escalation" in slots and not any(s["id"] == "escalate" for s in out):
        when = ""
        with contextlib.suppress(Exception):
            from harness.workflow import presentation

            when = presentation.BUILD_STEPS["escalate"][1] or ""
        out.append({"id": "escalate", "kind": "agent", "within": "", "slot": _s(
            slots["escalation"].get("id")), "label": STEP_LABEL["escalate"], "when": when,
            "required": slots["escalation"].get("part") != "conditional"})
    return out


# Returns each step's sort position in plan order; escalation sorts just after the
# final checks.
def _step_order(steps: list[dict]) -> dict[str, int]:
    order: dict[str, int] = {}
    for i, s in enumerate(steps):
        order[s["id"]] = i * 10
    if "escalate" in order and "gate" in order:
        order["escalate"] = order["gate"] + 5
    return order


# ---------------------------------------------------------------- the model

# One execution: an agent's invocation, a helper's work, a check or an operation (a dict).
class _Exec(dict):
    pass


# Builds the run's execution model.
# Inputs: view, audit, raw and saved are the run's view, typed and raw audit and saved
#   definition; a caller that already has them passes them to avoid a re-read. live
#   defaults to whether the view is running.
# Returns: {"schema", "run", "candidates", "fault", "plan", "rounds", "stages",
#   "skipped_roles", "round_skips", "executions", "incomplete", "states"}.
# Errors: through the reader functions when a record cannot be read.
def model(run_dir: Path, *, view=None, audit=None, raw=None, saved=None,
          live: bool | None = None) -> dict:
    from harness.ui import reader

    run_dir = Path(run_dir)
    if view is None:
        view = reader.build_view(run_dir)
    if audit is None:
        audit = reader.read_audit(run_dir)
    if raw is None:
        raw = reader._raw_audit(run_dir)
    if saved is None:
        saved = reader.reader_workflow(run_dir)
    return _Model(run_dir, view, list(audit), list(raw), saved,
                  bool(view.running) if live is None else live).build()


# Builds one run's execution model (model()). Holds the run's view, audit, saved
# definition, plan steps and order, and the executions found so far (execs, a list of
# _Exec dicts that later steps of build() refine in place).
class _Model:
    # Stores the inputs and derives the status, plan steps, rounds started and the fault record.
    def __init__(self, run_dir: Path, view, audit: list, raw: list[dict], saved: dict | None,
                 live: bool) -> None:
        self.run_dir, self.view, self.audit, self.raw = run_dir, view, audit, raw
        self.saved, self.live = saved, live
        self.status = "running" if live else (_s(view.decision.status) or "unknown")
        self.steps = plan_steps(saved)
        self.order = _step_order(self.steps)
        self.step_ids = {s["id"] for s in self.steps}
        self.execs: list[_Exec] = []
        self.skips: dict[tuple[int, str], str] = {}
        self.rounds_started = sorted({int(e.round or 0) for e in audit
                                      if isinstance(e, events.RoundStart)})
        self.current_round = self.rounds_started[-1] if self.rounds_started else 0
        self.fault_rec = self._fault_record()

    # Builds the model: agent, check and helper executions, recorded skips, the fault, the
    # stages, the rounds and the incomplete work.
    # Returns: the model dict (see model()).
    def build(self) -> dict:
        self._agents()
        self._checks()
        self._helpers()
        for e in self.audit:
            if isinstance(e, events.StageSkipped):
                step = SKIP_STEP.get(_s(e.stage), _s(e.stage))
                self.skips[(int(e.round or 0), step)] = _s(e.condition)
        fault = self._fault()
        stages = self._stages(fault)
        rounds = self._rounds(stages, fault)
        incomplete = [{"round": st["round"], "candidate_id": part.get("candidate_id", ""),
                       "step": st["step"], "label": part["label"], "state": part["state"],
                       "reason": part["reason"]}
                      for st in stages.values() if st["state"] in ("interrupted", "not_reached")
                      and not self.live for part in self._parts(st)]
        incomplete.sort(key=lambda x: (x["round"] or 999, self.order.get(x["step"], 999)))
        flat = []
        for r in rounds:
            for c in r["candidates"]:
                flat.append({**c, "not_reached": [
                    {"label": m["label"], "state": m["state"], "reason": m["reason"],
                     "step": m["step"]} for m in c["missing"] if m["state"] != "skipped"]})
        return {
            "schema": 1,
            "run": self._run(fault, incomplete),
            # Every candidate of every round, flat (the rounds hold the same),
            # with the work of its round the stop left undone.
            "candidates": flat,
            # The fault as the header says it: where (in words) and whether the
            # records establish it.
            "fault": ({**fault, "where": fault.get("operation_label", ""),
                       "established": bool(fault.get("exact"))} if fault else None),
            "plan": {"steps": self.steps,
                     "max_rounds": int(((self.saved or {}).get("parameters") or {}).get(
                         "max_rounds") or 0)},
            "rounds": rounds,
            "stages": stages,
            "skipped_roles": self._skipped_roles(),
            # Each role's recorded skip by round, whether or not it ran in
            # another round (a Graph round view says it skipped there).
            "round_skips": self._round_skips(),
            "executions": [dict(x) for x in self.execs],
            "incomplete": incomplete,
            "states": dict(STATE_LABEL),
        }

    # Returns {role: {round: recorded reason}} for each stage_skipped that names its role
    # and a round.
    def _round_skips(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for e in self.audit:
            if isinstance(e, events.StageSkipped) and e.role is not None and e.round:
                why = _s(e.condition)
                out.setdefault(_s(getattr(e.role, "value", e.role)), {})[str(int(e.round))] = (
                    why[:1].upper() + why[1:]).rstrip(".") + "."
        return out

    # Returns {role: {"reason", "rounds"}} for each role that never started and that the run
    # recorded as not applying (stage_skipped; for Documentation, also its rule evaluated as
    # not holding on every build when no skip is recorded).
    def _skipped_roles(self) -> dict[str, dict]:
        started = {x["role"] for x in self.execs if x["kind"] == "agent"}
        said: dict[str, list[tuple[int, str]]] = {}
        for e in self.audit:
            if isinstance(e, events.StageSkipped) and e.role is not None:
                said.setdefault(_s(getattr(e.role, "value", e.role)), []).append(
                    (int(e.round or 0), _s(e.condition)))
        rules = [e for e in self.audit if isinstance(e, events.DocumentationRule)]
        if "documentation" not in said and rules and not any(e.applies for e in rules):
            said["documentation"] = [(int(e.round or 0), "the documentation rule does not hold"
                                      + (f": {_s(e.detail)}" if _s(e.detail) else "")) for e in rules]
        out = {}
        for role, recs in said.items():
            if role in started or not recs:
                continue
            rounds = sorted({r for r, _ in recs if r})
            last = recs[-1][1]
            if len({c for _, c in recs}) > 1:
                last = (f"Skipped {len(recs)} times (round{'s' if len(rounds) > 1 else ''} "
                        f"{', '.join(map(str, rounds))}); the last time: {last}")
            elif len(rounds) > 1:
                last += f" (rounds {', '.join(map(str, rounds))})"
            out[role] = {"reason": last[:1].upper() + last[1:].rstrip(".") + ".", "rounds": rounds}
        return out

    # Adds one execution per agent call (role_started), ended by its role_ended, with its
    # state from the outcome and, where recorded, its verdict, specialist result,
    # coordinator decision or dependency check answer. A call started again before it ended
    # is marked "superseded"; an unfinished call on a run that is over is "interrupted"; a
    # reviewer answer recorded as review_invalid makes its call "not_accepted" (warning).
    # Side effects: Appends to and updates self.execs.
    def _agents(self) -> None:
        open_: dict[tuple, _Exec] = {}
        count: dict[tuple, int] = {}
        verdicts = {(int(e.round or 0), _s(e.candidate_id), e.role.value): e.verdict
                    for e in self.audit if isinstance(e, events.Verdict)}
        synth = {int(e.round or 0): e.action for e in self.audit if isinstance(e, events.Synthesis)}
        # A dependency check's call records no round: its answer's record does.
        from harness.ui import dependency_view

        dep_of = {id(self.audit[i]): rec for i, rec in dependency_view.bound(self.audit).items()}
        for e in self.audit:
            if isinstance(e, events.RoleStarted):
                ident = _call_identity(e)
                n = count.get(ident, 0)
                count[ident] = n + 1
                x = _Exec(id="agent:" + ":".join(str(v) for v in (*ident, n)), kind="agent",
                          role=ident[0], step=ROLE_STEP.get(ident[0], ""), builder_id=ident[1],
                          candidate_id=ident[2], round=ident[3], start=_ts(e), end="",
                          outcome="", state="running", completion="unfinished", parent=None,
                          detail="")
                if ident[0] == "helper":
                    x["kind"] = "helper_call"
                if id(e) in dep_of:
                    # Where it ran: the round and candidate whose revision it examined.
                    rec = dep_of[id(e)]
                    x["round"] = int(rec.round or 0)
                    x["candidate_id"] = x["candidate_id"] or _s(rec.candidate_id)
                    x["dependency"] = rec
                    # Between rounds (on a repair baseline), not at the final checks.
                    x["between_rounds"] = _s(rec.when) == "baseline"
                prev = open_.get(ident)
                if prev is not None and not prev["end"]:
                    prev["superseded"] = True
                open_[ident] = x
                self.execs.append(x)
            elif isinstance(e, events.RoleEnded):
                ident = _call_identity(e)
                x = open_.get(ident)
                if x is None:
                    continue
                x["end"], x["completion"] = _ts(e), "finished"
                x["outcome"] = _s(e.outcome)
                x["detail"] = _s(e.detail)[:600]
        for x in self.execs:
            if x["completion"] == "finished":
                oc = x["outcome"]
                x["state"] = {"ok": "completed", "replayed": "completed", "handed_off": "completed",
                              "paused": "paused", "interrupted": "interrupted"}.get(oc, "failed")
                v = verdicts.get((x["round"], x["candidate_id"], x["role"]))
                if x["state"] == "completed" and v is not None:
                    x["outcome"] = "blocked" if v == "block" else "passed"
                    if v == "block":
                        x["state"] = "blocked"
                sp = (specialist_of(self.audit, x["role"], x["round"], x["candidate_id"], x["start"])
                      if x["state"] == "completed" else None)
                if sp is not None:
                    # Finished is not passed: the result it recorded decides.
                    x["outcome"], x["state"], x["specialist"] = sp["outcome"], sp["state"], sp
                if x["role"] == "synthesizer" and x["state"] == "completed" and synth.get(x["round"]):
                    x["outcome"] = synth[x["round"]]
                    if x["outcome"] == "cannot_decide":
                        x["state"] = "warning"
                if x["role"] == "dependency_check" and x["state"] == "completed":
                    dep = x.pop("dependency", None)
                    if dep is not None:
                        # Could not complete is a warning, never a refusal of the change.
                        oc = dependency_view.outcome_of(dep)
                        x["outcome"] = "approved" if oc == "approved" else (
                            "incomplete" if oc == "incomplete" else "not_approved")
                        x["state"] = dependency_view.STATE[oc]
            elif not self.live:
                x["state"] = "interrupted"
            x.pop("dependency", None)
        # A reviewer's answer that was not a review (``review_invalid``): its
        # call is not accepted (a warning), never the round's verdict; the
        # same reading as Activity's (``story.timeline``).
        cand_of = {e.branch: e.candidate_id for e in self.audit if isinstance(e, events.Build)}
        for e in self.audit:
            if not isinstance(e, events.ReviewInvalid):
                continue
            at, cand = _ts(e), cand_of.get(e.branch)
            same = [x for x in self.execs if x["kind"] == "agent" and x["role"] == e.role.value
                    and int(x["round"] or 0) == int(e.round or 0)
                    and (not cand or not x["candidate_id"] or x["candidate_id"] == cand)]
            before = [x for x in same if (x["start"] or "") <= at]
            if before and (e.outcome != "retried" or any((x["start"] or "") > at for x in same)):
                x = max(before, key=lambda y: y["start"] or "")
                if x["completion"] == "finished":
                    x["outcome"], x["state"] = "not_accepted", "warning"

    # Adds the deterministic checks (story._checks), the steps that are no agent's or
    # check's (task check, final checks, approval, report, application start, reading the
    # report), and results no call of this run made: acceptance test runs with no check
    # record, specialist results and verdicts kept on resume, and reused dependency answers.
    # Side effects: Appends to self.execs.
    def _checks(self) -> None:
        from harness.ui import story

        for c in story._checks(self.audit, self.run_dir).values():
            ended = bool(c["end"])
            state = (check_state(c["check"], c["outcome"]) if ended
                     else "running" if self.live else "interrupted")
            self.execs.append(_Exec(
                id=f"check:{c['check']}:{c['round']}:{c['candidate_id']}:{c['role']}",
                kind="check", check=c["check"], role=c["role"],
                step=CHECK_STEP.get(c["check"], "checks"), builder_id=c["builder_id"],
                candidate_id=c["candidate_id"], round=c["round"], start=c["start"], end=c["end"],
                outcome=c["outcome"], state=state,
                completion="finished" if ended else "unfinished", parent=None,
                detail=_s(c["detail"])[:600], label=CHECK_LABEL.get(c["check"], c["check"]),
                # A milestone loop's tests: what its verification counted as due
                # (harness.ui.due_view); only on a failed run of those tests.
                **({"due": c["due"], "recorded_outcome": c.get("recorded_outcome", "")}
                   if c.get("due") else {})))
        # Steps that are no agent's and no check's, from the event that is
        # their result: the task check, the final checks, your approval; and an
        # investigation's or report loop's report (written) and your reading of it.
        wrote = any(isinstance(e, events.InvestigationReport) for e in self.audit)
        for i, e in enumerate(self.audit):
            step = state = outcome = ""
            if isinstance(e, events.TicketValidated):
                step, state, outcome = "ticket", "completed", "passed"
            elif isinstance(e, events.TicketRejected):
                step, state, outcome = "ticket", "failed", "rejected"
            elif isinstance(e, events.Gate):
                rest = [f for f in e.failures if f != "human_approval"]
                step, state, outcome = "gate", "failed" if rest else "completed", (
                    "failed" if rest else "passed")
            elif isinstance(e, events.TicketOutcome) and e.status in (
                    "ready_for_pr", "awaiting_approval"):
                step, outcome = "approve", e.status
                state = "completed" if e.status == "ready_for_pr" else (
                    "running" if self.live else "not_applicable" if self._held() else "waiting")
            elif isinstance(e, events.InvestigationReport) and "report" in self.step_ids:
                step, state, outcome = "report", "completed", "written"
            elif isinstance(e, events.AppLaunch) and "app" in self.step_ids \
                    and not e.candidate_id:
                step, state, outcome = "app", *self._base_app(e)
            if step:
                self._operation(i, e, step, state, outcome)
            if isinstance(e, events.TicketOutcome) and e.status == "report_ready" \
                    and "read" in self.step_ids:
                # The report is the run's answer (a loop's is written by it, with
                # no event of its own); reading it is yours.
                if not wrote and "report" in self.step_ids:
                    self._operation(i, e, "report", "completed", "written")
                self._operation(i, e, "read", "waiting" if not self.live else "running", e.status)
        # Acceptance tests on a copy with no check record of their own: their
        # result alone (``acceptance_tests_run``) says they ran.
        have = {(x["round"], x["candidate_id"]) for x in self.execs
                if x.get("check") == "acceptance_tests"}
        for e in self.audit:
            if isinstance(e, events.AcceptanceTestsRun) and (int(e.round), e.candidate_id) not in have:
                failed = any(v not in ("passed", "xfailed", "skipped") for v in e.results.values())
                self.execs.append(_Exec(
                    id=f"check:acceptance_tests:{int(e.round)}:{e.candidate_id}:",
                    kind="check", check="acceptance_tests", role="", step="acceptance",
                    builder_id="", candidate_id=e.candidate_id, round=int(e.round), start="",
                    end=_ts(e), outcome="failed" if failed else "passed", state="completed",
                    completion="finished", parent=None, detail="",
                    label=CHECK_LABEL["acceptance_tests"]))
        # A specialist's result no call of this run made (kept on resume): its
        # step in its round, from its record, never "not reached".
        for i, e, origin in uncalled_specialists(self.audit):
            if not int(e.round or 0):
                continue           # an investigation's, said by its own step (``unasked``)
            sp = specialist_result(e)
            self.execs.append(_Exec(
                id=f"event:{i}", kind="operation", role="", step=ROLE_STEP.get(_s(e.role), ""),
                builder_id="", candidate_id=_s(e.candidate_id), round=int(e.round or 0),
                start=_ts(e), end=_ts(e), outcome=sp["outcome"], state=sp["state"],
                completion="finished", parent=None,
                detail=f"kept from {origin}" if origin else "no call of it in this run",
                label=sp["label"] or STEP_LABEL.get(ROLE_STEP.get(_s(e.role), ""), "")))
        for i, e in uncalled_verdicts(self.audit):
            self.execs.append(_Exec(
                id=f"event:{i}", kind="operation", role="", step="review", builder_id="",
                candidate_id=_s(e.candidate_id), round=int(e.round or 0), start=_ts(e),
                end=_ts(e), outcome="blocked" if e.verdict == "block" else "passed",
                state="blocked" if e.verdict == "block" else "completed",
                completion="finished", parent=None, detail="no call of it in this run",
                label=STEP_LABEL.get("review", "Reviews")))
        # An answer of the dependency check the final checks used without asking
        # again (an earlier round's, to the same changes): its step in its round,
        # from its record, never "not reached" (harness.ui.dependency_view).
        from harness.ui import dependency_view

        for i, e in dependency_view.reused(self.audit):
            oc = dependency_view.outcome_of(e)
            self.execs.append(_Exec(
                id=f"event:{i}", kind="operation", role="", step="deps", builder_id="",
                candidate_id=_s(e.candidate_id), round=int(e.round or 0), start=_ts(e),
                end=_ts(e), outcome={"approved": "approved", "incomplete": "incomplete"}.get(
                    oc, "not_approved"), state=dependency_view.STATE[oc],
                completion="finished", parent=None,
                detail=dependency_view.account(self.audit, e), label=STEP_LABEL["deps"]))

    # Tells whether the run is a finished record that can only be read
    # (reader.record_restriction read_only); False when that cannot be read.
    def _held(self) -> bool:
        from harness.ui import reader

        try:
            held = reader.record_restriction(self.run_dir)
        except Exception:  # noqa: BLE001 - unreadable here: said by the run page itself
            return False
        return bool(held and held.get("read_only"))

    # Returns (state, outcome) of an investigation's "Application started" step from its
    # launch on the base revision: "failed" for an unresolved launch, "completed" when a
    # specialist session wrote launch.json (every service answered), "failed" when sessions
    # ended without it, else running or interrupted.
    def _base_app(self, e) -> tuple[str, str]:
        if e.status != "resolved":
            return "failed", e.status
        tried = [x for x in self.audit if isinstance(x, events.SpecialistChecked)
                 and not x.candidate_id and x.artifacts]
        if any((self.run_dir / x.artifacts / "launch.json").is_file() for x in tried):
            return "completed", "ready"
        if tried:
            return "failed", "not_ready"
        return ("running", "resolved") if self.live else ("interrupted", "resolved")

    # Appends an operation execution for audit record i at step with the given state and outcome.
    def _operation(self, i: int, e, step: str, state: str, outcome: str) -> None:
        self.execs.append(_Exec(
            id=f"event:{i}" + ("" if step not in ("report", "read") else f":{step}"),
            kind="operation", role="", step=step, builder_id="",
            candidate_id="", round=int(getattr(e, "round", 0) or 0), start=_ts(e),
            end=_ts(e) if state != "waiting" else "", outcome=outcome, state=state,
            completion="finished", parent=None, detail="",
            label=STEP_LABEL.get(step, step)))

    # Adds one execution per helper in the delegation tree (reader.delegation_view), hung
    # from the agent or helper that asked for it; an unreadable tree adds none.
    # Side effects: Appends to self.execs and links helper calls to their helper.
    def _helpers(self) -> None:
        from harness.ui import reader

        try:
            tree = reader.delegation_view(self.raw, self.run_dir)
        except Exception:  # noqa: BLE001 - the model without helpers, never a failed page
            tree = []
        state_of = {"requested": "waiting", "queued": "waiting", "admitted": "running",
                    "running": "running", "done": "completed", "replayed": "completed",
                    "failed": "failed", "refused": "failed", "cancelled": "interrupted",
                    "interrupted": "interrupted", "resumable": "paused", "dormant": "not_reached"}
        calls = {x["builder_id"]: x for x in self.execs if x["kind"] == "helper_call"}
        asked: dict[str, dict] = {}
        for e in self.raw:
            if e.get("event") in ("delegation_requested", "delegation_admitted"):
                row = asked.setdefault(_s(e.get("node_id")), {})
                for k in ("agent", "parent_node"):
                    if e.get(k):
                        row.setdefault(k, e[k])
        for h in tree:
            hid = _s(h.get("id"))
            if not hid:
                continue
            # The helper that asked, as the request recorded it.
            h = {**asked.get(hid, {}), **{k: v for k, v in h.items() if v not in (None, "")}}
            st = state_of.get(_s(h.get("status")), "waiting")
            if st in ("running", "waiting") and not self.live:
                st = "interrupted"
            parent = (f"helper:{h['parent_node']}" if h.get("parent_node")
                      else self._asker(_s(h.get("parent")), _s(h.get("parent_role")),
                                       _s(h.get("requested")), int(h.get("round") or 0)))
            call = calls.get(f"{h.get('parent')}.{hid}")
            if call is not None:
                call["parent"] = f"helper:{hid}"
            asked_by = next((x for x in self.execs if x["id"] == parent), None)
            self.execs.append(_Exec(
                id=f"helper:{hid}", kind="helper", role="helper", step=(asked_by or {}).get(
                    "step", ""), builder_id=_s(h.get("parent")), agent=_s(h.get("agent")),
                candidate_id=(asked_by or {}).get("candidate_id", ""),
                round=int(h.get("round") or (asked_by or {}).get("round") or 0),
                start=_s(h.get("requested")), end=_s(h.get("ended")),
                outcome=_s(h.get("status")), state=st,
                completion="finished" if h.get("ended") else "unfinished", parent=parent,
                depth=int(h.get("depth") or 1), detail="",
                returned=bool(h.get("ended")) and _s(h.get("status")) in ("done", "replayed"),
                integrated=bool(h.get("integrated")), call=call["id"] if call else ""))
        # A helper asked under another helper hangs from it even when the
        # tree names its parent only by label.
        ids = {x["id"] for x in self.execs}
        for x in self.execs:
            if x["kind"] == "helper" and x["parent"] and x["parent"] not in ids:
                x["parent"] = None

    # Returns the id of the agent execution that asked for a helper: the one whose label
    # (builder id, or "<role> of <candidate>") the request names, preferring one running when
    # it asked; None when none matches.
    def _asker(self, label: str, role: str, at: str, rnd: int) -> str | None:
        cands = []
        for x in self.execs:
            if x["kind"] != "agent":
                continue
            mine = (x["builder_id"] == label if x["builder_id"] else
                    f"{x['role']} of {x['candidate_id']}" == label if x["candidate_id"] else
                    x["role"] == (role or label))
            if mine and (not rnd or x["round"] in (rnd, 0)):
                cands.append(x)
        inside = [x for x in cands if (not at or not x["start"] or x["start"] <= at)
                  and (not x["end"] or not at or at <= x["end"])]
        got = (inside or cands)[-1:] if (inside or cands) else []
        return got[0]["id"] if got else None

    # Returns the run's last run_failed when it is Haskap's fault (not an agent failure, a
    # request bound, a budget stop or a refusal); None otherwise or while the run is live.
    def _fault_record(self):
        from harness.record.statuses import AGENT_RUN_FAILURES

        failed = [e for e in self.audit if isinstance(e, events.RunFailed)]
        if not failed or self.live:
            return None
        f = failed[-1]
        if f.outcome in AGENT_RUN_FAILURES or f.outcome in ("request_bound", "budget", "refused"):
            return None
        return f

    # Places the Haskap fault, tried in order: an operation started and not finished before
    # it (or acceptance tests that ended on an error); the last failed operation with the
    # same error; for an operation that recorded no start, a temporary copy the error names
    # ("exact" False, adding that check if missing); else no place.
    # Returns: the fault dict ("exact", "execution", "step", "round", "candidate_id",
    #   "operation", "operation_label", "basis", ...), or None without a fault.
    # Side effects: Marks the execution it is placed on "interrupted" (not in the
    #   same-error case).
    def _fault(self) -> dict | None:
        f = self.fault_rec
        if f is None:
            return None
        at = _ts(f)
        detail = _s(f.detail)
        paths: list[str] = []
        with contextlib.suppress(Exception):
            from harness.ui import fault_view

            paths = list((fault_view.fault_of(self.run_dir) or {}).get("paths") or [])
        base = {"kind": "harness", "at": at, "detail": detail, "paths": paths,
                "outcome": _s(f.outcome), "recorded_stage": _s(f.stage)}
        # 1. An operation recorded as started, with no end (or one that ended
        #    on the error the fault raised from): that is where it happened.
        open_ = [x for x in self.execs if x["kind"] in ("agent", "check", "helper")
                 and x["start"] and x["start"] <= at
                 and (x["completion"] == "unfinished"
                      or (x.get("check") == "acceptance_tests" and x["outcome"] == "error"))]
        if open_:
            x = max(open_, key=lambda y: y["start"])
            x["state"] = "interrupted"
            return {**base, "exact": True, "execution": x["id"], "step": x["step"],
                    "round": x["round"], "candidate_id": x["candidate_id"],
                    "operation": x.get("check") or x["role"],
                    "operation_label": self._label(x),
                    "basis": f"Recorded: it started at {_clock(x['start'])} and did not finish."}
        # 1b. The work that failed with the very error the run stopped on.
        said = detail.strip()
        ended = [x for x in self.execs if x["kind"] in ("agent", "check", "helper")
                 and x["end"] and x["end"] <= at]
        last = max(ended, key=lambda y: y["end"]) if ended else None
        mine = (last or {}).get("detail", "").strip()
        if last is not None and last["state"] == "failed" and len(said) >= 16 and len(mine) >= 16 \
                and (said in mine or mine in said):
            x = last
            return {**base, "exact": True, "execution": x["id"], "step": x["step"],
                    "round": x["round"], "candidate_id": x["candidate_id"],
                    "operation": x.get("check") or x["role"],
                    "operation_label": self._label(x),
                    "basis": (f"Recorded: it failed at {_clock(x['end'])} with the error the "
                              "run stopped on.")}
        # 2. No start recorded: the operation the fault's own words name (a
        #    temporary copy only that operation makes), with the build it
        #    came after. Said to be inferred.
        for prefix, (op, step) in _COPY_OPERATION.items():
            if prefix not in detail:
                continue
            build = next((e for e in reversed(self.audit) if isinstance(e, events.Build)
                          and _ts(e) <= at), None)
            rnd = int(build.round or 0) if build is not None else self.current_round
            cid = build.candidate_id if build is not None else ""
            xid = f"check:{op}:{rnd}:{cid}:"
            x = next((y for y in self.execs if y["id"] == xid), None)
            if x is None:
                x = _Exec(id=xid, kind="check", check=op, role="", step=step, builder_id=(
                    build.builder_id if build is not None else ""), candidate_id=cid, round=rnd,
                    start="", end="", outcome="", state="interrupted", completion="unfinished",
                    parent=None, detail="", label=CHECK_LABEL.get(op, op), inferred=True)
                self.execs.append(x)
            x["state"] = "interrupted"
            what = ("the acceptance tests on a copy of the candidate" if op == "acceptance_tests"
                    else "the completeness check on a copy of the candidate")
            after = (f", and round {rnd}'s tests on {candidate_word(cid)} had just passed"
                     if build is not None and build.tests_passed else "")
            return {**base, "exact": False, "execution": xid, "step": step, "round": rnd,
                    "candidate_id": cid, "operation": op, "operation_label": self._label(x),
                    "basis": ("Inferred, not recorded: this run's records do not include a "
                              f"start for that step. The error names the temporary copy Haskap "
                              f"makes only for {what} (“{prefix}…”){after}.")}
        # 3. Nothing establishes where: said so, placed nowhere.
        last = max((x for x in self.execs if x["end"] and x["end"] <= at),
                   key=lambda y: y["end"], default=None)
        return {**base, "exact": False, "execution": None, "step": "", "round": self.current_round,
                "candidate_id": "", "operation": "", "operation_label": "",
                "basis": ("The records do not show which step was running when Haskap failed."
                          + (f" The last step recorded as finished was {self._label(last)}"
                             f" at {_clock(last['end'])}." if last is not None else ""))}

    # Returns an execution in words with its round and candidate ("" for None).
    def _label(self, x: dict | None) -> str:
        if not x:
            return ""
        from harness.ui import reader

        what = x.get("label") or reader.ROLE_NAME.get(x.get("role", ""), x.get("role", ""))
        if x.get("check") == "acceptance_tests":
            what = "the acceptance tests on a copy of " + candidate_word(x.get("candidate_id", ""))
            return what + (f" in round {x['round']}" if x.get("round") else "")
        where = [f"round {x['round']}" if x.get("round") else "",
                 candidate_word(x["candidate_id"]) if x.get("candidate_id") else ""]
        return what + (" (" + ", ".join(w for w in where if w) + ")" if any(where) else "")

    # Returns the agent, check and operation executions of step in round rnd (steps outside
    # the rounds match any round); a "research" step also takes "compare" executions when
    # the plan has no "compare" step (an investigation), and between-rounds dependency
    # checks are excluded.
    def _stage_execs(self, step: str, rnd: int) -> list[_Exec]:
        # An investigation's step is "research" where a build's is "compare":
        # the same Research agent's work.
        same = {step} | ({"compare"} if step == "research" and "compare" not in self.step_ids else set())
        return [x for x in self.execs if x["step"] in same and x["kind"] in ("agent", "check", "operation")
                and (x["round"] == rnd or step not in LOOP_STEPS)
                and not (step == "deps" and x.get("between_rounds"))]

    # Builds {"<round>:<step>": stage} for every plan step (loop steps once per round, others
    # at round 0): its executions and its state (the most pressing of theirs, else its
    # recorded skip, else planned or not_reached with the reason).
    def _stages(self, fault: dict | None) -> dict[str, dict]:
        out: dict[str, dict] = {}
        rounds = self.rounds_started or ([1] if self.live else [])
        loop_at = self.order.get("rounds", self.order.get("build", 0))

        # Returns where a step stands in the run (before the rounds, in a round, after them) as
        # a sortable pair.
        def pos(rnd: int, step: str) -> tuple[int, int]:
            # Where a step stands in the run: before the rounds, in a round, or after them.
            if step in LOOP_STEPS:
                return (rnd, self.order.get(step, 0))
            return (-1 if self.order.get(step, 0) < loop_at else 10_000, self.order.get(step, 0))
        fault_pos = pos(fault["round"], fault["step"]) if fault and fault.get("step") else None

        # Tells whether a step stands after the fault's step.
        def after_fault(rnd: int, step: str) -> bool:
            return fault_pos is not None and pos(rnd, step) > fault_pos

        # Builds and stores the stage of step in round rnd.
        def put(rnd: int, step: str) -> None:
            xs = [x for x in self._stage_execs(step, rnd) if not x.get("superseded")]
            label = next((s["label"] for s in self.steps if s["id"] == step), STEP_LABEL.get(step, step))
            st = {"step": step, "round": rnd, "label": label, "state": "planned", "reason": "",
                  "executions": [x["id"] for x in xs],
                  "when": next((s["when"] for s in self.steps if s["id"] == step), "")}
            if xs:
                states = [x["state"] for x in xs]
                for word in ("interrupted", "running", "waiting", "failed", "paused", "blocked",
                             "warning", "completed", "not_applicable"):
                    if word in states:
                        st["state"] = word
                        break
                if st["state"] == "interrupted" and fault and fault.get("execution") in st["executions"]:
                    st["reason"] = ("Haskap stopped the run here" + ("" if fault["exact"] else
                                                                    " (location inferred)") + ".")
                elif step == "acceptance" and (rnd, step) in self.skips:
                    st["state"], st["reason"] = "skipped", self.skips[(rnd, step)]
            elif step in unasked:
                # A specialist Haskap did not ask (its application did not
                # start): its recorded result, never "the run ended".
                st["state"], st["reason"] = unasked[step]["state"], unasked[step]["summary"]
            elif (rnd, step) in self.skips or (step not in LOOP_STEPS and any(
                    k[1] == step for k in self.skips)):
                # Outside the rounds a skip is recorded with the round that ended.
                key = (rnd, step) if (rnd, step) in self.skips else max(
                    k for k in self.skips if k[1] == step)
                st["state"], st["reason"] = "skipped", self.skips[key]
            elif self.live and (rnd == self.current_round or step not in LOOP_STEPS):
                st["state"] = "planned"
            elif not self.live or rnd < self.current_round:
                st["state"] = "not_reached"
                if after_fault(rnd, step):
                    st["reason"] = "The run stopped on a Haskap fault before this step."
                elif not self.live:
                    st["reason"] = ("The run ended before this step" + (
                        f" in round {rnd}." if step in LOOP_STEPS and rnd else "."))
                else:
                    st["reason"] = f"No record shows this step ran in round {rnd}."
            out[f"{rnd if step in LOOP_STEPS else 0}:{step}"] = st

        # An investigation has no rounds: its specialists run once, at round 0.
        once = "read" in self.step_ids and "loop" not in self.step_ids
        unasked = {ROLE_STEP.get(_s(e.role), ""): specialist_result(e) for e in self.audit
                   if once and isinstance(e, events.SpecialistChecked)}
        for s in self.steps:
            if s["kind"] == "loop":
                continue
            if s["id"] in LOOP_STEPS and not once:
                for r in rounds:
                    put(r, s["id"])
            else:
                put(0, s["id"])
        return out

    # Returns a step that did not run (or did not finish) as the operations a person knows
    # it by: the acceptance step as the acceptance tests on a copy and browser acceptance,
    # the review step as "Reviews".
    def _parts(self, st: dict) -> list[dict]:
        base = {"state": st["state"], "reason": st["reason"], "candidate_id": ""}
        if st["step"] != "acceptance":
            return [{**base, "label": {"review": "Reviews"}.get(st["step"], st["label"])}]
        out = []
        tests = [x for x in self.execs if x.get("check") == "acceptance_tests"
                 and x["round"] == st["round"]]
        for x in tests:
            if x["state"] in ("interrupted", "running"):
                out.append({"label": "Acceptance tests on a copy", "state": "interrupted",
                            "reason": st["reason"], "candidate_id": x["candidate_id"]})
        roles = {sl.get("role") for sl in (self.saved or {}).get("slots") or [] if isinstance(sl, dict)}
        agents = [x for x in self.execs if x["kind"] == "agent" and x["step"] == "acceptance"
                  and x["round"] == st["round"]]
        if "browser_acceptance" in roles and not agents:
            out.append({"label": "Browser acceptance",
                        "state": "skipped" if st["state"] == "skipped" else "not_reached",
                        "reason": (st["reason"] if st["state"] == "skipped" else
                                   "It did not start: the run stopped before it."),
                        "candidate_id": ""})
        for x in agents:
            if x["state"] == "interrupted":
                out.append({"label": "Browser acceptance", "state": "interrupted",
                            "reason": st["reason"], "candidate_id": x["candidate_id"]})
        return out or [{**base, "label": st["label"]}]

    # Builds each round with its state, coordinator decision, the candidate it revises and
    # its candidates, each with its state (a loop's verdict where the loop judged it),
    # reasons, verdicts, the steps it missed and its place in a composed plan.
    # Returns: the list of rounds.
    def _rounds(self, stages: dict[str, dict], fault: dict | None) -> list[dict]:
        from harness.ui import story

        recorded = {(int(e.round or 0), s["candidate_id"]): s for e in self.audit
                    if isinstance(e, events.CandidateStatuses) for s in e.statuses}
        builds = {(int(e.round or 0), e.candidate_id): e for e in self.audit
                  if isinstance(e, events.Build)}
        baselines = {int(e.round or 0): e for e in self.audit if isinstance(e, events.RepairBaseline)}
        synth = {int(e.round or 0): e for e in self.audit if isinstance(e, events.Synthesis)}
        by_round = {r.number: r for r in self.view.rounds}
        looped = any(isinstance(e, events.LoopStarted | events.LoopDecision) for e in self.audit)
        rows = loop_rows(self.run_dir) if looped else {}
        out = []
        for n in sorted(set(self.rounds_started) | set(by_round)):
            r = by_round.get(n)
            decided = bool(r and (r.synthesis_action or r.gate_passed is not None))
            state = ("completed" if decided else "running" if self.live and n == self.current_round
                     else "interrupted" if not self.live else "completed")
            if not decided and not self.live and n < self.current_round:
                state = "completed"
            base = baselines.get(n - 1)
            cands = []
            for c in (r.candidates if r else []):
                key = f"r{n}:{c.candidate_id}"
                rec = recorded.get((n, c.candidate_id))
                b = builds.get((n, c.candidate_id))
                # In a loop the gate runs on every candidate its verdict judges:
                # one the loop refused takes its verdict, never "selected".
                refused = looped and b is not None and (loop_verdict(self.audit, b, rows)
                                                        or ("",))[0] in ("loop_not_verified",
                                                                         "loop_not_selected")
                if c.no_change_needed:
                    cstate = "no_change"
                elif c.selected or (r.gate_branch and r.gate_branch == c.branch):
                    cstate = "selected"
                elif rec is not None:
                    cstate = rec["state"]
                elif self.live:
                    cstate = "in_review" if c.reviewers or c.approved is not None else "checking"
                else:
                    cstate = "interrupted"
                verdict = (loop_verdict(self.audit, b, rows) if looped and b is not None
                           and (cstate in ("interrupted", "checking", "in_review") or refused)
                           else None)
                if verdict is not None:
                    # A loop judged it (``loop_verdict``).
                    cstate = verdict[0]
                missing = []
                for step in LOOP_STEPS:
                    st = stages.get(f"{n}:{step}")
                    if st and st["state"] in ("interrupted", "not_reached", "skipped") and \
                            self.order.get(step, 0) > self.order.get("build", 0):
                        missing += [{"step": step, **part} for part in self._parts(st)
                                    if part.get("candidate_id") in ("", c.candidate_id)]
                parent_key = ""
                if base is not None and base.candidate_id:
                    parent_key = f"r{n - 1}:{base.candidate_id}"
                cands.append({
                    "key": key, "round": n, "candidate_id": c.candidate_id,
                    "builder_id": c.builder_id, "commit": "", "branch": c.branch,
                    "files": len(c.files), "lines": c.lines_changed,
                    "tests_passed": c.tests_passed, "parent_key": parent_key,
                    "state": cstate,
                    # Diagnose and repair's reproduction (tests only, on the
                    # original version): its tests are meant to fail there.
                    "reproduction": (rows.get(taken_up_candidate.loop_id(c.candidate_id, n)) or {}).get(
                        "outcome") == "reproduction",
                    # What Haskap's check of it recorded (reproduction_result).
                    "reproduction_result": (rows.get(taken_up_candidate.loop_id(c.candidate_id, n)) or {}).get(
                        "reproduction"),
                    "reasons": (list(rec["reasons"]) if rec is not None else [])
                    + ([verdict[1]] if verdict else []),
                    "verdicts": [{"role": rv.role, "verdict": rv.verdict, "round": n}
                                 for rv in c.reviewers],
                    "missing": [] if verdict else missing if cstate in ("interrupted", "checking",
                                                                         "in_review")
                    or not self.live else [],
                    "stopped_before_review": bool(b is not None and not c.reviewers and not self.live
                                                  and cstate == "interrupted"),
                    # Which loop of a composed plan built it, whom it was handed
                    # to, what it descends from (``workflow_of``).
                    "workflow": workflow_of(rows.get(taken_up_candidate.loop_id(c.candidate_id, n))),
                    # The loop role that made it, when it is not a builder (``_maker``).
                    "made_by": (rows.get(taken_up_candidate.loop_id(c.candidate_id, n)) or {}).get(
                        "made_by", ""),
                    # What it is in words: a CAD step's "model", else "change" (``_made_what``).
                    "made_what": (rows.get(taken_up_candidate.loop_id(c.candidate_id, n)) or {}).get(
                        "made_what", "change"),
                })
            s = synth.get(n)
            out.append({
                "number": n, "state": state,
                "decision": ({"action": s.action, "words": _SYNTH_WORDS.get(s.action, s.action),
                              "rationale": story.calm(_s(s.rationale), 600), "by": "coordinator"}
                             if s is not None else None),
                "revises": ({"round": n - 1, "candidate_id": base.candidate_id,
                             "commit": _s(base.commit), "chosen_by": _s(base.chosen_by)}
                            if base is not None else None),
                "candidates": cands,
                "fault": bool(fault and fault.get("round") == n and fault.get("step") in LOOP_STEPS),
            })
        return out

    # Returns the run's terminal state and why it stopped, for the header: {"id", "live",
    # "terminal", "state", "status", "stopped_because", "current_round", "fault",
    # "incomplete_count"}.
    def _run(self, fault: dict | None, incomplete: list[dict]) -> dict:
        from harness.ui import reader

        if self.live:
            state = "running"
        elif self.status == "run_failed":
            state = "failed" if fault is not None else "ended"
        else:
            from harness.ui import pause_words

            # Every pause with its work saved (paused before sending too) is paused.
            state = "paused" if pause_words.is_pause(self.status) else \
                _RUN_STATE.get(self.status, "ended")
        because = ""
        if fault is not None:
            where = fault["operation_label"]
            because = ("Haskap stopped the run on an internal fault"
                       + (f" during {where}" if where else "")
                       + ("" if fault["exact"] or not where else
                          " (where, inferred from the records)")
                       + ("." if where else "; the records do not show which step was running."))
        elif not self.live:
            from harness.ui import pause_words

            # Paused at a token limit, said as that (harness.ui.token_pause).
            tw = pause_words.token_words(self.run_dir) if self.status == "escalated_request_bound" \
                else ""
            because = ("Paused: " + tw) if tw else reader.status_label(self.status, self.audit)
        return {"id": self.view.run_id, "live": self.live, "terminal": not self.live,
                "state": state, "status": self.status, "stopped_because": because,
                "current_round": self.current_round, "fault": fault,
                "incomplete_count": len(incomplete)}


# Returns the model's executions by id.
def by_id(model_: dict) -> dict[str, dict]:
    return {x["id"]: x for x in model_.get("executions") or []}


__all__ = ("SPECIALIST_ROLES", "STATES", "STATE_LABEL", "by_id", "candidate_word", "check_state",
           "model", "plan_steps", "specialist_of", "specialist_result", "specialist_state")
