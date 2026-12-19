# tests/ui/test_entry_start_second.py
# Purpose: Checks the start form's second connection, on the real UI server signed in as the
#   owner (harness.ui.host_runs): it is offered only for an entry that takes two connections
#   (Ralph Orchestrator's review, whose reviewers then come from two model families); a start
#   with one passes it to `harness host run --second-model`; a second connection that is the
#   first's, one the entry does not work on, or one given to an entry that takes one, starts
#   nothing.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys

from harness.entries import install
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import (  # noqa: F401 - the fixture
    CONNS,
    GPT,
    _arg,
    form_of,
    ready,
    start_of,
)

RALPH = "ralph-orchestrator"
OPENAI = {"ref": "openai/gpt-6-luna", "route": "openai", "route_name": "OpenAI",
          "model": "gpt-6-luna", "connection": "api_key", "connection_name": "API key",
          "works": True, "why": ""}


def test_a_second_connection_is_offered_and_passed_only_where_it_is_taken(
        ui, ready, monkeypatch):  # noqa: F811
    from harness.ui import host_runs

    _state, started = ready
    if sys.platform == "win32":
        # Ralph Orchestrator, the one entry that takes two connections, has no Windows build:
        # what the form checks is the same on every computer, so it is checked as on Linux.
        monkeypatch.setattr(install, "platform_key", lambda: "linux-x64")
    monkeypatch.setattr(host_runs, "connections_for",
                        lambda m: [dict(c) for c in (*CONNS, OPENAI)])
    status, form = form_of(ui, RALPH)
    assert status == 200 and form["second_connection"] is True, form
    assert form_of(ui, GPT)[1]["second_connection"] is False
    base = {"task": "Review this change.", "works_on": "project", "compute": "local",
            "max_usd": "1", "model": CONNS[0]["ref"]}
    for second, why in ((CONNS[0]["ref"], "other than the first"),
                        (CONNS[1]["ref"], "works on as the second")):
        status, out = start_of(ui, RALPH,
                           {**base, "second_model": second})
        assert status == 400 and why in out["error"], out
    status, out = start_of(ui, GPT,
                       {**base, "works_on": "nothing", "second_model": OPENAI["ref"]})
    assert status == 400 and "takes one connection" in out["error"], out
    assert started == []
    status, out = start_of(ui, RALPH,
                       {**base, "second_model": OPENAI["ref"], "request_id": "two-1"})
    assert status == 202, out
    [argv] = started
    assert _arg(argv, "--model") == CONNS[0]["ref"]
    assert _arg(argv, "--second-model") == OPENAI["ref"]
