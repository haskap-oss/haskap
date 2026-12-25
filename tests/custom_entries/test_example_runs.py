# tests/custom_entries/test_example_runs.py
# Purpose: The worked example a new entry starts from, really installed and run in its sandbox.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from tests.support.custom_entries_world import installed, needs_sandbox, put, usable


@needs_sandbox
def test_the_worked_example_runs_like_a_catalog_entry(jail, monkeypatch):
    put()
    usable()
    installed("custom-word-count", monkeypatch)
    (jail.dir / "ws" / "a.md").write_text("one two two", encoding="utf-8")
    task = jail.dir / "task.md"
    task.write_text("Count.\nshortest: 2\n", encoding="utf-8")
    events = []
    got = jail.run("custom-word-count", "count", inputs={"task": task}, on_event=events.append)
    assert got.status == "completed", got
    assert {o.name for o in got.outputs} == {"report", "words"}
    assert json.loads((jail.dir / "out" / "words.json").read_text())["words"] == 3
    assert events[0]["event"] == "adapter_started" and events[0]["entry_id"] == "custom-word-count"
    assert jail.seen == []
