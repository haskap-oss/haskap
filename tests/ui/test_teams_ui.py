# tests/ui/test_teams_ui.py
# Purpose: Checks an agent that leads other steps as its team, from the plan to the run's page: a plan
#   whose steps name who leads them becomes a workflow whose agent starts them itself, a saved one is
#   the same plan again, and one that cannot is refused with why; the graph draws the leader, a band
#   for each member and where their work is brought in; a run says in words what happened to each
#   member; and, in a real Chrome, the plan card and the run's page show who leads whom, at desktop
#   and phone width, light and dark, and right to left.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_graph_overlaps_ui.py (wf).
#   HASKAP_TEST_SHOTS names a directory for screenshots.
#
# The run is a folder written as the host leaves it, driven by a stand-in process; nothing reaches a
# provider.

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from harness.haskap_agents import catalog_view, planner, workflow_recipes
from harness.host import workflow as hw
from harness.runtime import confine
from harness.ui import host_runs, plan_graph
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_routes_ui import _add, _looks

BUILD = {"entry": "superpowers", "entry_point": "plan-and-build"}
LEAD = {"entry": "claude-code", "entry_point": "change"}
# One step, then an agent that leads two members (the first of two steps), then one after it.
PLAN = [{"n": 1, **BUILD, "does": "settle the interface", "title": "Shape of the shop", "minutes": 10},
        {"n": 2, **LEAD, "does": "make the shop whole", "title": "The shop", "uses": [1], "minutes": 60},
        {"n": 3, **BUILD, "does": "the checkout", "title": "Checkout", "route": "Checkout", "led_by": 2,
         "uses": [1], "minutes": 20},
        {"n": 4, "entry": "gitleaks", "entry_point": "scan", "does": "scan it", "uses": [3], "led_by": 2,
         "route": "Checkout", "check": {"fail_at": "error"}, "minutes": 1},
        {"n": 5, **BUILD, "does": "the search", "title": "Search", "route": "Search", "led_by": 2, "minutes": 15},
        {"n": 6, **BUILD, "does": "write it up", "title": "How to run the shop", "uses": [2], "minutes": 10}]


# Returns: The workflow of plan ``plan``, as data.
def wf(plan=PLAN) -> dict:
    return planner.plan_to_workflow({"title": "Shop", "goal": "People can buy", "kill_criteria": ["k"]}, plan)


# The leader is an agent's turn that holds its team; the run goes on after it, and Haskap's checks and
# the person look at the leader's work, which holds what it brought in. Saved, it is the same plan.
def test_a_plan_whose_agent_leads_a_team():
    w = wf()
    hw.parse(w)
    boss = next(n for n in w["nodes"] if n.get("team"))
    assert (boss["type"], boss["agent"]) == ("agent", "claude-code")
    assert [(m["title"], m["start"]) for m in boss["team"]] == [
        ("Checkout", "s3-superpowers"), ("Search", "s5-superpowers")]
    assert not any(n["type"] == "routes" for n in w["nodes"])
    went = {(e["from"], e["to"]) for e in w["edges"]}
    assert {("s1-superpowers", boss["id"]), ("s3-superpowers", "s4-gitleaks"), ("s4-gitleaks", "join"),
            ("s5-superpowers", "join"), (boss["id"], "s6-superpowers")} <= went
    of = next(n for n in w["nodes"] if n["id"] == "approve")["of"]
    assert boss["id"] in of and "s5-superpowers" not in of
    again = workflow_recipes.steps_of(w)
    assert [(s["entry"], s.get("route"), s.get("led_by")) for s in again] == [
        (s["entry"], s.get("route"), s.get("led_by")) for s in PLAN]
    kept = workflow_recipes.plan_steps(PLAN)
    assert wf([{**s, "n": k} for k, s in enumerate(kept, 1)]) == w


# One member is a team too; a member named by nobody is named after its step.
def test_a_team_of_one_named_after_its_step():
    good, bad = catalog_view.check_plan([
        {**LEAD, "title": "Lead", "does": "d"}, {**BUILD, "title": "Pages", "does": "d", "led_by": 1, "uses": [1]}])
    assert not bad and good[1]["route"] == "Pages" and good[1]["led_by"] == 1 and not good[1].get("uses")
    assert [m["title"] for m in next(n for n in wf(good)["nodes"] if n.get("team"))["team"]] == ["Pages"]


@pytest.mark.parametrize("rows, says", [
    ([BUILD, {**BUILD, "led_by": 1}], "step 1 cannot lead a team"),
    ([{**LEAD, "led_by": 2}, LEAD], "step 1: led_by names an earlier step"),
    ([{**LEAD, "route": "A"}, {**BUILD, "led_by": 1}], "it is in no route and on no team itself"),
    ([LEAD, {**LEAD, "led_by": 1}, {**BUILD, "led_by": 2}], "it is in no route and on no team itself"),
    ([LEAD, BUILD, {**BUILD, "led_by": 1}], "come right after it"),
    ([LEAD, {**BUILD, "led_by": 1, "route": "A"}, {**BUILD, "led_by": 1, "route": "B", "uses": [2]}],
     "step 3 uses step 2, which runs at the same time"),
    ([LEAD, *({**BUILD, "led_by": 1, "route": f"R{i}"} for i in range(hw.MAX_ROUTES + 1))],
     f"at most {hw.MAX_ROUTES}"),
])
def test_teams_that_cannot_work_are_sent_back(rows, says):
    _good, bad = catalog_view.check_plan([{"title": f"T{i}", "does": "d", **r} for i, r in enumerate(rows)])
    assert any(says in b for b in bad), bad


# The leader's card stands before its members' bands, the one for what it brings in after them.
def test_the_graph_draws_the_leader_and_its_members():
    w = wf()
    g = plan_graph.of_workflow(w)
    boss = next(n["id"] for n in w["nodes"] if n.get("team"))
    assert [(r["label"], r["lead"], r["depth"]) for r in g["routes"]] == [("Checkout", True, 0), ("Search", True, 0)]
    cards = {n["id"]: n for n in g["nodes"]}
    lead, back = cards[f"wf:{boss}"], cards[f"wf:{boss}:team"]
    assert lead["line"] == "Claude Code leads a team of 2" and lead["label"] == "The shop" and back["label"] == "The team's work brought in"
    rows = [r["id"] for r in g["rows"]]
    inside = [rows.index(i) for r in g["routes"] for i in r["rows"]]
    assert rows.index(lead["row"]) < min(inside) and max(inside) < rows.index(back["row"])
    moves = {(e["from"].split("/")[0], e["to"].split("/")[0]) for e in g["edges"]}
    assert {(lead["id"], "s3-superpowers"), (lead["id"], "s5-superpowers"), ("s4-gitleaks", back["id"]),
            ("s5-superpowers", back["id"]), (back["id"], "s6-superpowers")} <= moves, moves


# What happened to a member is one sentence, naming who leads it.
def test_what_happens_to_a_member_is_said_in_words():
    def said(status, **more):
        return host_runs.event_words({"event": "host_route", "node": "s2", "route": "r1", "title": "Checkout",
                                      "lead": "Claude Code", "status": status, **more})

    assert said("started", detail="Build the\ncheckout") == "Claude Code started Checkout: Build the checkout."
    assert said("failed", detail="it broke.") == "Checkout did not finish: it broke."
    assert said("stopped", detail="its leader stopped it") == "Checkout was stopped: its leader stopped it."
    assert said("merged", files=["a"]) == "Checkout was brought in: 1 file changed."
    assert said("conflict", conflicts=["a.py"]) == (
        "Checkout was brought in. It and Claude Code changed the same places in a.py, which Claude Code settles.")


# The plan card says who leads whom, and that the members are started as they are needed.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_plan_card_says_who_leads_whom(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from tests.haskap_agents.test_haskap_agents import CLAUDE as REF
    from tests.haskap_agents.test_haskap_agents import TASK, opener
    from tests.support import signin
    from tests.support.browser import Page

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    whole = {2: {"whole": "its team does the parts"}}
    task = {**TASK, "alternatives": [],
            "plan": [{**{k: x for k, x in s.items() if k != "n"}, **whole.get(s["n"], {})} for s in PLAN]}
    op, made = opener([[("call", "propose_task", task), ("text", "Here is a plan.")]])
    conv = planner.create("Build a shop", REF)
    v = planner.first_turn(conv, op)
    assert not made[0].results[0]["isError"], made[0].results
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
        page.js("await until(() => document.querySelectorAll('#plan-card .g-route').length === 2, 60000);"
                " await new Promise(r => setTimeout(r, 400)); return 1", timeout=90)
        got = page.js("""const c = document.getElementById('plan-card');
            const all = (q) => [...c.querySelectorAll(q)].map(x => x.textContent);
            const bands = all('.g-route .g-bname'); wfChoose('text');
            return {groups: [...c.querySelectorAll('.wf-group')].map(g => [g.dataset.group, g.querySelector('.wf-group-h').textContent, [...g.querySelectorAll('.wf-route')].map(r => [r.dataset.route, (r.querySelector('.wf-route-h') || {}).textContent || '', [...r.querySelectorAll('li[data-entry]')].map(l => l.value)])]),
              steps: [...c.querySelectorAll('ol.plan-steps li[data-entry]')].map(l => l.value), bands,
              total: c.querySelector('[data-part=plan-time]').textContent}""")
        # In words: its team is indented under who leads it.
        assert [g[:2] + [[r[0] for r in g[2]]] for g in got["groups"]] == [["led", "Led by Claude Code", ["Checkout", "Search"]]], got
        assert got["steps"] == list(range(1, len(PLAN) + 1)), got
        assert sorted(got["bands"]) == ["Checkout", "Search"] and "1 h 20 min" in got["total"], got
        page.js("document.querySelector('#plan-card [data-part=plan-steps]').scrollIntoView(); return 1")
        _looks(page, "team-steps")
        page.js("wfChoose('graph'); document.querySelector('#plan-card [data-part=plan-workflow]').scrollIntoView(); return 1")
        _looks(page, "team-graph")
        page.js("document.documentElement.dir = 'rtl'; return 1")
        _looks(page, "team-graph-rtl")
        assert not page.errors, page.errors
    finally:
        page.close()


# The run's page has the leader and its member working at once, and what the leader asked for.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_the_run_page_shows_the_leader_and_its_member_working(journey, tmp_path):
    from tests.ui.test_entry_run_ui import _page
    from tests.ui.test_run_questions_ui import _running

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    w, rid = wf(), "host-20261224-100000-cccccc"
    boss = next(n["id"] for n in w["nodes"] if n.get("team"))
    d = state.host_runs_root / rid
    (d / "host").mkdir(parents=True)
    t0 = datetime.now(UTC) - timedelta(seconds=300)

    def at(s: float) -> str:
        return (t0 + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    (d / "host" / "workflow.json").write_text(json.dumps(w), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps(
        {"run_id": rid, "model": "openai/gpt-6-luna", "max_usd": 5, "started": at(0)}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")

    def began(s, node, entry, point):
        return {"ts": at(s), "event": "adapter_started", "entry_id": entry, "entry_point": point, "state": node,
                "model": "openai/gpt-6-luna", "connection": "api_key", "grant_id": node}

    def member(s, r, title, status, **more):
        return {"ts": at(s), "event": "host_route", "node": boss, "visit": 1, "route": r, "title": title,
                "status": status, "lead": "Claude Code", **more}

    _add(d, {"ts": at(0), "event": "host_started", "resumed": False}, began(1, "s1-superpowers", *BUILD.values()),
         {"ts": at(60), "event": "host_step", "node": "s1-superpowers", "node_type": "entry", "outcome": "completed",
          "detail": "done"},
         began(61, boss, *LEAD.values()),
         member(90, "r2", "Search", "started", detail="Build the search."), began(91, "s5-superpowers", *BUILD.values()))
    driver = _running(d)
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{rid}';"
                " await until(() => document.querySelector('[data-part=ws-open][data-state=running]'), 30000); return 1", timeout=60)
        page.click("[data-part=ws-open]")
        page.js("await until(() => document.querySelectorAll('[data-part=run-step]').length === 6, 15000); return 1")
        page.js("wfChoose('text'); return 1")
        steps = page.js("return [...document.querySelectorAll('[data-part=run-step]')].map(l => [l.dataset.route || '', l.dataset.state])")
        assert steps == [["", "completed"], ["", "running"], ["Checkout", "planned"], ["Checkout", "planned"],
                         ["Search", "running"], ["", "planned"]], steps
        said = page.js("return [...document.querySelectorAll('[data-part=run-step-model]')].map(x => x.textContent)")
        assert said[1].startswith("Claude Code") and not any("team of" in x for x in said), said
        assert page.js("const g = document.querySelector('[data-part=run-steps] .wf-group'); return [g.dataset.group, g.querySelector('.wf-group-h').textContent,"
                       " [...g.querySelectorAll('.wf-route')].map(r => r.dataset.route)]") == ["led", "Led by Claude Code", ["Checkout", "Search"]]
        _looks(page, "team-run")
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()
