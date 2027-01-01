# tests/record/test_run_dirs.py
# Purpose: Holds harness.record.run_dirs to finding only the run folders Haskap made (a symlinked
#   folder is never followed, a live copy wins over its archived one), to telling whether a host
#   run is still going (live, waiting, paused) or not (ended, interrupted, a loop engine's
#   folder), and to holding back the Library's delete of a file an active run uses.
# Used by: pytest (scripts/run_tests.py collects it).
# Moved from the old run page's reader (tests/ui/test_ui.py read run folders through it).

from __future__ import annotations

import json
import os
import threading

from harness.record import library, run_dirs


# Writes run_dir/audit.jsonl with the events named, and returns run_dir.
def _run(run_dir, *names):
    run_dir.mkdir(parents=True)
    (run_dir / "audit.jsonl").write_text("".join(
        json.dumps({"ts": "2026-11-01T00:00:00+00:00", "event": n}) + "\n" for n in names), encoding="utf-8")
    return run_dir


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


def test_a_log_that_vanishes_while_listing_is_left_out(tmp_path):
    live = tmp_path / "runs"
    _run(live / "run-a", "run_start")
    _run(live / "run-b", "run_start")
    log, done = live / "run-b" / "audit.jsonl", threading.Event()

    def come_and_go():
        while not done.is_set():
            log.unlink(missing_ok=True)
            log.write_text("{}\n", encoding="utf-8")

    other = threading.Thread(target=come_and_go)
    other.start()
    try:
        found = [{d.name for _, d in run_dirs.run_dirs([("live", live)])} for _ in range(300)]
    finally:
        done.set()
        other.join()
    assert all(names in ({"run-a"}, {"run-a", "run-b"}) for names in found)
    log.unlink()
    assert [d.name for _, d in run_dirs.run_dirs([("live", live)])] == ["run-a"]


# A host run is going while a process drives it, it waits for the person or it is paused; not
# once it ended or when it was interrupted (no process, no safe point). A host run whose folder
# is still being made is taken as going; a folder of the deleted loop engine never is.
def test_whether_a_host_run_is_still_going(tmp_path):
    from tests.support import host_records as hr

    root = tmp_path / "host-runs"
    live = hr.write_run(root, "host-live", status={"status": "ended"}, pid=hr.live_pid())
    waiting = hr.write_run(root, "host-waiting", status={"status": "waiting", "node": "approve"})
    paused = hr.write_run(root, "host-paused", status={"status": "paused", "reason": "owner"})
    ended = hr.write_run(root, "host-ended", status={"status": "ended", "outcome": "completed"})
    interrupted = hr.write_run(root, "host-crashed")
    dead = hr.write_run(root, "host-dead-pid", pid=2 ** 22 + 12345)
    assert [run_dirs.is_running(d) for d in (live, waiting, paused)] == [True] * 3
    assert [run_dirs.is_running(d) for d in (ended, interrupted, dead)] == [False] * 3
    starting = root / "host-starting"
    (starting / "host").mkdir(parents=True)
    assert run_dirs.is_running(starting)
    assert not run_dirs.is_running(_run(tmp_path / "runs" / "run-old", "run_start"))


# The Library holds back deleting a file a run still going uses, and lets it go once it ended.
def test_the_library_holds_back_a_file_an_active_run_uses(tmp_path):
    from tests.support import host_records as hr

    root = tmp_path / "host-runs"
    d = hr.write_run(root, "host-1", status={"status": "waiting", "node": "approve"})
    row = {"uses": [{"run_id": "host-1"}, {"run_id": "host-gone"}, {"run_id": ""}]}
    assert library.active_uses([root], row) == ["host-1"]
    (d / "host" / "status.json").write_text(json.dumps({"status": "ended"}), encoding="utf-8")
    assert library.active_uses([root], row) == []
