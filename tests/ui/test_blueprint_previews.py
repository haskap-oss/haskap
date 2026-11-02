# tests/ui/test_blueprint_previews.py
# Purpose: Checks, through the real page in a real Chrome, that each workflow
#   blueprint's graph draws only that workflow and that a stacked plan's graph is the
#   compiled plan.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_diagnose_repair_preview.py (_graph),
#   tests/ui/test_loop_compose_previews.py (SHOTS), tests/ui/test_loop_previews.py
#   (SHOTS, _graph), tests/ui/test_process_preview.py (SHOTS, _graph).
#
# "View graph" on a Library card draws that workflow only: its own stages, its agents (a
# lead and the helpers it must delegate to), the models their saved profiles give, and
# its boundaries (what it uses and produces).
# No other workflow's stages are drawn; Haskap's shared gates are named on the boundary
# and in the header, never drawn as its stages; every planned card is at full opacity
# with a readable title size and contrast.
# No two blueprints draw the same graph.
# The stacked plan (the setup page's graph) is the compiled plan: the plan reaches the
# builder as a named hand-off, and the header lists the hand-offs and Haskap's gates.
# The setup page's Start button is disabled, with the reason, when a required helper has
# no model, and composing a delegated workflow turns delegation on.
# Connections are simulated (accounts.routes answers from a fixed state, from the shared
# world of tests/ui/test_stack_ui.py); previews send no model request (its counters stay
# at zero).
# HASKAP_TEST_SHOTS names a directory for the screenshots (labelled PREVIEW).

from __future__ import annotations

import json
import time

import pytest

from harness.runtime import agent_profiles as ap
from harness.workflow import blueprints as bp
from tests.support.shots import shots_folder
from tests.ui.test_stack_ui import (  # noqa: F401 - the shared world and its counters
    GPT,
    SONNET,
    ZERO,
    _model_requests,
    _page,
    _task,
    world,
)

pytestmark = pytest.mark.browser

SHOTS = shots_folder("blueprint-previews")

# What each blueprint's own graph holds: its agents (by profile kind) and
# its boundaries. Nothing else.
EXPECTED = {
    # A workflow with options is drawn with every option on, each option's cards dashed
    # (blueprints.OPTIONS): Use helpers' helpers, Write tests first's test engineer, the
    # appearance check's visual inspector and its findings.
    "prepare": ({"agent:research", "agent:research--research-helper"},
                {"io:in:task", "io:out:plan"}),
    # The Documentation role, after each build.
    "implement": ({"agent:test-engineer", "agent:builder-a", "agent:builder-a--builder-helper",
                   "agent:documentation"},
                  {"io:in:task", "io:in:optional", "io:in:revision", "io:out:candidate"}),
    "implement-collaborate": ({"agent:builder-a", "agent:builder-a--builder-helper", "agent:documentation"},
                              {"io:in:task", "io:in:optional", "io:in:revision", "io:out:candidate"}),
    "implement-compete": ({"agent:builder-a", "agent:builder-b", "agent:documentation"},
                          {"io:in:task", "io:in:optional", "io:in:revision", "io:out:candidate"}),
    "browser-validation": ({"agent:browser-acceptance", "agent:visual-inspector"},
                           {"io:in:candidate", "io:in:task", "io:out:browser-results",
                            "io:out:visual-findings"}),
    "independent-review": ({"agent:security-reviewer", "agent:design-reviewer", "agent:coordinator"},
                           {"io:in:candidate", "io:in:task", "io:in:optional",
                            "io:out:verdict", "io:out:revision"}),
}


# Takes a screenshot named `name` when HASKAP_TEST_SHOTS is set; does nothing otherwise.
# A phone shot keeps the opening view; a desktop shot toggles the graph to full screen
# for the picture and back afterwards.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if "phone" in name:
        # A phone keeps the opening view: readable, panned by hand.
        time.sleep(0.5)
        page.shot(SHOTS / name)
        return
    # The whole graph in view, full screen (the readability checks ran on the
    # opening view); full screen is left again after the picture.
    page.js("const b = document.querySelector('#plan-graph-host button[id$=\"graph-full\"]');"
            " if (b) b.click(); return 1")
    time.sleep(0.7)
    page.shot(SHOTS / name)
    page.js("const b = document.querySelector('#plan-graph-host button[id$=\"graph-full\"]');"
            " if (b) b.click(); return 1")


# Reads the open graph preview: its title, drawn node ids, edges, the gates, delegation
# and plan-shape texts, and each card's state, combined opacity, title contrast and
# title height.
# Returns: the dict returned by the page's script.
def _graph(page) -> dict:
    return page.js("""await new Promise(r => setTimeout(r, 400));
        const host = document.getElementById('plan-graph-host');
        // A translucent fill is seen over the page behind the canvas.
        const rgba = c => { const m = (c.match(/[0-9.]+/g) || ['255', '255', '255']).map(Number); return [m[0], m[1], m[2], m.length > 3 ? m[3] : 1]; };
        const under = rgba(getComputedStyle(document.querySelector('#plan-graph-dialog .plan-box')).backgroundColor);
        const solid = c => { const [r, g, b, a] = rgba(c); return [r, g, b].map((v, i) => v * a + under[i] * (1 - a)); };
        const lum = c => { const m = solid(c).map(v => v / 255)
          .map(v => v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
          return 0.2126 * m[0] + 0.7152 * m[1] + 0.0722 * m[2]; };
        const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
        const nodes = [...host.querySelectorAll('.g-node[data-node]')];
        const read = nodes.map(n => {
          const t = n.querySelector('.g-title'), card = n.querySelector('.g-card');
          // Opacity of the card and everything above it, up to the canvas.
          let op = 1; for (let e = n; e && e !== host; e = e.parentElement) op *= +getComputedStyle(e).opacity;
          const px = t ? t.getBoundingClientRect().height : 0;
          return {id: n.dataset.node, state: n.dataset.state, op,
            contrast: t && card ? ratio(getComputedStyle(t).fill, getComputedStyle(card).fill) : 0, px};
        });
        return {title: document.getElementById('plan-graph-title').textContent,
          ids: nodes.map(n => n.dataset.node), read,
          gates: (document.querySelector('#plan-graph-dialog [data-part=plan-gates]') || {}).textContent || '',
          deleg: (document.querySelector('#plan-graph-dialog [data-part=plan-delegation]') || {}).textContent || '',
          summary: (document.querySelector('#plan-graph-dialog [data-part=plan-shape] summary') || {}).textContent || '',
          edges: [...host.querySelectorAll('[data-edge]')].map(e => e.dataset.edge)}""", timeout=60)


# The shared test_stack_ui world with lead and helper profiles saved, each helper on a
# model other than its lead's.
# A builder's helper stays in the builder's model family, so the Claude reviewers stay
# independent of every author of the candidate.
@pytest.fixture
def leads(world):  # noqa: F811 - the shared world of test_stack_ui
    for pid, s in {"lead-researcher": SONNET, "research-helper": GPT,
                   "lead-builder": GPT,
                   "builder-helper": {"route": "chatgpt", "model": "openai/gpt-6-luna"}}.items():
        ap.save(pid, s, [])
    return world


# Every non-loop blueprint's card opens a graph of only its own agents and boundaries,
# names Haskap's gates for its kind of run, draws readable full-strength cards and
# required delegation, and differs from every other blueprint's graph.
# In Chrome, desktop and phone sizes; no model request is sent.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_each_blueprint_draws_only_its_own_workflow_readably(leads, tmp_path, size):
    from harness.workflow import builtin_workflows

    page = _page(leads, tmp_path, size, "/#workflows")
    seen: dict[str, frozenset] = {}
    try:
        cards = page.js("""await until(() => document.getElementById('workflow-cards'), 30000);
            return [...document.querySelectorAll('[data-part=workflow-card]')].map(c => ({id: c.id,
              graph: !!c.querySelector('button[id^=graph-]')}))""")
        # Every workflow has its card (Design a CAD part, made agent by agent, beside the blueprints),
        # and every card its graph button.
        assert sorted(c["id"] for c in cards) == sorted(
            f"wcard-{x}" for x in [*bp.selectable(), *builtin_workflows.listing()]), cards
        assert all(c["graph"] for c in cards), cards
        for bid in bp.selectable():
            b = bp.blueprint(bid)
            if b.loop is not None:
                continue      # a loop workflow's own graph: tests/ui/test_loop_previews.py
            page.js(f"document.getElementById('graph-{bid}').click(); return 1")
            page.js(f"""await until(() => document.getElementById('plan-graph-title').textContent === {json.dumps(b.name)}
                && document.querySelector('#plan-graph-host .g-node[data-node]'), 30000); return 1""",
                    timeout=60)
            g = _graph(page)
            agents, io = EXPECTED[bid]
            drawn = set(g["ids"])
            assert {i for i in drawn if i.startswith("agent:")} == agents, (bid, drawn)
            assert {i for i in drawn if i.startswith("io:")} == io, (bid, drawn)
            # No stage of any other workflow, and none of Haskap's gates as its own stages
            # (an application start inside a browser workflow is the one it runs on).
            steps = {i for i in drawn if i.startswith("step:")}
            assert steps <= {"step:app"}, (bid, steps)
            assert ("step:app" in steps) == ("app" in b.steps and "investigate" in b.workflows), bid
            # Haskap's gates are named around it, for the kind of run it takes part in.
            assert "Haskap around it" in g["gates"] and "Task checked" in g["gates"], g["gates"]
            assert ("Final checks" in g["gates"]) == ("build" in b.workflows), (bid, g["gates"])
            assert ("Report written" in g["gates"]) == ("investigate" in b.workflows), bid
            # The independent reviews are Haskap's around every workflow that makes a change.
            assert ("Independent reviews" in g["gates"]) == any(
                "independent-review" in group for group in b.requires), (bid, g["gates"])
            # Each option's cards are dashed: they run only with it.
            dashed = set(page.js("return [...document.querySelectorAll('#plan-graph-host .g-node.g-cond[data-node]')]"
                                 ".map(n => n.dataset.node)"))
            want = {"prepare": {"agent:research--research-helper"},
                    "implement": {"agent:test-engineer", "agent:builder-a--builder-helper",
                                  "agent:documentation"},
                    "implement-collaborate": {"agent:documentation"},
                    "implement-compete": {"agent:documentation"},
                    "browser-validation": {"agent:visual-inspector"},
                    "independent-review": set()}[bid]
            assert want <= dashed, (bid, dashed)
            # Every planned card at full strength, its title readable.
            for r in g["read"]:
                assert r["state"] == "planned" and r["op"] >= 0.99, (bid, r)
                assert r["contrast"] >= 4.5, (bid, r)
                assert r["px"] >= (9 if size == "phone" else 11), (bid, r)
            # Delegated workflows say their delegation is required, and draw it.
            if b.delegation is not None:
                assert "Delegation required" in g["deleg"] and "Delegation required" in g["summary"], bid
                assert any(e.startswith("delegation:") for e in g["edges"]), bid
            seen[bid] = frozenset(drawn)
            _shot(page, f"blueprint-{bid}-{size}-PREVIEW.png")
            page.js("document.getElementById('plan-graph-close').click(); return 1")
        # Distinct workflows draw distinct graphs.
        assert len(set(seen.values())) == len(seen), seen
        assert _model_requests(leads) == ZERO
    finally:
        page.quit()


# A six-workflow stacked plan's graph draws every role, the required helpers and
# Haskap's gates, has no boundary nodes or cannot-start marks, and shows the
# research-to-builder hand-off and its wiring text.
@pytest.mark.parametrize("size", ["desktop"])
def test_the_stacked_plan_graph_is_the_compiled_plan(leads, tmp_path, size):
    stack = ["prepare-delegated", "test-design", "implement-delegated", "browser-validation",
             "browser-screenshots", "independent-review"]
    # The rows the Workflow box shows: the workflows (an option's part is a check box).
    rows = ["prepare-delegated", "implement-delegated", "browser-validation", "independent-review"]
    sid = _task(leads, {"stack": stack, "delegation": True,
                        "explanation": "Delegated research, tests first, a Lead Builder, checks."})
    page = _page(leads, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js(f"""await until(() => JSON.stringify([...document.querySelectorAll('#stack-editor .stack-row')]
            .map(r => r.dataset.component)) === {json.dumps(json.dumps(rows, separators=(",", ":")))}
            && document.querySelector('#stack-editor[data-state=applied]'), 90000); return 1""", timeout=120)
        page.js("document.getElementById('view-plan-graph').click(); return 1")
        page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000); return 1",
                timeout=60)
        g = _graph(page)
        drawn = set(g["ids"])
        # Every role of every workflow, the helpers each delegated one requires,
        # and Haskap's gates once each.
        assert {"agent:research", "agent:research--research-helper", "agent:test-engineer",
                "agent:builder-a", "agent:builder-a--builder-helper", "agent:browser-acceptance",
                "agent:visual-inspector", "agent:security-reviewer", "agent:design-reviewer",
                "agent:coordinator"} <= drawn, drawn
        assert {"step:ticket", "step:checks", "step:gate", "step:approve"} <= drawn
        assert not any(i.startswith("io:") for i in drawn), "a stack hands off inside itself"
        for r in g["read"]:
            assert r["op"] >= 0.99 and r["contrast"] >= 4.5, r
        # The plan as set can start: nothing on it says otherwise.
        assert not page.js("return document.querySelectorAll('#plan-graph-host .g-cannot').length")
        assert "handoff:agent:research->agent:builder-a" in g["edges"]
        wiring = page.js("return document.querySelector('#plan-graph-dialog [data-part=plan-wiring]').textContent")
        assert "Plan a change → Plan → Build" \
            in wiring
        assert "Write tests first → Acceptance tests →" in wiring
        _shot(page, f"stacked-plan-{size}-PREVIEW.png")
        assert _model_requests(leads) == ZERO
    finally:
        page.quit()


# Returns the component ids of the stack editor's rows, in page order.
def _rows(page):
    return page.js("return [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component)")


# Waits until the stack editor shows exactly `ids`, is applied, and its agent tree is
# drawn and not busy, then waits 600 ms more.
def _settled(page, ids, timeout=90000):
    page.js(f"""await until(() => JSON.stringify([...document.querySelectorAll('#stack-editor .stack-row')]
        .map(r => r.dataset.component)) === {json.dumps(json.dumps(ids, separators=(",", ":")))}
        && document.querySelector('#stack-editor[data-state=applied]') && document.querySelector('ul.agent-tree')
        && !document.querySelector('ul.agent-tree[aria-busy=true]'), {timeout});
        await new Promise(r => setTimeout(r, 600)); return 1""", timeout=timeout / 1000 + 30)


# Choosing Build's How builders work = As a team on the setup page (the stack then holds the
# collaborating part) turns delegation on, says so in the stack notes, shows no "turn delegation
# on" refusal, and leaves Start enabled.
def test_composing_a_delegated_workflow_turns_delegation_on_and_says_so(leads, tmp_path):
    sid = _task(leads, {"stack": ["prepare", "implement", "independent-review"],
                        "delegation": False, "explanation": "One builder."})
    page = _page(leads, tmp_path, "desktop", f"/#setup/{sid}")
    try:
        _settled(page, ["prepare", "implement", "independent-review"])
        page.js("const e = document.querySelector('#stack-implement select[data-option=builders]');"
                " e.value = 'team'; e.dispatchEvent(new Event('change', {bubbles: true})); return 1")
        _settled(page, ["prepare", "implement-collaborate", "independent-review"])
        assert page.js(f"return setupCache.get('{sid}').choice.stack") == [
            "prepare", "implement-collaborate", "independent-review"]
        page.js("await until(() => !document.getElementById('start').disabled"
                " || document.getElementById('start-blocked').textContent, 60000); return 1", timeout=90)
        got = page.js(f"""return {{notes: (document.querySelector('[data-part=stack-notes]') || {{}}).innerText || '',
            blocked: document.getElementById('start-blocked').textContent,
            disabled: document.getElementById('start').disabled,
            enabled: !!((setupCache.get('{sid}').params || {{}}).delegation || {{}}).enabled,
            text: document.getElementById('chat').innerText}}""")
        assert "delegation is on for this run" in got["notes"], got["notes"]
        assert "turn delegation on" not in got["text"].lower(), got["text"][-2000:]
        assert got["enabled"] and not got["disabled"] and not got["blocked"], got
        assert _model_requests(leads) == ZERO
    finally:
        page.quit()


# With the builder helper's profile cleared, Start is disabled and its visible, linked
# explanation names Builder helper and Build.
def test_start_says_why_when_a_required_helper_has_no_model(leads, tmp_path):
    from harness.runtime import agent_profiles as ap

    ap.clear("builder-helper")
    sid = _task(leads, {"delegation": True,
                        "stack": ["prepare", "implement-delegated", "independent-review"],
                        "explanation": "A Lead Builder with a helper."})
    page = _page(leads, tmp_path, "desktop", f"/#setup/{sid}")
    try:
        _settled(page, ["prepare", "implement-delegated", "independent-review"])
        got = page.js("""await until(() => document.getElementById('start-blocked').textContent, 60000);
            return {blocked: document.getElementById('start-blocked').textContent,
              hidden: document.getElementById('start-blocked').hidden,
              disabled: document.getElementById('start').disabled,
              described: document.getElementById('start').getAttribute('aria-describedby')}""",
                      timeout=90)
        assert got["disabled"] and not got["hidden"] and got["described"] == "start-blocked", got
        assert "Builder helper" in got["blocked"] and "Build" in got["blocked"], got
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('start').scrollIntoView({block: 'center'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / "start-blocked-required-helper-PREVIEW.png")
        assert _model_requests(leads) == ZERO
    finally:
        page.quit()
