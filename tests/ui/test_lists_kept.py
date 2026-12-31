# tests/ui/test_lists_kept.py
# Purpose: Checks that the lists the page asks for every few seconds are not made or sent again
#   while nothing changed, and are as soon as a conversation, a run or a turn did.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from harness.config import load_config
from harness.haskap_agents import conversation
from harness.ui import agents_routes, conversation_list, host_runs, server
from tests.support import host_records, signin

ROOT = Path(__file__).resolve().parents[2]
CHATS, TITLES, RUNS = "/api/agents/conversations", "/api/conversations", "/api/entry-runs"


# A UI server on a free port, its records in the test's own folder, with a session.
# Returns: yields (its base URL, the session, its state); shuts it down afterwards.
@pytest.fixture
def ui(tmp_path, monkeypatch):
    signin.enroll()
    srv = server.serve(config=load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"}), config_path=ROOT / "config/pipeline.yaml",
        tickets_root=tmp_path / "tickets", port=0)
    state = srv.RequestHandlerClass.state
    state.host_runs_root = tmp_path / "host-runs"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, signin.owner_session(base), state
    srv.shutdown()
    srv.server_close()


# Asks for a list as the page does, naming the answer it has.
# Returns: (status, the answer, its ETag).
def _ask(ui, path, etag='""'):
    status, got, headers = signin.call(ui[0], path, session=ui[1], headers={"If-None-Match": etag})
    return status, got, headers["ETag"]


# Counts the calls of module.name, which still answers as it does.
# Returns: a list, one longer for each call.
def _made(monkeypatch, module, name):
    calls, real = [], getattr(module, name)
    monkeypatch.setattr(module, name, lambda *a, **k: calls.append(1) or real(*a, **k))
    return calls


def test_an_unchanged_list_is_neither_made_nor_sent_again(ui, monkeypatch):
    host_records.planner("planner-20260101-000000-aaaa")
    for path, module, name in ((CHATS, agents_routes, "sidebar"), (TITLES, conversation_list, "listing"),
                               (RUNS, host_runs, "listing")):
        made = _made(monkeypatch, module, name)
        status, got, etag = _ask(ui, path)
        # (The first reading may group conversations, which writes their store.)
        status, got, etag = _ask(ui, path)
        n = len(made)
        assert status == 200 and isinstance(got, dict)
        for _ in range(3):
            assert _ask(ui, path, etag)[0] == 304
        assert len(made) == n
        # Asked without naming one, or naming another, it is sent whole.
        assert _ask(ui, path, '"other"')[:2] == (200, got)
        assert signin.call(ui[0], path, session=ui[1])[:2] == (200, got)


def test_a_list_is_made_again_once_what_it_is_made_of_changed(ui, monkeypatch):
    for path in (CHATS, TITLES):
        etag = _ask(ui, path)[2]
        host_records.planner(f"planner-20260101-000000-{path[-4:]}")
        status, got, etag = _ask(ui, path, etag)
        rows = got["planner" if path == CHATS else "conversations"]
        assert status == 200 and f"planner-20260101-000000-{path[-4:]}" in [r["id"] for r in rows]
        _s, _g, etag = _ask(ui, path)
        next(conversation.store().glob("planner-*.json")).unlink()
        assert _ask(ui, path, etag)[0] == 200


def test_who_speaks_now_is_said_at_once(ui):
    cid = "planner-20260101-000000-aaaa"
    host_records.planner(cid)
    etag = _ask(ui, CHATS)[2]
    assert _ask(ui, CHATS, etag)[0] == 304
    with conversation._lock(cid):
        status, got, spoken = _ask(ui, CHATS, etag)
        assert status == 200 and got["planner"][0]["speaking"] is True
        assert _ask(ui, CHATS, spoken)[0] == 304
    assert _ask(ui, CHATS, spoken)[0] == 200


def test_a_running_run_is_looked_at_each_time_and_an_ended_one_is_not(ui, monkeypatch, tmp_path):
    made = _made(monkeypatch, host_runs, "listing")
    host_records.write_run(tmp_path / "host-runs", "host-w1", status={"status": "running"})
    # (Its process is this one, which its row is told to take for the run's.)
    monkeypatch.setattr(host_runs, "_drives", lambda pid, run_id: True)
    folder = tmp_path / "host-runs/host-w1/host"
    (folder / "live.json").write_text(f'{{"pid": {os.getpid()}}}')
    _s, got, etag = _ask(ui, RUNS)
    assert [r["state"] for r in got["runs"]] == ["running"]
    n = len(made)
    assert _ask(ui, RUNS, etag)[0] == 304
    assert len(made) == n + 1
    (folder / "live.json").unlink()
    (folder / "status.json").write_text('{"status": "ended", "outcome": "completed"}')
    status, got, etag = _ask(ui, RUNS, etag)
    assert status == 200 and got["runs"][0]["state"] == "ended"
    n = len(made)
    assert _ask(ui, RUNS, etag)[0] == 304 and len(made) == n


def test_a_list_is_made_again_after_a_while_whatever_its_files_say(ui, monkeypatch):
    made = _made(monkeypatch, conversation_list, "listing")
    _ask(ui, TITLES)
    etag = _ask(ui, TITLES)[2]
    n = len(made)
    monkeypatch.setattr(server, "KEPT_SECONDS", 0.0)
    assert _ask(ui, TITLES, etag)[0] == 304 and len(made) == n + 1


def test_a_list_needs_the_session_whatever_it_names(ui):
    etag = _ask(ui, CHATS)[2]
    assert signin.call(ui[0], CHATS, headers={"If-None-Match": etag})[0] == 401
