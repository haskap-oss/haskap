# tests/host/test_host_convert.py
# Purpose: Checks the host workflow format's checks and conversions (harness.host.workflow):
#   graph problems are refused with why; a custom workflow of agent and person steps
#   (harness.workflow.custom_workflows) converts with its semantics kept (a failed step ends
#   blocked, a review's revisions are a bounded edge back to its work, a repeat is a bounded
#   self-loop, a step's `when` is the condition it is entered on, a change ends with
#   Haskap's check and the person's approval); and Open Agent Spec export and import
#   (harness.host.agentspec) round-trip a host workflow and read a spec made elsewhere.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.host import agentspec
from harness.host import workflow as hw


def _edges(data: dict, src: str) -> list[tuple]:
    return [(e["to"], tuple(e.get("when") or ()), e.get("max"))
            for e in data["edges"] if e["from"] == src]


@pytest.mark.parametrize("change, why", [
    (lambda d: d["edges"].append({"from": "a", "to": "nowhere"}), "'nowhere' is not a node"),
    (lambda d: d["edges"][0].update(when=["happy"]), "are not outcomes"),
    (lambda d: d["nodes"].append({"id": "lost", "type": "end"}), "reaches"),
    (lambda d: d.update(start="zzz"), "the start"),
    (lambda d: d["nodes"].append({"id": "steps", "type": "end"}), "not allowed"),
    (lambda d: d["edges"].insert(0, {"from": "a", "to": "end"}), "never are"),
    (lambda d: d.update(max_steps=10_000), "max_steps"),
    (lambda d: d["nodes"][0].update(model="gpt"), "route/model"),
    (lambda d: d["nodes"][0].update(verdict_file="../x"), "plain file name"),
])
def test_graph_problems_are_refused_with_why(change, why):
    data = {"format": hw.FORMAT, "name": "w", "start": "a",
            "nodes": [{"id": "a", "type": "agent", "task": "t"}],
            "edges": [{"from": "a", "to": "end", "when": ["completed"]},
                      {"from": "a", "to": "end"}]}
    hw.parse(data)
    change(data)
    with pytest.raises(hw.HostWorkflowError, match=why):
        hw.parse(data)


CUSTOM = {"name": "Plan, build, review", "description": "d", "stages": [
    {"type": "agent", "id": "plan", "agent": "builder", "assignment": "Plan the change.",
     "outputs": [{"kind": "document"}]},
    {"type": "agent", "id": "build", "agent": "builder", "assignment": "Make the change."},
    {"type": "agent", "id": "review", "agent": "builder", "do": "review", "of": "build",
     "revisions": 2},
    {"type": "agent", "id": "docs", "agent": "builder", "assignment": "Document it.",
     "when": "review_accepted"},
    {"type": "human", "id": "ok", "of": "build", "revisions": 1},
]}


def test_a_custom_workflow_converts_with_its_semantics():
    data, notes = hw.from_custom(CUSTOM, host_agent="codex")
    wf = hw.parse(data)
    kinds = {n.id: n.type for n in wf.nodes}
    assert kinds["plan"] == kinds["build"] == kinds["review"] == "agent"
    assert kinds["ok"] == "person" and kinds["final-check"] == "check"
    assert wf.node("build").agent == "codex" and wf.node("build").workspace == "shared"
    assert wf.node("review").verdict_file == hw.VERDICT_FILE
    # A failed step ends blocked; work goes on to the next step.
    assert _edges(data, "build") == [("end-blocked", ("failed", "stopped"), None),
                                     ("review", (), None)]
    # A review: back to its work at most its revisions; on to `docs` (entered when the review
    # accepts) and otherwise ended.
    assert _edges(data, "review") == [
        ("end-blocked", ("failed", "stopped"), None), ("build", ("revise",), 2),
        ("docs", ("accept",), None), ("ok", ("accept",), None),
        ("end-unmet", ("revise",), None), ("end-unverified", (), None)]
    # A change ends with Haskap's check of it and the person's approval.
    assert _edges(data, "final-check")[0] == ("approve", ("passed",), None)
    assert ("end", ("accept",), None) in _edges(data, "approve")
    assert not notes


def test_a_repeat_is_a_bounded_loop_and_whole_workflows_are_refused():
    steps = [{"id": "try", "mode": "write", "assignment": "Try.",
              "repeat": {"until": "step_done", "max": 3}}]
    data, _ = hw.from_steps(steps, name="r")
    back = [e for e in data["edges"] if e["from"] == "try" and e["to"] == "try"]
    assert back and back[0]["max"] == 3 and "completed" not in back[0]["when"]
    with pytest.raises(hw.HostWorkflowError, match="loop engine"):
        hw.from_custom({"name": "x", "stages": [{"type": "workflow", "workflow": "coding"}]})


def _sample() -> dict:
    return {"format": hw.FORMAT, "name": "Research then code", "description": "two steps",
            "start": "research", "max_steps": 12,
            "nodes": [{"id": "research", "type": "entry", "entry": "gpt-researcher",
                       "entry_point": "report", "task": "Research it.",
                       "model": "openrouter/x-model"},
                      {"id": "code", "type": "agent", "agent": "claude-code",
                       "task": "Code it.", "inputs": ["research"]},
                      {"id": "check", "type": "check", "of": ["code"], "kinds": ["files"]},
                      {"id": "ok", "type": "person", "question": "Ship?", "of": ["code"]},
                      {"id": "stuck", "type": "end", "outcome": "external_blocker"}],
            "edges": [{"from": "research", "to": "code"},
                      {"from": "code", "to": "check", "when": ["completed"]},
                      {"from": "code", "to": "stuck"},
                      {"from": "check", "to": "ok", "when": ["passed"]},
                      {"from": "check", "to": "code", "when": ["failed"], "max": 2},
                      {"from": "check", "to": "stuck"},
                      {"from": "ok", "to": "end", "when": ["accept"]},
                      {"from": "ok", "to": "stuck"}]}


@pytest.mark.parametrize("fmt", ["yaml", "json"])
def test_an_agent_spec_export_imports_back_the_same(fmt):
    wf = hw.parse(_sample())
    text = agentspec.export(wf, fmt)
    assert "component_type: Flow" in text or '"component_type": "Flow"' in text
    back, _notes = agentspec.import_text(text)
    assert hw.parse(back).dump() == wf.dump()
    assert agentspec.export(hw.parse(back), fmt) == text, "the export is deterministic"


def test_a_flow_made_elsewhere_imports_by_its_structure():
    from pyagentspec.agent import Agent
    from pyagentspec.flows.edges import ControlFlowEdge
    from pyagentspec.flows.flow import Flow
    from pyagentspec.flows.nodes import (
        AgentNode,
        BranchingNode,
        EndNode,
        InputMessageNode,
        LlmNode,
        StartNode,
    )
    from pyagentspec.llms import OpenAiCompatibleConfig
    from pyagentspec.property import StringProperty
    from pyagentspec.serialization import AgentSpecSerializer
    from pyagentspec.tools import ClientTool

    llm = OpenAiCompatibleConfig(name="m", model_id="gpt-x", url="http://example.invalid")
    start = StartNode(name="start")
    write = AgentNode(name="Writer", agent=Agent(name="w", llm_config=llm,
                                                 system_prompt="Write the code.",
                                                 tools=[ClientTool(name="ls")]))
    summary = LlmNode(name="Summarise", llm_config=llm, prompt_template="Summarise it.")
    ask = InputMessageNode(name="Approve", message="Is this right?")
    route = BranchingNode(name="route", mapping={"accept": "yes", "revise": "again"},
                          inputs=[StringProperty(title="outcome")])
    done = EndNode(name="Done")
    flow = Flow(name="Elsewhere", start_node=start,
                nodes=[start, write, summary, ask, route, done],
                control_flow_connections=[
                    ControlFlowEdge(name="a", from_node=start, to_node=write),
                    ControlFlowEdge(name="b", from_node=write, to_node=summary),
                    ControlFlowEdge(name="c", from_node=summary, to_node=ask),
                    ControlFlowEdge(name="d", from_node=ask, to_node=route),
                    ControlFlowEdge(name="e", from_node=route, from_branch="yes", to_node=done),
                    ControlFlowEdge(name="f", from_node=route, from_branch="again",
                                    to_node=write),
                    ControlFlowEdge(name="g", from_node=route, from_branch="default",
                                    to_node=done)])
    text = AgentSpecSerializer().to_yaml(flow)
    data, notes = agentspec.import_text(text)
    wf = hw.parse(data)
    assert wf.node("writer").type == "agent" and wf.node("writer").task == "Write the code."
    assert wf.node("summarise").workspace == "own"
    assert wf.node("approve").type == "person" and wf.node("done").type == "end"
    assert any("tools" in n for n in notes) and any("gpt-x" in n for n in notes)
    # The spec's loop back from the person to the writer has no bound: the import gives it
    # one, and says so.
    back = [e for e in wf.edges if e.from_ == "approve" and e.to == "writer"]
    assert back and back[0].max == agentspec.IMPORT_LOOP_MAX
    assert any("bounded" in n for n in notes)


def test_an_api_node_is_refused():
    from pyagentspec.flows.edges import ControlFlowEdge
    from pyagentspec.flows.flow import Flow
    from pyagentspec.flows.nodes import ApiNode, EndNode, StartNode
    from pyagentspec.serialization import AgentSpecSerializer

    start, end = StartNode(name="start"), EndNode(name="end2")
    api = ApiNode(name="call", url="http://example.invalid", http_method="GET")
    flow = Flow(name="f", start_node=start, nodes=[start, api, end],
                control_flow_connections=[ControlFlowEdge(name="a", from_node=start,
                                                          to_node=api),
                                          ControlFlowEdge(name="b", from_node=api,
                                                          to_node=end)])
    with pytest.raises(hw.HostWorkflowError, match="ApiNode"):
        agentspec.import_text(AgentSpecSerializer().to_yaml(flow))


def test_a_single_agent_imports_as_one_host_agent_turn():
    from pyagentspec.agent import Agent
    from pyagentspec.llms import LlmConfig
    from pyagentspec.serialization import AgentSpecSerializer

    a = Agent(name="Helper", llm_config=LlmConfig(name="m", model_id="any"),
              system_prompt="Tidy the README.")
    data, _ = agentspec.import_text(AgentSpecSerializer().to_json(a), host_agent="codex")
    wf = hw.parse(data)
    assert [n.id for n in wf.nodes] == ["helper"] and wf.node("helper").agent == "codex"
    assert wf.node("helper").task == "Tidy the README."


def test_a_runs_saved_definition_converts_from_its_agent_steps():
    steps = [{"id": "look", "mode": "read", "assignment": "Look around."},
             {"id": "fix", "mode": "write", "entry": "mini-swe-agent", "entry_point": "solve",
              "assignment": "Fix it.", "inputs": [{"kind": "document", "from": "look"}]}]
    data, _ = hw.from_definition({"parameters": {"steps": steps}})
    wf = hw.parse(data)
    assert wf.node("look").workspace == "own"
    assert wf.node("fix").type == "entry" and wf.node("fix").inputs == ["look"]
    assert wf.node("final-check").of == ["fix"]
    with pytest.raises(hw.HostWorkflowError, match="no agent steps"):
        hw.from_definition({"parameters": {}})
