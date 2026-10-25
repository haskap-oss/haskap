# tests/journeys/test_demo_sessions.py
# Purpose: Checks that the demo walkthrough keeps earlier sessions: each start gets a
#   new session directory, nothing is emptied at startup, and prune removes only old
#   sessions that no running demo holds.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))


# Runs scripts/demo_walkthrough.py main() with argv up to the point the stand-in UI
# would start.
# Inputs: argv are extra command-line arguments for main().
# Returns: The session data directory main() chose.
# Side effects: Restores os.environ afterwards; creates and removes a scratch switch
#   directory.
def _start(monkeypatch, *argv) -> Path:
    import demo_walkthrough

    from tests.support import standin

    seen = {}

    # Records the data directory and stops main() before the UI starts.
    def stop_here(data, *a, **kw):
        seen["data"] = Path(data)
        raise SystemExit(0)
    monkeypatch.setattr(standin, "start_ui", stop_here)
    monkeypatch.setattr(sys, "argv", ["demo_walkthrough.py", "--port", "0", *argv])
    # Its switch directory is the test's own: no UI starts here, so nothing
    # needs it in the checkout (where the demo keeps it for the sandbox).
    switches = Path(os.environ["TMPDIR"]) / f"demo-switches-{os.getpid()}-{time.monotonic_ns()}"
    monkeypatch.setattr(demo_walkthrough, "SWITCHES_ROOT", switches)
    saved = dict(os.environ)            # main() isolates this process's places first
    try:
        with pytest.raises(SystemExit):
            demo_walkthrough.main()
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert (switches / ("walkthrough-" + seen["data"].name)).is_dir()
    shutil.rmtree(switches, ignore_errors=True)
    return seen["data"]


# Two starts get two sibling session directories, and the second start leaves the first
# one's records unchanged.
def test_each_start_has_a_new_session_and_an_earlier_one_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_DEMO_HOME", str(tmp_path / "sessions"))
    first = _start(monkeypatch)
    (first / "evidence.jsonl").write_text("what the first session recorded\n")
    time.sleep(1.1)
    second = _start(monkeypatch)
    assert first != second and first.parent == second.parent == tmp_path / "sessions"
    assert (first / "evidence.jsonl").read_text() == "what the first session recorded\n"


# prune() removes a session older than the limit, keeps an old one that a live process
# holds and a new one, and prints each one it removed or passed over.
def test_only_old_sessions_are_pruned_and_never_one_in_use(tmp_path, capsys):
    import demo_walkthrough

    sessions = tmp_path / "sessions"
    old, held, new = (sessions / n for n in ("old", "held", "new"))
    for d in (old, held, new):
        d.mkdir(parents=True)
        (d / "audit.jsonl").write_text("{}\n")
    (held / "demo.pid").write_text(str(os.getpid()))              # a live process holds it
    ten_days = time.time() - 10 * 86400
    for d in (old, held):
        os.utime(d, (ten_days, ten_days))
    assert demo_walkthrough.prune(sessions, 7) == 0
    out = capsys.readouterr().out
    assert not old.exists() and held.exists() and new.exists()
    # Each session it passed over or removed is named on its own line; only the old one as removed.
    assert f"removed: {old}" in out.splitlines() and f"removed: {held}" not in out
    assert any(line.endswith(f": {held}") for line in out.splitlines()), out
