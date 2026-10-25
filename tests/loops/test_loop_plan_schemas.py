# tests/loops/test_loop_plan_schemas.py
# Purpose: Checks that every loop answer schema keeps all its fields in the strict
#   form given to the plan runtimes (Codex, Claude Code).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A field named like a JSON-schema keyword ("title") must also survive, and an
# answer with every field must validate.

from __future__ import annotations

import json

from harness.loop.schemas import SCHEMAS
from harness.subscription import schema as sch


# Collects the dotted property paths of a JSON schema, following $ref, anyOf and
# array items.
# Returns: the set of paths such as "milestones.title".
def _props(s: dict, defs: dict, path: str = "") -> set[str]:
    while "$ref" in s:
        s = defs[s["$ref"].rsplit("/", 1)[-1]]
    out = set()
    for alt in s.get("anyOf") or []:
        out |= _props(alt, defs, path)
    for name, sub in (s.get("properties") or {}).items():
        out.add(f"{path}{name}")
        out |= _props(sub, defs, f"{path}{name}.")
    if isinstance(s.get("items"), dict):
        out |= _props(s["items"], defs, path)
    return out


# Checks that the strict schema of every model in harness.loop.schemas.SCHEMAS has
# the same property paths as its plain pydantic schema.
def test_the_strict_form_keeps_every_field():
    changed = {}
    for name, model in sorted(SCHEMAS.items()):
        plain = model.model_json_schema()
        strict = sch.strict(model)
        got, want = _props(strict, strict.get("$defs", {})), _props(plain, plain.get("$defs", {}))
        if got != want:
            changed[name] = {"lost": sorted(want - got), "added": sorted(got - want)}
    assert SCHEMAS and not changed, changed


# Checks that the strict milestone schema requires "title" and that an answer with
# titles parses.
def test_a_milestone_plan_with_titles_is_accepted():
    from harness.loop.schemas import MilestonesOut

    strict = sch.strict(MilestonesOut)
    item = strict["$defs"]["MilestoneOut"]
    assert "title" in item["properties"] and "title" in item["required"]
    answer = {"milestones": [{"id": "M1", "title": "Add", "requirement_ids": ["AC1"],
                              "done_when": "test_ac1 passes", "depends_on": []}],
              "completion": {"claims_done": [], "evidence": [], "uncertainties": [],
                             "unresolved": []}}
    assert sch.parse(MilestonesOut, json.dumps(answer)).milestones[0].title == "Add"
