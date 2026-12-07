# tests/subscriptions/test_runtime_launcher.py
# Purpose: Checks that a runtime started again in the middle of a session outlives the
#   thread that restarted it, on the pinned Codex 0.160 and Kimi Code CLI against the
#   stand-ins.
# Used by: pytest (scripts/run_tests.py collects it).
# Each runtime's sandbox is started with --die-with-parent, whose death signal is tied
# to the thread that started it, not to the process. A sandboxed run's broker runs each
# turn in a thread of its own that ends with the turn (broker.Broker._one). Under strict
# search limits the runtime is started again without search at the first turn that has
# none left (_withdraw); the runtime that turn started must still answer the session's
# next turn, in the next turn's thread.

from __future__ import annotations

import threading
import time

import pytest

from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support.kimi_fixture import needs_real_cli

pytestmark = pytest.mark.toolchain


# Runs fn in a thread that ends when it returns, as the broker runs a turn.
# Returns: fn's result.
# Errors: Re-raises what fn raised; AssertionError when the thread runs past 180
# seconds.
def _in_own_thread(fn):
    box: dict = {}

    # Thread body: keeps fn's result or exception for the caller.
    def run():
        try:
            box["out"] = fn()
        except BaseException as exc:  # noqa: BLE001 - handed back to the test
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(180)
    assert not t.is_alive(), "the turn did not end"
    if "error" in box:
        raise box["error"]
    return box["out"]


# Checks the same for the Kimi Code CLI: restarted without search, alive after the
# restarting thread ends, and answering the next turn.
@pytest.mark.usefixtures("web_search_on")
@needs_real_cli()
def test_the_kimi_cli_started_again_without_search_answers_the_next_turn_in_a_new_thread(kimi):
    from tests.subscriptions.test_search_runtime_results import _serve_kimi_search
    from tests.subscriptions.test_search_strict import _kimi_script, _kimi_session

    kimi.real()
    _serve_kimi_search(kimi.world)
    kimi.sign_in()
    _kimi_script(kimi, n=1)
    s = _kimi_session(strict=True, cap=1)
    try:
        s.open()

        # Returns a callable that runs one session turn with the given words.
        def turn(words):
            return lambda: s.turn(text=words, images=[], output_schema=None)
        assert _in_own_thread(turn("find it"))["status"] == "completed"
        before = s.server.proc.pid
        # Its one search used: this turn starts the CLI again without search.
        second = _in_own_thread(turn("go on"))
        assert second["status"] == "completed", second
        assert second["runtime"].get("search_withdrawn") and s.server.proc.pid != before
        time.sleep(1.0)
        assert s.server.proc.poll() is None, "the restarted CLI died with the turn's thread"
        assert _in_own_thread(turn("and finish"))["status"] == "completed"
    finally:
        s.close()
