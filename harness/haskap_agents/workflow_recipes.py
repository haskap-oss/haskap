# harness/haskap_agents/workflow_recipes.py
# Purpose: Reusable workflows in a conversation with Haskap: Haskap proposes one as its own piece
#   of its reply (propose_reusable_workflow: a name, a one-line description, its steps in order,
#   the inputs it asks for each time, its checks and what it delivers, and the haskap-host/1
#   workflow built from its steps and checked exactly as a plan's is: harness.haskap_agents.
#   planner.plan_to_workflow and checked), the person saves it (save: Save workflow, or asking
#   Haskap to save it in their own words: save_proposed_workflow) into their saved workflows
#   (harness.record.saved_workflows), and Haskap finds them (list_saved_workflows,
#   read_saved_workflow) and uses one on a task: propose_task with from_workflow fills its inputs
#   from what the person said (a missing one is asked in the question panel first) and takes its
#   steps as the plan (taking, for_run, record_use), so the plan it makes runs through the plan's
#   own checks, Start, approval and controls, exactly as any plan does. A plan's own workflow is
#   saved from the Proposed plan card (save_plan: its Save as workflow), with inputs from the
#   plan's answers (inputs_of_plan), no model called.
# Used by: harness.haskap_agents.planner (Planner.specs, propose_task), harness.ui.
#   saved_workflow_routes, tests/haskap_agents/test_workflow_recipes.py.
#
# A proposed workflow is kept on the conversation as "recipe" ({version, name, description,
# shape, steps (as the piece shows them), plan (the steps as a plan names them), inputs, checks,
# delivers, workflow, workflow_sha256, saved, at}); a plan made from a saved workflow carries
# "from_workflow" ({id, name, inputs: [{name, value}]}); a plan saved from its card,
# "plan_saved" ({task_version, id, name, at}). Nothing here starts a run.

from __future__ import annotations

import copy
import json
import re

from harness.haskap_agents import catalog_view, tools
from harness.haskap_agents.conversation import AgentError, _now
from harness.haskap_agents.quoted import own_words
from harness.record import saved_workflows as store

_STR = {"type": "string"}
_STRS = {"type": "array", "items": {"type": "string"}}

RECIPE_STEP = tools._obj({
    "entry": {**_STR, "description": "The catalog entry (a skill pack too) doing this step: its "
              "id from list_entries or search_tools; left out for a step done by saved_agent"},
    "entry_point": _STR,
    "does": {**_STR, "description": "What this step does, in a few words"},
    "saved_agent": tools.SAVED_AGENT,
    "agent": {**_STR, "description": "An agent extracted from the entry (its id from "
              "list_agents) that does this step"},
    "uses": {"type": "array", "items": {"type": "integer"},
             "description": "Earlier step numbers whose results it takes"},
    "check": tools.PLAN_STEP["properties"]["check"]}, ["does"])

RECIPE_SCHEMA = tools._obj({
    "name": {**_STR, "description": f"{store.NAME_MIN} to {store.NAME_MAX} characters, one line"},
    "description": {**_STR, "description": "One line: what it does, step by step, in plain words "
                    f"(at most {store.DESCRIPTION_MAX})"},
    "steps": {"type": "array", "minItems": 1, "items": RECIPE_STEP,
              "description": "Its steps, in order"},
    "inputs": {"type": "array", "maxItems": store.MAX_INPUTS, "items": tools._obj({
        "name": {**_STR, "description": "Short, as the person would say it (\"What to fix\")"},
        "hint": {**_STR, "description": "A few words on what to give"},
        "default": {**_STR, "description": "Used when the person gives none (\"The chosen "
                    "project\"); leave it out when they must say it each time"}},
        ["name", "hint"]),
        "description": "What it asks for each time it is used: the parts that change (what to "
                       "fix, the question, the repository)"},
    "checks": {**_STRS, "description": "Its checks, in words (Haskap's checks of what the steps "
               "made, and the person's decision, are always there)"},
    "delivers": {**_STRS, "description": "What it delivers, in words"},
    "workflow": {"type": "object", "description": (
        "Only when its steps in order are not enough (a loop, a host agent's turn, a person's "
        "look part way): its own workflow in the haskap-host/1 format, using only the entries "
        "its steps name. Left out, Haskap builds it from the steps as it does a plan's")}},
    ["name", "description", "steps"])

SAVE_SCHEMA = tools._obj({"version": {"type": "integer", "description": (
    "The version of the proposed workflow the person asked to save (the latest when left "
    "out)")}})
READ_SCHEMA = tools._obj({"id": {**_STR, "description": "The saved workflow's id, or its name"}},
                         ["id"])
# A person's words that ask to save something.
_SAVE_WORDS = re.compile(r"\b(save|keep|store)\b", re.IGNORECASE)


# Returns: The tools for reusable workflows, each handled for conversation ``conv``.
def specs(conv) -> list[tools.Spec]:
    return [
        tools.Spec("propose_reusable_workflow", (
            "When the person wants a workflow they can use again (a recipe, not one task): "
            "propose it as its own piece of your reply: its name, a one-line description, its "
            "steps in order (each a catalog entry or skill pack, or one of the person's saved "
            "agents from list_saved_agents, its version pinned now), the inputs it asks for each "
            "time it is used, its checks and what it delivers. Haskap builds its haskap-host/1 "
            "workflow from the steps and checks it as it does a plan's, and shows it with Save "
            "workflow; it has no goal, kill criteria or Start run. Call again to revise it."),
            RECIPE_SCHEMA, lambda a: propose(conv, a)),
        tools.Spec("save_proposed_workflow", (
            "Save the workflow you proposed, only when the person asked you to in their own "
            "words (\"save it\"). Haskap checks their last message asks for it. Then only "
            "confirm it was saved and where."),
            SAVE_SCHEMA, lambda a: save_by_request(conv, a)),
        tools.Spec("list_saved_workflows", (
            "List the person's saved and imported workflows: id, name, description, the inputs "
            "each asks for each time (name, hint, default), its steps and how often it was "
            "used. Use one on a task with propose_task's from_workflow. A workflow the person "
            "deleted is not listed."),
            tools._obj({}), lambda _a: (json.dumps(listing(), indent=1), False)),
        tools.Spec("read_saved_workflow", (
            "Read one saved or imported workflow by its id or name: everything list_saved_"
            "workflows gives, with its checks, what it delivers and its haskap-host/1 "
            "workflow."), READ_SCHEMA, read_one),
    ]


# Returns: The saved and imported workflows as Haskap is told them (list_saved_workflows).
def listing() -> list[dict]:
    return [{"id": r["id"], "name": r["name"], "description": r["description"],
             "kind": r["kind"], "asks_for": r["inputs"],
             "steps": [{"entry": s.get("entry"), "does": s.get("does"),
                        **_agent_said(s.get("saved_agent"))}
                       for s in r["steps"] or steps_of(r["workflow"])],
             "used": r["used"]} for r in store.every()]


# Returns: A step's saved agent (``ref``: {"id", "version", "name"}) as Haskap is told it: its
#   name and version, and, when it cannot do the step now (deleted, that version gone, turned
#   off), why in the person's words; {} for a step no saved agent does.
def _agent_said(ref) -> dict:
    if not isinstance(ref, dict) or not ref.get("id"):
        return {}
    from harness.host import saved_agents

    out = {"saved_agent": {k: ref.get(k) for k in ("id", "version", "name")}}
    why = saved_agents.problem(str(ref["id"]), int(ref.get("version") or 0),
                               str(ref.get("name") or ""))
    if why:
        out["saved_agent"]["missing"] = why
    return out


# Returns: What Haskap is told when no listed workflow is named ``key`` (its id or name): that
#   the person deleted it, when one in Trash is (harness.record.saved_workflows.in_trash), else
#   that there is none.
def not_found(key) -> str:
    gone = store.in_trash(str(key or ""))
    if gone is not None:
        return (f"The person deleted the workflow {gone['name']}: it is in Trash, so it cannot be "
                "read or used. Tell them plainly that it was deleted, and that they can restore "
                "it from Trash (Settings, System, Trash) to use it again.")
    return (f"There is no saved workflow {key!r} (it may have been deleted permanently); call "
            "list_saved_workflows.")


# read_saved_workflow. Returns: (what Haskap is told, is_error).
def read_one(a: dict) -> tuple[str, bool]:
    r = store.find(str(a.get("id") or ""))
    if r is None:
        return not_found(a.get("id")), True
    return json.dumps({k: r[k] for k in ("id", "name", "description", "kind", "inputs", "checks",
                                         "delivers", "shape", "used", "workflow")}
                      | {"steps": r["steps"] or steps_of(r["workflow"])}, indent=1), False


# Returns: The node ids of workflow ``wf`` (as data) in the order they are first reached from
#   its start; nodes not reached after them.
def _order(wf: dict) -> list[str]:
    nodes = {n.get("id"): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    edges = [e for e in wf.get("edges") or [] if isinstance(e, dict)]
    order, seen, queue = [], set(), [wf.get("start")]
    while queue:
        nid = queue.pop(0)
        if nid in seen or nid not in nodes:
            continue
        seen.add(nid)
        order.append(nid)
        queue += [e.get("to") for e in edges if e.get("from") == nid]
    return order + [n for n in nodes if n not in seen]


# Returns: The steps of workflow ``wf`` as a plan names them (for a workflow saved without its
#   steps: an imported one): each entry, extracted agent and host agent's turn in the order it is
#   first reached, with the earlier steps it takes and, for an entry run as a check, its check.
def steps_of(wf: dict) -> list[dict]:
    nodes = {n.get("id"): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
    work = [nodes[i] for i in _order(wf)
            if nodes[i].get("type") in ("entry", "extracted", "agent")]
    num = {n["id"]: k for k, n in enumerate(work, 1)}
    out = []
    for k, n in enumerate(work, 1):
        took = (n.get("check") or {}).get("of") if n.get("check") else n.get("inputs")
        s = {"entry": str(n.get("agent") if n["type"] == "agent" else n.get("entry") or ""),
             "does": " ".join(str(n.get("label") or n.get("task") or "").split())[:200]
             or str(n.get("entry") or n.get("agent") or ""),
             "uses": [num[u] for u in took or [] if num.get(u, k) < k]}
        if n["type"] == "agent" and isinstance(n.get("saved_agent"), dict):
            # A turn of one of the person's saved agents, at the version it pins.
            s["saved_agent"] = {k2: n["saved_agent"].get(k2) for k2 in ("id", "version", "name")}
        if n["type"] == "extracted":
            s["agent"] = str(n.get("agent") or "")
        elif n.get("entry_point"):
            s["entry_point"] = str(n["entry_point"])
        if n.get("check"):
            s["check"] = {"fail_at": str(n["check"].get("fail_at") or "warning")}
        out.append(s)
    return out


# Returns: Plan steps ``steps`` (as catalog_view.check_plan gives them) as a saved workflow keeps
#   them: [{entry, entry_point, agent?, does, uses, check?}].
def plan_steps(steps: list[dict]) -> list[dict]:
    out = []
    for s in steps:
        row = {"entry": s["entry"], "entry_point": s.get("entry_point") or "",
               "does": s.get("does") or "", "uses": list(s.get("uses") or [])}
        if s.get("saved_agent"):
            # One of the person's saved agents, at the version pinned when it was planned.
            row["saved_agent"] = dict(s["saved_agent"])
        if s.get("agent"):
            row["agent"] = s["agent"]
        if s.get("check") is not None:
            row["check"] = dict(s["check"])
        out.append(row)
    return out


# Returns: The workflow (haskap-host/1, as data) of a reusable workflow's checked ``steps``,
#   built as a plan's is (planner.plan_to_workflow) with no task of its own: each step's task is
#   what it does; named ``name``.
def workflow_of_steps(name: str, description: str, steps: list[dict]) -> dict:
    from harness.haskap_agents import planner

    wf = planner.plan_to_workflow({"title": name, "goal": "", "done_when": [],
                                   "kill_criteria": []}, steps)
    return {**wf, "name": name, "description": description}


# propose_reusable_workflow: checks a reusable workflow (its name and description, its inputs,
#   checks and what it delivers; its steps as a plan's are; its workflow built from them, or its
#   own, checked as a plan's is and using only the entries its steps name) and keeps it as the
#   conversation's proposed workflow (a new version each time), for the person to save.
# Returns: (what Haskap is told, is_error).
def propose(conv, a: dict) -> tuple[str, bool]:
    from harness.haskap_agents import planner

    name = " ".join(str(a.get("name") or "").split())
    description = " ".join(str(a.get("description") or "").split())
    problems = store.check_meta(a.get("name"), a.get("description"))
    inputs, why = store.check_inputs(a.get("inputs"))
    problems += why
    checks, why = store.check_lines(a.get("checks"), "checks")
    problems += why
    delivers, why = store.check_lines(a.get("delivers"), "delivers")
    problems += why
    steps, why = catalog_view.check_plan(a.get("steps"), conv.connection_kind())
    problems += why
    if problems:
        return "Not recorded: " + "; ".join(problems) + ". Fix these and call again.", True
    own = a.get("workflow") not in (None, "", {})
    try:
        if own:
            wf, _sha, why = planner.checked(a.get("workflow"))
            if wf is None:
                raise store.SavedWorkflowError(why)
            extra = sorted(planner.entries_of(wf) - {s["entry"] for s in steps})
            extra += sorted(planner.saved_agents_of(wf) - {
                (s.get("saved_agent") or {}).get("id") for s in steps})
            if extra:
                raise store.SavedWorkflowError([
                    "the workflow uses " + ", ".join(extra) + ", which none of its steps "
                    "names: add a step for each"])
            wf = {**wf, "name": name, "description": description}
        else:
            wf = workflow_of_steps(name, description, steps)
        wf, _said = store.checked_for_saving(wf)
        _w, sha, _p = planner.checked(wf)
    except (store.SavedWorkflowError, AgentError) as exc:
        why = exc.problems if isinstance(exc, store.SavedWorkflowError) else [str(exc)]
        return ("Not recorded: the steps do not make a workflow: " + "; ".join(why)
                + ". Fix these and call again."), True
    with conv.mu:
        version = int((conv.doc.get("recipe") or {}).get("version") or 0) + 1
        conv.doc["recipe"] = {
            "version": version, "name": name, "description": description,
            "shape": "own" if own else "steps",
            "steps": [{"n": s["n"], "entry": s["entry"], "agent": s.get("agent") or "",
                       "name": str((s.get("saved_agent") or {}).get("name")
                                   or (s.get("credit") or {}).get("name") or s["entry"]),
                       "does": s.get("does") or "", "check": s.get("check") is not None,
                       **({"saved_agent": dict(s["saved_agent"])}
                          if s.get("saved_agent") else {})}
                      for s in steps],
            "plan": plan_steps(steps), "inputs": inputs, "checks": checks,
            "delivers": delivers, "workflow": wf, "workflow_sha256": sha, "saved": None,
            "at": _now()}
    return (f"Recorded workflow version {version}; the person sees it with Save workflow. "
            "Nothing is saved until they save it, and nothing runs from it: propose a task "
            "from it only when they ask to use it on one."), False


# Saves conversation ``conv``'s proposed workflow, version ``version``, into the person's saved
#   workflows, and says so in the conversation (only that it was saved and where).
# Returns: The saved record.  Errors: AgentError for no proposal, another version, one already
#   saved, or one the store refuses (its problems).
def _save(conv, version: int) -> dict:
    with conv.mu:
        prop = copy.deepcopy(conv.doc.get("recipe") or {})
    if not prop:
        raise AgentError("Haskap has not proposed a workflow here")
    if prop.get("version") != version:
        raise AgentError("the proposed workflow changed since you read it: read it again")
    if prop.get("saved"):
        raise AgentError("this workflow is already saved")
    try:
        rec = store.save(prop["workflow"], name=free_name(prop["name"]),
                         description=prop.get("description") or "", steps=prop.get("plan"),
                         shape=prop.get("shape") or "steps", inputs=prop.get("inputs"),
                         checks=prop.get("checks"), delivers=prop.get("delivers"),
                         source={"conversation": conv.id, "from": "proposal",
                                 "version": version})
    except store.SavedWorkflowError as exc:
        raise AgentError("it cannot be saved: " + "; ".join(exc.problems)) from None
    with conv.mu:
        conv.doc["recipe"]["saved"] = {"id": rec["id"], "name": rec["name"], "at": _now()}
    conv.add("haskap", saved_words(rec["name"]))
    return rec


# Returns: What the conversation says once a workflow is saved: only that, and where.
def saved_words(name: str) -> str:
    return f"Saved {name} as your workflow. It is on the Workflows tab of Agents and workflows."


# Returns: ``name``, or "name 2", "name 3"... when a saved or imported workflow has it already.
def free_name(name: str) -> str:
    taken = {" ".join(r["name"].split()).lower() for r in store.every()}
    base = " ".join(str(name or "").split())
    if base.lower() not in taken:
        return base
    for k in range(2, 100):
        tail = f" {k}"
        cand = base[:store.NAME_MAX - len(tail)].rstrip() + tail
        if cand.lower() not in taken:
            return cand
    return base


# Save workflow on the piece (POST /api/agents/c/<id>/save-workflow {version}).
# Returns: The conversation's view.  Errors: as _save; AgentError for no such conversation.
def save(cid: str, version: int, *, root=None) -> dict:
    from harness.haskap_agents import planner
    from harness.haskap_agents.conversation import load

    conv = load(planner.Planner, cid, root)
    _save(conv, version)
    conv.save()
    return conv.view()


# save_proposed_workflow: saves the proposed workflow when the person's last message asks for
#   it in their own words. Returns: (what Haskap is told, is_error).
def save_by_request(conv, a: dict) -> tuple[str, bool]:
    with conv.mu:
        said = next((m.get("text") or "" for m in reversed(conv.doc.get("messages") or [])
                     if m.get("who") == "person"), "")
        # A run's output quoted in it (Fix it and try again) is not the person's words.
        said = own_words(said)
        prop = conv.doc.get("recipe") or {}
    if not _SAVE_WORDS.search(said):
        return ("Not saved: only the person saves a workflow, with Save workflow or by asking "
                "you to save it in their own words. Their last message does not ask that."), True
    version = a.get("version") if isinstance(a.get("version"), int) else prop.get("version")
    try:
        rec = _save(conv, int(version or 0))
    except AgentError as exc:
        return f"Not saved: {exc}.", True
    return (f"Saved as {rec['name']} (id {rec['id']}), on the Workflows tab of Agents and "
            "workflows. Confirm only that, in a sentence. To use it on a task now, call "
            "propose_task with from_workflow."), False


# ---------------------------------------------------------------- using a saved workflow

# Reads propose_task's ``from_workflow`` ({id, inputs: {name: value}}) in arguments ``a``: the
#   saved workflow it names, its inputs filled from what Haskap says the person said (a default
#   for one not given), and its steps as the plan.
# Returns: (the arguments with its steps as "plan", the use: {"rec", "values": [{name, value}]}
#   or None without from_workflow, the problems).
def taking(a: dict) -> tuple[dict, dict | None, list[str]]:
    fw = a.get("from_workflow")
    if fw in (None, "", {}):
        return a, None, []
    if not isinstance(fw, dict) or not str(fw.get("id") or "").strip():
        return a, None, ["from_workflow needs the saved workflow's id (list_saved_workflows)"]
    if a.get("plan"):
        return a, None, [("with from_workflow, leave plan out: the plan is the saved "
                          "workflow's steps (to change them, propose a plan without "
                          "from_workflow)")]
    rec = store.find(str(fw["id"]))
    if rec is None:
        return a, None, [not_found(fw["id"])]
    gone = missing_agents(rec)
    if gone:
        # A step's saved agent was deleted (or that version is gone, or it is turned off): said
        # plainly, before anything is planned.
        return a, None, [f"{rec['name']} cannot be used as it is: " + " ".join(gone)
                         + " Tell the person this plainly, in their words, and offer to make "
                         "the agent again or to change the workflow"]
    given = fw.get("inputs") if fw.get("inputs") is not None else {}
    if not isinstance(given, dict):
        return a, None, ["from_workflow's inputs is an object of {input name: value}"]
    names = {i["name"].lower(): i["name"] for i in rec["inputs"]}
    unknown = [k for k in given if str(k).strip().lower() not in names]
    if unknown:
        return a, None, [", ".join(map(str, unknown)) + f" is not an input of {rec['name']}; "
                         "its inputs: " + (", ".join(names.values()) or "none")]
    said = {str(k).strip().lower(): " ".join(str(v or "").split())[:500]
            for k, v in given.items()}
    values, missing = [], []
    for i in rec["inputs"]:
        v = said.get(i["name"].lower()) or i.get("default") or ""
        (values if v else missing).append({"name": i["name"], "value": v} if v else i)
    if missing:
        return a, None, [
            f"{rec['name']} asks for " + ", ".join(m["name"] for m in missing) + " each time, "
            "and the person has not said it: ask them with ask_questions (sets: other, one "
            "question each, its hint in your words), then call propose_task again with their "
            "answers in from_workflow's inputs"]
    plan = copy.deepcopy(rec["steps"] or steps_of(rec["workflow"]))
    # The models the person chose for its steps this time (a saved workflow keeps none): each
    # set on its step as a plan step's model, checked by planner.step_models as one.
    models = fw.get("models") if fw.get("models") is not None else {}
    if not isinstance(models, dict):
        return a, None, ["from_workflow's models is an object of {step number: route/model}"]
    for k, ref in models.items():
        n = int(k) if str(k).strip().isdigit() else 0
        if not 1 <= n <= len(plan) or not isinstance(plan[n - 1], dict):
            return a, None, [(f"from_workflow's models names step {k}, but {rec['name']} has "
                              f"steps 1 to {len(plan)}")]
        ref = str(ref or "").strip()
        if ref:
            plan[n - 1]["model"] = ref
            for key in ("spread", "model_why", "stays", "spread_off"):
                plan[n - 1].pop(key, None)
    return {**a, "plan": plan}, {"rec": rec, "values": values}, []


# Returns: Why each step of saved workflow ``rec`` (every's shape) done by one of the person's
#   saved agents cannot use it now ("Step 2: Your agent Security Reviewer was deleted, ..."), in
#   the person's words; [] when every one can.
def missing_agents(rec: dict) -> list[str]:
    from harness.host import saved_agents

    out = []
    steps = rec.get("steps") or steps_of(rec.get("workflow") or {})
    for k, s in enumerate(steps, 1):
        ref = s.get("saved_agent") if isinstance(s, dict) else None
        if not isinstance(ref, dict) or not ref.get("id"):
            continue
        why = saved_agents.problem(str(ref["id"]), int(ref.get("version") or 0),
                                   str(ref.get("name") or ""))
        if why:
            out.append(f"Step {k}: {why}")
    return out


# Returns: The inputs ``values`` ([{name, value}]) as a step's task says them, or "".
def inputs_text(values) -> str:
    rows = [f"- {v.get('name')}: {v.get('value')}" for v in values or []
            if isinstance(v, dict) and v.get("value")]
    return ("Its inputs this time:\n" + "\n".join(rows)) if rows else ""


# Returns: (the workflow saved workflow ``use`` runs as for task ``task`` ({title, goal,
#   done_when, kill_criteria, inputs}) with checked plan steps ``steps``, its sha256, the
#   problems): None for one that runs as its steps in order (shape "steps": the plan's own
#   workflow, built as every plan's is); else its own workflow with each step given the goal, the
#   inputs and what it does, its checks the task's kill criteria, checked as Haskap's own
#   workflow for a plan is (its shape, bounds and catalog names; only the entries the plan names).
def for_run(use: dict, task: dict, steps: list[dict]) -> tuple[dict | None, str, list[str]]:
    from harness.haskap_agents import planner

    rec = use["rec"]
    if rec.get("shape") != "own":
        return None, "", []
    wf = copy.deepcopy(rec["workflow"])
    done = "; ".join(task.get("done_when") or [])
    lead = "\n\n".join(x for x in (task.get("goal") or "", inputs_text(use["values"])) if x)
    kill = [str(k) for k in task.get("kill_criteria") or []]
    for n in wf.get("nodes") or []:
        if n.get("type") in ("entry", "extracted", "agent"):
            what = str(n.get("task") or n.get("label") or "").strip()
            n["task"] = (lead + (f"\n\nThis step: {what}" if what else "")
                         + (f"\n\nA finished result shows: {done}" if done else "")).strip()
        elif n.get("type") == "check":
            n["kill_criteria"] = kill
            # Whether this time's task is documentation only is the task's, never the recipe's.
            n.pop("documentation", None)
            if task.get("documentation_only"):
                n["documentation"] = [str(f) for f in task["documentation_only"]]
    data, sha, problems = planner.checked(wf)
    if data is None:
        return None, "", problems
    extra = sorted(planner.entries_of(data) - {s["entry"] for s in steps})
    extra += sorted(planner.saved_agents_of(data) - {
        (s.get("saved_agent") or {}).get("id") for s in steps})
    if extra:
        return None, "", ["the saved workflow uses " + ", ".join(extra) + ", which its steps "
                          "do not name"]
    return data, sha, []


# Records on conversation document ``doc`` (its lock held) which saved workflow the plan just
#   recorded came from (``use``; None: none, clearing an earlier one) and, for one with its own
#   workflow, that workflow (``own``: (data, sha256)) as the plan's, offered at its Start as
#   Haskap's own workflow is.
def record_use(doc: dict, use: dict | None, own: tuple | None, version: int) -> None:
    if use is None:
        doc["from_workflow"] = None
        return
    rec = use["rec"]
    doc["from_workflow"] = {"id": rec["id"], "name": rec["name"], "inputs": use["values"]}
    if own is not None and own[0] is not None:
        doc.update(workflow=own[0], workflow_sha256=own[1], workflow_from="haskap",
                   workflow_task_version=version,
                   workflow_notes=f"From your workflow {rec['name']}.")


# ---------------------------------------------------------------- a plan saved as a workflow

# Returns: A short input name from question ``q`` ("Which language?" -> "Which language").
def _input_name(q: str) -> str:
    words = " ".join(str(q or "").split()).rstrip("?.:! ")
    if len(words) <= store.INPUT_NAME_MAX:
        return words
    cut = words[:store.INPUT_NAME_MAX + 1].rsplit(" ", 1)[0]
    return (cut or words[:store.INPUT_NAME_MAX]).rstrip(",;: ")


# Returns: The inputs a plan saved as a workflow asks for each time, from conversation view
#   ``v`` with no model call: each question Haskap asked about the work itself (a survey's
#   "other" questions, and the questions of conversations started before surveys) with its
#   answer as the default, and the repository when a step works on the project.
def inputs_of_plan(v: dict, works_on_project: bool = False) -> list[dict]:
    out, seen = [], set()

    def add(q, answer):
        name = _input_name(q)
        if not name or name.lower() in seen or len(out) >= store.MAX_INPUTS:
            return
        seen.add(name.lower())
        out.append({"name": name, "hint": " ".join(str(q).split())[:store.HINT_MAX],
                    "default": " ".join(str(answer or "").split())[:store.DEFAULT_MAX]})

    for q in v.get("questions") or []:
        if isinstance(q, dict) and q.get("question"):
            add(q["question"], q.get("answer"))
    for s in v.get("surveys") or []:
        answers = s.get("answers") if isinstance(s, dict) else None
        if not answers:
            continue
        for k, q in enumerate(s.get("questions") or []):
            if isinstance(q, dict) and q.get("sets") == "other" and q.get("question"):
                a = answers[k] if k < len(answers) else ""
                add(q["question"], a.get("label") if isinstance(a, dict) else a)
    if works_on_project and "repository" not in seen and len(out) < store.MAX_INPUTS:
        out.append({"name": "Repository", "hint": "The repository it works on",
                    "default": "The chosen project"})
    return out


# Saves the plan of conversation ``cid`` (its version ``version``) as a workflow of the
#   person's: its steps in order (``which`` "plan": the workflow every plan gets, shape "steps")
#   or Haskap's own workflow for it (``which`` "haskap", shape "own"), named by the plan's
#   title, described by its goal, asking each time for ``inputs`` (inputs_of_plan); ``doc`` the
#   workflow as the plan's card shows it. Says in the conversation that it was saved, and where.
# Returns: The saved record.  Errors: AgentError (the plan changed, or the store refuses it).
def save_plan(cid: str, version: int, which: str, doc: dict, inputs: list[dict], *,
              root=None) -> dict:
    from harness.haskap_agents import planner
    from harness.haskap_agents.conversation import load

    conv = load(planner.Planner, cid, root)
    with conv.mu:
        task = copy.deepcopy(conv.doc.get("task") or {})
        plan = copy.deepcopy(conv.doc.get("plan") or [])
    if not task or int(task.get("version") or 0) != version:
        raise AgentError("the plan changed since you read it: read it again")
    goal = " ".join(str(task.get("goal") or "").split())
    name = free_name(" ".join(str(task.get("title") or "A plan").split())[:store.NAME_MAX])
    description = goal[:store.DESCRIPTION_MAX]
    if which == "plan":
        wf = workflow_of_steps(name, description, plan)
    else:
        # Haskap's own workflow for the plan, its steps' tasks without this task's goal.
        wf = copy.deepcopy(doc)
        for n in wf.get("nodes") or []:
            text = str(n.get("task") or "")
            if goal and text.startswith(task.get("goal") or "\0"):
                n["task"] = text[len(task.get("goal") or ""):].strip()
    try:
        rec = store.save(wf, name=name, description=description, steps=plan_steps(plan),
                         shape="steps" if which == "plan" else "own", inputs=inputs,
                         delivers=list(task.get("done_when") or [])[:store.MAX_LINES],
                         source={"conversation": cid, "from": "plan", "version": version})
    except store.SavedWorkflowError as exc:
        raise AgentError("it cannot be saved: " + "; ".join(exc.problems)) from None
    with conv.mu:
        conv.doc["plan_saved"] = {"task_version": version, "id": rec["id"], "name": rec["name"],
                                  "at": _now()}
    conv.add("haskap", saved_words(rec["name"]))
    conv.save()
    return rec
