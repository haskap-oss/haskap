# tests/journeys/test_journey_nested_leads.py
# Purpose: Journey 3: checks a whole run with a Lead Researcher and a Lead Reviewer
#   whose nested helpers each run on their own connection.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The run goes through the real delegation tree (nested_leads in
# tests/support/journeys.py). The Lead Researcher is on the OpenAI API; its
# helpers are a nested lead on the Claude subscription (the real pinned Claude
# Code), which has a depth-two helper of its own on the Kimi Platform, and a
# helper on the Anthropic API. The architecture reviewer is a Lead Reviewer on the
# OpenAI API with two reviewer helpers, on the Claude subscription and on the
# Anthropic API. The builder is on the Kimi Platform and the security reviewer
# is plain, on the OpenAI API. Every request each stand-in saw is attributed to
# the agent that made it, so the assertions say where each agent's model calls
# went (never its parent's): provider, model and credential. The records are
# the product's (tree.json, the delegation events, the verdicts): reviewer
# helpers are never counted as reviews, the families are tracked, and the
# post-run validation passes. The run page, in a real browser on desktop and
# phone, shows the helper tree with each helper's model and connection.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.glm_coding_fixture import needs_claude
from tests.support.journey_world import shot, shots_dir
from tests.support.journeys import nested_leads
from tests.support.kimi_standin import PLATFORM_KEY
from tests.support.zai_coding_world import KEY

pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
# Each scripted helper: its tag, and the one (connection, model) its own chain names.
OWN = {"research.claude": ("claude-code", "claude-sonnet-5"),
       "research.claude.kimi": ("kimi", "kimi-k3"),
       "research.anthropic": ("anthropic", "claude-opus-5"),
       "design.claude": ("claude-code", "claude-sonnet-5"),
       "design.anthropic": ("anthropic", "claude-opus-5")}
PARENT = {"research.claude": "lead researcher", "research.anthropic": "lead researcher",
          "research.claude.kimi": "research.claude",
          "design.claude": "lead reviewer", "design.anthropic": "lead reviewer"}
LEADS = {"lead researcher": ("openai", "gpt-5.6-terra"), "lead reviewer": ("openai", "gpt-5.6-sol")}


# Module-scoped fixture: the journeys.nested_leads run; its world is closed after the
# module.
@pytest.fixture(scope="module")
def made(tmp_path_factory):
    out = nested_leads(tmp_path_factory.mktemp("nested"))
    yield out
    out["world"].close()


# Function-scoped fixture: the module's run with its world's environment applied to this
# test.
@pytest.fixture
def j(made, monkeypatch):
    made["world"].apply_env(monkeypatch)
    return made


# Returns: The scripted agent a logged request belongs to: a helper by the tag in its
#   assignment, a lead by its role, otherwise the role or "?".
def _agent_of(row) -> str:
    for tag in OWN:
        if f"[helper {tag}]" in row["user"] and row["user"].lstrip().startswith("ASSIGNMENT"):
            return tag
    if row["role"] == "rnd_compare":
        return "lead researcher"
    if row["role"] == "architecture_reviewer":
        return "lead reviewer"
    return row["role"] or "?"


# The run waits for approval, its post-run validation and integrity passed, and no
# request went unscripted.
def test_the_run_finished_and_passed_its_checks(j):
    w, run_dir = j["world"], j["run_dir"]
    from harness.ui import reader

    [outcome] = w.events(run_dir, "ticket_outcome")
    assert outcome["status"] == "awaiting_approval"
    [post] = w.events(run_dir, "postrun_result")
    assert post["state"] == "passed" and post["failed"] == [] and post["missing"] == [], post
    assert reader.integrity_of(run_dir)["state"] == "passed"
    assert w.script.unscripted == [] and w.custom_unscripted() == []


# Each helper and lead was served only on the connection and model its own chain names,
# never its parent's, and each stand-in received exactly the expected requests.
def test_each_agent_ran_on_its_own_connection_and_model_never_its_parents(j):
    w = j["world"]
    by_agent: dict[str, set] = {}
    for row in w.script.log:
        by_agent.setdefault(_agent_of(row), set()).add((row["route"], row["model"]))
    for tag, own in OWN.items():
        assert by_agent[tag] == {own}, (tag, by_agent[tag])
        parent = PARENT[tag]
        parent_own = LEADS.get(parent) or OWN[parent]
        assert own[0] != parent_own[0], f"{tag} is on its parent's connection"
        assert not by_agent[tag] & {parent_own}, f"{tag} was served by its parent's model"
    for lead, own in LEADS.items():
        assert by_agent[lead] == {own}, (lead, by_agent[lead])
    assert by_agent["builder"] == {("kimi", "kimi-k3")}
    assert by_agent["security_reviewer"] == {("openai", "gpt-5.6-terra")}
    # Counts: every request reached the one connection that was meant to get it.
    seen = {r: sorted(_agent_of(x) for x in w.seen(r)) for r in ("openai", "anthropic", "kimi", "claude-code")}
    assert seen["kimi"] == ["builder", "builder", "research.claude.kimi"]
    assert seen["anthropic"] == ["design.anthropic", "research.anthropic"]
    assert seen["claude-code"] == ["design.claude", "design.claude", "research.claude", "research.claude"]
    assert seen["openai"].count("lead researcher") == 4 and seen["openai"].count("lead reviewer") == 5
    assert seen["openai"].count("security_reviewer") == 2


# The pinned Claude Code used only the sign-in's tokens and never reached Z.ai, the Kimi
# Platform stand-in saw only its key on kimi-k3 requests, and the GLM API was never
# asked.
def test_the_stand_ins_saw_only_the_credentials_each_connection_owns(j):
    w = j["world"]
    coding = w.coding
    # The real Claude Code made the subscription helpers' requests, signed in as the account,
    # and was never pointed at Z.ai.
    assert coding.zai_log == [] and coding.world.foreign == []
    messages = [r for r in coding.anthropic_log if r["path"] == "/v1/messages"]
    assert len(messages) == len(w.seen("claude-code")) == 4
    assert all(r["authorization"].removeprefix("Bearer ") in coding.world.access for r in messages)
    assert all(KEY not in r["authorization"] + r["x_api_key"] for r in coding.anthropic_log)
    # The Kimi Platform stand-in saw its own key only, on the builder's and the depth-2
    # helper's requests (the models their chains name); the GLM API was never asked.
    posts = [x for x in w.kimi_api.seen if x["method"] == "POST"]
    assert len(posts) == 3 == len(w.seen("kimi"))
    assert {x["headers"].get("Authorization") for x in posts} == {"Bearer " + PLATFORM_KEY}
    assert {x["body"]["model"] for x in posts} == {"kimi-k3"}
    assert w.api.posts == []


# tree.json holds every helper done, the Kimi helper at depth two under the nested lead,
# each on its own route and single-entry chain with the right billing and permissions,
# and the audit's admissions and routings agree.
def test_the_delegation_tree_is_nested_two_deep_with_each_helper_on_its_own_route(j):
    w, run_dir = j["world"], j["run_dir"]
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    nodes = {n["agent"]: n for n in tree["nodes"]}
    assert set(nodes) == set(OWN)
    assert {n["status"] for n in nodes.values()} == {"done"}
    assert nodes["research.claude"]["depth"] == 1 and nodes["research.claude"]["parent"] == "rnd_compare"
    grand = nodes["research.claude.kimi"]
    assert grand["depth"] == 2 and grand["parent_node"] == nodes["research.claude"]["id"]
    assert tree["limits"]["max_depth"] == 2
    for tag, (route, model) in OWN.items():
        n = nodes[tag]
        assert (n["route"], n["model"].split("/", 1)[1]) == (route, model), tag
        assert [(c["route"], c["model"]) for c in n["chain"]] == [(route, n["model"])], "its own chain only"
    assert {n["billing"] for t, n in nodes.items() if OWN[t][0] == "claude-code"} == {"subscription"}
    assert {n["billing"] for t, n in nodes.items() if OWN[t][0] != "claude-code"} == {"api"}
    assert {n["permissions"] for t, n in nodes.items() if t.startswith("design")} == {"reviewer"}
    assert {n["permissions"] for t, n in nodes.items() if t.startswith("research")} == {"reader"}
    # The admissions and routings on the audit say the same.
    admitted = {e["agent"]: e for e in w.events(run_dir, "delegation_admitted")}
    assert {a: (e["route"], e["depth"]) for a, e in admitted.items()} == {
        a: (OWN[a][0], 2 if a == "research.claude.kimi" else 1) for a in OWN}
    routed = {e["agent"]: e for e in w.events(run_dir, "delegation_routed")}
    assert all(e["in_chain"] and e["reason"] == "primary" for e in routed.values())


# Only the two reviewers' own verdicts count, no helper model gave one, every helper
# family is tracked in the tree, and the candidate's lineage is the Kimi builder alone.
def test_reviewer_helpers_are_never_independent_reviews_and_every_family_is_tracked(j):
    w, run_dir = j["world"], j["run_dir"]
    verdicts = w.events(run_dir, "verdict")
    assert sorted((v["role"], v["model"], v["family"]) for v in verdicts) == [
        ("architecture_reviewer", "openai/gpt-5.6-sol", "openai"),
        ("security_reviewer", "openai/gpt-5.6-terra", "openai")], "two verdicts, the reviewers' own"
    [consensus] = w.events(run_dir, "consensus")
    assert consensus["expected"] == 2 and consensus["approved"] and consensus["missing"] == []
    # What the helpers found is evidence for the lead: no helper's model gave a verdict.
    helper_models = {"anthropic/claude-sonnet-5", "anthropic/claude-opus-5"}
    assert not {v["model"] for v in verdicts} & helper_models
    tree = json.loads((run_dir / "delegations" / "tree.json").read_text())
    assert tree["families"] == ["anthropic", "moonshot"], "every helper's family, at every depth"
    finished = {e["node_id"]: e["families"] for e in w.events(run_dir, "delegation_finished")}
    assert sorted(map(tuple, finished.values())) == [("anthropic",)] * 4 + [("moonshot",)]
    # The candidate was written by the Kimi builder alone: none of the helpers' work is in it.
    [build] = w.events(run_dir, "build")
    assert build["lineage"] == ["moonshot"] and build["helpers"] == []


# In Chrome at desktop and phone widths Activity shows the helper tree nested as
# recorded, each helper with its own model and connection, one "not independent reviews"
# note, and no horizontal overflow.
# Side effects: With HASKAP_TEST_SHOTS set, writes screenshots and the request
#   transcript.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_run_page_shows_the_helper_tree_with_each_helpers_model_and_connection(j, tmp_path):
    from tests.support.browser import Page

    w = j["world"]
    rows_by_size = {}
    for size, (width, height) in SIZES.items():
        page = Page(tmp_path / f"chrome-{size}", width=width, height=height)
        try:
            signin.open_signed_in(page, w.ui, f"/#run/{j['run_id']}")
            page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]"
                    "[data-integrity=passed]') && document.getElementById('integrity'), 90000); return 1", timeout=120)
            page.js("document.getElementById('tab-activity').click();"
                    " await until(() => document.querySelector('[data-part=helper-group]')); return 1")
            page.js("document.querySelectorAll('[data-part=helper-group]').forEach(d => d.open = true); return 1")
            rows_by_size[size] = page.js("""
                const out = {};
                for (const li of document.querySelectorAll('[data-part=helper]')) {
                  const parent = li.parentElement.closest('[data-part=helper]');
                  out[li.id] = {text: li.querySelector(':scope > [data-part=helper-facts]')?.innerText || '', head: li.querySelector(':scope > [data-part=helper-head]').innerText,
                                parent: parent ? parent.id : '', depth: (() => { let d = 0, e = li; while ((e = e.parentElement?.closest('[data-part=helper]'))) d++; return d; })()};
                }
                const notes = [...document.querySelectorAll('[data-part=reviewer-helpers-note]')].map(n => n.innerText);
                return {rows: out, notes, wide: document.documentElement.scrollWidth - innerWidth};""")
            shot(page, f"journey3-helper-tree-{size}.png", target="[data-part=helper-group]")
            assert page.errors == [], page.errors
        finally:
            page.close()
    tree = json.loads((j["run_dir"] / "delegations" / "tree.json").read_text())
    ids = {n["agent"]: n["id"] for n in tree["nodes"]}
    for size, got in rows_by_size.items():
        rows = got["rows"]
        assert set(rows) == {f"helper-{i}" for i in ids.values()}, size
        assert rows[f"helper-{ids['research.claude.kimi']}"]["parent"] == f"helper-{ids['research.claude']}"
        assert rows[f"helper-{ids['research.claude.kimi']}"]["depth"] == 1, "nested under the nested lead"
        words = {
            "research.claude": ("Sonnet 5", "Claude subscription"),
            "research.claude.kimi": ("Kimi K3", "Kimi Platform API"),
            "research.anthropic": ("Opus 5", "Anthropic API"),
            "design.claude": ("Sonnet 5", "Claude subscription"),
            "design.anthropic": ("Opus 5", "Anthropic API")}
        for tag, (model, connection) in words.items():
            text = rows[f"helper-{ids[tag]}"]["text"]
            assert model in text and f"on {connection}" in text, (size, tag, text)
        assert any("not independent reviews" in n for n in got["notes"]), got["notes"]
        # The note is on the reviewer's helpers alone (the researcher's have none), and each of
        # them shows its own model above, never the lead reviewer's.
        assert len(got["notes"]) == 1, got["notes"]
        assert not any("GPT-5.6 Sol" in rows[f"helper-{ids[t]}"]["text"] for t in ("design.claude", "design.anthropic"))
        assert got["wide"] <= 1, f"{size}: the page runs {got['wide']}px off the side"
    out = shots_dir()
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        (out / "journey3-nested-transcript.txt").write_text("\n".join(w.transcript()) + "\n")
