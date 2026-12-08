# tests/ui/test_run_naming.py
# Purpose: Checks how runs are titled (harness.ui.run_naming, harness.record.conversations):
#   concise automatic titles from the request, and a title the person gave kept.
# Used by: pytest (scripts/run_tests.py collects it).
# Every run is a synthetic record in the test's own folders, its audit records written by the real
# writers (tests/support/audit_fixture.py). No model is asked anything.

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.config import load_config
from harness.record import conversations as conv
from harness.ui import conversation_list, server
from tests.support import audit_fixture as af

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
T0 = datetime(2026, 10, 19, 8, 0, tzinfo=UTC)


# A UIState on the trial mode with the test's own runs and tickets folders.
@pytest.fixture
def state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    return server.UIState(config, CONFIG, tmp_path / "tickets")


# Writes run run_id's audit log: its start `minutes` after T0, asking `objective`.
# Returns: run_id.
def _run(state, run_id: str, minutes: int, *, objective: str = "o") -> str:
    at = T0 + timedelta(minutes=minutes)
    af.write(Path(state.runs_root) / run_id, af.run_start(ts=at, objective=objective))
    return run_id


# Returns: The light conversation list by id, and its projects by id.
def _listing(state) -> tuple[dict, dict]:
    out = conversation_list.listing(state)
    return {c["id"]: c for c in out["conversations"]}, {p["id"]: p for p in out["projects"]}


# Automatic titles come from the request, made concise without a model: background such as "The
# repository is empty." is never the title, Markdown is left out, a title is cut at a word to about
# 48 characters without trailing punctuation, and a title the person gave is kept.
def test_titles_come_from_the_request(state):
    asks = {"run-a": "Count a partial last page, within a small API spending limit",
            "run-b": "Count a partial last page, on the ChatGPT plan",
            "run-c": "Count a partial last page; a helper adds the empty-list test",
            "run-d": "The repository is empty. Add a **snake game** with `pytest` tests.",
            "run-e": "Hi! Can you fix the [login](https://example.invalid/x) bug? It crashes."}
    for i, (rid, request) in enumerate(asks.items()):
        _run(state, rid, i, objective=request)
    _run(state, "run-mine", 9, objective="Count a partial last page")
    conv.set_title(state.tickets_root, "run-mine", "My own title", kind="run")
    rows, _ = _listing(state)
    titles = {rid: rows[rid]["title"] for rid in [*asks, "run-mine"]}
    assert titles == {"run-a": "Count a partial last page, within a small API spending limit",
                      "run-b": "Count a partial last page, on the ChatGPT plan",
                      "run-c": "Count a partial last page; a helper adds the empty-list test",
                      "run-d": "Add a snake game with pytest tests",
                      "run-e": "Fix the login bug",
                      "run-mine": "My own title"}
    assert all(len(t) <= conv.REQUEST_TITLE_MAX and t[-1].isalnum() for t in titles.values())
    assert conv.request_title("The repository is empty.") == ""


# A long request ends at a clause end late enough to say enough; with none, at a word with an
# ellipsis, and a bracket still open is closed after it (never left unbalanced).
def test_long_titles_end_at_a_clause_or_with_an_ellipsis():
    assert conv.request_title("Count a partial last page, on the Claude subscription, with the "
                              "plan's usage shown") == "Count a partial last page, on the Claude subscription"
    assert conv.request_title("Count a partial last page, when the ChatGPT plan reaches its limit "
                              "and the API backup takes over") == \
        "Count a partial last page, when the ChatGPT plan reaches its…"
    assert conv.request_title("Count a partial last page (a run from before agents were recorded "
                              "in the format of today)") == \
        "Count a partial last page (a run from before agents were…)"
    assert len(conv.request_title("word " * 40)) <= conv.REQUEST_TITLE_MAX
