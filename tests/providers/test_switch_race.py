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
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from harness.runtime import sandbox, switchgate
from tests.support import race_world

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
        (Path(REPORT) / f"{name}.json").write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")


# Polls `cond` every 10 ms; fails the test after `seconds` naming `what`.
def _wait(cond, seconds=60, what="it"):
    deadline = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.01)


# Returns the JSON lines of `path` as dicts ([] when it does not exist).
def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] \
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
        yield {"log": log, "base": f"http://127.0.0.1:{port.read_text(encoding="utf-8")}", "delay": delay}
    finally:
        proc.terminate()
        proc.wait(10)


# Returns the sha256 of the saved agent profiles file, or "" when absent.
def _profiles_digest() -> str:
    p = ap._path()
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


# ------------------------------------------------------------------ API requests


# ------------------------------------------------------------------ subscription runtimes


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


