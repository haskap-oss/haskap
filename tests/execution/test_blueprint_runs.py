# tests/execution/test_blueprint_runs.py
# Purpose: Checks workflow blueprint runs end to end: the approved plan is the plan that ran,
#   delegation requirements are recorded met or NOT met, and a plan without research makes no
#   research call.
# Used by: pytest (scripts/run_tests.py collects it).
# Real sandboxed runs with stand-in agents (tests/support/standin.py, the walkthrough
# scenario and its blueprint leads), started once for the module through the server calls
# the setup page makes. Lanes: delegated research and build with lazy leads corrected once;
# the same plan with leads that never delegate; a plan without research; and a nested Lead
# Builder that is either given a share or left unused. Graph, Activity and the run's
# definition are read back as the run page reads them. Nothing here measures how a real
# model delegates.

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
XDG = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
DELEGATED = ["prepare-delegated", "implement-delegated", "independent-review"]
NO_RESEARCH = ["test-design", "implement", "independent-review"]


# Run edit: puts the research helper and the builder helper (where the team has them) on
# anthropic/claude-opus-5, another model than their leads.
def _multi_model(p: dict) -> None:
    import demo_walkthrough

    for helper in ("research--research-helper", "builder-a--builder-helper"):
        if helper in p["agents"]:
            demo_walkthrough.chain(p, helper, ("anthropic", "anthropic/claude-opus-5"))


# Run edit: applies _multi_model, then adds a Lead Builder under builder-a (a copy of
# its chain) with a builder helper of its own on anthropic/claude-opus-5.
def _nested_team(p: dict) -> None:
    _multi_model(p)
    lead = p["agents"]["builder-a"]["chain"]
    p["agents"]["builder-a--lead-builder"] = {"profile": "lead-builder", "parent": "builder-a",
                                              "chain": json.loads(json.dumps(lead)), "edited": True}
    p["agents"]["builder-a--lead-builder--builder-helper"] = {
        "profile": "builder-helper", "parent": "builder-a--lead-builder", "edited": True,
        "chain": [{"route": "anthropic", "model": "anthropic/claude-opus-5"}]}


# Module-scoped: starts the stand-in UI server, selects the stand-in GitHub repository and
# runs the five lanes to their end. Yields the UI handles plus `runs` (lane name to run id)
# and `env` (the XDG directories); stops the runs and the server afterwards.
@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    import os
    import sys

    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import standin

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    data = tmp_path_factory.mktemp("blueprints")
    switches = standin.switches_dir("blueprints", data.name)
    with pytest.MonkeyPatch.context() as mp:
        for name in (*XDG, "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER"):
            mp.setenv(name, os.environ.get(name, ""))
        # Slow stand-in reviewers while this file exists (a stop that lands in review).
        mp.setenv("HASKAP_DEMO_DELAY", str(switches / "delay"))
        mp.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
        ui = standin.start_ui(data, switches, scenario="walkthrough")
        ui["switches"] = switches
        state = ui["state"]
        env = {k: os.environ[k] for k in XDG}
        try:
            auth.save_token(standin.TOKEN)
            assert state.github_select(standin.FULL)["ok"]

            # Prepares a conversation on `objective`, turns on the stand-in switches for its
            # run alone, starts one single-builder run of `stack` with `edit` applied and
            # waits for it to end. Returns: the run id.
            def lane(objective, rid, stack, *switched, edit=None):
                conv = demo_walkthrough._conversation(state, objective, rid)
                on = demo_walkthrough._switched(ui, conv, *switched)
                try:
                    return demo_walkthrough._run(state, conv, rid, builders=1, stack=stack,
                                                 edit=edit)
                finally:
                    for path in on:
                        path.unlink()

            out = {
                "nested_unused": lane("Count a partial last page; the lead under the lead "
                                      "left unused", "req-bp-unused",
                                      ["prepare", "implement-delegated", "independent-review"],
                                      edit=_nested_team),
                "nested": lane("Count a partial last page; a lead under the lead",
                               "req-bp-nested", ["prepare", "implement-delegated",
                                                 "independent-review"], "nested-lead",
                               edit=_nested_team),
                "delegated": lane("Count a partial last page; delegated research and build",
                                  "req-bp-deleg", DELEGATED, "lazy-lead", edit=_multi_model),
                "solo": lane("Count a partial last page; leads that work alone",
                             "req-bp-solo", DELEGATED, "solo-lead", edit=_multi_model),
                "no_research": lane("Count a partial last page, tests first, no research",
                                    "req-bp-plain", NO_RESEARCH, "careful"),
            }
            yield {**ui, "runs": out, "env": env}
        finally:
            standin.stop_runs(ui)
            ui["httpd"].shutdown()
            ui["httpd"].server_close()
            shutil.rmtree(switches, ignore_errors=True)


# The module's runs, with this test's environment pointed at the module's XDG directories.
@pytest.fixture
def run(runs, monkeypatch):
    for k, v in runs["env"].items():
        monkeypatch.setenv(k, v)
    return runs


# Returns: (run directory, audit.jsonl records) for the lane `name`.
def _records(run, name) -> tuple[Path, list[dict]]:
    d = run["state"].runs_root / run["runs"][name]
    return d, [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines() if x.strip()]


# The records whose event is `name`.
def _events(recs, name):
    return [r for r in recs if r.get("event") == name]


# The workflow.json the run saved matches the digest recorded at run_start, and its stack
# is the delegated blueprint plan with its delegation requirements and wiring.
def test_the_approved_plan_is_the_plan_that_ran(run):
    from harness.workflow import definition as wf

    d, recs = _records(run, "delegated")
    saved = json.loads((d / "workflow.json").read_text())
    start = _events(recs, "run_start")[0]
    # The definition the run recorded is the one it was started with, and its
    # stack is the blueprint plan as compiled (format 2, the components in order).
    assert wf.sha256(saved) == start.get("workflow_sha256"), start
    plan = saved["stack"]["plan"]
    assert plan["format"] == 2 and saved["stack"]["components"] == DELEGATED
    assert set(plan["delegation_required"]) == {"rnd_compare", "builder"}
    wiring = {w["artifact"]: w for w in plan["wiring"]}
    assert wiring["plan"]["from"] == "prepare-delegated" and wiring["plan"]["to"] == [
        "implement-delegated"]
    assert wiring["candidate"]["to"] == ["independent-review"]
    assert {"checks", "gate"} <= set(wiring["candidate"]["gates"])


# Lazy leads corrected once in the same call delegate: helpers answer, their changes are
# integrated, both requirements are met, and Graph and Activity show it.
def test_delegated_research_and_build_ran_their_helpers_after_one_correction_each(run):
    from harness.ui import reader, run_graph

    d, recs = _records(run, "delegated")
    conds = {c["role"]: c for c in _events(recs, "blueprint_condition")}
    assert set(conds) == {"rnd_compare", "builder"}, conds
    for c in conds.values():
        assert c["met"] and c["corrected"], c
    # The research helper answered both questions; the lead weighed them.
    assert len(conds["rnd_compare"]["helpers"]) == 2, conds["rnd_compare"]
    assert all(h["model"] == "anthropic/claude-opus-5" for h in conds["rnd_compare"]["helpers"])
    # One research call: the correction went on in it (same conversation),
    # and so did the Lead Builder's.
    compares = [r for r in _events(recs, "role_started") if r.get("role") == "rnd_compare"]
    assert len(compares) == 1, compares
    builds = [r for r in _events(recs, "role_started") if r.get("role") == "builder"
              and r.get("round") == 1]
    assert len(builds) == 1, builds
    # The builder's helpers' changes are in the candidate (integrated, then built on).
    integrated = _events(recs, "delegation_integrated")
    assert len(integrated) >= 2 and len(conds["builder"]["helpers"]) >= 1
    build = _events(recs, "build")[-1]
    assert build.get("helpers"), build
    assert "test_paginate.py" in build["files"] and "src/paginate.py" in build["files"]
    outcome = _events(recs, "ticket_outcome")[-1]
    assert outcome["status"] == "awaiting_approval", outcome
    # The Graph shows the helpers as having worked and each lead's requirement met.
    g = run_graph.build(d)
    nodes = {n["id"]: n for n in g["nodes"]}
    helpers = [n for n in g["nodes"] if n["kind"] == "helper"]
    assert any(n.get("parent") == "agent:research" for n in helpers), helpers
    assert any(n.get("parent") == "agent:builder-a" for n in helpers), helpers
    assert all(n["state"] == "completed" for n in helpers), [(n["id"], n["state"]) for n in helpers]
    for nid in ("agent:research", "agent:builder-a"):
        wc = nodes[nid].get("workflow_conditions") or []
        assert wc and all(x["met"] for x in wc), (nid, nodes[nid])
        assert "Delegation required by its workflow: met" in nodes[nid]["detail"]
    assert nodes["step:gate"].get("haskap") and nodes["agent:builder-a"]["owner"] == \
        "implement-delegated"
    # Activity says it, once per requirement.
    lv = reader.live_view(d)
    said = [e for e in lv["timeline"] if e.get("event") == "workflow"]
    assert [(e["role"], e["met"], e["corrected"]) for e in said] == [
        ("rnd_compare", True, True), ("builder", True, True)], said


# Leads that never delegate are recorded NOT met after the correction, the final gate fails
# the delegated_workflow check, and no helper is shown as having worked.
def test_leads_that_never_delegate_are_recorded_as_not_meeting_the_workflow(run):
    from harness.ui import reader, run_graph

    d, recs = _records(run, "solo")
    conds = {c["role"]: c for c in _events(recs, "blueprint_condition")}
    assert set(conds) == {"rnd_compare", "builder"}
    for c in conds.values():
        assert not c["met"] and c["corrected"] and c["helpers"] == [], c
        assert "does not meet the delegated workflow" in c["detail"]
    assert not _events(recs, "delegation_integrated")
    # Its candidate passed its tests and both reviews, yet it is not presented
    # as ready: the final gate's required check says the workflow was not met.
    gate = _events(recs, "gate")[-1]
    assert not gate["passed"] and "required_check:delegated_workflow" in gate["failures"], gate
    finding = next(f for f in gate["findings"] if f["check"] == "required_check:delegated_workflow")
    assert "Implementation with helpers" in finding["detail"], finding
    assert _events(recs, "ticket_outcome")[-1]["status"] != "awaiting_approval"
    g = run_graph.build(d)
    nodes = {n["id"]: n for n in g["nodes"]}
    assert "Delegation required by its workflow: NOT met" in nodes["agent:builder-a"]["detail"]
    # No helper is drawn as having worked.
    assert not [n for n in g["nodes"] if n["kind"] == "helper" and n["state"] == "completed"]
    lv = reader.live_view(d)
    said = [e for e in lv["timeline"] if e.get("event") == "workflow"]
    assert said and all(e["state"] == "failed" and not e["met"] for e in said), said


# A plan without research skips the compare stage with its reason, makes no research call,
# writes acceptance tests first and reaches approval.
def test_a_plan_without_research_runs_no_research_call(run):
    from harness.ui import reader, run_graph

    d, recs = _records(run, "no_research")
    saved = json.loads((d / "workflow.json").read_text())
    assert [s["id"] for s in saved["steps"]][:3] == ["ticket", "test_design", "rounds"]
    assert not [r for r in _events(recs, "role_started") if r.get("role") == "rnd_compare"]
    skipped = [r for r in _events(recs, "stage_skipped") if r.get("stage") == "compare"]
    assert skipped and "no Research and preparation" in skipped[0]["condition"]
    assert not _events(recs, "approaches")
    # The test engineer's tests were written first and the builder built against them.
    assert _events(recs, "acceptance_tests")
    assert _events(recs, "ticket_outcome")[-1]["status"] == "awaiting_approval"
    g = run_graph.build(d)
    assert "agent:research" not in {n["id"] for n in g["nodes"]}
    lv = reader.live_view(d)
    said = [e for e in lv["timeline"] if e.get("event") == "skipped"
            and e.get("stage") == "compare"]
    assert said and said[0]["stage_label"] == "Research"


SHOTS = Path(__import__("os").environ.get("HASKAP_TEST_SHOTS") or "")


# In headless Chrome, the run page's Graph shows the helpers as completed (delegated) or
# not (solo), the Lead Builder's details state its requirement, and Activity has a line
# per requirement. Saves screenshots when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
def test_graph_and_activity_show_what_the_delegated_workflows_did(run, tmp_path):
    import time

    from tests.support import signin
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    for name in ("delegated", "solo"):
        rid = run["runs"][name]
        page = Page(tmp_path / f"chrome-{name}", width=1440, height=1000)
        try:
            signin.open_signed_in(page, run, f"/#run/{rid}/graph")
            page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 30000);"
                    " await document.fonts.ready; await new Promise(r => setTimeout(r, 400)); return 1",
                    timeout=60)
            page.js("document.getElementById('graph-fit').click(); return 1")
            states = page.js("""return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
                .map(e => [e.dataset.node, e.dataset.state]))""")
            helpers = {k: v for k, v in states.items() if k.startswith("helper:")}
            if name == "delegated":
                assert helpers and set(helpers.values()) == {"completed"}, states
            else:
                assert "completed" not in set(helpers.values()), states
            if SHOTS.name:
                SHOTS.mkdir(parents=True, exist_ok=True)
                time.sleep(0.4)
                page.shot(SHOTS / f"run-graph-{name}-STAND-IN.png")
            # The Lead Builder's details: its workflow's requirement, in words.
            page.js("document.querySelector('#panel-graph .g-node[data-node=\"agent:builder-a\"]').dispatchEvent(new MouseEvent('click', {bubbles: true})); return 1")
            panel = page.js("await new Promise(r => setTimeout(r, 400)); return (document.querySelector('#panel-graph .g-panel') || {}).innerText || ''")
            assert ("Delegation required by its workflow: met" if name == "delegated"
                    else "Delegation required by its workflow: NOT met") in panel, panel
            if SHOTS.name:
                page.shot(SHOTS / f"run-graph-{name}-lead-details-STAND-IN.png")
            page.js(f"location.hash = '#run/{rid}/activity'; return 1")
            lines = page.js("""await until(() => /delegation requirement/.test(document.body.innerText), 30000);
                return [...document.body.innerText.split('\\n')].filter(l => /delegation requirement/.test(l))""",
                            timeout=60)
            want = "requirement met" if name == "delegated" else "requirement NOT met"
            assert len(lines) >= 2 and all(want in x for x in lines), lines
            if SHOTS.name:
                page.js("const e = [...document.querySelectorAll('*')].find(x => x.children.length === 0 && /delegation requirement/.test(x.textContent));"
                        " if (e) e.scrollIntoView({block: 'center'}); return 1")
                time.sleep(0.4)
                page.shot(SHOTS / f"run-activity-{name}-STAND-IN.png")
            assert not page.errors, page.errors
        finally:
            page.quit()


# Under Delegated implementation the requirement applies at every level: the top lead and
# the nested lead are each corrected once, both are met, and the nested helper's change is
# integrated at both levels into the candidate.
def test_a_lead_under_a_lead_is_given_a_share_and_delegates_in_turn(run):
    from harness.ui import run_graph

    d, recs = _records(run, "nested")
    conds = _events(recs, "blueprint_condition")
    top = [c for c in conds if c["role"] == "builder"]
    inner = [c for c in conds if c["role"] == "helper"]
    assert len(top) == 1 and top[0]["met"] and top[0]["corrected"], top
    assert "builder-a--lead-builder" in {h["agent"] for h in top[0]["helpers"]}
    assert len(inner) == 1 and inner[0]["met"] and inner[0]["corrected"], inner
    assert inner[0]["builder_id"].startswith(top[0]["builder_id"] + ".")
    assert {h["agent"] for h in inner[0]["helpers"]} == {"builder-a--lead-builder--builder-helper"}
    # Integrated at both levels: the nested helper into the nested lead, both into the top.
    ints = _events(recs, "delegation_integrated")
    assert {i["agent"] for i in ints} >= {"builder-a--builder-helper", "builder-a--lead-builder",
                                         "builder-a--lead-builder--builder-helper"}, ints
    build = next(e for e in _events(recs, "build") if e["round"] == 1)
    assert "test_paginate.py" in build["files"] and "src/paginate.py" in build["files"]
    assert _events(recs, "ticket_outcome")[-1]["status"] == "awaiting_approval"
    gate = _events(recs, "gate")[-1]
    assert "required_check:delegated_workflow" not in gate["failures"], gate
    # The graph shows all three helpers as having worked, the nested one under its lead.
    g = run_graph.build(d)
    helpers = [n for n in g["nodes"] if n["kind"] == "helper"]
    assert len([n for n in helpers if n["state"] == "completed"]) >= 3, \
        [(n["id"], n["state"], n.get("parent")) for n in helpers]


# A top lead that leaves the lead under it unused does not meet Delegated implementation,
# and the final gate fails the delegated_workflow check.
def test_a_new_plan_requires_a_share_for_the_lead_under_the_lead(run):
    d, recs = _records(run, "nested_unused")
    top = [c for c in _events(recs, "blueprint_condition") if c["role"] == "builder"]
    assert top and not top[0]["met"] and "builder-a--lead-builder" in top[0]["detail"], top
    gate = _events(recs, "gate")[-1]
    assert "required_check:delegated_workflow" in gate["failures"], gate
    plan = json.loads((d / "workflow.json").read_text())["stack"]["plan"]
    # Revision 3 brought the per-level rule; later revisions keep it.
    assert plan["compiler"] >= 3 and plan["delegation_required"]["builder"]["nested"] is True
