# tests/journeys/test_journey_graph.py
# Purpose: Checks the Graph view of a real run whose nested helpers work at the same
#   time, while they work and after the run.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run uses the nested_leads team and scripted agents of tests/support/journeys.py,
# through the real UI, the real `harness run` child, the real delegation tree
# and, for the Claude subscription, the real pinned Claude Code; only the
# providers are stand-ins on 127.0.0.1. The Lead Researcher (OpenAI API) asks two
# helpers at once: a nested lead on the Claude subscription, which asks a
# depth-two helper of its own (here on the GLM Coding Plan) and waits for it,
# and a helper on the Anthropic API. The depth-two helper is moved off the Kimi
# Platform because, with the Anthropic helper held in flight, a third API
# reservation in the research stage would not fit its allowance and the run
# would pause there. The stand-ins hold the first request of the two innermost
# helpers until the test has looked, so four agents work at once. The graph is
# read then, from the page and from GET /api/run/<id>/graph, and again after the
# run. The test writes nothing: the graph shows what the run recorded.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json
import threading
import time
import urllib.request

import pytest

from harness.runtime import confine
from harness.ui import reader
from tests.journeys.test_ui_journey import CAN, WHY
from tests.support import journeys, probes, signin
from tests.support.browser import CHROME, Page
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import JourneyWorld, Scripted, shot

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, pytest.mark.browser, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]


# Fetches GET /api/run/<run_id>/graph with the world's signed-in session.
# Returns: The decoded graph.
def _graph(w, run_id: str) -> dict:
    req = urllib.request.Request(f"{w.base}/api/run/{run_id}/graph",
                                 headers=signin.headers(w.ui["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# Returns: (the depth-two helper's name under the nested lead, the Lead Researcher's
#   Anthropic helper's name).
def _held(roster) -> tuple[str, str]:
    names = [name for name, _m, _s in roster.actors]
    return (next(n for n in names if n.startswith("research.claude.")), "research.anthropic")


# Wraps the first scripted step of each held helper so that it records the helper in
# entered and waits up to 240 seconds for gate.
# Side effects: Changes the roster's steps in place.
def _hold(roster, held_names, gate: threading.Event, entered: set) -> None:
    for _name, _match, steps in roster.actors:
        if _name not in held_names:
            continue
        first = steps[0]

        # Marks the helper as in flight, waits for gate, then answers with the original
        # first step.
        def held(s, first=first, name=_name):
            entered.add(name)
            gate.wait(240)
            return first(s) if callable(first) else first
        steps[0] = held


# Returns: A setup edit that applies the nested_leads team and puts the depth-two helper
#   on the GLM Coding Plan.
def _team(held_names):
    # Applies journeys.nested_agents and sets the held helper's chain to the GLM Coding
    # Plan.
    def edit(p: dict) -> None:
        journeys.nested_agents(p)
        p["agents"][held_names[0]]["chain"] = [dict(journeys.GLM_PLAN)]
    return edit


# Returns: The graph's helper nodes keyed by agent name.
def _helpers_by_agent(g: dict) -> dict:
    return {n["agent"]: n for n in g["nodes"] if n["kind"] == "helper" and n["id"].startswith("helper:")}


# Opens the run's Graph tab in Chrome at the given size (fitted on a desktop) and takes
# a screenshot.
# Returns: {"drawn": node id to drawn state, "active": ids that highlighted edges lead
#   to}.
# Errors: AssertionError when the page logged errors.
def _look(w, run_id: str, tmp_path, name: str, size) -> dict:
    page = Page(tmp_path / f"chrome-{name}", width=size[0], height=size[1])
    try:
        signin.open_signed_in(page, w.ui, f"/#run/{run_id}/graph")
        page.js("await until(() => document.querySelector('#panel-graph .g-node[data-node]'), 60000);"
                " await document.fonts.ready; return 1", timeout=90)
        # The whole graph on a desktop; a phone keeps its first view, on the work going on.
        page.js(("document.getElementById('graph-fit').click();" if size[0] > 640 else "")
                + " document.querySelector('#tab-graph').scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 400)); return 1")
        drawn = page.js("""return Object.fromEntries([...document.querySelectorAll('#panel-graph .g-node[data-node]')]
            .map(e => [e.dataset.node, e.dataset.state]))""")
        active = page.js("return [...document.querySelectorAll('#panel-graph path.g-edge.e-active')].map(p => p.dataset.to)")
        shot(page, name)
        assert page.errors == [], page.errors
        return {"drawn": drawn, "active": active}
    finally:
        page.close()


# Module-scoped fixture: starts the run, waits until both held helpers and the nested
# lead read working in the graph, captures the graph and both page sizes, then releases
# them and waits for the run's end.
# Returns: The world, run ids and directories, the graph during and after, the page
#   results, the held names and the definition.
# Errors: AssertionError with the graph and the request transcript when the helpers are
#   not seen working together within 300 seconds.
@pytest.fixture(scope="module")
def journey(tmp_path_factory):
    root = tmp_path_factory.mktemp("graph-journey")
    script = Scripted()
    roster = journeys.nested_helpers(script)
    held = _held(roster)
    gate, entered = threading.Event(), set()
    _hold(roster, held, gate, entered)
    w = JourneyWorld(root, plans=True, script=script, kimi=True)
    try:
        w.connect("openai", "anthropic", "kimi", "glm-coding")
        w.sign_in_claude()
        sid = w.task()
        definition = w.setup(sid, variants={"research": "lead-researcher",
                                            "reviewer-architecture": "lead-reviewer"},
                             edit=_team(held))
        run_id = w.start(definition)
        # Until both held helpers are in flight and the graph says so.
        deadline, during = time.monotonic() + 300, None
        while time.monotonic() < deadline:
            if entered >= set(held):
                g = _graph(w, run_id)
                hs = _helpers_by_agent(g)
                if all(hs.get(a, {}).get("state") == "working" for a in (*held, "research.claude")):
                    during = g
                    break
            time.sleep(0.5)
        if during is None:
            g = _graph(w, run_id)
            states = {n["id"]: (n["state"], n.get("agent")) for n in g["nodes"] if n["state"] != "planned"}
            raise AssertionError(f"the helpers were not seen working together (entered {entered});"
                                 f" graph {states}; requests:\n" + "\n".join(w.transcript()[-40:]))
        tmp = root / "pages"
        pages = {size: _look(w, run_id, tmp, f"graph-journey-nested-helpers-working-{size}.png", dims)
                 for size, dims in (("desktop", (1440, 960)), ("phone", (390, 844)))}
        gate.set()
        run_dir = w.wait_end(run_id)
        w.freeze_env()
        after = _graph(w, run_id)
        yield {"world": w, "run_id": run_id, "run_dir": run_dir, "during": during, "pages": pages,
               "after": after, "tmp": tmp, "held": held, "definition": definition}
    finally:
        gate.set()
        w.close()


# Function-scoped fixture: the module's journey with its environment applied to this
# test.
@pytest.fixture
def j(journey, monkeypatch):
    journey["world"].apply_env(monkeypatch)
    return journey


# While held, at least four agents read working, each helper is under the lead that
# asked on the connection and model its chain names, nothing downstream has started, and
# the page draws the same states with active edges into the held helpers.
def test_nested_helpers_are_drawn_working_at_the_same_time_under_their_leads(j):
    g, held = j["during"], j["held"]
    nested = held[0]
    hs = _helpers_by_agent(g)
    lead = next(n for n in g["nodes"] if n["kind"] == "agent" and n["role"] == "rnd_compare")
    assert lead["state"] == "working"
    # The nested lead and the Anthropic helper under the Lead Researcher; the GLM helper under the nested lead.
    assert hs["research.claude"]["parent"] == lead["id"] and hs["research.anthropic"]["parent"] == lead["id"]
    assert hs[nested]["parent"] == hs["research.claude"]["id"]
    working = [n["id"] for n in g["nodes"] if n["state"] == "working"]
    assert len(working) >= 4, working
    # Each on the connection its own chain names, as recorded.
    agents = j["definition"]["parameters"]["agents"]
    for a in ("research.claude", *held):
        assert hs[a]["connection"]["id"] == agents[a]["chain"][0]["route"], a
        assert hs[a]["model"]["ref"] == agents[a]["chain"][0]["model"], a
    assert hs["research.claude"]["connection"]["id"] == "claude-code"
    # Nothing downstream has started: the builder and the reviewers are planned.
    for n in g["nodes"]:
        if n["kind"] == "agent" and n["role"] in ("builder", "security_reviewer", "synthesizer"):
            assert n["state"] == "planned" and n["links"] == [], n["id"]
    # The page drew the same states, with the connectors into the working helpers highlighted.
    for size, seen in j["pages"].items():
        for nid in (lead["id"], *(hs[a]["id"] for a in ("research.claude", *held))):
            assert seen["drawn"][nid] == "working", (size, nid)
        assert {hs[a]["id"] for a in held} <= set(seen["active"]), size


# After the run every helper is completed, nothing but a human decision waits, every
# graph link is an Activity or delegation entry, and the reviewer's helpers hang under
# that reviewer.
def test_after_the_run_the_graph_is_whole_and_every_link_is_an_activity_entry(j):
    g, run_dir = j["after"], j["run_dir"]
    hs = _helpers_by_agent(g)
    assert set(hs) >= {"research.claude", *j["held"], "design.claude", "design.anthropic"}
    assert {n["state"] for n in hs.values()} == {"completed"}
    # Nothing is still at work; only your decision can be waiting.
    assert not [n["id"] for n in g["nodes"] if n["state"] in ("working", "queued")
                or (n["state"] == "waiting" and n["kind"] != "human")]
    assert g["run"]["phase"] in ("waiting", "completed")
    lv = reader.live_view(run_dir)
    ops, helpers = {o["id"] for o in lv["timeline"]}, {n["id"] for n in lv["delegation"]}
    missing = [(k, i) for k, i in probes.link_ids(g) if i not in (ops if k == "op" else helpers)]
    assert missing == []
    # A reviewer's helpers hang under the reviewer that asked, never as reviews of their own.
    reviewer = next(n for n in g["nodes"] if n["kind"] == "agent" and n["role"] == "architecture_reviewer")
    assert hs["design.claude"]["parent"] == reviewer["id"] and hs["design.anthropic"]["parent"] == reviewer["id"]
