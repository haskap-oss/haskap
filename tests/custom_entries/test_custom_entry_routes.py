# tests/custom_entries/test_custom_entry_routes.py
# Purpose: The page's paths for custom entries (harness.ui.custom_entries_routes) and what they show
#   (harness.custom_entries.shown): an entry is only ever named, never a path; its folder opens on
#   this computer alone; approving takes the version shown; a file sent stays inert; and the one card
#   of a chat, stage by stage.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

from harness.custom_entries import folder, making, registry, sharing, shown, store
from harness.ui import custom_entries_routes as routes
from tests.support import custom_entries_world as world

ROOT = routes.ROOT
CID = "planner-" + "1" * 16


# One request's handler: ``local`` says whether the browser is on this computer. What was answered
# is in ``said`` ((status, payload)) and ``sent`` (a file).
class _Handler(SimpleNamespace):
    def _is_local(self):
        return self.local

    def _json(self, status, out):
        self.said = (status, out)

    def _download(self, data, name, kind):
        self.sent = (data, name)


# Returns: (status, payload) of GET ``path``, or of POST with ``body``.
def ask(path: str, body: dict | None = None, local: bool = True):
    h = _Handler(state=SimpleNamespace(), local=local, said=None, sent=None)
    assert (routes.get(h, ROOT + path) if body is None else routes.post(h, ROOT + path, body))
    return h.said if h.sent is None else h.sent


# The checks a request starts, only recorded. Returns: the slugs.
@pytest.fixture
def checks(home, monkeypatch):
    started = []
    monkeypatch.setattr(making, "check", lambda state, slug, body=None: (
        started.append(slug), (202, {"run_id": "host-20260101-000000-abcdef"}))[1])
    monkeypatch.setattr(making, "standing", lambda state, slug: None)
    return started


def test_a_folder_is_opened_by_its_entry_s_name_here_alone(home, monkeypatch, checks):
    world.put()
    opened = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: opened.append(argv))
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/" + name)
    assert ask("/e/word-count/open", {}, local=False)[0] == 403
    assert ask("/open", {}, local=False)[0] == 403 and opened == []
    assert ask("/e/word-count/open", {"path": "/etc"})[0] == 200
    assert ask("/open", {"path": "/etc", "slug": "../.."})[0] == 200
    assert [a[-1] for a in opened] == [str(folder.root() / "word-count"), str(folder.root())]
    for bad in ("/e/..%2f..%2fetc/open", "/e/../open", "/e/.hidden/open", "/e//etc/open"):
        status, out = ask(bad, {})
        assert status in (404, 409) and out["error"], bad
    assert len(opened) == 2


def test_the_section_lists_what_is_there_and_approves_what_was_shown(home, checks):
    where = world.put()
    status, out = ask("")
    row = out["entries"][0]
    assert status == 200 and (row["state"], row["name"]) == ("new", "Word count")
    says = {r["what"]: r["says"] for r in row["access"]}
    assert says["Your project"] == ["Reads the copy a run works on"]
    assert says["Internet and network"] == says["Accounts and keys"] == ["None"]
    assert says["Risk"] == ["Low"] and says["Model"] == ["Calls none"]
    assert row["made_by"]["who"] != "you"
    world.change(where, "README.md", "Counts", "Tallies")
    status, out = ask("/e/word-count/approve", {"seen": row["digest"]})
    assert status == 409 and "changed since you looked at it" in out["error"] and not checks
    assert registry.get("custom-word-count") is None
    seen = ask("")[1]["entries"][0]["digest"]
    assert ask("/e/word-count/approve", {"seen": seen})[1]["run_id"] and checks == ["word-count"]
    assert ask("")[1]["entries"][0]["state"] == "unchecked"
    store.checked("word-count", seen, [])
    assert ask("")[1]["entries"][0]["state"] == "ready"
    world.change(where, "README.md", "Tallies", "Adds up")
    assert ask("")[1]["entries"][0]["state"] == "changed"
    text = ask("/e/word-count/changes")[1]["text"]
    assert "-Tallies" in text and "+Adds up" in text


def test_a_file_sent_stays_inert_until_it_is_approved(home, checks):
    world.usable()
    data, _name = ask("/e/word-count/file")
    store.remove("word-count")
    store.purge("word-count")
    assert ask("/import", {"data": "not base64!"})[0] == 400
    assert ask("/import", {"data": base64.b64encode(b"PK junk").decode()})[0] == 409
    rid = ask("/import", {"data": base64.b64encode(data).decode()})[1]["received"]
    got = ask("")[1]
    assert got["entries"] == [] and got["received"][0]["received"] == rid and not checks
    assert got["received"][0]["state"] == "received" and not folder.slugs()
    assert ask(f"/received/{rid}/approve", {"seen": "0" * 64})[0] == 409 and not folder.slugs()
    assert ask(f"/received/{rid}/approve", {"seen": got["received"][0]["digest"]})[0] == 200
    assert checks == ["word-count"] and folder.slugs() == ["word-count"]
    assert registry.entries(usable=True) == {}
    for bad in ("/received/../approve", "/received/zz/approve", "/received/" + "0" * 16 + "/approve"):
        assert ask(bad, {"seen": "x"})[0] in (404, 409)


def test_removing_keeps_the_folder_in_trash_or_where_it_is(home, checks):
    world.usable()
    assert ask("/e/word-count/remove", {})[0] == 200
    assert not (folder.root() / "word-count").exists()
    assert [x["slug"] for x in ask("/trash")[1]["items"]] == ["word-count"]
    assert ask("/trash/word-count/restore", {})[0] == 200
    assert ask("")[1]["entries"][0]["state"] == "new"          # (Approved again before it is used.)
    seen = ask("")[1]["entries"][0]["digest"]
    store.checked("word-count", store.approve("word-count", seen).digest, [])
    assert ask("/e/word-count/remove", {"keep_folder": True})[0] == 200
    assert (folder.root() / "word-count" / "README.md").is_file()
    assert registry.get("custom-word-count") is None and ask("/trash")[1]["items"] == []


def test_what_is_shared_is_shown_first_with_what_stops_it(home, checks):
    where = world.put()
    world.change(where, "README.md", "Counts", "From /home/casey/tools. Counts")
    world.usable()
    out = ask("/e/word-count/outgoing")[1]
    assert {"tool/word_count.py", "adapter/runner.py"} <= {f["path"] for f in out["files"]}
    assert out["stops"][0]["said"].startswith("It cannot be sent: README.md names a folder")
    status, said = ask("/e/word-count/file")
    assert status == 409 and "README.md" in said["error"]


# What a person is told before adding one that can do much: each thing it can access, in plain words.
def test_everything_it_can_access_is_said(home):
    world.write("wide", {
        "summary": "Syncs contacts.", "sandbox": {"workspace": "rw", "needs": ["display"], "home": True},
        "network": {"hosts": ["api.crm.example"], "web": "public", "search": "haskap",
                    "local_ports": [5432]},
        "models": {"protocol": "openai-chat", "env": {"key": "TOOL_KEY"}},
        "accounts": ["github", {"id": "my-crm", "name": "My CRM", "what": "Reads its contacts.",
                                "fields": [{"env": "CRM_TOKEN", "label": "API token"}],
                                "hosts": ["api.crm.example"]}],
        "account_use": {"my-crm": {"required": True, "why": "to read contacts"}},
        "compute": {"gpu": "optional", "memory_mb": 65536}}, '["/bin/true"]')
    (row,) = ask("")[1]["entries"]
    says = {r["what"]: " | ".join(r["says"]) for r in row["access"]}
    assert says["Your project"] == "Reads and changes the copy a run works on"
    assert says["Internet and network"] == ("Every public website | Searches the web through Haskap | "
                                            "Programs on this computer, on ports 5432")
    assert says["Model"].startswith("Calls the run’s model")
    assert "GitHub (optional): " in says["Accounts and keys"]
    assert "My CRM (needed): to read contacts. It is given CRM_TOKEN, sent only to api.crm.example." \
        in says["Accounts and keys"]
    for x in ("a screen of its own", "your graphics card", "a folder it keeps between runs"):
        assert x in says["How it runs"]
    # (It acts with an account of the person's, so its risk is what a catalog entry's would be.)
    assert says["Risk"] == "High"


# One the person made and is changing goes on working; one that needs an account says so.
def test_an_edited_entry_and_a_missing_account_are_said(home, checks, monkeypatch):
    where = world.write("crm", {"accounts": [{"id": "my-crm", "name": "My CRM", "what": "Contacts.",
                                              "fields": [{"env": "CRM_TOKEN", "label": "Token"}]}],
                                "account_use": {"my-crm": {"required": True, "why": "to read"}}},
                        '["/bin/true"]')
    monkeypatch.setattr(making, "keep_current", lambda state: None)
    world.usable("crm", origin="made")
    (row,) = ask("")[1]["entries"]
    assert (row["state"], row["setup"], row["missing"]) == ("ready", True, ["My CRM"])
    (where / "README.md").write_text("Other words.\n", encoding="utf-8")
    (row,) = ask("")[1]["entries"]
    assert (row["state"], row["works"]) == ("edited", True)
    store.came_from("crm", "file", "Sam")
    (row,) = ask("")[1]["entries"]
    assert row["state"] == "changed"


# The one card of a chat: the offer, its making, what failed, what waits to be added, and that it
# was added, which is said for an hour; one a teammate sent comes first; Not now ends it.
def test_the_one_card_of_a_chat_stage_by_stage(home, monkeypatch):
    stands = {}
    monkeypatch.setattr(making, "standing", lambda state, slug: stands or None)
    offer = {"key": "run:r1", "from": {"kind": "run", "run_id": "r1"}, "name": "Word count",
             "need": "counting words"}
    monkeypatch.setattr(making, "offer", lambda state, v: None if store.declined("run:r1") else offer)
    v = {"id": CID, "runs": [{"run_id": "r1"}]}
    card = shown.card(None, v)
    assert (card["kind"], card["as"], card["need"], card["offer"]) == (
        "save", "entry", "counting words", "run:r1")
    store.making("word-count", "r2", "Word count", CID, "run:r1")
    stands.update(run_id="r2", state="running", problems=[])
    assert shown.card(None, v)["kind"] == "making"
    stands.update(state="failed", problems=["no sample"])
    card = shown.card(None, v)
    assert (card["kind"], card["problems"], card["offer"]) == ("failed", ["no sample"], "run:r1")
    world.put()
    store.came_from("word-count", "made", run="r2")
    store.checked("word-count", store.view("word-count").digest, [])
    stands.update(state="passed", problems=[])
    card = shown.card(None, v)
    assert (card["kind"], card["state"], card["passed"], card["offer"]) == (
        "ready", "new", True, "run:r1")
    store.decline("run:r1")                                    # (Not now.)
    assert shown.card(None, v) is None
    store.approve("word-count", card["digest"])
    assert shown.card(None, v)["kind"] == "added"
    now = time.time()
    monkeypatch.setattr(shown.time, "time", lambda: now + shown.SAID_S + 60)
    assert shown.card(None, v) is None
    data, _name = sharing.packed("word-count")
    sharing.Received().take(data, "crew", "Mira", "u-1", "crew-1")
    assert shown.card(None, {**v, "crew": {"id": "crew-1"}})["kind"] == "received"
    assert shown.card(None, {**v, "crew": {"id": "crew-2"}}) is None


# The run page's name of a step says that it is custom, and who made it.
def test_a_run_names_it_as_custom(home):
    from harness.ui import host_runs

    world.usable(origin="made")
    e = host_runs._entry_view("custom-word-count")["entry"]
    assert e["name"] == "Word count (custom, made by you)" and e["credit"]["custom"] is True
    store.came_from("word-count", "crew", "Mira")
    assert host_runs._entry_view("custom-word-count")["entry"]["name"] == \
        "Word count (custom, made by Mira)"
