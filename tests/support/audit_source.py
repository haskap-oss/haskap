# tests/support/audit_source.py
# Purpose: Finds which audit events a piece of source records, read with `ast`.
# Used by: tests/review_gate/test_audit_events.py, tests/github/test_greenfield.py.
# Several tests assert that a branch records an event (that an exhaustion is not silent, that every
# terminal branch writes an outcome), and they check the source rather than exercising every
# branch, so a branch added later cannot quietly skip it. Events are recorded as
# `audit.record(events.Name(...))`; this maps each such call back to the event name on disk.
# These tests do not check the shape of what is recorded: the event class does, and pydantic
# refuses a construction missing a field.

from __future__ import annotations

import ast
from collections.abc import Iterator

from harness.record import events

_BY_CLASS = {cls.__name__: name for name, cls in events.EVENTS.items()}


# Yields every `events.Name(...)` construction under `node` as (event name, call node).
def constructed(node: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "events"
                and n.func.attr in _BY_CLASS):
            yield _BY_CLASS[n.func.attr], n


# The names of every event constructed under `node`.
def recorded(node: ast.AST) -> set[str]:
    return {name for name, _ in constructed(node)}
