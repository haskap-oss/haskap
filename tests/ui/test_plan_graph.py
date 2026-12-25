# tests/ui/test_plan_graph.py
# Purpose: Checks the graph a Haskap plan's workflow is drawn as (harness.ui.plan_graph), offline:
#   one card each step, with what its panel says (its entry's credit and own steps, where it goes
#   back to and how many times at most), standing in the order they run; steps at the same time and a
#   leader's team as parts, each with its own steps; how long each should take; and in a run its
#   states, and what was sent back with the steps that are to be done again.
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


# Returns: the ids of flow ``flow``'s cards, in the order they stand, each once.
def _cards(flow: list[dict]) -> list[str]:
    out = []
    for item in flow:
        inner = [i for p in item.get("parts") or [] for i in _cards(p["flow"])]
        out += inner + [item["fork"]] if "fork" in item else [item.get("lead") or item["card"], *inner]
    return out


def test_each_step_is_one_card_in_the_order_they_run():
    g = plan_graph.of_workflow(OWN)
    order = ["wf:uses", "wf:build", "wf:scan", "wf:review", "wf:check", "wf:approve", "wf:out"]
    assert [n["id"] for n in g["nodes"]] == order and g["flow"] == [{"card": i} for i in order]
    cards = {n["id"]: n for n in g["nodes"]}
    build, scan = cards["wf:build"], cards["wf:scan"]
    assert build["label"] == "Superpowers" and build["who"] == "" and build["assignment"] == "build it"
    # What its card does not say is in its panel: its credit, its own steps, where it goes back to.
    assert scan["credit"].endswith("MIT · checks") and build["credit"].endswith("run unmodified")
    assert len(build["own"]) > 1 and all(o["label"] and o["state"] == "planned" for o in build["own"])
    assert scan["goes_back"] == [{"to": "wf:build", "words": "If it fails, at most 2 times"}]
    assert [n["id"] for n in g["nodes"] if n.get("goes_back")] == ["wf:scan"]
    assert cards["wf:review"]["kind"] == "agent" and cards["wf:check"]["kind"] == "check"
    assert cards["wf:approve"]["kind"] == "human" and cards["wf:out"]["label"] == "Deliverables"
    assert g["run"]["preview"] and g["run_id"].startswith("plan-") and g["sent_back"] == []
    assert plan_graph.of_workflow(OWN)["version"] == g["version"], "the same workflow, the same graph"


def test_a_plans_own_workflow_draws_and_a_live_run_colours_its_steps():
    wf = planner.plan_to_workflow({"title": "T", "goal": "G", "kill_criteria": ["k"]},
                                  [{"n": 1, "entry": "superpowers", "entry_point": "plan-and-build",
                                    "does": "build", "title": "The login page", "minutes": 20},
                                   {"n": 2, "entry": "gitleaks", "entry_point": "scan", "does": "scan",
                                    "uses": [1]}])
    cards = {n["id"]: n for n in plan_graph.of_workflow(wf)["nodes"]}
    first = cards["wf:s1-superpowers"]
    assert (first["label"], first["who"], first["seconds"]) == ("The login page", "Superpowers", 1200)
    assert cards["wf:approve"]["goes_back"] == [
        {"to": "wf:s1-superpowers", "words": "If you ask for changes, at most 3 times"}]
    live = plan_graph.of_workflow(wf, {"s1-superpowers": "working"})
    assert [n["state"] for n in live["nodes"] if n["id"] == "wf:s1-superpowers"] == ["working"]
    assert not live["run"].get("preview") and live["run"]["running"]


# Steps at the same time stand side by side as parts, each with its own steps; work an agent leads is
# inside its card; and either can be inside the other. Every card stands in one place.
def test_parts_hold_what_runs_at_the_same_time_and_what_a_step_leads():
    from tests.ui import test_routes_ui as routes
    from tests.ui import test_teams_ui as teams

    def parts(item):
        return [(p["label"], p["state"], _cards(p["flow"])) for p in item["parts"]]

    g = plan_graph.of_workflow(routes.wf())
    fork = next(i for i in g["flow"] if "fork" in i)
    assert fork["fork"] == "wf:routes-2" and fork["join"] is False
    assert parts(fork) == [("Sign-in API", "planned", ["wf:s2-superpowers", "wf:s3-gitleaks"]),
                           ("Sign-in page", "planned", ["wf:s4-superpowers"]),
                           ("Docs", "planned", ["wf:s5-superpowers"])]
    assert plan_graph.of_workflow(routes.wf(), {"routes-2": "working"})["flow"][2]["join"] is True
    team = plan_graph.of_workflow(teams.wf())
    lead = next(i for i in team["flow"] if "lead" in i)
    assert next(n for n in team["nodes"] if n["id"] == lead["lead"])["who"] == "Claude Code leads a team of 2"
    assert parts(lead) == [("Checkout", "planned", ["wf:s3-superpowers", "wf:s4-gitleaks"]),
                           ("Search", "planned", ["wf:s5-superpowers"])]
    deep = plan_graph.of_workflow(routes.nested())
    page = next(p for i in deep["flow"] for p in i.get("parts", ()) if p["label"] == "Sign-in page")
    assert [(p["label"], _cards(p["flow"])) for p in page["flow"][1]["parts"]] == [
        ("Form", ["wf:form"]), ("Styles", ["wf:styles"])]
    for drawn in (g, team, deep):
        ids = _cards(drawn["flow"])
        assert sorted(ids) == sorted(n["id"] for n in drawn["nodes"]) and len(ids) == len(set(ids))


# A route all on another machine names it on the route; a step there by itself names it on its card.
def test_another_machine_is_named_once(monkeypatch):
    from harness.machines import registry
    from tests.ui import test_routes_ui as routes

    monkeypatch.setattr(registry, "get", lambda m: {"label": "Lab box"})
    plan = [{**s, "machine": "lab"} if s["n"] in (1, 5) else s for s in routes.PLAN]
    g = plan_graph.of_workflow(routes.wf(plan), modifiers=planner.modifiers_of({"plan": plan}))
    assert [n["id"] for n in g["nodes"] if n.get("machine") == "Lab box"] == ["wf:s1-superpowers"]
    fork = next(i for i in g["flow"] if "fork" in i)
    assert [p["machine"] for p in fork["parts"]] == ["", "", "Lab box"]


# Sent back, the steps from there on are to be done again, until each begins; past its most times nothing
# is sent back; and inside a route only that route's steps are.
def test_what_was_sent_back_and_what_is_to_be_done_again():
    from tests.ui import test_routes_ui as routes

    def step(node, outcome):
        return {"event": "host_step", "node": node, "outcome": outcome}

    def began(node):
        return {"event": "adapter_started", "state": node}

    once = [step("build", "completed"), step("scan", "failed")]
    back = {"from": "scan", "to": "build"}
    assert plan_graph.sent_back(OWN, once) == ([back], {"build", "scan"})
    assert plan_graph.sent_back(OWN, [*once, began("build")]) == ([back], {"scan"})
    assert plan_graph.sent_back(OWN, once * 3)[0] == [back, back]
    assert plan_graph.sent_back(OWN, [step("scan", "passed")]) == ([], set())
    wf = routes.wf()
    assert plan_graph.sent_back(wf, [step("approve", "revise")])[1] >= {
        "s1-superpowers", "s4-superpowers", "routes-2", "approve"}
    wf["edges"].append({"from": "s3-gitleaks", "to": "s2-superpowers", "when": ["failed"], "max": 2})
    assert plan_graph.sent_back(wf, [step("s3-gitleaks", "failed")]) == (
        [{"from": "s3-gitleaks", "to": "s2-superpowers"}], {"s2-superpowers", "s3-gitleaks"})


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
