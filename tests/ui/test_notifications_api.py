# tests/ui/test_notifications_api.py
# Purpose: Checks the notifications Haskap keeps (harness.runtime.notifications) and their API
#   through the real server (harness.ui.notifications_routes): the list is the owner's only and
#   every write is same-site; read, act, dismiss and clear change the one list every tab reads;
#   wrong bodies are 400 and unknown ids 404; the list keeps the last 50, what still needs the
#   person first; the settings are saved and checked; and the watcher records each change of
#   runs, conversations, pull requests and services once, from what it saw last (also across a
#   restart), with what needs the person done when it no longer does.
# Used by: pytest (scripts/run_tests.py collects it); no model, provider or outside service is
#   contacted.

from __future__ import annotations

import json
import urllib.request

from harness.runtime import notifications as store
from harness.runtime import private_json
from harness.ui import notifications_routes as watch
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture


def _post_from(u, path, body, origin):
    req = urllib.request.Request(u["base"] + path, data=json.dumps(body).encode(), method="POST")
    from tests.support import signin

    req.add_header(signin.HEADER, u["session"])
    req.add_header("Content-Type", "application/json")
    req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


# ------------------------------------------------------------------ the store

def test_one_open_item_per_thing_and_the_last_fifty_kept(tmp_path):
    a = store.record("approval", "Approval needed", "Push 4 commits.", "Run", key="run:x:decide",
                     action="Review")
    assert a and a["kind"] == "needs" and a["action"] == "Review" and not a["read"]
    assert store.record("approval", "Approval needed", "again", "Run", key="run:x:decide") is None
    store.record("done", "Haskap answered", "Plan it", "Conversation", action="ignored")
    v = store.view()
    assert [i["title"] for i in v["items"]] == ["Haskap answered", "Approval needed"]
    assert v["needs"] == 1 and v["unread"] == 2 and v["items"][0]["action"] == ""
    for n in range(60):
        store.record("done", f"Finished {n}")
    v = store.view()
    assert len(v["items"]) == store.KEEP == 50
    assert any(i["id"] == a["id"] for i in v["items"]), "what needs the person is kept first"
    assert v["items"][0]["title"] == "Finished 59"


def test_read_act_dismiss_and_clear():
    need = store.record("approval", "Approval needed", key="k1", action="Review")
    fail = store.record("failed", "#142 failed a check", key="k2", action="Open the run")
    done = store.record("done", "Run finished")
    assert store.mark_read([done["id"]]) == 1
    assert store.act(need["id"]) and store.act(fail["id"])
    by = {i["id"]: i for i in store.view()["items"]}
    assert by[need["id"]]["read"] and not by[need["id"]]["done"], "an approval waits until it is given"
    assert by[fail["id"]]["done"] and by[fail["id"]]["bad"], "a failure seen is done"
    assert store.view()["needs"] == 1
    assert store.dismiss(done["id"]) and not store.dismiss(done["id"])
    assert store.clear() == 1
    assert [i["id"] for i in store.view()["items"]] == [need["id"]]
    assert not store.act("n-nothing")


def test_settings_are_checked_and_saved():
    s = store.settings()
    assert s["system"] is False and s["sound"] is False and s["tray"] is False
    assert s["kinds"] == {"approval": True, "question": True, "failed": True, "done": False}
    assert s["quiet"] == {"on": False, "from": "22:00", "to": "08:00"} and s["problems"] == []
    got = store.save_settings({"system": True, "kinds": {"done": True}, "quiet": {"on": True, "from": "21:30"}})
    assert got["ok"], got
    s = store.settings()
    assert s["system"] and s["kinds"]["done"] and s["kinds"]["approval"]
    assert s["quiet"] == {"on": True, "from": "21:30", "to": "08:00"}
    for bad in ({}, {"system": "yes"}, {"kinds": {"done": 1}}, {"kinds": {"later": True}},
                {"quiet": {"from": "25:00"}}, {"quiet": {"on": "on"}}, {"push": True}):
        assert store.save_settings(bad)["ok"] is False, bad
    assert store.settings()["quiet"]["from"] == "21:30"


# ------------------------------------------------------------------ the API

def test_the_api_is_the_owner_s_and_same_site(ui):  # noqa: F811
    assert call(ui, "GET", "/api/notifications", session=False)[0] == 401
    assert call(ui, "POST", "/api/notifications/read", {"all": True}, session=False)[0] == 401
    assert call(ui, "POST", "/api/notifications/clear", {}, session=False)[0] == 401
    assert _post_from(ui, "/api/notifications/read", {"all": True}, "https://evil.example") == 403
    assert _post_from(ui, "/api/notifications/settings", {"sound": True}, "http://127.0.0.1:1") == 403
    assert store.settings()["sound"] is False
    status, v = call(ui, "GET", "/api/notifications")
    assert status == 200 and v["items"] == [] and v["needs"] == 0 and v["keep"] == 50
    assert v["settings"]["system"] is False


def test_the_api_changes_the_one_list(ui):  # noqa: F811
    need = store.record("question", "A question for you", "Which venue?", "Catalog · Paper Writer",
                        key="run:r1:ask", action="Answer", open={"kind": "entryrun", "id": "r1"})
    done = store.record("done", "Haskap answered", "Plan the onboarding", "Conversation")
    status, v = call(ui, "GET", "/api/notifications")
    assert status == 200 and [i["id"] for i in v["items"]] == [done["id"], need["id"]]
    assert v["needs"] == 1 and v["unread"] == 2 and v["items"][1]["open"] == {"kind": "entryrun", "id": "r1"}
    # Wrong bodies, unknown ids.
    assert call(ui, "POST", "/api/notifications/read", {})[0] == 400
    assert call(ui, "POST", "/api/notifications/read", {"ids": "n-1"})[0] == 400
    assert call(ui, "POST", "/api/notifications/read", {"ids": [1]})[0] == 400
    assert call(ui, "POST", "/api/notifications/read", {"ids": ["n-nothing"]})[0] == 404
    assert call(ui, "POST", "/api/notifications/act", {})[0] == 400
    assert call(ui, "POST", "/api/notifications/act", {"id": "n-nothing"})[0] == 404
    assert call(ui, "POST", "/api/notifications/dismiss", {"id": 3})[0] == 400
    assert call(ui, "POST", "/api/notifications/dismiss", {"id": "n-nothing"})[0] == 404
    assert call(ui, "POST", "/api/notifications/later", {})[0] == 404
    assert call(ui, "POST", "/api/notifications/settings", {"sound": "loud"})[0] == 400
    assert call(ui, "POST", "/api/notifications/settings", {"tone": "siren"})[0] == 400
    assert call(ui, "POST", "/api/notifications/settings", {"tone": 3})[0] == 400
    # Read, act, dismiss, clear.
    status, v = call(ui, "POST", "/api/notifications/read", {"ids": [done["id"]]})
    assert status == 200 and v["ok"] and v["unread"] == 1
    status, v = call(ui, "POST", "/api/notifications/act", {"id": need["id"]})
    assert status == 200 and v["unread"] == 0 and v["needs"] == 1
    status, v = call(ui, "POST", "/api/notifications/clear", {})
    assert status == 200 and v["cleared"] == 1 and [i["id"] for i in v["items"]] == [need["id"]]
    status, v = call(ui, "POST", "/api/notifications/dismiss", {"id": need["id"]})
    assert status == 200 and v["items"] == []
    status, got = call(ui, "POST", "/api/notifications/settings",
                       {"system": True, "sound": True, "tray": True, "quiet": {"on": True, "to": "07:15"}})
    assert status == 200 and got["ok"] and got["settings"]["quiet"]["to"] == "07:15"
    assert call(ui, "GET", "/api/notifications")[1]["settings"]["tray"] is True
    assert call(ui, "GET", "/api/notifications")[1]["settings"]["tone"] == "soft-ping"
    status, got = call(ui, "POST", "/api/notifications/settings", {"tone": "wooden-tick"})
    assert status == 200 and got["settings"]["tone"] == "wooden-tick" and store.settings()["sound"] is True
    # The old tones are gone: choosing one is refused, and one saved before reads as the default,
    # quietly (no problem said).
    assert call(ui, "POST", "/api/notifications/settings", {"tone": "marimba"})[0] == 400
    private_json.write_json(store._path(store.SETTINGS_NAME), {**store._load(store.SETTINGS_NAME), "tone": "chime"})
    s = store.settings()
    assert s["tone"] == "soft-ping" and not s.get("problems"), s
    store.record("done", "Run finished")
    status, v = call(ui, "POST", "/api/notifications/read", {"all": True})
    assert status == 200 and v["unread"] == 0


# ------------------------------------------------------------------ the watcher

class _State:
    tickets_root = None


def _scan(monkeypatch, planner=None, runs=None, notices=()):
    monkeypatch.setattr(watch, "_planner", lambda: planner)
    monkeypatch.setattr(watch, "_runs", lambda state: runs)
    monkeypatch.setattr(watch, "_sessions", lambda state: None)
    monkeypatch.setattr(watch, "_services", lambda after: ([n for n in notices if n["at"] > after], 100.0))
    return watch.scan(_State(), force=True)


def _run(state="running", **kw):
    row = {"state": state, "outcome": "", "reason": "", "goal": "Fix the login bug", "purpose": "",
           "point": "", "entry": "", "entry_name": "", "question": "", "browser": "", "pr": None}
    row.update(kw)
    return row


def test_the_watcher_says_each_change_once(monkeypatch):
    conv = {"c1": {"title": "Fix the login bug", "speaking": True, "asking": False, "stop": "", "runs": ["r1"]}}
    # The first read: what needs the person now; nothing that already finished.
    got = _scan(monkeypatch, conv, {"r1": _run("waiting"), "r0": _run("ended", outcome="completed")})
    assert [(i["title"], i["event"]) for i in got] == [("Approval needed", "approval")]
    assert got[0]["where"] == "Conversation · Fix the login bug" and got[0]["conversation"] == "c1"
    assert got[0]["open"] == {"kind": "entryrun", "id": "r1"} and got[0]["action"] == "Review"
    # Nothing changed: nothing said.
    assert _scan(monkeypatch, conv, {"r1": _run("waiting"), "r0": _run("ended", outcome="completed")}) == []
    # Haskap answered; the decision was given (the approval is done); its pull request failed a check.
    conv2 = {"c1": {**conv["c1"], "speaking": False}}
    pr = {"number": 142, "phase": "failed", "check": "Tests failed on Linux", "who": ""}
    got = _scan(monkeypatch, conv2, {"r1": _run("running", pr=pr), "r0": _run("ended", outcome="completed")})
    assert [(i["title"], i["kind"]) for i in got] == [("Haskap answered", "done"), ("#142 failed a check", "needs")]
    assert got[1]["words"] == "Tests failed on Linux" and got[1]["part"] == "pr-toast"
    v = store.view()
    approval = next(i for i in v["items"] if i["title"] == "Approval needed")
    assert approval["done"] and v["needs"] == 1
    # A question, then the run ends without finishing.
    got = _scan(monkeypatch, conv2, {"r1": _run("running", pr=pr, question="Which venue?")})
    assert [(i["title"], i["words"], i["action"]) for i in got] == [("A question for you", "Which venue?", "Answer")]
    got = _scan(monkeypatch, conv2, {"r1": _run("ended", outcome="failed", pr=pr)})
    assert [i["title"] for i in got] == ["The run failed"]
    assert next(i for i in store.view()["items"] if i["title"] == "A question for you")["done"]


def test_what_happened_while_haskap_was_closed_is_said_on_the_next_read(monkeypatch):
    _scan(monkeypatch, {}, {"r1": _run("running")})
    # (A restart: the watcher's own memory is gone; what it saw is kept with the list.)
    watch._LAST[0] = 0.0
    got = _scan(monkeypatch, {}, {"r1": _run("ended", outcome="completed")})
    assert [(i["title"], i["where"]) for i in got] == [("Run finished", "Run")]


def test_services_notices_and_a_question_said_once(monkeypatch):
    _scan(monkeypatch, {}, {})
    notices = [{"at": 101.0, "kind": "answering", "words": "Hermes is answering on Telegram.",
                "entry": "hermes", "point": "gateway", "name": "Hermes", "entry_name": "Hermes Agent"},
               {"at": 102.0, "kind": "asking", "words": "Hermes is waiting for your answer: which chat?",
                "run": "r9", "entry": "hermes", "point": "gateway", "name": "Hermes", "entry_name": "Hermes Agent"}]
    got = _scan(monkeypatch, {}, {"r9": _run("running", purpose="service", question="Which chat?")}, notices)
    assert [(i["title"], i["part"]) for i in got] == [("Hermes is answering", "service-toast"),
                                                      ("A question for you", "service-toast")]
    assert got[1]["open"] == {"kind": "entryrun", "id": "r9"} and got[1]["where"] == "Catalog · Hermes Agent"
    assert _scan(monkeypatch, {}, {"r9": _run("running", purpose="service", question="Which chat?")}, notices) == []


def test_a_crew_invite_needs_the_person_until_join_or_decline(monkeypatch):
    invites = {"crew-" + "a" * 16: {"name": "Hack-26", "host_name": "Sam Rivera"}}
    monkeypatch.setattr(watch, "_crew_invites", lambda: invites)
    got = _scan(monkeypatch, {}, {})
    assert [(i["title"], i["words"], i["event"], i["action"]) for i in got] == [
        ("Asked to join a crew", "Sam Rivera asked you to join Hack-26.", "question", "Answer")]
    assert got[0]["open"] == {"kind": "settings", "id": "crews"} and got[0]["where"] == "Crews"
    assert _scan(monkeypatch, {}, {}) == []
    invites.clear()                               # Join or Decline was chosen
    assert _scan(monkeypatch, {}, {}) == []
    assert next(i for i in store.view()["items"] if i["title"] == "Asked to join a crew")["done"]


def test_the_api_reads_the_sources_when_asked(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(watch, "_planner", lambda: {"c1": {"title": "T", "speaking": False, "asking": True,
                                                             "stop": "", "runs": []}})
    monkeypatch.setattr(watch, "_runs", lambda state: {})
    status, v = call(ui, "GET", "/api/notifications?scan=1")
    assert status == 200 and [i["title"] for i in v["items"]] == ["A question for you"], v
    assert v["items"][0]["open"] == {"kind": "planner", "id": "c1"} and v["needs"] == 1
