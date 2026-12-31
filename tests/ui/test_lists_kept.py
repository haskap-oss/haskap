# tests/ui/test_lists_kept.py
# Purpose: Checks that the lists the page asks for every few seconds are not made or sent again
#   while nothing changed, and are as soon as a conversation, a run or a turn did; and that of an open
#   conversation or run only what is new is sent.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import fnmatch
import json
import os
import random
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.haskap_agents import conversation, drafts
from harness.platform import native
from harness.ui import agents_routes, conversation_list, host_runs, server
from tests.support import host_records, limit_world, signin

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


# Asks for a list as the page does, naming the answer it has, once what was written is older than a tick of the clock
#   (src/ui/kept.rs TICK; ``at_once``: at once).
# Returns: (status, the answer, its ETag).
def _ask(ui, path, etag='""', *, at_once=False):
    if not at_once:
        time.sleep(0.05)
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


# An open conversation whose view asks everything it may: a project with memory, guests, one a saved agent, a
# plan from a saved workflow, a key's spending. Returns its id.
def _rich(tmp_path):
    from harness.catalog import custom
    from harness.record import saved_workflows

    agent = custom.create({"name": f"Tester {len(custom.listing()['agents'])}", "template": "builder",
                           "description": "Tests it.", "purpose": "Tests a release.", "instructions": "Test it.",
                           "capabilities": ["read_files"], "limits": {"requests_per_call": 5, "timeout_minutes": 10}}).id
    cid = "planner-00000000000000bb"
    host_records.planner(cid)
    path = conversation.store() / f"{cid}.json"
    flow = {"kind": "haskap-host/1", "name": "w", "nodes": []}
    path.write_text(json.dumps({
        **json.loads(path.read_text()), "connection": "openrouter/anthropic/claude-opus-5.5",
        "project": {"path": str(tmp_path), "name": "mine"}, "from_workflow": {"id": "ws-0123456789", "name": "w"},
        "plan": [{"id": "a", "entry": "researcher"}], "workflow": flow, "task": {"title": "T", "version": 1},
        "guests": [{"id": g, "name": g, "connection": "claude-code/claude-opus-5-5"} for g in ("critic", agent)],
        "messages": [{"who": "guest", "guest": agent, "text": "Hello.", "at": 1.0}], "cards": [], "answers": []}))
    assert saved_workflows.get("ws-0123456789") is None
    return cid


def test_every_file_an_open_conversation_is_made_of_is_looked_at(ui, tmp_path):
    cid, opened, on = _rich(tmp_path), set(), [False]

    def seen(event, args):
        if on[0] and event in ("open", "os.listdir", "os.scandir") and isinstance(args[0], str | os.PathLike):
            opened.add(Path(args[0]))

    sys.addaudithook(seen)
    assert agents_routes.view(cid)[0] == 200
    on[0] = True
    status, v = agents_routes.view(cid)
    on[0] = False
    assert status == 200 and agents_routes.settled(v) and len(v["here"]["agents"]) == 2 and "spending" in v
    files, _mark = agents_routes.view_made_of(cid)
    looked = [(at, *parts.split("/")) for at, parts in files]

    def told(path):
        for at, *parts in looked:
            if path == at or path in [at.joinpath(*parts[:i]) for i in range(1, len(parts))]:
                return True
            names = path.relative_to(at).parts if path.is_relative_to(at) else ()
            if len(names) == len(parts) and all(fnmatch.fnmatchcase(n, p) for n, p in zip(names, parts, strict=True)):
                return True
        return False

    # (What Haskap ships does not change while it runs; a lock says nothing.)
    missed = [p for p in opened if not told(p) and not p.is_relative_to(ROOT) and p.suffix != ".lock"]
    assert opened and not missed, missed


def test_an_open_conversation_is_not_made_again_until_something_of_it_changed(ui, monkeypatch, tmp_path):
    from harness.haskap_agents import activity, floor
    from harness.runtime import agent_profiles, request_settings

    cid = _rich(tmp_path)
    path = f"/api/agents/c/{cid}"
    made = _made(monkeypatch, agents_routes, "view")
    etag = _ask(ui, path)[2]

    def same():
        n = len(made)
        assert _ask(ui, path, etag)[0] == 304 and len(made) == n

    def other():
        nonlocal etag
        n = len(made)
        status, _got, etag = _ask(ui, path, etag)
        assert len(made) == n + 1
        return status == 200

    same()
    same()
    write = drafts.Writer(cid, "critic")
    write("One")
    assert other()
    same()
    write("One risk")
    assert other()
    write.close()
    assert other()
    with conversation._lock(cid):
        assert other()
        turn = activity.begin_turn(cid, None, "haskap", "Haskap")
        assert other()
        same()
        activity.preparing(cid, "haskap", "propose_task")
        assert other()
        activity.end_turn(cid, None, turn)
        assert other()
    assert other()
    floor.of(cid).queue.append("critic")
    assert other()
    floor.reset()
    assert other()
    agent_profiles.set_agent_color("critic", "#123456")
    assert other()
    request_settings._path().write_text('{"planning": 77}')
    assert other()
    monkeypatch.setitem(agents_routes._ERRORS, cid, "It failed.")
    assert other()
    same()
    # Its record as an open session has it, changed and not saved yet.
    from harness.haskap_agents.planner import Planner

    live = conversation.load(Planner, cid)
    monkeypatch.setitem(conversation._LIVE, cid, live)
    assert _ask(ui, path, etag)[0] == 304
    same()
    live.add("planner", "Said, not saved.")
    assert other()
    same()
    live.doc["messages"][-1]["text"] += "!"
    assert other()


def test_an_answer_that_tells_the_time_left_is_made_each_time(ui, monkeypatch, tmp_path):
    cid = _rich(tmp_path)
    for more in ({"crew": {"id": "c", "role": "host"}}, {"crew": None, "stop": {"kind": "plan_limit"}}):
        path = conversation.store() / f"{cid}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **more}))
        made = _made(monkeypatch, agents_routes, "view")
        etag = _ask(ui, f"/api/agents/c/{cid}")[2]
        assert _ask(ui, f"/api/agents/c/{cid}", etag)[0] == 304 and len(made) == 2


# Whatever the clock says of a file, what it says now is told: one written again at once and as long as it was, one whose
# time was set back, and one replaced by another of the same length and time.
def test_a_file_changed_within_a_tick_of_the_clock_or_with_its_time_kept_is_seen(ui):
    cid = "planner-00000000000000aa"
    path, at = f"/api/agents/c/{cid}", conversation.store() / f"{cid}.json"
    _say(cid, [{"who": "person", "text": "wxyz", "at": 1.0}])
    record = at.read_text()

    def told(etag):
        return _ask(ui, path, etag, at_once=True)[0]

    for n in range(1, 60):
        etag = _ask(ui, path, at_once=True)[2]
        at.write_text(record.replace("wxyz", f"{n:04}"))
        assert told(etag) == 200, n
    for replaced in (False, True):
        etag, was = _ask(ui, path)[2], at.stat()
        assert told(etag) == 304
        new = at.with_name("new") if replaced else at
        new.write_text(record.replace("wxyz", "last" if replaced else "same"))
        os.utime(new, ns=(was.st_atime_ns, was.st_mtime_ns))
        if replaced:
            os.replace(new, at)
        assert (at.stat().st_mtime_ns, at.stat().st_size) == (was.st_mtime_ns, was.st_size)
        time.sleep(0.05)
        assert told(etag) == 200


# A mark taken of a file in the tick it was written in says nothing about the next look, and after it it does.
def test_a_file_just_written_is_not_taken_for_unchanged(tmp_path):
    mark = native.part("kept").mark
    places = [(tmp_path, "*.json")]
    for _ in range(20):
        (tmp_path / "a.json").write_text("{}")
        if time.time_ns() - (tmp_path / "a.json").stat().st_ctime_ns < 20_000_000:
            assert mark(places) != mark(places)
    time.sleep(0.05)
    assert mark(places) == mark(places)


# What changes a chat's page and is not the chat's: the next look tells it, just as a page that was opened then has it.
def test_a_change_of_settings_shows_on_the_next_look_at_a_chat_that_did_not_change(ui, monkeypatch, tmp_path):
    from harness import experiments
    from harness.access import web
    from harness.providers import accounts
    from harness.runtime import agent_profiles, language

    cid = _rich(tmp_path)
    path = f"/api/agents/c/{cid}"
    record = conversation.store() / f"{cid}.json"

    def limited(more):
        assert limit_world.hit_limit("claude-code", time.time() + 9000 + more)

    def stopped():
        record.write_text(json.dumps({**json.loads(record.read_text()), "connection": "claude-code/claude-sonnet-5",
                                      "stop": {"kind": "plan_limit", "error": "Limit."}}))

    changes = [
        ("language", lambda: language.save("fr"), None), ("language back", lambda: language.save("en"), None),
        ("an agent's colour", lambda: agent_profiles.set_agent_color("critic", "#654321"), True),
        ("signed out of one", lambda: accounts.disconnect("openrouter"), None),
        ("signed in to one", lambda: limit_world.connect(monkeypatch, "claude-code"), None),
        ("a connection off", lambda: accounts.set_permitted("claude-code", False), None),
        ("a connection on", lambda: accounts.set_permitted("claude-code", True), None),
        ("a plan limit no reply met", lambda: limited(0), None), ("a reply met it", stopped, True),
        ("the limit moved", lambda: limited(9000), True), ("the limit is over", lambda: accounts.clear_limit("claude-code"), True),
        ("experiments on", experiments.turn_on, None), ("experiments off", experiments.turn_off, None),
    ]
    _s, mine, etag = _ask(ui, path)
    for what, change, shows in changes:
        assert _ask(ui, path, etag)[0] == 304, what
        change()
        status, got, new = _ask(ui, path, etag, at_once=True)
        if status == 200:
            mine = _with_parts(mine, got["haskap_parts"]) if "haskap_parts" in got else got
            etag = new
        whole = signin.call(ui[0], path, session=ui[1])[1]
        for v in (mine, whole):
            v["activity"].pop("now", None)
        assert mine == whole, what
        assert shows is None or (status == 200) is shows, what
    # A browser that was signed out is told nothing, whatever it has.
    other = signin.mint(label="Another browser")
    known = signin.call(ui[0], path, session=other, headers={"If-None-Match": '""'})[2]["ETag"]
    assert signin.call(ui[0], path, session=other, headers={"If-None-Match": known})[0] == 304
    web.sign_out(other)
    assert signin.call(ui[0], path, session=other, headers={"If-None-Match": known})[0] == 401
