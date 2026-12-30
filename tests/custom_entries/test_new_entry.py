# tests/custom_entries/test_new_entry.py
# Purpose: Checks New entry from the chat to its run: what Haskap is told when the conversation opens, the
#   card for each thing the person can give (a folder, a GitHub repository, only an idea), that nothing
#   starts and nothing is read before Start, what Start refuses, that Start pressed twice makes one run,
#   and that a program an agent wrote from an idea passes the same checks as any other.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.custom_entries import folder, kit, making, planning, registry, shown, store
from harness.haskap_agents import conversation, planner, saving
from harness.ui import custom_entries_routes as routes
from harness.ui import host_runs
from tests.custom_entries.test_custom_entry_routes import _Handler
from tests.custom_entries.test_making import WHO, writes
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener, say_installed
from tests.support import custom_entries_world as world

ABOUT = "Turns a folder of invoices into one spreadsheet, a line for each invoice."
SAID = "Make me a tool that turns a folder of invoices into one spreadsheet"


# A computer with one coding agent on one connection, whose runs are only recorded.
# Returns: {"state", "launched" (each run's record and what it was launched with), "home"}; "stands" is what
#   making.standing answers of every run (running until a test says otherwise).
@pytest.fixture
def pc(home, monkeypatch):
    launched: list[dict] = []
    stands = {"state": "running", "problems": []}
    say_installed(monkeypatch)
    monkeypatch.setattr(planner, "run_keys_note", lambda: "")
    monkeypatch.setattr(making, "agents", lambda: [{"id": "claude-code", "name": "Claude Code", "saved": False,
                                                    "installed": True}])
    monkeypatch.setattr(making, "models_for", lambda agent: [
        {"ref": CLAUDE, "model": "claude-haiku-5-5", "route_name": "Claude"}])
    monkeypatch.setattr(host_runs, "launch", lambda state, rid, record, **kw: (
        launched.append({"run_id": rid, **record, **kw}), (202, {"run_id": rid}))[1])
    monkeypatch.setattr(making, "standing", lambda state, slug: {
        **stands, "run_id": store.run_of(slug)["run_id"]} if store.run_of(slug) else None)
    return {"state": SimpleNamespace(host_runs_root=str(home / "runs")), "launched": launched,
            "home": home / "home", "stands": stands}


# Starts a New entry conversation in which the person said ``said`` and Haskap called propose_save with
#   ``a``. Returns: (its id, what Haskap was answered, what its turn was told).
def new_entry(a: dict, said: str = SAID, intent: str = "entry") -> tuple[str, str, str]:
    op, made = opener([[("call", saving.NAME, {"as": "entry", "asked": said[:40], "name": "Invoice table", "about": ABOUT,
                                               **a}), ("text", "Press Start when it is right.")]])
    conv = planner.create(said, CLAUDE, intent=intent)
    planner.first_turn(conv, op)
    return conv.id, str(made[0].results[0]), made[0].texts[0]


# The card of conversation ``cid``, and Start pressed on it (as the page does).
def card(pc, cid: str) -> dict | None:
    return shown.card(pc["state"], planner.get(cid))


def ask(pc, path: str, body: dict) -> tuple[int, dict]:
    h = _Handler(state=pc["state"], local=True, said=None, sent=None)
    assert routes.post(h, routes.ROOT + path, body)
    return h.said


def press_start(pc, cid: str, **body) -> tuple[int, dict]:
    return ask(pc, f"/chat/{cid}/save", {"offer": (card(pc, cid) or {}).get("offer"), "as": "entry", **body})


# ------------------------------------------------------------------ the conversation

# Haskap knows what the conversation is for, with its guide, looks in the catalog first and may be told
# no: it is not a plan, and no other agent joins it by itself.
def test_the_conversation_knows_it_is_for_an_entry(pc):
    cid, said, told = new_entry({"from": "idea"})
    assert "opened this conversation from New entry" in told and "[Guide: saving." in told
    assert "when an entry of the catalog already does it" in " ".join(told.split())
    assert "with Start" in said and "Nothing is made or read before that" in said
    v = planner.get(cid)
    assert v["intent"] == "entry" and v["task"] is None and conversation.load(planner.Planner, cid).doc["intent"] == "entry"
    from harness.haskap_agents import places
    assert places.view(v) is None


# Asked in any other chat, a program that is still an idea gets the same card; one that is there is saved
# from the usual one.
def test_any_chat_can_make_one(pc):
    assert card(pc, new_entry({"from": "idea"}, intent="")[0])["kind"] == "make"
    assert card(pc, new_entry({"from": "folder", "at": "/x/y"}, intent="")[0])["kind"] == "save"


# ------------------------------------------------------------------ what it is made from

# The three things the person can give: each is on the card as it is, with who makes it; only Start
# makes a run, of exactly that, whose agent is told what it has.
@pytest.mark.parametrize("kind", ["folder", "repo", "idea"])
def test_each_source_is_shown_then_made_on_start(pc, monkeypatch, tmp_path, kind):
    from tests.host.host_world import git_repo

    mine = pc["home"] / "tools" / "invoices"
    mine.mkdir(parents=True)
    (mine / "invoices.py").write_text("print('mine')\n", encoding="utf-8")
    git_repo(tmp_path / "gh" / "octo" / "invoices", {"main.py": "print('theirs')\n", "LICENSE": "MIT"})
    monkeypatch.setattr(making, "GITHUB", f"file://{tmp_path}/gh/")
    read: list = []
    copied, fetched = kit.copy_program, making._fetch
    monkeypatch.setattr(kit, "copy_program", lambda *a, **k: (read.append(a[0]), copied(*a, **k))[1])
    monkeypatch.setattr(making, "_fetch", lambda *a: (read.append(a[0]), fetched(*a))[1])
    at = {"folder": str(mine), "repo": "https://github.com/octo/invoices", "idea": ""}[kind]
    cid, said, _told = new_entry({"from": kind, "at": at})
    assert "Offered" in said, said
    got = card(pc, cid)
    assert (got["kind"], got["name"], got["about"]) == ("make", "Invoice table", ABOUT)
    assert got["place"] == at.removeprefix("https://") and got["from"]["kind"] == kind
    assert got["maker"] == {"agent": "Claude Code", "model": "claude-haiku-5-5", "usd": 0}
    assert not read and not pc["launched"] and not (pc["home"].parent / "runs").exists()

    status, out = press_start(pc, cid, name="Invoices in a table", request_id="r-1")
    assert status == 200 and out["run_id"], out
    [ran] = pc["launched"]
    assert ran["run_id"] == out["run_id"] and ran["custom_entry"] == {
        "slug": "invoices-in-a-table", "name": "Invoices in a table", "makes": True}
    docs = Path(ran["repo"])
    how = (docs / "HOW.md").read_text(encoding="utf-8")
    assert ABOUT in how and (docs / "entry").is_dir()
    if kind == "idea":
        assert not (docs / "source").exists() and "There is no program yet" in how and "source/" not in how
        assert "## The program you write" in how and not read
    else:
        name = {"folder": "invoices.py", "repo": "main.py"}[kind]
        assert (docs / "source" / name).is_file() and "source/" in how and "## The program you write" not in how and read
    assert card(pc, cid)["kind"] == "making"
    # Haskap is told once that it started.
    conv = conversation.load(planner.Planner, cid)
    assert "an agent is making Invoices in a table a custom entry now" in saving.note(conv) and saving.note(conv) == ""


# Where the model costs money the card says the most it may spend, and the run is held to exactly that.
def test_the_spending_limit_is_the_one_shown(pc, monkeypatch):
    monkeypatch.setattr(host_runs, "may_spend", lambda models: True)
    monkeypatch.setattr(making, "usual_usd", lambda state: 7.5)
    cid, _said, _told = new_entry({"from": "idea"})
    assert card(pc, cid)["maker"]["usd"] == 7.5 and press_start(pc, cid)[0] == 200
    assert pc["launched"][0]["max_usd"] == 7.5


# A path is shown with nothing hidden in it, so what is read on Start is what the person read.
def test_the_card_hides_nothing_of_a_path():
    assert planning.place({"kind": "folder", "path": "/home/me/a\u202egnp\nb é"}) == "/home/me/a\\u202egnp\\u000ab é"
    assert planning.place({"kind": "repo", "url": "https://github.com/a/b"}) == "github.com/a/b"
    assert planning.place({"kind": "idea"}) == "" and planning.place(None) == ""


# ------------------------------------------------------------------ refusals

# What cannot be offered is said to Haskap, and nothing is shown.
@pytest.mark.parametrize("a, why", [
    ({}, "from: idea"), ({"from": "idea", "about": ""}, "Say in about everything"),
    ({"from": "idea", "about": "x" * (making.MAX_ABOUT + 1)}, "at most 4000"),
    ({"from": "idea", "asked": "I never said this"}, "did not say that"),
    ({"from": "idea", "name": "Claude Code"}, "taken"),
    ({"from": "folder", "at": "tools/x"}, "full path"), ({"from": "repo", "at": "gitlab.com/a/b"}, "GitHub"),
])
def test_what_haskap_cannot_offer(pc, a, why):
    cid, said, _told = new_entry(a)
    assert "Not offered" in said and why in said, said
    assert card(pc, cid) is None and not pc["launched"]


# A folder that holds more than a program is refused when Start is pressed: their home, what holds it,
# Haskap's own data, saved keys, a link to one of them; nothing is copied, and the card stays to try again.
@pytest.mark.parametrize("which", ["home", "above", "data", "keys", "link", "gone", "empty"])
def test_a_folder_that_is_not_a_programs_is_refused_on_start(pc, monkeypatch, which):
    from harness import paths
    from harness.runtime import sandbox

    keys = pc["home"] / ".ssh"
    keys.mkdir()
    (keys / "id_rsa").write_text("a key", encoding="utf-8")
    monkeypatch.setattr(sandbox, "secret_paths", lambda: [keys])
    paths.data_dir().mkdir(parents=True, exist_ok=True)
    (pc["home"] / "link").symlink_to(keys)
    (pc["home"] / "nothing").mkdir()
    at = {"home": pc["home"], "above": pc["home"].parent, "data": paths.data_dir(), "keys": keys,
          "link": pc["home"] / "link", "gone": pc["home"] / "gone", "empty": pc["home"] / "nothing"}[which]
    cid, _said, _told = new_entry({"from": "folder", "at": str(at)})
    assert card(pc, cid)["place"] == str(at)
    status, out = press_start(pc, cid)
    assert status == 409 and out["error"] and not pc["launched"], out
    assert not list((pc["home"].parent / "runs").rglob("id_rsa")) and card(pc, cid)["kind"] == "make"
    # The same through Other agent or model.
    got = card(pc, cid)
    status, out = ask(pc, "/make", {"offer": got["offer"], "conversation": cid, "name": "Mine", "from": got["from"]})
    assert status == 409 and not pc["launched"], out


# Only the source the card showed is made: a page that names another gets the card's, and a card Haskap
# replaced meanwhile starts nothing.
def test_only_what_the_card_showed_is_made(pc):
    secret = pc["home"] / "diary"
    secret.mkdir()
    (secret / "me.txt").write_text("mine", encoding="utf-8")
    cid, _said, _told = new_entry({"from": "idea"})
    offer = card(pc, cid)["offer"]
    conv = conversation.load(planner.Planner, cid)
    conv.doc["save"] = {**conv.doc["save"], "id": "asked:other"}
    conv.save()
    for path, body in ((f"/chat/{cid}/save", {}), ("/make", {"conversation": cid})):
        status, out = ask(pc, path, {**body, "offer": offer, "as": "entry", "name": "Mine"})
        assert status == 409 and out["error"], out
    assert ask(pc, "/make", {"conversation": "planner-nope", "offer": offer})[0] == 404 and not pc["launched"]
    status, _out = ask(pc, "/make", {"conversation": cid, "offer": "asked:other", "name": "Mine", "about": ABOUT,
                                     "from": {"kind": "folder", "path": str(secret)}})
    assert status == 202 and not (Path(pc["launched"][0]["repo"]) / "source").exists()
    assert card(pc, cid)["kind"] == "making"


# With no words at all there is nothing for an agent to write.
def test_an_idea_needs_words(pc):
    status, out = making.start(pc["state"], {"from": {"kind": "idea"}, "name": "Nothing", "model": CLAUDE})
    assert status == 400 and out["error"] == "Say what it should do." and not pc["launched"]


# ------------------------------------------------------------------ pressed twice

# Start pressed twice, in one window or two, at once or later, is one run; once it failed, trying again is
# another, and once it passed there is nothing more to start.
def test_start_pressed_twice_makes_one_run(pc, monkeypatch):
    cid, _said, _told = new_entry({"from": "idea"})
    offer = card(pc, cid)["offer"]
    slow, real = threading.Event(), kit.write
    monkeypatch.setattr(kit, "write", lambda *a, **k: (slow.wait(5), real(*a, **k))[1])
    got: list = []
    press = lambda n: got.append(ask(pc, f"/chat/{cid}/save", {"offer": offer, "as": "entry", "request_id": f"window-{n}"}))
    both = [threading.Thread(target=press, args=(n,)) for n in range(2)]
    for t in both:
        t.start()
    time.sleep(0.3)
    slow.set()
    for t in both:
        t.join(30)
    assert [s for s, _o in got] == [200, 200] and len({o["run_id"] for _s, o in got}) == 1, got
    assert saving.note(conversation.load(planner.Planner, cid))
    press(3)
    assert got[-1][1]["run_id"] == got[0][1]["run_id"] and len(pc["launched"]) == 1
    assert saving.note(conversation.load(planner.Planner, cid)) == ""        # (Told once.)
    pc["stands"].update(state="failed", problems=["no sample"])
    failed = card(pc, cid)
    assert (failed["kind"], failed["from"]) == ("failed", {"kind": "idea"})
    assert ask(pc, "/make", {"conversation": cid, "offer": offer, "name": "Again", "about": ABOUT})[0] == 202
    assert len(pc["launched"]) == 2
    pc["stands"].update(state="passed", problems=[])
    world.put("again")
    press(4)
    assert len(pc["launched"]) == 2 and card(pc, cid)["kind"] == "ready"


# Not now: nothing starts, and the card does not come back.
def test_not_now_starts_nothing(pc):
    cid, _said, _told = new_entry({"from": "idea"})
    offer = card(pc, cid)["offer"]
    assert ask(pc, "/not-now", {"offer": offer})[0] == 200
    assert card(pc, cid) is None and ask(pc, f"/chat/{cid}/save", {"offer": offer, "as": "entry"})[0] == 409
    assert not pc["launched"]


# ------------------------------------------------------------------ the program an agent wrote

# From only an idea, the agent's own program goes the way of every other: Haskap's checks run it in the
# sandbox, a failure goes back, and it waits for the person's Add.
@world.needs_sandbox
def test_a_program_written_from_an_idea_is_checked_like_any_other(home, monkeypatch, capsys):
    world.with_uv(monkeypatch)
    kit.write(home / "docs", "Word count", making.gather(None, {"kind": "idea"}, home / "none") + "\n\nCount words.")
    assert not (home / "none").exists() and not (home / "docs" / "source").exists()

    def broken(entry):
        world.change(entry, "tool/word_count.py", '"report.md"', '"other.md"')

    seen = world.scripted_agent(monkeypatch, writes(broken), writes())
    code, _run = world.host_run(home, making.workflow("word-count", "Word count", WHO), home / "docs")
    assert code == 0, capsys.readouterr()
    assert len(seen) == 2 and "“count” did not finish" in seen[1]
    v = store.view("word-count")
    assert (v.state, v.passed) == ("new", True) and registry.get("custom-word-count") is None
    assert folder.digest(folder.of("word-count")) == folder.digest(world.EXAMPLE)
