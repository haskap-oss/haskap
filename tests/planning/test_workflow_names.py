# tests/planning/test_workflow_names.py
# Purpose: Checks the display-name rules for workflows listed from the built-in registries.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

from harness import catalog
from harness.catalog import custom
from harness.workflow import blueprints as bp
from harness.workflow import builtin_workflows


def _listed() -> list[dict]:
    blueprints = bp.blueprints()
    stepped = builtin_workflows.listing()
    rows = [t for c in bp.library_categories() for t in c["workflows"] + c["steps_workflows"]]
    return [{**t, "name": blueprints[t["id"]].name if t["id"] in blueprints
             else stepped[t["id"]]["name"]} for t in rows]


def _agent_names() -> set[str]:
    lib = catalog.library()
    return ({p.name for p in lib.profiles.values()}
            | {v.name for v in lib.variants.values()}
            | {a.name for a in custom.builtin_agents().values()})


def test_listed_workflow_names_are_unique():
    names = [t["name"].casefold() for t in _listed()]
    assert len(names) == len(set(names)), names


def test_listed_workflow_names_have_no_forbidden_punctuation_or_helpers_suffix():
    for t in _listed():
        name = t["name"]
        assert not any(x in name for x in (".", "·", ":")), (t["id"], name)
        assert "with helpers" not in name.casefold(), (t["id"], name)


def test_listed_workflow_names_do_not_name_an_agent():
    for t in _listed():
        name = t["name"].casefold()
        for agent in _agent_names():
            agent = agent.casefold()
            if " " in agent:
                assert not re.search(rf"(?<!\w){re.escape(agent)}(?!\w)", name), (t["id"], agent)
            else:
                assert name != agent, (t["id"], agent)
                assert not re.search(rf"\bwith\s+{re.escape(agent)}(?!\w)", name), (t["id"], agent)


def test_every_listed_workflow_has_best_for_and_no_part_is_listed():
    listed = _listed()
    assert all(t["best_for"].strip() for t in listed)
    assert not {t["id"] for t in listed} & set(bp.PARTS)
