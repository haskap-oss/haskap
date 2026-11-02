# tests/planning/test_collaboration_workflows.py
# Purpose: Checks Build's team/competing choices keep their declared execution parameters.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.catalog import agent_settings
from harness.runtime import agent_profiles as ap
from harness.workflow import blueprints, v4
from tests.support import team_world as tw


def test_collaborate_and_compete_are_build_choices_with_execution_parameters():
    catalog = blueprints.blueprints()
    cards = {w["id"] for c in blueprints.library_categories() for w in c["workflows"]}
    assert {"implement-collaborate", "implement-compete"} <= set(catalog)
    assert not {"implement-collaborate", "implement-compete"} & cards
    build = blueprints.library_card(catalog["implement"])
    choice = next(o for o in build["options"] if o["id"] == "builders")
    assert {c["part"] for c in choice["choices"]} == {
        "implement", "implement-collaborate", "implement-compete"}

    cfg = tw.config()
    collaborate = agent_settings.attach(v4.build_parameters(
        cfg, ["implement-collaborate", "independent-review"],
        saved={"builder-helper": ap.Config("builder-helper", primary={})},
        children={"lead-builder": ["builder-helper"]}))
    assert collaborate["delegation"]["enabled"]
    board_agents = {aid for aid in collaborate["agents"]
                    if collaborate["effective_agent_settings"][aid]["communication"] == "board"}
    assert "builder-a" in board_agents
    assert any(aid.startswith("builder-a--") for aid in board_agents), board_agents
    assert collaborate["effective_agent_settings"]["security-reviewer"]["communication"] == "blind"

    compete = agent_settings.attach(v4.build_parameters(
        cfg, ["prepare", "implement-compete", "independent-review"]))
    assert compete["builders"] == 2
    assert {aid for aid in compete["agents"] if aid.startswith("builder-")} == {"builder-a", "builder-b"}
    assert compete["effective_agent_settings"]["security-reviewer"]["communication"] == "blind"
