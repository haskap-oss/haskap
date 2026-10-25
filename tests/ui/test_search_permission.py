# tests/ui/test_search_permission.py
# Purpose: Checks that an agent's web search before Start is said as its effective
#   permission first, in the same words everywhere.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The same words appear on its card (setup page and team review), in the run's Web
# search section and on the preview graph, all from one record
# (harness.ui.search_permission over harness.research.search_policy); the route it
# searches through is said only when it may search.
# Stand-in connections only (tests.support.team_world); nothing is sent.

from __future__ import annotations

import pytest

from harness.research import search_policy as sp
from harness.runtime import search_settings as ss
from harness.ui import search_permission as perm
from harness.workflow import v4
from tests.research_vision import test_search_policy as tsp
from tests.support import team_world as tw

world = tsp.world                           # the stand-in connections (a fixture)
LOOKUP = tsp.EXAMPLES[1][0]                     # recent developments: Auto searches
REFACTOR = tsp.EXAMPLES[2][0]                   # a pure refactor: Auto does not


# Builds a team with the research agent on the stand-in connections for `task` (other
# keyword arguments go to the run parameters).
# Returns: (the Web search team view, its policy rows by agent, the preview graph's
# web_search entries by agent).
def _views(world, **params):
    from harness.ui import review_graph, search_view
    from harness.workflow import agents

    task = params.pop("task")
    p = sp.attach({**tsp._team(world), **params}, task_text=task)
    derived = agents.derive(p)
    team = search_view.team(derived, world["rts"])
    checked = {"ok": True, "definition": v4.canonical(derived, world["cfg"], tw.CONFIG),
               "team": agents.team_view(derived, problems=[]), "problems": []}
    graph = {n["agent"]: n["web_search"] for n in review_graph.graph_of(checked)["nodes"] if n.get("web_search")}
    rows = {r["agent"]: r for r in team["policy"]["agents"]}
    return team, rows, graph


# On a pure refactor, Auto leaves research without search, said "Not needed for this
# task (Auto)." in the rows, the preview graph and the summary.
@pytest.mark.usefixtures("web_search_on")
def test_auto_not_needed_is_said_as_not_needed_not_as_a_route(world):
    team, rows, graph = _views(world, task=REFACTOR)
    r = rows["research"]
    assert r["search"] is False and r["reason"] == sp.AUTO_NOT_NEEDED
    assert r["permission"] == {"state": perm.NOT_NEEDED, "line": "Not needed for this task (Auto)."}
    # The preview says the same words, from the same record.
    assert graph["research"]["line"] == r["permission"]["line"]
    assert graph["research"]["state"] == perm.NOT_NEEDED
    assert team["policy"]["summary"].startswith("Search not needed for this task for "), team["policy"]["summary"]


# A research profile with web search Off is said off with that reason; allowed by name
# for the run, it is said allowed with both reasons, in the rows, the graph and the
# summary.
@pytest.mark.usefixtures("web_search_on")
def test_an_off_profile_is_said_off_with_its_reason_and_an_allowance_as_allowed(world):
    ss.save_profile("research", "off")
    team, rows, graph = _views(world, task=LOOKUP)
    r = rows["research"]
    assert r["permission"] == {"state": perm.OFF, "line": "Off: its profile has web search Off."}
    assert graph["research"]["line"] == r["permission"]["line"]
    s = team["policy"]["summary"]
    assert "off by profile: " in s and "Research" in s.split("off by profile: ", 1)[1], s
    # Allowed for this run, by name: allowed, and why.
    ss.save_profile("research", "off")
    team, rows, graph = _views(world, task=LOOKUP, search_mode="enable", search_overrides=["research"])
    r = rows["research"]
    assert r["permission"]["state"] == perm.ALLOWED
    assert r["permission"]["line"] == "Allowed: its profile has web search Off; you allowed it for this run."
    assert graph["research"]["line"] == r["permission"]["line"]
    assert team["policy"]["summary"].startswith("Search allowed for "), team["policy"]["summary"]


# The summary counts allowed, not needed and off-by-profile agents and names disabled
# and turned-off search; every allowing reason reads "Allowed: " and every prohibiting
# reason "Off: " with words.
def test_each_reason_has_its_words_and_the_summary_counts_truthfully():
    rows = [{"agent": "research", "name": "Research", "search": True, "reason": sp.AUTO_TASK},
            {"agent": "builder", "name": "Builder", "search": True, "reason": sp.RUN_ENABLED},
            {"agent": "builder-helper", "name": "Builder helper", "helper": True, "search": False,
             "reason": sp.PARENT_DENIED},
            {"agent": "security-reviewer", "name": "Security reviewer", "search": False,
             "reason": sp.PROFILE_OFF},
            {"agent": "design-reviewer", "name": "Architecture reviewer", "search": False, "reason": sp.PROFILE_OFF},
            {"agent": "docs", "name": "Documentation", "search": False, "reason": sp.AUTO_NOT_NEEDED}]
    assert perm.summary(rows, mode=sp.ENABLE) == (
        "Search allowed for 2 agents; not needed for this task for 1 agent (Auto); "
        "off by profile: Security reviewer, Architecture reviewer.")
    assert perm.summary(rows, mode=sp.DISABLE) == "No agent searches: web search is disabled for this run."
    assert perm.summary(rows, enabled=False) == "No agent searches: web search is turned off in Settings."
    assert perm.summary([rows[3]]) == "No agent searches; off by profile: Security reviewer."
    for reason in sp.ALLOWED:
        assert perm.of({"search": True, "reason": reason})["line"].startswith("Allowed: ")
    for reason in sp.PROHIBITED:
        got = perm.of({"search": False, "reason": reason})
        assert got["state"] == perm.OFF and got["line"].startswith("Off: ") and len(got["line"]) > 6, got
