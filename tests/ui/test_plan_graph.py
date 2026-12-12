# tests/ui/test_plan_graph.py
# Purpose: Checks the graph a Haskap plan's workflow is drawn as (harness.ui.plan_graph), offline:
#   each entry step one group of that entry's own steps (its manifest graph, ids prefixed with the
#   workflow node), a host agent's turn, Haskap's checks and your decision one card each, the
#   moves joining the entries' first and last steps, a move back a revision with how many times
#   at most, the end the Deliverables, and a live run's states on the steps.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.haskap_agents import planner
from harness.ui import plan_graph

OWN = {"format": "haskap-host/1", "name": "Build and scan until clean", "start": "build",
       "nodes": [{"type": "entry", "id": "build", "entry": "superpowers",
                  "entry_point": "plan-and-build", "task": "build it"},
                 {"type": "entry", "id": "scan", "entry": "gitleaks", "entry_point": "scan",
                  "inputs": ["build"], "check": {"of": ["build"], "fail_at": "error"}},
                 {"type": "agent", "id": "review", "agent": "codex", "task": "review"},
                 {"type": "check", "id": "check", "of": ["build"]},
                 {"type": "person", "id": "approve", "question": "Ship it?", "of": ["build"]}],
       "edges": [{"from": "build", "to": "scan", "when": ["completed"]},
                 {"from": "scan", "to": "review", "when": ["passed"]},
                 {"from": "scan", "to": "build", "when": ["failed"], "max": 2},
                 {"from": "review", "to": "check"},
                 {"from": "check", "to": "approve", "when": ["passed"]},
                 {"from": "approve", "to": "end", "when": ["accept"]}]}


def test_each_entry_is_a_group_of_its_own_steps_joined_by_the_workflows_moves():
    g = plan_graph.of_workflow(OWN)
    assert [gr["id"] for gr in g["groups"]] == ["grp:build", "grp:scan"]
    build, scan = g["groups"]
    assert build["kind"] == scan["kind"] == "entry" and build["label"] == "Superpowers"
    assert scan["rowLabel"] == "Checks with an entry" and scan["summary"].endswith("MIT · checks")
    ids = {n["id"] for n in g["nodes"]}
    assert set(build["nodes"]) <= ids and all(x.startswith("build/") for x in build["nodes"])
    assert set(build["rows"]) <= {r["id"] for r in g["rows"]}
    cards = {n["id"]: n for n in g["nodes"] if n["id"].startswith("wf:")}
    assert cards["wf:review"]["kind"] == "agent" and cards["wf:review"]["line"] == "A turn of codex"
    assert cards["wf:check"]["kind"] == "check" and cards["wf:approve"]["kind"] == "human"
    assert cards["wf:out"]["label"] == "Deliverables"
    moves = {(e["from"], e["to"]): e for e in g["edges"]}
    assert any(a == "wf:uses" and b.startswith("build/") for a, b in moves)
    back = [e for e in g["edges"] if e["kind"] == "revision" and e["from"].startswith("scan/")]
    assert back and back[0]["to"].startswith("build/") and back[0]["label"] == "If it fails, at most 2 times"
    assert ("wf:approve", "wf:out") in moves and moves[("wf:approve", "wf:out")]["label"] == "If you accept"
    assert all(e["from"] in ids and e["to"] in ids for e in g["edges"])
    assert g["run"]["preview"] and g["run_id"].startswith("plan-")
    assert plan_graph.of_workflow(OWN)["version"] == g["version"], "the same workflow, the same graph"


def test_a_plans_own_workflow_draws_and_a_live_run_colours_its_steps():
    wf = planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": ["k"]},
                                  [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build",
                                    "does": "build"},
                                   {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "scan",
                                    "uses": [1]}])
    g = plan_graph.of_workflow(wf)
    assert [gr["id"] for gr in g["groups"]] == ["grp:s1-superpowers", "grp:s2-gitleaks"]
    revise = [e for e in g["edges"] if e["kind"] == "revision" and e["from"] == "wf:approve"]
    assert revise and revise[0]["label"] == "If you ask for changes, at most 3 times"
    live = plan_graph.of_workflow(wf, {"s1-superpowers": "working"})
    states = [n["state"] for n in live["nodes"] if n["id"].startswith("s1-superpowers/")]
    assert "working" in states and live["groups"][0]["state"] == "working"
    assert not live["run"].get("preview") and live["run"]["running"]


# A planned task's decision card asks the question alone; its reasons to stop are a list of their
# own (the side panel's Stop if), never one run-on line in the card. A workflow's own question is
# shown as it is, with no list.
def test_the_decision_card_asks_the_question_and_lists_its_reasons_to_stop():
    kill = ["The project folder is not a Next.js project",
            "The site cannot build or its tests cannot pass", "It needs real brand logos"]
    wf = planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": kill},
                                  [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build",
                                    "does": "build"}])
    card = next(n for n in plan_graph.of_workflow(wf)["nodes"] if n["id"] == "wf:approve")
    assert card["line"] == "Is this what you asked for?" and card["stops"] == kill
    own = {**wf, "nodes": [{**n, "question": "Ship it?"} if n["id"] == "approve" else n
                           for n in wf["nodes"]]}
    card = next(n for n in plan_graph.of_workflow(own)["nodes"] if n["id"] == "wf:approve")
    assert card["line"] == "Ship it?" and "stops" not in card
