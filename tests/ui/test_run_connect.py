# tests/ui/test_run_connect.py
# Purpose: Checks the Connect a run's page offers in place (harness.ui.run_connect, host_runs'
#   "connect"): a run refused because a connection that makes images, the Gemini key or an
#   entry's own account was not connected lists exactly what is still not connected (from its
#   proxy log's refusals and its words of why it stopped); once connected, nothing is listed;
#   and a run with no conversation is never started again from its page (Haskap starts runs).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import gemini, images
from harness.ui import host_runs, run_connect
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import (  # noqa: F401 - the fixture
    LEAKS,
    form_of,
    ready,
    start_of,
)


def _account(connected: bool) -> dict:
    return {"id": "elevenlabs", "name": "ElevenLabs", "what": "w", "url": "", "steps": [],
            "connected": connected, "fields": [], "entries": ["ppt-master"]}


def test_what_a_run_needs_connected_is_found_and_goes_once_connected(tmp_path, monkeypatch):
    from harness.entries import accounts

    rows = [{"status": 403, "reason": images.CONNECT}, {"status": 200, "reason": ""},
            {"status": 403, "reason": gemini.CONNECT},
            {"status": 502, "reason": "no upstream key for kimi"}]
    (tmp_path / "proxy.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    connected: set[str] = {"kimi"}
    monkeypatch.setattr(run_connect, "_connected", lambda pid: pid in connected)
    monkeypatch.setattr(accounts, "status", lambda ids=None: [_account(False)])
    why = [("ppt-master cannot run this: its ElevenLabs voices need your ElevenLabs account: "
            "connect it on ppt-master's page (Setup)")]
    got = run_connect.needed(tmp_path, "ppt-master", why)
    assert [(n["kind"], n.get("id") or n["account"]["id"]) for n in got] == [
        ("provider", "openai"), ("provider", "openrouter"), ("provider", "gemini"),
        ("account", "elevenlabs")]
    assert got[0]["name"] == "OpenAI"
    # Connected since: nothing more to offer.
    connected |= {"openai", "openrouter", "gemini"}
    monkeypatch.setattr(accounts, "status", lambda ids=None: [_account(True)])
    assert run_connect.needed(tmp_path, "ppt-master", why) == []
    # An account its failure does not name is not offered.
    monkeypatch.setattr(accounts, "status", lambda ids=None: [_account(False)])
    assert run_connect.needed(tmp_path, "ppt-master", ["it failed"]) == []
    # (Nor is how any stands asked, which reads the whole catalog, each time a run is opened.)
    monkeypatch.setattr(accounts, "status", lambda ids=None: pytest.fail("asked"))
    assert run_connect.needed(tmp_path, "ppt-master", ["it failed"]) == []


def test_a_run_that_needed_a_connection_is_offered_connect_in_place(ui, ready,  # noqa: F811
                                                                           monkeypatch):
    state, started = ready
    status, out = start_of(ui, LEAKS,
                       {"works_on": "project", "compute": "local", "max_usd": "3",
                        "task": "Scan for secrets", "request_id": "first"})
    assert status == 202, out
    rid = out["run_id"]
    (host_runs._ui_dir(state, rid) / "output.log").write_text(
        "the run could not go on: " + images.CONNECT + "\n", encoding="utf-8")
    monkeypatch.setattr(run_connect, "_connected", lambda pid: False)
    status, v = call(ui, "GET", f"/api/entry-runs/{rid}")
    assert status == 200 and v["state"] == "not_started"
    assert [n["id"] for n in v["connect"]] == ["openai", "openrouter"]
    monkeypatch.setattr(run_connect, "_connected", lambda pid: True)
    assert call(ui, "GET", f"/api/entry-runs/{rid}")[1]["connect"] == []
    # A run with no conversation is never started again from its own page: Haskap starts runs
    # (the conversation's new round, harness.ui.run_finish, is the way to run it again).
    assert "can_again" not in call(ui, "GET", f"/api/entry-runs/{rid}")[1]
    assert call(ui, "POST", f"/api/entry-runs/{rid}/again", {})[0] == 404
    assert len(started) == 1
    rec = json.loads((host_runs._ui_dir(state, rid) / "started.json").read_text(encoding="utf-8"))
    assert rec["entry"] == LEAKS
