# tests/review_gate/test_schemas.py
# Purpose: Checks that no structured-output schema in harness.agents.schemas uses a
#   field name the SDK reserves for its own response fields.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A reserved name only raises when the SDK resolves the tool, which happens once an
# agent runs, possibly several model calls into a run. This module finds it at once.

from __future__ import annotations

import inspect

from pydantic import BaseModel

from harness.agents import schemas
from harness.agents.schemas import RESERVED_FIELDS

SCHEMA_CLASSES = [
    obj
    for _, obj in inspect.getmembers(schemas, inspect.isclass)
    if issubclass(obj, BaseModel) and obj is not BaseModel
]


# Checks that the class discovery found the schema models, so the clash test is not
# vacuous.
def test_schema_classes_are_discovered():
    assert len(SCHEMA_CLASSES) >= 8


# Checks that no schema model declares a field listed in RESERVED_FIELDS.
def test_no_reserved_field_names():
    clashes = {cls.__name__: sorted(c) for cls in SCHEMA_CLASSES
               if (c := set(cls.model_fields) & RESERVED_FIELDS)}
    assert not clashes, f"SDK-reserved response_schema field(s) in use: {clashes}"
