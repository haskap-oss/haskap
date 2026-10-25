# tests/journeys/test_journey_ui_hierarchy.py
# Purpose: Journey 4: checks that a hierarchy edited on the setup page is exactly what
#   the run executes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# In a real browser, on a task's setup page, with real clicks (journeys.ui_hierarchy):
# make the builder a Lead Builder; give it a builder helper, a Lead Researcher and
# a research helper; move the research helper under the Lead Researcher and give
# it another model for this run; add a nested helper under the Lead Researcher;
# add a second builder helper and remove it again; change the builder helper's
# connection and model for this run (the GLM Coding Plan, the real pinned Claude
# Code). The Lead Builder's tree is saved on the Kimi Platform. Then Start from
# the page, approving the allowance the page asks for. The run is real execution
# against the stand-ins (tests/support/journey_world.py). The checks show that
# what ran is the edited team: the run's saved definition (workflow.json
# parameters.agents), the delegation tree (delegations/tree.json) and every
# request the stand-ins saw. The saved Agent profiles are untouched: an edit is
# for one run. Needs the pinned Claude Code (./setup.sh install claude-code).

from __future__ import annotations

import json

import pytest

from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import shot, shots_dir
from tests.support.journeys import (
    GLM_PLAN,
    GONE,
    H1,
    KIMI,
    KIMI_26,
    KIMI_CODE,
    LR,
    NRH,
    RH,
    ui_hierarchy,
)
from tests.support.kimi_standin import PLATFORM_KEY

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, pytest.mark.browser, needs_claude(),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
# The team the person built, as who leads whom.
EDITED = {"builder-a": [H1, LR], H1: [], LR: [RH, NRH], RH: [], NRH: []}


# Module-scoped fixture: the journeys.ui_hierarchy run; its world is closed after the
# module.
@pytest.fixture(scope="module")
def made(tmp_path_factory):
    out = ui_hierarchy(tmp_path_factory.mktemp("hier"))
    yield out
    out["world"].close()


# Function-scoped fixture: the module's run with its world's environment applied to this
# test.
@pytest.fixture
def j(made, monkeypatch):
    made["world"].apply_env(monkeypatch)
    return made


# Returns: parameters.agents of the run's saved workflow.json.
def _saved_agents(j):
    return json.loads((j["run_dir"] / "workflow.json").read_text())["parameters"]["agents"]


# Returns: For each agent that has a parent or children, the ids of its children.
def _children(agents):
    out = {a: [] for a, v in agents.items() if v["parent"] is not None or any(
        w["parent"] == a for w in agents.values())}
    for aid, v in agents.items():
        if v["parent"] is not None:
            out.setdefault(v["parent"], []).append(aid)
    return out


# The page showed the edited hierarchy without the removed helper, with the edited
# models on the cards, and Start waited for the allowance approval.
def test_the_page_showed_the_edited_team_and_start_waited_for_the_allowance(j):
    shown = j["shown"]
    assert {a: sorted(c) for a, c in shown["shape"].items() if a in EDITED} == {
        a: sorted(c) for a, c in EDITED.items()}
    assert GONE not in shown["shape"], "the removed helper is gone from the page"
    assert j["start_blocked_until_approved"] is True, "Start waited for the allowance approval"
    cards, edited = shown["cards"], shown["edited"]
    assert "GLM-5.3" in cards[H1] and edited[H1] is True
    assert "Kimi K2.7 Code" in cards[RH] and edited[RH] is True


# The saved definition holds exactly the edited parents, profiles and chains, it is the
# definition the UI passed to the spawned process, and the saved Agent profiles are
# unchanged.
def test_the_runs_saved_definition_is_exactly_the_edited_hierarchy(j):
    agents = _saved_agents(j)
    kids = _children(agents)
    assert {a: sorted(kids.get(a, [])) for a in EDITED} == {a: sorted(c) for a, c in EDITED.items()}
    assert GONE not in agents, "a removed helper is not in the definition"
    assert {a: (v["profile"], v["parent"]) for a, v in agents.items() if a in EDITED} == {
        "builder-a": ("lead-builder", None), H1: ("builder-helper", "builder-a"),
        LR: ("lead-researcher", "builder-a"), RH: ("research-helper", LR),
        NRH: ("research-helper", LR)}
    # Each agent's own connection and model, the edits included.
    assert agents[H1]["chain"] == [GLM_PLAN], "the builder helper was changed to the Coding Plan"
    assert agents[RH]["chain"] == [KIMI_CODE], "the moved helper was given another model"
    assert agents[LR]["chain"] == [KIMI] and agents["builder-a"]["chain"] == [KIMI]
    assert agents[NRH]["chain"] == [KIMI_26]
    assert agents[H1]["edited"] and agents[RH]["edited"] and agents[NRH]["edited"]
    wf = json.loads((j["run_dir"] / "workflow.json").read_text())
    assert wf["parameters"]["allowance_approved"] is True and wf["parameters"]["variants"] == {
        "builder": "lead-builder"}
    # The run was started by the page: the process the UI spawned was given this definition.
    proc = j["world"].state.started[j["run_id"]].process
    argv = list(proc.args)
    given = json.loads(argv[argv.index("--workflow-json") + 1])
    assert given["parameters"]["agents"] == wf["parameters"]["agents"]
    # The edit was for this run only: every saved profile is what it was.
    assert {pid: (c.primary, c.backups) for pid, c in ap.saved().items()} == j["saved_before"]


# The delegation tree has exactly the configured helpers at their edited depths, routes
# and models, the moved and removed helpers' requests by the Lead Builder were refused
# with the helpers it does have, and only the integrated helper is in the build.
def test_the_delegation_tree_followed_the_edited_hierarchy(j):
    w, run_dir = j["world"], j["run_dir"]
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    nodes = {n["agent"]: n for n in tree["nodes"] if n["agent"]}
    assert set(nodes) == {H1, LR, RH, NRH}, "exactly the configured helpers ran; the removed one did not"
    assert GONE not in {n["agent"] for n in tree["nodes"]}
    assert nodes[H1]["depth"] == nodes[LR]["depth"] == 1
    # The helper that was moved ran under its new lead, one level down, and so did the added one.
    assert nodes[RH]["parent_node"] == nodes[LR]["id"] and nodes[RH]["depth"] == 2
    assert nodes[NRH]["parent_node"] == nodes[LR]["id"] and nodes[NRH]["depth"] == 2
    assert nodes[H1]["parent_node"] == nodes[LR]["parent_node"] == ""
    # On the edited connection and model: the saved profile's (Kimi Platform, Kimi K2.6) was not used.
    assert (nodes[H1]["route"], nodes[H1]["model"], nodes[H1]["billing"]) == (
        "glm-coding", "glm-coding/glm-5.3", "subscription")
    assert (nodes[RH]["route"], nodes[RH]["model"]) == ("kimi", "kimi/kimi-k2.7-code")
    assert (nodes[NRH]["route"], nodes[NRH]["model"]) == ("kimi", "kimi/kimi-k2.6")
    assert (nodes[LR]["route"], nodes[LR]["model"]) == ("kimi", "kimi/kimi-k3")
    assert {n["status"] for n in nodes.values()} == {"done"} and nodes[H1]["integrated"] is True
    # What the audit says: two assignments to agents that are not the lead's were refused.
    refused = w.events(run_dir, "delegation_refused")
    assert len(refused) == 2
    reasons = [e["reason"] for e in refused]
    assert any(f"'{RH}'" in r for r in reasons), "the helper that moved is not the lead builder's any more"
    assert any(f"'{GONE}'" in r for r in reasons), "the helper that was removed is not configured"
    assert all("is configured for this agent" in r and f'"{H1}", "{LR}"' in r for r in reasons), (
        "the refusal lists the helpers the lead builder does have")
    # The lead builder was handed the refusal in plain words, and went on without them.
    after = next(r for r in w.script.log if r["role"] == "builder" and r["results"] == 4)
    assert after["text"].count("refus") + after["text"].count("not one of") + after["text"].count(
        "no helper") >= 2, "the harness answered both requests with a refusal"
    # The candidate was built with the integrated helper and nothing else of theirs.
    [build] = w.events(run_dir, "build")
    assert [h["node"] for h in build["helpers"]] == [nodes[H1]["id"]]
    assert build["helpers"][0]["model"] == "glm-coding/glm-5.3"


# Every scripted request went to the connection and model of the agent that made it, the
# Coding Plan host saw only the helper's two requests, and the GLM API was never asked.
def test_every_request_went_to_the_connection_of_the_agent_that_made_it(j):
    w = j["world"]

    # Returns: The helper tag in the request's assignment, or "builder-a" or the role
    #   for leads.
    def agent(row):
        for tag in (H1, LR, RH, NRH, GONE):
            if f"[helper {tag}]" in row["user"]:
                return tag
        return "builder-a" if row["role"] == "builder" else row["role"]

    got: dict[str, set] = {}
    for row in w.script.log:
        got.setdefault(agent(row), set()).add((row["route"], row["model"]))
    assert got[H1] == {("glm-coding", "glm-5.3")}
    assert got[LR] == {("kimi", "kimi-k3")} and got["builder-a"] == {("kimi", "kimi-k3")}
    assert got[RH] == {("kimi", "kimi-k2.7-code")} and got[NRH] == {("kimi", "kimi-k2.6")}
    assert GONE not in got, "the removed helper never made a request"
    # The Coding Plan's host saw exactly the helper's two requests, from the real Claude Code,
    # and the Kimi Platform stand-in none of them.
    zai = w.coding.zai_log
    assert len(zai) == 2 == len(w.seen("glm-coding"))
    assert all(r["authorization"].startswith("Bearer zai-") for r in zai)
    assert w.coding.world.foreign == []
    posts = [x for x in w.kimi_api.seen if x["method"] == "POST"]
    assert len(posts) == len(w.seen("kimi"))
    assert {x["headers"].get("Authorization") for x in posts} == {"Bearer " + PLATFORM_KEY}
    kimi_models = sorted({x["body"]["model"] for x in posts})
    assert kimi_models == ["kimi-k2.6", "kimi-k2.7-code", "kimi-k3"], kimi_models
    assert w.api.posts == [], "the GLM API (no longer supported) was never asked"
    # Reviewers on other families: they were not asked about the helpers.
    assert {r["role"] for r in w.seen("openai")} == {"rnd_compare", "security_reviewer"}
    assert {r["role"] for r in w.seen("anthropic")} == {"architecture_reviewer"}


# The run waits for approval with integrity passed, and in Chrome at both widths
# Activity shows the edited tree with the two refused assignments and each helper's
# connection and model.
# Side effects: With HASKAP_TEST_SHOTS set, writes screenshots and the request
#   transcript.
def test_the_run_finished_and_its_page_shows_the_edited_tree(j, tmp_path):
    from harness.ui import reader
    from tests.support.browser import Page

    w, run_dir = j["world"], j["run_dir"]
    [outcome] = w.events(run_dir, "ticket_outcome")
    assert outcome["status"] == "awaiting_approval"
    [post] = w.events(run_dir, "postrun_result")
    assert post["state"] == "passed" and reader.integrity_of(run_dir)["state"] == "passed"
    assert w.script.unscripted == [] and w.custom_unscripted() == []
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    ids = {n["agent"]: n["id"] for n in tree["nodes"] if n["agent"]}
    refused = {n["id"] for n in tree["nodes"] if n["status"] == "refused"}
    assert len(refused) == 2
    for size, (width, height) in SIZES.items():
        page = Page(tmp_path / f"chrome-{size}", width=width, height=height)
        try:
            signin.open_signed_in(page, w.ui, f"/#run/{j['run_id']}")
            page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]"
                    "[data-integrity=passed]') && document.getElementById('integrity'), 90000); return 1", timeout=120)
            page.js("document.getElementById('tab-activity').click();"
                    " await until(() => document.querySelector('[data-part=helper-group]')); return 1")
            page.js("document.querySelectorAll('[data-part=helper-group]').forEach(d => d.open = true); return 1")
            got = page.js("""const out = {};
                for (const li of document.querySelectorAll('[data-part=helper]')) {
                  const up = li.parentElement.closest('[data-part=helper]');
                  out[li.id] = {parent: up ? up.id : '', text: li.innerText};
                }
                return {rows: out, wide: document.documentElement.scrollWidth - innerWidth};""")
            shot(page, f"journey4-run-helper-tree-{size}.png", target="[data-part=helper-group]")
            assert page.errors == [], page.errors
        finally:
            page.close()
        rows = got["rows"]
        assert set(rows) == {f"helper-{i}" for i in (*ids.values(), *refused)}, size
        for i in refused:
            assert "Refused" in rows[f"helper-{i}"]["text"], "the two refused assignments say so"
        assert rows[f"helper-{ids[RH]}"]["parent"] == f"helper-{ids[LR]}"
        assert rows[f"helper-{ids[NRH]}"]["parent"] == f"helper-{ids[LR]}"
        assert rows[f"helper-{ids[H1]}"]["parent"] == "" == rows[f"helper-{ids[LR]}"]["parent"]
        assert "GLM Coding Plan" in rows[f"helper-{ids[H1]}"]["text"]
        assert "Kimi K2.7 Code" in rows[f"helper-{ids[RH]}"]["text"]
        assert "Kimi Platform" in rows[f"helper-{ids[RH]}"]["text"]
        assert got["wide"] <= 1
    out = shots_dir()
    if out is not None:
        (out / "journey4-hierarchy-transcript.txt").write_text("\n".join(w.transcript()) + "\n")
