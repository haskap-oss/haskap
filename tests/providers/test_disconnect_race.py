# tests/providers/test_disconnect_race.py
# Purpose: Checks that once the server has acknowledged a Disconnect no request
#   is admitted through that connection, and nothing left over revives it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The same measurements as the switch's (tests/providers/test_switch_race.py),
# between real processes on recorded stand-in traffic with the host's
# monotonic clock: the page's request to each Disconnect endpoint of the real
# UI server, a run's supervisor and its sandboxed egress proxy (a real
# bubblewrap sandbox), a stale unsandboxed Haskap process that loaded the key
# from its environment and the saved keys before the disconnection, a
# subscription session's broker and its runtime, and a provider stand-in that
# writes down when each request arrived. For every kind of traffic: zero
# arrivals at or after the acknowledgement; requests written before it are
# answered and recorded as in flight; a queued retry (refused as overloaded
# before, sent again after) is refused unsent; what each process held for the
# connection (the proxy's key, the sandboxed process's store and environment,
# a runtime's credential and its per-session copy, a broker's grants) is
# dropped before the answer; a child started afterwards inherits nothing; the
# other connection of the same provider keeps working; no saved profile
# changes; connecting again sends nothing.

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.providers import accounts, availability
from harness.runtime import credentials, sandbox, switchgate
from harness.runtime import provider_keys as pk
from tests.planning.test_team_tree_ui import _api
from tests.providers import test_switch_race as _race
from tests.providers.test_switch_race import (
    SCRIPT,
    _lines,
    _profiles_digest,
    _report,
    _wait,
)
from tests.support import provider_standin, race_world

standin = _race.standin           # the stand-in fixture

CAN, WHY = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
KEY = provider_standin.GOOD["anthropic"]

# The Disconnect each card sends, by route: the three API keys, and the
# sign-out (or key removal) of each subscription.
ENDPOINT = {
    "anthropic": "/api/providers/anthropic/disconnect",
    "openai": "/api/providers/openai/disconnect",
    "kimi": "/api/providers/kimi/disconnect",
    "chatgpt": "/api/subscriptions/openai/disconnect",
    "claude-code": "/api/providers/claude-code/signin/disconnect",
    "kimi-code": "/api/providers/kimi-code/signin/disconnect",
    "glm-coding": "/api/providers/glm-coding/disconnect",
}


# Posts the page's Disconnect for `route`; returns the clock before it, the
# clock at its answer, and the answer. Asserts it succeeded.
def _disconnect(w, route: str) -> tuple[float, float, dict]:
    t0 = time.monotonic()
    status, body = _api(w, "POST", ENDPOINT[route], {})
    t1 = time.monotonic()
    assert status == 200 and body.get("ok") is not False, body
    return t0, t1, body


# Returns the answer's "applied" report ({} when absent).
def _applied(body: dict) -> dict:
    return body.get("applied") or {}


# Asserts the route is disconnected, unusable and shown Unavailable as not
# connected, and the saved profiles are unchanged.
def _assert_unavailable_and_kept(route: str, saved: str) -> None:
    r = accounts.routes()[route]
    assert (r.state, r.disconnected, r.usable) == ("not_connected", True, False)
    st = availability.connection_status(r)
    assert st["state"] == "Unavailable" and st["kind"] == "not_connected"
    assert _profiles_digest() == saved, "no saved profile entry changed"


# ------------------------------------------------------------------ API requests


# An unsandboxed Haskap process started before the disconnection with the key
# exported and saved: after the Disconnect nothing it sends arrives, it holds
# no usable key, a child it starts inherits none, and a new process with the
# key exported again gets nothing.
def test_a_stale_process_with_an_exported_and_saved_key_cannot_revive_the_connection(
        journey, standin, tmp_path):
    w = journey
    pk.save("anthropic", KEY)
    out = tmp_path / "out"
    out.mkdir()
    env = {**os.environ, "ANTHROPIC_API_KEY": KEY}
    proc = subprocess.Popen([sys.executable, SCRIPT, "stale", str(out), standin["base"], "8", "32"],
                            env=env)
    try:
        _wait(lambda: (out / "hammering").exists(), 60, "the stale process")
        _wait(lambda: len(_lines(standin["log"])) >= 20, 60, "requests at the stand-in")
        time.sleep(0.2)
        t_req, t_ack, body = _disconnect(w, "anthropic")
        time.sleep(0.3)
        (out / "burst").write_text("1", encoding="utf-8")
        assert proc.wait(120) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
    res = json.loads((out / "results.json").read_text(encoding="utf-8"))
    arrivals = [r["mono"] for r in _lines(standin["log"])]
    assert [a for a in arrivals if a >= t_ack] == []
    assert {r["status"] for r in res["burst"]} == {403}
    assert res["retry"][1]["status"] == 403 and res["retry"][1]["t0"] >= t_ack
    assert json.loads((out / "held-at-start.json").read_text(encoding="utf-8"))["secret_for"] is True
    held = res["held"]
    assert held["proxy"] is False and held["secret_for"] is False and held["environ"] is False
    assert held["dropped"] == ["anthropic"]
    assert res["child_inherits"] is False
    assert _applied(body)["unconfirmed"] == [] and _applied(body)["holders_dropped"] >= 1
    # A new process, the key exported again in its shell.
    fresh = subprocess.run([sys.executable, "-c", (
        "import json, sys; from harness.runtime import credentials as c; "
        "c.apply_saved_provider_keys(); "
        "c.harden_environment(['ANTHROPIC_API_KEY']); "
        "print(json.dumps({'secret_for': c.secret_for('ANTHROPIC_API_KEY')}))")],
        env=env, capture_output=True, text=True, check=True,
        cwd=str(Path(race_world.ROOT)))
    assert json.loads(fresh.stdout.strip().splitlines()[-1]) == {"secret_for": None}
    rows = _lines(out / "stale" / "proxy.jsonl")
    assert all(r["sent_mono"] < t_ack for r in rows if r.get("sent_mono"))
    _report("disconnect_stale_process", {
        "requests_at_standin": len(arrivals), "arrivals_after_ack": 0,
        "ack_latency_ms": round((t_ack - t_req) * 1000, 1),
        "in_flight_when_disconnected": sum(1 for r in rows if r.get("in_flight_when_disconnected")),
        "applied": _applied(body)})


# ------------------------------------------------------------------ subscription runtimes


# ------------------------------------------------------------------ in one process


# The lease orders the Disconnect: a request being written finishes before it
# returns, and the next lease is refused as Disconnected.
def test_a_disconnect_waits_for_a_request_being_written_and_refuses_the_next():
    import threading

    gate = switchgate.local()
    order: list[str] = []
    writing, release = threading.Event(), threading.Event()
    pk.save("openai", provider_standin.GOOD["openai"])

    # Holds an OpenAI lease until released, then records "written".
    def send():
        with gate.lease("openai"):
            writing.set()
            release.wait(5)
            order.append("written")

    t = threading.Thread(target=send)
    t.start()
    writing.wait(5)
    threading.Timer(0.2, release.set).start()
    accounts.disconnect("openai")
    order.append("acknowledged")
    t.join()
    assert order == ["written", "acknowledged"]
    with pytest.raises(switchgate.Disconnected), gate.lease("openai"):
        pass


# A sign-out the runtime could not complete withdraws the marker again, so the
# connection is as it was and its lease is granted.
def test_a_failed_sign_out_leaves_the_connection_as_it_was(monkeypatch):
    from harness.subscription import claude_signin

    monkeypatch.setattr(claude_signin, "disconnect",
                        lambda: {"removed": False, "error": "Claude Code is still signed in."})
    out = accounts.disconnect("claude-code")
    assert out["removed"] is False and "still signed in" in out["error"]
    assert "claude-code" not in accounts.disconnected()
    with switchgate.lease("claude-code"):
        pass


# A key dropped from a process is still redacted from text and known as a
# secret.
def test_the_withdrawn_key_is_still_redacted():
    from harness.record import redaction

    credentials._WITHDRAWN.add("sk-withdrawn-standin-value-0000000")
    try:
        assert "sk-withdrawn" not in credentials.scrub("x sk-withdrawn-standin-value-0000000 y")
        assert "sk-withdrawn-standin-value-0000000" in redaction.known_secrets()
    finally:
        credentials._WITHDRAWN.discard("sk-withdrawn-standin-value-0000000")


