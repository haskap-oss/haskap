# tests/subscriptions/test_account_slots.py
# Purpose: Checks plan sessions per subscription account across runs on this computer
#   (harness.subscription.account_slots) and the scheduler that resumes paused runs
#   (harness.subscription.continuation.Scheduler).
# Used by: pytest (scripts/run_tests.py collects it).
# A paused run is judged by the account it paused on, not by the ChatGPT sign-in, and at
# most one run per account is resumed in one scan. Two run processes on one subscription
# with HASKAP_PLAN_MAX_CONCURRENT=1 never have a request at the stand-in at the same
# time (from the stand-in's own request times); with 2 they do; two subscriptions never
# wait for each other. A place held by a process that was killed is free at once
# (flock). Inside a sandbox the run's broker holds the place for it. A run that waits
# for a place says so in its activity. The worker processes run
# tests/support/account_slot_worker.py.

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.record import checkpoints
from harness.subscription import account_slots, broker, continuation

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
GLM = "glm-coding/glm-5.3"
DELAY = 0.8


# ------------------------------------------------------------------ the scheduler

# Writes a run folder as a run paused at a plan limit on provider leaves it, set to
# resume by itself, with its reset an hour ago.
# Returns: The run folder.
def _paused(runs: Path, name: str, provider: str) -> Path:
    run = runs / name
    run.mkdir(parents=True)
    cp = checkpoints.write(run, {"ticket_id": "T-1", "round": 1, "stage": "build",
                                 "detail": "Plan usage limit reached", "spend": {},
                                 "envelope_usd": 2.0, "working_usd": 1.8, "workflow_sha256": "",
                                 "deadline": {"seconds": 3600.0, "used": 10.0},
                                 "kind": "plan_limit",
                                 "failure": {"kind": "allowance_exhausted",
                                             "label": "Plan usage limit reached"},
                                 "provider": provider, "model": "m", "role": "builder",
                                 "thread_id": "thread-1", "reset_at": time.time() - 3600,
                                 "on_limit": "resume_automatically", "policy": "subscription_only"})
    lines = [{"event": "budget_checkpoint", "ticket_id": "T-1", "round": 1, "stage": "build",
              "checkpoint_id": cp["checkpoint_id"], "sha256": cp["sha256"], "path": cp["path"],
              "detail": "x", "recorded_usd": 0.0, "envelope_usd": 2.0, "working_usd": 1.8},
             {"event": "ticket_outcome", "ticket_id": "T-1", "status": "paused_limit",
              "rounds_used": 1}]
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return run


# Checks that the scheduler resumes only runs whose own account is connected, asks each
# run's account, decides nothing for the signed-out one, and resumes it once signed in.
def test_each_paused_run_is_judged_by_the_account_it_paused_on(tmp_path, monkeypatch):
    # The ChatGPT sign-in is fine; the Claude subscription is signed out.
    states = {"openai": "connected", "claude-code": "not_connected", "glm-coding": "connected"}
    asked: list[str] = []

    # Stand-in account_state_of: records the provider asked and returns its state.
    def state_of(provider: str) -> str:
        asked.append(provider)
        return states[provider]

    monkeypatch.setattr(continuation, "account_state_of", state_of)
    _paused(tmp_path, "run-claude", "claude-code")
    _paused(tmp_path, "run-glm", "glm-coding")
    started: list[str] = []
    s = continuation.Scheduler(tmp_path, lambda rid, aid: started.append(rid))
    assert s.tick() == ["run-glm"] and started == ["run-glm"]
    assert set(asked) == {"claude-code", "glm-coding"}, "each by its own account"
    assert continuation.checkpoints.state_of(
        tmp_path / "run-claude", continuation.checkpoint(tmp_path / "run-claude")["checkpoint_id"]
    ) is None, "nothing was decided for the signed-out one"
    # Signed in again: the next scan resumes it.
    states["claude-code"] = "connected"
    assert s.tick() == ["run-claude"]


# Checks that an injected account_state callback is called with the route, and that one
# taking no argument is also accepted.
def test_an_injected_account_state_is_asked_for_the_route(tmp_path):
    _paused(tmp_path, "run-a", "kimi-code-signin")
    _paused(tmp_path, "run-b", "openai")
    started: list[str] = []
    s = continuation.Scheduler(tmp_path, lambda rid, aid: started.append(rid),
                               account_state=lambda route: {"kimi-code-signin": "expired",
                                                            "openai": "connected"}[route])
    assert s.tick() == ["run-b"]
    # The earlier form, without the route, is still accepted.
    s = continuation.Scheduler(tmp_path, lambda rid, aid: started.append(rid),
                               account_state=lambda: "connected")
    assert s.tick() == ["run-a"]


# Checks that one scan resumes at most one run per account.
def test_one_run_per_account_is_resumed_in_one_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(continuation, "account_state_of", lambda p: "connected")
    for name in ("run-1", "run-2", "run-3"):
        _paused(tmp_path, name, "glm-coding")
    _paused(tmp_path, "run-4", "openai")
    started: list[str] = []
    s = continuation.Scheduler(tmp_path, lambda rid, aid: started.append(rid))
    first = s.tick()
    assert sorted(first) == ["run-1", "run-4"], "one on the GLM Coding Plan, and the ChatGPT one"
    assert s.tick() == ["run-2"] and s.tick() == ["run-3"] and s.tick() == []


# ------------------------------------------------------------------ across processes

# Threaded HTTP stand-in that records each request's provider and start and end times.
class _Standin(ThreadingHTTPServer):
    daemon_threads = True

    # Starts with no requests on the given port (0 for any free port).
    def __init__(self, port: int):
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", port), _Handler)


# Request handler for _Standin: each POST takes DELAY seconds and is recorded.
class _Handler(BaseHTTPRequestHandler):
    # Records one request's provider and timing and answers "{}".
    def do_POST(self):
        start = time.monotonic()
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        time.sleep(DELAY)
        end = time.monotonic()
        with self.server.lock:
            self.server.requests.append({"provider": body.get("provider"), "start": start,
                                         "end": end})
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    # Silences request logging.
    def log_message(self, *a):
        pass


# Function-scoped fixture: a running _Standin on a free port; shut down afterwards.
@pytest.fixture
def standin():
    srv = _Standin(0)                       # a port the kernel gives it
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()


# Starts one account_slot_worker process per provider, releases them together, and waits
# for them to finish.
# Returns: The stand-in's requests sorted by start time.
# Errors: AssertionError when a worker fails, a worker never gets ready, or the request
# count differs.
def _workers(tmp_path: Path, srv: _Standin, providers: list[str], cap: int | None,
             calls: int = 2) -> list[dict]:
    env = dict(os.environ)
    env.pop("HASKAP_PLAN_MAX_CONCURRENT", None)
    if cap is not None:
        env["HASKAP_PLAN_MAX_CONCURRENT"] = str(cap)
    env["PYTHONPATH"] = str(ROOT)
    go = tmp_path / "go"
    url = f"http://127.0.0.1:{srv.server_address[1]}/turn"
    procs = [subprocess.Popen([sys.executable, "-m", "tests.support.account_slot_worker", p, url,
                               str(go), str(calls)], cwd=ROOT, env=env)
             for p in providers]
    try:
        # Each worker has imported everything before it waits; started together.
        assert _until(lambda: len(list(tmp_path.glob("go.ready.*"))) == len(procs)
                      or any(p.poll() is not None for p in procs), 120)
        go.touch()
        for p in procs:
            assert p.wait(timeout=180) == 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
                p.wait()
    assert len(srv.requests) == calls * len(providers)
    return sorted(srv.requests, key=lambda r: r["start"])


# Returns every pair of requests whose times overlap.
def _overlapping(reqs: list[dict]) -> list[tuple[dict, dict]]:
    return [(a, b) for i, a in enumerate(reqs) for b in reqs[i + 1:]
            if b["start"] < a["end"] and a["start"] < b["end"]]


# Checks that two processes on one account with one place never overlap requests and
# give every place back.
def test_two_runs_on_one_account_with_one_place_never_overlap(tmp_path, standin):
    reqs = _workers(tmp_path, standin, ["glm-coding", "glm-coding"], cap=1)
    assert _overlapping(reqs) == [], reqs
    assert account_slots.holders("glm-coding", 1) == [], "every place was given back"


# Checks the control: with two places the stand-in sees overlapping requests.
def test_with_two_places_two_runs_do_run_at_once(tmp_path, standin):
    reqs = _workers(tmp_path, standin, ["glm-coding", "glm-coding"], cap=2)
    assert _overlapping(reqs), reqs


# Checks that runs on different accounts overlap and only across accounts.
def test_different_accounts_do_not_wait_for_each_other(tmp_path, standin):
    reqs = _workers(tmp_path, standin, ["glm-coding", "claude-code"], cap=1)
    pairs = _overlapping(reqs)
    assert pairs and all(a["provider"] != b["provider"] for a, b in pairs), reqs


# Checks that a place held by a process killed with SIGKILL is free at once.
def test_a_place_held_by_a_killed_process_is_free_at_once():
    code = ("from harness.subscription import account_slots as a\n"
            "s = a.try_local('claude-code', 1, {'run_id': 'run-crashed'})\n"
            "print('held' if s else 'busy', flush=True)\n"
            "import time; time.sleep(120)\n")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONPATH": str(ROOT)})
    try:
        assert p.stdout.readline().strip() == "held"
        assert account_slots.try_local("claude-code", 1) is None
        assert account_slots.holders("claude-code", 1) == ["run-crashed"]
        os.kill(p.pid, signal.SIGKILL)
        p.wait(timeout=10)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    slot = account_slots.try_local("claude-code", 1)
    assert slot is not None, "the kernel released the killed holder's lock"
    slot.release()


# ------------------------------------------------------------------ inside a sandbox: the broker

# Function-scoped fixture: a run's Broker with its socket and key in the environment and
# one place per account; stopped and removed afterwards.
@pytest.fixture
def run_broker(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="wfix11-", dir="/tmp"))
    b = broker.Broker(d / "p.sock", d, [], key="run-key", models=set())
    monkeypatch.setenv(broker.SOCKET_ENV, str(d / "p.sock"))
    monkeypatch.setenv(broker.KEY_ENV, "run-key")
    monkeypatch.setenv("HASKAP_PLAN_MAX_CONCURRENT", "1")
    try:
        yield b
    finally:
        b.stop()
        shutil.rmtree(d, ignore_errors=True)


# Polls cond every 20 ms until it is true or timeout seconds pass.
# Returns: The last result of cond.
def _until(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


# Checks that inside a sandbox the broker takes the place for the run, other runs see it
# taken, another account has its own, and the place is given back on release.
def test_the_runs_broker_holds_the_place_while_the_run_keeps_it(run_broker):
    held, _ = account_slots.try_take("glm-coding", 1, {"run_id": "run-inside"})
    assert held is not None and held.sock is not None, "taken by the broker, outside the sandbox"
    # The place is the account's on this computer: a run outside sees it taken.
    assert account_slots.try_local("glm-coding", 1) is None
    again, by = account_slots.try_take("glm-coding", 1, {"run_id": "run-other"})
    assert again is None and by == ["run-inside"]
    other, _ = account_slots.try_take("claude-code", 1)
    assert other is not None and other.sock is not None, "another account has its own"
    other.release()
    held.release()
    assert _until(lambda: (s := account_slots.try_local("glm-coding", 1)) is not None
                  and (s.release() or True)), "given back when the run lets go"


# Checks that the broker refuses a place request with the wrong run key.
def test_the_broker_serves_places_only_to_its_run(run_broker, monkeypatch):
    monkeypatch.setenv(broker.KEY_ENV, "not-the-run-key")
    import socket as so

    s = so.socket(so.AF_UNIX, so.SOCK_STREAM)
    s.connect(os.environ[broker.SOCKET_ENV])
    f = s.makefile("rw")
    f.write(json.dumps({"op": "slot", "key": "wrong", "provider": "glm-coding"}) + "\n")
    f.flush()
    assert json.loads(f.readline()) == {"held": False, "refused": True, "holders": []}
    s.close()
    assert account_slots.holders("glm-coding", 1) == []


# ------------------------------------------------------------------ waiting, on the record

# Checks that a call waiting for a held place records account_wait, appears in the
# activity feed, sends nothing while it waits, and is admitted once the place is
# released.
def test_a_run_waiting_for_a_place_says_so_in_its_activity(tmp_path, monkeypatch):
    from harness.agents import schemas, sdk_stages
    from harness.config import ModelSpec, load_config
    from harness.models import Role
    from harness.record import events
    from harness.record.audit import AuditLog
    from harness.subscription import plan_role
    from harness.ui import reader
    from tests.support.account_slot_worker import StandinSession

    monkeypatch.setenv("HASKAP_PLAN_MAX_CONCURRENT", "1")
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(account_slots, "POLL_SECONDS", 0.05)
    turns: list[float] = []

    # Stand-in plan session whose turns complete at once and record their time.
    class Session(StandinSession):
        # Records the turn's time and returns a completed minimal answer.
        def turn(self, *, output_schema, **kw):
            from tests.support.claude_standin import minimal

            turns.append(time.monotonic())
            return {"status": "completed", "text": json.dumps(minimal(output_schema)),
                    "usage": {}, "requests": 1, "failure": None, "runtime": {}}

    monkeypatch.setattr(plan_role, "session",
                        lambda **k: (Session("", "glm-coding"), {"thread_id": "T", "resumed": False}))
    # Another run holds the GLM Coding Plan's one place.
    other = account_slots.try_local("glm-coding", 1, {"run_id": "run-other"})
    assert other is not None
    audit = AuditLog(tmp_path / "runs", "run-waits")
    cfg = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                 "repo_path": tmp_path})

    # Stand-in billing that records nothing.
    class Billing:
        # Does nothing.
        def record(self, **k):
            pass

    # Runs one traced synthesizer plan call on glm-coding.
    async def call():
        return await sdk_stages._run_plan_traced(
            stage="synthesize", tracer=None, ticket_id="T-1", candidate_id=None, builder_id=None,
            round=1, span_ids=[], run_id="run-waits", replayed_sink=None, audit=audit,
            tool_sink=None, billing=Billing(), plan_provider="glm-coding",
            role=Role.SYNTHESIZER,
            spec=ModelSpec(model=GLM, api_key_env="ZAI_CODING_API_KEY"), message="m",
            response_schema=schemas.SynthesisOut, config=cfg, config_path=CONFIG,
            workspace=None)

    out: list = []
    t = threading.Thread(target=lambda: out.append(asyncio.run(call())))
    t.start()

    # Returns the account_wait events on the audit log.
    def waits() -> list[dict]:
        return [e for e in audit.entries() if e.get("event") == "account_wait"]

    assert _until(lambda: len(waits()) == 1), "the wait is on the record while it waits"
    assert turns == [], "nothing is sent while it waits"
    feed = reader.activity([events.parse(e) for e in audit.entries()], [])
    waiting = [r for r in feed if r["event"] == "account_wait"]
    assert waiting and "run-other" in waiting[0]["what"] and waiting[0]["who"]
    [w] = waits()
    assert (w["outcome"], w["account"], w["cap"], w["held_by"]) == (
        "waiting", "glm-coding", 1, ["run-other"])
    time.sleep(0.3)
    assert turns == [] and t.is_alive(), "still waiting, and still sending nothing"
    other.release()
    t.join(timeout=30)
    assert not t.is_alive() and out and out[0][0] is not None
    done = waits()[-1]
    assert done["outcome"] == "admitted" and done["waited_seconds"] >= 0.3
    assert len(turns) == 1
