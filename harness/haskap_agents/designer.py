# harness/haskap_agents/designer.py
# Purpose: The barebones Designer: a host agent given the short skill file
#   skills/designer.md and Haskap's MCP tools. It composes a custom workflow from catalog
#   entries and the agents extracted from them, as a host workflow (the haskap-host/1
#   format the LangGraph host runs: harness.host.workflow), checked for its shape, its
#   bounds and its catalog names before it is kept. It never writes adapters or code. Also
#   turns a Task Planner's plan into a first host workflow, without a model.
# Used by: the UI (harness.ui.agents_routes; harness.ui.plan_runs runs its workflow for a
#   plan), tests/haskap_agents, scripts/live_haskap_agents.py.
#
# Today's Designer (harness.workflow.designer, custom_workflows) is untouched; this is the
# new path beside it.

from __future__ import annotations

import json
import re
from pathlib import Path

from harness.haskap_agents import catalog_view, tools
from harness.haskap_agents.conversation import AgentError, Conversation
from harness.haskap_agents.conversation import listing as _listing
from harness.haskap_agents.conversation import load as _load

# How many times a person's "revise" may send a plan's workflow back to its first step.
REVISE_MAX = 2


class Designer(Conversation):
    KIND, SKILL, AGENT = "designer", "designer.md", "designer"

    def specs(self) -> list[tools.Spec]:
        return tools.designer_tools(self, self.connection_kind())

    def holding(self) -> str:
        wf = self.doc.get("workflow")
        return json.dumps(wf, indent=1) if wf else ""

    # propose_workflow: checks and keeps the workflow (a new version each time).
    # Returns: (what the agent is told, is_error).
    def propose_workflow(self, a: dict) -> tuple[str, bool]:
        from harness.host import workflow as hw

        data = a.get("workflow")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError as exc:
                return f"Not recorded: the workflow is not JSON ({exc}).", True
        try:
            wf = hw.parse(data)
        except hw.HostWorkflowError as exc:
            return "Not recorded: " + "; ".join(exc.problems) + ". Fix these and call again.", True
        problems = catalog_view.workflow_problems(wf)
        if problems:
            return "Not recorded: " + "; ".join(problems) + ". Fix these and call again.", True
        with self.mu:
            version = int(self.doc.get("workflow_version") or 0) + 1
            self.doc.update(workflow=wf.dump(), workflow_sha256=hw.sha256(wf),
                            workflow_version=version, state="proposed",
                            workflow_notes=str(a.get("notes") or "").strip())
        return f"Recorded workflow version {version}; the person sees it now.", False


# Returns: A node id from ``text`` (lower-case letters, digits, - and _; at most 48).
def _nid(text: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")
    return (s or "step")[:48]


# Returns: A host workflow (haskap-host/1, checked) that runs a Task Planner's plan: its
#   steps in order (each taking the earlier steps it uses; a step naming an extracted
#   agent is an extracted node; a step run as a check is an entry node with "check" over
#   the steps it uses, or the working copy, which must pass to go on), then Haskap's checks
#   of what the other steps made (given the task's kill criteria), then the person's
#   approval; accept ends it completed, revise goes back to the first step (at most
#   REVISE_MAX times), reject, a failed step or a check that does not pass ends it as not
#   done.
# ``memory`` gives a step's number the text of the project memory facts it names (harness.
#   memory.step_text), added to its task.
# Errors: AgentError when the planner conversation has no plan, or it does not check.
def plan_to_workflow(task: dict, plan: list[dict], memory: dict | None = None) -> dict:
    from harness.host import workflow as hw

    if not task or not plan:
        raise AgentError("the conversation has no task and plan yet")
    ids = {s["n"]: _nid(f"s{s['n']}-{s['entry']}") for s in plan}
    nodes: list[dict] = []
    edges: list[dict] = []
    for k, s in enumerate(plan):
        nid = ids[s["n"]]
        node = {"type": "entry", "id": nid, "label": s.get("does") or s["entry"],
                "entry": s["entry"], "entry_point": s["entry_point"],
                "task": "\n\n".join(t for t in (
                    f"{task['goal']}\n\nThis step: {s.get('does') or ''}".strip(),
                    (memory or {}).get(s["n"], "")) if t),
                "inputs": [ids[u] for u in s.get("uses") or [] if u in ids]}
        if s.get("agent"):
            # A step an agent extracted from the entry does (harness.host.extracted).
            node.update(type="extracted", agent=s["agent"])
            node.pop("entry_point")
        elif s.get("check") is not None:
            # A catalog entry run as a check: of the steps it uses, else the working copy.
            node["check"] = {"of": node["inputs"],
                             "fail_at": str((s["check"] or {}).get("fail_at") or "warning")}
        nodes.append(node)
        nxt = ids[plan[k + 1]["n"]] if k + 1 < len(plan) else "check"
        done = ["passed"] if node.get("check") else ["completed"]
        edges += [{"from": nid, "to": nxt, "when": done},
                  {"from": nid, "to": "not-done", "when": ["failed", "stopped"]}]
    made = [ids[s["n"]] for s in plan if s.get("check") is None]
    nodes.append({"type": "check", "id": "check", "label": "Haskap's checks",
                  "of": made or [ids[s["n"]] for s in plan],
                  "kill_criteria": [str(k) for k in task.get("kill_criteria") or []]})
    edges += [{"from": "check", "to": "approve", "when": ["passed"]},
              {"from": "check", "to": "not-done"}]
    nodes.append({"type": "person", "id": "approve", "label": "Your approval",
                  "question": "Is this what you asked for? Kill criteria: "
                              + "; ".join(task.get("kill_criteria") or []),
                  "of": [ids[s["n"]] for s in plan]})
    nodes.append({"type": "end", "id": "not-done", "label": "Not done",
                  "outcome": "target_unmet"})
    edges += [{"from": "approve", "to": hw.END, "when": ["accept"]},
              {"from": "approve", "to": ids[plan[0]["n"]], "when": ["revise"],
               "max": REVISE_MAX},
              {"from": "approve", "to": "not-done", "when": ["reject"]}]
    steps = (len(plan) + 2) * (REVISE_MAX + 1) + 2
    data = {"format": hw.FORMAT, "name": task.get("title") or "Planned task",
            "description": task.get("goal", ""), "start": ids[plan[0]["n"]],
            "max_steps": min(steps, hw.HARD_MAX_STEPS), "nodes": nodes, "edges": edges}
    try:
        wf = hw.parse(data)
    except hw.HostWorkflowError as exc:
        raise AgentError("the plan does not make a workflow: " + "; ".join(exc.problems)) \
            from None
    problems = catalog_view.workflow_problems(wf)
    if problems:
        raise AgentError("the plan does not make a workflow: " + "; ".join(problems))
    return wf.dump()


# Returns: {step number: the text of the project memory facts it names} for planner
#   conversation view ``p`` (only facts still current; {} when it does not use memory).
def _memory_of(p: dict) -> dict:
    project = (p.get("project") or {}).get("path") if isinstance(p.get("project"), dict) else ""
    if not project or p.get("memory") is False:
        return {}
    from harness import memory

    return {s["n"]: memory.step_text(memory.by_refs(project, s.get("memory")))
            for s in p.get("plan") or [] if s.get("memory")}


# ----------------------------------------------------------------- the API

# Starts a Designer conversation on ``connection`` and runs its first turn.
# Inputs: ``request`` what the person wants composed; ``planner`` a Task Planner
#   conversation id whose task and plan it starts from (its plan's workflow given as a
#   draft); ``root``, ``opener`` as planner.start.
# Returns: The view; ``workflow`` once one is proposed.
# Errors: hosting.HostUnavailable; AgentError.
def start(request: str, connection: str, *, planner: str = "", root: Path | None = None,
          opener=None) -> dict:
    text = str(request or "").strip()
    brief = ""
    fields: dict = {"request": text, "source": None, "workflow": None}
    if planner:
        from harness.haskap_agents import planner as planner_mod

        p = planner_mod.get(planner, root=root)
        if not p.get("task"):
            raise AgentError("that Task Planner conversation has no task yet")
        draft = plan_to_workflow(p["task"], p.get("plan") or [], _memory_of(p))
        fields.update(source=planner, workflow=draft, workflow_version=0,
                      source_version=int(p["task"].get("version") or 0))
        brief = ("The Task Planner's task and plan:\n"
                 + json.dumps({"task": p["task"], "plan": p.get("plan"),
                               "alternatives": p.get("alternatives")}, indent=1)
                 + "\n\nA first workflow made from that plan (a draft, not yet proposed):\n"
                 + json.dumps(draft, indent=1) + "\n\n")
        text = text or "Turn this plan into a workflow; improve it where the catalog allows."
    if not text:
        raise AgentError("say what you want composed")
    conv = Designer.new(connection, root, **fields)
    conv.add("person", text)
    return conv.run(brief + "The person asks:\n" + text, opener)


# Continues Designer conversation ``cid`` with what the person says.
# Returns: The view.  Errors: AgentError, Busy.
def say(cid: str, text: str, *, root: Path | None = None, opener=None) -> dict:
    text = str(text or "").strip()
    if not text:
        raise AgentError("say something")
    conv = _load(Designer, cid, root)
    conv.add("person", text)
    return conv.run(text, opener)


# Returns: The view of ``cid``.  Errors: AgentError.
def get(cid: str, *, root: Path | None = None) -> dict:
    return _load(Designer, cid, root).view()


# Runs again the turn of ``cid`` that did not finish, with its saved text (as
#   planner.retry).  Returns: The view.  Errors: AgentError; as Conversation.run.
def retry(cid: str, *, root: Path | None = None, opener=None) -> dict:
    return _load(Designer, cid, root).retry(opener)


# Approves the larger budget for ``cid`` and retries its turn (as planner.approve_more).
# Returns: The view.  Errors: AgentError; as Conversation.run.
def approve_more(cid: str, *, root: Path | None = None, opener=None) -> dict:
    return _load(Designer, cid, root).approve_more(opener)


# Returns: Every Designer conversation, newest first.
def listing(*, root: Path | None = None) -> list[dict]:
    return _listing("designer", root)


# Ends the session of ``cid`` in this process (its record stays).
def close(cid: str, *, root: Path | None = None) -> None:
    _load(Designer, cid, root).close()


__all__ = ("REVISE_MAX", "Designer", "close", "get", "listing", "plan_to_workflow", "say",
           "start")
