# harness/workflow/loop_words.py
# Purpose: A loop blueprint's machine in words: what each kind of state does, its conditions and
#   its endings, the order its states are read in, and its structure's digest.
# Used by: harness.workflow.blueprints (loop_card, the Library's card of a loop workflow), the
#   developer tools' catalogue (docs/catalogue.md).
# Moved from the old run page's loop graph (harness.ui.loop_graph, deleted with the run page,
# M13 S4); goes with harness.workflow. Only words and an order: nothing runs or is written.

from __future__ import annotations

import hashlib
import json

ACTION_WORDS = {
    "call": "Answers", "fanout": "Helpers in parallel", "build": "Builds and commits",
    "measure": "Haskap measures", "check": "Haskap checks", "judge": "Verdict",
    "evaluate": "Independent evaluation", "select": "Haskap selects", "report": "Report",
    "review": "Reviews", "parallel": "Steps at once", "human": "Person review", "end": "Ends",
}


CHECK_WORDS = {
    "citations": "Quotations checked against the pages read",
    "support_consistency": "Answered, contested or open, per question",
    "report_claims": "Every section rests on verified claims",
    "preregistration_freeze": "Preregistration frozen and protected",
    "exploratory_labels": "Exploratory results labelled",
    "interpretation_vs_rule": "Answers and verdicts against the recorded runs and the rule",
    "milestone_coverage": "Milestones cover every requirement",
    "milestone_checkpoint": "Milestone verified: checkpoint",
    "diagnose": "Why progress stalled",
    "reproduction": "The reproduction fails on the original version, or the symptom is not reproduced",
    "repair_verdict": "Fails before, passes after, every passing test still passes, no test weakened",
    "cad": "The CAD source run afresh, exported, reopened, measured and rendered",
    "proofs": "Each proof re-run on a fresh started copy; only the ones that still exploit go on",
    "latex": "Paper compiled offline with SyncTeX; numbers and figures checked against recorded runs",
    "diagram": "Diagram rendered with its source map",
    "figure": "Figure rendered with recorded data and provenance",
}


MEASURE_WORDS = {"baseline": "Baseline measured", "candidate": "Candidates measured",
                 "replication": "Replication measured", "analysis": "Analysis run",
                 "verification": "Best re-measured independently",
                 "reproduction": "The reproduction run on the original version",
                 "regression": "The regression check run on the original version and the repair",
                 "suite": "The original version's tests run on the original and the repair"}


OUTCOME_WORDS = {"completed": "Completed", "negative_result": "Negative result",
                 "target_unmet": "Target not met", "resources_exhausted": "Bounds reached",
                 "external_blocker": "Blocked"}


GUARD_WORDS = {
    "all_required_verified": "every requirement verified", "verified": "verified",
    "milestones_left": "milestones left", "gaps_remain": "gaps remain",
    "progress_made": "new evidence", "target_met": "target met", "improved": "improved",
    "candidates_left": "another verified candidate", "critique_accepted": "design accepted",
    "supported": "hypothesis supported", "replicated": "replicated",
    "answered": "every question answered", "analysis_planned": "the design names an analysis",
    "envelope_exceeded": "needs more than the measurement environment has",
    "thresholds_met": "every threshold met", "confirmed": "confirmed afresh",
    "blocker_open": "blocked", "cause_quota": "a usage limit", "cause_tool_defect": "a Haskap defect",
    "cause_environment": "an environment problem", "cause_missing_context": "missing input",
    "cause_strategy": "the approach stalled", "cause_model_output": "unusable answers",
    "alternate_available": "another builder", "model_escalation": "a model change you allowed",
    "bounds_left": "within bounds", "patience_left": "still improving",
    "repairs_left": "repairs left", "design_revisions_left": "revisions left",
    "no_candidate": "nothing was committed", "repairable": "a change can fix it", "target_reached": "the target was met by a measurement",
    "symptom_reproduced": "the reproduction fails on the original version",
    "review_accepted": "the review accepts", "review_revise": "the review asks for changes",
    "review_cannot_verify": "the review cannot verify", "step_done": "the step is finished",
    "step_failed": "a step failed", "step_rounds_left": "rounds left",
    "step_output_missing": "an output it must make is missing",
    "cad_check_passed": "the CAD check passed",
    "cad_disputed": "the builder disputes the CAD check",
}


NOT_WORDS = {"bounds_left": "bounds used up", "patience_left": "no improvement within patience",
             "repairs_left": "no repairs left", "design_revisions_left": "no revisions left",
             "verified": "not verified", "target_met": "target not met",
             "step_done": "the step is not finished", "step_rounds_left": "no rounds left"}


# Returns a transition's condition in plain words ("" for the only way on, "Otherwise"
# for an else guard among others).
def guard_words(expr: str, alone: bool) -> str:
    from harness.loop.spec import parse_guard

    if expr == "else":
        return "" if alone else "Otherwise"
    parts = [NOT_WORDS.get(g, "not " + GUARD_WORDS.get(g, g)) if neg else GUARD_WORDS.get(g, g)
             for neg, g in parse_guard(expr)]
    text = " and ".join(parts)
    return text[:1].upper() + text[1:]


# Returns a state or role id as words ("fan_out" -> "Fan out").
def _humane(name: str) -> str:
    return " ".join(name.split("_")).capitalize()


# Orders a loop machine's states for drawing.
# Returns: (states in drawing order with the ends last, {state: column}). The shortest way
#   from the start to the "completed" end is the line of columns; every other state
#   stands in the column after the state it is first reached from (breadth-first).
#   Deterministic for a given machine.
def _order(loop_spec) -> tuple[list[str], dict[str, int]]:
    prev: dict[str, str] = {}
    todo, seen = [loop_spec.start], [loop_spec.start]
    while todo:
        s = todo.pop(0)
        for t in loop_spec.states[s].next:
            if t.target not in seen:
                seen.append(t.target)
                prev[t.target] = s
                todo.append(t.target)
    done = next((s for s, st in loop_spec.states.items() if st.outcome == "completed"), None)
    main: list[str] = []
    while done is not None:
        main.insert(0, done)
        done = prev.get(done)
    line = [s for s in main if loop_spec.states[s].action != "end"]
    col = {s: i for i, s in enumerate(line)}
    rest = [s for s in seen if s not in col and loop_spec.states[s].action != "end"]
    while rest:
        s = next((x for x in rest if prev.get(x) in col), rest[0])
        col[s] = min(col.get(prev.get(s), -1) + 1, len(line))
        rest = [x for x in rest if x != s]
    order = sorted(col, key=lambda x: (col[x], x not in line, seen.index(x)))
    ends = sorted((s for s in loop_spec.states if loop_spec.states[s].action == "end"),
                  key=lambda x: (list(OUTCOME_WORDS).index(loop_spec.states[x].outcome), x))
    return order + ends, col



# Returns: A loop blueprint's structure only (states with their actions, transitions, roles,
#   inputs, outputs and success conditions) and its sha256, which tells whether two loop
#   workflows are the same work whatever their titles.
def structure(b) -> dict:
    loop_spec = b.loop
    body = {"states": sorted((s, st.action, st.check, st.purpose, st.over, st.schema_,
                              st.outcome, bool(st.iteration))
                             for s, st in loop_spec.states.items()),
            "edges": sorted(loop_spec.edges()),
            "roles": sorted((k, a["profile"], a["lead"], a["helper_of"])
                            for k, a in b.agent_keys().items()),
            "inputs": sorted(p.artifact for p in b.inputs),
            "outputs": sorted(p.artifact for p in b.outputs),
            "success": list(loop_spec.success)}
    return {**body, "sha256": hashlib.sha256(json.dumps(body, sort_keys=True, default=str)
                                             .encode()).hexdigest()}
