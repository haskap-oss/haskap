# harness/ui/loop_graph.py
# Purpose: Draws loop workflows as their state machines, for a blueprint, a stacked loop plan and a run's groups.
# Used by: harness.ui.blueprint_graph, harness.ui.process_graph, harness.ui.context_view,
#   harness.ui.workflow_view, harness.workflow.blueprints, scripts.catalogue.
#
# The page never draws these machines as they are: harness.ui.workflow_view draws each as
# its workflow view (what it uses, its steps in order, its revisions, what it produces),
# the one graph style of every workflow; a run's records are put on the machine first
# (harness.ui.process_graph) and the view keeps them.
#
# Graphs of loop workflows (harness.workflow.blueprints, "loop:") before anything runs,
# and the workflow groups of a run's graph. A loop blueprint's work is the state machine
# Haskap runs, so its preview is that machine: one card per state (an agent's call, a
# Haskap check or measurement, a selection, a verdict), every declared transition as an
# edge with its condition in words (a transition back to an earlier state is a
# loop-back edge), and one card per way the loop can end. Agent states carry the model
# their agent's saved profile gives; a fan-out state carries its helpers under it.
# fragment: one loop blueprint for the Library's "View graph". plan: a stacked loop plan
# (plan["phases"]) for the setup page's plan graph. groups: a plan of several workflows
# as one foldable group per workflow (and one for the final verdict). structure: a loop
# blueprint's structure and its digest, which tells whether two workflows are the same
# work. A transition or hand-off is a move (a solid edge); only a step that runs on a
# condition (Documentation, the dependency check) is drawn as conditional. A loop's rows
# carry "machine" and what it uses carries "side_of", so the page lays a machine out the
# same way in a workflow, a preview and a run. All only compute: no provider request,
# nothing written. The states drawn are exactly the plan's LoopSpec states.

from __future__ import annotations

import copy
import hashlib
import json
from functools import lru_cache


# Returns: {profile id: its display name in Agent profiles} from the catalogue.
# Cached per catalogue stamp (invalidated when a profile file changes) so a card
# can name the agent profile a workflow-specific role title (a blueprint's
# ``title``, e.g. "Producer") really is, without re-reading the library.
@lru_cache(maxsize=1)
def _profile_names(_stamp) -> dict[str, str]:
    from harness.catalog import catalog

    return {pid: p.name for pid, p in catalog().profiles.items()}


# The display name of agent profile ``role_id`` ("builder" -> "Builder"), or ""
# when it names no profile (a helper, documentation, or an unknown id).
def profile_name(role_id: str) -> str:
    if not role_id:
        return ""
    from harness.catalog import _stamp as _cat_stamp
    from harness.catalog import search_path

    return _profile_names(_cat_stamp(search_path())).get(role_id, "")


# Stamps agent card ``n`` with who runs it ("runs_as"), on every agent card so the graph is
# consistent: a built-in workflow role has no custom agent, so the agent that runs it is its
# Agent profile, and runs_as is that profile's display name ("Builder", "Research"). The card
# shows it after the title only when the title is a workflow-specific rename ("Producer ·
# Builder"); where the title already is the profile ("Builder") the card shows it once.
# ``names`` maps a blueprint role key to its profile's display name (the blueprint's own
# ``profile``, not the engine's generic carrier role on the node).
def _runs_as(n: dict, key: str, names: dict[str, str]) -> None:
    pn = names.get(key or "")
    if pn:
        n["runs_as"] = pn

# The team roles a loop never runs (harness.loop.engine.record_unused records
# each as skipped, with why): its select and judge states choose (no
# coordinator), its ending is its recorded outcome (no escalation summary) and
# its own states do its research. A plan graph does not draw them.
NEVER_IN_A_LOOP = ("synthesizer", "escalation", "rnd_compare")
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
# A Haskap state's card title: short enough to read whole on its card (the
# longer words above are its details).
CHECK_TITLES = {
    "citations": "Quotes checked", "support_consistency": "Gaps found",
    "report_claims": "Claims checked", "preregistration_freeze": "Design frozen",
    "exploratory_labels": "Labels checked", "interpretation_vs_rule": "Rule applied",
    "milestone_coverage": "Coverage checked", "milestone_checkpoint": "Checkpoint",
    "diagnose": "Stall diagnosed",
    "reproduction": "Failure checked", "repair_verdict": "Repair checked",
    "cad": "CAD checked",
    "proofs": "Proofs re-run",
    "latex": "Paper compiled",
    "diagram": "Diagram rendered",
    "figure": "Figure rendered",
}
MEASURE_TITLES = {"baseline": "Baseline", "candidate": "Measured", "replication": "Replicated",
                  "analysis": "Analysis run", "verification": "Re-measured",
                  "reproduction": "Run on original", "regression": "Before and after",
                  "suite": "Passing tests kept"}
OTHER_TITLES = {"judge": "Verdict", "select": "Best kept", "report": "Report written",
                "human": "Person review"}
# A column of a workflow made agent by agent (harness.workflow.composed, whose states are
# named by step ids): what the step is, in a person's words.
STEP_ROWS = {"build": "Work step", "call": "Work step", "review": "Review step",
             "parallel": "Steps at once", "check": "Haskap checks", "human": "Person review"}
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


# A transition's condition on its edge: a word or two, so the graph stays
# readable; the whole condition is in the edge's ``title`` and in the details
# of the state it leaves.
GUARD_SHORT = {
    "all_required_verified": "all verified", "verified": "verified",
    "milestones_left": "more milestones", "gaps_remain": "gaps", "progress_made": "progress",
    "target_met": "target met", "improved": "improved", "candidates_left": "next best",
    "critique_accepted": "accepted", "supported": "supported", "replicated": "replicated",
    "answered": "answered", "analysis_planned": "analysis",
    "envelope_exceeded": "too large",
    "thresholds_met": "thresholds met", "confirmed": "confirmed", "blocker_open": "blocked",
    "cause_quota": "limit", "cause_tool_defect": "Haskap defect",
    "cause_environment": "environment", "cause_missing_context": "missing input",
    "cause_strategy": "stalled", "cause_model_output": "bad output",
    "alternate_available": "other builder", "model_escalation": "model change",
    "bounds_left": "in bounds", "patience_left": "improving", "repairs_left": "repair",
    "design_revisions_left": "revise", "no_candidate": "nothing built", "repairable": "fixable", "target_reached": "target met once",
    "symptom_reproduced": "reproduced",
    "review_accepted": "accepted", "review_revise": "changes asked",
    "review_cannot_verify": "cannot verify", "step_done": "finished", "step_failed": "failed",
    "step_output_missing": "output missing",
    "step_rounds_left": "again", "cad_check_passed": "CAD passed",
    "cad_disputed": "check disputed",
}
NOT_SHORT = {"bounds_left": "bounds used", "patience_left": "plateau",
             "repairs_left": "no repairs", "design_revisions_left": "no revisions",
             "verified": "not verified", "target_met": "target missed",
             "step_done": "not finished", "step_rounds_left": "no rounds left"}


# Returns the few words for a transition's condition on its edge ("" for the only way
# on, "else" otherwise for an else guard); a bounds_left term is left out when the
# condition says more.
def guard_short(expr: str, alone: bool) -> str:
    from harness.loop.spec import parse_guard

    if expr == "else":
        return "" if alone else "else"
    parts = [NOT_SHORT.get(g, "not " + GUARD_SHORT.get(g, g)) if neg else GUARD_SHORT.get(g, g)
             for neg, g in parse_guard(expr)]
    # The bound terms say "within its bounds", which every looping edge is:
    # left out when the condition says more.
    plain = [x for (neg, g), x in zip(parse_guard(expr), parts, strict=True)
             if neg or g not in ("bounds_left",)] or parts
    return ", ".join(plain)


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


# Returns the non-empty words as an English list joined by last.
def _join(words: list[str], last: str = "and") -> str:
    words = [w for w in words if w]
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + f" {last} " + words[-1]


# Returns a state or role id as words ("fan_out" -> "Fan out").
def _humane(name: str) -> str:
    return " ".join(name.split("_")).capitalize()


# Returns a planned graph node with every field a node has, kw overriding.
def _blank(nid: str, **kw) -> dict:
    n = {"id": nid, "kind": "check", "label": "", "sub": "", "row": "", "order": 0,
         "parent": None, "attached_to": None, "role": "", "agent": "", "step": "",
         "state": "planned", "planned": True, "conditional": False,
         "model": {}, "connection": {}, "planned_model": {}, "planned_connection": {},
         "history": [], "progress": {"requests": None, "tool_calls": 0},
         "start": "", "end": "", "elapsed_s": None, "result": "", "result_tone": "",
         "assignment": "", "detail": "", "links": [], "runs": [], "round": 0, "rounds": 0,
         "components": []}
    n.update(kw)
    return n


# Returns a planned edge whose id is "kind:frm->to" (a repeat has the same id); kw adds fields.
def _edge(frm: str, to: str, kind: str = "handoff", label: str = "", **kw) -> dict:
    return {"id": f"{kind}:{frm}->{to}", "from": frm, "to": to, "kind": kind,
            "state": "planned", "label": label, "conditional": bool(kw.pop("conditional", False)),
            **kw}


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


# Builds the rows, nodes and edges of one loop phase.
# Inputs: b is the blueprint; phase its plan phase ("loop", "roles", "bounds");
#   slot_nodes and helper_nodes come from _slot_nodes; adopts maps build states that
#   adopt a candidate an earlier loop hands over (drawn as Haskap's adoption, no agent
#   asked) to where it comes from; doc is the plan's Documentation role (drawn after
#   every eligible build); solo names the ends row "Ends".
# Returns: (rows, nodes, edges, start node id, {outcome: end node id}); edges between the
#   same two states are merged into one, with the extra count on the label.
# Errors: pydantic ValidationError through LoopSpec.model_validate for a malformed loop.
def _machine(b, phase: dict, slot_nodes: dict, helper_nodes: dict, *, solo: bool,
             adopts: dict | None = None, doc: dict | None = None):
    adopts = adopts or {}
    from harness.loop.spec import LoopSpec
    from harness.workflow.composed import COMPONENT

    loop_spec = LoopSpec.model_validate(phase["loop"])
    # Steps made agent by agent: columns and cards in a person's words (no state
    # names, no answer schema names).
    steps = b.id == COMPONENT
    order, col = _order(loop_spec)
    live = [s for s in order if loop_spec.states[s].action != "end"]
    line = [s for s in live if not any(col[x] == col[s] for x in live[:live.index(s)])]
    ends = [s for s in order if loop_spec.states[s].action == "end"]
    roles = {r["key"]: r for r in phase.get("roles") or []}
    titles = {r.key: (r.title or "") for r in b.roles}
    # Each role key to the display name of the Agent profile it runs as, so a
    # card titled "Producer" can say it is the "Builder" profile (from the
    # blueprint's own ``profile``, never the engine's generic carrier role). A
    # composed component names its own agent on every card (step_agent, e.g.
    # "Attacker"); its role ``profile`` is only the engine carrier it runs on
    # ("research"), which is not that agent's Agent profile, so it is never shown.
    prof_names = {} if steps else {r.key: profile_name(r.profile) for r in b.roles}
    rows, nodes, edges = [], [], []
    nid = {s: f"state:{b.id}:{s}" for s in order}
    for i, s in enumerate(live):
        st = loop_spec.states[s]
        # A branch stands in the column of the main-line state there.
        head_of = next(x for x in line if col[x] == col[s])
        row = f"row:{b.id}:{head_of}"
        if head_of == s:
            # ``machine``: the page lays a machine's rows out the same way in a
            # workflow, a plan's preview and a run, so its states line up.
            label = (STEP_ROWS.get(st.action) if steps else None) or _humane(s)
            rows.append({"id": row, "label": label, "within": "", "machine": b.id})
        bounds = phase.get("bounds") or {}
        head = " (each entry is one iteration)" if st.iteration else ""
        if s in adopts:
            # A composed plan's hand-off: the engine adopts the handed
            # candidate here as the first version; its agent is not asked.
            n = _blank(nid[s], kind="check", row=row, label="Adopts candidate",
                       haskap=True, owner="haskap", sub="Haskap adopts the handed candidate",
                       detail=f"Haskap: the candidate {adopts[s]} hands over is adopted as the "
                              "first version, as it is: no agent is asked and nothing is "
                              "rebuilt; every later version descends from it." + head)
        elif st.agent and st.agent in roles and roles[st.agent].get("role") != "helper":
            r = roles[st.agent]
            slot = (r.get("slots") or [""])[0]
            src = slot_nodes.get(slot) or {}
            n = _blank(nid[s], kind="agent", role=r.get("role", ""), agent=slot, row=row, order=0,
                       label=titles.get(st.agent) or src.get("label") or _humane(st.agent),
                       sub=ACTION_WORDS[st.action] + (f" · {st.schema_}" if st.schema_
                                                      and not steps else ""),
                       assignment=st.assignment, owner=b.id,
                       planned_model=copy.deepcopy(src.get("planned_model") or {}),
                       planned_connection=copy.deepcopy(src.get("planned_connection") or {}),
                       detail=(st.assignment + head).strip())
            if len(r.get("slots") or []) > 1:
                n["sub"] = f"{len(r['slots'])} builders in parallel · " + n["sub"]
            _runs_as(n, st.agent, prof_names)
        elif st.action == "parallel":
            # Agent steps run at once: Haskap starts them together and goes on when all
            # are done; each is drawn under it with its own agent.
            n = _blank(nid[s], kind="check", row=row, label="At once", haskap=True,
                       owner="haskap", sub=f"{len(st.group)} steps together",
                       detail="Haskap: these steps run together; it goes on when every one is "
                              "done." + head)
            for j, m in enumerate(st.group):
                mst = loop_spec.states[m]
                r = roles.get(mst.agent) or {}
                slot = (r.get("slots") or [""])[0]
                src = slot_nodes.get(slot) or {}
                cn = _blank(f"state:{b.id}:{m}", kind="agent", parent=nid[s], row=row, order=j,
                            agent=slot, role=r.get("role", ""), owner=b.id,
                            label=titles.get(mst.agent) or src.get("label") or _humane(m),
                            sub=ACTION_WORDS[mst.action] + (f" · {mst.schema_}"
                                                            if mst.schema_ and not steps
                                                            else ""),
                            assignment=mst.assignment, detail=mst.assignment,
                            planned_model=copy.deepcopy(src.get("planned_model") or {}),
                            planned_connection=copy.deepcopy(src.get("planned_connection")
                                                             or {}))
                _runs_as(cn, mst.agent, prof_names)
                nodes.append(cn)
                edges.append(_edge(nid[s], cn["id"], "delegation", "at once"))
        elif st.action == "fanout":
            lead = next((r for r in roles.values() if r.get("role") != "helper"
                         and r["key"] == roles.get(st.agent, {}).get("helper_of")), {})
            slot = (lead.get("slots") or [""])[0]
            src = slot_nodes.get(slot) or {}
            n = _blank(nid[s], kind="agent", role=lead.get("role", ""), agent=slot, row=row,
                       label=titles.get(lead.get("key", "")) or src.get("label") or "Lead",
                       sub=f"Helpers in parallel, up to {bounds.get('concurrency', '?')}",
                       owner=b.id,
                       assignment=st.assignment, detail=(st.assignment + head).strip(),
                       planned_model=copy.deepcopy(src.get("planned_model") or {}),
                       planned_connection=copy.deepcopy(src.get("planned_connection") or {}))
            _runs_as(n, lead.get("key", ""), prof_names)
            for j, h in enumerate(helper_nodes.get(slot) or []):
                hn = _blank(f"{nid[s]}:{h['agent']}", kind="helper", parent=nid[s], row=row,
                            order=j, agent=h["agent"], role="helper", owner=b.id,
                            label=h.get("label") or "Research helper", sub="One sub-question each",
                            assignment=st.assignment, required=True,
                            planned_model=copy.deepcopy(h.get("planned_model") or {}),
                            planned_connection=copy.deepcopy(h.get("planned_connection") or {}),
                            detail="Admitted by Haskap under the lead, one per open question, "
                                   "through the run's delegation tree.")
                nodes.append(hn)
                edges.append(_edge(nid[s], hn["id"], "delegation", "Required"))
        else:
            word = (CHECK_WORDS.get(st.check) if st.action == "check" else
                    MEASURE_WORDS.get(st.purpose) if st.action == "measure" else
                    {"judge": "Tests, checks and reviews", "select": "Best verified kept",
                     "report": "Haskap writes the report", "human": "You review the artifacts"}.get(
                        st.action, _humane(s)))
            title = (CHECK_TITLES.get(st.check) if st.action == "check" else
                     MEASURE_TITLES.get(st.purpose) if st.action == "measure" else
                     OTHER_TITLES.get(st.action)) or _humane(s)
            n = _blank(nid[s], kind="human" if st.action == "human" else "check", row=row,
                       label=title, haskap=st.action != "human",
                       owner="person" if st.action == "human" else "haskap",
                       sub=ACTION_WORDS[st.action],
                       detail=("You: " if st.action == "human" else "Haskap: ") + word + "." + head
                       + (" Network off, in a fresh copy; the evaluator and protected inputs "
                          "come from Haskap's own copy." if st.action == "measure" else ""))
        if st.iteration:
            n["loop"] = "Iteration head"
        n["order"] = [x for x in live if col[x] == col[s]].index(s)
        nodes.append(n)
        doc = next((r for r in roles.values() if r.get("role") == "documentation"), doc)
        # The engine's own rule (loop.engine.Engine._not_documented): never on
        # a tests-only build (a reproduction) or a report loop's research code.
        from harness.loop.repair import TESTS_ONLY

        ships = any(x.action == "judge" for x in loop_spec.states.values())
        if (doc is not None and st.action == "build" and ships and s not in adopts
                and st.schema_ not in TESTS_ONLY):
            # The Documentation role runs after every build, before Haskap's
            # verification, when its rule holds for the change
            # (harness.specialists.documentation): its own role and stage,
            # drawn beside the build it follows, never as a builder's helper.
            from harness.specialists.documentation import RULE

            dslot = (doc.get("slots") or [""])[0]
            dsrc = slot_nodes.get(dslot) or {}
            dn = _blank(f"{nid[s]}:documentation", kind="agent", parent=None, row=row,
                        order=n["order"] + 0.5, agent=dslot, role="documentation", owner=b.id,
                        label=titles.get(doc.get("key", "")) or "Documentation",
                        sub="After the build, when its rule holds", conditional=True,
                        assignment=("Update the project's Markdown documentation to match the "
                                    "change; Markdown files only."),
                        planned_model=copy.deepcopy(dsrc.get("planned_model") or {}),
                        planned_connection=copy.deepcopy(dsrc.get("planned_connection") or {}),
                        detail=RULE)
            _runs_as(dn, doc.get("key", ""), prof_names)
            nodes.append(dn)
            # The step is conditional (its card is drawn dashed); the moves
            # into and out of it are moves like any other.
            edges.append(_edge(nid[s], dn["id"], "handoff", "when its rule holds", title=RULE))
            # On to what verifies the build (the state a committed build goes to).
            on = next((t.target for t in st.next if t.guard in ("else", "")), None)
            if on is not None and loop_spec.states[on].action != "end":
                edges.append(_edge(dn["id"], nid[on], "handoff", "Candidate",
                                   title="After Documentation's update, "
                                   "when its rule held: the build with its Markdown changes."))
    end_row = f"row:{b.id}:ends"
    rows.append({"id": end_row, "label": "Ends" if solo else "Steps end" if steps
                 else f"{b.short or b.name} ends",
                 "within": "", "machine": b.id})
    words = b.outcomes or {}
    for j, s in enumerate(ends):
        kind = loop_spec.states[s].outcome
        nodes.append(_blank(nid[s], kind="outcome", row=end_row, order=j, owner=b.id,
                            # The work's own word for it, where it has one ("Not
                            # reproduced"), as the run header and Activity say it.
                            label=b.outcome_titles.get(kind) or OUTCOME_WORDS.get(kind, kind),
                            sub=(_humane(s) if sum(loop_spec.states[x].outcome == kind for x in ends) > 1
                                 else " ".join(kind.split("_"))),
                            outcome=kind, detail=words.get(kind, "")))
    pos = {s: i for i, s in enumerate(order)}
    by_node = {n["id"]: n for n in nodes}
    for s in live:
        nxt = loop_spec.states[s].next
        if s in adopts:
            # An adopted candidate is one: only the way on with it is taken.
            nxt = [t for t in nxt if t.guard in ("else", "")] or nxt
        moves = []
        for t in nxt:
            back = pos[t.target] <= pos[s] and loop_spec.states[t.target].action != "end"
            whole = guard_words(t.guard, len(nxt) == 1)
            to = ((b.outcome_titles.get(loop_spec.states[t.target].outcome)
                   or OUTCOME_WORDS[loop_spec.states[t.target].outcome]).lower()
                  if loop_spec.states[t.target].action == "end"
                  else (by_node.get(nid[t.target]) or {}).get("label") or _humane(t.target))
            moves.append(f"{whole or 'then'} → {to}")
            # A move is a solid line with its condition on it: only
            # a step that runs on a condition is drawn dashed, never a move.
            edges.append(_edge(nid[s], nid[t.target], "handoff",
                               guard_short(t.guard, len(nxt) == 1),
                               back=back, guard=t.guard, title=whole))
        if len(nxt) > 1 and nid[s] in by_node:
            # Every condition in full where it is decided: the state's details.
            n = by_node[nid[s]]
            n["detail"] = (n.get("detail") or "").rstrip() + " Moves on: " + "; ".join(moves) + "."
            n["moves"] = moves
    # De-duplicate (two guards to the same state: their words joined).
    merged: dict[str, dict] = {}
    for e in edges:
        if e["id"] in merged:
            m = merged[e["id"]]
            m["title"] = " or ".join(x for x in (m["title"], e["title"]) if x)
            m["_n"] = m.get("_n", 1) + 1
        else:
            merged[e["id"]] = e
    for m in merged.values():
        # Several conditions to one state: the first, and how many more (the
        # whole of them is the tooltip and the state's details).
        n = m.pop("_n", 1)
        if n > 1:
            m["label"] = f"{m['label']} (+{n - 1})"
    return rows, nodes, list(merged.values()), nid[loop_spec.start], {
        loop_spec.states[s].outcome: nid[s] for s in ends}


# Returns ({slot id: its top-level agent node}, {slot id: its helper nodes}) from the
# plan builder's graph g.
def _slot_nodes(g: dict) -> tuple[dict, dict]:
    slots = {n["agent"]: n for n in g["nodes"] if n["kind"] == "agent" and n.get("agent")
             and not n.get("parent")}
    helpers: dict[str, list] = {}
    by_id = {n["id"]: n for n in g["nodes"]}
    for n in g["nodes"]:
        if n["kind"] != "helper":
            continue
        top = n
        while top.get("parent") and top["parent"] in by_id:
            top = by_id[top["parent"]]
        if top.get("agent"):
            helpers.setdefault(top["agent"], []).append(n)
    return slots, helpers


# Adds to each agent step's card what the person set for it (the definition's compiled
# steps): its agent's name ("step_agent") and what it takes and makes, in words ("takes",
# "makes"), so selecting a step shows them; its details say where the work goes from it in
# the step's own words (_step_moves), never the engine's conditions and state ids.
# Side effects: changes the nodes in place.
def _step_facts(nodes: list[dict], params: dict) -> None:
    from harness.workflow import artifacts
    from harness.workflow.composed import COMPONENT

    steps = {s.get("id"): s for s in params.get("steps") or [] if isinstance(s, dict)}
    if not steps:
        return
    order = list(steps)
    moves = _step_moves(list(steps.values()))

    # Returns: The artifact ref in words, with where it comes from.
    def ref(x: dict, taking: bool) -> str:
        kind = artifacts.words(str(x.get("kind") or ""))
        src = str(x.get("from") or "")
        if taking and src and src != "task" and src in steps:
            s = steps[src]
            kind += f" from step {order.index(src) + 1} ({s.get('label') or s.get('agent_name')})"
        elif taking and src == "task" and x.get("kind") != "task":
            kind += " from the task"
        if not taking and x.get("path"):
            kind += f" at {x['path']}"
        return kind

    for n in nodes:
        sid = str(n.get("id") or "").removeprefix(f"state:{COMPONENT}:")
        s = steps.get(sid)
        if s is None or not str(n.get("id") or "").startswith(f"state:{COMPONENT}:"):
            continue
        n["step_agent"] = s.get("agent_name") or s.get("agent") or ""
        n["takes"] = [ref(x, True) for x in s.get("inputs") or [] if isinstance(x, dict)]
        n["makes"] = [ref(x, False) for x in s.get("outputs") or [] if isinstance(x, dict)]
        if sid in moves:
            n["detail"] = moves[sid]


# Returns: {step id: where the work goes from the step, in words}: a review's sending back
#   (to which step, at most how many times), a repeat, what comes next (the next step, Haskap's
#   CAD check, Haskap's final checks or the report) and that the run stops when the step is
#   blocked or fails. For example "Sends the work back to Build the change when it asks for
#   changes, at most 2 times. When it accepts, Haskap's final checks come next. Stops if it is
#   blocked or fails."
def _step_moves(steps: list[dict]) -> dict[str, str]:
    from harness.workflow import composed

    try:
        us = composed.units(steps)
    except (KeyError, TypeError):
        return {}
    name = {s.get("id"): s.get("label") or s.get("agent_name") or s.get("id") for s in steps}
    writes = composed.writes(steps)
    finish = "Haskap's final checks" if writes else "Haskap's report"

    # Returns: k times in words ("1 time", "2 times").
    def times(k: int) -> str:
        return f"{k} time" + ("" if k == 1 else "s")

    # Returns: A condition id in words, lower case ("when the last review accepts the work").
    def lower(cond: str) -> str:
        return composed.CONDITIONS.get(cond, cond).lower()

    out: dict[str, str] = {}
    for i, u in enumerate(us):
        later = next((x for x in us[i + 1:] if not x[0].get("when")), None)
        cond = us[i + 1:us.index(later) if later else len(us)]
        nxt = " and ".join(name[x["id"]] for x in later) if later else finish
        from harness.workflow import artifacts

        cad = any("cad" in artifacts.checks_for([s]) for s in u)
        for s in u:
            said: list[str] = []
            k = int(s.get("revisions") or 0)
            review = s.get("mode") == "review"
            if review and k and s.get("of") in name:
                said.append(f"Sends the work back to {name[s['of']]} when it asks for changes, "
                            f"at most {times(k)}.")
            rep = s.get("repeat") if isinstance(s.get("repeat"), dict) else None
            if rep and rep.get("until"):
                back = name.get(rep.get("from")) if rep.get("from") not in ("", s.get("id")) else ""
                until = lower(rep["until"]).removeprefix("when ")
                more = int(rep.get("max") or 1)
                said.append(f"Runs again{' from ' + back if back else ''} until {until}, "
                            f"at most {more} more "
                            f"time{'' if more == 1 else 's'}.")
            when = "".join(f"; first to {name[x[0]['id']]} {lower(x[0]['when'])}" for x in cond)
            said.append(("When it accepts, the work goes on to " if review else
                         "Then the work goes on to ") + ("Haskap's CAD check" if cad else nxt)
                        + when + ".")
            said.append("Stops if it is blocked or fails.")
            out[str(s.get("id"))] = " ".join(said)
    return out


# Draws a stacked loop plan's graph: Haskap's task check, each phase in order (a loop as
# its machine, a preparation phase as its agents), the hand-offs between phases labelled
# with what they carry, the reviewers and checks inside the final verdict (or each
# verdict), and Haskap's final checks and the approval (or the report).
# Inputs: g is the plan builder's graph, whose agent nodes carry each slot's planned model.
# Returns: a new graph with g's other keys, new rows/nodes/edges/loops, "stack.phases"
#   and "groups"; nodes taken from g for the task check and final steps are updated in place.
def plan(g: dict, definition: dict) -> dict:
    from harness.workflow import blueprints as bp
    from harness.workflow import composed as composed_mod

    p = ((definition or {}).get("stack") or {}).get("plan") or {}
    phases = p.get("phases") or []
    params = (definition or {}).get("parameters") or {}
    try:
        # A person's agent steps stand for an in-memory blueprint of their own.
        bps = bp.with_steps(params.get("steps"), params.get("stack"))
    except ValueError:
        bps = bp.blueprints()
    slots, helpers = _slot_nodes(g)
    by_id = {n["id"]: n for n in g["nodes"]}
    rows: list[dict] = [{"id": "row:ticket", "label": "Task", "within": ""}]
    nodes: list[dict] = [by_id.get("step:ticket") or _blank("step:ticket", label="Task checked",
                                                           step="ticket")]
    nodes[0].update(owner="haskap", haskap=True)
    edges: list[dict] = []
    loops: list[dict] = []
    prev_out: list[tuple[str, str]] = [("step:ticket", "")]   # (node, words of what it hands on)
    services = [ph for ph in phases if ph.get("kind") == "service"]
    judges: list[str] = []
    names = {k: v.name for k, v in bps.items()}
    if composed_mod.COMPONENT in names:
        # The agent steps as the run names them (Haskap's own workflow by its name).
        names[composed_mod.COMPONENT] = composed_mod.name_of(params)
    # A composed plan (harness.loop.handoff): each later loop is
    # handed what its contract names, an earlier loop goes on only from the
    # outcomes its hand-off continues on, and the shared reviews and checks
    # sit inside the final loop's verdict only.
    composed = any("final" in ph for ph in phases if ph.get("kind") == "loop")
    loop_ids = [ph["blueprint"] for ph in phases if ph.get("kind") == "loop"]
    # The Documentation role is the team's (agents.sdk_stages runs it after
    # every committed build, whichever loop made it).
    doc = next((r for ph in phases for r in ph.get("roles") or []
                if r.get("role") == "documentation"), None)
    # The loop whose output the next phase takes, once one has run (its name).
    after_loop = ""
    for ph in phases:
        b = bps.get(ph["blueprint"])
        if b is None or ph.get("kind") == "service":
            continue
        art_ids = [a for a in (ph.get("consumes") or {}) if a in bp.ARTIFACTS]
        carried = [bp.ARTIFACTS[a][0] for a in art_ids]
        how = ""
        if composed and ph.get("handoff"):
            arts = [a for a in ph["handoff"].get("artifacts") or () if isinstance(a, dict)]
            art_ids = [str(a["artifact"]) for a in arts]
            carried = [bp.ARTIFACTS[a["artifact"]][0] if a["artifact"] in bp.ARTIFACTS
                       else a["artifact"] for a in arts]
            how = " ".join(f"{bp.ARTIFACTS.get(a['artifact'], (a['artifact'],))[0]}: {a.get('how', '')}."
                           for a in arts if a.get("how"))
        if ph.get("kind") == "loop":
            # Where a handed candidate is adopted instead of built.
            frm = names.get(str((ph.get("handoff") or {}).get("from") or ""), "")
            adopts = {str(a["into"]): frm or "the earlier workflow"
                      for a in ((ph.get("handoff") or {}).get("artifacts") or ()) if composed
                      and isinstance(a, dict) and a.get("artifact") == "candidate" and a.get("into")}
            r, n, e, start, ends = _machine(b, ph, slots, helpers, solo=False, adopts=adopts,
                                            doc=doc)
            uses: list[dict] = []
            if not after_loop:
                # What the first loop uses (the task check, the workflows
                # before it) stands in the column to its left, where its
                # workflow draws its inputs.
                for row in rows:
                    row["side_of"] = b.id
            elif art_ids:
                # What an earlier loop hands it: in that column too, one card
                # each, as its workflow draws what it uses.
                from harness.ui.blueprint_graph import _io

                frm_name = names.get(str((ph.get("handoff") or {}).get("from") or ""), "") or after_loop
                urow = f"row:{b.id}:uses"
                rows.append({"id": urow, "label": "Uses", "within": "", "side_of": b.id})
                for i, art in enumerate(art_ids):
                    name, what = bp.ARTIFACTS.get(art, (art, ""))
                    io = _io(f"io:{b.id}:in:{art}", name, f"From {frm_name}", urow, i, what, "input",
                             False)
                    io.update(owner=b.id, artifact=art)
                    uses.append(io)
                if composed and "evaluator" in ((ph.get("handoff") or {}).get("keeps") or ()):
                    # A check it keeps of the earlier loop's: Refine against
                    # a rubric after Improve a measured result keeps its evaluator.
                    name, what = bp.ARTIFACTS.get("evaluator", ("Fixed evaluator", ""))
                    io = _io(f"io:{b.id}:in:evaluator", name, f"Kept from {frm_name}", urow,
                             len(uses), (what + " " if what else "") + "Haskap re-measures every "
                             "version this workflow judges with it; a version that misses the "
                             f"target {frm_name} reached is not verified.", "input", False)
                    io.update(owner=b.id, artifact="evaluator", kept=True)
                    uses.append(io)
                nodes += uses
            rows += r
            nodes += n
            edges += e
            loops.append({"id": f"loop:{b.id}", "label": f"{names.get(b.id, b.name)}: up to "
                          f"{(ph.get('bounds') or {}).get('iterations', '?')} iterations",
                          "rows": [x["id"] for x in r if x.get("within")], "round": 0,
                          "max_rounds": 0, "blueprint": b.id})
            mine = [x["id"] for x in n if x.get("sub") == ACTION_WORDS["judge"]]
            judges = mine if composed and ph.get("final") else judges if composed else judges + mine
            for frm, when in prev_out:
                for to in [x["id"] for x in uses] or [start]:
                    edges.append(_edge(frm, to, "handoff", "" if uses else " and ".join(carried)
                                       if frm != "step:ticket" else "Checked task",
                                       carries=carried,
                                       title=" ".join(x for x in (
                                           f"Handed on when it ends {when}." if when else "",
                                           how) if x)))
            for x in uses:
                edges.append(_edge(x["id"], start, "handoff", "", carries=[x["label"]]))
            after_loop = names.get(b.id, b.name)
            # One hand-off on, from the first end that hands on (the others
            # that do are named on it), not a line from each. A composed
            # plan's earlier loop goes on only from what its hand-off
            # continues on; any other ending ends the run there.
            later = loop_ids[loop_ids.index(b.id) + 1:] if b.id in loop_ids else []
            nxt = next((x for x in phases if x.get("blueprint") in later[:1]), {})
            cont = (nxt.get("handoff") or {}).get("continue_on") if composed and nxt else None
            on = [k for k in (cont or ("completed", "negative_result", "target_unmet")) if k in ends]
            if composed and later:
                for k, nid in ends.items():
                    if k not in on:
                        stop = next(x for x in n if x["id"] == nid)
                        stop["detail"] = ((stop.get("detail") or "").rstrip() + " Ends the run here: "
                                          + _join([names.get(x, x) for x in later])
                                          + " does not start (a later workflow goes on only from a "
                                          "completed, verified artifact).").strip()
            prev_out = [(ends[on[0]], _join([(b.outcome_titles.get(k) or OUTCOME_WORDS[k]).lower()
                                             for k in on], "or"))] \
                if on else []
        else:
            row = f"row:phase:{b.id}"
            rows.append({"id": row, "label": b.short or b.name, "within": ""})
            mine = [s for s in (p.get("slots") or []) if s.get("component") == b.id]
            first = ""
            for i, s in enumerate(mine):
                src = slots.get(s["id"])
                if src is None:
                    continue
                n = copy.deepcopy(src)
                n.update(row=row, order=i, owner=b.id,
                         assignment=next((r.responsibility for r in b.roles
                                          if r.profile in (s.get("profile"),)), n.get("assignment")))
                nodes.append(n)
                for h in helpers.get(s["id"]) or []:
                    hn = copy.deepcopy(h)
                    hn.update(row=row, owner=b.id)
                    nodes.append(hn)
                    edges.append(_edge(n["id"], hn["id"], "delegation",
                                       "Required" if b.delegation and b.delegation.required
                                       else ""))
                first = first or n["id"]
            if first:
                for frm, _when in prev_out:
                    edges.append(_edge(frm, first, "handoff",
                                       " and ".join(carried) if frm != "step:ticket"
                                       else "Checked task", carries=carried))
                prev_out = [(first, "")]
    if services:
        row = "row:services"
        final_name = next((names.get(ph["blueprint"], ph["blueprint"]) for ph in phases
                           if ph.get("kind") == "loop" and ph.get("final")), "") if composed else ""
        # ``across``: the checks of one verdict side by side (they run together).
        rows.append({"id": row, "label": f"Inside {final_name}'s final verdict" if final_name
                     else "Inside each verdict", "within": "", "across": True})
        k = 0
        for ph in services:
            mine = [s for s in (p.get("slots") or []) if s.get("component") == ph["blueprint"]]
            for s in mine:
                src = slots.get(s["id"])
                if src is None or s.get("role") in NEVER_IN_A_LOOP:
                    continue
                n = copy.deepcopy(src)
                n.update(row=row, order=k, owner=ph["blueprint"],
                         detail=f"Part of {names.get(ph['blueprint'], ph['blueprint'])}: runs "
                                + (f"inside {final_name}'s final verdict, on the run's final "
                                   "candidate only; the earlier loops' verdicts are their own."
                                   if final_name else "inside the loop's verdicts on each candidate."))
                k += 1
                nodes.append(n)
                for j in judges:
                    edges.append(_edge(j, n["id"], "handoff", ""))
        # The dependency check runs inside a verdict that offers a candidate
        # only when the candidate changes a dependency manifest
        # (harness.loop.judge._dependency_check); otherwise it is recorded as
        # skipped. Its card is drawn as conditional, with its reason; the
        # moves into it are solid, the rule on them.
        last = next((bps.get(ph["blueprint"]) for ph in reversed(phases)
                     if ph.get("kind") == "loop"), None)
        dep = next((x for x in g["nodes"] if x.get("role") == "dependency_check"
                    and x["kind"] == "agent"), None)
        if last is not None and dep is not None and any(o.artifact == "candidate"
                                                        for o in last.outputs):
            from harness.ui.run_graph import short_rule

            rule = ("Runs inside the verdict only when the candidate changes a dependency manifest "
                    "(a new or changed dependency); otherwise it is recorded as skipped.")
            n = copy.deepcopy(dep)
            n.update(row=row, order=k, owner="haskap", conditional=True,
                     sub=short_rule("If a dependency manifest changed", tag=True),
                     detail=rule, rule=rule)
            nodes.append(n)
            for j in judges:
                edges.append(_edge(j, n["id"], "handoff", short_rule("dependency manifest", tag=True),
                                   title=rule))
    tail = ["gate", "approve"] if "step:gate" in by_id else ["report", "read"]
    words = {"gate": "Final checks", "approve": "Your approval", "report": "Report written",
             "read": "You read the report"}
    last = None
    for step in tail:
        src = by_id.get(f"step:{step}") or _blank(f"step:{step}", step=step,
                                                   kind="human" if step in ("approve", "read")
                                                   else "check", label=words[step])
        src.update(row=f"row:{step}", owner="haskap", haskap=True)
        if step in bp.GATES:
            src["detail"] = "Haskap gate: " + bp.GATES[step]["does"]
        rows.append({"id": f"row:{step}", "label": words[step], "within": ""})
        nodes.append(src)
        if last is None:
            for frm, _ in prev_out:
                edges.append(_edge(frm, src["id"], "handoff", ""))
        else:
            edges.append(_edge(last, src["id"], "handoff", ""))
        last = src["id"]
    _step_facts(nodes, params)
    out = {**g, "rows": rows, "nodes": nodes, "edges": edges, "loops": loops}
    out["stack"] = {**(g.get("stack") or {}), "phases": [
        {"blueprint": ph["blueprint"], "kind": ph.get("kind"), "consumes": ph.get("consumes"),
         "bounds": ph.get("bounds") or {}} for ph in phases]}
    # A plan of several workflows: each a group the page can fold.
    out["groups"] = groups(out)
    return out


# Groups a plan of several workflows (stack.phases) into one foldable group per workflow
# (its rows, cards, name and a one-line summary) plus one for the checks inside the
# final verdict.
# Inputs: preview False is a run: nodes hold what happened, phases is
#   composition.read's phases, ended each loop's recorded outcome, iterations each
#   loop's latest; over means the run has ended, so a workflow that did not run is "Did
#   not start".
# Returns: the list of groups; [] for a preview of one workflow or when nothing groups.
def groups(g: dict, nodes: list[dict] | None = None, *, preview: bool = True,
           phases: list[dict] | None = None, ended: dict | None = None,
           iterations: dict | None = None, over: bool = False) -> list[dict]:
    from harness.ui.context_view import _blueprint_name, outcome_words

    nodes = g.get("nodes") if nodes is None else nodes
    plan = [ph for ph in (g.get("stack") or {}).get("phases") or [] if ph.get("kind") != "service"]
    # A preview of one workflow is that workflow; a run's (one loop and its
    # verdict) folds on a narrow screen like any other.
    if not plan or (len(plan) < 2 and preview):
        return []
    ran = {p["blueprint"]: p for p in phases or [] if isinstance(p, dict)}
    # Each workflow by the name the graph's stack gives it (the agent steps as the run names
    # them, stack.names), else its blueprint's.
    from harness.workflow import blueprints as bp

    current = bp.blueprints()
    named = {c.get("id"): current[c["id"]].name if c.get("id") in current else c.get("name")
             for c in (g.get("stack") or {}).get("components") or ()
             if isinstance(c, dict) and c.get("name")}
    loops = [ph["blueprint"] for ph in plan if ph.get("kind") == "loop"]
    final = loops[-1] if loops else ""
    did = ("working", "waiting", "queued", "paused", "completed", "blocked", "failed", "warning",
           "interrupted", "stopped")
    out = []
    for ph in plan:
        bid = ph["blueprint"]
        loop = ph.get("kind") == "loop"
        prefix = f"row:{bid}:" if loop else f"row:phase:{bid}"
        rows = [r["id"] for r in g.get("rows") or [] if r["id"].startswith(prefix)]
        mine = [n["id"] for n in nodes if n.get("row") in rows]
        if not rows or not mine:
            continue
        tops = [n for n in nodes if n.get("row") in rows and not n.get("parent")]
        states = [n for n in tops if str(n["id"]).startswith("state:") and n.get("kind") != "outcome"
                  and len(str(n["id"]).split(":")) == 3]
        if preview:
            state = "planned"
            most = (ph.get("bounds") or {}).get("iterations", "?")
            words = ([f"{len(states)} steps", f"up to {most} iterations"] if loop
                     else [f"{len(tops)} agent{'s' if len(tops) != 1 else ''}", "once, before the loops"])
        else:
            p = ran.get(bid) or {}
            o = (ended or {}).get(bid) or {}
            seen = [n.get("state") for n in tops]
            words = []
            if o:
                kind, status = str(o.get("kind") or ""), str(o.get("status") or "")
                state = {"completed": "completed", "external_blocker": "blocked"}.get(kind, "warning")
                words.append(outcome_words(kind, bid, status) + (", handed on" if status == "handed_on" else ""))
            elif any(x in ("working", "waiting", "queued") for x in seen):
                state, words = "working", ["Running"]
            elif "paused" in seen:
                state, words = "paused", ["Paused"]
            elif any(x in did for x in seen):
                done = all(x in ("completed", "skipped") for x in seen if x not in ("not_reached", "planned"))
                state = "completed" if (done and not loop) else "stopped" if over else "working"
                words.append({"completed": "Completed", "stopped": "Stopped", "working": "Running"}[state])
            elif p.get("state") == "not_started" or over:
                why = str(p.get("reason") or "").removeprefix(f"{named.get(bid) or _blueprint_name(bid)} did not start: ")
                state, words = "not_reached", ["Did not start" + (f": {why}" if why else "")]
            else:
                state, words = "planned", ["Not started yet"]
            where = sorted({(n.get("in_run") or {}).get("short", "") for n in tops if n.get("state") in did} - {""})
            if not loop and where and state == "completed":
                words[-1] += f" in run {where[-1]}"
            it = int(o.get("iterations") or 0) or int((iterations or {}).get(bid) or 0)
            if loop and it:
                words.append(f"{it} iteration{'s' if it != 1 else ''}")
            best = o.get("best") if isinstance(o.get("best"), dict) else {}
            if best and best.get("candidate_id"):
                words.append(f"best {best['candidate_id']}"
                             + (f" ({str(best.get('commit'))[:7]})" if best.get("commit") else ""))
            elif p.get("handed_out"):
                words.append("handed " + p["handed_out"][:1].lower() + p["handed_out"][1:])
        out.append({"id": f"group:{bid}", "blueprint": bid, "kind": ph.get("kind"),
                    "label": named.get(bid) or _blueprint_name(bid), "rows": rows, "nodes": mine, "state": state,
                    "summary": " · ".join(w for w in words if w), "final": bid == final})
    if not out or (len(out) < 2 and preview):
        return []
    # The reviews and checks inside the final verdict: one group too, so a
    # narrow screen can fold them into one card with the verdict's words.
    rows = [r["id"] for r in g.get("rows") or [] if r["id"] == "row:services"]
    mine = [n["id"] for n in nodes if n.get("row") in rows]
    if rows and mine:
        done = [n for n in nodes if n.get("row") in rows and not n.get("parent")]
        fin = (ran.get(final) or {}).get("verdict") or []
        seen = [n.get("state") for n in done]
        from harness.ui.run_graph import STATE_LABEL

        said = fin or [f"{n.get('label')}: {STATE_LABEL.get(n.get('state') or '', n.get('state')).lower()}"
                       for n in done if n.get("state") in did or n.get("state") == "skipped"]
        state = ("planned" if preview else
                 "working" if any(x in ("working", "waiting", "queued") for x in seen) else
                 "failed" if any(x in ("failed", "blocked") for x in seen)
                 or any(" failed" in w for w in fin) else
                 "warning" if any(x in ("warning", "interrupted", "stopped", "paused") for x in seen) else
                 # Completed only when every check is (or was skipped).
                 "completed" if fin or (any(x == "completed" for x in seen) and all(
                     x in ("completed", "skipped", "not_applicable") for x in seen)) else
                 "not_reached" if over else "planned")
        # Its cards say each check; the group says the outcome (the whole
        # verdict is the line above the graph, not repeated here).
        head = (ran.get(final) or {}).get("verdict_headline") or ""
        out.append({"id": "group:verdict", "blueprint": "", "kind": "verdict",
                    "label": "Final verdict", "rows": rows, "nodes": mine, "state": state,
                    "summary": head if (head and not preview) else ", ".join(said) if (said and not preview)
                    else "Not reached" if state == "not_reached"
                    else f"{len(done)} checks on the final candidate", "final": False})
    return out


# Draws loop blueprint bid alone: what it uses, its machine and what it produces, with
# the library card, a one-blueprint "stack" marked "fragment", and a "version" digest.
# Errors: KeyError for an unknown bid or a plan with no phase for it; errors of
#   v4.build_parameters and v4.canonical pass through.
def fragment(bid: str, config, config_path) -> dict:
    from harness.ui import run_graph
    from harness.workflow import agents, v4
    from harness.workflow import blueprints as bp

    bps = bp.blueprints()
    b = bps[bid]
    ids = bp.context_of(bid)
    params = v4.build_parameters(config, ids)
    derived = agents.derive(params)
    definition = v4.canonical(derived, config, config_path)
    team = agents.team_view(derived, problems=[])
    base = run_graph._PlanBuilder(definition, team).plan()
    slots, helpers = _slot_nodes(base)
    phase = next((ph for ph in definition["stack"]["plan"]["phases"]
                  if ph["blueprint"] == bid), None)
    if phase is None:
        raise KeyError(f"the plan has no phase for {bid}")
    rows, nodes, edges, start, ends = _machine(b, phase, slots, helpers, solo=True)
    ins = [p for p in b.inputs]
    # What it uses stands in a column to the left of its machine (``side_of``),
    # where a plan or a run draws what it was given; what it produces ends
    # the machine's last section (``machine``).
    rows = [{"id": "row:in", "label": "Uses", "within": "", "side_of": b.id}] + rows \
        + [{"id": "row:out", "label": "Produces", "within": "", "machine": b.id}]
    made_by = {a: [x.short or x.name for x in bps.values() if x.id != b.id
                   and any(p.artifact == a for p in x.outputs)] for a in bp.ARTIFACTS}
    used_by = {a: [x.short or x.name for x in bps.values() if x.id != b.id
                   and any(p.artifact == a for p in x.inputs)] for a in bp.ARTIFACTS}
    from harness.ui.blueprint_graph import _io, _join

    io_nodes = []
    for i, p in enumerate(ins):
        name, what = bp.ARTIFACTS[p.artifact]
        frm = ("From Haskap's task check" if p.artifact == "task" else
               "From the task's own section" if p.artifact in bp.TICKET_INPUTS
               and not made_by[p.artifact] else
               "From " + _join(made_by[p.artifact], "or")
               + (" or the task" if p.artifact in bp.TICKET_INPUTS else ""))
        io_nodes.append(_io(f"io:in:{p.artifact}", name, frm, "row:in", i, what, "input",
                            p.optional))
        edges.append(_edge(f"io:in:{p.artifact}", start, "handoff", ""))
    kinds = [k for k in ("completed", "negative_result", "target_unmet") if k in ends]
    when = _join([(b.outcome_titles.get(k) or OUTCOME_WORDS[k]).lower() for k in kinds], "or")
    for i, p in enumerate(b.outputs):
        name, what = bp.output_words(b.id, p.artifact)
        to = used_by[p.artifact]
        if p.artifact == "candidate":
            to = to + ["Haskap's final checks", "your approval"]
        words = "To " + _join(list(dict.fromkeys(to))) if to else "Recorded with the run"
        node = _io(f"io:out:{p.artifact}", name, words, "row:out", i, what, "output",
                   p.conditional)
        node["detail"] = f"Produced when it ends {when}. " + node["detail"]
        io_nodes.append(node)
    if kinds and b.outputs:
        # One hand-off from the ends to what it produces (the same for each of
        # those ends), not one line from every end to every output.
        edges.append(_edge(ends[kinds[0]], f"io:out:{b.outputs[0].artifact}", "handoff",
                           "Produces",
                           title=f"Produced when it ends {when}."))
    nodes = io_nodes + nodes
    card = bp.library_card(b)
    g = {**{k: v for k, v in base.items() if k not in ("rows", "nodes", "edges", "loops")},
         "rows": rows, "nodes": nodes, "edges": edges,
         "loops": [{"id": f"loop:{b.id}", "label": f"Up to "
                    f"{(phase.get('bounds') or {}).get('iterations', '?')} iterations",
                    "rows": [r["id"] for r in rows if r.get("within")], "round": 0,
                    "max_rounds": 0, "blueprint": b.id}],
         "blueprint": card, "title": b.name}
    g["stack"] = {"components": [{"id": b.id, "name": b.name, "short": b.short or b.name}],
                  "plan_sha256": "", "fragment": True, "gates": card["gates"],
                  "phases": [{"blueprint": b.id, "kind": "loop",
                              "bounds": phase.get("bounds") or {}}]}
    g.pop("version", None)
    g["version"] = hashlib.sha256(json.dumps(g, sort_keys=True, default=str)
                                  .encode()).hexdigest()[:20]
    return g


# Returns a loop blueprint's structure only (states with their actions, transitions,
# roles, inputs, outputs, success outcomes) and its "sha256": what makes two workflows
# the same work or not.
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
