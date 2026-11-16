# tests/record/test_run_dirs.py
# Purpose: Holds harness.record.run_dirs to finding only the run folders Haskap made (a symlinked
#   folder is never followed, a live copy wins over its archived one) and to holding back the
#   Library's delete of a file an active run uses.
# Used by: pytest (scripts/run_tests.py collects it).
# Moved from the old run page's reader (tests/ui/test_ui.py read run folders through it).

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

from harness.record import library, run_dirs


# Writes run_dir/audit.jsonl with the events named, and returns run_dir.
def _run(run_dir, *names):
    run_dir.mkdir(parents=True)
    (run_dir / "audit.jsonl").write_text("".join(
        json.dumps({"ts": "2026-11-01T00:00:00+00:00", "event": n}) + "\n" for n in names))
    return run_dir


# Writes the run's heartbeat as written age seconds ago.
def _beat(run_dir, age: float, *, ended: bool = False):
    ts = (datetime.now(UTC) - timedelta(seconds=age)).isoformat()
    (run_dir / "heartbeat.json").write_text(json.dumps({"ts": ts, "ended": ended}))


def test_only_folders_with_an_audit_log_are_runs_and_a_symlink_is_never_followed(tmp_path):
    live, archive = tmp_path / "runs", tmp_path / "archive"
    _run(live / "run-a", "run_start")
    _run(archive / "run-a", "run_start")
    _run(archive / "run-b", "run_start")
    (live / "not-a-run").mkdir()
    elsewhere = _run(tmp_path / "elsewhere" / "run-c", "run_start")
    os.symlink(elsewhere, live / "run-c")

    found = run_dirs.run_dirs([("live", live), ("archive", archive), ("live", tmp_path / "gone")])
    assert sorted((s, d.name) for s, d in found) == [("archive", "run-b"), ("live", "run-a")]
    assert run_dirs.find_run([("live", live), ("archive", archive)], "run-a") == ("live",
                                                                                  live / "run-a")
    assert run_dirs.find_run([("live", live)], "run-c") is None
    assert run_dirs.find_run([("live", live)], "run-zzz") is None


def test_a_run_is_going_until_its_records_say_it_ended(tmp_path):
    going = _run(tmp_path / "run-going", "run_start")
    assert run_dirs.is_running(going)
    _beat(going, 1)
    assert run_dirs.is_running(going)
    assert not run_dirs.is_running(_run(tmp_path / "run-ended", "run_start", "run_end"))
    assert not run_dirs.is_running(_run(tmp_path / "run-orphan", "run_start", "run_orphaned"))
    said_goodbye = _run(tmp_path / "run-bye", "run_start")
    _beat(said_goodbye, 1, ended=True)
    assert not run_dirs.is_running(said_goodbye)
    silent = _run(tmp_path / "run-silent", "run_start")
    _beat(silent, 7 * 24 * 3600)
    assert not run_dirs.is_running(silent)
    # A log it cannot read is never taken for a run that ended.
    unreadable = tmp_path / "run-unreadable"
    unreadable.mkdir()
    (unreadable / "audit.jsonl").mkdir()
    assert run_dirs.is_running(unreadable)


# The Library holds back deleting a file a run still going uses, and lets it go once it ended.
def test_the_library_holds_back_a_file_an_active_run_uses(tmp_path):
    runs = tmp_path / "runs"
    _run(runs / "run-1", "run_start")
    row = {"uses": [{"run_id": "run-1"}, {"run_id": "run-gone"}, {"run_id": ""}]}
    assert library.active_uses([runs], row) == ["run-1"]
    with (runs / "run-1" / "audit.jsonl").open("a") as fh:
        fh.write(json.dumps({"ts": "2026-11-01T00:01:00+00:00", "event": "run_end"}) + "\n")
    assert library.active_uses([runs], row) == []
