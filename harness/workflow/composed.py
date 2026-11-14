# harness/workflow/composed.py
# Purpose: Agent steps on the loop engine: compiles a person's steps into one loop machine, its roles, slots and step table.
# Used by: harness.workflow.custom_workflows, harness.workflow.blueprints, harness.workflow.stack,
#   harness.workflow.v4, harness.workflow.resolve, harness.loop.calls, harness.agents.chain,
#   harness.record.run_build.
#
# A custom workflow made agent by agent (custom_workflows, stages of type "agent")
# runs on the loop engine as one generated loop phase, never on an engine of its
# own. to_parameters records the steps as parameters.steps (step(): each with its
# agent, mode, assignment, inputs, outputs, needs and rules); from them:
#   blueprint()  an in-memory loop blueprint "agent-steps" for blueprints.compose,
#                whose roles are the steps (key = step id) on the protocol
#                profiles Haskap runs them as (MODES);
#   machine()    its closed-vocabulary state machine (harness.loop.spec):
#                a work step that changes files is a build with the StepOut
#                answer, one that reads is a read-only call, a review is a
#                review call on the current candidate; steps run alongside are
#                one parallel state; "when" conditions are transition guards;
#                a review's revisions and a step's repeats are back edges
#                bounded by step_rounds_left; a change ends with Haskap's
#                judge (final checks, independent review, your approval), a
#                read-only workflow with Haskap's report;
#   slots        one model slot per step (resolve.step_slots: "step-<id>"),
#                filled by the step's agent with its own chain, so two steps
#                of one engine role are two agents.
# The run keeps the plan's machine; a resume rebuilds it from the record
# (engine.phase_from), never from the person's saved workflow. No model,
# network or SDK imports.

from __future__ import annotations

import hashlib
import json
from typing import Any

# The component id the steps take in a stack, and how it is named.
COMPONENT = "agent-steps"
NAME = "Your steps"
# A step's model slot (and team agent id): "step-<step id>".
SLOT_PREFIX = "step-"
# How Haskap runs each kind of step: (engine role, protocol profile it runs as).
MODES: dict[str, tuple[str, str]] = {"write": ("builder", "builder"),
                                     "read": ("rnd_compare", "research"),
                                     "review": ("evaluator", "evaluator")}
# The closed list of conditions a step may run under or repeat until, with their words.
CONDITIONS: dict[str, str] = {
    "review_accepted": "When the last review accepts the work",
    "review_revise": "When the last review asks for changes",
    "review_cannot_verify": "When the last review cannot verify the work",
    "step_done": "When the step says its work is finished",
}
MAX_STEPS = 12
MAX_REVISIONS = 3
MAX_REPEAT = 6
# The ends a generated machine may have, with what each means.
_ENDS: dict[str, tuple[str, str]] = {
    "done": ("completed", "Every step finished and Haskap's checks passed."),
    "blocked": ("external_blocker", ("A step could not go on: it gave no usable answer, not "
                                     "the outputs it must make, or asked a question; why is "
                                     "named.")),
    "unmet": ("target_unmet", ("A review still asked for changes, a repeated step was still "
                               "not finished, or a step still had not made an output it must "
                               "make, when its rounds were used up; what is named.")),
    "unverified": ("external_blocker", ("A review could not verify the work, or Haskap's "
                                        "final checks did not pass; why is named.")),
}


# Returns: The step slot id of step id sid.
def slot_id(sid: str) -> str:
    return SLOT_PREFIX + sid


# Returns: How the agent steps of parameters are named: Haskap's own workflow they are
#   (harness.workflow.builtin_workflows.of) by its name in this build, else NAME.
def name_of(params: Any) -> str:
    from harness.workflow import builtin_workflows

    own = builtin_workflows.of(params)
    return own["name"] if own is not None else NAME


# Returns: The steps of parameters ([] when there are none).
def steps_of(params: Any) -> list[dict]:
    steps = params.get("steps") if isinstance(params, dict) else None
    return [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []


# Returns: True when a step changes files (the workflow then makes a candidate).
def writes(steps: list[dict]) -> bool:
    return any(s.get("mode") == "write" for s in steps)


# Returns: The steps in run units: a list of lists, consecutive steps that run alongside
#   one another ("with" naming a step of the unit) forming one unit.
def units(steps: list[dict]) -> list[list[dict]]:
    out: list[list[dict]] = []
    for s in steps:
        if out and s.get("with") and s["with"] in {x["id"] for x in out[-1]}:
            out[-1].append(s)
        else:
            out.append([s])
    return out


# Returns: The state name of a unit: its step's id, or "together-<first id>" for steps
#   run alongside one another.
def unit_name(unit: list[dict]) -> str:
    return unit[0]["id"] if len(unit) == 1 else "together-" + unit[0]["id"]


# Returns: The guard expression of a condition id ("not <id>" when negated).
def _guard(cond: str, negated: bool = False) -> str:
    return ("not " if negated else "") + cond


# Returns: The transitions out of unit i towards what runs next: each later unit with a
#   condition is entered when it holds; the first without one (or the finish) otherwise.
#   After a review, going on needs the review's acceptance: changes still asked end as
#   unmet, anything else as unverified.
def _onward(us: list[list[dict]], names: list[str], i: int, finish: str,
            reviewed: bool) -> list[dict]:
    out: list[dict] = []
    target = finish
    for j in range(i + 1, len(us)):
        when = us[j][0].get("when") or ""
        if when:
            out.append({"if": _guard(when), "to": names[j]})
            continue
        target = names[j]
        break
    if reviewed:
        out += [{"if": "review_accepted", "to": target}, {"if": "review_revise", "to": "unmet"},
                {"else": "unverified"}]
    else:
        out.append({"else": target})
    return out


# Returns: The loop state of one step (no transitions yet).
def _state(s: dict) -> dict:
    mode = s.get("mode")
    st: dict[str, Any] = {"agent": s["id"], "step": s["id"],
                          "assignment": str(s.get("assignment") or "")[:2000]}
    if s.get("needs"):
        st["needs"] = list(s["needs"])
    if s.get("type") == "human":
        st.update(action="human", of=s.get("of") or "", rounds=int(s.get("revisions") or 0))
        return st
    if s.get("entry") and mode == "read":
        # A catalog entry that makes outputs other than a code change: run in a folder of
        # its own (harness.entries.step).
        st.update(action="adapter", entry=s["entry"], entry_point=s.get("entry_point", ""))
        return st
    if mode == "write":
        # Each work step builds on the current candidate (the previous step's, or the
        # one its review sent back), never on a fresh base. A catalog entry's step builds
        # the same way, the entry making the builder's turn (harness.entries.builder).
        st.update(action="build", schema="StepOut", session="continue")
        if s.get("entry"):
            st.update(entry=s["entry"], entry_point=s.get("entry_point", ""))
    elif mode == "read":
        st.update(action="call", schema="StepOut", read_only=True)
    else:
        st.update(action="review", schema="StepReviewOut",
                  rounds=int(s.get("revisions") or 0))
    return st


# Compiles steps into a loop machine (the dict harness.loop.spec.LoopSpec validates).
# Returns: {start, states, bounds, success}. Ends nothing transitions to are left out.
def machine(steps: list[dict]) -> dict:
    us = units(steps)
    names = [unit_name(u) for u in us]
    where = {s["id"]: names[k] for k, u in enumerate(us) for s in u}
    write = writes(steps)
    finish = "final" if write else "report"
    states: dict[str, dict] = {}
    rounds_total = 0
    last_writer = ""
    for i, u in enumerate(us):
        reviewed = any(s.get("mode") == "review" or s.get("type") == "human" for s in u)
        nxt: list[dict] = [{"if": "blocker_open", "to": "blocked"},
                           {"if": "step_failed", "to": "blocked"}]
        writer = any(s.get("mode") == "write" for s in u)
        if writer:
            nxt.append({"if": "no_candidate", "to": "blocked"})
            # A required output missing or invalid in its commit: the unit again
            # within its rounds, told what is missing; then the end, said so.
            nxt += [{"if": "step_output_missing & step_rounds_left", "to": names[i]},
                    {"if": "step_output_missing", "to": "unmet"}]
            last_writer = names[i]
        if len(u) == 1:
            s = u[0]
            st = _state(s)
            if (s.get("mode") == "review" or s.get("type") == "human") \
                    and int(s.get("revisions") or 0) > 0 and s.get("of"):
                nxt.append({"if": "review_revise & step_rounds_left", "to": where[s["of"]]})
                rounds_total += int(s["revisions"])
            rep = s.get("repeat") or None
            if isinstance(rep, dict) and rep.get("until"):
                st["rounds"] = int(rep.get("max") or 1)
                back = where.get(str(rep.get("from") or "")) or names[i]
                nxt.append({"if": _guard(rep["until"], True) + " & step_rounds_left",
                            "to": back})
                nxt.append({"if": _guard(rep["until"], True), "to": "unmet"})
                rounds_total += st["rounds"]
            states[names[i]] = st
        else:
            for s in u:
                states[s["id"]] = _state(s)
            states[names[i]] = {"action": "parallel", "group": [s["id"] for s in u]}
        if writer and not states[names[i]].get("rounds"):
            # The unit's rounds for a missing output: the revisions of the review of
            # its writing step, else 1 (as Haskap's CAD check takes them). A repeat's
            # rounds, when it has one, are its rounds.
            ids = {s["id"] for s in u}
            states[names[i]]["rounds"] = next(
                (int(s.get("revisions") or 0) for s in steps
                 if s.get("mode") == "review" and s.get("of") in ids), 0) or 1
            rounds_total += states[names[i]]["rounds"]
        nxt += _onward(us, names, i, finish, reviewed)
        states[names[i]]["next"] = nxt
    states[names[0]]["iteration"] = True
    if write:
        states["final"] = {"action": "judge", "next": [
            {"if": "verified", "to": "done"},
            {"if": "repairable & repairs_left & bounds_left", "to": last_writer},
            {"else": "unverified"}]}
    else:
        states["report"] = {"action": "report", "next": [{"else": "done"}]}
    used = {t.get("to") or t.get("else") for st in states.values() for t in st.get("next", ())}
    for end, (kind, _why) in _ENDS.items():
        if end in used:
            states[end] = {"action": "end", "outcome": kind}
    _artifact_checks(us, names, states, steps)
    rounds_total += sum(int(st.get("rounds") or 0) for n, st in states.items()
                        if n.endswith(CAD_SUFFIX))
    rounds_total += sum(int(st.get("rounds") or 0) for n, st in states.items()
                        if n.endswith(PROOFS_VERIFY_SUFFIX))
    groups = [len(u) for u in us if len(u) > 1]
    from harness.loop import spec as loop_spec

    bounds = {"iterations": min(loop_spec.HARD_MAX["iterations"],
                                1 + rounds_total + (2 if write else 0)),
              "concurrency": min(loop_spec.HARD_MAX["concurrency"], max(groups or [1]))}
    return {"start": names[0], "states": states, "bounds": bounds,
            "success": ["verified"] if write else ["not blocker_open"]}


# The suffix of Haskap's CAD check state after a writing unit.
CAD_SUFFIX = "-cad"

# Test security: the suffixes of Haskap's proofs re-run states (after the testing unit and
# after the Builder).
PROOFS_FIND_SUFFIX = "-proofs-find"
PROOFS_VERIFY_SUFFIX = "-proofs-verify"


# Puts Haskap's protected proofs re-run (check "proofs", harness.specialists.proofs) after the
# unit whose artifacts declare it (the Attackers) and after the writing unit that fixes them
# (the Builder). Haskap re-runs every proof on a fresh started copy of the application: the
# first re-run keeps only the findings that still exploit (none reproduced ends the run with a
# report, since there is nothing to fix); reproduced findings go to the Builder as failing
# tests; the second re-run confirms the fix on a fresh copy, and a proof that still exploits
# sends the work back to the Builder within its rounds, then ends unverified. Added by the
# compiler, never by a record: no workflow can leave it out. Changes states in place.
def _proof_rerun(us: list[list[dict]], names: list[str], states: dict, steps: list[dict]) -> None:
    from harness.workflow import artifacts

    atk = next((k for k, u in enumerate(us) if "proofs" in artifacts.checks_for(u)), None)
    if atk is None:
        return
    atk_name = names[atk]
    find = atk_name + PROOFS_FIND_SUFFIX
    # The testing unit's own blocked/failed moves stay; what moved it on goes after the re-run.
    head = states[atk_name]["next"]
    own = [t for t in head if t.get("to") == "blocked"]
    onward = [t for t in head if t not in own]
    bld = next((k for k in range(atk + 1, len(us))
                if any(s.get("mode") == "write" for s in us[k])), None)
    if bld is None:
        # No Builder (a report-only run): the found proofs go on as the unit did.
        states[atk_name]["next"] = own + [{"else": find}]
        states[find] = {"action": "check", "check": "proofs",
                        "next": [{"if": "blocker_open", "to": "blocked"}, *onward]}
        return
    bld_name = names[bld]
    verify = bld_name + PROOFS_VERIFY_SUFFIX
    ids = {s["id"] for s in us[bld]}
    rounds = next((int(s.get("revisions") or 0) for s in steps
                   if s.get("mode") == "review" and s.get("of") in ids), 0) or 2
    states[atk_name]["next"] = own + [{"else": find}]
    states[find] = {"action": "check", "check": "proofs", "next": [
        {"if": "blocker_open", "to": "blocked"},
        {"if": "proofs_reproduced", "to": bld_name},
        {"else": "done"}]}
    bhead = states[bld_name]["next"]
    bown = [t for t in bhead if t.get("to") in ("blocked", bld_name)
            or (t.get("if") or "").startswith("step_output_missing")]
    bonward = [t for t in bhead if t not in bown]
    states[bld_name]["next"] = bown + [{"else": verify}]
    states[verify] = {"action": "check", "check": "proofs", "rounds": rounds, "next": [
        {"if": "blocker_open", "to": "blocked"},
        {"if": "not proofs_cleared & step_rounds_left", "to": bld_name},
        {"if": "not proofs_cleared", "to": "unverified"}, *bonward]}


# Puts Haskap's protected CAD check after every writing unit whose artifacts declare it. The
# unit moves on only to the check; failure sends it back within its rounds, then ends unverified.
# A disputed failure goes to the declared CAD reviewer, else onward for the person to decide.
def _cad_checks(us: list[list[dict]], names: list[str], states: dict, steps: list[dict]) -> None:
    from harness.workflow import artifacts

    for k, u in enumerate(us):
        if "cad" not in artifacts.checks_for(u):
            continue
        name = names[k]
        ids = {s["id"] for s in u}
        rounds = next((int(s.get("revisions") or 0) for s in steps
                       if s.get("mode") == "review" and s.get("of") in ids), 0) or 1
        head = states[name]["next"]
        # The unit's own moves (blocked, failed, its repeat) stay; what moved it on goes
        # after the check.
        own = [t for t in head if t.get("to") in ("blocked", name)
               or (t.get("if") or "").startswith(("not ", "step_output_missing"))]
        onward = [t for t in head if t not in own]
        check = name + CAD_SUFFIX
        seen = next((s["id"] for s in steps if s.get("mode") == "review"
                     and "cad_view" in reviewers_of(steps, s) and s.get("of") in ids), "")
        at = next((names[j] for j, v in enumerate(us) if any(s["id"] == seen for s in v)), "")
        disputed = ([{"if": "cad_disputed", "to": at}] if at else
                    [{"if": "cad_disputed & " + t["if"], "to": t["to"]} if "if" in t else
                     {"if": "cad_disputed", "to": t["else"]} for t in onward])
        states[name]["next"] = own[:1] + disputed + own[1:] + [{"else": check}]
        states[check] = {"action": "check", "check": "cad", "rounds": rounds, "next": [
            {"if": "blocker_open", "to": "blocked"},
            {"if": "not cad_check_passed & step_rounds_left", "to": name},
            {"if": "not cad_check_passed", "to": "unverified"}, *onward]}


# Builds an offline rendering check adapter for an artifact kind's declared check id.
def _render_checks(check_id: str):
    def apply(us: list[list[dict]], names: list[str], states: dict, steps: list[dict]) -> None:
        from harness.workflow import artifacts

        for k, u in enumerate(us):
            if check_id not in artifacts.checks_for(u):
                continue
            name = names[k]
            ids = {s["id"] for s in u}
            rounds = next((int(s.get("revisions") or 0) for s in steps
                           if s.get("mode") == "review" and s.get("of") in ids), 0) or 1
            head = states[name]["next"]
            own = [t for t in head if t.get("to") in ("blocked", name)
                   or (t.get("if") or "").startswith(("not ", "step_output_missing"))]
            onward = [t for t in head if t not in own]
            check = name + "-" + check_id
            states[name]["next"] = own + [{"else": check}]
            states[check] = {"action": "check", "check": check_id, "rounds": rounds, "next": [
                {"if": "blocker_open", "to": "blocked"},
                {"if": "not verified & step_rounds_left", "to": name},
                {"if": "not verified", "to": "unverified"}, *onward]}
    return apply


# Existing check adapters by the id artifact kinds declare. A new kind needs no compiler branch.
CHECK_ADAPTERS = {"cad": _cad_checks, "proofs": _proof_rerun,
                  "latex": _render_checks("latex"), "diagram": _render_checks("diagram"),
                  "figure": _render_checks("figure")}


# Runs each declared check's compiler adapter, in registry order. Changes states in place.
def _artifact_checks(us: list[list[dict]], names: list[str], states: dict, steps: list[dict]) -> None:
    from harness.workflow import artifacts

    declared = artifacts.checks_for(steps)
    for check, adapter in CHECK_ADAPTERS.items():
        if check in declared:
            adapter(us, names, states, steps)


# Returns: The reviewer adapter ids the step review's reviewed writer declares.
def reviewers_of(steps: list[dict], review: dict) -> set[str]:
    from harness.workflow import artifacts

    writer = next((s for s in steps if s.get("id") == review.get("of")), None)
    return artifacts.reviewers_for([writer] if writer is not None else [])


# Returns: What each kind of end of the machine means, for the ends it has.
def outcomes(loop: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, st in loop["states"].items():
        if st.get("action") == "end":
            kind = st["outcome"]
            out[kind] = (out[kind] + " " if kind in out else "") + _ENDS[name][1]
    return out


# Returns: The step table the run keeps beside the machine: step id -> what the engine
#   checks and says of it (label, agent, its name, mode, inputs, outputs, the step it
#   reviews and the agent's instructions).
def step_table(steps: list[dict]) -> dict[str, dict]:
    keys = ("id", "label", "agent", "agent_name", "mode", "inputs", "outputs", "of",
            "instructions", "context", "cad_view")
    return {s["id"]: {k: s.get(k) for k in keys if s.get(k) not in (None, "")} for s in steps}


# Returns: The plan's roles of the generated phase: one per step, its agent in its own
#   slot, run as the step's engine role.
def phase_roles(steps: list[dict]) -> list[dict]:
    out = []
    for s in steps:
        role = MODES[s["mode"]][0]
        out.append({"key": s["id"], "profile": s["agent"], "role": role, "lead": "",
                    "slots": [slot_id(s["id"])], **({"builders": 1} if role == "builder" else {})})
    return out


# Returns: (phase_rank, order) for the steps in stack: where the person put them among whole
#   workflows (after the last one before them, before the first one after them; the stack's
#   sort is stable, so a tie keeps the person's order).
def _place(stack: list[str], bps: dict) -> tuple[int, int]:
    at = stack.index(COMPONENT) if COMPONENT in stack else len(stack)
    before = [bps[x] for x in stack[:at] if x in bps]
    after = [bps[x] for x in stack[at + 1:] if x in bps]
    if before:
        last = max(before, key=lambda b: (b.rank, b.order))
        return last.rank, last.order
    if after:
        first = min(after, key=lambda b: (b.rank, b.order))
        return first.rank, first.order
    return 30, 30


# Returns: (what the steps take from whole workflows before them, what workflows after them
#   take from the steps), as blueprint artifact ids: an input naming a workflow of the stack
#   takes the first artifact it makes that the input's kind accepts; a later workflow takes
#   a plan from the steps when one of them writes a document or plan.
def _ports(steps: list[dict], stack: list[str], bps: dict) -> tuple[list[str], list[str]]:
    from harness.workflow import artifacts

    at = stack.index(COMPONENT) if COMPONENT in stack else len(stack)
    takes: list[str] = []
    for s in steps:
        for ref in s.get("inputs") or ():
            b = bps.get(str(ref.get("from") or ""))
            if b is None or stack.index(b.id) > at:
                continue
            art = next((p.artifact for p in b.outputs
                        if artifacts.satisfies(p.artifact, str(ref.get("kind")))), "")
            if art and art not in takes:
                takes.append(art)
    gives: list[str] = []
    writes_doc = any(artifacts.satisfies(str(o.get("kind")), "document")
                     or o.get("kind") == "plan" for s in steps for o in s.get("outputs") or ())
    for x in stack[at + 1:]:
        b = bps.get(x)
        if b is not None and writes_doc and any(p.artifact == "plan" for p in b.inputs) \
                and "plan" not in gives:
            gives.append("plan")
    return takes, gives


# Builds the in-memory loop blueprint the steps stand for in a stack (never a file, never
# offered as a workflow of its own), placed where the person put them among whole
# workflows (stack: the stack's ids in the person's order) and taking and giving what those
# workflows hand on (harness.loop.handoff.STEPS_TAKE, STEPS_GIVE).
# Returns: harness.workflow.blueprints.Blueprint.
# Errors: pydantic ValidationError for steps whose machine Haskap will not run.
def blueprint(steps: list[dict], stack=()):
    from harness.workflow import artifacts
    from harness.workflow import blueprints as bp

    loop = machine(steps)
    write = writes(steps)
    bps = bp.blueprints()
    stack = [x for x in (stack or ()) if isinstance(x, str)] or [COMPONENT]
    rank, order = _place(stack, bps)
    takes, gives = _ports(steps, stack, bps)
    roles = [{"profile": MODES[s["mode"]][1], "key": s["id"],
              "title": str(s.get("label") or s.get("agent_name") or s["id"])[:60],
              "responsibility": (str(s.get("assignment") or "").strip()[:300]
                                 or f"Step {s['id']}.")}
             for s in steps]
    return bp.Blueprint.model_validate({
        "id": COMPONENT, "version": 1, "order": order, "phase_rank": rank,
        "name": NAME, "short": "Steps",
        "purpose": "The steps of a workflow made agent by agent.",
        "workflows": ["loop"],
        "inputs": [{"artifact": "task"}, *({"artifact": a} for a in takes)],
        "outputs": [{"artifact": "candidate" if write else "report"},
                    *({"artifact": a} for a in gives)],
        "roles": roles,
        "completion": ["Every step finished and Haskap's checks passed."],
        # Shared code review runs only where an artifact kind declares it; other kinds
        # use their declared checks and reviewers.
        **({"requires": [["independent-review"]],
            "requires_why": "a change is reviewed independently before Haskap's final checks."}
           if write and artifacts.code_review_required(steps) else {}),
        "loop": loop, "outcomes": outcomes(loop)})


# Returns: The sha256 of the steps as compact, key-sorted JSON (what a plan approved).
def sha256(steps: list[dict]) -> str:
    return hashlib.sha256(json.dumps(steps, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


# Returns: The engine role of a step slot id in params, or "".
def slot_role(params: Any, aid: str) -> str:
    if not isinstance(aid, str) or not aid.startswith(SLOT_PREFIX):
        return ""
    sid = aid[len(SLOT_PREFIX):]
    s = next((x for x in steps_of(params) if x.get("id") == sid), None)
    return MODES.get(str((s or {}).get("mode")), ("", ""))[0]


# Returns: The writer steps' slots in step order (the run's builders, one each).
def writer_slots(params: Any) -> list[str]:
    return [slot_id(s["id"]) for s in steps_of(params) if s.get("mode") == "write"]


# The keys a step of parameters.steps may have.
STEP_KEYS = frozenset({"id", "agent", "agent_name", "label", "mode", "assignment",
                       "instructions", "inputs", "outputs", "needs", "of", "revisions", "with",
                       "when", "repeat", "context", "cad_view", "parameters"})


# Checks parameters.steps as a run takes them (whatever made them: a saved workflow, a
# proposal): steps only with the steps component in the stack and the other way round;
# each step an object of STEP_KEYS with an id, an agent profile, a mode, known artifact
# kinds, needs Haskap knows and conditions from CONDITIONS; at most MAX_STEPS.
# The person's workflow is validated whole before it is saved
# (custom_workflows.validate); this is the run's own guard.
# Returns: The problems, one sentence each ([] when none).
def problems(params: Any) -> list[str]:
    from harness.loop import spec as loop_spec
    from harness.workflow import artifacts

    stack = params.get("stack") if isinstance(params, dict) else None
    named = isinstance(stack, list) and COMPONENT in stack
    raw = params.get("steps") if isinstance(params, dict) else None
    if raw is None:
        return ["the stack names agent steps, but there are none"] if named else []
    if not named:
        return ["agent steps run only with the steps component in the stack"]
    if not isinstance(raw, list) or not raw or len(raw) > MAX_STEPS:
        return [f"steps must be a list of 1 to {MAX_STEPS} steps"]
    out: list[str] = []
    seen: set[str] = set()
    for i, s in enumerate(raw):
        if not isinstance(s, dict) or not set(s) <= STEP_KEYS:
            out.append(f"step {i + 1} must be an object of step fields")
            continue
        sid = s.get("id")
        if not isinstance(sid, str) or not sid or sid in seen:
            out.append(f"step {i + 1} needs an id of its own")
        seen.add(str(sid))
        if not isinstance(s.get("agent"), str) or not s.get("agent"):
            out.append(f"step {sid} names no agent")
        if s.get("mode") not in MODES:
            out.append(f"step {sid} has no mode Haskap runs")
        for k in ("inputs", "outputs"):
            for ref in s.get(k) or ():
                if not isinstance(ref, dict) or ref.get("kind") not in artifacts.KINDS:
                    out.append(f"step {sid}: {k} name an artifact kind Haskap does not have")
        if not set(s.get("needs") or ()) <= set(loop_spec.STEP_NEEDS):
            out.append(f"step {sid} needs something Haskap does not route by")
        for cond in (s.get("when"), (s.get("repeat") or {}).get("until")):
            if cond and cond not in CONDITIONS:
                out.append(f"step {sid}: {cond!r} is not a condition Haskap has")
    if not out:
        try:
            loop_spec.LoopSpec.model_validate(machine(raw))
        except ValueError as exc:
            out.append(f"the steps do not make a machine Haskap runs: {exc}")
    return out


# Returns: How a run's records name an agent-steps run's parts for the person
#   ({"agents": {step slot or builder id: step label}, "states": {state: words},
#   "roles": the engine roles of the run's team}); None for a definition without agent
#   steps. A writing step's builder id is the one v4 compiles for its slot (builder-<the
#   provider of its primary>, "-2" for a second of one provider).
def run_names(definition: Any) -> dict | None:
    params = (definition or {}).get("parameters") if isinstance(definition, dict) else None
    steps = steps_of(params)
    if not steps:
        return None
    from harness import providers

    agents: dict[str, str] = {}
    states: dict[str, str] = {}
    models = (params or {}).get("models") or {}
    taken: list[str] = []
    for s in steps:
        word = str(s.get("label") or s.get("agent_name") or s["id"])
        agents[slot_id(s["id"])] = word
        states[s["id"]] = word
        states[s["id"] + CAD_SUFFIX] = "CAD check"
        if s.get("mode") == "write" and isinstance(models.get(slot_id(s["id"])), str):
            m = models[slot_id(s["id"])]
            a = providers.adapter_of(m)
            bid = f"builder-{a.id if a else m.split('/', 1)[0]}"
            while bid in taken:
                bid += "-2"
            taken.append(bid)
            agents[bid] = word
    for u in units(steps):
        if len(u) > 1:
            states[unit_name(u)] = "At once: " + ", ".join(states[s["id"]] for s in u)
    states.update(final="Final checks", report="Report", done="Completed",
                  blocked="Blocked", unmet="Not met", unverified="Not verified")
    # The roles a person's workflow has: its slots' (a coordinator and the escalation
    # summary never run in a loop plan, so they are not its activity).
    roles = {str(x.get("role")) for x in (definition or {}).get("slots") or ()
             if isinstance(x, dict)} - {"synthesizer", "escalation"}
    return {"agents": agents, "states": states, "roles": roles}
