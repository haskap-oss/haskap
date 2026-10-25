# tests/journeys/test_terminal_network_record.py
# Purpose: Checks the network each agent's terminal is given, decided by its Network in
#   commands (never by its web search) and recorded with its start, through the production
#   path (sdk_stages.run_traced_role under the run's per-agent chain).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Documentation role's terminal has no network on every route, and
# role_started says so (checked in tests/journeys/test_documentation_routes.py,
# in the same call that shows the role answers on each route). A built-in builder
# gets the package registries only whatever its kept web search permission, its
# start naming them; a custom builder with Network in commands gets the open
# network, one with Web access only does not; a helper never gets more than its
# lead; a built-in builder's own Network in commands opens it. What a terminal of each mode
# can reach is checked in
# tests/security/test_terminal_egress.py. Stand-in accounts and scripted answers
# only.

from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.agents.schemas import BuilderOut
from harness.models import Role
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.runtime import terminal_net
from tests.journeys.test_documentation_routes import (  # noqa: F401 - given: a fixture
    _copy,
    _world,
    given,
)
from tests.journeys.test_prelive_routes import (  # noqa: F401 - fixtures used by name
    MODEL_OF,
    apis,
    coding,
    everything,
    kimi_api,
)
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

BUILT = {"message": "done", "implemented": True, "no_change_needed": False,
         "what_changed": "x", "test_added": "t"}


# Returns: A stand-in for the run's research setup whose kept permissions hold only the
#   one builder entry and which installs no web tools.
def _kept(setting: str, search: bool, fetch: bool, reason: str, network=()):
    entry = {"profile": "builder", "setting": setting, "search": search, "fetch": fetch,
             "reason": reason, "capable": True}
    return SimpleNamespace(roles={}, tools_for=lambda role, agent=None: frozenset(),
                           policy=SimpleNamespace(permissions=sp.Persisted(
                               agents={"builder": entry}, network=frozenset(network))))


# A built-in builder gets a registry-only terminal (PyPI, npm and the configured Python
# index) whatever its kept web search permission allows, unless its own profile's Network in
# commands is on; a custom builder gets the open network only with Network in commands (Web
# access alone, with pages allowed, does not open it); role_started records the mode and
# hosts.
@pytest.mark.parametrize("kept,caps,mode", [
    (("off", False, False, sp.PROFILE_OFF), None, terminal_net.REGISTRIES),
    (("auto", False, True, sp.AUTO_NOT_NEEDED), None, terminal_net.REGISTRIES),
    (("auto", True, True, sp.AUTO_TASK), None, terminal_net.REGISTRIES),
    (("auto", True, True, sp.AUTO_TASK), ["web_access"], terminal_net.REGISTRIES),
    (("off", False, False, sp.PROFILE_OFF), ["network_commands"], terminal_net.OPEN),
    (("off", False, False, sp.PROFILE_OFF), "saved-on", terminal_net.OPEN),
    (("auto", True, True, sp.AUTO_TASK), "saved-off", terminal_net.REGISTRIES),
], ids=["profile-off", "auto-not-needed", "auto-search", "custom-web-access",
        "custom-network", "builtin-network-on", "builtin-network-off"])
def test_a_builders_terminal_follows_its_network_in_commands(
        tmp_path, config, monkeypatch, apis, given, kept, caps, mode):  # noqa: F811
    from harness.catalog import custom
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    apis.default = {"anthropic": {"tool": "finish", "args": BUILT}}
    monkeypatch.setenv("HASKAP_PYTHON_INDEX", "https://mirror.example.org/simple/")
    from harness.runtime import search_settings

    network = []
    if isinstance(caps, str):
        # The built-in Builder's own Network in commands, saved on its profile, as the run
        # keeps it at Start (its search permissions record, read back as the run reads it).
        assert search_settings.save_network("builder", caps == "saved-on")["ok"]
        record = sp.compute({"agents": {"builder": {"profile": "builder"}}})
        network = sp.persisted({"parameters": {"search_policy": record}}).network
        caps = None
    profile = "builder" if caps is None else custom.create({
        "name": "My builder", "template": "builder",
        "capabilities": ["read_files", "edit_files", "run_commands", *caps]}).id
    w = _world(tmp_path, config, monkeypatch, "builder", profile,
               ("anthropic", MODEL_OF["anthropic"]))
    tok = research_run.RESEARCH.set(_kept(*kept, network=network))
    try:
        w.call("builder", role=Role.BUILDER, schema=BuilderOut, message="Do the part.",
               stage="build", workspace=_copy(tmp_path))
    finally:
        research_run.RESEARCH.reset(tok)
    started = w.events("role_started")
    assert [(e["role"], e["terminal_network"]) for e in started] == [("builder", mode)]
    hosts = started[0]["terminal_hosts"]
    if mode == terminal_net.REGISTRIES:
        assert {"pypi.org:443", "files.pythonhosted.org:443", "registry.npmjs.org:443",
                "mirror.example.org:443"} == set(hosts)
    else:
        assert hosts == []
    assert given == [mode], given


# An agent that builds CAD models has no network in its terminal unless it has Network in
# commands: no package registry, so no other CAD package can be installed beside Haskap's
# pinned CAD library (the built-in CAD Builder, and a custom agent with Build CAD models).
@pytest.mark.parametrize("caps,mode", [
    (None, terminal_net.NONE),
    (["cad_modeling"], terminal_net.NONE),
    (["cad_modeling", "network_commands"], terminal_net.OPEN),
], ids=["builtin-cad-builder", "custom-cad", "custom-cad-network"])
def test_a_cad_builders_terminal_has_no_network_by_default(
        tmp_path, config, monkeypatch, apis, given, caps, mode):  # noqa: F811
    from harness.catalog import custom
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    apis.default = {"anthropic": {"tool": "finish", "args": BUILT}}
    profile = "cad-builder" if caps is None else custom.create({
        "name": "My CAD builder", "template": "builder",
        "capabilities": ["read_files", "edit_files", "run_commands", *caps]}).id
    w = _world(tmp_path, config, monkeypatch, "builder", profile,
               ("anthropic", MODEL_OF["anthropic"]))
    tok = research_run.RESEARCH.set(_kept("off", False, False, sp.PROFILE_OFF))
    try:
        w.call("builder", role=Role.BUILDER, schema=BuilderOut, message="Do the part.",
               stage="build", workspace=_copy(tmp_path))
    finally:
        research_run.RESEARCH.reset(tok)
    started = w.events("role_started")
    assert [(e["role"], e["terminal_network"]) for e in started] == [("builder", mode)]
    assert started[0]["terminal_hosts"] == []
    assert given == [mode], given


# A helper called under a registry-only lead builds its own terminal registry-only, and
# its start says so.
def test_a_helpers_terminal_is_built_with_its_leads_network(
        tmp_path, config, monkeypatch, apis, given):  # noqa: F811
    from harness.agents.schemas import HelperOut
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    apis.default = {"anthropic": {"tool": "finish", "args": {"message": "done",
                                                             "report": "done"}}}
    w = _world(tmp_path, config, monkeypatch, "builder-helper", "builder-helper",
               ("anthropic", MODEL_OF["anthropic"]))
    lead = terminal_net.MODE.set(terminal_net.REGISTRIES)
    try:
        w.call("builder-helper", role=Role.HELPER, schema=HelperOut, message="Do the part.",
               stage="build", workspace=_copy(tmp_path), permissions="builder")
    finally:
        terminal_net.MODE.reset(lead)
    assert [e["terminal_network"] for e in w.events("role_started")] == ["registries"]
    assert given == ["registries"], given


# mode_for gives Documentation no network even when the call's mode is open, while a
# builder keeps it.
def test_documentation_is_never_given_a_network_whatever_its_call_says():
    tok = terminal_net.MODE.set(terminal_net.OPEN)
    try:
        assert terminal_net.mode_for("documentation") == terminal_net.NONE
        assert terminal_net.mode_for("builder") == terminal_net.OPEN
    finally:
        terminal_net.MODE.reset(tok)


# A helper that has Network in commands gets its lead's registry-only or no network, and
# the open network only when no lead mode is set.
def test_a_helper_never_has_more_than_its_lead(monkeypatch):
    from harness.agents import chain as chain_mod
    from harness.agents import sdk_stages

    allowed = _kept("on", True, True, sp.PROFILE_ON)
    # The helper's own agent has Network in commands.
    monkeypatch.setattr(chain_mod, "calling_profile", lambda role, agent=None: "net")
    monkeypatch.setattr(terminal_net, "network_of", lambda profile, kept=None: profile == "net")
    named = chain_mod.CURRENT_AGENT.set("builder")
    try:
        for lead, expect in ((terminal_net.REGISTRIES, terminal_net.REGISTRIES),
                             (terminal_net.NONE, terminal_net.NONE),
                             (None, terminal_net.OPEN)):
            outer = terminal_net.MODE.set(lead)
            try:
                tok = sdk_stages._terminal_network(Role.HELPER, allowed, None, {})
                assert terminal_net.MODE.get() == expect, (lead, terminal_net.MODE.get())
                terminal_net.MODE.reset(tok)
            finally:
                terminal_net.MODE.reset(outer)
    finally:
        chain_mod.CURRENT_AGENT.reset(named)


# Only Network in commands opens a terminal: without it every role's is registry-only,
# Documentation has none either way, and a profile that is no custom agent (or a missing
# one) has no Network in commands.
def test_only_network_in_commands_opens_a_terminal():
    for role in ("builder", "test_engineer", "security_reviewer", "helper"):
        assert terminal_net.decide(role) == terminal_net.REGISTRIES
        assert terminal_net.decide(role, True) == terminal_net.OPEN
    assert terminal_net.decide("documentation") == terminal_net.NONE
    assert terminal_net.decide("documentation", True) == terminal_net.NONE
    assert not terminal_net.network_of("builder") and not terminal_net.network_of("")
    assert not terminal_net.network_of("ca-0000000000")


# A built-in profile's Network in commands is saved only for an agent that runs commands, never
# for Documentation, Haskap's own capability agents or a custom agent (theirs is a tool), and
# only as on or off; a run keeps its team's at Start (its search permissions record) and reads
# only that, and the Agent profiles page shows it. Importing an agent leaves every built-in
# setting as it was.
def test_a_built_in_profiles_network_in_commands_setting(tmp_path):
    import json

    from harness.catalog import custom
    from harness.runtime import search_settings

    mine = custom.create({"name": "My builder", "capabilities": [
        "read_files", "edit_files", "run_commands", "network_commands"]})
    for pid, why in (("documentation", "Documentation's commands never have a network."),
                     ("evaluator", "Evaluator runs no commands."),
                     ("cad-builder", "duplicate it into My agents"),
                     (mine.id, "change it in My agents"), ("nobody", "no agent profile")):
        got = search_settings.save_network(pid, True)
        assert not got["ok"] and why in got["error"], (pid, got)
    assert not search_settings.save_network("builder", "yes")["ok"]
    assert search_settings.current().network == {}
    team = {"parameters": {"agents": {
        "builder-a": {"profile": "builder"}, "lead": {"profile": "lead-builder"},
        "security-reviewer": {"profile": "reviewer-security"},
        "test-engineer": {"profile": "test-engineer"}, "docs": {"profile": "documentation"},
        "mine": {"profile": mine.id}}}}

    # Returns: the run's kept record of a fresh start of team now, as the run reads it back.
    def kept():
        return sp.for_run(sp.for_new_run(team))

    assert kept().network == frozenset()
    for pid in ("builder", "lead-builder", "reviewer-security", "test-engineer"):
        assert search_settings.save_network(pid, True)["ok"]
    assert search_settings.save_network("lead-builder", False)["ok"]
    run = kept()
    assert run.network == {"builder", "reviewer-security", "test-engineer"}
    assert [p for p in ("builder", "lead-builder", "reviewer-security", "test-engineer",
                        "documentation") if terminal_net.network_of(p, run)] == [
        "builder", "reviewer-security", "test-engineer"]
    assert not terminal_net.network_of("builder"), "no kept record: nothing opens"
    assert terminal_net.network_of(mine.id), "a custom agent's is its own tool"
    # A run keeps what it started with: turning it off later changes no started run.
    assert search_settings.save_network("builder", False)["ok"]
    assert terminal_net.network_of("builder", run) and not kept().network & {"builder"}
    # An unusable saved value opens nothing.
    path = search_settings._path()
    doc = json.loads(path.read_text())
    path.write_text(json.dumps({**doc, "network": {"test-engineer": "on"}}))
    assert "test-engineer" not in kept().network
    assert any("Network in commands of test-engineer" in p
               for p in search_settings.current().problems)
    path.write_text(json.dumps(doc))
    # The page's view of each profile.
    from harness.ui import server
    from tests.support import team_world as tw

    assert search_settings.save_network("reviewer-security", True)["ok"]
    state = server.UIState(tw.config(), tw.CONFIG, tmp_path / "tickets")
    views = {v["id"]: v["network"] for v in state.agent_profiles()["profiles"]}
    assert views["reviewer-security"] == {"on": True, "capable": True, "why": ""}
    assert views["builder"] == {"on": False, "capable": True, "why": ""}
    assert views["documentation"]["capable"] is False and not views["documentation"]["on"]
    before = search_settings.current().network
    exported = custom.export_agent(mine.id)
    custom.delete(mine.id)
    imported = custom.import_agent(exported)
    assert "network_commands" not in imported.capabilities
    assert search_settings.current().network == before
