# tests/research_vision/test_search_one_resolver.py
# Purpose: Checks that every reader of a team's search permission (the routes, the run's
#   research setup, the broker's grants, the Start page, the pre-start review and paid
#   search) agrees with the one resolver, harness.research.search_policy, over whole
#   products of the settings.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import itertools

import pytest

from harness.research import routes
from harness.research import run as research_run
from harness.research import search_policy as sp
from harness.runtime import search_settings as ss
from harness.ui import search_view
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.team_world import sel

TASK = "Find the latest release of libfoo and its current documentation."


# Function-scoped fixture: scratch XDG directories, stand-in routes and a saved team
# with research on the Claude subscription and the dependency check on ChatGPT.
# Returns: The routes and the configuration.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    rts = tw.routes(monkeypatch)
    tw.save_team(rts, research=[sel("claude-code", tw.CLAUDE)],
                 dependency_check=[sel("chatgpt", tw.GPT2)])
    return {"rts": rts, "cfg": tw.config()}


# For every search_mode, with or without an older web_search setting, routes and the run's
# research read "off" the same way as the resolver: from search_mode alone (web_search is
# never read; a definition carrying it is refused, harness.record.run_build).
def test_the_run_level_is_read_one_way_from_search_mode():
    for mode, web in itertools.product((None, "profile", "enable", "disable"),
                                       (None, "off", "on")):
        params = {k: v for k, v in (("search_mode", mode), ("web_search", web)) if v}
        off = sp.run_mode(params) == sp.DISABLE
        assert off is (mode == "disable"), params
        assert routes.selection(params).off is off, params
        assert research_run.search_off(params) is off, params


# Saves the paid-search switch and the two profiles' settings, and builds the team's
# parameters with the given run level, connection, required flag and approval, the
# search policy attached.
# Returns: The parameters.
def _params(world, *, research, dependency, mode, connection, required, approved, paid):
    ss.save({"paid_enabled": paid})
    ss.save_profile("research", research)
    ss.save_profile("dependency-check", dependency)
    p = {**v4.build_parameters(world["cfg"]), "search_mode": mode,
         "allowance_approved": approved, "run_usd": 5.0}
    if connection:
        p["search_connection"] = connection
    if required:
        p["search_required"] = True
    return sp.attach(p, task_text=TASK)


# Returns: Every combination of the research and dependency-check settings, run level,
#   search connection, required, approved and paid flags.
def _product():
    return itertools.product(("auto", "on", "off"), ("auto", "off"),
                             ("profile", "enable", "disable"), ("", "kimi", "chatgpt"),
                             (False, True), (False, True), (False, True))


# Over every combination, the research agents, paid-search rows, broker grants and
# paid-search rule never name an agent the resolver does not allow; the dependency
# check's Auto reaches the broker; a required search the resolver rules out stops Start,
# and the pre-start review says it in Start's words.
@pytest.mark.usefixtures("web_search_on")
def test_who_searches_is_the_resolvers_answer_everywhere(world):
    rts = world["rts"]
    for research, dependency, mode, connection, required, approved, paid in _product():
        p = _params(world, research=research, dependency=dependency, mode=mode,
                    connection=connection, required=required, approved=approved, paid=paid)
        allowed = sp.searching_agents(p)
        case = (research, dependency, mode, connection, required, approved, paid)
        assert set(research_run.research_agents(p)) <= allowed, case
        assert {r["agent"] for r in research_run.paid_search_rows(p, rts)} <= allowed, case
        # The Dependency check under Auto may search (when it judges a
        # dependency, if the task does not already have it search): its
        # runtime is granted it.
        # (Every agent may search now, a saved Off ignored: only the run's Disable stops it.)
        dep_auto = mode != "disable"
        assert ("dependency-check" in allowed | sp.dependency_searchers(p)) is dep_auto, case
        grants, _ = routes.broker_grants(p, rts=rts)
        if dep_auto and connection != "kimi":
            assert "openai" in grants, case
        if not allowed and not dep_auto:
            assert grants == set(), case
        # Paid search: selected, the run allowed to search, paid search on,
        # and the spending approved; nothing else.
        paid_ok = connection == "kimi" and mode != "disable" and paid and approved and bool(allowed)
        assert (sp.paid_refusal(p) == "") is paid_ok, (case, sp.paid_refusal(p))
        if required:
            start = routes.start_refusal(p, rts=rts)
            if not allowed:
                assert start, case
            assert search_view.team(p, rts)["blocked"] == search_view._sentence(start), case
