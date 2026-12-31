# tests/entries/test_entry_kept.py
# Purpose: Checks what Hermes Agent keeps, as Settings > Memory and its Setup show it
#   (harness.entries.setup.kept, adapters/hermes_agent_adapter/kept.py): each thing by kind
#   (Skills, Memory, Sessions, Scheduled jobs, Other) with a readable name (a skill's own title,
#   "Apple Notes", never "apple-notes/SKILL.md"); its text as Markdown (a session as its
#   conversation, a job as its settings); Forget one at a time, the way Hermes itself would (a
#   skill's folder, a memory file, a session from its store that no run's merge brings back, a
#   job from its jobs file); its packages forgotten only while none of its runs runs; and the
#   routes answering the same. Stand-in files only.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import sqlite3

import pytest

from adapters.hermes_agent_adapter import sessions
from harness.entries import homes, registry, setup

SCHEMA = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT,
  started_at REAL NOT NULL, ended_at REAL, message_count INTEGER DEFAULT 0);
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
  role TEXT NOT NULL, content TEXT, tool_name TEXT, timestamp REAL NOT NULL,
  message_uid TEXT);
CREATE TABLE session_model_usage (session_id TEXT NOT NULL, model TEXT NOT NULL,
  PRIMARY KEY (session_id, model));
"""


def _db(path, rows):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for sid, title, msgs in rows:
        con.execute("INSERT INTO sessions VALUES (?, 'telegram', ?, 1800000000, NULL, ?)",
                    (sid, title, len(msgs)))
        for role, text in msgs:
            con.execute("INSERT INTO messages (session_id, role, content, timestamp, message_uid)"
                        " VALUES (?, ?, ?, 1800000000, ?)", (sid, role, text, sid + text[:4]))
    con.commit()
    con.close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "hermes-agent")
    h = homes.home("hermes-agent")
    for slug, text in (("apple/apple-notes", ("---\nname: apple-notes\ndescription: Manage Apple "
                        "Notes via memo CLI.\n---\n# Apple Notes\n\nUse memo.\n")),
                       ("creative/humanizer", ("---\nname: humanizer\n---\n# Humanizer: Remove AI "
                        "Writing Patterns\n")),
                       ("devops/sdlc-review", "---\nname: sdlc-review\n---\nNo heading.\n")):
        (h / "skills" / slug).mkdir(parents=True)
        (h / "skills" / slug / "SKILL.md").write_text(text, encoding="utf-8")
    (h / "skills" / ".hub" / "x").mkdir(parents=True)
    (h / "skills" / ".hub" / "x" / "SKILL.md").write_text("# Hidden\n", encoding="utf-8")
    (h / "memories").mkdir()
    (h / "memories" / "MEMORY.md").write_text("Likes short replies\n§\nUses fish shell\n", encoding="utf-8")
    (h / "memories" / "USER.md").write_text("Sam's timezone is PST\n", encoding="utf-8")
    (h / "cron").mkdir()
    (h / "cron" / "jobs.json").write_text(json.dumps({"jobs": [
        {"id": "j1", "name": "Morning summary", "prompt": "Summarise my inbox",
         "schedule": {"display": "every day at 08:00"}, "enabled": True}]}), encoding="utf-8")
    _db(h / "state.db", [("s1", "Trip plans", [("user", "Plan my trip"),
                                               ("assistant", "Here is a plan")]),
                         ("s2", None, [("user", "hi")])])
    (homes.programs(h) / "packages").mkdir(parents=True)
    (homes.programs(h) / "packages" / "facts.json").write_text(json.dumps({"rg": {"version": "1", "sha256": "a"}}), encoding="utf-8")
    return h


def test_it_lists_what_it_keeps_by_kind_with_readable_names(home):
    k = setup.kept(registry.get("hermes-agent"))
    kinds = {g["kind"]: [i["name"] for i in g["items"]] for g in k["groups"]}
    assert list(kinds) == ["skills", "memory", "sessions", "jobs", "other"]
    assert kinds["skills"] == ["Apple Notes", "Humanizer", "SDLC Review"]
    assert kinds["memory"] == ["Its notes", "What it knows about you"]
    assert kinds["sessions"] == ["Trip plans", "Session from Telegram"]
    assert kinds["jobs"] == ["Morning summary"] and kinds["other"] == ["Packages it installed"]
    skill = k["groups"][0]["items"][0]
    assert skill["detail"] == "Apple · Manage Apple Notes via memo CLI." and skill["size"] > 0
    assert next(i for i in k["groups"][1]["items"] if i["name"] == "Its notes")["detail"] \
        == "2 entries"
    assert k["summary"] == ("3 skills, 2 memory files, 2 sessions, 1 scheduled job, "
                            "1 other thing")
    assert k["size"] > 0 and k["changed"] > 0


def test_each_opens_as_markdown(home):
    e = registry.get("hermes-agent")
    name, text = setup.item_text(e, "skill:skills/apple/apple-notes")
    assert name == "Apple Notes" and "Use memo." in text
    _n, text = setup.item_text(e, "session:s1")
    assert "**You:** Plan my trip" in text and "**Hermes:** Here is a plan" in text
    _n, text = setup.item_text(e, "job:j1")
    assert "Summarise my inbox" in text and "every day at 08:00" in text
    for bad in ("skill:../../etc", "memory:cron/jobs.json", "session:nope", "x:y", ""):
        with pytest.raises(ValueError):
            setup.item_text(e, bad)


def test_forget_one_at_a_time_and_a_session_stays_forgotten(home, tmp_path):
    e = registry.get("hermes-agent")
    # A run that started before the person forgot s1 still holds it.
    run_db, base_db = tmp_path / "run.db", tmp_path / "base.db"
    sessions.start_copy(home / "state.db", run_db, base_db)
    assert setup.forget_item(e, "skill:skills/apple/apple-notes") == "Apple Notes"
    assert not (home / "skills" / "apple" / "apple-notes").exists()
    setup.forget_item(e, "memory:memories/USER.md")
    assert not (home / "memories" / "USER.md").exists()
    setup.forget_item(e, "job:j1")
    assert json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"] == []
    setup.forget_item(e, "session:s1")
    sessions.merge_back(run_db, base_db, home / "state.db")
    con = sqlite3.connect(home / "state.db")
    assert [r[0] for r in con.execute("SELECT id FROM sessions")] == ["s2"]
    assert con.execute("SELECT count(*) FROM messages WHERE session_id='s1'").fetchone()[0] == 0
    con.close()
    # Its packages only while none of its runs runs.
    with pytest.raises(ValueError, match="running now"):
        setup.forget_item(e, "other:packages", running=True)
    setup.forget_item(e, "other:packages")
    assert not (homes.programs(home) / "packages").exists()
    with pytest.raises(ValueError):
        setup.delete_home(e, running=True)


class _Handler:
    class state:
        host_runs_root = None

    def __init__(self):
        self.out = None

    def _json(self, status, doc):
        self.out = (status, doc)


def test_the_routes(home, monkeypatch, tmp_path):
    from harness.ui import entry_setup_routes as r

    _Handler.state.host_runs_root = tmp_path / "runs"
    h = _Handler()
    assert r.get(h, "/api/entry-memory", {"entry": ["hermes-agent"]})
    assert h.out[1]["entries"][0]["groups"][0]["items"][0]["name"] == "Apple Notes"
    assert r.get(h, "/api/entries/hermes-agent/kept-item", {"item": ["memory:memories/MEMORY.md"]})
    assert h.out[0] == 200 and "Likes short replies" in h.out[1]["text"]
    assert r.post(h, "/api/entries/hermes-agent/kept/forget", {"item": "job:j1"})
    assert h.out == (200, {"ok": True, "name": "Morning summary"})
    assert r.post(h, "/api/entries/hermes-agent/kept/forget", {"item": "job:j1"})
    assert h.out[0] == 409
