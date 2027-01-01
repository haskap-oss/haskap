# tests/record/test_unified_library.py
# Purpose: Checks unified Library indexing (a host run's step outputs, uploads), deletion,
#   storage limits and tombstones.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness.documents import attachments
from harness.paths import data_dir
from harness.record import library, storage
from harness.ui import library_view


# Records the run output at run_dir/store (named name, of kind) the way a host run's audit log
# holds a step's output (adapter_finished), as the Library reads it
# (harness.record.library.run_outputs).
def _recorded(run_dir: Path, *, name: str, kind: str, store: str) -> None:
    from tests.support import host_records

    host_records.output(run_dir, name=name, kind=kind, path=store)


def _world(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    run_dir = tmp_path / "runs" / "run-1"
    (run_dir / "rec").mkdir(parents=True)
    (run_dir / "rec" / "report.md").write_text("same bytes", encoding="utf-8")
    _recorded(run_dir, name="report.md", kind="report", store="rec/report.md")
    original = attachments.create(tmp_path / "tickets", "same.txt", b"same bytes",
                                  attachments.Limits())
    return run_dir, original


def test_index_deduplicates_by_sha_and_delete_leaves_tombstone(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    rows = library.index([run_dir.parent], tmp_path / "tickets")
    assert len(rows) == 1 and len(rows[0]["uses"]) == 2
    assert rows[0]["size"] == 10
    monkeypatch.setattr(library, "active_uses", lambda _roots, _row: [])
    out = library.delete([run_dir.parent], [rows[0]["id"]])
    assert out["freed"] == 10 and out["tombstones"][0]["name"] == "report.md"
    assert library.tombstones()[-1] == out["tombstones"][0]
    assert out["tombstones"][0]["sha256"] == rows[0]["sha256"]
    assert out["tombstones"][0]["size"] == 10
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
    assert library_view.answer(state)["items"][0]["deleted"] is True


def test_active_run_file_cannot_be_deleted(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    monkeypatch.setattr(library, "active_uses", lambda _roots, _row: ["run-1"])
    with pytest.raises(ValueError, match="active run"):
        library.delete([run_dir.parent], [library.index([run_dir.parent], tmp_path / "tickets")[0]["id"]])
    assert (run_dir / "rec" / "report.md").exists()


# Only an explicit zero clears the person's limit. Byte counts must fit a finite number.
@pytest.mark.parametrize("body", [{}, [], {"limit_gb": True}, {"limit_gb": -1},
                                  {"limit_gb": float("nan")}, {"limit_gb": float("inf")},
                                  {"limit_gb": 1e308}, {"limit_gb": 10**400}])
def test_invalid_storage_changes_keep_the_saved_limit(tmp_path, monkeypatch, body):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    library_view.save_limit({"limit_gb": 1.5})
    with pytest.raises(ValueError, match="Storage limit"):
        library_view.save_limit(body)
    assert storage.limit_gb() == 1.5
    library_view.save_limit({"limit_gb": 0})
    assert storage.limit_gb() == 0


# A damaged settings file should not prevent the Library from opening or checking a write.
def test_unreadable_storage_number_uses_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1)
    path = storage.private_json.config_dir() / storage.FILE
    path.write_text('{"limit_gb": 1e400}')
    assert storage.limit_gb() == 0
    storage.check(tmp_path, 1, agent="upload")


def test_storage_limit_ends_a_write_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
    with pytest.raises(storage.StorageLimitReached):
        storage.check(tmp_path, 1, agent="builder-a")


def test_library_answer_filters_and_sorts(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
    answer = library_view.answer(state, search="run-1", sort="biggest")
    assert len(answer["items"]) == 1 and answer["storage"]["used"] == 10
    assert library_view.answer(state, search="nothing")["items"] == []
    with pytest.raises(ValueError, match="Recent or Biggest"):
        library_view.answer(state, sort="oldest")


# Showing files never waits for the count of all Haskap keeps, which looks at every file of every run.
def test_library_files_are_shown_without_counting_every_run(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
    (data_dir() / "kept").mkdir(parents=True)
    (data_dir() / "kept" / "a.bin").write_bytes(b"x" * 5000)
    whole = library_view.summary(state)
    assert whole["used"] == 10 and whole["other_haskap_data"] >= 4990 and whole["haskap_workspaces"] == 0

    counted = Mock(side_effect=AssertionError("counted"))
    monkeypatch.setattr(library, "bytes_below", counted)
    answer = library_view.answer(state)
    assert len(answer["items"]) == 1
    assert answer["storage"] == library_view.summary(state, counted=False) == {"used": 10, "limit_gb": 0}
    assert not counted.called


# Filtering the Library must not rebuild the index for the total or read the deletion
# history separately for each match.
def test_library_search_reads_the_index_and_deletion_history_once(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
    for name in ("match-one.txt", "match-two.txt"):
        attachments.create(state.tickets_root, name, name.encode(), attachments.Limits())
    page, again = Mock(wraps=library.page), Mock(wraps=library.used_of)
    tombstones = Mock(wraps=library.tombstones)
    monkeypatch.setattr(library, "page", page)
    monkeypatch.setattr(library, "used_of", again)
    monkeypatch.setattr(library, "tombstones", tombstones)

    answer = library_view.answer(state, search="match")
    assert {row["name"] for row in answer["items"]} == {"match-one.txt", "match-two.txt"}
    assert answer["storage"]["used"] == 10 + len("match-one.txt") + len("match-two.txt")
    assert (page.call_count, again.call_count, tombstones.call_count) == (1, 0, 1)

    empty = library_view.answer(state, search="nothing")
    assert not empty["items"] and empty["storage"]["used"] == answer["storage"]["used"]
    assert (page.call_count, again.call_count, tombstones.call_count) == (2, 0, 1)


# What was read of a file is held for the next listing: one that is another since is read again.
def test_a_listing_sees_a_file_that_changed_since_the_last_one(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tmp_path / "tickets")
    made = attachments.create(state.tickets_root, "notes.log", b"plain words", attachments.Limits())

    def listed():
        return {row["name"]: row for row in library_view.answer(state)["items"]}

    time.sleep(0.06)            # (a file just written is not held)
    before = listed()
    assert listed() == before and before["notes.log"]["label"] != "PNG"
    [original] = (state.tickets_root / "attachments").glob(f"{made['id']}/original")
    original.chmod(0o600)
    original.write_bytes(b"\x89PNG\r\n\x1a\nmore")
    after = listed()["notes.log"]
    assert (after["label"], after["size"]) == ("PNG", 12)
    with (run_dir / "audit.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"event": "host_ended", "kind": "failed"}) + "\n")
    # (Its report was in the Library as an upload, too.)
    assert set(listed()) == {"notes.log", "same.txt"} and len(listed()["same.txt"]["uses"]) == 1


# One record of an odd shape, one file that cannot be read or one folder that cannot be entered is that one's trouble:
# the page, the storage figures and every other file are there as before.
@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="made with file modes")
def test_one_odd_or_unreadable_thing_does_not_take_the_library_down(tmp_path, monkeypatch):
    run_dir, _ = _world(tmp_path, monkeypatch)
    (run_dir / "rec" / "report.md").write_text("of the run", encoding="utf-8")
    _recorded(run_dir, name="report.md", kind="report", store="rec/report.md")
    tickets = tmp_path / "tickets"
    state = SimpleNamespace(host_runs_root=run_dir.parent, tickets_root=tickets)
    good = library_view.answer(state)
    assert sorted(x["name"] for x in good["items"]) == ["report.md", "same.txt"]
    for i, record in enumerate((["a list"], 7, "text", None, {"name": {"a": 1}, "origin": 3, "sha256": [1], "id": 2})):
        folder = tickets / "attachments" / f"odd-{i}"
        folder.mkdir()
        (folder / "record.json").write_text(json.dumps(record), encoding="utf-8")
    (tickets / "attachments" / "odd-0" / "original").write_bytes(b"x")
    shut = attachments.create(tickets, "shut.txt", b"not to be read", attachments.Limits())
    (tickets / "attachments" / shut["id"] / "original").chmod(0)
    # In the run's own record: outputs that are none, two agents' attempts that are none, a line that is no record.
    with (run_dir / "audit.jsonl").open("a", encoding="utf-8") as fh:
        for row in ({"event": "adapter_finished", "state": "a", "outputs": 5}, {"event": "host_race", "attempts": 3.5},
                    {"event": "adapter_finished", "state": {"b": []}, "outputs": [4, {"path": ["x"]}, {"path": "\0"}]},
                    ["adapter_finished"]):
            fh.write(json.dumps(row) + "\n")
    # A run whose state is of an odd shape may be going on, so its files are taken as in use.
    odd = run_dir.parent / "run-odd"
    shutil.copytree(run_dir, odd)
    (odd / "rec" / "report.md").write_text("of the odd run", encoding="utf-8")
    (odd / "host" / "status.json").write_text("[1]", encoding="utf-8")
    folders = [tmp_path / "home" / "listed", run_dir.parent / "run-shut"]
    try:
        for folder in folders:
            folder.mkdir(parents=True)
            (folder / "a.txt").write_text("a", encoding="utf-8")
            folder.chmod(0o400)
        got = library_view.answer(state)
        assert [x for x in got["items"] if x["name"] == "same.txt"] == [x for x in good["items"] if x["name"] == "same.txt"]
        assert {x["name"] for x in got["items"]} == {"report.md", "same.txt"}
        assert library_view.summary(state)["used"] == got["storage"]["used"] >= good["storage"]["used"]
        assert library.index([run_dir.parent], tickets)
    finally:
        for folder in folders:
            folder.chmod(0o700)


def test_upload_limit_is_refused_before_bytes_are_written(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    storage.set_limit(1e-9)
    monkeypatch.setattr(storage, "used_bytes", lambda: 1)
    with pytest.raises(storage.StorageLimitReached):
        attachments.create(tmp_path / "tickets", "too-big.txt", b"x", attachments.Limits())
    assert not (tmp_path / "tickets" / "attachments").exists()


# The last attempt can finish at the same clock time as the first, or after a clock correction.
@pytest.mark.parametrize("seconds_back", [0, 60])
def test_last_attempt_replaces_older_outputs_even_when_time_does_not_advance(tmp_path, seconds_back):
    from datetime import timedelta

    from tests.support import host_records as hr

    first = hr.finished("write", {"report": ("report", "old.md", "draft"),
                                  "notes": ("report", "notes.md", "notes")})
    last = hr.finished("write", {"report": ("report", "new.md", "final")})
    extra = {"name": "report", "kind": "report", "path": "appendix.md", "sha256": hr.sha("extra")}
    last = last.model_copy(update={"ts": first.ts - timedelta(seconds=seconds_back),
                                   "outputs": [*last.outputs, extra]})
    run = hr.write_run(tmp_path, "run", evs=(first, last),
                       files={"old.md": "draft", "new.md": "final", "appendix.md": "extra",
                              "notes.md": "notes"})
    assert sorted(row["name"] for row in library.run_outputs(run)) == [
        "appendix.md", "new.md", "notes.md"]


# A host run's outputs are Library items as its audit log records them: the latest version of
# each step's output (an earlier run of the step makes way), named by its file, its kind kept,
# linked to the run's page and titled by the run's plan; a recorded path outside the run folder
# or a file no longer there is not listed, and a loop engine's artifacts.jsonl is not read.
def test_a_host_runs_outputs_are_library_items(tmp_path, monkeypatch):
    from harness.record import events
    from tests.support import host_records as hr

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    root = tmp_path / "host-runs"
    rid = "host-20261201-100000-aaaaaa"
    d = hr.write_run(root, rid, conversation="planner-0123456789abcdef", files={
        "host/nodes/report-1/outputs/report.md": "first draft",
        "host/nodes/report-2/outputs/report.md": "second draft",
        "host/nodes/chart-1/outputs/chart.png": "png bytes"},
        wf={**hr.plan_workflow(), "name": "CSV export"}, evs=(
        hr.finished("report", {"report": ("report", "host/nodes/report-1/outputs/report.md",
                                          "first draft")}),
        hr.finished("chart", {"chart": ("image", "host/nodes/chart-1/outputs/chart.png",
                                        "png bytes"),
                              "gone": ("image", "host/nodes/chart-1/outputs/gone.png", "x"),
                              "outside": ("image", "../elsewhere.png", "y")}),
        hr.finished("report", {"report": ("report", "host/nodes/report-2/outputs/report.md",
                                          "second draft")})))
    (tmp_path / "host-runs" / "elsewhere.png").write_text("y", encoding="utf-8")
    loop = tmp_path / "host-runs" / "run-20261019-old1"
    (loop / "rec").mkdir(parents=True)
    (loop / "rec" / "old.md").write_text("old", encoding="utf-8")
    (loop / "artifacts.jsonl").write_text(
        '{"event": "artifact", "id": "a", "name": "old.md", "kind": "report", "version": '
        '{"version": 1, "snapshot": "rec/old.md", "sha256": "", "update_key": "k"}}\n', encoding="utf-8")
    rows = library.index([root], tmp_path / "tickets")
    assert sorted((r["name"], r["kind"]) for r in rows) == [("chart.png", "image"),
                                                           ("report.md", "report")]
    report = next(r for r in rows if r["name"] == "report.md")
    assert report["sha256"] == hr.sha("second draft") and report["size"] == len("second draft")
    assert report["path"] == str((d / "host/nodes/report-2/outputs/report.md").resolve())
    [use] = report["uses"]
    assert use == {"kind": "run", "run_id": rid, "title": "CSV export",
                   "path": f"#entryrun/{rid}", "step": "report", "output": "report"}
    # The page's answer: searched by the run, its kind for a run's inputs, not used by a run
    # still going (this one has no live process and did not stop at a safe point).
    state = SimpleNamespace(host_runs_root=root, tickets_root=tmp_path / "tickets")
    answer = library_view.answer(state, search=rid)
    assert {r["name"] for r in answer["items"]} == {"report.md", "chart.png"}
    assert all(r["active_run"] == [] for r in answer["items"])
    assert next(r for r in answer["items"] if r["name"] == "report.md")["input_kind"] == "report"
    # While the run waits for the person, its files are used by an active run.
    hr.append(d, events.HostPaused(node="approve", reason="person"))
    (d / "host" / "status.json").write_text('{"status": "waiting", "node": "approve"}', encoding="utf-8")
    assert library_view.answer(state)["items"][0]["active_run"] == [rid]



# A run that ended without its result (Haskap's checks did not pass, rejected, a step failed)
# keeps nothing, as its page says: none of its files are in the Library. One that ended with its
# result, or is still going, has its files there; one that went on after an end counts as going.
def test_a_run_that_ended_without_its_result_keeps_nothing_in_the_library(tmp_path, monkeypatch):
    from harness.record import events
    from tests.support import host_records as hr

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    root = tmp_path / "host-runs"
    made = {"host/nodes/r-1/outputs/answer.md": "the answer"}
    out = hr.finished("research", {"answer": ("report", "host/nodes/r-1/outputs/answer.md",
                                              "the answer")})
    failed = hr.write_run(root, "host-20261201-100000-aaaaaa", files=made, evs=(
        out, events.HostEnded(kind="external_blocker",
                              detail="Haskap's checks of what it made did not pass.", steps=3)))
    done = hr.write_run(root, "host-20261201-110000-bbbbbb", files=made, evs=(
        out, events.HostEnded(kind="completed", detail="done", steps=3)))
    going = hr.write_run(root, "host-20261201-120000-cccccc", files=made, evs=(out,))
    assert library.run_outputs(failed) == []
    assert [r["name"] for r in library.run_outputs(done)] == ["answer.md"]
    assert [r["name"] for r in library.run_outputs(going)] == ["answer.md"]
    # Tried again after it ended: its new output is listed.
    hr.append(failed, out)
    assert [r["name"] for r in library.run_outputs(failed)] == ["answer.md"]


# While the files of runs and uploads are looked at, which can be on a disk that does not answer, the rest of Haskap goes on.
@pytest.mark.skipif(sys.platform == "win32", reason="Links take a right there that a test does not have")
def test_other_work_goes_on_while_the_librarys_files_are_looked_at(tmp_path, monkeypatch):
    run_dir, _attachment = _world(tmp_path, monkeypatch)
    # (The folders behind links that each go a long way round: looking at them takes long on any disk. Linux follows 40 at
    #   most, and counts some twice while other programs work.)
    links, round_about = tmp_path / "links", "./" * 1900
    links.mkdir()
    (links / "way0").symlink_to(tmp_path)
    for i in range(1, 18):
        (links / f"way{i}").symlink_to(f"{round_about}way{i - 1}")
    uploads = tmp_path / "tickets" / "attachments"
    for i in range(800):
        (uploads / f"upload-{i}").symlink_to(f"{links}/{round_about}way17")
    began, ended, ticks = threading.Event(), threading.Event(), []

    def work():
        while not ended.is_set():
            ticks.append(time.perf_counter())
            began.set()
            time.sleep(0.001)

    other = threading.Thread(target=work, daemon=True)
    other.start()
    began.wait(10)
    start = time.perf_counter()
    rows = library.index([run_dir.parent], tmp_path / "tickets")
    took = time.perf_counter() - start
    during = sum(start <= at <= start + took for at in ticks)
    ended.set()
    other.join(10)
    assert len(rows) == 1 and len(rows[0]["uses"]) == 2
    assert took > 0.05, "the files are looked at too fast for this test to say anything"
    assert during > took * 100, f"the other work went on {during} times in {took:.3f} s"


# However many files the Library has, it lets the rest of Haskap go first a few times and not once a file: beside a thread
# that calculates each time would be a wait.
def test_the_library_does_not_wait_for_its_turn_at_every_file(tmp_path, monkeypatch):
    from tests.support import turns

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    runs, tickets = tmp_path / "runs", tmp_path / "tickets"

    def with_files(total: int) -> None:
        for i in range(len(list(runs.glob("run-*"))), total // 2):
            file = runs / f"run-{i}" / "rec" / "report.md"
            file.parent.mkdir(parents=True)
            file.write_text(f"run {i}", encoding="utf-8")
            _recorded(file.parents[1], name="report.md", kind="report", store="rec/report.md")
            attachments.create(tickets, f"{i}.txt", f"upload {i}".encode(), attachments.Limits())

    # (All of it written since the last time, and nothing of it.)
    def written():
        for file in [*runs.glob("*/rec/*.md"), *runs.glob("*/audit.jsonl"), *tickets.glob("attachments/*/original")]:
            file.write_bytes(file.read_bytes())

    def waits(before) -> int:
        return turns.waited(lambda: library.index([runs], tickets), before)

    with_files(10)
    few = waits(written), waits(lambda: None)
    with_files(200)
    assert len(library.index([runs], tickets)) == 200
    many = waits(written), waits(lambda: None)
    # (Some of the time is its own work, more on a busy computer; once a file would be 200 times and more.)
    assert max(many) <= max(few) + 100, f"it waited {few} times for 10 files and {many} times for 200"
