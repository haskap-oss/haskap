# tests/support/ui_restart.py
# Purpose: The Haskap UI as a process of its own, killed and started again under live runs.
# Used by: tests/journeys/test_ui_restart_control.py, tests/journeys/test_ui_restart_path.py; it also
#   starts itself as `python -m tests.support.ui_restart serve ...` and `... scripted-run ...`.
# Synthetic only: nothing here reads a real run.
# * UIProcess: the real UI server (harness.ui.server.serve) in a child process on a port of its own,
#   its children rerouted to a journey's wrapper (--wrapper, as tests.support.journey_world does
#   in-process) and, for the scripted runs below, started at boot (--scripted) through the same
#   controlled spawn start_run uses. Killed with SIGKILL, it is a UI that crashed; started again on
#   the same port, it is the restarted UI.
# * scripted-run: a stand-in for `harness run`, a real process tree writing a real record:
#   run_start through the real AuditLog, a heartbeat, a ledger-shaped file the UI must never touch, a
#   child in its session and a second child that left the session (setsid) but carries the run's
#   control token in its inherited environment. SIGTERM writes run_interrupted, its outcome and
#   run_end, as a run does; each SIGTERM it receives is counted in `<run id>.signals`. While
#   `slow-stop` exists it does not finish stopping.
#     python -m tests.support.ui_restart serve --config C --tickets T --port P ...
#     python -m tests.support.ui_restart scripted-run RUNS_ROOT RUN_ID SWITCHES

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- test side

# One UI process, signed in with `session`. `start` waits until it serves; kill() is a crash.
class UIProcess:
    # Keeps the settings the process is started with (stop grace, control scan interval, wrapper,
    # scripted runs, log file and the stand-in GitHub's addresses).
    def __init__(self, *, config: Path, tickets: Path, port: int, session: str,
                 wrapper: str = "", grace: float = 20.0, scan: float = 1.0,
                 scripted: tuple[str, ...] = (), log: Path | None = None,
                 github_git: str = "", github_api: str = "") -> None:
        self.config, self.tickets, self.port, self.session = config, tickets, port, session
        self.wrapper, self.grace, self.scan, self.scripted = wrapper, grace, scan, scripted
        self.log, self.github_git, self.github_api = log, github_git, github_api
        self.proc: subprocess.Popen | None = None

    # Starts the UI process in a session of its own and waits for its "ready" line.
    # Returns: self.
    # Errors: AssertionError when it exits or does not report ready within `timeout`.
    def start(self, timeout: float = 120) -> UIProcess:
        argv = [sys.executable, "-m", "tests.support.ui_restart", "serve",
                "--config", str(self.config), "--tickets", str(self.tickets),
                "--port", str(self.port), "--grace", str(self.grace), "--scan", str(self.scan),
                *(["--wrapper", self.wrapper] if self.wrapper else []),
                *(["--github-git", self.github_git] if self.github_git else []),
                *(["--github-api", self.github_api] if self.github_api else []),
                *[a for s in self.scripted for a in ("--scripted", s)]]
        err = open(self.log, "ab") if self.log else subprocess.DEVNULL  # noqa: SIM115
        self.proc = subprocess.Popen(argv, cwd=str(ROOT), env=dict(os.environ),
                                     stdout=subprocess.PIPE, stderr=err, text=True,
                                     start_new_session=True)
        if err is not subprocess.DEVNULL:
            err.close()
        line = ""
        end = time.monotonic() + timeout
        while time.monotonic() < end and self.proc.poll() is None:
            line = self.proc.stdout.readline()
            if line.startswith("ready"):
                break
        assert line.startswith("ready"), f"the UI did not start (exit {self.proc.poll()})"
        return self

    # The UI's base URL.
    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    # Sends a request to the UI with the session and its own Origin.
    # Returns: (status, decoded JSON body), for error statuses too.
    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        from harness.ui.server import SESSION_HEADER

        data = json.dumps(body or {}).encode() if method == "POST" else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            SESSION_HEADER: self.session, "Content-Type": "application/json",
            "Origin": self.base})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    # GETs `path`.
    def get(self, path: str) -> tuple[int, dict]:
        return self._call("GET", path)

    # POSTs `body` to `path`.
    def post(self, path: str, body: dict | None = None) -> tuple[int, dict]:
        return self._call("POST", path, body)

    # Kills the UI as a crash would: SIGKILL, nothing of it runs on.
    def kill(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.kill(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=30)

    # Kills the UI.
    def close(self) -> None:
        self.kill()


# The run-control registry's record for `key` under `runs_root` ({} when none).
def control_record(runs_root: Path, key: str) -> dict:
    from harness.runtime import run_control

    return run_control.Registry(runs_root).read(key) or {}


# The process identity the run-control record for `key` holds.
def identity_of(runs_root: Path, key: str):
    from harness.runtime import run_control

    return run_control.Identity.from_dict(control_record(runs_root, key).get("process") or {})


# Waits until `pred()` returns something true.
# Returns: that value.
# Errors: AssertionError after `timeout` seconds, naming `what` (or what() when it is callable).
def wait_for(pred, timeout: float = 60, every: float = 0.2, what: str = "condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        out = pred()
        if out:
            return out
        time.sleep(every)
    raise AssertionError(f"timed out waiting for {what() if callable(what) else what}")


# Every live process carrying `token` in its environment (a run's tree, wherever it went).
def carriers(token: str) -> list[int]:
    from harness.runtime import run_control

    return [int(p) for p in os.listdir("/proc")
            if p.isdigit() and run_control.carries(int(p), token)
            and (run_control.proc_stat(int(p)) or {}).get("state") not in ("Z", "X", None)]


# The run's records that only ever grow (its audit log, spans, request ledger, every other .jsonl)
# and its saved definition (workflow.json, the lineage). Its working state, rewritten by the run
# itself, is not among them.
# Returns: relative path to bytes.
def files_of(run_dir: Path) -> dict[str, bytes]:
    return {str(p.relative_to(run_dir)): p.read_bytes() for p in sorted(Path(run_dir).rglob("*"))
            if p.is_file() and (p.suffix == ".jsonl" or p.name == "workflow.json")}


# The files of `before` that are not a prefix of what they are now (changed rather than appended).
def only_appended(before: dict[str, bytes], after: dict[str, bytes]) -> list[str]:
    return [n for n, b in before.items() if not after.get(n, b"").startswith(b)]


# The completed lines of a run's audit log (one being written is skipped).
def audit(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    return read_jsonl(Path(run_dir) / "audit.jsonl")


# Holds the first model request `arm`'s predicate matches until `release` (a journey script's custom
# hook: it answers nothing, it only waits, up to 900 s), so a run is caught at a known point while
# its UI restarts. It puts itself first in the script's custom hooks.
class Gate:
    # Starts open with nothing armed.
    def __init__(self, script) -> None:
        self._lock = threading.Lock()
        self._match = None
        self.hit = threading.Event()
        self._open = threading.Event()
        self._open.set()
        self.seen = None
        script.custom.insert(0, self)

    # Arms the gate with predicate `match` and closes it.
    def arm(self, match) -> None:
        with self._lock:
            self._match = match
            self.hit.clear()
            self._open.clear()

    # Waits until an armed request has been caught.
    # Errors: AssertionError after `timeout` seconds, naming `what`.
    def wait(self, timeout: float, what: str) -> None:
        assert self.hit.wait(timeout), f"the run never reached {what}"

    # Opens the gate: the held request goes on.
    def release(self) -> None:
        self._open.set()

    # Holds the request when it is the first to match the armed predicate (a predicate error counts as
    # no match); answers nothing.
    def __call__(self, s):
        with self._lock:
            match = self._match
            try:
                mine = match is not None and bool(match(s))
            except Exception:  # noqa: BLE001 - a predicate's error is not the stand-in's answer
                mine = False
            if mine:
                self._match, self.seen = None, s
        if mine:
            self.hit.set()
            self._open.wait(900)


# ---------------------------------------------------------------- the UI process

# The serve command: the real UI server with the given stop grace and control scan, the stand-in
# GitHub, the wrapper for its children and the scripted runs started under control; prints "ready
# <port>" and serves until killed.
def _serve(args) -> int:
    from harness.config import load_config
    from harness.ui import server

    server.UIState.RUN_STOP_GRACE = args.grace
    server.UIState.CONTROL_SCAN_SECONDS = args.scan
    httpd = server.serve(config=load_config(Path(args.config)), config_path=Path(args.config),
                         tickets_root=Path(args.tickets), port=args.port)
    state = httpd.RequestHandlerClass.state
    if args.github_git:
        state.github_git = args.github_git          # the stand-in GitHub's git
    if args.github_api:
        state.github_api = args.github_api
    if os.environ.get("HASKAP_JOURNEY_BARE"):
        # The journey's stand-in GitHub answers this UI too (who the account is, for the
        # commit's author), as it answers the publisher the wrapper starts. It answers only
        # its own API address, so the UI is pointed there also when --github-api is not given.
        from tests.support.github_world import FakeGitHub

        state.github_transport = FakeGitHub(Path(os.environ["HASKAP_JOURNEY_BARE"]), token=None)
        state.github_api = "https://api.test"
    if args.wrapper:
        wrapper = args.wrapper

        # The argv with `-m harness.cli` replaced by the wrapper for spec-turn, run, resume and publish.
        def mine(argv):
            argv = list(argv)
            if argv[1:3] == ["-m", "harness.cli"] and {"spec-turn", "run", "resume",
                                                       "publish"} & set(argv):
                argv[1:3] = [wrapper]
            return argv

        cls_argv = type(state).cli_argv
        state.cli_argv = lambda *a, **kw: mine(cls_argv(state, *a, **kw))
        # Through the UI's own spawn, so a run still starts under its keeper.
        real_spawn = state.spawn
        state.spawn = lambda argv, **kw: real_spawn(mine(argv), **kw)
    for run_id in args.scripted:
        # As start_run spawns a run: under control, known as started here.
        argv = [sys.executable, "-m", "tests.support.ui_restart", "scripted-run",
                str(state.runs_root), run_id, str(Path(args.tickets).parent / "switches")]
        proc, tail = state._spawn_controlled(run_id, argv, "run")
        with state._lock:
            state.started[run_id] = server.StartedRun(run_id=run_id, process=proc, stderr=tail)
    print("ready", httpd.server_address[1], flush=True)
    httpd.serve_forever()
    return 0


# ---------------------------------------------------------------- the scripted run

# The scripted-run command (see the module comment).
# Returns: 128 + SIGTERM once stopped.
def _scripted_run(runs_root: str, run_id: str, switches: str) -> int:
    from harness.record import events
    from harness.record.audit import AuditLog
    from harness.record.heartbeat import Heartbeat
    from tests.support import audit_fixture as af

    run_dir = Path(runs_root) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    beat = Heartbeat(run_dir, run_id, every=1).start()
    log = AuditLog(Path(runs_root), run_id)
    log.record(af.run_start(objective=f"scripted {run_id}"))
    # Shaped like a ledger: one line per granted request id. Nothing but this
    # process may write it.
    with open(run_dir / "requests.jsonl", "a") as fh:
        fh.writelines(json.dumps({"id": f"{run_id}-{i}", "granted": 1}) + "\n" for i in range(3))
    term = threading.Event()
    signals = run_dir.parent / f"{run_id}.signals"

    # Counts the SIGTERM in the signals file and lets the run stop.
    def on_term(*_):
        with open(signals, "a") as fh:
            fh.write("TERM\n")
        term.set()

    signal.signal(signal.SIGTERM, on_term)
    sleeper = [sys.executable, "-c", "import time; time.sleep(900)"]
    kid = subprocess.Popen(sleeper)
    # Left its session: found only by the token it carries.
    subprocess.Popen([sys.executable, "-c", "import os, time; os.setsid(); time.sleep(900)"])
    (run_dir.parent / f"{run_id}.ready").write_text(str(os.getpid()))
    while not term.wait(0.2):
        pass
    # As a run stops: its outcome, then (lifecycle.Metered.end) its run_end.
    log.record(events.RunInterrupted())
    log.record(af.outcome("interrupted"))
    slow = Path(switches) / "slow-stop"
    while slow.exists():
        time.sleep(0.2)
    log.record(af.run_end())
    beat.stop()
    kid.kill()
    return 128 + signal.SIGTERM


# Runs `scripted-run` or `serve` with their arguments.
# Returns: the command's exit code.
def main(argv: list[str]) -> int:
    if argv[:1] == ["scripted-run"]:
        return _scripted_run(*argv[1:4])
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["serve"])
    p.add_argument("--config", required=True)
    p.add_argument("--tickets", required=True)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--grace", type=float, default=20.0)
    p.add_argument("--scan", type=float, default=1.0)
    p.add_argument("--wrapper", default="")
    p.add_argument("--github-git", default="")
    p.add_argument("--github-api", default="")
    p.add_argument("--scripted", action="append", default=[])
    return _serve(p.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
