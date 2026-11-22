# tests/memory/test_memory_files.py
# Purpose: Checks what Settings, Memory shows a project's memory as and the changes it makes
#   (harness.memory): the files built from the facts (facts.md by kind, decisions.md, notes.md,
#   each fact with where it came from and an out-of-date one marked); the notes for every
#   project, given with the facts of each project not left out while memory is on; and
#   forgetting a project or
#   everything, which harvesting the same runs does not bring back.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness import memory
from harness.memory.store import Fact, SqliteStore

RUN = {"type": "run", "run_id": "host-1"}


def _db(tmp_path) -> SqliteStore:
    return SqliteStore(tmp_path / "m.sqlite3")


def test_files_are_built_from_the_facts_by_kind(tmp_path):
    db, project = _db(tmp_path), str(tmp_path.resolve())
    db.put(Fact(project=project, kind="test_command", key="tc", text="Tests pass with: pytest -q",
                source=RUN, code_version="a" * 40))
    db.put(Fact(project=project, kind="decision", key="d", text="You approved run host-1.", source=RUN))
    f = db.put(Fact(project=project, kind="build", key="b", text="Builds with make", source=RUN))
    db.update(f.id, stale={"at": 1.0, "files": ["Makefile"]})
    v = memory.view(project, db=db)
    files = {x["name"]: x for x in v["files"]}
    assert list(files) == ["facts.md", "decisions.md"]
    facts = files["facts.md"]["text"]
    assert facts.startswith("# Checked facts\n")
    assert "## Test command that passed\n\n- Tests pass with: pytest -q (verified by Haskap in run host-1" in facts
    assert "code version `aaaaaaaaaa`" in facts
    assert "- Builds with make *(out of date)*" in facts
    assert files["facts.md"]["count"] == 2 and files["decisions.md"]["count"] == 1
    assert files["decisions.md"]["text"].startswith("# Your decisions\n")
    assert files["facts.md"]["bytes"] == len(facts.encode())


def test_notes_for_every_project_go_with_each_one_not_left_out(tmp_path, monkeypatch):
    db, project = _db(tmp_path), str((tmp_path / "p").resolve())
    (tmp_path / "p").mkdir()
    monkeypatch.setattr(memory, "store", lambda path=None: db)
    note = memory.add_note(memory.EVERYWHERE, "keep replies short", db=db)
    assert note.project == "*" and note.files == [] and note.code_version == ""
    assert memory.project_name("*") == "Everywhere"
    assert [f.text for f in memory.current(project, db=db)] == ["keep replies short"]
    assert [x["name"] for x in memory.view("*", db=db)["files"]] == ["notes.md"]
    # They have no switch of their own.
    assert not memory.settings.save(project="*", left_out=True)["ok"]
    memory.settings.save(project=project, left_out=True)
    assert memory.current(project, db=db) == [], "left out: nothing is given"
    v = memory.view(project, db=db)
    assert v["left_out"] is True and v["on"] is False and v["memory_on"] is True
    memory.settings.save(project=project, left_out=False)
    memory.settings.save(on=False)
    assert memory.current(project, db=db) == [], "memory off: nothing is given"
    # Still readable and editable while off.
    assert memory.add_note(project, "we ship on Fridays", db=db).text == "we ship on Fridays"


def test_forgetting_removes_facts_for_good(tmp_path):
    db = _db(tmp_path)
    a, b = str((tmp_path / "a").resolve()), str((tmp_path / "b").resolve())
    for p in (a, b):
        db.put(Fact(project=p, kind="build", key="b", text="make", source=RUN))
    assert memory.forget(a, db=db) == 1
    assert [r["project"] for r in db.overview()] == [b]
    # The same run's fact is not kept again once forgotten.
    assert db.put(Fact(project=a, kind="build", key="b", text="make", source=RUN)) is None
    assert memory.forget(None, db=db) == 1 and db.overview() == []
    assert db.matching("MAKE") == set()
    db.put(Fact(project=b, kind="build", key="c", text="Uses 100% of_the cache", source=RUN))
    assert db.matching("100%") == {b} and db.matching("of_t") == {b} and db.matching("zzz") == set()
