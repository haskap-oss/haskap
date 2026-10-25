# tests/planning/test_chosen_workflow_turn.py
# Purpose: Checks that the Task Planner's sandboxed turn can propose the person's own workflows:
#   the host hands each turn the enabled ones, a listed id is planned as saved, an unknown one
#   is said and not replaced.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The turn is a sandboxed `harness spec-turn` child that cannot read the saved workflows. Before
# each turn the UI server saves the person's enabled workflows on the conversation
# (UIState._hand_workflows, spec.custom_set, Session.custom_workflows); the turn lists and
# resolves them from that set (spec._custom_set). These run the real UI server, the real child
# and the pinned Codex runtime against the ChatGPT plan stand-in (tests/support/planner_world.py),
# whose answer proposes a workflow by id; the setup page's team comes from
# custom_workflows.to_parameters and the Proposed plan card says "My workflow". Nothing reaches a
# real provider and no run starts.

from __future__ import annotations

import json

import pytest

from harness.workflow import custom_workflows as cw
from tests.support import signin
from tests.support.browser import CHROME

STAGES = [{"workflow": "prepare", "purpose": "", "agents": {}},
          {"workflow": "implement", "purpose": "", "agents": {}, "builders": 2},
          {"workflow": "independent-review", "purpose": "", "agents": {}}]


# Marks a test slow, toolchain and browser, skipped without a sandbox, Landlock ABI 6, Chrome
# or the pinned Codex runtime.
def _live(test):
    from harness.runtime import confine, sandbox
    from tests.support.plan_standin import needs_codex

    can, why = sandbox.available()
    for mark in (pytest.mark.slow, pytest.mark.toolchain, pytest.mark.browser, needs_codex(),
                 pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
                 pytest.mark.skipif(not can, reason=f"no sandbox here: {why}"),
                 pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")):
        test = mark(test)
    return test


# Provides `plan_ui_for(route)`, the real UI on that plan's stand-ins; stopped after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# Starts the UI on the ChatGPT plan with a saved workflow "My research workflow" (enabled unless
# said) whose ready answer proposes `stack(transcript)` as setup.stack (None: no stack).
# Returns: (ui, the workflow's id).
def _world(plan_ui_for, stack, enabled: bool = True):
    from tests.support.plan_standin import fill
    from tests.support.planner_world import SETUP, human_part, spec_fields
    from tests.support.standin_responses import text

    ui, plan = plan_ui_for("chatgpt")
    state = ui["state"]
    rec = cw.create({"name": "My research workflow", "description": "Research, two builders, review.",
                     "stages": STAGES, "settings": {"web_research": "default",
                                                    "project_context": "default",
                                                    "approval": "required"}},
                    config=state.config, config_path=state.config_path)
    if not enabled:
        cw.set_enabled(rec.id, False)
    first = plan.api.script

    # The planner stand-in: its usual turn, with the stack this test proposes in its ready answer.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "ready" not in (schema.get("properties") or {}):
            return first(body, n)
        said = human_part(body)
        fields = spec_fields(said)
        want = stack(said, rec.id)
        if fields.get("ready") and fields.get("setup") is not None:
            fields = {**fields, "setup": {**SETUP, **({"stack": want} if want else {})}}
        return text(json.dumps(fill(fields, schema)))

    plan.api.script = answer
    return ui, rec.id


# The Proposed plan card of conversation sid in Chrome: its text and its "My workflow" line.
def _card(ui, sid: str, tmp_path) -> dict:
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, ui, f"/#session/{sid}", session=ui["session"])
        return page.js("""const c = await until(() => document.querySelector('.plan-card [data-part=plan-notes]')
              && document.getElementById('plan-details') && document.getElementById('plan-details').closest('.plan-card'), 60000);
            await new Promise(r => setTimeout(r, 1500));
            const m = c.querySelector('[data-part=my-workflow]'), n = c.querySelector('[data-part=plan-notes]');
            return {mine: m ? m.textContent : '', notes: n && !n.hidden ? n.textContent : ''}""")
    finally:
        page.close()


# A new conversation with no workflow chosen: the planner proposes the person's workflow by its
# listed id; the turn (which cannot read the store) resolves it from the set it was handed, the
# card says "My workflow", and the setup's team is the workflow's own (to_parameters).
@_live
def test_a_listed_workflow_the_planner_proposes_is_planned_as_saved(plan_ui_for, tmp_path):
    from tests.support.planner_world import ANSWER, api, open_conversation, send, settle

    ui, wid = _world(plan_ui_for, lambda said, wid: [wid])
    sid = open_conversation(ui)
    settle(ui, sid)
    view = send(ui, sid, ANSWER)
    status, setup = api(ui, "GET", f"/api/setup?session={sid}")
    card = _card(ui, sid, tmp_path)
    assert view["status"] == "ready", view["status"]
    assert view["recommendation"]["custom_workflow"]["id"] == wid, view["recommendation"]
    assert [x.split(" ", 1)[0] for x in view["custom_workflows"]["lines"]] == [wid]
    assert status == 200 and setup["custom_workflow"]["id"] == wid, setup
    want = cw.to_parameters(cw.get(wid), ui["state"].config)
    assert setup["parameters"]["stack"] == want["stack"] and setup["parameters"]["builders"] == 2
    assert card["mine"] == "My workflow: My research workflow", card


# Adjust plan "Use my custom research workflow" on a plan of built-in workflows switches it to the
# person's workflow, as saved.
@_live
def test_adjust_plan_to_my_workflow_switches_to_it(plan_ui_for, tmp_path):
    from tests.support.planner_world import ANSWER, api, open_conversation, send, settle

    ui, wid = _world(plan_ui_for, lambda said, wid: [wid] if "custom research workflow" in said.lower()
                     else None)
    sid = open_conversation(ui)
    settle(ui, sid)
    before = send(ui, sid, ANSWER)["recommendation"]
    status, out = api(ui, "POST", f"/api/session/{sid}/change-task",
                      {"text": "Use my custom research workflow. No pages; raise ValueError.",
                       "request_id": "req-adjust-1"})
    assert status == 202, out
    after = settle(ui, sid)
    card = _card(ui, sid, tmp_path)
    assert "custom_workflow" not in before, before
    assert after["recommendation"]["custom_workflow"]["id"] == wid, after["recommendation"]
    assert card["mine"] == "My workflow: My research workflow", card


# An id the turn was not handed (unknown, or a workflow turned off) is said on the card and the
# built-in workflows are proposed instead: never replaced without a word.
@_live
@pytest.mark.parametrize("which", ["unknown", "turned-off"])
def test_a_workflow_that_cannot_be_used_is_said_not_replaced(plan_ui_for, tmp_path, which):
    from tests.support.planner_world import ANSWER, open_conversation, send, settle

    ui, _wid = _world(plan_ui_for, lambda said, wid: ["cw-0000000000" if which == "unknown" else wid],
                     enabled=which != "turned-off")
    sid = open_conversation(ui)
    settle(ui, sid)
    view = send(ui, sid, ANSWER)
    card = _card(ui, sid, tmp_path)
    assert "custom_workflow" not in view["recommendation"], view["recommendation"]
    assert any("could not be used" in n for n in view["recommendation"]["notes"])
    assert "could not be used" in card["notes"] and not card["mine"], card
