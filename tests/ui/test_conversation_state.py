# tests/ui/test_conversation_state.py
# Purpose: Checks the state a conversation and the UI keep across a restart: an unsupported
#   conversation is left as it is, a signed-in browser stays signed in, the settings folder is
#   out of the sandbox's sight, and the heartbeat tells quiet from lost.
# Used by: pytest (scripts/run_tests.py collects it).
#
# (How the earlier Task Planner's turns were saved, run once and recorded went with those
# turns, M13 S5: the UI no longer takes one.)

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import spec_session
from harness.record import heartbeat, operations
from harness.ui import server

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# Stand-in for the spec-turn child: it answers the way `harness spec-turn` does,
# appending the agent's turn to the session file, and can be held or made to fail.
# State: `calls` records every call; `gate` holds a call while cleared (each call waits
# up to 10 s); `fail` is the error text returned with code 1 when set.
class Child:
    # Starts with the gate open, no calls and no failure; `reply` is the agent's answer.
    def __init__(self, state, reply="Which file?"):
        self.state, self.reply = state, reply
        self.calls: list[dict] = []
        self.gate = threading.Event()
        self.gate.set()
        self.fail = ""

    # Records the call, waits on the gate, then returns (1, fail) or appends a run id
    # and the reply to the saved session and returns (0, "").
    def __call__(self, sid, **recorded):
        self.calls.append({"sid": sid, **recorded})
        self.gate.wait(10)
        if self.fail:
            return 1, self.fail
        s = spec_session.load(self.state.tickets_root, sid)
        s.run_ids.append(f"run-{len(self.calls):04d}")
        spec_session.append(s, "spec", self.reply)
        spec_session.save(s, self.state.tickets_root)
        return 0, ""


# A UIState on the trial mode with a scratch runs folder, a chosen target repository and
# a Child as its spec-turn runner.
@pytest.fixture
def state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    st = server.UIState(config, CONFIG, tmp_path / "tickets")
    (tmp_path / "repo").mkdir()
    st.target_override = tmp_path / "repo"
    st.run_spec_turn = Child(st)
    return st


# Waits up to `timeout` seconds for the conversation's turn to stop running here and
# returns its session view.
# Errors: AssertionError when the turn does not settle in time.
def settle(state, sid, timeout=10.0):
    deadline = time.monotonic() + timeout
    while state.turn_running_here(sid):
        assert time.monotonic() < deadline, "the turn did not settle"
        time.sleep(0.01)
    return state.session_view(spec_session.load(state.tickets_root, sid))


# ------------------------------------------------------------- one request, once

# ------------------------------------------------------- failures you can act on

# --------------------------------------------------------- mode, allowance, repo

# A format-2 conversation (an unsupported development version's) is not converted: it is not
# listed, it cannot be opened (nor answered: no Task Planner turn of an earlier conversation is
# taken any more, M13 S5), and its file stays byte for byte.
def test_a_format_2_conversation_is_not_listed_opened_or_answered(state):
    import pytest

    root = state.tickets_root / "sessions"
    root.mkdir(parents=True)
    head = {"v": 2, "session_id": "spec-old000000000", "objective": "fix it",
            "status": "awaiting_human", "ticket_path": "", "repo_path": str(state.target_override),
            "refusals": [], "problems": [], "spend_usd": 0.34, "run_ids": ["run-x"],
            "created": "2026-09-27T03:05:40+00:00", "updated": "2026-09-27T03:07:35+00:00",
            "awaiting_human": True, "needs_agent": False}
    turns = [{"who": "human", "text": "fix it", "ts": "t1"},
             {"who": "spec", "text": "Which file?", "ts": "t3"}]
    path = root / "spec-old000000000.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in [head, *turns]) + "\n")
    before = path.read_bytes()
    assert all(r["session_id"] != "spec-old000000000" for r in spec_session.listing(state.tickets_root))
    with pytest.raises(spec_session.UnsupportedSession, match="unsupported development version"):
        spec_session.load(state.tickets_root, "spec-old000000000")
    with pytest.raises(spec_session.UnsupportedSession):
        spec_session.header(state.tickets_root, "spec-old000000000")
    assert path.read_bytes() == before


# ------------------------------------------------------- after the UI restarts

# ------------------------------------------------------------- runs, once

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


