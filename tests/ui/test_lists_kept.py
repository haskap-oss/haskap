# tests/ui/test_lists_kept.py
# Purpose: Checks that the lists the page asks for every few seconds are not made or sent again
#   while nothing changed, and are as soon as a conversation, a run or a turn did; and that of an open
#   conversation or run only what is new is sent.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import random
import threading
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.haskap_agents import conversation, drafts
from harness.platform import native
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


# Puts the parts of an answer together as the page does (index.html withParts).
def _with_parts(was, part):
    how, a = part[:2]
    if how == 1:
        return {**was, **{k: _with_parts(was[k], p) for k, p in a}}
    if how == 2:
        return [*was[:a], *part[3], *was[a + part[2]:]]
    if how == 3:
        return [_with_parts(v, dict(a)[i]) if i in dict(a) else v for i, v in enumerate(was)]
    return a


# Writes conversation cid with these messages.
def _say(cid, messages):
    host_records.planner(cid)
    path = conversation.store() / f"{cid}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "messages": messages}))


def test_of_an_open_conversation_only_what_is_new_is_sent(ui):
    cid = "planner-00000000000000aa"
    path = f"/api/agents/c/{cid}"
    said = [{"who": "person", "text": f"Line {i}. " + "The export stops half way. " * 20, "at": float(i)}
            for i in range(60)]
    _say(cid, said)
    _s, got, etag = _ask(ui, path)
    assert len(got["messages"]) == 60 and got["activity"]["now"]
    # Only the clock moved: nothing is sent.
    time.sleep(0.02)
    assert _ask(ui, path, etag)[0] == 304
    _say(cid, [*said, {"who": "haskap", "text": "It is the disk.", "at": 61.0}])
    status, new, later = _ask(ui, path, etag)
    assert status == 200 and set(new) == {"haskap_parts"} and len(json.dumps(new)) < 2000
    whole = signin.call(ui[0], path, session=ui[1])[1]
    mine = _with_parts(got, new["haskap_parts"])
    # (The time it was read comes with it, for the page's timers.)
    assert mine["activity"].pop("now") > got["activity"]["now"] and whole["activity"].pop("now")
    assert mine == whole and later != etag
    # The one before named by another session, or one not known: it is sent whole.
    other = signin.mint(label="Another browser")
    assert "messages" in signin.call(ui[0], path, session=other, headers={"If-None-Match": etag})[1]
    assert "messages" in _ask(ui, path, '"other"')[1]


def test_a_draft_that_grows_is_sent_alone(ui):
    cid = "planner-00000000000000aa"
    path = f"/api/agents/c/{cid}"
    _say(cid, [{"who": "person", "text": "The export stops. " * 200, "at": 1.0}])
    write = drafts.Writer(cid, "haskap")
    try:
        write("It")
        got, etag = _ask(ui, path)[1:]
        write("It is")
        new = _ask(ui, path, etag)[1]
        assert _with_parts(got, new["haskap_parts"])["drafts"] == {"haskap": "It is"}
        assert "messages" not in json.dumps(new)
    finally:
        write.close()


def test_a_run_looked_at_is_sent_again_only_when_it_changed(ui, tmp_path):
    host_records.write_run(tmp_path / "host-runs", "host-w1", status={"status": "ended", "outcome": "completed"})
    for path in (f"{RUNS}/host-w1", f"{RUNS}/host-w1/live", f"{RUNS}/host-w1/proposal"):
        status, got, etag = _ask(ui, path)
        assert status == 200 and got
        assert _ask(ui, path, etag)[0] == 304
    path = f"{RUNS}/host-w1"
    _s, got, etag = _ask(ui, path)
    (tmp_path / "host-runs/host-w1/host/status.json").write_text('{"status": "ended", "outcome": "failed"}')
    status, new, _e = _ask(ui, path, etag)
    new = _with_parts(got, new["haskap_parts"]) if "haskap_parts" in new else new
    assert status == 200 and new == signin.call(ui[0], path, session=ui[1])[1] != got


# Returns: ``value``, or one like it with something in it added, taken away, moved or made another.
def _changed(r, value):
    new = json.loads(json.dumps(value))
    at = new
    while isinstance(at, dict | list) and at and r.random() < 0.8:
        inner = at[(k := r.choice(list(at) if isinstance(at, dict) else range(len(at))))]
        if not isinstance(inner, dict | list) or not inner:
            break
        at = inner
    if isinstance(at, dict):
        at[r.choice(["a", "b", "__proto__", "é\u2028", *at])] = r.choice([None, 7, "é😀\ud83d" * 40, {"x": [1.5]}])
        if len(at) > 3 and r.random() < 0.3:
            del at[r.choice(list(at))]
    elif r.random() < 0.5 and at:
        k = r.randrange(len(at))
        at[k:k + r.randrange(3)] = []
    else:
        at.insert(r.randrange(len(at) + 1), {"n": r.random(), "text": "word " * r.randrange(80)})
    return new


def test_the_parts_sent_always_make_the_whole_answer():
    r = random.Random(20261231)
    kept, how = native.part("kept").Kept(), {"nothing": 0, "parts": 0, "whole": 0}
    first = {"messages": [{"text": "word " * 60, "at": i, "of": {"a": [i]}} for i in range(40)],
             "activity": {"turns": [{"id": i, "actions": [{"id": "x" * 40}] * 5} for i in range(9)], "now": 1.0}}
    for n in range(600):
        if n % 6 == 0:
            was = json.loads(json.dumps(first))
            body, etag = kept.answer("q", None, was, '""', ("activity", "now"))
            assert json.loads(body) == was
        new = was
        for _ in range(r.randrange(3)):
            new = _changed(r, new)
        if isinstance(new.get("activity"), dict) and "now" in new["activity"]:
            new = {**new, "activity": {**new["activity"], "now": float(n)}}
        got, etag = kept.answer("q", None, new, etag, ("activity", "now"))
        new = json.loads(json.dumps(new))
        got = json.loads(got or "null")
        if got is None:
            how["nothing"] += 1
            for x in (was, new):
                if isinstance(x.get("activity"), dict):
                    x["activity"].pop("now", None)
            assert json.dumps(was) == json.dumps(new)
            continue
        parts = isinstance(got, dict) and "haskap_parts" in got
        how["parts" if parts else "whole"] += 1
        made = _with_parts(was, got["haskap_parts"]) if parts else got
        assert json.dumps(made) == json.dumps(new)
        was = new
    assert how["nothing"] > 50 and how["parts"] > 200, how
