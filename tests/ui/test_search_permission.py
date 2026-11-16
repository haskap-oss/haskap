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

from harness.research import search_policy as sp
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


# The summary counts allowed, not needed and off-by-profile agents and names run-disabled
# search; every allowing reason reads "Allowed: " and every prohibiting reason "Off: " with words.
# The removed global Settings switch has no summary argument.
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
    assert perm.summary([rows[3]]) == "No agent searches; off by profile: Security reviewer."
    for reason in sp.ALLOWED:
        assert perm.of({"search": True, "reason": reason})["line"].startswith("Allowed: ")
    for reason in sp.PROHIBITED:
        got = perm.of({"search": False, "reason": reason})
        assert got["state"] == perm.OFF and got["line"].startswith("Off: ") and len(got["line"]) > 6, got
