# tests/research_vision/test_search_fail_closed.py
# Purpose: Checks that a run's web tools and agent terminals fail closed when its kept
#   search permissions cannot be read, and that an agent the kept record does not hold
#   gets no web tool.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A permissions record that cannot be read (for_run raising, no definition, a policy
# that cannot be made) gives no agent web_search or fetch_url, no search route, a
# registry-only terminal, and one "limitation" row in research.jsonl saying why. An
# agent missing from the kept record, and a helper without a kept record, get nothing.
# A definition that keeps no record still has its permissions worked out at start. The
# calls take the real research.run and sdk_stages paths; nothing is sent.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.agents import sdk_stages
from harness.models import Role
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.research.search import UnavailableSearch
from harness.runtime import search_settings as ss
from harness.runtime import terminal_net
from tests.research_vision import test_role_web_tools as rw

world = rw.world            # the fixture, by name
# The planner's decision: the task searches, with Research and the builder.
SEARCH = {"search": {"use": True, "why": "Current compatibility information.",
                     "members": ["research", "builder"]}}


# Returns: The research.jsonl rows under run_dir ([] when there is none).
def _rows(run_dir: Path) -> list[dict]:
    f = Path(run_dir) / "research.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


# Returns: The terminal mode a role call by agent is given under research (as
#   sdk_stages.run_traced_role sets it), the previous mode restored.
def _terminal(role: Role, research, agent: str | None) -> str:
    tok = chain_mod.CURRENT_AGENT.set(agent)
    try:
        net = sdk_stages._terminal_network(role, research, None, {})
        try:
            return terminal_net.MODE.get()
        finally:
            terminal_net.MODE.reset(net)
    finally:
        chain_mod.CURRENT_AGENT.reset(tok)


# An error while reading the kept permissions gives no web tool to any role, no search
# route, a registry-only terminal for an agent Auto would have left open, and a recorded
# reason; the same team with readable permissions searches.
@pytest.mark.usefixtures("web_search_on")
def test_permissions_that_cannot_be_read_give_no_web_tool_and_say_why(world, monkeypatch):
    d = rw._definition(world, planner=SEARCH)
    readable = rw._research(world, d, world["tmp"] / "ok")
    assert readable.tools_for("rnd_compare", "research") == {"web_search", "fetch_url"}
    # Web search never opens a terminal: only Network in commands does.
    assert _terminal(Role.BUILDER, readable, "builder-a") == terminal_net.REGISTRIES

    # Raises as a damaged record would.
    def broken(*_a, **_k):
        raise ValueError("damaged search_policy")

    monkeypatch.setattr(sp, "for_run", broken)
    run_dir = world["tmp"] / "broken"
    r = rw._research(world, d, run_dir)
    assert r.policy.permissions.refusal and "could not be read" in r.policy.permissions.refusal
    for role, agent in (("rnd_compare", "research"), ("builder", "builder-a"),
                        ("dependency_check", "dependency-check")):
        assert r.tools_for(role, agent) == frozenset(), role
    assert not r.policy.resolve("claude-code").ok
    assert r.policy.resolve("claude-code").refusal == r.policy.permissions.refusal
    assert r.policy.paid_approved is False
    assert sp.helper_web(r.policy.permissions, {"web_search", "fetch_url"}, "research") == set()
    assert _terminal(Role.BUILDER, r, "builder-a") == terminal_net.REGISTRIES
    [row] = [x for x in _rows(run_dir) if x.get("kind") == "limitation"]
    assert row["code"] == "permissions_unreadable" and row["agent"] == "haskap"
    assert "could not be read" in row["message"]


# A run whose policy cannot be made at all (for_run_start: the CLI's setup) is still set
# up closed, never left without research: no tool, registry-only terminals, the reason in
# research.jsonl; a terminal started without any decision is registry-only and says so.
def test_a_run_start_that_cannot_make_its_policy_is_closed_and_recorded(world, monkeypatch):
    d = rw._definition(world, planner=SEARCH)

    # Raises as a malformed team's search limit would.
    def broken(*_a, **_k):
        raise RuntimeError("no limit")

    from harness.research import routes

    monkeypatch.setattr(routes, "search_limit", broken)
    run_dir = world["tmp"] / "start"
    r = research_run.for_run_start(d, run_dir=run_dir, keys={}, permitted=set())
    assert r.policy is not None and r.policy.permissions.refusal
    assert r.tools_for("rnd_compare", "research") == frozenset()
    assert _terminal(Role.BUILDER, r, "builder-a") == terminal_net.REGISTRIES
    assert any(x.get("code") == "permissions_unreadable" for x in _rows(run_dir))
    # No decision at all (no research, no mode): the package registries only.
    assert terminal_net.decide("builder") == terminal_net.REGISTRIES
    assert terminal_net.mode_for("builder") == terminal_net.REGISTRIES
    fields = terminal_net.started(Role.BUILDER)
    assert fields["terminal_network"] == terminal_net.REGISTRIES
    assert terminal_net.UNDECIDED in fields["terminal_notes"]


# A run without a definition keeps no permissions: nothing is allowed, and why is said.
def test_no_definition_allows_nothing(tmp_path):
    pol = research_run.policy_for(None, UnavailableSearch("none"))
    assert pol.permissions.refusal and not pol.permissions.allows("fetch_url", "research")
    r = research_run.RunResearch(run_dir=tmp_path, roles=research_run.web_tools_by_role(None),
                                 backend=UnavailableSearch("none"), policy=pol)
    assert r.tools_for("rnd_compare", "research") == frozenset()
    assert _rows(tmp_path)[0]["code"] == "permissions_unreadable"


# An agent the kept record does not hold gets nothing, fetch_url included, as a role call
# and as a helper; a helper without a kept record gets nothing either.
def test_an_agent_missing_from_the_kept_record_gets_no_web_tool(world):
    d = rw._definition(world, planner=SEARCH)
    kept = sp.persisted(d)
    assert "nobody" not in kept.agents
    assert not kept.allows("fetch_url", "nobody") and not kept.allows("web_search", "nobody")
    r = rw._research(world, d)
    # A role whose profile declares both tools, called as an agent the team does not have.
    r.roles = {**r.roles, "test_engineer": frozenset({"web_search", "fetch_url"})}
    assert r.tools_for("test_engineer", "nobody") == frozenset()
    assert sp.helper_web(kept, {"web_search", "fetch_url"}, "nobody") == set()
    assert sp.helper_web(None, {"web_search", "fetch_url"}, "research") == set()


# A definition that keeps no record has its permissions worked out at start from its
# parameters and the settings then: research searches with Settings on, and nothing with
# Settings off.
@pytest.mark.parametrize("enabled", [True, False])
def test_a_definition_without_a_record_computes_its_permissions_at_start(world, enabled):
    ss.save({"enabled": enabled})
    pol = research_run.policy_for({"version": 4, "parameters": {"search_limit": 6}},
                                  UnavailableSearch("none"))
    assert not pol.permissions.refusal
    r = research_run.RunResearch(run_dir=world["tmp"], roles=research_run.web_tools_by_role(None),
                                 backend=UnavailableSearch("none"), policy=pol)
    want = {"web_search", "fetch_url"} if enabled else set()
    assert r.tools_for("rnd_compare", "research") == want
