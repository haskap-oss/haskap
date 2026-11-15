# harness/host/agentspec.py
# Purpose: Open Agent Spec (pyagentspec, Apache-2.0 OR UPL-1.0) import and export for host
#   workflows (harness.host.workflow): a host workflow is exported as an Agent Spec Flow
#   (YAML or JSON) and a Flow, or a single Agent, is imported as a host workflow.
# Used by: harness.host.cli (`harness host import`, `harness host export`, a run given a
#   spec), tests/host.
#
# How the two map:
#   entry node   AgentNode whose Agent is named after the catalog entry, its task the
#                Agent's system prompt;
#   agent node   AgentNode whose Agent is the host agent (claude-code, codex);
#   extracted    AgentNode whose Agent is named "<entry>:<agent id>" (the extracted agent);
#   person node  InputMessageNode, its question the message;
#   check node   ToolNode calling Haskap's own check tool (CHECK_TOOL);
#   end node     EndNode, its outcome the branch name; the reserved end is EndNode "end";
#   edges        ControlFlowEdges; a node whose edges have conditions or bounds goes through a
#                BranchingNode "<id>-route" mapping its outcome to a branch per edge.
# Every exported component carries its Haskap fields in metadata["haskap"], so an export
# imports back to the same workflow. A spec made elsewhere imports by its structure: its
# Agents and LLM nodes run as one turn of a host agent (DEFAULT_HOST_AGENT) on the run's
# connection; the spec's LLM configuration and its tools are not used (a host agent works
# with its own tools under Haskap's command check), and the notes say so. API, map,
# parallel, sub-flow, exception and other tool nodes are refused: the host runs only
# entries, host agents, people's decisions and Haskap's checks. No model or network use.

from __future__ import annotations

import re
from typing import Any

from pyagentspec.agent import Agent
from pyagentspec.flows.edges import ControlFlowEdge, DataFlowEdge
from pyagentspec.flows.flow import Flow
from pyagentspec.flows.nodes import (
    AgentNode,
    BranchingNode,
    EndNode,
    InputMessageNode,
    LlmNode,
    StartNode,
    ToolNode,
)
from pyagentspec.llms import LlmConfig
from pyagentspec.property import StringProperty
from pyagentspec.serialization import AgentSpecDeserializer, AgentSpecSerializer
from pyagentspec.tools import ServerTool

from harness.host import workflow as hw

# Haskap's check tool, as a check node is exported.
CHECK_TOOL = "haskap_check"
# The model id the exported LLM configuration names when a node uses the run's model.
RUN_MODEL = "haskap:run-model"
# The bound an imported loop's closing edge is given (a spec states none).
IMPORT_LOOP_MAX = 3
# The branch an edge without a condition is taken on.
DEFAULT_BRANCH = BranchingNode.DEFAULT_BRANCH if hasattr(BranchingNode, "DEFAULT_BRANCH") \
    else "default"
_SLUG = re.compile(r"[^a-z0-9_-]+")


def _outcome_prop() -> StringProperty:
    return StringProperty(title="outcome", description="How the step ended (an outcome word)")


def _meta(**haskap) -> dict:
    return {"haskap": haskap}


# ------------------------------------------------------------------ export

# Returns: The host workflow as an Agent Spec Flow (deterministic component ids).
def to_flow(wf: hw.HostWorkflow) -> Flow:
    run_llm = LlmConfig(id="llm:run", name="the run's model", model_id=RUN_MODEL,
                        metadata=_meta(run_model=True))
    start = StartNode(id="node:__start__", name="start")
    made: dict[str, Any] = {}
    for n in wf.nodes:
        made[n.id] = _node(n, run_llm)
    end = None
    if any(e.to == hw.END for e in wf.edges):
        end = EndNode(id="node:end", name=hw.END, branch_name="completed",
                      metadata=_meta(end=True))
    nodes: list[Any] = [start, *made.values()] + ([end] if end is not None else [])
    control = [ControlFlowEdge(id="edge:start", name="start", from_node=start,
                               to_node=made[wf.start])]
    data: list[DataFlowEdge] = []
    for n in wf.nodes:
        outs = wf.edges_from(n.id)
        if not outs:
            continue
        target = (lambda t: end if t == hw.END else made[t])
        if len(outs) == 1 and not outs[0].when and outs[0].max is None:
            e = outs[0]
            control.append(ControlFlowEdge(
                id=f"edge:{n.id}#0", name=f"{n.id} to {e.to}", from_node=made[n.id],
                to_node=target(e.to), metadata=_meta(**_edge_meta(e, 0))))
            continue
        # The outcome each branch is taken on: the first edge whose condition names it.
        mapping: dict[str, str] = {}
        for k, e in enumerate(outs):
            for w in e.when:
                mapping.setdefault(w, f"edge-{k}")
        branch = BranchingNode(id=f"node:{n.id}-route", name=f"{n.id}-route",
                               mapping=mapping, inputs=[_outcome_prop()],
                               metadata=_meta(route_of=n.id))
        nodes.append(branch)
        control.append(ControlFlowEdge(id=f"edge:{n.id}-route", name=f"{n.id} to its route",
                                       from_node=made[n.id], to_node=branch))
        if any(o.title == "outcome" for o in made[n.id].outputs):
            data.append(DataFlowEdge(id=f"data:{n.id}", name=f"{n.id} outcome",
                                     source_node=made[n.id], source_output="outcome",
                                     destination_node=branch,
                                     destination_input="outcome"))
        default_done = False
        for k, e in enumerate(outs):
            if e.when:
                name = f"edge-{k}"
            elif not default_done:
                name, default_done = DEFAULT_BRANCH, True
            else:
                name = f"edge-{k}"
            control.append(ControlFlowEdge(
                id=f"edge:{n.id}#{k}", name=f"{n.id} to {e.to}", from_node=branch,
                from_branch=name, to_node=target(e.to),
                metadata=_meta(**_edge_meta(e, k))))
    return Flow(id=f"flow:{_slug(wf.name) or 'workflow'}", name=wf.name,
                description=wf.description or None, start_node=start, nodes=nodes,
                control_flow_connections=control, data_flow_connections=data,
                metadata=_meta(format=hw.FORMAT, max_steps=wf.max_steps, start=wf.start))


def _edge_meta(e: hw.Edge, k: int) -> dict:
    out: dict[str, Any] = {"from": e.from_, "to": e.to, "when": list(e.when), "index": k}
    if e.max is not None:
        out["max"] = e.max
    return out


# Returns: The Agent Spec node of one host node.
def _node(n, run_llm: LlmConfig):
    fields = n.model_dump(mode="json", by_alias=True, exclude_none=True)
    meta = _meta(node=fields)
    if n.type in ("entry", "agent", "extracted"):
        llm = run_llm if not n.model else LlmConfig(
            id=f"llm:{n.id}", name=n.model, model_id=n.model, metadata=_meta(model=n.model))
        who = {"entry": getattr(n, "entry", ""), "agent": getattr(n, "agent", ""),
               "extracted": f"{getattr(n, 'entry', '')}:{getattr(n, 'agent', '')}"}[n.type]
        agent = Agent(id=f"agent:{n.id}", name=who, system_prompt=n.task or n.label or who,
                      llm_config=llm, outputs=[_outcome_prop()],
                      metadata=_meta(entry=who))
        return AgentNode(id=f"node:{n.id}", name=n.id, description=n.label or None,
                         agent=agent, metadata=meta)
    if n.type == "person":
        return InputMessageNode(id=f"node:{n.id}", name=n.id, description=n.label or None,
                                message=n.question or None, metadata=meta)
    if n.type == "check":
        tool = ServerTool(id=f"tool:{n.id}", name=CHECK_TOOL,
                          description="Haskap's checks of what earlier steps produced, by "
                                      "output kind", outputs=[_outcome_prop()])
        return ToolNode(id=f"node:{n.id}", name=n.id, description=n.label or None,
                        tool=tool, metadata=meta)
    return EndNode(id=f"node:{n.id}", name=n.id, description=n.label or None,
                   branch_name=n.outcome, metadata=meta)


# Returns: The host workflow as Agent Spec text, YAML or JSON.
def export(wf: hw.HostWorkflow, fmt: str = "yaml") -> str:
    flow = to_flow(wf)
    s = AgentSpecSerializer()
    return s.to_json(flow) if fmt == "json" else s.to_yaml(flow)


# ------------------------------------------------------------------ import

def _slug(name: str) -> str:
    return _SLUG.sub("-", str(name or "").strip().lower()).strip("-_")[:48]


# Returns: An Agent Spec component read from text (JSON when it starts with "{", else YAML).
# Errors: hw.HostWorkflowError when it cannot be read.
def read(text: str):
    d = AgentSpecDeserializer()
    try:
        return d.from_json(text) if text.lstrip().startswith("{") else d.from_yaml(text)
    except Exception as exc:
        raise hw.HostWorkflowError([f"not an Agent Spec document: {exc}"]) from exc


# Imports Agent Spec text (a Flow, or a single Agent) as a host workflow.
# Returns: (the host workflow as data, checked, and notes on what of the spec is not used).
# Errors: hw.HostWorkflowError when it holds what the host cannot run, or does not check.
def import_text(text: str, *, host_agent: str = hw.DEFAULT_HOST_AGENT
                ) -> tuple[dict, list[str]]:
    comp = read(text)
    notes: list[str] = []
    if isinstance(comp, Agent):
        nid = _slug(comp.name) or "agent"
        node = _agent_node(comp, nid, host_agent, notes)
        data = {"format": hw.FORMAT, "name": comp.name, "description": comp.description or "",
                "start": nid, "nodes": [node], "edges": [{"from": nid, "to": hw.END}]}
        hw.parse(data)
        return data, notes
    if not isinstance(comp, Flow):
        raise hw.HostWorkflowError([f"a {type(comp).__name__} is not a Flow or an Agent"])
    return _from_flow(comp, host_agent, notes), notes


# Returns: The host node of an Agent without Haskap metadata: one turn of the host agent
#   with the Agent's system prompt as its task.
def _agent_node(agent: Agent, nid: str, host_agent: str, notes: list[str]) -> dict:
    if agent.tools or agent.toolboxes:
        notes.append(f"{nid}: the spec's tools ({', '.join(t.name for t in agent.tools)}) are "
                     "not run; the host agent works with its own tools")
    if agent.llm_config is not None and agent.llm_config.model_id != RUN_MODEL:
        notes.append(f"{nid}: the spec's model {agent.llm_config.model_id!r} is not used; the "
                     "run's connection is")
    return {"id": nid, "type": "agent", "agent": host_agent,
            "label": agent.description or agent.name, "task": agent.system_prompt}


def _from_flow(flow: Flow, host_agent: str, notes: list[str]) -> dict:
    ids: dict[str, str] = {}          # Agent Spec component id -> host node id (or END)
    nodes: list[dict] = []
    branches: dict[str, BranchingNode] = {}
    refused: list[str] = []
    for n in flow.nodes:
        h = (n.metadata or {}).get("haskap") or {}
        if isinstance(n, StartNode):
            continue
        if isinstance(n, BranchingNode):
            branches[n.id] = n
            continue
        if isinstance(n, EndNode) and h.get("end"):
            ids[n.id] = hw.END
            continue
        if isinstance(h.get("node"), dict):
            node = dict(h["node"])
        elif isinstance(n, AgentNode):
            node = _agent_node(n.agent, _slug(n.name), host_agent, notes) \
                if isinstance(n.agent, Agent) else None
            if node is None:
                refused.append(f"{n.name}: an AgentNode whose agent is a "
                               f"{type(n.agent).__name__}")
                continue
        elif isinstance(n, LlmNode):
            notes.append(f"{_slug(n.name)}: an LLM node runs as one turn of {host_agent} on "
                         "the run's connection")
            node = {"id": _slug(n.name), "type": "agent", "agent": host_agent,
                    "label": n.description or n.name, "task": n.prompt_template,
                    "workspace": "own"}
        elif isinstance(n, InputMessageNode):
            node = {"id": _slug(n.name), "type": "person", "label": n.description or "",
                    "question": n.message or n.name}
        elif isinstance(n, EndNode):
            outcome = n.branch_name if n.branch_name in hw.END_OUTCOMES else "completed"
            node = {"id": _slug(n.name), "type": "end", "outcome": outcome}
        elif isinstance(n, ToolNode) and getattr(n.tool, "name", "") == CHECK_TOOL:
            node = {"id": _slug(n.name), "type": "check", "of": []}
        else:
            refused.append(f"{n.name}: a {type(n).__name__} (the host runs only entries, host "
                           "agents, people's decisions and Haskap's checks)")
            continue
        ids[n.id] = node["id"]
        nodes.append(node)
    if refused:
        raise hw.HostWorkflowError(refused)
    edges, start = _edges(flow, ids, branches)
    meta = (flow.metadata or {}).get("haskap") or {}
    data = {"format": hw.FORMAT, "name": flow.name, "description": flow.description or "",
            "start": start, "nodes": nodes, "edges": edges}
    if isinstance(meta.get("max_steps"), int):
        data["max_steps"] = meta["max_steps"]
    _bound_loops(data, notes)
    hw.parse(data)
    return data


# Gives every edge that closes a loop without a bound (a back edge of a depth-first walk
# from the start over the edges with no max) the bound IMPORT_LOOP_MAX, with a note: Agent
# Spec has no loop bounds, and the host never runs an unbounded loop.
def _bound_loops(data: dict, notes: list[str]) -> None:
    out: dict[str, list[dict]] = {}
    for e in data["edges"]:
        out.setdefault(e["from"], []).append(e)
    state: dict[str, int] = {}

    def walk(nid: str) -> None:
        state[nid] = 1
        for e in out.get(nid, ()):
            if e.get("max") is not None or e["to"] == hw.END:
                continue
            if state.get(e["to"]) == 1:
                e["max"] = IMPORT_LOOP_MAX
                notes.append(f"the loop {nid} -> {e['to']} is bounded: taken at most "
                             f"{IMPORT_LOOP_MAX} times")
            elif e["to"] not in state:
                walk(e["to"])
        state[nid] = 2

    walk(data["start"])


# Returns: (the host edges, the start node id) of a Flow's control flow: an edge into a
#   BranchingNode becomes one host edge per branch, taken on the outcomes its mapping sends
#   there (the default branch last, always); edges exported by Haskap are rebuilt from their
#   metadata (their order, conditions and bounds).
# Errors: hw.HostWorkflowError for a flow without a start edge or with branches chained.
def _edges(flow: Flow, ids: dict[str, str], branches: dict) -> tuple[list[dict], str]:
    start = ""
    by_source: dict[str, list[tuple[int, dict]]] = {}
    out_of_branch: dict[str, list[ControlFlowEdge]] = {}
    for e in flow.control_flow_connections:
        if e.from_node.id in branches:
            out_of_branch.setdefault(e.from_node.id, []).append(e)
    for e in flow.control_flow_connections:
        src, dst = e.from_node, e.to_node
        if isinstance(src, StartNode):
            start = ids.get(dst.id, "")
            continue
        if src.id in branches:
            continue
        if src.id not in ids:
            continue
        sid = ids[src.id]
        if dst.id in branches:
            b = branches[dst.id]
            for k, be in enumerate(out_of_branch.get(dst.id, [])):
                if be.to_node.id in branches:
                    raise hw.HostWorkflowError([f"{b.name}: a branch leads to another branch"])
                by_source.setdefault(sid, []).append(_edge(be, sid, ids, b, k))
        else:
            by_source.setdefault(sid, []).append(_edge(e, sid, ids, None, 0))
    if not start:
        raise hw.HostWorkflowError(["the flow's start leads nowhere the host can run"])
    edges: list[dict] = []
    for sid, found in by_source.items():
        found.sort(key=lambda kv: kv[0])
        edges += [e for _, e in found]
    return edges, start


# Returns: (its order, the host edge) of one control edge out of sid (through branching b).
def _edge(e: ControlFlowEdge, sid: str, ids: dict, b, k: int) -> tuple[int, dict]:
    h = (e.metadata or {}).get("haskap") or {}
    to = ids.get(e.to_node.id)
    if to is None:
        raise hw.HostWorkflowError([(f"{e.name}: leads to {e.to_node.name}, which the host "
                                     "cannot run")])
    if "when" in h:
        out = {"from": sid, "to": to, "when": list(h.get("when") or [])}
        if isinstance(h.get("max"), int):
            out["max"] = h["max"]
        return int(h.get("index", k)), out
    if b is None:
        return k, {"from": sid, "to": to}
    when = sorted(o for o, br in b.mapping.items() if br == e.from_branch)
    bad = [w for w in when if w not in hw.OUTCOMES]
    if bad:
        raise hw.HostWorkflowError([(f"{b.name}: {bad} are not outcomes the host gives "
                                     f"({', '.join(hw.OUTCOMES)})")])
    # The default branch is tried last.
    return (10_000 if not when else k), {"from": sid, "to": to, "when": when}
