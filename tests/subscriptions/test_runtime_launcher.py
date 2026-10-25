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

from harness.research import helper_search as hs
from harness.subscription import codex_runtime
from tests.subscriptions.test_search_runtimes import codex  # noqa: F401
from tests.support.kimi_fixture import needs_real_cli
from tests.support.plan_standin import needs_codex
from tests.support.standin_responses import call, text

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


# Checks that Codex, restarted without search by a turn in its own thread, is still
# alive after that thread ends and answers the third turn.
@needs_codex()
def test_codex_started_again_without_search_answers_the_next_turn_in_a_new_thread(codex):  # noqa: F811
    replies = [call("run", {"search_query": [{"q": "haskap berry"}]}, namespace="web"),
               text("first done"), text("second done"), text("third done")]
    seen: list = []
    lock = threading.Lock()

    # Stand-in Responses reply: one search call, then the queued texts in order.
    def script(body, n):
        with lock:
            seen.append(body)
            k = len(seen) - 1
        return replies[k] if k < len(replies) else text("done")

    codex["script"] = script
    a = codex_runtime.AppServer(token="standin-token", base_url=codex["api"].base_url,
                                home=codex["tmp"] / "s", workdir=codex["tmp"] / "s-work",
                                search=True, search_cap=1, search_strict=True,
                                search_budget=hs.SearchCounter(limit=1))
    a.start()
    try:
        tid = a.start_thread(model="gpt-5.6-terra", instructions="R")["id"]

        # Returns a callable that runs one turn with the given words.
        def turn(words):
            return lambda: a.run_turn(tid, [{"type": "text", "text": words}],
                                      output_schema=None, timeout=120)
        first = _in_own_thread(turn("find it"))
        assert first.status == "completed" and len(codex["search"]) == 1
        before = a.proc.pid
        # The session's one search is used: this turn starts Codex again
        # without search, from its own thread, which then ends.
        second = _in_own_thread(turn("go on"))
        assert second.status == "completed", second.error
        assert a.withdrawn and a.proc.pid != before
        time.sleep(1.0)
        assert a.proc.poll() is None, "the restarted Codex died with the turn's thread"
        third = _in_own_thread(turn("and finish"))
        assert third.status == "completed", third.error
        assert third.text == "third done" or "done" in str(third.text)
    finally:
        a.close()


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
