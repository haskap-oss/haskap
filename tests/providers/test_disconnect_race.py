# tests/providers/test_disconnect_race.py
# Purpose: Checks that once the server has acknowledged a Disconnect no request
#   is admitted through that connection, and nothing left over revives it.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/execution/test_resume_reconnect_run.py imports ENDPOINT.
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
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.agents import chain
from harness.providers import accounts, availability
from harness.runtime import agent_profiles as ap
from harness.runtime import credentials, sandbox, switchgate
from harness.runtime import provider_keys as pk
from tests.planning.test_team_tree_ui import _api
from tests.providers import test_switch_race as _race
from tests.providers.test_switch_race import (
    PAIRS,
    SCRIPT,
    _lines,
    _profiles_digest,
    _report,
    _wait,
)
from tests.support import kimi_standin, provider_standin, race_world, zai_standin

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


# Makes the Claude sign-out answer as it does when it succeeds (the real
# runtimes' sign-outs are exercised in tests/providers/test_disconnect_runtimes.py).
def _signed_out(monkeypatch):
    from harness.subscription import claude_signin

    monkeypatch.setattr(claude_signin, "disconnect", lambda: {"removed": True, "error": ""})


# Asserts the route is disconnected, unusable and shown Unavailable as not
# connected, and the saved profiles are unchanged.
def _assert_unavailable_and_kept(route: str, saved: str) -> None:
    r = accounts.routes()[route]
    assert (r.state, r.disconnected, r.usable) == ("not_connected", True, False)
    st = availability.connection_status(r)
    assert st["state"] == "Unavailable" and st["kind"] == "not_connected"
    assert _profiles_digest() == saved, "no saved profile entry changed"


# ------------------------------------------------------------------ API requests

# A sandboxed run's egress proxy, handed the Anthropic key, sends from 16
# clients plus one queued retry when the Anthropic API is disconnected on the
# page: nothing arrives after the answer, every later request, a burst of 64 and
# the retry are refused unsent, the proxy, store and environment no longer hold
# the key, the Claude subscription is untouched, profiles are kept, and
# reconnecting sends nothing.
@needs_sandbox
@pytest.mark.parametrize("standin", [0.0, 0.05], indirect=True,
                         ids=["answered-at-once", "answered-after-50ms"])
def test_no_api_request_reaches_the_provider_after_disconnect_is_acknowledged(
        journey, standin, tmp_path):
    w = journey
    pk.save("anthropic", KEY)
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    ap.save("builder", {"route": "anthropic", "model": "anthropic/claude-sonnet-5"},
            [{"route": "kimi", "model": "kimi/kimi-k3"}])
    saved = _profiles_digest()
    out = tmp_path / "out"
    out.mkdir()
    sup = subprocess.Popen([sys.executable, SCRIPT, "supervise", str(tmp_path), str(out),
                            standin["base"], "16", "64", KEY])
    try:
        _wait(lambda: (out / "hammering").exists(), 60, "the sandboxed run")
        _wait(lambda: len(_lines(standin["log"])) >= 40, 60, "requests at the stand-in")
        time.sleep(0.3)
        t_req, t_ack, body = _disconnect(w, "anthropic")
        time.sleep(0.5)
        (out / "burst").write_text("1")
        assert sup.wait(120) == 0
    finally:
        if sup.poll() is None:
            sup.send_signal(signal.SIGTERM)
            sup.wait(30)
    res = json.loads((out / "results.json").read_text())
    arrivals = [r["mono"] for r in _lines(standin["log"])]
    late = [a for a in arrivals if a >= t_ack]
    assert late == [], f"{len(late)} request(s) reached the stand-in after the acknowledgement"
    after = [r for r in res["hammer"] if r["t0"] >= t_ack]
    assert after and {r["status"] for r in after} == {403}
    assert len(res["burst"]) == 64 and {r["status"] for r in res["burst"]} == {403}
    first_try, retry = res["retry"]
    assert first_try["status"] == 529 and first_try["t1"] < t_ack, "refused before, queued"
    assert retry["t0"] >= t_ack and retry["status"] == 403, "the queued retry was refused unsent"
    # What the sandboxed process held: the key at the start, nothing after.
    assert json.loads((out / "held-at-start.json").read_text())["proxy"] is True
    assert res["held"] == {"proxy": False, "store": False, "secret_for": False,
                           "environ": False, "dropped": ["anthropic"]}
    rows = _lines(out / "proxy.jsonl")
    sent = [r for r in rows if r.get("sent_mono") is not None]
    assert sent and max(r["sent_mono"] for r in sent) < t_ack
    assert len(sent) == len(arrivals), "each request the stand-in saw is one the proxy sent"
    refused = [r for r in rows if r["status"] == 403]
    assert refused and all("disconnected" in r["reason"] and r["sent_mono"] is None
                           for r in refused)
    in_flight = [r for r in rows if r.get("in_flight_when_disconnected")]
    assert all(r["sent_mono"] < t_ack for r in in_flight)
    assert not any(r.get("in_flight_when_turned_off") for r in rows)
    applied = _applied(body)
    assert applied["state"] == "disconnected" and applied["unconfirmed"] == []
    assert applied["processes"] >= 2 and applied["holders_dropped"] >= 1, applied
    _assert_unavailable_and_kept("anthropic", saved)
    assert accounts.routes()["claude-code"].disconnected is False, "the subscription's own"
    # Connecting again: eligible again, nothing sent by itself, profiles as saved.
    n = len(arrivals)
    pk.save("anthropic", KEY)
    time.sleep(0.5)
    assert len(_lines(standin["log"])) == n
    assert _profiles_digest() == saved and accounts.routes()["anthropic"].usable
    with switchgate.lease("anthropic"):
        pass
    _report(f"disconnect_api_proxy_{standin['delay']}", {
        "requests_at_standin": n,
        "arrivals_after_ack": len(late),
        "last_arrival_before_ack_ms": round((t_ack - max(arrivals)) * 1000, 2),
        "ack_latency_ms": round((t_ack - t_req) * 1000, 1),
        "hammer_requests_after_ack": len(after), "burst": len(res["burst"]),
        "queued_retry_status": retry["status"],
        "in_flight_when_disconnected": len(in_flight), "applied": applied})


# A sandboxed command handed the key from a copy made before the
# disconnection drops it as its proxy starts, and nothing it sends (not even a
# retry's first try) reaches the provider.
@needs_sandbox
def test_a_sandboxed_process_started_from_an_older_copy_of_the_keys_drops_the_key_at_start(
        journey, standin, tmp_path):
    w = journey
    pk.save("anthropic", KEY)
    _disconnect(w, "anthropic")
    out = tmp_path / "out"
    out.mkdir()
    (out / "burst").write_text("1")          # nothing to wait for
    sup = subprocess.Popen([sys.executable, SCRIPT, "supervise", str(tmp_path), str(out),
                            standin["base"], "4", "16", KEY])
    try:
        assert sup.wait(120) == 0
    finally:
        if sup.poll() is None:
            sup.kill()
            sup.wait(10)
    res = json.loads((out / "results.json").read_text())
    start = json.loads((out / "held-at-start.json").read_text())
    assert start["proxy"] is False and start["dropped"] == ["anthropic"], start
    assert res["held"]["store"] is False and res["held"]["environ"] is False
    assert [r for r in _lines(standin["log"]) if not r["fail"]] == []
    assert _lines(standin["log"]) == [], "not even the first try of the retry was sent"
    assert {r["status"] for r in res["burst"] + res["retry"]} == {403}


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
        (out / "burst").write_text("1")
        assert proc.wait(120) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
    res = json.loads((out / "results.json").read_text())
    arrivals = [r["mono"] for r in _lines(standin["log"])]
    assert [a for a in arrivals if a >= t_ack] == []
    assert {r["status"] for r in res["burst"]} == {403}
    assert res["retry"][1]["status"] == 403 and res["retry"][1]["t0"] >= t_ack
    assert json.loads((out / "held-at-start.json").read_text())["secret_for"] is True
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

# For each subscription, signing out (or removing the key) during a turn ends
# the runtime's processes and purges its credential and per-session copy
# before the answer: nothing arrives after it, the turn and the next end
# disconnected, nothing starts after, and the same provider's API and every
# other connection are untouched.
@pytest.mark.parametrize("standin", [0.0], indirect=True, ids=["answered-at-once"])
@pytest.mark.parametrize("route", ["claude-code", "chatgpt", "kimi-code", "glm-coding"])
def test_a_subscription_runtime_is_ended_and_purged_before_disconnect_is_acknowledged(
        journey, standin, tmp_path, route, monkeypatch):
    w = journey
    _signed_out(monkeypatch)
    if route in ("kimi-code", "glm-coding"):
        pk.save(route, zai_standin.CODING_KEY if route == "glm-coding" else
                "sk-kimi-standin-membership-key-0000")
    pair = dict(PAIRS).get(route)
    saved = _profiles_digest()
    out = tmp_path / "out"
    out.mkdir()
    proc = subprocess.Popen([sys.executable, SCRIPT, "plan", str(tmp_path), str(out), route,
                             standin["base"]])
    try:
        _wait(lambda: (out / "plan-open").exists(), 60, "the session")
        _wait(lambda: len(_lines(standin["log"])) >= 40, 60, "the runtime's requests")
        assert list(out.glob("session-credential-*.json")), "the runtime's per-session copy"
        time.sleep(0.3)
        t_req, t_ack, body = _disconnect(w, route)
        killed = json.loads((out / "killed.json").read_text())
        purged = json.loads((out / "purged.json").read_text())
        assert proc.wait(60) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
    for pid in killed["pids"]:
        assert switchgate._gone(pid), f"runtime process {pid} outlived the Disconnect"
    assert killed["at"] < t_ack and purged["at"] < t_ack
    assert not list(out.glob("session-credential-*.json")), "the per-session copy is gone"
    time.sleep(0.5)
    arrivals = [r["mono"] for r in _lines(standin["log"])]
    late = [a for a in arrivals if a >= t_ack]
    assert late == [], f"{len(late)} request(s) reached the stand-in after the acknowledgement"
    plan = json.loads((out / "plan.json").read_text())
    first, second = plan["first"], plan["second"]
    assert plan["disconnected"] is True
    assert first["failure"]["code"] == chain.DISCONNECTED
    assert first["turned_off"] == {"route": route, "runtime_ended": True,
                                   "requests_sent_before": 1, "recalled": False,
                                   "disconnected": True, "credentials_dropped": True}
    assert second["failure"]["code"] == chain.DISCONNECTED
    assert len((out / "runtimes.txt").read_text().split()) == 1, "nothing started after"
    applied = _applied(body)
    assert applied["runtimes_ended"] == 1 and applied["unconfirmed"] == []
    _assert_unavailable_and_kept(route, saved)
    if pair is not None:
        assert not accounts.routes()[pair].disconnected, "the API of the same provider is untouched"
        with switchgate.lease(pair):
            pass
    assert not any(r.disconnected for k, r in accounts.routes().items() if k != route), "nor any other"
    _report(f"disconnect_subscription_{route}", {
        "requests_at_standin": len(arrivals), "arrivals_after_ack": len(late),
        "last_arrival_before_ack_ms": round((t_ack - max(arrivals)) * 1000, 2),
        "ack_latency_ms": round((t_ack - t_req) * 1000, 1),
        "killed_before_ack_ms": round((t_ack - killed["at"]) * 1000, 2),
        "applied": applied})


# ------------------------------------------------------------------ in one process

# Within each subscription and API pair, a disconnected connection refuses its
# own leases as disconnected, ends its own runtimes and has its holders drop
# it, while the other is admitted; connecting again admits it.
@pytest.mark.parametrize("sub,api", PAIRS, ids=[f"{s}+{a}" for s, a in PAIRS])
def test_each_connection_of_a_pair_is_disconnected_on_its_own(sub, api, monkeypatch):
    _signed_out(monkeypatch)
    ended: list[str] = []
    dropped: list[str] = []
    gate = switchgate.local()
    tokens = []
    for r in (sub, api):
        with gate.lease(r):
            tokens.append(gate.register(r, lambda r=r: ended.append(r)))
    held = gate.hold(dropped.append)
    try:
        for gone, other in ((sub, api), (api, sub)):
            if gone in pk.PROVIDERS:
                pk.save(gone, "sk-standin-key-for-the-pair-test-0000")
            out = accounts.disconnect(gone)
            assert out["removed"] and out["applied"]["state"] == "disconnected", out
            assert ended == [gone] and gone in dropped and other not in dropped
            with pytest.raises(switchgate.Disconnected), switchgate.lease(gone):
                pass
            with switchgate.lease(other):
                pass
            assert chain.stopped_failure(gone).code == chain.DISCONNECTED
            accounts.clear_disconnected(gone)
            ended.clear()
            dropped.clear()
            with switchgate.lease(gone):
                pass
    finally:
        for t in tokens:
            gate.unregister(t)
        gate.unhold(held)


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


# A run's web search on the Kimi Platform key (outside the egress proxy) is
# refused unsent once the key is disconnected, and the search backend has
# dropped the key it held.
def test_a_web_search_on_a_disconnected_key_is_not_sent_and_its_key_is_dropped(monkeypatch):
    from harness.research import search
    from tests.support import research_standin

    sent: list = []
    backend = search.KimiSearch(research_standin.KEY, base_url="http://127.0.0.1:9/v1")
    pk.save("kimi", research_standin.KEY)
    assert backend._headers, "it holds the key while connected"
    accounts.disconnect("kimi")
    assert backend._headers == {}, "dropped when the connection was disconnected"
    monkeypatch.setattr(search.urllib.request.OpenerDirector, "open",
                        lambda *a, **k: sent.append(a))
    with pytest.raises(search.SearchError) as refused:
        backend.search("anything")
    assert "disconnected" in str(refused.value) and sent == []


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


# A run's proxy that dropped the key on a Disconnect does not take it up again
# in that run after the person reconnects (refused unsent, chain moves on as
# disconnected); a new proxy is admitted.
def test_a_proxy_that_dropped_the_key_does_not_take_it_up_again_when_reconnected(
        standin, tmp_path, monkeypatch):
    from harness.runtime import proxy as proxy_mod

    monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", standin["base"])
    pk.save("anthropic", KEY)
    p = proxy_mod.Proxy({"ANTHROPIC_API_KEY": KEY}, log_path=tmp_path / "proxy.jsonl").start()
    try:
        token, _ = p.state.mint(role="builder", adapter="anthropic", call_id="c1")
        one = race_world._client(p.base_url, token, "x")
        assert one()["status"] == 200
        accounts.disconnect("anthropic")
        assert p.state.dropped and not p.state._secrets.get("ANTHROPIC_API_KEY")
        pk.save("anthropic", KEY)
        assert accounts.routes()["anthropic"].usable
        got = one()
        assert got["status"] == 403
        assert p.state.ended_failure("c1").code == chain.DISCONNECTED
    finally:
        p.stop()
    assert len(_lines(standin["log"])) == 1
    q = proxy_mod.Proxy({"ANTHROPIC_API_KEY": KEY}).start()
    try:
        token, _ = q.state.mint(role="builder", adapter="anthropic", call_id="c2")
        assert race_world._client(q.base_url, token, "y")()["status"] == 200
    finally:
        q.stop()
