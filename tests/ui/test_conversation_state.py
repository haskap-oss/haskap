# tests/ui/test_conversation_state.py
# Purpose: Checks the state the UI keeps across a restart: a signed-in browser stays signed in,
#   the settings folder is out of the sandbox's sight, and the heartbeat tells quiet from lost.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import time
from pathlib import Path

from harness.config import load_config
from harness.record import heartbeat, operations
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# ----------------------------------------------------- signed-in browsers

# The signed-in session is kept by the access module, not the server: a new server (a
# restart) accepts it and refuses anything else.
def test_a_signed_in_browser_stays_signed_in_across_a_restart(tmp_path):
    from tests.support import signin

    a = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "t")
    sid = signin.owner_session()
    assert a.authorised(sid)
    b = server.UIState(load_config(CONFIG), CONFIG, tmp_path / "t")
    assert b.authorised(sid) and not b.authorised("someone-else")


# The folder holding the token file is one of the sandbox's secret paths.
def test_the_settings_folder_is_where_the_sandbox_cannot_see(monkeypatch, tmp_path):
    from harness.paths import token_path
    from harness.runtime.sandbox import secret_paths

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert token_path().parent in secret_paths()


# ------------------------------------------------------- the heartbeat itself

# The heartbeat ticks from its own thread during a blocking step and records its end and
# process id when stopped.
def test_a_heartbeat_ticks_while_the_loop_is_blocked_and_says_goodbye(tmp_path):
    beat = heartbeat.Heartbeat(tmp_path, "run-h", every=0.05).start()
    first = heartbeat.read(tmp_path)["ts"]
    time.sleep(0.3)           # a blocking step: no event loop runs here
    assert heartbeat.read(tmp_path)["ts"] != first
    beat.stop()
    last = heartbeat.read(tmp_path)
    assert last["ended"] is True and last["pid"] == os.getpid()


# operations.liveness reads live, quiet and lost from the heartbeat's age, its end, the
# process's exit and a fallback age.
def test_liveness_separates_quiet_from_lost():
    L = operations.liveness
    assert L(heartbeat_age=5) == "live"
    assert L(heartbeat_age=operations.QUIET_AFTER_SECONDS + 1) == "quiet"
    assert L(heartbeat_age=operations.LOST_AFTER_SECONDS + 1) == "lost"
    assert L(heartbeat_age=operations.LOST_AFTER_SECONDS + 1, exited=False) == "quiet"
    assert L(heartbeat_age=1, heartbeat_ended=True) == "lost"
    assert L(heartbeat_age=None, fallback_age=10_000) == "quiet", "no heartbeat can only be quiet"
    assert L(heartbeat_age=1, exited=True) == "lost"


