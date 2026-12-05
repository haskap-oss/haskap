# tests/ui/test_choice_says.py
# Purpose: Choices whose options behave differently say what the chosen one does (the line under
#   them changes with it): each option of Crew work, the merge methods, the Local model's thinking
#   budget and the crew rules has its own sentence, and Settings' switches and menus fill their
#   line from page/settings_kit.js setSays.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

from harness.crews import rules
from harness.github import publishing
from harness.providers import local_models

PAGE = Path(__file__).resolve().parents[2] / "harness" / "ui" / "page"


def test_each_option_has_its_own_sentence():
    assert set(rules.MODE_SAYS) == set(rules.MODES)
    assert set(publishing.MERGE_SAYS) == set(publishing.MERGE_METHODS)
    assert set(local_models.THINKING_SAYS) == {"auto", "set", "off"}
    for says in (rules.MODE_SAYS, publishing.MERGE_SAYS, local_models.THINKING_SAYS):
        lines = list(says.values())
        assert all(s.endswith(".") and len(s) < 160 for s in lines) and len(set(lines)) == len(lines)
    for r in rules.view(rules.factory()):
        lines = [c["says"] for c in r["choices"]]
        assert all(lines) and len(set(lines)) == len(lines), r["key"]


def test_the_rows_say_the_choice_in_force():
    # Each of these rows builds its line with setSays and says it again when a choice is kept.
    for name, count in (("crews.js", 2), ("running_settings.js", 1), ("trash.js", 1),
                        ("projects.js", 1), ("run_cards.js", 1), ("storage_settings.js", 1),
                        ("notifications.js", 1), ("request_limit.js", 2), ("local_params.js", 1),
                        ("entry_run.js", 1)):
        text = (PAGE / name).read_text(encoding="utf-8")
        assert text.count("setSays(") >= count, name
