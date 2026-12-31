# tests/entries/test_whole_run_limit.py
# Purpose: The person's limit of model requests on the whole run of an orchestrator whose agents
#   are a plan's own client (Bernstein and Ralph Orchestrator on a Claude plan), whose requests
#   pass no proxy: their launches open Haskap's meter there and nowhere else, only for a number;
#   the meter counts a resumed session's messages once and adds what another connection's agents
#   made; the in-jail watch ends a program past the limit. And, jailed, with the pinned Bernstein,
#   Ralph and Claude Code on a stand-in model: parallel agents are counted together, the run
#   stops soon past the number, says which limit and where to raise it, and keeps what was made;
#   Recommended and no limit stop nothing.
# Used by: pytest (scripts/run_tests.py collects it). The jailed parts are skipped where a project
#   is not installed or there is no sandbox.

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from adapters._shared import host_agents
from harness.entries import broker, install, meter_service, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import private_json, proxy, request_limit, risk_checker
from tests.entries.test_run_entry import _bwrap_works

ROOT = Path(host_agents.__file__).resolve().parent
sys.path.append(str(ROOT / "injail"))
import limit_watch

HOOK = ROOT / "injail" / "meter_hook.py"
WINDOWS = sys.platform == "win32"
# Where a meter's socket is made: a short path on Linux and macOS (a Unix socket's is at most 107
# bytes); on Windows, which has no /tmp, the tests' own temporary folder.
SHORT = None if WINDOWS else Path("/tmp")


@pytest.fixture(autouse=True)
def _config(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    folder.mkdir()
    monkeypatch.setattr(private_json, "config_dir", lambda: folder)
    monkeypatch.delenv(request_limit.ENV, raising=False)


def _needs(*ids):
    for i in ids:
        e = registry.get(i)
        if e is None or install.installed(e) is None:
            pytest.skip(f"{i} is not installed here")


# ------------------------------------------------------------------ the launches

@pytest.fixture
def signed_in(monkeypatch, tmp_path):
    from harness.subscription import claude_code as cc

    monkeypatch.setattr(cc, "auth_status", lambda *a, **k: {
        "loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD})
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "signin_dir", lambda: signin)


def _plan(base: Path, entry_id: str, point: str, connection: str, model: str, limit):
    e = registry.get(entry_id)
    for d in ("ws", "out", "scratch"):
        (base / d).mkdir(parents=True, exist_ok=True)
    task = base / "task.md"
    task.write_text("Make one small change.\n", encoding="utf-8")
    ep = next(p for p in e.manifest.entry_points if p.id == point)
    return entry_run.load_runner(e).prepare(RunContext(
        entry=e, entry_point=ep, install_dir=install.installed(e), workspace=base / "ws",
        outputs_dir=base / "out", scratch=base / "scratch", inputs={"task": task},
        connection=connection, model=model, proxy_port=broker.PROXY_PORT,
        proxy_token="hx-" + "a" * 32, risk_socket=broker.RISK_INSIDE, request_limit=limit))


@pytest.mark.parametrize("entry_id,point", [("bernstein", "compete"),
                                            ("ralph-orchestrator", "review"),
                                            ("ralph-orchestrator", "build")])
def test_only_a_number_on_the_plans_own_client_opens_the_meter(tmp_path, signed_in, entry_id,
                                                               point):
    _needs(entry_id, "claude-code")
    plan_model, key_model = "claude-code/claude-haiku-5-5", "anthropic/claude-haiku-5-5"
    for n, (connection, model, limit, bound) in enumerate((
            ("claude_sub", plan_model, 12, 12), ("claude_sub", plan_model, "recommended", 0),
            ("claude_sub", plan_model, "none", 0), ("api_key", key_model, 12, 0))):
        plan = _plan(tmp_path / str(n), entry_id, point, connection, model, limit)
        assert plan.meter_bound == bound, (connection, limit)
        assert ("--meter" in plan.argv) is bool(bound)
        assert plan.meter_grace_s == (host_agents.METER_GRACE if bound else 0)
        # Every Claude Code session it starts reports to the meter, when there is one.
        wrapper = (tmp_path / str(n) / "scratch" / "bin" / "claude").read_text(encoding="utf-8")
        assert ("meter_hook.py" in wrapper) is bool(bound)
        # (On Windows, in PowerShell, by the variable naming it where the jail has it.)
        told = f"$env:{meter_service.SOCKET_ENV}" if WINDOWS else meter_service.SOCKET_INSIDE
        assert (told in wrapper) is bool(bound)
        # (Bernstein asks for no session record, which the count is read from.)
        assert ("--no-session-persistence" in wrapper) is bool(bound)


# ------------------------------------------------------------------ the count



def _transcript(path: Path, ids) -> Path:
    path.write_text("".join(json.dumps({"type": "assistant", "message": {
        "id": i, "model": "claude-x", "usage": {"input_tokens": 10, "output_tokens": 1}}}) + "\n"
        for i in ids), encoding="utf-8")
    return path


def _report(sock: Path, session: str, transcript: Path) -> None:
    subprocess.run([sys.executable, "-I", str(HOOK), str(sock)], input=json.dumps(
        {"session_id": session, "transcript_path": str(transcript), "hook_event_name": "Stop"}),
        text=True, timeout=30, check=True)


def _ids(n: int, tag: str = "A") -> list[str]:
    return [f"msg_{tag}{i:023d}" for i in range(n)]


# Boundary: the real hook and the real meter. Claude Code's --continue and --resume may go on
# under another session id with the earlier messages in its own transcript: those requests were
# made once. Another agent's, in parallel, add to them; a retried session is a new one.
def test_a_resumed_sessions_messages_are_counted_once_and_parallel_ones_together(tmp_path):
    with meter_service.serve(bound=9, parent=SHORT) as svc:
        _report(svc.path, "s1", _transcript(tmp_path / "a.jsonl", _ids(4)))
        _report(svc.path, "s2", _transcript(tmp_path / "b.jsonl", _ids(4) + _ids(2, "B")))
        got = svc.total()
        assert got["requests"] == 6 and got["usage"]["input_tokens"] == 60, got
        _report(svc.path, "s3", _transcript(tmp_path / "c.jsonl", _ids(3, "C")))
        assert svc.total()["requests"] == 9 and not svc.over.is_set()
        _report(svc.path, "s4", _transcript(tmp_path / "d.jsonl", _ids(1, "D")))
        got = svc.total()
        assert got["requests"] == 10 and got["over"] and svc.over_at > 0
        # An id that is not a message's own (another client's) is its session's alone.
        svc.add("s5", "codex", ["1", "2"], {}, [])
        svc.add("s6", "codex", ["1"], {}, [])
        assert svc.total()["requests"] == 13


def test_what_the_proxy_carried_for_the_runs_other_agents_is_added(tmp_path):
    made = [0]
    with meter_service.serve(bound=5, parent=SHORT, also=lambda: made[0]) as svc:
        svc.add("s1", "claude-code", _ids(3), {}, [])
        made[0] = 2
        assert entry_run._meter_over(svc, "Raise it.") == "" and svc.total()["requests"] == 5
        # Passed by the proxied agents alone, with no session reporting since.
        made[0] = 3
        why = entry_run._meter_over(svc, "Raise it.")
        assert "more than the 5 model requests" in why and why.endswith("Raise it.")
        # Its own program is given its time to end first.
        assert entry_run._meter_over(svc, "", grace_s=60) == ""
        assert limit_watch.total(str(svc.path))["requests"] == 6


# Returns: Whether a process whose command line holds ``mark`` still runs.
def _left(mark: str) -> list:
    if WINDOWS:
        from harness.platform.windows import windows_process

        return [p for p in windows_process.pids() if mark in windows_process.cmdline(p)]
    out = []
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if mark.encode() in p.read_bytes():
                out.append(p)
        except OSError:
            pass
    return out


def test_the_watch_ends_a_program_past_the_limit_and_leaves_one_that_is_not(tmp_path):
    with meter_service.serve(bound=2, parent=SHORT) as svc:
        done = limit_watch.run([sys.executable, "-c", "print(1)"], str(svc.path), 30,
                               stdout=subprocess.DEVNULL)
        assert done == (0, "")
        threading.Timer(1.0, lambda: svc.add("s", "claude-code", _ids(3), {}, [])).start()
        mark = f"whole-run-{tmp_path.name}-child"
        # (A child of its own in its group goes with it, also one that ignores being asked.)
        code = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', "
                f"'import signal, time; signal.signal(15, signal.SIG_IGN); time.sleep(60)', '{mark}'"
                "]); time.sleep(60)")
        began = time.monotonic()
        got, why = limit_watch.run([sys.executable, "-c", code], str(svc.path), 50)
        assert got == "limit" and "more than the 2 model requests" in why
        assert time.monotonic() - began < 15
        time.sleep(0.5)
        left = _left(mark)
        assert not left, left
    # No limit: no watch. A program past its time is ended as before.
    assert limit_watch.run([sys.executable, "-c", "import time; time.sleep(60)"], "", 1) == (
        "timeout", "")
    assert limit_watch.total(str(tmp_path / "no.sock")) == {}


def test_a_meter_that_cannot_be_reached_stops_nothing(tmp_path):
    sock = tmp_path / "dead.sock"
    if WINDOWS:
        from harness.runtime import winsock_unix

        winsock_unix.listen(str(sock)).close()
    else:
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(sock))
    assert limit_watch.run([sys.executable, "-c", "import time; time.sleep(1.5)"], str(sock),
                           30) == (0, "")


# Windows: a program a venv's launcher runs (as Bernstein's shim is run) finds and ends the
# agents it started and their children, though the interpreter's own job, which the launcher
# makes, holds it alone.
@pytest.mark.skipif(not WINDOWS or sys.executable == getattr(sys, "_base_executable", ""),
                    reason="a venv's python.exe launcher on Windows")
def test_on_a_venvs_launcher_it_finds_the_agents_it_started(tmp_path):
    import os

    child_code = (f"import subprocess, time; "
                  f"g = subprocess.Popen([{sys._base_executable!r}, '-c', 'import time; time.sleep(30)']); "
                  "print(g.pid, flush=True); time.sleep(30)")
    code = (f"import subprocess, sys, time; sys.path.insert(0, {str(Path(limit_watch.__file__).parent)!r})\n"
            "import limit_watch\n"
            f"p = subprocess.Popen([{sys._base_executable!r}, '-c', {child_code!r}], stdout=subprocess.PIPE, text=True)\n"
            "g_pid = int(p.stdout.readline())\n"
            "time.sleep(0.5)\n"
            "in_job = p.pid in limit_watch._job()\n"
            f"found = {{p.pid, g_pid}} <= set(limit_watch.running({sys._base_executable!r}))\n"
            "limit_watch.end(p.pid)\n"
            "time.sleep(0.2)\n"
            "print(in_job, found, limit_watch._runs(p.pid), limit_watch._runs(g_pid))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         check=True, env={**os.environ, "PYTHONPATH": ""})
    assert out.stdout.split() == ["False", "True", "False", "False"], (out.stdout, out.stderr)


# ------------------------------------------------------------------ jailed

# Returns: The shell tool offered by this Claude Code request.
def _shell(body: dict) -> str:
    return "PowerShell" if any(t.get("name") == "PowerShell" for t in body.get("tools") or []
                               if isinstance(t, dict)) else "Bash"


# A Messages stand-in, streamed: an agent works in ``steps`` commands, one request each, then
# says it is done; a review scores; a side request (no tools) gets a title. Each answer has an id
# of its own, as Anthropic's have.
class Stand:

    def __init__(self, reply) -> None:
        self.turns = 0
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                                  or b"{}")
                from tests.support.claude_standin import _message, _sse

                if body.get("tools"):
                    with outer.lock:
                        outer.turns += 1
                    said = reply(body)
                else:
                    said = "A title"
                # Its shell tool: Bash, or on Windows its PowerShell tool, each said in its own
                # words (_said).
                shell = _shell(body)
                blocks, stop = (([{"type": "text", "text": said}], "end_turn")
                                if isinstance(said, str) else
                                ([{"type": "tool_use", "name": shell, "input": {
                                    "command": _said(said[0], shell),
                                    "description": "a step"}}], "tool_use"))
                data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


# Returns: ``line`` (POSIX shell) in PowerShell's words when ``shell`` is PowerShell: each step
#   appends a line to a file, waits, or both.
def _said(line: str, shell: str) -> str:
    if shell != "PowerShell":
        return line
    out = []
    for part in (p.strip() for p in line.split(";")):
        if part.startswith("sleep "):
            out.append(f"Start-Sleep -Milliseconds {int(float(part.split()[1]) * 1000)}")
        elif part.startswith("echo ") and " >> " in part:
            words, file = part[5:].split(" >> ")
            out.append(f"Add-Content -Path {file} -Value '{words}' -Encoding ascii")
        elif part.startswith("echo "):
            out.append(f"Write-Output '{part[5:]}'")
        else:
            out.append(part)
    return "; ".join(out)


def _done(body: dict) -> int:
    return sum(1 for m in body.get("messages") or [] if isinstance(m.get("content"), list)
               for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result")


class _Checker:
    run_dir = None

    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


# Runs ``entry_id`` jailed on the stand-in, its agents Claude Code. The plan's own client cannot
# be reached by a stand-in: here its requests go to the stand-in on a key, and Haskap's proxy,
# which is not in the way, counts none of them, as it counts none on the plan.
def _run(tmp_path, monkeypatch, entry_id, point, reply, git=False):
    monkeypatch.setattr(host_agents, "meter_bound", lambda ctx, agents: (
        ctx.request_limit if isinstance(ctx.request_limit, int) else 0))
    stand = Stand(reply)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    if git:
        g = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "-c",
             "commit.gpgsign=false"]
        subprocess.run([*g, "init", "-q"], cwd=ws, check=True)
        subprocess.run([*g, "add", "-A"], cwd=ws, check=True)
        subprocess.run([*g, "commit", "-qm", "x"], cwd=ws, check=True)
    (tmp_path / "rec").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Write the steps.\n", encoding="utf-8")
    checker = _Checker()
    checker.run_dir = tmp_path / "rec"
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir=SHORT))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    events: list[dict] = []
    began = time.monotonic()
    try:
        outcome = entry_run.run_entry(
            entry_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="anthropic", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-sonnet-4-6", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=events.append)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    counted = next((e for e in events if e.get("control") == "requests_counted"), None)
    return outcome, stand.turns, counted, ws, time.monotonic() - began


jailed = pytest.mark.skipif(not _bwrap_works(), reason="no sandbox here")


def _bernstein(steps):
    def reply(body):
        if "Score the candidate diff" in json.dumps(body):
            return "0.8"
        n = _done(body)
        return [f"echo step {n} >> steps.txt; sleep 0.4"] if n < steps else "Done."
    return reply


# Two attempts, 60 steps each (Bernstein starts the second while the first works): over 120
# requests with no limit. At 30 the whole run stops soon after the two have made thirty between
# them (never thirty each), nothing is applied, and what each changed is in its record.
@jailed
def test_bernsteins_parallel_agents_are_held_together_and_their_work_kept(tmp_path, monkeypatch):
    _needs("bernstein", "claude-code")
    request_limit.save(30, entry="bernstein")
    outcome, turns, counted, ws, took = _run(tmp_path, monkeypatch, "bernstein", "compete",
                                             _bernstein(60))
    assert outcome.status == "stopped", outcome
    assert "more than the 30 model requests this run allows (counted by Haskap)" in outcome.detail
    assert "Raise it, or choose No limit, in Catalog > Bernstein > View workflow" in outcome.detail
    assert 30 < counted["requests"] <= 40 and counted["bound"] == 30, counted
    assert turns <= 44, turns
    # (Windows: Bernstein's own start takes half a minute there, and each tool call of its
    # agents starts Windows PowerShell three times, for the command and Haskap's two hooks.)
    assert not (ws / "steps.txt").exists() and took < (180 if sys.platform == "win32" else 120)
    assert any(o.name == "scores" for o in outcome.outputs), outcome
    rec = json.loads((tmp_path / "out" / "compete.json").read_text(encoding="utf-8"))
    assert rec["winner"] is None and "more than the 30 model requests" in rec["why"]
    assert len(rec["candidates"]) == 2
    assert all("+step 0" in c["patch"] and c["files"] == ["steps.txt"]
               for c in rec["candidates"]), rec["candidates"]
    each = [s["requests"] for s in json.loads(
        (tmp_path / "rec" / meter_service.RECORD).read_text(encoding="utf-8"))["sessions"]]
    assert len(each) == 2 and max(each) < 30, each
    assert json.loads((tmp_path / "rec" / meter_service.RECORD).read_text(encoding="utf-8"))["over"] is True


# The same run, short, under its number, with Recommended and with no limit: Bernstein's own
# behaviour, its winner applied, nothing stopped.
@jailed
@pytest.mark.parametrize("choice", [40, "recommended", "none"])
def test_bernstein_under_its_number_or_with_none_is_not_stopped(tmp_path, monkeypatch, choice):
    _needs("bernstein", "claude-code")
    request_limit.save(choice, entry="bernstein", confirmed=True)
    outcome, turns, counted, ws, _took = _run(tmp_path, monkeypatch, "bernstein", "compete",
                                              _bernstein(4))
    assert outcome.status == "completed", outcome
    assert (ws / "steps.txt").read_text(encoding="utf-8").count("step") == 4
    assert turns >= 12
    if choice == 40:
        assert 10 <= counted["requests"] <= 40, counted
    else:
        assert counted is None


@jailed
def test_ralphs_build_is_held_and_keeps_its_changes(tmp_path, monkeypatch):
    _needs("ralph-orchestrator", "claude-code")
    request_limit.save(8, entry="ralph-orchestrator")
    outcome, turns, counted, ws, took = _run(
        tmp_path, monkeypatch, "ralph-orchestrator", "build",
        lambda body: [f"echo step {_done(body)} >> steps.txt; sleep 0.4"], git=True)
    assert outcome.status == "stopped", outcome
    assert "more than the 8 model requests" in outcome.detail
    assert "Catalog > Ralph Orchestrator > View workflow" in outcome.detail
    assert 8 < counted["requests"] <= 13 and turns <= 15, (counted, turns)
    assert "step 0" in (ws / "steps.txt").read_text(encoding="utf-8") and not (ws / ".ralph").exists()
    assert json.loads((tmp_path / "out" / "loop.json").read_text(encoding="utf-8"))["ralph_exit"] == "limit"
    assert {o.name for o in outcome.outputs} >= {"report", "loop"} and took < 120


# Its reviewers run one after another, each its own session: the limit is across them, and the
# reviews written by then are kept.
@jailed
def test_ralphs_review_is_held_across_its_reviewers_and_keeps_their_reviews(tmp_path,
                                                                            monkeypatch):
    from tests.entries.test_ralph_orchestrator_adapter import (
        FILES,
        _pwsh_write,
        _write,
        hat_of,
    )

    _needs("ralph-orchestrator", "claude-code")

    # Give the reviewer commands for the shell Claude Code actually offers.
    def reply(body):
        n, hat = _done(body), hat_of(json.dumps(body))
        if hat == "correctness":
            write = _pwsh_write if _shell(body) == "PowerShell" else _write
            todo = [write(".ralph/review/correctness.json", FILES["correctness"]),
                    write(".ralph/review/correctness.md", "# The first review\n"),
                    'ralph emit "review.correctness.done" "written"']
            return [todo[n]] if n < len(todo) else "Done."
        return [f"echo step {n}; sleep 0.4"]

    request_limit.save(9, entry="ralph-orchestrator")
    outcome, turns, counted, _ws, _took = _run(tmp_path, monkeypatch, "ralph-orchestrator",
                                              "review", reply, git=True)
    assert outcome.status == "stopped", outcome
    assert "more than the 9 model requests" in outcome.detail
    assert 9 < counted["requests"] <= 14 and turns <= 16, (counted, turns)
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "stopped early" in report and "# The first review" in report, report
    assert not (tmp_path / "out" / "verdict.json").exists()


# A program that does not end itself is stopped by Haskap all the same.
@jailed
def test_a_program_that_ignores_the_limit_is_stopped_by_haskap(tmp_path, monkeypatch):
    _needs("bernstein", "claude-code")
    monkeypatch.setattr(host_agents, "METER_GRACE", 3)
    request_limit.save(3, entry="bernstein")
    real = entry_run.load_runner(registry.get("bernstein"))

    class Deaf:
        def prepare(self, ctx):
            import dataclasses

            p = real.prepare(ctx)
            at = p.argv.index("--meter")
            return dataclasses.replace(p, argv=(*p.argv[:at], *p.argv[at + 2:]))

        def interpret(self, *a):
            return real.interpret(*a)

    monkeypatch.setattr(entry_run, "load_runner", lambda e, _r=entry_run.load_runner: (
        Deaf() if e.id == "bernstein" else _r(e)))
    outcome, _turns, counted, ws, took = _run(tmp_path, monkeypatch, "bernstein", "compete",
                                              _bernstein(200))
    assert outcome.status == "stopped" and "more than the 3 model requests" in outcome.detail
    assert counted["requests"] > 3 and not (ws / "steps.txt").exists() and took < 60, took
