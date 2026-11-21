# tests/ui/test_run_connect.py
# Purpose: Checks the Connect a run's page offers in place (harness.ui.run_connect, host_runs'
#   "connect" and "again"): a run refused because a connection that makes images, the Gemini key
#   or an entry's own account was not connected lists exactly what is still not connected (from
#   its proxy log's refusals and its words of why it stopped); once connected, nothing is
#   listed; and the run can be started again as it was (same entry, way of working, model,
#   spending limit and task), as a new run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.runtime import gemini, images
from harness.ui import host_runs, run_connect
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_entry_start import LEAKS, ready  # noqa: F401 - the fixture


def _account(connected: bool) -> dict:
    return {"id": "elevenlabs", "name": "ElevenLabs", "what": "w", "url": "", "steps": [],
            "connected": connected, "fields": [], "entries": ["Podcastfy"]}


def test_what_a_run_needs_connected_is_found_and_goes_once_connected(tmp_path, monkeypatch):
    from harness.entries import accounts

    rows = [{"status": 403, "reason": images.CONNECT}, {"status": 200, "reason": ""},
            {"status": 403, "reason": gemini.CONNECT},
            {"status": 502, "reason": "no upstream key for kimi"}]
    (tmp_path / "proxy.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    connected: set[str] = {"kimi"}
    monkeypatch.setattr(run_connect, "_connected", lambda pid: pid in connected)
    monkeypatch.setattr(accounts, "status", lambda ids=None: [_account(False)])
    why = [("Podcastfy cannot run this: its ElevenLabs voices need your ElevenLabs account: "
            "connect it on Podcastfy's page (Setup)")]
    got = run_connect.needed(tmp_path, "podcastfy", why)
    assert [(n["kind"], n.get("id") or n["account"]["id"]) for n in got] == [
        ("provider", "openai"), ("provider", "openrouter"), ("provider", "gemini"),
        ("account", "elevenlabs")]
    assert got[0]["name"] == "OpenAI"
    # Connected since: nothing more to offer.
    connected |= {"openai", "openrouter", "gemini"}
    monkeypatch.setattr(accounts, "status", lambda ids=None: [_account(True)])
    assert run_connect.needed(tmp_path, "podcastfy", why) == []
    # An account its failure does not name is not offered.
    monkeypatch.setattr(accounts, "status", lambda ids=None: [_account(False)])
    assert run_connect.needed(tmp_path, "podcastfy", ["it failed"]) == []


def test_a_run_that_needed_a_connection_is_offered_connect_then_run_again(ui, ready,  # noqa: F811
                                                                           monkeypatch):
    state, started = ready
    status, out = call(ui, "POST", f"/api/catalog/{LEAKS}/start",
                       {"works_on": "project", "compute": "local", "max_usd": "3",
                        "task": "Scan for secrets", "request_id": "first"})
    assert status == 202, out
    rid = out["run_id"]
    (host_runs._ui_dir(state, rid) / "output.log").write_text(
        "the run could not go on: " + images.CONNECT + "\n")
    monkeypatch.setattr(run_connect, "_connected", lambda pid: False)
    status, v = call(ui, "GET", f"/api/entry-runs/{rid}")
    assert status == 200 and v["state"] == "not_started"
    assert [n["id"] for n in v["connect"]] == ["openai", "openrouter"]
    assert v["can_again"] is True
    monkeypatch.setattr(run_connect, "_connected", lambda pid: True)
    assert call(ui, "GET", f"/api/entry-runs/{rid}")[1]["connect"] == []
    status, again = call(ui, "POST", f"/api/entry-runs/{rid}/again", {})
    assert status == 202 and again["run_id"] != rid, again
    first, second = started[-2], started[-1]
    for flag in ("--model", "--max-usd"):
        assert second[second.index(flag) + 1] == first[first.index(flag) + 1]
    assert [a for a in second if a.startswith("--goal=")] == ["--goal=Scan for secrets"]
    rec = json.loads((host_runs._ui_dir(state, again["run_id"]) / "started.json").read_text())
    assert rec["again_of"] == rid and rec["entry"] == LEAKS
    wf_old = (host_runs._ui_dir(state, rid) / "workflow.json").read_text()
    assert (host_runs._ui_dir(state, again["run_id"]) / "workflow.json").read_text() == wf_old
