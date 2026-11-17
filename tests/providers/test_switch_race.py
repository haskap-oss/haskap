# tests/providers/test_switch_race.py
# Purpose: Checks that once turning a connection off is acknowledged, no
#   request is admitted through it.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/providers/test_disconnect_race.py and
#   tests/execution/test_resume_reconnect.py import its standin fixture, PAIRS,
#   SCRIPT and helpers.
#
# Measured between real processes on recorded stand-in traffic, with the host's
# monotonic clock (the same in every process here): the page's request to the
# switch (the real endpoint of the real UI server), a run's supervisor and its
# sandboxed egress proxy (a real bubblewrap sandbox), a subscription session's
# broker and its runtime, and a provider stand-in that writes down when each
# request arrived. Requests already written before the acknowledgement may
# still be answered (they are recorded as in flight, never recalled); nothing
# written after it reaches the stand-in, whether sent by clients that were
# already sending or by a burst fired after the answer. The other connection
# of the same provider is untouched (three pairs; the GLM Coding Plan, which
# has no API connection beside it, leaves every other), and turning the
# connection on again sends nothing and changes no saved profile.

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.agents import chain
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import provider_keys as pk
from harness.runtime import sandbox, switchgate
from tests.planning.test_team_tree_ui import _api
from tests.support import kimi_standin, provider_standin, race_world

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
needs_sandbox = pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
PAIRS = [("claude-code", "anthropic"), ("chatgpt", "openai"), ("kimi-code", "kimi")]
SCRIPT = str(Path(race_world.__file__).resolve())
# Where a test's measurements are written for a person to read (optional).
REPORT = os.environ.get("HASKAP_RACE_REPORT", "")


# Prints a test's measurements and, when HASKAP_RACE_REPORT names a folder,
# writes them there as <name>.json.
def _report(name: str, data: dict) -> None:
    print(f"\n{name}: " + json.dumps(data, sort_keys=True))
    if REPORT:
        Path(REPORT).mkdir(parents=True, exist_ok=True)
        (Path(REPORT) / f"{name}.json").write_text(json.dumps(data, indent=1, sort_keys=True))


# Polls `cond` every 10 ms; fails the test after `seconds` naming `what`.
def _wait(cond, seconds=60, what="it"):
    deadline = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.01)


# Returns the JSON lines of `path` as dicts ([] when it does not exist).
def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] \
        if path.exists() else []


# Provides a provider stand-in in its own process (race_world.py standin) that
# logs each arrival and answers after `delay` seconds (the test's indirect
# parameter, else 0.05); yields its log, base URL and delay, and terminates it
# afterwards. Function scope.
@pytest.fixture
def standin(tmp_path, request):
    delay = getattr(request, "param", 0.05)
    log, port = tmp_path / "standin.jsonl", tmp_path / "standin.port"
    proc = subprocess.Popen([sys.executable, SCRIPT, "standin", str(log), str(port), str(delay)])
    try:
        _wait(port.exists, 20, "the stand-in")
        yield {"log": log, "base": f"http://127.0.0.1:{port.read_text()}", "delay": delay}
    finally:
        proc.terminate()
        proc.wait(10)


# Returns the sha256 of the saved agent profiles file, or "" when absent.
def _profiles_digest() -> str:
    p = ap._path()
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


# Posts the page's switch request for `route`; returns the clock before it, the
# clock at its answer, and the answer. Asserts HTTP 200.
def _switch(w, route: str, on: bool) -> tuple[float, float, dict]:
    t0 = time.monotonic()
    status, body = _api(w, "POST", f"/api/providers/{route}/switch", {"on": on})
    t1 = time.monotonic()
    assert status == 200, body
    return t0, t1, body


# ------------------------------------------------------------------ API requests

# A sandboxed run's egress proxy sends Anthropic API requests from 16 clients
# without pause (answered at once, or after 50 ms so many are in flight) when
# the Anthropic API is turned off on the page: no request arrives after the
# page's answer, every later request and a burst of 64 are refused unsent,
# requests already written are answered and recorded as in flight, the Claude
# subscription's switch is untouched, and turning the API on again sends
# nothing and changes no saved profile.
@needs_sandbox
@pytest.mark.parametrize("standin", [0.0, 0.05], indirect=True,
                         ids=["answered-at-once", "answered-after-50ms"])
def test_no_api_request_reaches_the_provider_after_the_switch_is_acknowledged(
        journey, standin, tmp_path):
    w = journey
    pk.save("anthropic", provider_standin.GOOD["anthropic"])
    pk.save("kimi", kimi_standin.PLATFORM_KEY)
    ap.save("builder", {"route": "anthropic", "model": "anthropic/claude-sonnet-5"},
            [{"route": "kimi", "model": "kimi/kimi-k3"}])
    saved = _profiles_digest()
    out = tmp_path / "out"
    out.mkdir()
    sup = subprocess.Popen([sys.executable, SCRIPT, "supervise", str(tmp_path), str(out),
                            standin["base"], "16", "64"])
    try:
        _wait(lambda: (out / "hammering").exists(), 60, "the sandboxed run")
        _wait(lambda: len(_lines(standin["log"])) >= 40, 60, "requests at the stand-in")
        time.sleep(0.3)
        t_req, t_ack, body = _switch(w, "anthropic", False)
        # The clients go on for a while after the answer; then the burst.
        time.sleep(0.5)
        (out / "burst").write_text("1")
        assert sup.wait(120) == 0
    finally:
        if sup.poll() is None:
            sup.send_signal(signal.SIGTERM)
            sup.wait(30)
    res = json.loads((out / "results.json").read_text())
    arrivals = [r["mono"] for r in _lines(standin["log"])]
    hammer, burst = res["hammer"], res["burst"]
    late = [a for a in arrivals if a >= t_ack]
    assert late == [], f"{len(late)} request(s) reached the stand-in after the acknowledgement"
    after = [r for r in hammer if r["t0"] >= t_ack]
    assert after and {r["status"] for r in after} == {403}, "refused unsent after the answer"
    assert len(burst) == 64 and {r["status"] for r in burst} == {403}
    rows = _lines(out / "proxy.jsonl")
    sent = [r for r in rows if r.get("sent_mono") is not None]
    assert sent and max(r["sent_mono"] for r in sent) < t_ack
    assert len(sent) == len(arrivals), "each request the stand-in saw is one the proxy sent"
    refused = [r for r in rows if r["status"] == 403]
    assert refused and all("turned off" in r["reason"] and r["sent_mono"] is None
                           for r in refused)
    in_flight = [r for r in rows if r.get("in_flight_when_turned_off")]
    assert all(r["sent_mono"] < t_ack and r["status"] == 200 for r in in_flight)
    applied = body["applied"]
    assert applied["unconfirmed"] == [] and applied["processes"] >= 2, applied
    assert body["route"]["switch"] is False
    assert accounts.routes()["claude-code"].switch is True, "the subscription's own switch"
    # On again: nothing is sent by itself, no saved profile is rewritten.
    n = len(arrivals)
    _switch(w, "anthropic", True)
    time.sleep(0.5)
    assert len(_lines(standin["log"])) == n
    assert _profiles_digest() == saved
    assert accounts.routes()["anthropic"].switch is True
    _report(f"api_proxy_{standin['delay']}", {
        "requests_at_standin": n, "last_arrival_before_ack_ms": round((t_ack - max(arrivals)) * 1000, 2),
        "ack_latency_ms": round((t_ack - t_req) * 1000, 1),
        "hammer_requests_after_ack": len(after), "burst": len(burst),
        "in_flight_when_turned_off": len(in_flight),
        "refused_at_dispatch_after_check": sum(1 for r in refused if r.get("model")),
        "applied": applied})


# ------------------------------------------------------------------ subscription runtimes

# For each subscription, a broker session whose runtime sends from 8
# connections without pause: turning the subscription off ends the runtime's
# processes before the page's answer, nothing arrives after it, the turn ends
# on the turned-off refusal with its earlier requests counted, the next turn
# starts nothing, and every other switch stays on.
@pytest.mark.parametrize("standin", [0.0], indirect=True, ids=["answered-at-once"])
@pytest.mark.parametrize("route", ["claude-code", "chatgpt", "kimi-code", "glm-coding"])
def test_a_subscription_runtime_is_ended_before_the_switch_is_acknowledged(
        journey, standin, tmp_path, route):
    w = journey
    out = tmp_path / "out"
    out.mkdir()
    proc = subprocess.Popen([sys.executable, SCRIPT, "plan", str(tmp_path), str(out), route,
                             standin["base"]])
    try:
        _wait(lambda: (out / "plan-open").exists(), 60, "the session")
        _wait(lambda: len(_lines(standin["log"])) >= 40, 60, "the runtime's requests")
        time.sleep(0.3)
        t_req, t_ack, body = _switch(w, route, False)
        killed = json.loads((out / "killed.json").read_text())
        assert proc.wait(60) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
    for pid in killed["pids"]:
        assert switchgate._gone(pid), f"runtime process {pid} outlived the switch"
    assert killed["at"] < t_ack
    time.sleep(0.5)
    arrivals = [r["mono"] for r in _lines(standin["log"])]
    late = [a for a in arrivals if a >= t_ack]
    assert late == [], f"{len(late)} request(s) reached the stand-in after the acknowledgement"
    plan = json.loads((out / "plan.json").read_text())
    first, second = plan["first"], plan["second"]
    assert first["failure"]["code"] == chain.TURNED_OFF
    assert first["turned_off"] == {"route": route, "runtime_ended": True,
                                   "requests_sent_before": 1, "recalled": False}
    assert second["failure"]["code"] == chain.TURNED_OFF
    assert len((out / "runtimes.txt").read_text().split()) == 1, "nothing started after"
    assert body["applied"]["runtimes_ended"] == 1 and body["applied"]["unconfirmed"] == []
    pair = dict(PAIRS).get(route)
    if pair is not None:
        assert accounts.routes()[pair].switch is True, "the API of the same provider is untouched"
    assert all(r.switch for k, r in accounts.routes().items() if k != route), "nor any other"
    _report(f"subscription_{route}", {
        "requests_at_standin": len(arrivals),
        "last_arrival_before_ack_ms": round((t_ack - max(arrivals)) * 1000, 2),
        "ack_latency_ms": round((t_ack - t_req) * 1000, 1),
        "killed_before_ack_ms": round((t_ack - killed["at"]) * 1000, 2),
        "applied": body["applied"]})


# ------------------------------------------------------------------ one connection, not its pair

# Within each subscription and API pair, turning one off ends only its own
# registered runtimes and refuses only its own leases; the other connection's
# lease is still granted.
@pytest.mark.parametrize("sub,api", PAIRS, ids=[f"{s}+{a}" for s, a in PAIRS])
def test_each_connection_of_a_pair_is_admitted_and_ended_on_its_own(sub, api, monkeypatch):
    ended: list[str] = []
    gate = switchgate.local()
    tokens = []
    for r in (sub, api):
        with gate.lease(r):
            tokens.append(gate.register(r, lambda r=r: ended.append(r)))
    try:
        for off, other in ((sub, api), (api, sub)):
            accounts.set_permitted(off, False)
            assert ended == [off]
            with pytest.raises(switchgate.TurnedOff), switchgate.lease(off):
                pass
            with switchgate.lease(other):
                pass
            accounts.set_permitted(off, True)
            ended.clear()
            with switchgate.lease(off):
                pass
    finally:
        for t in tokens:
            gate.unregister(t)


# The lease orders the switch: a request being written when the switch goes
# off finishes before the switch returns, and the next lease is refused with
# TurnedOff.
def test_a_switch_waits_for_a_request_being_written_and_refuses_the_next(monkeypatch):
    gate = switchgate.local()
    order: list[str] = []
    writing, release = threading.Event(), threading.Event()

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
    accounts.set_permitted("openai", False)
    order.append("acknowledged")
    t.join()
    assert order == ["written", "acknowledged"]
    with pytest.raises(switchgate.TurnedOff), gate.lease("openai"):
        pass
    accounts.set_permitted("openai", True)


# An off message for a connection the switch file says is on is answered at
# once (no wait for the lease being written, no runtime ended) and the next
# lease is granted.
def test_an_off_message_for_a_connection_that_is_on_holds_up_no_request():
    gate = switchgate.local()
    writing, release = threading.Event(), threading.Event()

    # Holds an OpenAI lease until released.
    def send():
        with gate.lease("openai"):
            writing.set()
            release.wait(10)

    t = threading.Thread(target=send)
    t.start()
    try:
        writing.wait(5)
        started = time.monotonic()
        report = gate.apply_off("openai", timeout=3)
        assert time.monotonic() - started < 1, "it waited for the lease"
        assert report["state"] == switchgate.ON and report["runtimes_ended"] == 0
        with gate.lease("openai"):      # beside the one still being written
            pass
    finally:
        release.set()
        t.join()


# A sandboxed command that may make a model request gets its supervisor's switch lease
# service socket and key in its sandbox, and that key is a registered credential name, so no
# agent process inherits it. (Since M13 S5 the sandboxed commands that call a model are the
# Designer's drafting call alone; a Task Planner `spec-turn` was checked here before.)
def test_every_sandboxed_command_reads_the_switch_from_its_supervisor(monkeypatch, tmp_path):
    import shutil
    import tempfile

    from harness import cli
    from harness.config import load_config
    from harness.subscription import broker as plan_broker
    from harness.workflow import drafting

    assert switchgate.KEY_ENV in credentials_names()
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    monkeypatch.setattr(cli, "_config_for", lambda _args: config)
    monkeypatch.setattr(sandbox, "verify", lambda: ["not contained"])
    monkeypatch.setattr(sandbox, "available", lambda: (True, ""))
    monkeypatch.setattr(drafting, "hand_in", lambda run_id, own: ("", {"entries": []}))
    monkeypatch.setattr(drafting, "definition_for", lambda request: {})
    monkeypatch.setattr(plan_broker, "supervise",
                        lambda *a, **k: ({}, None, lambda *a2, **k2: type(
                            "Started", (), {"stop": staticmethod(lambda: None)})()))
    got: dict = {}

    # Stand-in sandbox.run_supervised: keeps the extra environment and runs the services hook
    # in a short private directory, as the real supervisor makes, to collect what it adds.
    def run_supervised(argv, binds, *, env_extra=None, services=None, **kw):
        got["env"] = dict(env_extra or {})
        private = Path(tempfile.mkdtemp(prefix="pv-"))
        try:
            extra, stop = services(private)
            got["env"].update(extra)
            stop()
        finally:
            shutil.rmtree(private, ignore_errors=True)
        return 0

    monkeypatch.setattr(sandbox, "run_supervised", run_supervised)
    (tmp_path / "tickets").mkdir()
    args = cli.build_parser().parse_args([
        "--config", str(ROOT / "config/pipeline.yaml"), "--tickets-root", str(tmp_path / "tickets"),
        "designer-draft", "--drafting-id", "designer-draft-abc123"])
    assert cli._enter_sandbox(args, ["designer-draft", "--drafting-id",
                                     "designer-draft-abc123"]) == 0
    env = got["env"]
    assert "HASKAP_PLAN_SOCKET" not in env
    assert env[switchgate.SOCKET_ENV] == "/tmp/" + switchgate.SOCKET_NAME
    assert env[switchgate.KEY_ENV]


# Returns: every credential name the hardening knows.
def credentials_names():
    from harness.runtime import credentials
    return credentials.credential_names()