# tests/journeys/test_terminal_network_record.py
# Purpose: Checks each agent's terminal Downloads mode, independent of web search, and its start record.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The Documentation role and built-in CAD Builder are Offline by declaration. Other agents
# default to Open; Registries and explicit Offline still narrow the terminal. A helper never
# gets more than its lead. The production path is sdk_stages.run_traced_role under the run's
# per-agent chain. Stand-in accounts and scripted answers only.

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


# The effective Downloads row, never web search, selects and records the terminal mode.
@pytest.mark.parametrize("kept,custom_agent,mode", [
    (("off", False, False, sp.PROFILE_OFF), False, terminal_net.REGISTRIES),
    (("auto", False, True, sp.AUTO_NOT_NEEDED), False, terminal_net.OPEN),
    (("auto", True, True, sp.AUTO_TASK), True, terminal_net.OPEN),
    (("off", False, False, sp.PROFILE_OFF), False, terminal_net.NONE),
], ids=["registries", "default-open", "custom-open", "offline"])
def test_a_builders_terminal_follows_its_downloads(
        tmp_path, config, monkeypatch, apis, given, kept, custom_agent, mode):  # noqa: F811
    from harness.catalog import custom
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    apis.default = {"anthropic": {"tool": "finish", "args": BUILT}}
    monkeypatch.setenv("HASKAP_PYTHON_INDEX", "https://mirror.example.org/simple/")
    profile = custom.create({"name": "My builder", "template": "builder",
                             "capabilities": ["read_files", "edit_files", "run_commands"]}).id \
        if custom_agent else "builder"
    object.__setattr__(config, "effective_agent_settings",
                       {"builder": {"downloads": mode, "interrupts": "silent"}})
    w = _world(tmp_path, config, monkeypatch, "builder", profile,
               ("anthropic", MODEL_OF["anthropic"]))
    tok = research_run.RESEARCH.set(_kept(*kept))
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


# The built-in CAD Builder is Offline by declaration; a custom agent can choose Open explicitly.
@pytest.mark.parametrize("custom_agent,mode", [
    (False, terminal_net.NONE),
    (True, terminal_net.OPEN),
], ids=["builtin-cad-builder", "custom-cad-open"])
def test_a_cad_builders_terminal_follows_its_declared_downloads(
        tmp_path, config, monkeypatch, apis, given, custom_agent, mode):  # noqa: F811
    from harness.catalog import custom
    from harness.runtime import provider_keys
    from tests.support import provider_standin

    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    apis.default = {"anthropic": {"tool": "finish", "args": BUILT}}
    profile = custom.create({"name": "My CAD builder", "template": "builder",
                             "capabilities": ["read_files", "edit_files", "run_commands",
                                              "cad_modeling"]}).id if custom_agent else "cad-builder"
    object.__setattr__(config, "effective_agent_settings",
                       {"builder": {"downloads": mode, "interrupts": "silent"}})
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


# Downloads saves beside the other settings, freezes at Start and appears with its declared defaults.
def test_downloads_is_saved_frozen_and_shown_with_the_other_agent_settings(tmp_path):
    from harness.catalog import agent_settings, custom
    from harness.runtime import search_settings

    mine = custom.create({"name": "My builder", "capabilities": [
        "read_files", "edit_files", "run_commands"]})
    assert search_settings.save_profile_settings("builder", {"downloads": "registries"})["ok"]
    team = {"agents": {"builder-a": {"profile": "builder"}, "mine": {"profile": mine.id}}}
    frozen = agent_settings.attach(team)
    assert frozen["effective_agent_settings"]["builder-a"]["downloads"] == "registries"
    assert frozen["effective_agent_settings"]["mine"]["downloads"] == "open"
    assert search_settings.save_profile_settings("builder", {"downloads": "open"})["ok"]
    assert agent_settings.recorded(frozen)["builder-a"]["downloads"] == "registries"

    from harness.ui import server
    from tests.support import team_world as tw

    state = server.UIState(tw.config(), tw.CONFIG, tmp_path / "tickets")
    views = {v["id"]: v for v in state.agent_profiles()["profiles"]}
    assert views["builder"]["profile_settings"]["downloads"] == "open"
    assert views["documentation"]["setting_defaults"]["downloads"] == "offline"
    assert views["cad-builder"]["setting_defaults"]["downloads"] == "offline"
