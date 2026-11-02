# tests/ui/test_loop_previews.py
# Purpose: Checks each loop workflow's own graph, and a stacked loop plan's, through the
#   real page in Chrome.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_diagnose_repair_preview.py (_labels, _overlaps, _shot, _states, team),
#   tests/ui/test_loop_compose_previews.py (_labels, _open_graph, _open_setup,
#   _overlaps, _shot, _wait_applied, team), tests/ui/test_process_preview.py
#   (_open_graph, _open_setup, team).
#
# "View graph" on a loop workflow's card draws that workflow's state machine only: one
# card per state of its loop (agent calls with the model the agent's saved profile
# gives, Haskap's checks and measurements), one card per way it ends, an edge per
# declared transition (back edges included, each condition in words), its helpers, and
# what it uses and produces. No state of another workflow is drawn, nothing is faded,
# and every title is readable (contrast at least 4.5).
# No two loop workflows draw the same graph.
# A loop plan (a Build in milestones with its independent review) draws its machine,
# the reviewers and the conditional dependency check inside the verdict, and Haskap's
# final checks and your decision.
# Refine against a rubric added after it composes: the candidate is handed on and only the
# final loop's verdict holds the reviews; an incompatible combination is refused beside
# it, with its reason.
# Connections are simulated (accounts.routes answers from a fixed state, through the
# world fixture of tests/ui/test_stack_ui.py); previews send no model request.
# HASKAP_TEST_SHOTS names a directory for the screenshots (labelled -preview).

from __future__ import annotations

import json
import time

import pytest

from harness.loop.spec import LoopSpec
from harness.runtime import agent_profiles as ap
from harness.workflow import blueprints as bp
from tests.ui.test_blueprint_previews import SHOTS, _graph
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

LOOPS = ["evidence-research", "computational-research", "diagnose-repair",
         "measured-optimization", "long-horizon", "quality-refinement"]


# The shared world of test_stack_ui with the lead researcher and research helper saved
# on Claude Sonnet and the Evaluator on Claude Opus, both through Claude Code.
@pytest.fixture
def team(world):  # noqa: F811 - the shared world of test_stack_ui
    # The builders are on the ChatGPT plan and the research lead on Claude, so
    # this Claude Evaluator is on another family only where it judges builders;
    # that rule is checked at Start, not by a preview.
    for pid, s in {"lead-researcher": SONNET, "research-helper": SONNET,
                   "evaluator": {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
                   }.items():
        ap.save(pid, s, [])
    return world


# Saves the opening view of the graph as shown (name, -preview), and on a desktop the
# whole graph in full screen too (-overview-preview); does nothing when
# HASKAP_TEST_SHOTS is unset.
def _shot(page, name):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.5)
    page.shot(SHOTS / name)
    if "phone" in name:
        return
    page.js("const b = document.querySelector('#plan-graph-host button[id$=\"graph-full\"]');"
            " if (b) b.click(); return 1")
    time.sleep(0.7)
    page.shot(SHOTS / name.replace("-preview.png", "-overview-preview.png"))
    page.js("const b = document.querySelector('#plan-graph-host button[id$=\"graph-full\"]');"
            " if (b) b.click(); return 1")
    time.sleep(0.4)


# Every edge label as drawn in the plan preview.
# Returns: a list of dicts with text (without the tooltip), tip (the tooltip) and the
# label's screen box x0, y0, x1, y1.
def _labels(page) -> list[dict]:
    return page.js("""return [...document.querySelectorAll('#plan-graph-host text.g-elabel')].map(t => {
        const r = t.getBoundingClientRect(), tip = t.querySelector('title');
        return {text: t.textContent.replace(tip ? tip.textContent : '\u0000', ''),
                tip: tip ? tip.textContent : '', x0: r.left, y0: r.top, x1: r.right, y1: r.bottom}; })""")


# Returns the pairs of label texts whose screen boxes overlap by more than half a pixel.
def _overlaps(labels: list[dict]) -> list[tuple[str, str]]:
    out = []
    for i, a in enumerate(labels):
        for b in labels[i + 1:]:
            if a["x0"] < b["x1"] - 0.5 and b["x0"] < a["x1"] - 0.5 \
                    and a["y0"] < b["y1"] - 0.5 and b["y0"] < a["y1"] - 0.5:
                out.append((a["text"], b["text"]))
    return out


# The graph node ids of every step of blueprint bid's loop its workflow view draws (not its
# endings, final verdict or stall diagnosis: harness.ui.workflow_view).
def _states(bid: str) -> set[str]:
    from harness.ui import workflow_view

    spec: LoopSpec = bp.blueprint(bid).loop
    return {f"state:{bid}:{s}" for s in workflow_view._moves(spec, workflow_view._kinds(spec))[0]}


# Tells whether blueprint bid's final verdict can send the work back (its view then uses
# Revision instructions, as Build does).
def _revises(bid: str) -> bool:
    from harness.ui import workflow_view

    spec: LoopSpec = bp.blueprint(bid).loop
    return bool(workflow_view._moves(spec, workflow_view._kinds(spec))[2])


# Each loop workflow's preview draws only its own states, inputs, outputs and declared
# transitions with short, non-overlapping edge labels and readable titles, and no two
# workflows draw the same graph.
# In Chrome at desktop and phone sizes on the Workflows page; no model request is sent.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_each_loop_workflow_draws_only_its_own_state_machine_readably(team, tmp_path, size):
    page = _page(team, tmp_path, size, "/#workflows")
    seen: dict[str, frozenset] = {}
    try:
        page.js("await until(() => document.getElementById('workflow-cards'), 30000); return 1")
        for bid in LOOPS:
            b = bp.blueprint(bid)
            page.js(f"document.getElementById('graph-{bid}').click(); return 1")
            page.js(f"""await until(() => document.getElementById('plan-graph-title').textContent === {json.dumps(b.name)}
                && document.querySelector('#plan-graph-host .g-node[data-node]'), 30000); return 1""",
                    timeout=60)
            g = _graph(page)
            g["cond"] = {i: True for i in page.js("return [...document.querySelectorAll('#plan-graph-host .g-node.g-cond')]"
                                                 ".map(n => n.dataset.node)")}
            drawn = set(g["ids"])
            states = {i for i in drawn if i.startswith("state:") and i.count(":") == 2}
            assert states == _states(bid), (bid, states ^ _states(bid))
            # Nothing of any other workflow, and no engine stage of the build pipeline.
            assert not {i for i in drawn if i.startswith(("step:", "agent:"))}, (bid, drawn)
            others = {i for i in drawn if i.startswith("state:") and not i.startswith(f"state:{bid}:")}
            assert not others, (bid, others)
            assert {i for i in drawn if i.startswith("io:")} == (
                {f"io:in:{p.artifact}" for p in b.inputs} | {f"io:out:{p.artifact}" for p in b.outputs}
                | ({"io:in:revision"} if _revises(bid) else set()))
            # Every declared move between two drawn steps is an edge (a revision when it goes
            # back), and no other: only a conditional step's way back to the step it came from
            # is said by its way in.
            pairs = {(e.split("->")[0].split(":", 1)[1], e.split("->")[1]) for e in g["edges"]
                     if e.split(":", 1)[0] in ("handoff", "revision")}
            steps = _states(bid)
            want = {(f"state:{bid}:{a}", f"state:{bid}:{z}") for a, z, _ in b.loop.edges()
                    if f"state:{bid}:{a}" in steps and f"state:{bid}:{z}" in steps}
            inner = {p for p in pairs if p[0] in steps and p[1] in steps}
            assert inner <= want, (bid, inner - want)
            missing = want - inner
            assert all(g["cond"].get(a) for a, _z in missing), (bid, missing)
            if any(st.action == "fanout" for st in b.loop.states.values()):
                assert any(e.startswith("delegation:") for e in g["edges"]), bid
            for r in g["read"]:
                assert r["state"] == "planned" and r["op"] >= 0.99, (bid, r)
                assert r["contrast"] >= 4.5, (bid, r)
                assert r["px"] >= (9 if size == "phone" else 11), (bid, r)
            labels = _labels(page)
            # Words only on the revisions (in plain words) and a required helper's line, never
            # printed over one another.
            assert labels and not _overlaps(labels), (bid, _overlaps(labels))
            assert all((": back to " in x["text"] or x["text"] == "Required") and len(x["text"]) <= 64
                       for x in labels), (bid, [x["text"] for x in labels])
            # What it produces, each from its steps' way out.
            outs = {f"io:out:{p.artifact}" for p in b.outputs}
            assert all(any(e.endswith("->" + o) for e in g["edges"]) for o in outs), (bid, g["edges"])
            seen[bid] = frozenset(drawn)
            _shot(page, f"loop-{bid}-{size}-preview.png")
            page.js("document.getElementById('plan-graph-close').click(); return 1")
        assert len(set(seen.values())) == len(seen)
        assert _model_requests(team) == ZERO
    finally:
        page.quit()


# Creates a setup session whose recommendation is stack (with delegation) and opens its
# setup page once the stack is applied.
# Returns: (session id, page); the caller quits the page.
def _open_setup(team, tmp_path, size, stack):
    sid = _task(team, {"stack": stack, "delegation": True,
                       "explanation": "Build it in milestones."})
    page = _page(team, tmp_path, size, f"/#setup/{sid}")
    _wait_applied(page, stack)
    return sid, page


# Waits up to 90 seconds until the stack editor shows exactly the workflows of stack, in order
# (a part of a workflow, such as Haskap's independent reviews, has no row), and is in the
# applied state.
def _wait_applied(page, stack):
    from harness.workflow import blueprints as bp

    shown = [x for x in stack if not bp.hidden_part(x)]
    page.js(f"""await until(() => JSON.stringify([...document.querySelectorAll('#stack-editor .stack-row')]
        .map(r => r.dataset.component)) === {json.dumps(json.dumps(shown, separators=(",", ":")))}
        && document.querySelector('#stack-editor[data-state=applied]'), 90000); return 1""",
            timeout=120)


# Opens the setup page's plan graph preview and waits for its first card.
# Returns: what the preview draws, from test_blueprint_previews._graph.
def _open_graph(page):
    page.js("document.getElementById('view-plan-graph').click(); return 1")
    page.js("await until(() => document.querySelector('#plan-graph-host .g-node[data-node]'), 30000);"
            " return 1", timeout=60)
    return _graph(page)


# A Build in milestones with independent review draws its steps, Haskap's review card with the
# reviewers and the dependency check marked conditional ("If deps changed") under it, Haskap's
# final checks and your decision, and no coordinator.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_loop_plan_draws_its_verdict_with_the_conditional_dependency_check(team, tmp_path, size):
    stack = ["long-horizon", "independent-review"]
    _sid, page = _open_setup(team, tmp_path, size, stack)
    try:
        g = _open_graph(page)
        drawn = set(g["ids"])
        states = {i for i in drawn if i.startswith("state:") and i.count(":") == 2}
        assert states == _states("long-horizon"), states
        assert {"step:ticket", "step:gate", "step:approve"} <= drawn
        assert {"agent:security-reviewer", "agent:design-reviewer", "agent:dependency-check"} <= drawn
        # A loop has no coordinator (its verdict chooses): not drawn.
        assert "agent:coordinator" not in drawn, drawn
        dep = page.js("""return document.querySelector('#plan-graph-host .g-node[data-node="agent:dependency-check"]').textContent""")
        assert "If deps chang" in dep, dep          # its card tag (cut to fit; whole on the edge)
        # One of Haskap's reviews, under its review card; the steps' ways out go into that card.
        assert "delegation:verdict:reviews->agent:dependency-check" in g["edges"], g["edges"]
        frm = {e.split("->")[0].split(":", 1)[1] for e in g["edges"] if e.endswith("->verdict:reviews")}
        assert "state:long-horizon:checkpoint" in frm and all(x.startswith("state:long-horizon:") for x in frm), frm
        labels = _labels(page)
        assert not _overlaps(labels), _overlaps(labels)
        for r in g["read"]:
            assert r["op"] >= 0.99 and r["contrast"] >= 4.5, r
        _shot(page, f"loop-plan-{size}-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()


# Refine against a rubric added after Build in milestones receives its candidate, the groups
# switch folds and unfolds both workflows, and the reviews sit inside Quality
# refinement's final verdict only.
@pytest.mark.parametrize("size", ["desktop"])
def test_a_composed_plan_hands_the_candidate_on_and_reviews_the_final_loop_only(team, tmp_path, size):
    stack = ["long-horizon", "independent-review"]
    sid, page = _open_setup(team, tmp_path, size, stack)
    try:
        page.js("const s = document.getElementById('stack-add-select'); s.value = 'quality-refinement';"
                " document.getElementById('stack-add').click(); return 1")
        composed = ["long-horizon", "quality-refinement", "independent-review"]
        _wait_applied(page, composed)
        assert page.js(f"return setupCache.get('{sid}').choice.stack") == composed
        g = _open_graph(page)
        # Every step first: both machines drawn. Each workflow is a
        # group the one switch folds into one card, and shows whole again.
        drawn = set(g["ids"])
        assert _states("long-horizon") | _states("quality-refinement") <= drawn
        assert not [i for i in drawn if i.startswith("group:")], drawn
        page.js("document.querySelector('#plan-graph-host [id$=graph-groups]').click(); return 1")
        folded = set(_graph(page)["ids"])
        assert {"group:long-horizon", "group:quality-refinement"} <= folded, folded
        assert not (_states("long-horizon") | _states("quality-refinement")) & folded, folded
        page.js("document.querySelector('#plan-graph-host [id$=graph-groups]').click(); return 1")
        g = _graph(page)
        assert set(g["ids"]) == drawn
        # Build in milestones's candidate into Refine against a rubric's input card
        # (its "Uses" column, where its workflow draws it), and on to its start.
        assert "handoff:state:long-horizon:checkpoint->io:quality-refinement:in:candidate" in g["edges"]
        assert "handoff:io:quality-refinement:in:candidate->state:quality-refinement:produce" in g["edges"]
        # The reviews and the dependency check inside Refine against a rubric's final
        # verdict only: one line into the open verdict, from its verdict states.
        into = [e for e in g["edges"] if e.endswith("->group:verdict")]
        assert into and all(e.split(":", 1)[1].startswith("state:quality-refinement:") for e in into), into
        assert {"agent:security-reviewer", "agent:design-reviewer", "agent:dependency-check"} <= drawn
        labels = _labels(page)
        card = page.js("return document.querySelector('#plan-graph-host .g-node[data-node=\"io:quality-refinement:in:candidate\"]').textContent")
        assert card.startswith("Candidate") and "From Build in milestones" in card, card
        assert not _overlaps(labels), _overlaps(labels)
        row = page.js("return [...document.querySelectorAll('#plan-graph-host text')].map(t => t.textContent)"
                      ".find(t => /final verdict/.test(t)) || ''")
        assert row == "Inside Refine against a rubric's final verdict", row
        for r in g["read"]:
            assert r["op"] >= 0.99 and r["contrast"] >= 4.5, r
        _shot(page, f"loop-composed-{size}-preview.png")
        if SHOTS.name and size == "desktop":
            # The hand-off and the final verdict's row, panned down to.
            for _ in range(5):
                page.js("const b = document.querySelector('#plan-graph-host [data-part=graph-more-down]');"
                        " if (b && !b.hidden) b.click(); return 1")
                time.sleep(0.3)
            page.shot(SHOTS / "loop-composed-verdict-desktop-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()


# Adding Research from sources before Refine against a rubric is refused beside Quality
# refinement with the reason, the plan graph is disabled and the stack is not changed.
@pytest.mark.parametrize("size", ["desktop"])
def test_an_incompatible_loop_is_refused_beside_it_with_its_reason(team, tmp_path, size):
    from tests.ui.test_stack_ui import _rows

    stack = ["quality-refinement", "independent-review"]
    sid, page = _open_setup(team, tmp_path, size, stack)
    try:
        page.js("const s = document.getElementById('stack-add-select'); s.value = 'evidence-research';"
                " document.getElementById('stack-add').click(); return 1")
        page.js("await until(() => document.querySelector('#stack-editor[data-state=invalid]'), 30000);"
                " return 1", timeout=60)
        bad = {r["id"]: r["why"] for r in _rows(page) if r["bad"]}
        assert list(bad) == ["quality-refinement"], bad
        assert bad["quality-refinement"].startswith(
            "Refine against a rubric cannot follow Research from sources in one run"), bad
        assert page.js("return document.getElementById('view-plan-graph').disabled") is True
        assert page.js(f"return setupCache.get('{sid}').choice.stack") == stack
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('stack-editor').scrollIntoView({block: 'start'}); return 1")
            time.sleep(0.4)
            page.shot(SHOTS / f"loop-incompatible-refused-{size}-preview.png")
        assert _model_requests(team) == ZERO
    finally:
        page.quit()
