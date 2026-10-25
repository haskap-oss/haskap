# tests/support/race_world.py
# Purpose: Processes for the connection-switch race tests, each run as its own process.
# Used by: tests/providers/test_switch_race.py, tests/providers/test_disconnect_race.py,
#   tests/execution/test_resume_reconnect.py (they run this file by path with a command name;
#   it also runs itself: `hammer` inside the sandbox from `supervise`, and `runtime` from `plan`).
# Each runs as its own process, the way Haskap's do, so the ordering measured is the one between
# processes:
# * `standin LOG PORTFILE DELAY`: a provider stand-in that writes one line per request it
#   receives, with the host's monotonic clock at its arrival (time.monotonic: the same clock in
#   every process of this host), then answers after DELAY seconds;
# * `supervise TMP OUT UPSTREAM THREADS BURST [KEY [GENS]]`: a run's supervisor, which starts
#   `hammer` in a real sandbox (sandbox.run_supervised) with the switch's lease service
#   (switchgate.with_service), as `harness run` and `harness spec-turn` do;
# * `hammer OUT UPSTREAM THREADS BURST`: inside the sandbox, a run's egress proxy
#   (harness.runtime.proxy) and THREADS clients sending Anthropic API requests through it without
#   pause, until OUT/burst exists; then BURST requests at once; what each got, with its clock, in
#   OUT/results.json;
# * `plan TMP OUT ROUTE UPSTREAM`: a supervisor's broker session (broker.Session) on the
#   subscription ROUTE, whose stand-in runtime is a process that sends requests to the stand-in
#   from 8 threads without pause (as a runtime holding its own connections does); the turns'
#   results in OUT/plan.json;
# * `runtime UPSTREAM`: that runtime process;
# * `stale OUT UPSTREAM THREADS BURST`: an unsandboxed Haskap process that loads its credentials
#   as the command line does (an exported ANTHROPIC_API_KEY and the saved one), runs an egress
#   proxy (proxy.egress) and hammers it like `hammer`; then reports what it still holds and what
#   a child it starts inherits.
# `hammer` and `stale` also run one queued retry: a request the stand-in refuses as overloaded
# before the connection is disconnected, sent again only after it (as a client's retry loop
# does). `supervise` may hand the sandboxed command the key in its environment, as a run's
# supervisor does (KEY), so what the sandboxed process holds can be checked after.
# Standard library and the harness only. Nothing leaves 127.0.0.1.

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ANSWER = {"id": "msg_race", "type": "message", "role": "assistant", "model": "claude-sonnet-5",
          "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
          "usage": {"input_tokens": 5, "output_tokens": 1}}
BODY = json.dumps({"model": "claude-sonnet-5", "max_tokens": 16,
                   "messages": [{"role": "user", "content": "hi"}]}).encode()
# A request the stand-in answers as overloaded (Anthropic's 529): the first
# attempt of a queued retry.
FAIL_MARK = b"race-overloaded-please-retry"
FAIL_BODY = json.dumps({"model": "claude-sonnet-5", "max_tokens": 16, "messages": [
    {"role": "user", "content": FAIL_MARK.decode()}]}).encode()
OVERLOADED = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}


# How the stand-in names the credential a request carried: 16 hex characters of its SHA-256,
# never the credential itself; "" for none.
def key_tag(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode()).hexdigest()[:16] if value else ""


# Runs the provider stand-in until killed: logs each request (arrival clock, path, whether it is
# the overloaded mark, client name, key tag), waits `delay` seconds, then answers 200, or 529
# overloaded for a FAIL_MARK request.
# Side effects: appends to `log`; writes the port to `portfile` atomically; serves forever.
def standin(log: str, portfile: str, delay: str) -> None:
    lock = threading.Lock()
    out = open(log, "a", buffering=1)  # noqa: SIM115 - open for the process's life
    wait = float(delay)

    # The stand-in's HTTP/1.1 request handler.
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        # Logs, waits and answers one request; a client that has gone away is ignored.
        def do_POST(self):
            at = time.monotonic()
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            fail = FAIL_MARK in body
            auth = self.headers.get("authorization") or ""
            presented = self.headers.get("x-api-key") or (
                auth[7:] if auth.lower().startswith("bearer ") else auth)
            with lock:
                out.write(json.dumps({"mono": at, "path": self.path, "fail": fail,
                                      "who": self.headers.get("x-race-client", ""),
                                      "key": key_tag(presented)}) + "\n")
            time.sleep(wait)
            data = json.dumps(OVERLOADED if fail else ANSWER).encode()
            try:
                self.send_response(529 if fail else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                self.close_connection = True    # the client is gone (a runtime ended)

        # Silences the default request log.
        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    Path(portfile + ".tmp").write_text(str(srv.server_address[1]))
    os.replace(portfile + ".tmp", portfile)
    srv.serve_forever()


# Runs `hammer` in a real sandbox (read-write TMP, read-only checkout and interpreter) with the
# switch's lease service, as a run's supervisor does.
# Inputs: key is handed in as ANTHROPIC_API_KEY when given; gens are the connection generations
#   the supervisor read the key under (JSON), handed in as `harness run` hands them.
# Returns: the sandboxed command's exit code from sandbox.run_supervised.
# Side effects: writes OUT/supervisor.pid.
def supervise(tmp: str, out: str, upstream: str, threads: str, burst: str, key: str = "",
              gens: str = "") -> int:
    sys.path.insert(0, str(ROOT))
    from harness.runtime import credentials, sandbox, switchgate

    b = sandbox.Binds()
    b.add_rw(Path(tmp))
    b.add_ro(ROOT)
    sandbox.add_interpreter(b)
    (Path(out) / "supervisor.pid").write_text(str(os.getpid()))
    return sandbox.run_supervised(
        [sys.executable, str(Path(__file__).resolve()), "hammer", out, upstream, threads, burst],
        b, cwd=Path(tmp), services=switchgate.with_service(None),
        env_extra={**({"ANTHROPIC_API_KEY": key} if key else {}),
                   **({credentials.GENERATIONS_ENV: gens} if gens else {})} or None)


# Returns a function that sends one Anthropic Messages request to `base` with the token as
# x-api-key and `who` as the client name (no environment proxies).
def _client(base: str, token: str, who: str, body: bytes = BODY):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # Sends the request.
    # Returns: its start and end clocks and the HTTP status (-1 when the connection failed).
    def one() -> dict:
        req = urllib.request.Request(base + "/v1/messages", data=body, method="POST")
        req.add_header("x-api-key", token)
        req.add_header("content-type", "application/json")
        req.add_header("x-race-client", who)
        t0 = time.monotonic()
        try:
            with opener.open(req, timeout=60) as r:
                r.read()
                status = r.status
        except urllib.error.HTTPError as e:
            e.read()
            status = e.code
        except OSError:
            status = -1
        return {"t0": t0, "t1": time.monotonic(), "status": status}

    return one


# Inside the sandbox: starts a run's egress proxy holding the Anthropic key and drives it (_drive).
# Errors: AssertionError when not run in the sandbox.
# Side effects: moves a handed-in key out of the environment into the process's store, as the
#   command line does; writes OUT/held-at-start.json and OUT/results.json.
def hammer(out: str, upstream: str, threads: str, burst: str) -> None:
    sys.path.insert(0, str(ROOT))
    from harness.runtime import credentials, sandbox
    from harness.runtime import proxy as proxy_mod

    o = Path(out)
    assert os.environ.get(sandbox.MARKER) == "1", "not in the sandbox"
    proxy_mod.UPSTREAM["anthropic"] = upstream
    if os.environ.get("ANTHROPIC_API_KEY"):
        # Handed in by the supervisor, as a run's keys are: moved out of the
        # environment into the process's store, as the command line does.
        credentials.harden_environment(["ANTHROPIC_API_KEY"])
        keys = credentials.snapshot()
    else:
        keys = {"ANTHROPIC_API_KEY": "sk-ant-race-standin-0000"}
    p = proxy_mod.Proxy(keys, log_path=o / "proxy.jsonl", run_id="race").start()
    (o / "held-at-start.json").write_text(json.dumps(_held(p)))
    _drive(p, o, upstream, threads, burst)


# What this process still holds of the Anthropic API key: in the proxy, in the credential store,
# through secret_for, in the environment, and the names the proxy dropped.
def _held(p) -> dict:
    from harness.runtime import credentials

    name = "ANTHROPIC_API_KEY"
    return {"proxy": bool(p.state._secrets.get(name)), "store": bool(credentials._SECRETS.get(name)),
            "secret_for": bool(credentials.secret_for(name)), "environ": name in os.environ,
            "dropped": sorted(p.state.dropped)}


# Waits until the test writes `path`.
# Errors: TimeoutError after `seconds`, so a test that never writes it ends this process.
def _await_file(path: Path, seconds: float = 300.0) -> None:
    end = time.monotonic() + seconds
    while not path.exists():
        if time.monotonic() > end:
            raise TimeoutError(f"race_world: {path} was not written within {seconds:g} s")
        time.sleep(0.005)


# Hammers the proxy: THREADS clients without pause until OUT/burst exists, plus the queued retry,
# then BURST requests released together by a barrier.
# Side effects: writes OUT/hammering, then OUT/results.json with every result, what is still
#   held and the pid; stops the proxy unless stop_proxy is false.
def _drive(p, o: Path, upstream: str, threads: str, burst: str, stop_proxy: bool = True) -> None:
    token, _ = p.state.mint(role="builder", adapter="anthropic", call_id="race-call")
    one = _client(p.base_url, token, "hammer")
    results: list[dict] = []
    stop = threading.Event()
    # The queued retry: refused as overloaded now, sent again only after the
    # burst flag (after the acknowledgement), as a client's retry loop would.
    retried: list[dict] = []
    first_try = _client(p.base_url, token, "retry", FAIL_BODY)
    again = _client(p.base_url, token, "retry")

    # The queued retry: the overloaded first attempt now, the second only after OUT/burst exists.
    def retry():
        retried.append(first_try())
        _await_file(o / "burst")
        retried.append(again())

    rt = threading.Thread(target=retry)
    rt.start()

    # Sends requests until the stop event is set.
    def loop():
        while not stop.is_set():
            results.append(one())

    ts = [threading.Thread(target=loop) for _ in range(int(threads))]
    for t in ts:
        t.start()
    (o / "hammering").write_text("1")
    try:
        _await_file(o / "burst")
    finally:
        stop.set()
    for t in ts:
        t.join()
    n = int(burst)
    gate = threading.Barrier(n)
    burst_results: list[dict] = []
    burst_one = _client(p.base_url, token, "burst")

    # Waits at the barrier, then sends one burst request.
    def fire():
        gate.wait()
        burst_results.append(burst_one())

    bs = [threading.Thread(target=fire) for _ in range(n)]
    for t in bs:
        t.start()
    for t in bs:
        t.join()
    rt.join()
    held = _held(p)
    if stop_proxy:
        p.stop()
    (o / "results.json").write_text(json.dumps({"hammer": results, "burst": burst_results,
                                                "retry": retried, "held": held,
                                                "pid": os.getpid()}))


# An unsandboxed Haskap process, started before the disconnection with the key exported and saved
# (the test sets both): credentials loaded as the command line loads them, the real egress proxy
# (proxy.egress), hammered as in `hammer`; then records whether a child started through
# subprocess_env inherits ANTHROPIC_API_KEY.
# Side effects: writes OUT/held-at-start.json and OUT/results.json (with child_inherits).
def stale(out: str, upstream: str, threads: str, burst: str) -> None:
    sys.path.insert(0, str(ROOT))
    import subprocess

    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from harness.runtime.run_env import subprocess_env

    o = Path(out)
    credentials.apply_saved_provider_keys()
    credentials.harden_environment(["ANTHROPIC_API_KEY"])
    proxy_mod.UPSTREAM["anthropic"] = upstream
    with proxy_mod.egress(runs_root=o, run_id="stale") as p:
        (o / "held-at-start.json").write_text(json.dumps(_held(p)))
        _drive(p, o, upstream, threads, burst, stop_proxy=False)
    # What a child of this process inherits now (every child's environment
    # goes through `subprocess_env`).
    child = subprocess.run([sys.executable, "-c", "import os; print('ANTHROPIC_API_KEY' in os.environ)"],
                           env=subprocess_env(dict(os.environ)), capture_output=True, text=True,
                           check=False)
    res = json.loads((o / "results.json").read_text())
    res["child_inherits"] = child.stdout.strip() == "True"
    (o / "results.json").write_text(json.dumps(res))


# A subscription runtime's stand-in: one process per turn whose requests go out on connections of
# its own (Haskap never sees them one by one, as with Claude Code's TLS), so only ending the
# process ends them. It holds a credential in memory and a per-session copy on disk, as real
# runtimes do, until purge().
class _HammerRuntime:
    # Keeps the session, upstream and output folder and writes the on-disk credential copy.
    def __init__(self, session, upstream: str, out: Path):
        self.session, self.upstream, self.out = session, upstream, out
        self.proc = None
        self.boundary = {"runtime": "stand-in"}
        self._cut = False
        self._plock = threading.Lock()
        # What a runtime holds for its connection: a credential in memory and
        # a per-session copy of it on disk (as Codex's token, a Claude Code
        # configuration directory or a Kimi CLI session do).
        self.credential = "race-runtime-credential-0000"
        self.copy = out / f"session-credential-{os.getpid()}.json"
        self.copy.write_text(json.dumps({"token": self.credential}))

    # Drops what it held after a disconnection: the in-memory credential and the on-disk copy.
    # Side effects: deletes the copy; writes OUT/purged.json with the clock.
    def purge(self):
        self.credential = ""
        self.copy.unlink(missing_ok=True)
        (self.out / "purged.json").write_text(json.dumps({"at": time.monotonic()}))

    # Nothing to start; returns an empty handshake.
    def start(self):
        return {}

    # Returns a fixed thread id.
    def start_thread(self, **kw):
        return {"id": "race-thread"}

    # Returns the given thread id.
    def resume_thread(self, thread_id, **kw):
        return {"id": thread_id}

    # Marks the runtime cut and kills the running turn's process tree.
    # Side effects: writes OUT/killed.json with the pids and the clock.
    def cut(self):
        from harness.runtime import switchgate

        with self._plock:
            self._cut = True
            p = self.proc
        if p is not None:
            pids = switchgate.kill_tree(p)
            (self.out / "killed.json").write_text(json.dumps(
                {"pids": pids, "at": time.monotonic()}))

    # Starts the `runtime` process for this turn and waits until it ends, the turn is cancelled or
    # `timeout` passes.
    # Returns: a failed TurnResult (requests=1); a failed one at once when already cut.
    # Side effects: appends the pid to OUT/runtimes.txt.
    def run_turn(self, thread_id, inputs, *, output_schema=None, effort=None, timeout=60,
                 cancelled=lambda: False, max_requests=None, idle_seconds=None):
        import subprocess

        from harness.subscription.codex_runtime import TurnResult

        with self._plock:
            if self._cut:
                return TurnResult(status="failed")
            self.proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "runtime", self.upstream],
                start_new_session=True)
            with (self.out / "runtimes.txt").open("a") as f:
                f.write(f"{self.proc.pid}\n")
        deadline = time.monotonic() + timeout
        while self.proc.poll() is None and not cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        return TurnResult(turn_id="race-turn", status="failed", requests=1)

    # Kills the turn's process if it is still running.
    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


# Opens a broker session on the subscription `route` with the stand-in runtime and makes two
# turns.
# Side effects: replaces broker.Session._start in this process; writes OUT/plan-open, then
#   OUT/plan.json with both results, when the session was cut and whether it was disconnected.
def plan(tmp: str, out: str, route: str, upstream: str) -> None:
    sys.path.insert(0, str(ROOT))
    from harness.subscription import broker

    o = Path(out)
    provider = {v: k for k, v in broker.ROUTE_OF.items()}[route]
    # As broker.Session._start: the allowance is taken (a restart passes it) and not used.
    broker.Session._start = lambda self, allowance=None: self._adopt(_HammerRuntime(self, upstream, o))
    s = broker.Session(provider=provider, model="race-model", instructions="x",
                       tools_socket=None)
    s.open()
    (o / "plan-open").write_text("1")
    first = s.turn(text="go", images=[], output_schema=None)
    second = s.turn(text="go on", images=[], output_schema=None)
    s.close()
    (o / "plan.json").write_text(json.dumps({"first": first, "second": second,
                                             "cut_at": s.cut_at,
                                             "disconnected": s.disconnected}))


# The stand-in runtime process: 8 threads sending requests to `upstream` without pause, forever.
def runtime(upstream: str) -> None:
    one = _client(upstream, "runtime-own-credential", "runtime")

    # Sends requests forever.
    def loop():
        while True:
            one()

    for _ in range(8):
        threading.Thread(target=loop, daemon=True).start()
    while True:
        time.sleep(1)


if __name__ == "__main__":
    cmd, *rest = sys.argv[1:]
    out = {"standin": standin, "supervise": supervise, "hammer": hammer, "plan": plan,
           "runtime": runtime, "stale": stale}[cmd](*rest)
    sys.exit(out if isinstance(out, int) else 0)
