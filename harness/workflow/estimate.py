# harness/workflow/estimate.py
# Purpose: Estimates how many model requests a team is likely to make, for its request limit.
# Used by: harness.record.work_plan, harness.subscription.request_budget.
#
# call_model() lists the team's calls (each role, each loop state, each
# optional branch with its likelihood); expected_requests() is their expected
# total (harness.subscription.request_budget makes a run's initial allowance
# from it), worst_case() the most they can make at their bounds, and
# progress_of() what a run's records show is already done, so that only the
# rest is counted on resume. A workflow made agent by agent is counted from its
# own steps (_step_parts): each step once, and again for the rounds its review,
# its repeats, Haskap's CAD check and the final checks may send the work back. Per-call figures come from recorded real-model
# runs (RECORDED), drawn toward stated defaults where the evidence is thin.
# No model is called; no model, network or SDK imports.

from __future__ import annotations

import math
from pathlib import Path

# Model requests per call of a role, a (low, high) pair. Its midpoint is the
# prior a thin ``RECORDED`` figure is drawn toward (``per_call``).
DEFAULTS: dict[str, tuple[float, float]] = {
    "builder": (6, 30),
    "security_reviewer": (3, 12),
    "architecture_reviewer": (3, 12),
    # Recorded research calls made 2 to 12 requests, its web searches' included.
    "rnd_compare": (2, 14),
    "synthesizer": (1, 3),
    "dependency_check": (1, 2),
    "escalation": (1, 2),
    "test_engineer": (4, 20),
    "browser_acceptance": (4, 20),
    "visual_inspector": (1, 4),
    "spec": (1, 4),
    # Reads what it judges and scores it: a few reads, one structured answer.
    "evaluator": (1, 6),
    # Reads the change and the documents, runs the commands it documents, edits Markdown.
    "documentation": (3, 15),
    "worker": (3, 20),
}


# ------------------------------------------------------------------ the team's calls

# What recorded real-model runs did (25 runs of the 15 live-test tasks
# whose copies were kept). Counts, so a later recording adds to them; thin evidence is
# drawn toward a stated prior (``per_call``, ``continuation``, ``likelihood``)
# rather than trusted alone. Never this machine's history: the figure shown
# before Start is the one the run computes.
RECORDED: dict = {
    # Per kind of call: (finished calls, model requests they made).
    "per_call": {"architecture_reviewer": (14, 67), "browser_acceptance": (9, 253),
                 "builder": (52, 261), "dependency_check": (2, 6), "documentation": (14, 89),
                 "escalation": (3, 3), "evaluator": (22, 176), "helper": (2, 13),
                 "milestone_plan": (5, 5), "rnd_compare": (5, 41), "rnd_compare:fanout": (4, 9),
                 "security_reviewer": (15, 65), "synthesizer": (2, 2), "test_engineer": (5, 20)},
    # Per loop: (iterations that went on to another, loops that stopped before their bound).
    "loops": {"diagnose-repair": (0, 1), "evidence-research": (1, 1), "long-horizon": (9, 4),
              "measured-optimization": (4, 2), "quality-refinement": (8, 2)},
    # Per optional branch: (times taken, chances).
    "branches": {"confirm": (9, 11), "dependency_check": (2, 24), "documentation": (16, 21),
                 "propose": (8, 12), "repair": (9, 13), "replan": (1, 4), "revise": (4, 11),
                 "test_correction": (2, 3), "report_again": (0, 1), "escalation": (1, 1)},
    "completion": (7, 10),  # loops that completed, of those that ended: only then a later one starts
    "verdicts": (12, 5),    # final verdicts (each runs the shared checks), of loops that reached one
    "rounds": (1, 0),       # build rounds that went on to another, build runs that stopped early
    "fanout": (4, 2),       # investigations fanned out, of Research from sources iterations
    "helpers": (2, 1),      # helper calls, of runs whose workflow requires delegation
}
PRIOR_CALLS = 3           # a kind of call's stated default counts as this many recorded calls
LOOP_PRIOR = (0.75, 4)    # with no recording a loop goes on 3 times in 4; worth 4 iterations
# Per-call priors for kinds with no ``DEFAULTS`` row (requests).
PRIORS = {"milestone_plan": 2.0, "rnd_compare:fanout": 3.0, "helper": 6.0}
# What runs once per final verdict: the shared checks of the composed run.
SHARED = ("security_reviewer", "architecture_reviewer", "browser_acceptance", "visual_inspector")
# Each loop's agent calls, one row per agent state of its state machine
# (harness/catalog/blueprints/<id>.yaml): (state, when, kind, count, branch).
# ``when``: "once", "each" iteration, or "adopt" (once, unless the loop is
# handed a candidate). ``count``: a number, "builders" (the loop's builder
# slots) or "fanout" (the investigations an iteration fans out). ``branch``:
# the optional branch it depends on (``likelihood``); None: it always runs.
# A state's agent and action come from the spec: the team's Documentation
# role follows each ``build`` state's call when its rule holds.
LOOP_CALLS: dict[str, tuple] = {
    "long-horizon": (("plan", "once", "milestone_plan", 1, None),
                     ("plan", "once", "milestone_plan", 1, "replan"),
                     ("increment", "each", "builder", 1, None),
                     ("repair", "each", "builder", 1, "repair"),
                     ("final_repair", "once", "builder", 1, "repair")),
    "quality-refinement": (("produce", "adopt", "builder", 1, None),
                           ("revise", "each", "builder", 1, "revise"),
                           ("score", "each", "evaluator", 1, None),
                           ("confirm", "each", "evaluator", 1, "confirm")),
    "measured-optimization": (("propose", "each", "builder", "builders", "propose"),),
    "diagnose-repair": (("inspect", "once", "builder", 1, None),
                        ("reproduce", "once", "builder", 1, None),
                        ("reproduce", "once", "builder", 1, "reproduce_again"),
                        ("repair", "each", "builder", 1, None)),
    "evidence-research": (("decompose", "once", "rnd_compare", 1, None),
                          ("synthesize", "once", "rnd_compare", 1, None),
                          ("synthesize", "once", "rnd_compare", 1, "report_again"),
                          # One fan-out an iteration: the first's investigations, then the follow-ups.
                          ("investigate", "each", "rnd_compare:fanout", "fanout", None),
                          ("follow_up", "each", "rnd_compare:fanout", 0, None),
                          ("support", "each", "evaluator", 1, None)),
    "computational-research": (("design", "once", "builder", 1, None),
                               ("design", "once", "builder", 1, "redesign"),
                               ("critique", "once", "evaluator", 1, None),
                               ("critique", "once", "evaluator", 1, "redesign"),
                               ("analyse", "once", "builder", 1, None),
                               ("interpret", "once", "evaluator", 1, None),
                               ("interpret", "once", "evaluator", 1, "reinterpret")),
}


# Built-in agent-step loops declare their calls in the registry, so they need no second
# hand-maintained state table here. More complicated loops keep their calibrated rows above;
# removing one of those rows still makes the estimate fall back rather than inventing one.
def _registry_step_calls() -> dict[str, tuple]:
    from harness.workflow import blueprints as bpm

    out: dict[str, tuple] = {}
    for b in bpm.blueprints().values():
        if b.id in LOOP_CALLS or b.loop is None:
            continue
        keys = b.agent_keys()
        rows = []
        for state, st in b.loop.states.items():
            if not st.agent:
                continue
            if not st.step:
                rows = []
                break
            a = keys[st.agent]
            role = bpm._profile_role(a.get("profile") or "") if not a.get("helper_of") else \
                bpm._profile_role((keys.get(a["helper_of"]) or {}).get("profile") or "")
            rows.append((state, "each" if st.iteration else "once", role, 1, None))
        if rows:
            out[b.id] = tuple(rows)
    return out


LOOP_CALLS.update(_registry_step_calls())
# Branches a loop may take more than once per iteration, up to its repair bound.
REPEATS = ("repair",)


# Returns: The model requests one call of kind is expected to make: the
#   recorded mean, drawn toward the role's stated default (the middle of its
#   DEFAULTS pair, or PRIORS) by PRIOR_CALLS calls' worth.
def per_call(kind: str, cal: dict | None = None) -> float:
    n, total = ((cal or RECORDED)["per_call"].get(kind) or (0, 0))
    role = kind.split(":")[0]
    prior = PRIORS.get(kind) or sum(DEFAULTS.get(role) or DEFAULTS["worker"]) / 2
    return (total + PRIOR_CALLS * prior) / (n + PRIOR_CALLS)


# Returns: How likely an iteration of blueprint's loop is followed by another
#   (None: a build round by another round), from the recording drawn toward
#   LOOP_PRIOR.
def continuation(blueprint: str | None, cal: dict | None = None) -> float:
    cal = cal or RECORDED
    went, stopped = cal["rounds"] if blueprint is None else (cal["loops"].get(blueprint) or (0, 0))
    p0, w = LOOP_PRIOR
    return (went + p0 * w) / (went + stopped + w)


# Returns: How likely an optional branch is taken: (taken + 1) / (chances + 2)
#   from the recording (one in two with none).
def likelihood(branch: str, cal: dict | None = None, *, key: str = "branches") -> float:
    got = (cal or RECORDED)[key]
    taken, chances = (got.get(branch) or (0, 0)) if isinstance(got, dict) else got
    return (taken + 1) / (chances + 2)


# Returns: The expected iterations of a loop that goes on with likelihood p up
#   to bound, given it reached iteration done (0: not started).
def iterations(p: float, bound: int, done: int = 0) -> float:
    bound = max(1, int(bound))
    done = max(0, min(int(done), bound))
    return (done if done else 1) + sum(p ** i for i in range(1, bound - max(done, 1) + 1))


# Returns: One call-model part as a dict.
def _part(role, slot, what, kind, typ, calls, low, high, blueprint=None, likely=1.0) -> dict:
    return {"role": role, "slot": slot, "part": what, "kind": kind, "type": typ,
            "calls": float(calls), "low": int(low), "high": int(high),
            "likelihood": round(float(likely), 3), "blueprint": blueprint}


# Tells whether any agent of the team may search the web in its run: the run's search
# permissions (harness.research.search_policy.for_run: the record the team keeps, else worked
# out from the run's choice and each agent's web capability now). Reads settings only; sends
# nothing.
# Returns: True when some agent's entry allows search; also True when the permissions cannot
#   be worked out (the estimate keeps its searches then).
def _may_search(params: dict) -> bool:
    from harness.research import search_policy

    try:
        kept = search_policy.for_run({"parameters": params})
    except Exception:  # noqa: BLE001 - an estimate, never a reason a plan fails
        return True
    if kept is None:
        return True
    return not kept.refusal and any(e.get("search") is True for e in kept.agents.values())


# Lists the calls a team's workflow makes, part by part. Each part is
# mandatory work, a conditional branch at its likelihood, a loop's calls at its
# likely iterations (never its bound), the shared checks of the run's final
# verdict (counted once), helpers or searches (only when an agent may search: _may_search).
# Composition counts each thing
# once: research runs once before the loops, a loop handed a candidate does not
# build its first, the reviews and browser checks run at the final loop's
# verdict only, and a later loop runs only if the one before completed.
# Inputs: progress (from progress_of(), for a resume) conditions loops and
#   rounds on how far the lineage got.
# Returns: [{role, slot, part, kind, type, calls, low, high, likelihood,
#   blueprint}]: calls the expected number, low the fewest, high the most.
# Errors: KeyError for a loop blueprint without LOOP_CALLS, and whatever
#   compiling the stack raises (callers fall back).
def call_model(params: dict, *, progress: dict | None = None, cal: dict | None = None) -> list[dict]:
    from harness.loop import handoff
    from harness.workflow import blueprints as bpm
    from harness.workflow import composed, stack, v4

    cal = cal or RECORDED
    prog = progress or {}
    slots = v4.slots_of(params)
    by_role: dict[str, list[str]] = {}
    for s in slots:
        by_role.setdefault(s.role, []).append(s.id)
    t = stack.workflow_team(params)
    ids = [x for x in params.get("stack") or [] if isinstance(x, str)] \
        if stack.is_stack(params) else []
    parts: list[dict] = []

    # Adds one part when the team has the role (helpers and searches always).
    def add(role, what, kind, typ, calls, low, high, blueprint=None, likely=1.0):
        if role in by_role or role in ("helper", "search"):
            parts.append(_part(role, (by_role.get(role) or [None])[0], what, kind, typ, calls,
                               low, high, blueprint, likely))

    # Returns: likelihood() of branch.
    def q(branch: str) -> float:
        return likelihood(branch, cal)

    doc = q("documentation") if "documentation" in by_role else 0.0
    if t.workflow == "investigate":
        for role in by_role:
            add(role, "its one call", role, "mandatory", 1, 1, 1)
    elif (t.workflow == "build" and "rnd_compare" in by_role) or \
            any(x in handoff.RESEARCH_PHASES for x in ids):
        add("rnd_compare", "research and preparation, once", "rnd_compare", "mandatory", 1, 1, 1)
    if "test_engineer" in by_role:
        add("test_engineer", "the acceptance tests, once", "test_engineer", "mandatory", 1, 1, 1)
        add("test_engineer", "a correction of the tests", "test_engineer", "conditional",
            q("test_correction"), 0, 1, likely=q("test_correction"))
    deleg = params.get("delegation") or {}
    most = int(deleg.get("max_children") or 0) if deleg.get("enabled") else 0
    bps = bpm.blueprints()
    required = [x for x in ids if x in bps and bps[x].delegation is not None
                and bps[x].delegation.required]
    if required:
        got, runs = cal["helpers"]
        each = (got + most / 2) / (runs + 1)
        add("helper", "delegated helpers the workflow requires", "helper", "helpers",
            each * len(required), len(required), max(most, 1) * len(required))
    elif most:
        add("helper", "delegated helpers, if the lead delegates", "helper", "helpers",
            q("delegate") * most / 2, 0, most, likely=q("delegate"))
    searches = int(params.get("search_limit") or 0) if _may_search(params) else 0
    if searches:
        add("search", "web searches (half the allowed)", "search", "search", searches / 2, 0,
            searches, likely=0.5)

    # Adds the parts of a call made once an iteration (or round): past mandatory
    # iterations as owed "so far" (taken off later by remaining()), future ones
    # expected as they are (marked net).
    # Returns: (expected calls added, most calls added).
    def repeated(role, what, kind, typ, k, k_hi, done, total, top, blueprint=None,
                 like=1.0, again=1):
        # Calls made once an iteration (or round): ``total`` iterations are
        # expected, ``done`` of them behind. Past iterations' mandatory calls
        # are owed until the records take the finished ones off
        # (``remaining``); past optional ones are history; the future ones are
        # expected as they are ("net": nothing finished is taken off them).
        if done and like == 1.0:
            add(role, what + " so far", kind, typ, k * done, 0, k_hi * done, blueprint)
        add(role, what, kind, typ, k * like * (total - done), 0 if done or like < 1 else k,
            k_hi * max(0, top - done) * again, blueprint, like)
        if done:
            parts[-1]["net"] = True
        return k * like * (total - done), k_hi * max(0, top - done) * again

    if t.workflow == "build":
        n = max(1, len(by_role.get("builder") or []))
        top = int(params.get("max_rounds") or 1)
        done = min(int(prog.get("rounds") or 0), top)
        r = iterations(continuation(None, cal), top, done)
        repeated("builder", "a build per candidate per round", "builder", "loop", n, n, done, r,
                 top)
        repeated("documentation", "documentation after a build", "documentation",
                 "conditional", n, n, done, r, top, like=doc)
        for role in SHARED:
            repeated(role, "per candidate per round", role, "shared", n, n, done, r, top)
        repeated("synthesizer", "the coordinator, each round", "synthesizer", "loop", 1, 1,
                 done, r, top)
        repeated("dependency_check", "the dependency check, when a manifest changed",
                 "dependency_check", "conditional", 1, 1, done, r, top,
                 like=q("dependency_check"))
        add("escalation", "the escalation summary, if the run escalates", "escalation",
            "conditional", q("escalation"), 0, 1, likely=q("escalation"))
        return parts
    if t.workflow != "loop":
        return parts

    bps = bpm.with_steps(composed.steps_of(params) or None, ids)
    order = [bps[x] for x in ids if x in bps]
    loops = [b for b in order if b.loop is not None]
    links = bpm.composition(order) or {"handoff": {}}
    asked = params.get("loop_bounds") if isinstance(params.get("loop_bounds"), dict) else {}
    reach = final_reach = 1.0
    final_bound = 1
    for b in loops:
        mine = asked.get(b.id) if isinstance(asked.get(b.id), dict) else {}
        bounds = b.loop.bounds.lowered(**{k: v for k, v in mine.items()
                                          if isinstance(v, int) and not isinstance(v, bool)})
        ended = (prog.get("ended") or {}).get(b.id)
        top = 0 if ended else bounds.iterations
        done = min(int((prog.get("iterations") or {}).get(b.id) or 0), top)
        it = 0.0 if ended else iterations(continuation(b.id, cal), top, done)
        keys = b.agent_keys()
        adopted = any(a.get("artifact") == "candidate"
                      for a in (links["handoff"].get(b.id) or {}).get("artifacts") or [])
        n_build = len(by_role.get("builder") or [])
        builds = [0.0, 0.0]
        steps_phase = b.id == composed.COMPONENT
        if steps_phase and not ended:
            parts += _step_parts(b, composed.steps_of(params), bounds, reach, cal)
        for state, when, kind, count, branch in () if ended or steps_phase else LOOP_CALLS[b.id]:
            st_spec = b.loop.states[state]
            a = keys.get(st_spec.agent) or {}
            role = bpm._profile_role(a.get("profile") or "") if not a.get("helper_of") else \
                bpm._profile_role((keys.get(a["helper_of"]) or {}).get("profile") or "")
            if role not in by_role or (when == "adopt" and adopted):
                continue
            k = (n_build if b.builders else 1) if count == "builders" else \
                (cal["fanout"][0] + bounds.questions / 2) / (cal["fanout"][1] + 1) \
                if count == "fanout" else count
            k_hi = (n_build if b.builders else 1) if count == "builders" else \
                bounds.questions if count == "fanout" else count
            like = q(branch) if branch else 1.0
            again = max(1, bounds.repairs_per_requirement) if branch in REPEATS or \
                (branch and when != "each") else 1
            what = f"{b.name}: {state.replace('_', ' ')}" + \
                (f" ({branch.replace('_', ' ')})" if branch else "")
            if when == "each":
                got = repeated(role, what + " each iteration", kind, "loop", reach * k, k_hi,
                               done, it, top, b.id, like, again)
            else:
                add(role, what, kind, "conditional" if branch else "mandatory",
                    reach * k * like, 0 if branch or reach < 1 else k, k_hi * again, b.id, like)
                got = (0.0, 0) if done else (reach * k * like, k_hi * again)
            if st_spec.action == "build":
                builds = [builds[0] + got[0], builds[1] + got[1]]
        if "documentation" in keys and doc and not ended:
            add("documentation", f"{b.name}: documentation after a build", "documentation",
                "conditional", builds[0] * doc, 0, int(builds[1]), b.id, doc)
            if done:
                parts[-1]["net"] = True
        # The final verdict runs when the loop thinks it is done, and again
        # after each repair of what it found: at most once an iteration, and
        # once per allowed repair besides.
        final_bound, final_reach = (top + bounds.repairs_per_requirement if top else 0), reach
        if steps_phase:
            # Steps reach the final checks once, and again after each repair they allow.
            final_bound = 0 if ended else 1 + bounds.repairs_per_requirement
        # A later loop starts only from a completed one.
        reach *= (1.0 if ended == "completed" else 0.0) if ended else \
            likelihood("", cal, key="completion")
    if loops:
        v, finals = cal["verdicts"]
        verdicts = final_reach * min((v + 1) / (finals + 1), final_bound)
        for role in SHARED:
            add(role, "the final verdict's shared check", role, "shared", verdicts,
                1 if final_bound and final_reach == 1 else 0, final_bound, loops[-1].id)
        add("dependency_check", "the dependency check at a verdict, when a manifest changed",
            "dependency_check", "conditional", verdicts * q("dependency_check"), 0,
            final_bound, loops[-1].id, q("dependency_check"))
    return parts


# Lists the calls of a workflow made agent by agent (harness.workflow.composed; b is its loop
# blueprint): each step's agent once per visit of its step, a step with a condition at its
# likelihood. A step is visited again for the rounds that send work back to it: a review's
# revisions (back to the step it reviews, and every step from there to the review, at the
# likelihood of a revision), a repeat's rounds, Haskap's CAD check's rounds (back to the step
# that made the CAD source) and the final checks' repairs (back to the last step that changes
# files, and every step after it), each expected at its likelihood and at most its bound. The
# CAD check itself asks no model.
# Returns: parts, as call_model's (blueprint b.id), with each step's slot.
def _step_parts(b, steps: list[dict], bounds, reach: float, cal: dict) -> list[dict]:
    from harness.workflow import blueprints as bpm
    from harness.workflow import composed

    us = composed.units(steps)
    names = [composed.unit_name(u) for u in us]
    at = {s["id"]: k for k, u in enumerate(us) for s in u}
    # Per unit: the rounds expected and the most rounds besides its first visit, and why.
    more: list[list] = [[0.0, 0, []] for _ in us]

    # Adds n rounds, each taken with likelihood p in turn, to the units first..last.
    def rounds(first: int, last: int, p: float, n: int, why: str) -> None:
        for k in range(first, last + 1):
            more[k][0] += sum(p ** i for i in range(1, n + 1))
            more[k][1] += n
            more[k][2].append(why)

    for k, u in enumerate(us):
        for s in u:
            if s.get("mode") == "review" and s.get("of") in at and int(s.get("revisions") or 0):
                rounds(at[s["of"]], k, likelihood("revise", cal), int(s["revisions"]),
                       "a review's revisions")
            rep = s.get("repeat")
            if isinstance(rep, dict) and rep.get("until"):
                rounds(at.get(str(rep.get("from") or ""), k), k, likelihood("repeat", cal),
                       int(rep.get("max") or 1), "its repeats")
        check = b.loop.states.get(names[k] + composed.CAD_SUFFIX)
        if check is not None and check.rounds:
            rounds(k, k, likelihood("cad_check", cal), int(check.rounds),
                   "Haskap's CAD check")
    last = max((k for k, u in enumerate(us) if any(s.get("mode") == "write" for s in u)),
               default=None)
    repairs = max(0, int(bounds.repairs_per_requirement))
    if last is not None and repairs:
        v, finals = cal["verdicts"]
        again = max(0.0, min((v + 1) / (finals + 1), 1 + repairs) - 1)
        for k in range(last, len(us)):
            more[k][0] += again
            more[k][1] += repairs
            more[k][2].append("the final checks' repairs")
    keys = b.agent_keys()
    out: list[dict] = []
    for k, u in enumerate(us):
        for s in u:
            role = bpm._profile_role((keys.get(s["id"]) or {}).get("profile") or "")
            like = likelihood(str(s["when"]), cal) if s.get("when") else 1.0
            what = str(s.get("label") or s.get("agent_name") or s["id"])
            slot = composed.slot_id(s["id"])
            out.append(_part(role, slot, f"{what}: once", role,
                             "conditional" if s.get("when") else "mandatory", reach * like,
                             1 if like == 1.0 and reach == 1 else 0, 1, b.id, like))
            if more[k][1]:
                out.append(_part(role, slot, f"{what}: again for {', '.join(more[k][2])}", role,
                                 "loop", reach * like * more[k][0], 0, more[k][1], b.id, like))
    return out


# Returns: Per role: the expected calls and requests of parts (per gives a
#   part's requests per call).
def _rows(parts: list[dict], per) -> dict:
    rows: dict[str, dict] = {}
    for p in parts:
        r = rows.setdefault(p["role"], {"role": p["role"], "calls": 0.0, "requests": 0.0})
        r["calls"] += p["calls"]
        r["requests"] += p["calls"] * per(p)
    return rows


# Returns: The model requests a team is expected to make (call_model()'s
#   expected calls at each kind's per_call(); a search is one request):
#   {"requests", "per_role", "parts"}. With progress, only what is left.
def expected_requests(params: dict, *, progress: dict | None = None,
                      cal: dict | None = None) -> dict:
    parts = call_model(params, progress=progress, cal=cal)
    if progress:
        parts = remaining(parts, progress)

    # Returns: The requests per call of part p (1 for a search).
    def per(p):
        return 1.0 if p["kind"] == "search" else per_call(p["kind"], cal)

    rows = _rows(parts, per)
    return {"requests": math.ceil(sum(r["requests"] for r in rows.values()) - 1e-9),
            "per_role": sorted(({**r, "calls": round(r["calls"], 2),
                                 "requests": math.ceil(r["requests"] - 1e-9)}
                                for r in rows.values()), key=lambda r: r["role"]),
            "parts": [{**p, "calls": round(p["calls"], 3),
                       "requests": round(p["calls"] * per(p), 1)} for p in parts]}


# Returns: parts less the calls progress finished: each taken off the parts of
#   the loop it was made in (calls_in), the rest (or an unattributed call) off
#   the first parts of its role; never below none.
def remaining(parts: list[dict], progress: dict) -> list[dict]:
    pools: dict[str | None, dict[str, float]] = {
        b: {r: float(n) for r, n in got.items()}
        for b, got in (progress.get("calls_in") or {}).items()}
    if not pools:
        pools[None] = {r: float(n) for r, n in (progress.get("calls") or {}).items()}
    pools.setdefault(None, {})
    out, took = [], []
    for p in parts:
        mine = pools.get(p["blueprint"]) if p["blueprint"] and not p.get("net") else None
        t = min(mine.get(p["role"], 0.0), p["calls"]) if mine else 0.0
        if mine:
            mine[p["role"]] = mine.get(p["role"], 0.0) - t
        took.append(t)
    for i, p in enumerate(parts):
        free = pools[None] if not p.get("net") else {}
        t = min(free.get(p["role"], 0.0), p["calls"] - took[i])
        free[p["role"]] = free.get(p["role"], 0.0) - t
        t += took[i]
        out.append({**p, "calls": max(0.0, p["calls"] - t), "low": 0,
                    "high": max(0, p["high"] - math.floor(t))})
    return out


# Returns: The most model requests the team's calls may make: every loop to its
#   bound and every optional branch taken (each part's high), each call at its
#   own request bound plus one (harness.subscription.plan_role) and each search
#   at a helper search's, a loop's total capped at its own request bound; None
#   when the calls cannot be listed or a bound is unknown.
def worst_case(params: dict, config, *, progress: dict | None = None) -> int | None:
    from harness.research.routes import HELPER_MAX_REQUESTS
    from harness.subscription import plan_role

    try:
        parts = call_model(params, progress=progress)
        if progress:
            parts = remaining(parts, progress)
    except Exception:  # noqa: BLE001 - unknown: the caller says so
        return None

    # Returns: The request bound of one call of role, plus one; None when unknown.
    def bound(role: str) -> int | None:
        if role == "search":
            return HELPER_MAX_REQUESTS
        try:
            b = plan_role.request_bound(config, "worker" if role == "helper" else role)[0]
        except Exception:  # noqa: BLE001
            b = None
        b = b or getattr(config, "max_iterations_per_agent", 0) or None
        return int(b) + 1 if b else None

    loops: dict[str | None, float] = {}
    for p in parts:
        b = bound(p["role"])
        if b is None:
            return None
        loops[p["blueprint"]] = loops.get(p["blueprint"], 0) + p["high"] * b
    total = loops.pop(None, 0)
    from harness.workflow import blueprints as bpm
    from harness.workflow import composed

    bps = bpm.with_steps(composed.steps_of(params) or None, params.get("stack"))
    for bid, n in loops.items():
        total += min(n, bps[bid].loop.bounds.requests) if bid in bps and bps[bid].loop else n
    return int(total)


# Returns: How far a run's lineage got, from its audit records: finished calls
#   per role (role_ended "ok", on every route: an API call has no plan_call, and a
#   replayed call ends "replayed") and per loop they were made in (calls_in), the
#   iteration each loop reached, how each ended loop ended, and the build round
#   reached. An unreadable run is skipped.
def progress_of(run_dir: Path) -> dict:
    from harness.record import lineage
    from harness.record.jsonl import read_jsonl

    calls: dict[str, int] = {}
    within: dict[str | None, dict[str, int]] = {}
    its: dict[str, int] = {}
    ended: dict[str, str] = {}
    rounds = 0
    cur = None                        # the loop a resumed run goes on in
    for d in reversed(lineage.dirs(Path(run_dir))):
        try:
            rows = list(read_jsonl(d / "audit.jsonl"))
        except Exception:  # noqa: BLE001,S112 - an unreadable run tells nothing
            continue
        for e in rows:
            ev = e.get("event")
            if ev == "role_ended" and e.get("outcome") == "ok":
                role = str(e.get("role"))
                calls[role] = calls.get(role, 0) + 1
                mine = within.setdefault(cur, {})
                mine[role] = mine.get(role, 0) + 1
                if isinstance(e.get("round"), int):
                    rounds = max(rounds, int(e["round"]))
            elif ev == "loop_decision" and e.get("blueprint"):
                cur = str(e["blueprint"])
                its[cur] = max(its.get(cur, 0), int(e.get("iteration") or 0))
            elif ev == "loop_handoff" and e.get("outcome") == "handed":
                cur = str(e.get("to_blueprint") or "") or None
            elif ev == "loop_outcome" and e.get("blueprint"):
                ended[str(e["blueprint"])] = str(e.get("kind") or "")
    return {"calls": calls, "calls_in": within, "iterations": its, "ended": ended,
            "rounds": rounds}
