# tests/entries/test_jcode_ambient.py
# Purpose: Tests jcode's ambient mode (adapters/jcode_adapter/ambient.py and its shim): off until the
#   person starts it on a project, a cycle of the pinned jcode's own in its jail, its messages and
#   its requests for permission brought to the person, and its next cycle started by Haskap at the
#   time it named, on that project, until it is turned off.
# Used by: pytest.

from __future__ import annotations

import json
import shutil
import sys
import time
import types

import pytest

from adapters.jcode_adapter import ambient, runner, wakes
from harness.entries import accounts, homes, registry
from harness.entries import run as entry_run
from harness.host import runs
from harness.runtime import notifications, private_json
from tests.entries.test_jcode_wakes import _item, _write, kept  # noqa: F401 - a fixture
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel

BEGIN = "Begin your ambient cycle"


# What a cycle leaves in ``own``, its next one named for ``wake``.
def _cycle(own, wake: str | None, summary="Merged two.", name="2026-01-01-080000"):
    (own / "transcripts").mkdir(exist_ok=True)
    (own / "transcripts" / f"{name}.json").write_text(json.dumps(
        {"status": "complete", "summary": summary}), "utf-8")
    (own / "state.json").write_text(json.dumps({
        "status": {"Scheduled": {"next_wake": wake}} if wake else "Idle", "total_cycles": 1}), "utf-8")


# The next cycle is given how the last ones went: never what a link in the folder of one led to.
@pytest.mark.skipif(sys.platform == "win32", reason="a link needs a right there")
@pytest.mark.parametrize("linked", ["transcripts", "transcripts/a.json"])
def test_a_link_a_cycle_leaves_gives_the_next_none_of_the_persons_files(kept, monkeypatch, tmp_path, linked):  # noqa: F811
    root, scratch = kept
    state = {"state": "running", "repo": str(scratch.parents[4] / "project")}
    monkeypatch.setattr(runs, "describe", lambda folder: state)
    persons = tmp_path / "persons"
    persons.mkdir()
    (persons / "a.json").write_text('{"summary": "MYKEY"}')
    own = wakes.begin(root, scratch, True)
    ambient.begin(root, scratch, own, "", True)
    _cycle(own, "2099-01-01T08:00:00Z")
    if linked == "transcripts":
        shutil.rmtree(own / linked)
        (own / linked).symlink_to(persons)
    else:
        (own / linked).symlink_to(persons / "a.json")
    assert "MYKEY" not in wakes.end(root, own)[1]
    again = wakes.begin(root, scratch, True)
    ambient.begin(root, scratch, again, "", False)
    assert "MYKEY" not in "".join(p.read_text() for p in again.rglob("*.json"))
    assert "MYKEY" not in "".join(p.read_text() for p in root.rglob("*.json") if not p.is_symlink()
                                  and not p.parent.is_symlink())


def test_it_is_off_until_started_and_then_wakes_when_it_said(kept, monkeypatch):  # noqa: F811
    root, scratch = kept
    state = {"state": "running", "repo": str(scratch.parents[4] / "project")}
    monkeypatch.setattr(runs, "describe", lambda folder: state)
    assert wakes.jobs(root) == []
    own = wakes.begin(root, scratch, True)
    key = ambient.begin(root, scratch, own, "Mind the docs.", True)
    (told,) = json.loads((own / "directives.json").read_text())
    assert told["text"] == "Mind the docs." and told["consumed"] is False
    (row,) = wakes.jobs(root)
    # (While a run of jcode's goes on, it waits.)
    assert row["next"] == "" and row["enabled"] and "project" in row["name"]
    _cycle(own, "2099-01-01T08:00:00Z")
    state["state"] = "done"
    # It set something for itself, which comes sooner.
    _write(own, [_item(1, target={"kind": "ambient"}, scheduled_for="2098-01-01T08:00:00Z")])
    assert wakes.end(root, own) == ("complete", "Merged two.") and wakes.end(root, own) == ("", "")
    (row,) = wakes.jobs(root)
    assert row["next"].startswith("2098-01-01T08:00") and row["last_status"] == "Merged two."
    assert row["run"] == {"from": "host-1", "task": f"wake: ambient_{key}"}
    # Turned off, it waits; what was set for it is then a wake-up like any other.
    wakes.turn(root, row["id"], False)
    rows = {r["id"]: r for r in wakes.jobs(root)}
    assert len(rows) == 2 and not rows[row["id"]]["enabled"]
    wakes.turn(root, row["id"], True)
    with pytest.raises(ValueError):
        wakes.turn(root, "ambient_none", True)
    # The next cycle is told how the last went, and only what is due.
    own = wakes.begin(root, scratch, True)
    ambient.begin(root, scratch, own, "", False)
    assert json.loads((own / "queue.json").read_text()) == []
    assert len(list((own / "transcripts").iterdir())) == 1
    assert json.loads((own / "state.json").read_text())["total_cycles"] == 1


def test_a_cycle_that_never_ended_is_tried_again_later(kept):  # noqa: F811
    root, scratch = kept
    own = wakes.begin(root, scratch, True)
    ambient.begin(root, scratch, own, "", True)
    assert wakes.end(root, own) == ("", "")
    (row,) = wakes.jobs(root)
    assert wakes._due({"scheduled_for": row["next"]}) > time.time() + 3600


# What is due is done in the cycle it was given to, and one asked for sooner than jcode's own shortest
# interval waits that long.
def test_what_was_due_is_done_once(kept):  # noqa: F811
    root, scratch = kept
    own = wakes.begin(root, scratch, True)
    ambient.begin(root, scratch, own, "", True)
    _cycle(own, "2020-01-01T08:00:00Z")
    _write(own, [_item(1, target={"kind": "ambient"})])
    wakes.end(root, own)
    own = wakes.begin(root, scratch, True)
    ambient.begin(root, scratch, own, "", False)
    (given,) = json.loads((own / "queue.json").read_text())
    assert given["context"] == "job 1"
    _cycle(own, "2020-01-01T08:00:00Z", name="2026-01-02-080000")
    wakes.end(root, own)
    (row,) = wakes.jobs(root)
    assert wakes._due({"scheduled_for": row["next"]}) > time.time() + 200


def _ctx(folder, answer=0):
    asked = []
    return asked, types.SimpleNamespace(
        folder=folder, entry=registry.get("jcode"), emit=lambda e: None,
        ask=lambda q, c: (asked.append((q, c)), {"answered": answer is not None, "choice": answer})[1])


# A message is Haskap's notification, and goes where the person connected; a key is in no error.
def test_its_messages_reach_the_person(tmp_path, monkeypatch):
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(accounts, "_STORE", [tmp_path / "accounts.json"])
    posted = []

    def post(ctx, url, data, headers):
        posted.append((url, data, headers))
        if "discord" in url:
            raise OSError("it answered 403")

    monkeypatch.setattr(ambient, "_post", post)
    _, ctx = _ctx(tmp_path / "s")
    assert ambient.message({"text": "Hello"}, ctx) == {"sent": True, "text": ""} and not posted
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_BOT_TOKEN": "1:tok", "JCODE_TELEGRAM_CHAT_ID": "7"})
    accounts.save("jcode-discord", {"JCODE_DISCORD_BOT_TOKEN": "dtok", "JCODE_DISCORD_CHANNEL_ID": "8"})
    accounts.save("jcode-ntfy", {"JCODE_NTFY_TOPIC": "mine"})
    got = ambient.message({"text": "The secret plan " * 300}, ctx)
    assert got["sent"] and got["text"] == "discord: it answered 403"
    assert [u.split("/")[2] for u, _, _ in posted] == [
        "api.telegram.org", "api.telegram.org", "discord.com", "ntfy.sh"]
    assert b"secret" not in posted[-1][1]
    items = notifications.view()["items"]
    assert [i["words"][:15] for i in items] == ["The secret plan", "Hello"]


def test_the_person_sees_all_it_asks_permission_for(tmp_path):
    asked, ctx = _ctx(tmp_path / "s", 1)
    got = ambient.permission({"request": {
        "id": "r1", "action": "edit", "description": "Fix the typo", "rationale": "It is wrong",
        "context": {"review": {"summary": "Fix the typo", "planned_steps": ["Edit a.md"],
                               "commands": ["git commit"], "risks": ["None"]}}}}, ctx)
    assert not got["sent"] and "denied" in got["text"]
    for w in ("edit: Fix the typo", "It is wrong", "- Edit a.md", "- git commit", "Risks"):
        assert w in asked[0][0]
    asked, ctx = _ctx(tmp_path / "t", None)
    assert "did not answer" in ambient.permission({"request": {"action": "x"}}, ctx)["text"]


# The pinned jcode's own cycle: it plans, tells the person, asks them, and goes on with their yes in a
# second cycle of the same run; then it names its next time, which Haskap keeps.
@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_a_cycle_of_the_pinned_jcode(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **k: ("hx-search", "g", ""))
    end = {"memories_modified": 1, "compactions": 0}
    ScriptedModel.scripts = {BEGIN: [
        ("bash", {"command": "env > env.txt"}),
        ("send_message", {"message": "I am looking around."}),
        ("websearch", {"query": "typos", "num_results": 20}),
        ("request_permission", {"action": "edit", "description": "Fix the typo", "rationale": "Wrong"}),
        ("end_ambient_cycle", {**end, "summary": "Waiting for a yes."}),
        ("text", "Done."),
        ("bash", {"command": "echo fixed > fixed.txt"}),
        ("end_ambient_cycle", {**end, "summary": "Fixed the typo.", "next_schedule": {
            "wake_in_minutes": 45, "context": "Look again"}}),
        ("text", "Done.")]}
    asked = []
    out = jcode_world.run(tmp_path, "Mind the docs.", point="ambient", choose=lambda q: 0, asked=asked)
    print(out, [t["function"]["name"] for t in ScriptedModel.seen[0]["body"]["tools"]])
    systems = [json.dumps(s["body"]["messages"]) for s in ScriptedModel.seen]
    assert out.status == "completed" and "Fixed the typo." in out.detail, out
    assert "Mind the docs." in systems[0]
    assert len(asked) == 1 and "Fix the typo" in asked[0]["question"]
    assert "The user approved it" in systems[-1]
    assert (tmp_path / "ws" / "fixed.txt").exists()
    assert "hx-" not in (tmp_path / "ws" / "env.txt").read_text()
    assert ScriptedModel.searched == [("Bearer hx-search", {"query": "typos", "max_results": 20})]
    assert any("https://example.org/a" in s for s in systems)
    said = [i["words"] for i in notifications.view()["items"]]
    assert any("I am looking around." in w for w in said) and any("Fixed the typo." in w for w in said)
    (row,) = wakes.jobs(homes.home("jcode") / runner.HOME_DIR)
    assert 40 * 60 < wakes._due({"scheduled_for": row["next"]}) - time.time() < 50 * 60
    # Haskap starts the next one as a wake-up, and it is told how the last went; its session is none
    # that ``resume: last`` goes on with.
    ScriptedModel.scripts = {BEGIN: [
        ("end_ambient_cycle", {**end, "summary": "Nothing new."}), ("text", "Done.")]}
    out = jcode_world.run(tmp_path, row["run"]["task"], point="wake", choose=lambda q: 0)
    assert out.status == "completed" and "Nothing new." in out.detail, out
    assert "Fixed the typo." in json.dumps(ScriptedModel.seen[0]["body"]["messages"])
    (row,) = wakes.jobs(homes.home("jcode") / runner.HOME_DIR)
    assert row["last_status"] == "Nothing new."


# Its next cycle is started by Haskap's schedules on the project it looks after, and none once off.
def test_haskap_starts_its_next_cycle(kept, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import schedules, services
    from harness.ui import host_runs

    root, scratch = kept
    own = wakes.begin(root, scratch, True)
    key = ambient.begin(root, scratch, own, "", True)
    _cycle(own, "2020-01-01T08:00:00Z")
    wakes.end(root, own)
    started, later = [], time.time() + 3600
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-4.1-mini")
    monkeypatch.setattr(host_runs, "root_of", lambda state: tmp_path / "runs")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        started.append(body), (202, {"run_id": "r1"}))[1])
    monkeypatch.setattr(services, "_describe", lambda state, run: None)
    e = registry.get("jcode")
    schedules.turn_job(e, f"ambient_{key}", False)
    assert schedules.tick(None, later) == [] and not started
    schedules.turn_job(e, f"ambient_{key}", True)
    assert schedules.tick(None, later) == [("jcode", "r1", "")]
    (body,) = started
    assert body["entry_point"] == "wake" and body["task"] == f"wake: ambient_{key}"
    assert body["works_on"] == "project" and body["on"] == tmp_path / "project"
