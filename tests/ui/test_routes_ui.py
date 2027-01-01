# tests/ui/test_routes_ui.py
# Purpose: Checks routes (parts of a plan that run at the same time) from the plan to the run's page:
#   a plan whose steps name routes becomes a workflow that runs them beside each other, and one that
#   cannot is refused with why; a live run says where each route stands, what happened to it,
#   and asks about a conflict in the person's language without taking the answer for the approval of
#   the finished work; and, in a real Chrome, the plan card and the run's Workflow say which steps run
#   at the same time and how long it should take, at desktop and phone width, light and dark, and right to left.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_graph_overlaps_ui.py (PLAN, wf,
#   nested). HASKAP_TEST_SHOTS names a directory for screenshots.
#
# The run is a folder written as the host leaves it, driven by a stand-in process; nothing reaches a
# provider.

from __future__ import annotations

import json
import types
from datetime import UTC, datetime, timedelta

import pytest

from harness.haskap_agents import catalog_view, planner
from harness.host import workflow as hw
from harness.platform import native
from harness.runtime import confine
from harness.ui import host_runs, run_finish
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder

SHOTS = shots_folder("routes")
BUILD = {"entry": "superpowers", "entry_point": "plan-and-build"}
# One step, then three routes at the same time (the first of two steps), then one that joins them up.
PLAN = [{"n": 1, **BUILD, "does": "settle the interface", "title": "Shape of the sign-in", "minutes": 10},
        {"n": 2, **BUILD, "does": "write the API", "title": "Accounts and sessions",
         "route": "Sign-in API", "uses": [1], "minutes": 20},
        {"n": 3, "entry": "gitleaks", "entry_point": "scan", "does": "scan it", "uses": [2],
         "route": "Sign-in API", "check": {"fail_at": "error"}, "minutes": 1},
        {"n": 4, **BUILD, "does": "write the page", "title": "Sign-in form", "route": "Sign-in page",
         "minutes": 45, "whole": "it is all one form"},
        {"n": 5, **BUILD, "does": "write the docs", "title": "How to sign in", "route": "Docs",
         "minutes": 5},
        {"n": 6, **BUILD, "does": "join it up", "title": "Everything joined up", "minutes": 10}]


# Returns: The workflow of plan ``plan``, as data.
def wf(plan=PLAN) -> dict:
    return planner.plan_to_workflow({"title": "Sign-in", "goal": "People can sign in",
                                     "kill_criteria": ["k"]}, plan)


# Returns: PLAN's workflow with two routes inside its Sign-in page.
def nested() -> dict:
    out = wf()
    page = next(n for n in out["nodes"] if n["id"] == "s4-superpowers")
    out["nodes"] += [{**page, "id": "form", "title": "Form", "inputs": []},
                     {**page, "id": "styles", "title": "Styles", "inputs": []},
                     {"id": "deep", "type": "routes", "routes": [
                         {"id": "f", "title": "Form", "start": "form"},
                         {"id": "s", "title": "Styles", "start": "styles"}]}]
    for e in out["edges"]:
        if e["from"] == "s4-superpowers" and e["to"] == "join":
            e["to"] = "deep"
    out["edges"] += [{"from": x, "to": "join"} for x in ("form", "styles", "deep")]
    return hw.parse(out).dump()


# Neighbouring steps that name routes run beside each other, each route's own steps in order; the
# step after them starts once they are together, and asking for changes begins at the first step.
def test_a_plans_routes_run_beside_each_other():
    w = wf()
    hw.parse(w)
    fork = next(n for n in w["nodes"] if n["type"] == "routes")
    assert [(r["title"], r["start"]) for r in fork["routes"]] == [
        ("Sign-in API", "s2-superpowers"), ("Sign-in page", "s4-superpowers"), ("Docs", "s5-superpowers")]
    went = {(e["from"], e["to"]) for e in w["edges"]}
    assert {("s1-superpowers", fork["id"]), ("s2-superpowers", "s3-gitleaks"), ("s3-gitleaks", "join"),
            ("s4-superpowers", "join"), ("s5-superpowers", "join"), (fork["id"], "s6-superpowers"),
            ("approve", "s1-superpowers")} <= went
    ends = {n["id"] for n in w["nodes"] if n["type"] == "end"}
    assert [i for i in hw.in_order(w) if i not in ends][:7] == ["s1-superpowers", "s2-superpowers", "s3-gitleaks",
                                                                "s4-superpowers", "s5-superpowers",
                                                                fork["id"], "s6-superpowers"]
    # A route with none beside it is ordinary steps, and a route all on one machine names it.
    assert not any(n["type"] == "routes" for n in wf(PLAN[:3])["nodes"])
    there = wf([{**s, "machine": "lab"} if s.get("route") == "Docs" else s for s in PLAN])
    assert [r.get("machine") for r in next(n for n in there["nodes"] if n["type"] == "routes")[
        "routes"]] == [None, None, "lab"]


# A step cannot take what a route beside it makes, and no more than MAX_ROUTES run at a time.
def test_a_plan_whose_routes_wait_on_each_other_is_refused():
    def given(*rows):
        return [{**BUILD, "title": f"T{i}", "does": "d", **r} for i, r in enumerate(rows)]

    good, bad = catalog_view.check_plan(given({"route": " Sign-in  API "}, {"route": "Page"}, {"uses": [1, 2]}))
    assert not bad and [s.get("route") for s in good] == ["Sign-in API", "Page", None]
    _steps, bad = catalog_view.check_plan(given({"route": "API"}, {"route": "Page", "uses": [1]}))
    assert len(bad) == 1 and "step 2 uses step 1, which runs at the same time" in bad[0]
    _steps, bad = catalog_view.check_plan(given(*({"route": f"R{i}"} for i in range(hw.MAX_ROUTES + 1))))
    assert any(f"at most {hw.MAX_ROUTES} routes" in b for b in bad), bad


# Writes run folder root/rid of PLAN: its first step done, Docs done, the API's scan and the page
#   under way. Returns: (its folder, at(seconds) as the records write a time).
def _run(root, rid: str):
    d = root / rid
    (d / "host").mkdir(parents=True)
    t0 = datetime.now(UTC) - timedelta(seconds=300)

    def at(s: float) -> str:
        return (t0 + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    (d / "host" / "workflow.json").write_text(json.dumps(wf()), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps(
        {"run_id": rid, "model": "openai/gpt-6-luna", "max_usd": 5, "started": at(0)}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")

    def step(node, a, b=None, entry="superpowers", point="plan-and-build"):
        rows = [{"ts": at(a), "event": "adapter_started", "entry_id": entry, "entry_point": point,
                 "model": "openai/gpt-6-luna", "connection": "api_key", "state": node, "grant_id": node}]
        if b is not None:
            rows += [{"ts": at(b), "event": "adapter_finished", "entry_id": entry, "entry_point": point,
                      "state": node, "status": "completed", "detail": "done", "outputs": []},
                     {"ts": at(b), "event": "host_step", "node": node, "node_type": "entry",
                      "outcome": "completed", "detail": "done"}]
        return rows

    def route(s, rid_, title, status, **more):
        return {"ts": at(s), "event": "host_route", "node": "routes-2", "visit": 1, "route": rid_,
                "title": title, "status": status, **more}

    rows = [{"ts": at(0), "event": "host_started", "resumed": False}, *step("s1-superpowers", 1, 60),
            route(61, "r1", "Sign-in API", "started"), route(61, "r2", "Sign-in page", "started"),
            route(61, "r3", "Docs", "started", machine="lab"),
            *step("s2-superpowers", 62, 150), *step("s4-superpowers", 62), *step("s5-superpowers", 62, 140),
            route(141, "r3", "Docs", "completed"), *step("s3-gitleaks", 151, entry="gitleaks", point="scan")]
    rows.sort(key=lambda r: r["ts"])
    _add(d, *rows)
    return d, route


# Adds records ``rows`` to run folder ``d``'s audit.
def _add(d, *rows) -> None:
    with (d / "audit.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in rows))


# Where each route stands is what the run last said of it, and each step says its route.
def test_a_live_run_says_where_each_route_stands(tmp_path):
    from tests.ui.test_run_questions_ui import _running

    d, route = _run(tmp_path, "host-20261121-100000-aaaaaa")
    state = types.SimpleNamespace(host_runs_root=tmp_path)
    driver = _running(d)
    try:
        def seen():
            code, g = host_runs.run_graph(state, d.name)
            assert code == 200, g
            fork = next(i for i in g["flow"] if "fork" in i)
            join = next(n for n in g["nodes"] if n["id"] == fork["fork"])
            return {p["label"]: p["state"] for p in fork["parts"]}, fork["join"], join["state"]

        assert seen() == ({"Sign-in API": "working", "Sign-in page": "working", "Docs": "completed"},
                          False, "planned")
        stages = {s["id"]: s for s in host_runs.stages_of(d, wf(), "running")}
        assert [stages[k]["state"] for k in ("s2-superpowers", "s3-gitleaks", "s4-superpowers", "s6-superpowers")
                ] == ["completed", "running", "running", "planned"]
        assert stages["s3-gitleaks"]["route"] == "Sign-in API" and stages["s6-superpowers"]["route"] == ""
        # A route that waits for room on its machine says so on the step it is to do next, with why, until
        # that one starts.
        def cards():
            return {n["id"][3:]: n for n in host_runs.run_graph(state, d.name)[1]["nodes"]}

        _add(d, {"ts": "2098-01-01T00:00:00Z", "event": "adapter_finished", "entry_id": "gitleaks", "entry_point": "scan",
                 "state": "s3-gitleaks", "status": "completed", "detail": "done", "outputs": []},
             {"ts": "2098-01-01T00:00:00Z", "event": "host_step", "node": "s3-gitleaks", "node_type": "entry",
              "outcome": "completed"})
        assert "queued" not in {n["state"] for n in cards().values()}
        w = wf()
        w["nodes"].append({**next(n for n in w["nodes"] if n["id"] == "s3-gitleaks"), "id": "s9-scan"})
        for e in w["edges"]:
            if e["from"] == "s3-gitleaks" and e["to"] == "join":
                e["to"] = "s9-scan"
        w["edges"].append({"from": "s9-scan", "to": "join"})
        (d / "host" / "workflow.json").write_text(json.dumps(hw.parse(w).dump()), encoding="utf-8")
        _add(d, route(9e4, "r1", "Sign-in API", "waiting", machine="lab"))
        got = cards()
        assert (got["s9-scan"]["state"], got["s4-superpowers"]["state"], got["s6-superpowers"]["state"]) == (
            "queued", "working", "planned"), got["s9-scan"]
        assert got["s9-scan"]["detail"].startswith("Sign-in API waits for room on "), got["s9-scan"]
        _add(d, {"ts": "2098-01-02T00:00:00Z", "event": "adapter_started", "entry_id": "gitleaks",
                 "entry_point": "scan", "state": "s9-scan", "grant_id": "s9-scan"})
        assert "queued" not in {n["state"] for n in cards().values()}
        (d / "host" / "workflow.json").write_text(json.dumps(wf()), encoding="utf-8")
        # While their work is brought together the next step is not said to work.
        done = [{"ts": "2099-01-01T00:00:00Z", "event": "host_step", "node": n, "node_type": "entry",
                 "outcome": "completed"} for n in ("s3-gitleaks", "s4-superpowers")]
        _add(d, *done, route(9e5, "r1", "Sign-in API", "merged", files=["api.py"]))
        assert seen()[1:] == (True, "working")
        assert not [s for s in host_runs.stages_of(d, wf(), "running") if s["state"] == "running"]
    finally:
        driver.kill()
        driver.wait()
    # Stopped, a route that was under way is not said to work any more.
    (d / "host" / "live.json").unlink()
    assert native.part("run_graph").route_states([{"event": "host_route", "node": "n", "route": "r",
                                     "status": "started"}], False) == {}


# Each thing that happens to a route is one sentence; a conflict's question is Haskap's own words.
def test_what_happens_to_a_route_is_said_in_words(monkeypatch):
    from harness.host import routes
    from harness.runtime import language

    def said(status, **more):
        return host_runs.event_words({"event": "host_route", "node": "routes-2", "route": "r1",
                                      "title": "API", "status": status, **more})

    assert said("started") == "API started, beside the other routes."
    assert said("failed", detail="the build broke.") == "API did not finish: the build broke."
    assert said("merged", files=["a"]) == "API was brought in: 1 file changed."
    assert said("merged", files=["a", "b"]) == "API was brought in: 2 files changed."
    many = [f"f{i}" for i in range(7)]
    assert said("conflict", conflicts=many) == (
        "API changed the same places as another route in f0, f1, f2, f3, f4 and 2 more.")
    for files in (["a.py"], many):
        q = routes.conflict_question("API", files)
        assert host_runs.question_words(q) == q
        monkeypatch.setattr(language, "current", lambda: "de")
        german = host_runs.question_words(q)
        monkeypatch.undo()
        assert german.startswith("API und eine andere Route") and "Go on" not in german


# Approving how two routes' files stand is not approving the finished work: nothing is published
# for it, and Ask for changes is offered (an agent settles the files as the person says).
def test_settling_a_conflict_is_not_the_runs_last_decision(tmp_path):
    w = wf()
    v = {"state": "waiting", "reason": "person", "flow": host_runs.flow_of(w), "status": {"node": "routes-2"}}
    assert run_finish.decision_of(v) == {"kind": "route"}
    assert run_finish.decision_of({**v, "status": {"node": "approve"}}) == {"kind": "finish"}
    assert host_runs.revisable(w, tmp_path, "routes-2")


# Opens nothing: looks at the page for what is wider than it, light and dark, at both widths.
def _looks(page, name: str) -> None:
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        for w, h in ((1280, 900), (390, 844)):
            page.size(w, h)
            page.js("await new Promise(r => setTimeout(r, 400)); return 1")
            over = page.js("return document.documentElement.scrollWidth - innerWidth")
            assert over <= 1, (name, theme, w, over)
            if SHOTS.name:
                page.screenshot(SHOTS / f"{name}-{theme}-{w}.png", w)
    page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


# The plan card names each route over its first step, with those beside it, and says when their work
# is brought together; its graph stands them side by side in one box; the same mirrored.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_plan_card_says_what_runs_at_the_same_time(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from tests.haskap_agents.test_haskap_agents import CLAUDE as REF
    from tests.haskap_agents.test_haskap_agents import TASK, opener
    from tests.support import signin
    from tests.support.browser import Page

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    task = {**TASK, "alternatives": [], "plan": [{k: x for k, x in s.items() if k != "n"} for s in PLAN]}
    op, made = opener([[("call", "propose_task", task), ("text", "Here is a plan.")]])
    conv = planner.create("Add sign-in", REF)
    v = planner.first_turn(conv, op)
    assert not made[0].results[0]["isError"], made[0].results
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
        page.js("await until(() => document.querySelectorAll('#plan-card .g-pname').length === 3, 60000);"
                " await new Promise(r => setTimeout(r, 400)); return 1", timeout=90)
        got = page.js("""const c = document.getElementById('plan-card'), parts = [...c.querySelectorAll('.g-pname')].map(x => x.textContent); wfChoose('text');
            return {groups: [...c.querySelectorAll('.wf-group')].map(g => [g.dataset.group, g.querySelector('.wf-group-h').textContent, [...g.querySelectorAll('.wf-route')].map(r => [r.dataset.route, (r.querySelector('.wf-route-h') || {}).textContent || '', [...r.querySelectorAll('li[data-entry]')].map(l => l.value)])]),
              steps: [...c.querySelectorAll('ol.plan-steps li[data-entry]')].map(l => l.value),
              times: [...c.querySelectorAll('[data-part=plan-step-time]')].map(x => x.innerText),
              total: c.querySelector('[data-part=plan-time]').innerText,
              parts}""")
        # In words: the steps in order, those of the routes indented under one heading.
        assert got["groups"] == [["together", "At the same time", [["Sign-in API", "Sign-in API", [2, 3]], ["Sign-in page", "Sign-in page", [4]], ["Docs", "Docs", [5]]]]], got
        assert got["steps"] == [1, 2, 3, 4, 5, 6], got
        # How long each step should take and why the long one stays whole; the whole is its longest route's.
        assert got["times"] == ["About 10 min", "About 20 min", "About 1 min",
                                "About 45 min · not split into routes: it is all one form",
                                "About 5 min", "About 10 min"], got
        assert got["total"] == ("It should take about 1 h 5 min, with routes running at the same time. "
                                "One step after another, it would be about 1 h 30 min."), got
        assert got["parts"] == ["Sign-in API", "Sign-in page", "Docs"], got
        page.js("document.querySelector('#plan-card [data-part=plan-steps]').scrollIntoView(); return 1")
        _looks(page, "plan-steps")
        page.js("wfChoose('graph'); document.querySelector('#plan-card [data-part=plan-workflow]').scrollIntoView(); return 1")
        _looks(page, "plan-graph")
        page.js("document.documentElement.dir = 'rtl'; return 1")
        _looks(page, "plan-graph-rtl")
        assert not page.errors, page.errors
    finally:
        page.close()


# The run's Workflow has each step's route beside who does it, both working ones at once, and its
# time left counts the longer route.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_the_run_page_shows_both_routes_working(journey, tmp_path):
    from tests.ui.test_entry_run_ui import _page
    from tests.ui.test_run_questions_ui import _running

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d, _route = _run(state.host_runs_root, "host-20261121-100000-bbbbbb")
    driver = _running(d)
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=ws-open][data-state=running]'), 30000); return 1", timeout=60)
        page.click("[data-part=ws-open]")
        page.js("await until(() => document.querySelectorAll('[data-part=run-step]').length === 6, 15000); return 1")
        page.js("wfChoose('text'); return 1")
        steps = page.js("return [...document.querySelectorAll('[data-part=run-step]')].map(l => [l.dataset.route || '', l.dataset.state])")
        assert steps == [["", "completed"], ["Sign-in API", "completed"], ["Sign-in API", "running"],
                         ["Sign-in page", "running"], ["Docs", "completed"], ["", "planned"]], steps
        assert page.js("return [...document.querySelectorAll('[data-part=run-steps] .wf-group-h, [data-part=run-steps] .wf-route-h')].map(x => x.innerText)") == [
            "At the same time", "Sign-in API", "Sign-in page", "Docs"]
        # Its scan is due already, so what is left is at least the longer route's.
        facts = page.js("return document.querySelector('[data-part=run-status-facts]').innerText")
        assert "at least 50 min left" in facts, facts
        _looks(page, "run-steps")
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()
