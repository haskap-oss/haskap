# harness/extract/agentspec.py
# Purpose: Writing, loading and checking the Open Agent Spec documents an extraction
#   produces. A document is plain JSON in Agent Spec's serialised form (agentspec_version
#   25.4.1): a root component (a Flow, for an agent whose loop is extracted exactly) whose
#   nodes, edges, tools, LLM config and the Agent itself are listed once in
#   "$referenced_components" and referred to as {"$component_ref": id}. What Agent Spec has
#   no field for (exact branch rules, the loop's state, prompt templates beyond the system
#   prompt, provenance) is kept under each component's metadata["haskap"].
# Used by: adapters/<id>_adapter/extraction/build_spec.py (builds one),
#   harness.extract.executor (runs one), harness.extract.fidelity, scripts/extract_entry.py,
#   tests/extract. The host (harness/host) reads the same documents; the shape is below.
#
# The shape, as a host consumes it:
#   root: {"component_type": "Flow", "id", "name", "description", "inputs", "outputs",
#          "start_node": ref, "nodes": [ref...], "control_flow_connections": [edge...],
#          "data_flow_connections": [], "$referenced_components": {id: component},
#          "agentspec_version": "25.4.1", "metadata": {"haskap": {...}}}
#   inputs/outputs: JSON Schema objects with a "title" (the name), as Agent Spec has them.
#   nodes: StartNode, LlmNode, ToolNode, BranchingNode, EndNode. Each node's
#          metadata.haskap.op names what it does (init_messages, guard, llm_turn,
#          parse_tool_calls, count_format_error, run_tool_calls, check_submitted, exit) with
#          its parameters (metadata.haskap.on_error: the node a failed call goes to, as
#          Agent Spec has no error edges); a BranchingNode's "mapping" lists its branches, and
#          metadata.haskap.rules (ordered {"branch", "when"}) says exactly when each is taken,
#          in harness.extract.expr's condition language over metadata.haskap.state.
#   edges: ControlFlowEdge {"from_node": ref, "from_branch": name or null (next), "to_node":
#          ref, "metadata": {"haskap": {"loop": true}} on an edge that goes back}.
#   root metadata.haskap: schema "haskap.extraction/1", provenance (repo, commit, tag, SPDX
#          licence, notice, modified, modifications), settings (each with type, default, and
#          who sets it), state (loop variables and their initial values), templates (name to
#          Jinja text), template_variables, branch_points (every decision in the code, its
#          arms, which are reachable from the entry point, and how each is observed),
#          completeness (the methods used and the fidelity result), and, for an agent that is
#          not the same on Windows (Codex CLI: PowerShell for bash, the tools described for it),
#          windows: every difference there, as ``differences`` finds them and ``for_system``
#          puts them in.

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

from harness.extract import expr

AGENTSPEC_VERSION = "25.4.1"
SCHEMA = "haskap.extraction/1"
NODE_TYPES = frozenset({"StartNode", "EndNode", "LlmNode", "ToolNode", "BranchingNode",
                        "AgentNode", "FlowNode", "MapNode", "InputMessageNode",
                        "OutputMessageNode", "ApiNode"})
PROVENANCE_FIELDS = ("repo", "commit", "licence", "notice", "modified")


# Returns: A reference to the component with id ``cid``.
def ref(cid: str) -> dict:
    return {"$component_ref": cid}


# Returns: An Agent Spec property (a JSON Schema with a title).
def prop(title: str, type_: str, description: str = "", **extra) -> dict:
    out = {"title": title, "type": type_}
    if description:
        out["description"] = description
    out.update(extra)
    return out


# Returns: A component of ``component_type`` with the common fields; ``haskap`` goes under
#   metadata.haskap.
def component(component_type: str, cid: str, name: str = "", description: str = "",
              haskap: dict | None = None, **fields) -> dict:
    out = {"component_type": component_type, "id": cid, "name": name or cid,
           "description": description or None, "metadata": {}}
    if haskap is not None:
        out["metadata"]["haskap"] = haskap
    out.update(fields)
    return out


# Returns: A node of ``component_type`` (inputs and outputs default to none).
def node(component_type: str, cid: str, *, name: str = "", description: str = "",
         inputs: list | None = None, outputs: list | None = None, haskap: dict | None = None,
         **fields) -> dict:
    if component_type not in NODE_TYPES:
        raise ValueError(f"{component_type} is not an Agent Spec node")
    return component(component_type, cid, name, description, haskap,
                     inputs=inputs or [], outputs=outputs or [], **fields)


# Returns: A ControlFlowEdge from ``src`` (on ``branch``; None is the node's next) to ``dst``.
def edge(src: str, dst: str, branch: str | None = None, *, loop: bool = False) -> dict:
    cid = f"{src}--{branch or 'next'}->{dst}"
    return component("ControlFlowEdge", cid, haskap={"loop": True} if loop else None,
                     from_node=ref(src), from_branch=branch, to_node=ref(dst))


# Returns: The whole document: ``root`` with every component in ``components`` listed once
#   under "$referenced_components" and the Agent Spec version.
def document(root: dict, components: list[dict]) -> dict:
    referenced: dict[str, dict] = {}
    for c in components:
        if c["id"] in referenced:
            raise ValueError(f"two components have the id {c['id']!r}")
        referenced[c["id"]] = c
    return {**root, "$referenced_components": referenced, "agentspec_version": AGENTSPEC_VERSION}


# Returns: ``value`` with a reference replaced by the component it names (one level).
def resolve(doc: dict, value):
    if isinstance(value, dict) and "$component_ref" in value:
        return doc["$referenced_components"][value["$component_ref"]]
    return value


# Returns: What makes ``other`` of ``doc`` (two values of plain JSON): [{"at": [key or index,
#   ...], "value": what is there in ``other``}, ...], without "value" for a key ``other`` has
#   not; a list of another length is one difference.
def differences(doc, other, at: tuple = ()) -> list[dict]:
    if isinstance(doc, dict) and isinstance(other, dict):
        return [d for k in sorted({*doc, *other})
                for d in ([{"at": [*at, k]}] if k not in other
                          else [{"at": [*at, k], "value": other[k]}] if k not in doc
                          else differences(doc[k], other[k], (*at, k)))]
    if isinstance(doc, list) and isinstance(other, list) and len(doc) == len(other):
        return [d for i, (a, b) in enumerate(zip(doc, other, strict=True))
                for d in differences(a, b, (*at, i))]
    return [] if type(doc) is type(other) and doc == other \
        else [{"at": list(at), "value": other}]


# Returns: ``doc`` as it is on this computer's system (or on ``platform``, a sys.platform): on
#   Windows with its metadata.haskap.windows put in, else as it is.
def for_system(doc: dict, platform: str = sys.platform) -> dict:
    changes = (doc.get("metadata", {}).get("haskap") or {}).get("windows")
    if platform != "win32" or not changes:
        return doc
    out = json.loads(json.dumps(doc))
    for change in changes:
        *way, last = change["at"]
        into = out
        for step in way:
            into = into[step]
        if "value" in change:
            into[last] = json.loads(json.dumps(change["value"]))
        else:
            del into[last]
    return out


# Returns: The branches a node can leave by: a BranchingNode's mapped branches and
#   "default"; an EndNode none; any other node [None] (its next).
def branches_of(n: dict) -> list[str | None]:
    if n["component_type"] == "BranchingNode":
        return sorted(set(n.get("mapping", {}).values())) + ["default"]
    if n["component_type"] == "EndNode":
        return []
    return [None]


# Returns: Every problem with ``doc`` as an extraction document (one line each), or [].
#   Checked: references resolve; ids are unique; the start node and every edge's ends are
#   nodes of the flow; every branch of every node has exactly one edge and no edge leaves by
#   a branch the node lacks; every node is reachable from the start; every rule parses and
#   reads only declared state and settings; every branch point names an existing node and
#   has arms; provenance is complete.
def validate(doc: dict) -> list[str]:
    problems: list[str] = []
    comps = doc.get("$referenced_components") or {}
    if doc.get("agentspec_version") != AGENTSPEC_VERSION:
        problems.append(f"agentspec_version is not {AGENTSPEC_VERSION}")

    def walk(v, where):
        if isinstance(v, dict):
            if "$component_ref" in v and v["$component_ref"] not in comps:
                problems.append(f"{where}: unresolved reference {v['$component_ref']!r}")
            for k, x in v.items():
                if k != "$referenced_components":
                    walk(x, f"{where}.{k}")
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{where}[{i}]")

    walk(doc, doc.get("id", "root"))
    for cid, c in comps.items():
        walk(c, cid)
        if c.get("id") != cid:
            problems.append(f"{cid}: listed under another id ({c.get('id')!r})")
    if doc.get("component_type") != "Flow":
        return problems
    nodes = {r.get("$component_ref") for r in doc.get("nodes", [])}
    start = (doc.get("start_node") or {}).get("$component_ref")
    if start not in nodes:
        problems.append("the start node is not one of the flow's nodes")
    out_edges: dict[tuple[str, str | None], int] = {}
    succ: dict[str, set[str]] = {}
    for e in doc.get("control_flow_connections", []):
        src = e["from_node"]["$component_ref"]
        dst = e["to_node"]["$component_ref"]
        for end in (src, dst):
            if end not in nodes:
                problems.append(f"{e['id']}: {end} is not a node of the flow")
        if src in comps and e.get("from_branch") not in branches_of(comps[src]):
            problems.append(f"{e['id']}: {src} has no branch {e.get('from_branch')!r}")
        out_edges[(src, e.get("from_branch"))] = out_edges.get((src, e.get("from_branch")), 0) + 1
        succ.setdefault(src, set()).add(dst)
    for nid in sorted(n for n in nodes if n in comps):
        # A node whose call can fail names where its error goes (Agent Spec has no error
        # edges): metadata.haskap.on_error.
        on_error = ((comps[nid].get("metadata") or {}).get("haskap") or {}).get("on_error")
        if on_error:
            if on_error not in nodes:
                problems.append(f"{nid}: on_error names {on_error!r}, not a node of the flow")
            succ.setdefault(nid, set()).add(on_error)
        for b in branches_of(comps[nid]):
            count = out_edges.get((nid, b), 0)
            if count != 1:
                problems.append(f"{nid}: branch {b or 'next'} has {count} edges (one needed)")
    seen, todo = set(), [start]
    while todo:
        n = todo.pop()
        if n in seen or n is None:
            continue
        seen.add(n)
        todo += sorted(succ.get(n, ()))
    problems += [f"{n}: not reachable from the start" for n in sorted(nodes - seen)]
    meta = (doc.get("metadata") or {}).get("haskap") or {}
    known = set(meta.get("state", {})) | set(meta.get("settings", {}))
    for nid in sorted(n for n in nodes if n in comps):
        for rule in ((comps[nid].get("metadata") or {}).get("haskap") or {}).get("rules", []):
            try:
                unknown = expr.names(rule["when"]) - known
            except expr.ExprError as exc:
                problems.append(f"{nid}: {exc}")
                continue
            if unknown:
                problems.append(f"{nid}: rule {rule['when']!r} reads undeclared {sorted(unknown)}")
    for bp in meta.get("branch_points", []):
        if bp.get("node") and bp["node"] not in nodes:
            problems.append(f"branch point {bp['id']}: no node {bp['node']!r}")
        if not bp.get("arms"):
            problems.append(f"branch point {bp['id']}: no arms")
        for a in bp.get("arms", []):
            if not a.get("reachable", True) and not a.get("why"):
                problems.append(f"branch point {bp['id']}: arm {a['id']} unreachable without why")
    prov = meta.get("provenance") or {}
    missing = [f for f in PROVENANCE_FIELDS if prov.get(f) in (None, "")]
    if missing:
        problems.append(f"provenance lacks {', '.join(missing)}")
    return problems


# Writes ``doc`` to ``path`` as JSON (stable: two-space indent, a final newline).
def dump(doc: dict, path: Path) -> None:
    Path(path).write_text(dumps(doc), encoding="utf-8")


# Returns: ``doc`` as the exact text dump writes.
def dumps(doc: dict) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


# Returns: The document in ``path`` (JSON, or YAML for a .yaml/.yml file).
def load(path: Path) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    if Path(path).suffix in (".yaml", ".yml"):
        return yaml.safe_load(text)
    return json.loads(text)


# Returns: The components of the flow ``doc`` by id, and its edges as
#   {(from node, branch or None): to node}.
def graph(doc: dict) -> tuple[dict[str, dict], dict[tuple[str, str | None], str]]:
    comps = doc["$referenced_components"]
    edges = {(e["from_node"]["$component_ref"], e.get("from_branch")):
             e["to_node"]["$component_ref"] for e in doc["control_flow_connections"]}
    return comps, edges
