# tests/planning/test_plan_option_selection.py
# Purpose: Checks choosing a validated option preserves alternatives in the run's Start record.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from types import SimpleNamespace

from harness.record import events
from harness.ui import server
from tests.support import team_world as tw


def test_selected_option_and_alternatives_reach_run_start(tmp_path, monkeypatch):
    first = {"title": "Low budget", "when": "Choose a small change.", "recommended": False,
             "estimate": {"expected_requests": 8}, "giveups": ["no independent research"],
             "affordable": True, "reason": "", "time_estimated": False,
             "plan": {"stack": ["implement"], "builders": 1, "rounds": 1}}
    second = {"title": "Highest quality", "when": "Choose thorough evidence.", "recommended": True,
              "estimate": {"expected_requests": 16}, "giveups": ["more requests"],
              "affordable": True, "reason": "", "time_estimated": False,
              "plan": {"stack": ["evidence-research"], "builders": 1, "rounds": 2}}
    recommendation = {"options": [first, second]}
    monkeypatch.setattr("harness.decide.spec_session.load",
                        lambda _root, _sid: SimpleNamespace(
                            recommendation=recommendation, ticket_path="ticket.md", repo_path="",
                            test_command="", turns=[]))
    config_path = tw.CONFIG
    state = server.UIState(tw.config(), config_path, tmp_path / "tickets")
    got = state.setup("conversation", option=1)
    assert got["ok"]
    assert got["parameters"]["chosen_plan_option"] == 1
    assert got["parameters"]["plan_options"] == [
        {key: value for key, value in first.items() if key != "plan"},
        {key: value for key, value in second.items() if key != "plan"},
    ]
    assert got["parameters"]["stack"] == second["plan"]["stack"]
    started = events.RunStart(objective="Test", ticket_path="ticket.md", config="pipeline.yaml",
                              resumed_from="", plan_options=got["parameters"]["plan_options"],
                              chosen_plan_option=got["parameters"]["chosen_plan_option"])
    assert started.chosen_plan_option == 1
    assert started.plan_options[1]["title"] == "Highest quality"
