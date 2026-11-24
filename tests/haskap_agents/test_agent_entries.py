# tests/haskap_agents/test_agent_entries.py
# Purpose: Checks that every install size and the default installation install what Haskap's own
#   agents need (harness.haskap_agents.agent_entries, harness.setup_sizes): each guest's entries
#   as the guest declares them, with nothing about them listed twice; a new guest's entries come
#   with it; the agents' entries need nothing from outside and work on every connection; a skill
#   pack of a size finds its host in that size on every connection; the entries Light and Medium
#   choose need nothing only the person can give; the platforms an agent's entry does not run on
#   are known; a guest that searches says which plans can search for it, and an entry it runs that
#   is not installed is said.
# Used by: pytest (scripts/run_tests.py collects it). Nothing is installed or fetched.

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import setup_sizes
from harness.entries import (
    needs,
    packs,
    registry,
    search_service,
    stars,
    support,
)
from harness.haskap_agents import (
    agent_entries,
    catalog_view,
    groupchat,
    hosting,
    researcher,
)
from harness.ui import agents_page, catalog_needs

ROOT = Path(__file__).resolve().parents[2]
INSTALLS = ("light", "medium", "full", "popular")


# Returns: (the entries installation ``name`` installs, the packs whose source alone it fetches).
def _installs(name: str) -> tuple[list[str], list[str]]:
    listed = registry.entries()
    ids = setup_sizes.popular(listed) if name == "popular" else setup_sizes.entry_ids(name)
    return ids, setup_sizes.sources(ids, listed)


# Checks that each built-in agent's entries are installed by every size and by default, read from
# the guests themselves (not through agent_entries): an entry it runs is installed, a pack whose
# skill it is given is installed or its source fetched, and offers that skill.
@pytest.mark.parametrize("name", INSTALLS)
def test_every_agent_has_what_it_needs_in_every_size(name):
    ids, sources = _installs(name)
    listed = registry.entries()
    for g in groupchat.GUESTS.values():
        assert g.entry in listed, f"{g.name}: {g.entry} is not in the catalog"
        if g.skill:
            assert g.entry in [*ids, *sources], f"{name} does not give {g.name} {g.entry}"
            assert g.skill in [s.name for s in listed[g.entry].manifest.pack.skills], g.name
        for e in (() if g.skill else (g.entry,)) + g.also:
            assert e in ids, f"{name} does not install {e}, which {g.name} runs"
    # The programs Haskap's agents, and the person's agents in a workflow, run on.
    for e in {*hosting.HOST_ENTRY.values(), "codex", "claude-code"}:
        assert e in ids, f"{name} does not install {e}, which hosts Haskap's agents"
    assert not set(sources) & set(ids), "an installed entry's source is not fetched again"


# Checks that the Researcher's engines are the ones it declares.
def test_the_researcher_declares_the_entries_it_runs():
    declared = dict(groupchat.GUESTS["researcher"].needs())
    assert declared == {researcher.QUICK: "run", researcher.DEEP: "run"}


# Checks that no code of Haskap's agents names a catalog entry its agents do not declare (the
# examples of New agent and New workflow, which Haskap asks about before using, are not a need).
def test_no_agent_names_an_entry_it_does_not_declare():
    listed = set(registry.entries())
    declared = {n.entry for n in agent_entries.needs()}
    for f in sorted((ROOT / "harness/haskap_agents").glob("*.py")):
        if f.name == "opening.py":
            continue
        named = {n.value for n in ast.walk(ast.parse(f.read_text(encoding="utf-8")))
                 if isinstance(n, ast.Constant) and isinstance(n.value, str)} & listed
        assert named <= declared, f"{f.name} names {sorted(named - declared)}: declare it on " \
                                  "the agent that needs it (groupchat.Guest)"


# Checks that a new agent's entries come with it, whatever their stars: one it runs is installed,
# a pack it is given a skill of has its source fetched.
def test_a_new_agent_brings_its_entries(monkeypatch):
    new = groupchat.Guest("reader", "Reader", "Reads papers.", entry="paper-qa", skill="",
                          kind="researcher", also=("typos",))
    skilled = groupchat.Guest("writer", "Writer", "Writes.", entry="scientific-writer", skill="x")
    before = {n: _installs(n) for n in ("light", "medium", "popular")}
    for ids, sources in before.values():
        assert not {"paper-qa", "typos"} & set(ids) and "scientific-writer" not in sources
    monkeypatch.setattr(groupchat, "GUESTS",
                        {**groupchat.GUESTS, new.id: new, skilled.id: skilled})
    for n in before:
        ids, sources = _installs(n)
        assert {"paper-qa", "typos"} <= set(ids) and "scientific-writer" in sources, n
    assert agent_entries.users("typos") == ["Reader"]


# Checks that Haskap's agents need nothing from outside a model connection: no account, sign-in,
# licence to accept, GPU or container; and that each entry's adapter works on every connection.
def test_what_the_agents_need_is_only_a_model_connection():
    listed = registry.entries()
    for n in agent_entries.needs():
        m = listed[n.entry].manifest
        assert needs.external(m) == [], n
        assert not stars.limited(m), f"{n.entry}'s licence limits what it may be used for"
        for c in sorted(support.AVAILABLE_CONNECTIONS):
            assert support.adapter_refusal(m, c) == "", (n.entry, c)
            if n.use == "run":
                assert "linux-x64" in m.platforms, n


# Checks where an agent's entry has no build: only the Researcher's one, on the systems that are not
# Linux, said on its Catalog card and by setup.
def test_the_platforms_an_agent_s_entry_does_not_run_on_are_known():
    listed = registry.entries()
    gaps = {(n.entry, p) for n in agent_entries.needs() if n.use == "run"
            for p in ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64",
                      "windows-arm64")
            if p not in listed[n.entry].manifest.platforms}
    assert not {g for g in gaps if g[1].startswith("linux")}
    assert {g[0] for g in gaps} == {"gpt-researcher"}


# Checks that the Researcher is complete without Vane, which left the catalog: no agent needs it,
# no size installs it, the catalog does not list it, and it is known as an entry that left
# (harness.entries.leftovers).
def test_nothing_needs_vane_which_left_the_catalog():
    from harness.entries import leftovers

    assert "vane" not in {n.entry for n in agent_entries.needs()}
    assert "vane" not in registry.entries() and registry.get("vane") is None
    for name in INSTALLS:
        assert "vane" not in _installs(name)[0], name
    assert leftovers.RETIRED["vane"] == "Vane"


# Checks that Light's and Medium's entries wait for nothing only the person can give, that Light's
# need no container either, and that each is under a licence that does not limit its use.
def test_light_and_medium_install_nothing_that_waits_for_the_person():
    listed = registry.entries()
    for size in ("light", "medium"):
        for i in setup_sizes.entry_ids(size):
            m = listed[i].manifest
            assert needs.from_person(m) == [], (size, i)
            assert not stars.limited(m), (size, i)
    assert [i for i in setup_sizes.entry_ids("light") if needs.external(listed[i].manifest)] == []
    # What counts: required accounts and sign-ins, licences, GPUs and containers; an optional
    # account or a display Haskap gives itself does not.
    assert needs.from_person(listed["unity"].manifest) == ["a sign-in (Unity account)"]
    assert "a licence accepted" in needs.from_person(listed["android-sdk"].manifest)
    assert needs.from_person(listed["deepspot-m"].manifest) == ["an account (huggingface)"]
    assert needs.external(listed["strix"].manifest) and not needs.from_person(
        listed["strix"].manifest)
    assert needs.external(listed["hermes-agent"].manifest) == []


# Checks that every skill pack a size installs, or an agent is given a skill of, runs on a host
# that size installs, on every kind of connection.
@pytest.mark.parametrize("size", ["light", "medium"])
def test_a_size_s_packs_find_their_host_in_it(size, monkeypatch):
    # What the adapters do, whatever this computer has.
    monkeypatch.setattr(support, "refusal", support.adapter_refusal)
    ids, sources = _installs(size)
    listed = registry.entries()
    for i in [*ids, *sources]:
        e = listed[i]
        if e.manifest.kind != "skill-pack":
            continue
        for c in sorted(support.AVAILABLE_CONNECTIONS):
            if support.adapter_refusal(e.manifest, c):
                continue
            for model in ("openai/x", "anthropic/x", "gemini/x"):
                assert packs.choose_host(e, c, model).id in ids, (size, i, c, model)


# Checks Light's picks: the most-starred that need only a connection, never one that waits for the
# person or limits its use, a container's or a very large one only when there are too few others.
def test_light_s_picks_prefer_what_needs_only_a_connection(monkeypatch):
    def entry(**kw):
        base = {"upstream": None, "account_use": {}, "pack": None, "install": None,
                "sandbox": SimpleNamespace(needs=()), "compute": SimpleNamespace(gpu="none")}
        return SimpleNamespace(manifest=SimpleNamespace(**{**base, **kw}))

    listed = {"account": entry(account_use={"x": SimpleNamespace(required=True)}),
              "container": entry(sandbox=SimpleNamespace(needs=("container-engine",))),
              "big": entry(), "gpu": entry(compute=SimpleNamespace(gpu="required")),
              "a": entry(), "b": entry(sandbox=SimpleNamespace(needs=("display",)))}
    monkeypatch.setattr(stars, "count", lambda i: 100 - list(listed).index(i))
    from harness.entries import sizes

    monkeypatch.setattr(sizes, "estimate",
                        lambda i: {"bytes": 9_000_000_000 if i == "big" else 1})
    monkeypatch.setattr(setup_sizes, "TOP", 2)
    assert setup_sizes.picks(listed) == ["a", "b"]
    monkeypatch.setattr(setup_sizes, "TOP", 10)
    assert setup_sizes.picks(listed) == ["a", "b", "container", "big"]


# Checks that a guest that searches says which plans can search for it, as a catalog card's line
# does (harness.ui.catalog_needs.search_need): the Researcher (which answers only from the web),
# and no other guest; once one is connected, which.
def test_the_researcher_says_which_plans_can_search(monkeypatch):
    names = [p["name"] for p in search_service.plans({})]
    monkeypatch.setattr(search_service, "plans", lambda rts=None: [
        {"name": n, "available": False} for n in names])
    rows = {a["id"]: a for a in agents_page.library(None)["agents"]}
    [line] = rows["researcher"]["feature_needs"]
    assert line == catalog_needs.search_need("Researcher", search_service.plans(), required=True,
                                             paid=search_service.ways())
    assert line["optional"] is False and not line["met"] and line["setup"] == "plan"
    assert all(not rows[g]["feature_needs"] for g in groupchat.GUESTS if g != "researcher")
    assert "feature_needs" not in rows["haskap"]
    monkeypatch.setattr(search_service, "plans", lambda rts=None: [
        {"name": n, "available": n == "Claude"} for n in names])
    rows = {a["id"]: a for a in agents_page.library(None)["agents"]}
    [line] = rows["researcher"]["feature_needs"]
    assert line["met"] and line["done"] == "✓ Web search: Claude plan connected"


# Checks that an entry a guest runs that is not installed here says so in its Runs row in the
# words a skill's pack does, and nothing where it has no build for this computer (its Catalog
# card says that).
def test_an_entry_not_installed_is_said_in_the_runs_row(monkeypatch):
    from harness.entries import install

    g = groupchat.GUESTS["researcher"]
    monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(catalog_view, "pack_installed", lambda e: e.id != "gpt-researcher")
    assert [r["problem"] for r in agents_page._guest_runs(g)] == [
        "GPT Researcher is not installed here. Install it from the Catalog first."]
    monkeypatch.setattr(catalog_view, "pack_installed", lambda e: False)
    assert [bool(r["problem"]) for r in agents_page._guest_runs(g)] == [True]
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert [bool(r["problem"]) for r in agents_page._guest_runs(g)] == [False]
