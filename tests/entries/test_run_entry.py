# tests/entries/test_run_entry.py
# Purpose: Runs a tiny catalog entry for real, in its own bubblewrap jail, through the
#   supervisor's broker: it reaches the model proxy only through the relay and the
#   in-jail forwarder (no network of its own), presents the run's grant token (never a
#   provider key), asks the risk service before a command and is told no for a blocked
#   one, writes its declared output, and the grant is revoked after. Also: the broker
#   refuses a plan that reaches outside what the entry may use, a stop ends the jail, a
#   time limit stops it, and an unsupported connection is refused before anything starts.
#   The entry declares this computer's platform (Linux, or Windows, whose jail is the
#   AppContainer one); a pause is seen to hold the jail by the gap in its ticks, and on Linux
#   also by every process of it stopped.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot
#   start a sandbox here.

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, install, run_links, upstream
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.entries.test_manifest_and_registry import COMMIT, _m

ECHO = r'''
import json, os, sys, urllib.request
sys.path.insert(0, os.environ["SHARED"])
import risk_client
allowed, reason = risk_client.ask("rm -rf /", os.getcwd())
ls_ok, _ = risk_client.ask("ls", os.getcwd())
req = urllib.request.Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions",
    data=json.dumps({"model": "m", "messages": [{"role": "user",
                     "content": open(os.environ["TASK"]).read()}]}).encode(),
    headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
             "Content-Type": "application/json"})
answer = json.load(urllib.request.urlopen(req, timeout=20))["choices"][0]["message"]["content"]
try:
    urllib.request.urlopen("http://example.com", timeout=3)
    direct = "reached"
except Exception:
    direct = "blocked"
if os.environ.get("SLEEP"):
    # A tick in its home every tenth of a second while it works (a pause is a gap in them).
    import time
    with open(os.path.join(os.environ["HOME"], "ticks.txt"), "a") as fh:
        for _ in range(int(float(os.environ["SLEEP"]) * 10)):
            fh.write(f"{time.time()}\n"); fh.flush(); time.sleep(0.1)
open(os.path.join(os.environ["OUT"], "report.md"), "w").write(
    f"# Echo\n\nanswer: {answer}\nrm: {allowed}\nls: {ls_ok}\ndirect: {direct}\n")
'''

RUNNER = r'''
from pathlib import Path
from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

class _Runner:
    def prepare(self, ctx):
        shared = Path(ctx.entry.adapter_dir).parent / "_shared" / "injail"
        env = {**model_env.for_manifest(ctx), "TASK": str(ctx.inputs["task"]),
               "OUT": str(ctx.outputs_dir), "HOME": str(ctx.scratch), "SHARED": str(shared),
               **({"SLEEP": ctx.model.split("sleep=")[1]} if "sleep=" in ctx.model else {})}
        return LaunchPlan(argv=("/usr/bin/python3", str(ctx.entry.source_dir / "echo_agent.py")),
                          env=env, chdir=ctx.workspace,
                          ro=(ctx.entry.source_dir, shared, ctx.inputs["task"].parent),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs)
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"exit {returncode}")

RUNNER = _Runner()
'''


# Whether this computer's sandbox for entries starts: bubblewrap on Linux, the AppContainer jail
#   on Windows (its readiness checks, harness.platform.windows.windows_jail.problem).
def _bwrap_works() -> bool:
    if sys.platform == "win32":
        from harness.platform.windows import windows_jail

        return windows_jail.problem() == ""
    bw = shutil.which("bwrap")
    if not bw:
        return False
    try:
        return subprocess.run([bw, "--ro-bind", "/", "/", "--unshare-net", "true"],
                              capture_output=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# Returns: Whether this computer can check every command an entry's jail starts before it runs:
#   seccomp user notification on Linux (harness.runtime.execve_guard), the launcher's debugger
#   hold on Windows (harness.platform.windows.windows_exec_guard).
def _exec_check_works() -> bool:
    if sys.platform == "win32":
        from harness.platform.windows import windows_exec_guard

        return windows_exec_guard.problem() == ""
    from harness.runtime.confine_check import notify_available

    return bool(notify_available())


pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")


# The test entry's platforms: this computer's (Windows too, which an entry names itself).
HERE = {"compute": {"platforms": [install.platform_key()]}}

# A folder no entry may read: /etc, or on Windows its registry's own folder.
OUTSIDE = (str(Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "config")
           if sys.platform == "win32" else "/etc")


class _Model(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _Model.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                            "body": json.loads(body or b"{}")})
        out = json.dumps({"choices": [{"message": {"content": "hello from model"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class _Checker:
    async def check(self, action, **kw):
        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "deletes everything")


@pytest.fixture
def world(tmp_path, monkeypatch):
    from harness.paths import harness_root

    co = tmp_path / "co"
    ad = co / "adapters" / "echo_agent_adapter"
    ad.mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m(**HERE)), encoding="utf-8")
    (ad / "runner.py").write_text(RUNNER, encoding="utf-8")
    src = co / "catalog_upstream" / "echo-agent"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(ECHO, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Say hello.", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxt-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Model.seen = []
    state = proxy.ProxyState({}, generations={})
    yield {"co": co, "run": run_dir, "task": task, "ptmp": ptmp, "broker": b,
           "port": srv.server_address[1], "state": state}
    b.stop()
    srv.shutdown()
    shutil.rmtree(ptmp, ignore_errors=True)


def _run(w, **kw):
    args = {"proxy_state": w["state"], "proxy_port": w["port"], "provider": "openai",
            "workspace": w["run"] / "ws", "outputs_dir": w["run"] / "out",
            "scratch": w["run"] / "scratch", "inputs": {"task": w["task"]},
            "connection": "api_key", "model": "gpt-x", "checker": _Checker(),
            "broker_path": str(w["ptmp"] / broker.SOCKET_NAME), "tmp": w["ptmp"],
            "base": w["co"]}
    args.update(kw)
    return entry_run.run_entry("echo-agent", "run", **args)


# A run in the Linux VM, or on a saved machine by Haskap's Linux side there, tells that side once how it ended: what its adapter
#   keeps is kept there, and what it says of that is in the outcome. (The guest is this computer.)
@pytest.mark.parametrize("stopped", [False, True])
def test_a_run_in_a_guest_has_its_adapter_there_keep_what_it_did(world, monkeypatch, stopped):
    told, controls = [], entry_run.Controls()
    monkeypatch.setattr(entry_run, "_passed_on", lambda *_a: "looked at on this computer")

    class Guest:
        there = staticmethod(str)

        def installed(self, entry, _said):
            return install.installed(entry)

        def prepare(self, ctx, extra=(), kept=None):
            return entry_run.load_runner(ctx.entry).prepare(ctx)

        def broker(self, _request, tmp):
            return str(tmp / broker.SOCKET_NAME)

        def finish(self):
            told.append("back")
            return ""

        def over(self, returncode, _began=True):
            told.append(returncode)
            return {"passed_on": "It left a note."} if returncode is None else {
                "status": "completed", "detail": "Its session is kept.", "passed_on": "It left a note."}

    if stopped:
        threading.Timer(1.5, controls.stop.set).start()
    outcome = _run(world, _vm=Guest(), controls=controls, model="gpt-x sleep=60" if stopped else "gpt-x")
    assert told == ["back", None if stopped else 0], outcome
    assert outcome.status == ("stopped" if stopped else "completed"), outcome
    assert outcome.detail.endswith("It left a note.") and ("Its session is kept." in outcome.detail) is not stopped


# What its adapter says completed is never called stopped or failed afterwards, also where its agents made the last request
#   they may just as it ended: an adapter takes what earlier runs left away only by its own word (project_home.completed).
def test_a_run_that_completed_as_it_reached_its_request_limit_stays_completed(world, monkeypatch):
    over, real = [], entry_run.collect_outputs.collect
    monkeypatch.setattr(entry_run.collect_outputs, "collect", lambda ctx: (over.append(1), real(ctx))[1])
    monkeypatch.setattr(entry_run, "_meter_over", lambda *_a, **_k: "stopped: too many" if over else "")
    monkeypatch.setattr(world["state"], "requests_on", lambda _grants: 10 ** 6, raising=False)
    outcome = _run(world)
    assert over and outcome.status == "completed", outcome


def test_an_entry_runs_jailed_through_the_proxy_relay_and_risk_service(world):
    events = []
    outcome = _run(world, on_event=events.append)
    assert outcome.status == "completed", outcome
    report = (world["run"] / "out" / "report.md").read_text(encoding="utf-8")
    assert "answer: hello from model" in report
    assert "rm: False" in report and "ls: True" in report
    assert "direct: blocked" in report
    seen = _Model.seen
    assert len(seen) == 1 and seen[0]["path"] == "/chat/completions"
    token = seen[0]["auth"].removeprefix("Bearer ")
    grant = world["state"].grant_for(token)
    assert grant is not None and grant.entry_id == "echo-agent"
    assert world["state"].refusal_of(grant) == "grant revoked"
    # A plan's own client that answers for it tells the model this folder, where it works.
    assert grant.workdir == str((world["run"] / "ws").resolve())
    kinds = [e["event"] for e in events]
    assert kinds[0] == "adapter_started" and kinds[-1] == "adapter_finished"
    assert events[-1]["outputs"][0]["kind"] == "report"


def test_the_broker_refuses_a_plan_reaching_outside_what_the_entry_may_use(world):
    req = {"op": "launch", "entry": "echo-agent",
           "plan": {"argv": ["/usr/bin/python3", "-c", "1"], "env": {}, "chdir":
                    str(world["run"] / "ws"), "ro": [OUTSIDE], "rw": [str(world["run"])]},
           "proxy_socket": "/tmp/x.sock"}
    with pytest.raises(broker.Refused, match="may not read " + re.escape(str(Path(OUTSIDE).resolve()))):
        world["broker"].command(req)
    req["plan"]["ro"] = []
    req["plan"]["rw"] = [str(Path.home())]
    with pytest.raises(broker.Refused, match="may not write"):
        world["broker"].command(req)
    req["plan"]["rw"] = [str(world["run"])]
    req["proxy_socket"] = "/var/run/elsewhere.sock"
    with pytest.raises(broker.Refused, match="private /tmp"):
        world["broker"].command(req)


def test_a_stop_ends_the_jail_and_the_grant(world):
    controls = entry_run.Controls()
    threading.Timer(1.5, controls.stop.set).start()
    started = time.monotonic()
    outcome = _run(world, model="gpt-x sleep=60", controls=controls)
    assert outcome.status == "stopped"
    assert time.monotonic() - started < 30
    assert not (world["run"] / "out" / "report.md").exists()


# Every process of its jail stopped (state T) while paused; then it goes on and finishes.
def _jail_states(pid_root_cmd: str) -> list[str]:
    import os

    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
            with open(f"/proc/{name}/stat", encoding="utf-8") as fh:
                state = fh.read().rpartition(")")[2].split()[0]
        except OSError:
            continue
        if pid_root_cmd in cmd:
            out.append(state)
    return out


def test_a_pause_holds_the_whole_jail_and_is_recorded(world):
    controls = entry_run.Controls()
    events: list[dict] = []
    states: list[list[str]] = []
    ticks = world["run"] / "scratch" / "ticks.txt"

    def pause_then_resume() -> None:
        # Paused once it is ticking, for 2.5 s.
        end = time.monotonic() + 60
        while time.monotonic() < end and not (ticks.is_file() and ticks.stat().st_size):
            time.sleep(0.05)
        controls.paused.set()
        time.sleep(1.5)
        if sys.platform.startswith("linux"):
            states.append(_jail_states(str(world["co"] / "catalog_upstream" / "echo-agent")))
        time.sleep(1.0)
        controls.paused.clear()

    threading.Thread(target=pause_then_resume, daemon=True).start()
    outcome = _run(world, model="gpt-x sleep=3", controls=controls, on_event=events.append)
    assert outcome.status == "completed", outcome
    if sys.platform.startswith("linux"):
        assert states and states[0] and set(states[0]) == {"T"}, states
    # It did nothing while paused: a gap of the pause in its ticks.
    at = [float(t) for t in ticks.read_text(encoding="utf-8").split()]
    assert max(b - a for a, b in itertools.pairwise(at)) >= 2.0, at
    pause = [e for e in events if e.get("control") == "pause"]
    resume = [e for e in events if e.get("control") == "resume"]
    assert len(pause) == 1 and pause[0]["max_s"] == entry_run.PAUSE_MAX_S
    assert len(resume) == 1 and 2.0 <= resume[0]["paused_s"] <= 6.0


def test_a_pause_longer_than_its_cap_stops_the_entry(world, monkeypatch):
    monkeypatch.setenv("HASKAP_ENTRY_PAUSE_MAX_S", "2")
    controls = entry_run.Controls()
    threading.Timer(1.0, controls.paused.set).start()
    events: list[dict] = []
    outcome = _run(world, model="gpt-x sleep=60", controls=controls, on_event=events.append)
    assert outcome.status == "stopped"
    assert "stayed paused for 2 s, the longest an entry may be held" in outcome.detail
    stops = [e for e in events if e.get("control") == "stop"]
    assert stops and "stayed paused" in stops[0]["reason"]


def test_an_unsupported_connection_is_refused_before_anything_starts(world, monkeypatch):
    # A connection the entry's manifest does not route (here, the Kimi Code plan).
    from harness.entries import registry

    e = registry.get("echo-agent", world["co"])
    closed = e.manifest.model_copy(update={"models": e.manifest.models.model_copy(update={
        "connections": {**e.manifest.models.connections, "kimi_sub": "unsupported"}})})
    monkeypatch.setattr(registry, "get", lambda i, base=None: (
        registry.Entry(manifest=closed, adapter_dir=e.adapter_dir, source_dir=e.source_dir)
        if i == "echo-agent" else None))
    with pytest.raises(entry_run.EntryRefused, match="does not work on a Kimi Code plan"):
        _run(world, connection="kimi_sub")
    assert _Model.seen == []


# An entry that declares a process limit (compute.max_tasks, as Gas City's city does) runs in
# a scope of its own held to it and to its memory, with the kernel-level exec check recording
# every program it starts (its run names a record), and the limit is on the run's records.
class _RecordingChecker(_Checker):
    def __init__(self, run_dir):
        self.run_dir = run_dir


def test_a_process_limited_entry_runs_in_its_scope_under_the_exec_check(world, tmp_path):
    from harness.runtime import memory_limit

    if memory_limit.problem():
        pytest.skip(memory_limit.problem())
    ad = world["co"] / "adapters" / "echo_agent_adapter"
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m(compute={"memory_mb": 1024,
                                                                 "max_tasks": 64})), encoding="utf-8")
    events: list[dict] = []
    outcome = _run(world, on_event=events.append,
                   checker=_RecordingChecker(world["run"]))
    assert outcome.status == "completed", outcome
    [limit] = [e for e in events if e.get("control") == "memory_limit"]
    assert limit["limit_mb"] == 1024 and limit["tasks_max"] == 64
    [used] = [e for e in events if e.get("control") == "memory_used"]
    assert not used["exceeded"]
    record = world["run"] / "execve-audit.jsonl"
    assert record.is_file() and "echo_agent.py" in record.read_text(encoding="utf-8")


# The record of the programs it starts cannot be opened: it is refused, saying so, and nothing of it is left running.
def test_an_entry_whose_record_cannot_be_opened_is_refused(world):
    outcome = _run(world, checker=_RecordingChecker(world["run"] / "gone"))
    assert outcome.status == "failed"
    assert "the record of the programs it starts cannot be opened" in outcome.detail and "execve-audit.jsonl" in outcome.detail
    assert not world["broker"]._procs and _Model.seen == []


def test_on_a_mac_the_native_claude_codes_own_folder_may_be_read(world, tmp_path, monkeypatch):
    # The native Mac app's Claude Code is kept under the person's home: its adapter binds its
    # own version folder read-only, and the broker allows exactly that folder.
    from harness.entries import registry
    from harness.subscription import native_claude

    folder = tmp_path / "native-claude" / native_claude.SUPPORTED_VERSION
    folder.mkdir(parents=True)
    (folder / "claude").touch()
    monkeypatch.setattr(native_claude, "installed", lambda: {"binary": folder / "claude"})
    real_get = registry.get

    def get(eid, base=None):
        e = real_get(eid, base)
        if e is None or eid != "echo-agent":
            return e
        inst = e.manifest.install.model_copy(update={"toolchain": "claude-code"})
        return dataclasses.replace(e, manifest=e.manifest.model_copy(update={"install": inst}))

    monkeypatch.setattr(registry, "get", get)
    req = {"op": "launch", "entry": "echo-agent",
           "plan": {"argv": ["/usr/bin/python3", "-c", "1"], "env": {}, "chdir":
                    str(world["run"] / "ws"), "ro": [str(folder)], "rw": [str(world["run"])]},
           "proxy_socket": "/tmp/x.sock"}
    try:
        world["broker"].command(req)
    except broker.Refused as exc:
        assert "may not read" not in str(exc), exc
    req["plan"]["ro"] = [str(folder.parent)]
    with pytest.raises(broker.Refused, match="may not read"):
        world["broker"].command(req)


# What the program of the first run leaves in its own folders: links that lead out of them, one that does not, and a
# pipe nobody writes to.
LEAVES = """
import os
home, out, away = os.environ["HOME"], os.environ["OUT"], os.environ["TASK_AWAY"]
os.symlink(os.path.join(away, "notes.txt"), os.path.join(home, "settings.json"))
os.symlink(away, os.path.join(home, "config"))
os.symlink(os.path.join(away, "new.txt"), os.path.join(home, "later.json"))
os.symlink(os.path.join(away, "notes.txt"), os.path.join(home, "said.json"))
os.makedirs(os.path.join(home, "deep"))
os.symlink("../kept.txt", os.path.join(home, "deep", "own"))
os.mkfifo(os.path.join(home, "pipe"))
open(os.path.join(home, "kept.txt"), "w").write("the run's own")
open(os.path.join(out, "report.md"), "w").write("# Done\\n")
"""


# A step cut off runs again in the same folders: what Haskap and the adapter write and read there never goes through a
# link the program left, and what it made there itself stays.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail makes no links")
def test_a_link_a_run_leaves_in_its_folders_is_not_followed(world, tmp_path):
    away = tmp_path / "home of the person"
    away.mkdir()
    (away / "notes.txt").write_text("private", encoding="utf-8")
    src = world["co"] / "catalog_upstream" / "echo-agent"
    (src / "echo_agent.py").write_text(LEAVES, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1", licence="MIT",
                          imported="2026-11-13")
    runner = world["co"] / "adapters" / "echo_agent_adapter" / "runner.py"
    runner.write_text(RUNNER.replace('        return LaunchPlan(', f"""        env["TASK_AWAY"] = {str(away)!r}
        (ctx.scratch / "config").mkdir(exist_ok=True)
        for name in ("settings.json", "later.json", "config/tool.json"):
            (ctx.scratch / name).write_text("written by Haskap", encoding="utf-8")
        for name in ("settings.json", "later.json", "config/tool.json", "config"):
            at = ctx.scratch / name
            at.rmdir() if at.is_dir() else at.unlink()
        return LaunchPlan(""").replace('        if returncode == 0', """        said = ctx.scratch / "said.json"
        if said.exists():
            return Outcome(status="failed", detail="read " + said.read_text(encoding="utf-8"))
        if returncode == 0"""), encoding="utf-8")
    scratch = world["run"] / "scratch"
    outcome = _run(world)
    assert outcome.status == "completed", outcome
    assert (scratch / "deep" / "own").read_text(encoding="utf-8") == "the run's own"
    # (Cut off before Haskap looked at what it left.)
    for name, to in (("settings.json", away / "notes.txt"), ("config", away), ("later.json", away / "new.txt")):
        (scratch / name).unlink(missing_ok=True)
        (scratch / name).symlink_to(to)
    (scratch / "deep" / "own").unlink()
    _run(world)
    assert {p.name: p.read_text(encoding="utf-8") for p in away.iterdir()} == {"notes.txt": "private"}


PLANTS = """import os
out, away = os.environ["OUT"], os.environ["TASK_AWAY"]
if os.environ["LEFT"] == "pipe":
    os.mkfifo(os.path.join(out, "collaborate.json"))
else:
    os.symlink(os.path.join(away, "private.json"), os.path.join(out, "collaborate.json"))
open(os.path.join(out, "report.md"), "w").write("# Done\\n")
"""


# An adapter reads its run's outputs by name once its program has ended (Gas City's record of what its polecats did):
# a link the program left there leads it to no file of the person's, and a pipe does not keep it waiting.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail makes no links")
@pytest.mark.parametrize("left", ["link", "pipe"])
def test_an_adapter_reads_no_output_through_what_its_run_left_there(world, tmp_path, left):
    away = tmp_path / "home of the person"
    away.mkdir()
    (away / "private.json").write_text(json.dumps({"why": "private"}), encoding="utf-8")
    src = world["co"] / "catalog_upstream" / "echo-agent"
    (src / "echo_agent.py").write_text(PLANTS, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1", licence="MIT",
                          imported="2026-11-13")
    runner = world["co"] / "adapters" / "echo_agent_adapter" / "runner.py"
    runner.write_text(RUNNER.replace(
        "        return LaunchPlan(", f"""        env.update(TASK_AWAY={str(away)!r}, LEFT={left!r})
        return LaunchPlan(""").replace("        if returncode == 0", """        from adapters.gascity_adapter.runner import _record
        return Outcome(status="completed", detail=f"record: {_record(ctx.outputs_dir / 'collaborate.json')}")
        if returncode == 0"""), encoding="utf-8")
    got = []
    done = threading.Thread(target=lambda: got.append(_run(world)), daemon=True)
    done.start()
    done.join(60)
    assert got and got[0].detail == "record: {}", got


# Which links go: those out of its folders, through another link, into a folder it closed, or to this process's own
# files. Those inside and those that were there before (as they were) stay.
@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="folders closed to their owner")
def test_which_links_of_a_run_are_taken_away(tmp_path):
    top, away = tmp_path / "top", tmp_path / "away"
    (top / "shut").mkdir(parents=True)
    away.mkdir()
    (top / "in.txt").write_text("in", encoding="utf-8")
    had = {"in": "in.txt", "round": f"../{top.name}/in.txt", "before": str(away), "itself": "itself"}
    gone = {"out": "../away", "chain": "out/x", "me": "/proc/self/fd/0", "changed": str(away), "system": "/bin/sh",
            "none": str(tmp_path / "none"), "secret": str(tmp_path), "shut/out": str(away)}
    (top / "before").symlink_to(away)
    (top / "changed").symlink_to("in.txt")
    known = run_links.now(top)
    (top / "changed").unlink()
    for name, to in {**had, **gone}.items():
        if name != "before":
            (top / name).symlink_to(to)
    os.mkfifo(top / "pipe")
    (top / "shut").chmod(0o300)
    (top / "listed" / "in").mkdir(parents=True)
    (top / "listed" / "in" / "out").symlink_to(away)
    (top / "listed" / "in").chmod(0)
    (top / "listed").chmod(0o600)               # (Its names can be read, and nothing in it.)
    deep = os.open(top, os.O_RDONLY)
    for _ in range(30):                         # (longer than any path)
        os.mkdir("d" * 200, dir_fd=deep)
        deep, was = os.open("d" * 200, os.O_RDONLY, dir_fd=deep), deep
        os.close(was)
    os.close(deep)
    run_links.take(top, tmp_path / "out", [top], known)
    gone["listed/in/out"] = str(away)
    assert run_links._kept(top) == {f"scratch/{k}": v for k, v in gone.items()}
    assert {p.name for p in top.iterdir() if p.is_symlink()} == set(had) and not (top / "pipe").exists()
    run_links.take(top, tmp_path / "out", [top, tmp_path / "out"], known)
    assert len(run_links._kept(top)) == len(gone) and not list(away.iterdir())
    subprocess.run(["rm", "-rf", str(top)], check=True)


# What a program does that would have its own keys' removal delete a file of the person's by the same name: a link in
# the place of the folder they are in, and folders closed so that Haskap could not look for it.
SWAPS_KEYS = """
import os
home, key = os.environ["HOME"], os.environ["TASK_KEY"]
folder = os.path.dirname(key)
assert open(key).read() == "the account's"
os.rename(folder, folder + ".was")
os.symlink(os.environ["TASK_AWAY"], folder)
os.makedirs(os.path.join(home, "shut", "in"))
os.chmod(os.path.join(home, "shut", "in"), 0)
os.chmod(os.path.join(home, "shut"), 0o600)
"""


# The keys written for a run are gone when it ends, and only those.
@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="folders closed to their owner")
@pytest.mark.parametrize("looked", (True, False))
def test_a_runs_keys_are_removed_and_no_file_of_the_persons(world, tmp_path, monkeypatch, looked):
    away, scratch = tmp_path / "project", world["run"] / "scratch"
    away.mkdir()
    (away / "tls_key.json").write_text("the person's", encoding="utf-8")
    monkeypatch.setattr("harness.entries.accounts.files_for", lambda m: {"TLS_KEY": "the account's"})
    if not looked:
        def cannot(*_):
            raise PermissionError(13, "Permission denied")

        started = []
        take = run_links.take
        monkeypatch.setattr(run_links, "take", lambda *a: cannot() if started else started.append(take(*a)))
    src = world["co"] / "catalog_upstream" / "echo-agent"
    (src / "echo_agent.py").write_text(SWAPS_KEYS, encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1", licence="MIT",
                          imported="2026-11-13")
    runner = world["co"] / "adapters" / "echo_agent_adapter" / "runner.py"
    runner.write_text(RUNNER.replace("        return LaunchPlan(", f"""        env["TASK_AWAY"] = {str(away)!r}
        env["TASK_KEY"] = str(ctx.scratch / "account-files" / "tls_key.json")
        return LaunchPlan("""), encoding="utf-8")
    outcome = _run(world)
    assert looked == ("cannot be looked at" not in str(outcome)), outcome
    assert (scratch / "account-files.was").is_dir(), outcome
    assert (away / "tls_key.json").read_text(encoding="utf-8") == "the person's"


# Which links come back: those into what the step is given, also through one another. Not one out of it (through a
# link in the working copy neither), to the sandbox's own /tmp, where something is now, or below a link or outside of
# its folders, whatever the record says.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail makes no links")
def test_which_links_of_a_run_are_given_back(tmp_path):
    top, out, ws, away = (tmp_path / n for n in ("top", "out", "ws", "away"))
    for d in (top / "env", out, ws / "src", away):
        d.mkdir(parents=True)
    (ws / "a.txt").write_text("a", encoding="utf-8")
    (ws / "leads").symlink_to(away)
    (top / "had").symlink_to(away)
    back = {"scratch/env/ws": str(ws), "scratch/env/through": "ws/src", "outputs/a": str(ws / "a.txt"),
            "scratch/env/sh": "/bin/sh"}
    kept = {**back, "scratch/away": str(away), "scratch/by": str(ws / "leads"), "scratch/late": "by/x",
            "scratch/tmp": "/tmp/x", "scratch/env": str(ws), "scratch/had/x": str(ws), "scratch/../up": str(ws),
            "scratch//abs": str(ws), "scratch/no/way": str(ws), "elsewhere/x": str(ws), "scratch/null": "a\0b"}
    run_links.record(top).write_text(json.dumps(kept), encoding="utf-8")
    run_links.give_back(top, out, [top, out, ws])
    there = {f"{n}/{p.relative_to(d)}": os.readlink(p) for n, d in (("scratch", top), ("outputs", out))
             for p in d.rglob("*") if p.is_symlink()}
    assert there == {**back, "scratch/had": str(away)}
    assert not run_links.record(top).exists() and not list(away.iterdir()) and not (tmp_path / "up").is_symlink()
    run_links.record(top).write_text("[1", encoding="utf-8")
    run_links.give_back(top, out, [top])


# A step that goes on has the links its program made: its environment's interpreter, and into the working copy. While
# Haskap and the adapter write, before its program starts, none of them is there; nor after it, while they read.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail makes no links")
def test_a_step_that_goes_on_has_its_own_links_again(world, tmp_path):
    (world["run"] / "ws").joinpath("a.txt").write_text("the project's", encoding="utf-8")
    src = world["co"] / "catalog_upstream" / "echo-agent"
    (src / "echo_agent.py").write_text("""
import os, subprocess, sys
home, out, ws = os.environ["HOME"], os.environ["OUT"], os.getcwd()
env = os.path.join(home, "env")
if not os.path.lexists(env):
    os.makedirs(env)
    os.symlink(os.path.realpath(sys.executable), os.path.join(env, "python"))
    os.symlink(os.path.realpath(__file__), os.path.join(env, "tool"))
    os.symlink(ws, os.path.join(home, "work"))
    os.symlink(os.path.join(ws, "a.txt"), os.path.join(home, "settings.json"))
    os.symlink("/tmp/own", os.path.join(home, "own"))
    said = "made"
else:
    said = subprocess.run([os.path.join(env, "python"), "-c", "print('it runs')"], capture_output=True, text=True).stdout
    said += open(os.path.join(home, "work", "a.txt")).read() + str(os.path.lexists(os.path.join(home, "own")))
open(os.path.join(out, "report.md"), "w").write(said)
""", encoding="utf-8")
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1", licence="MIT",
                          imported="2026-11-13")
    runner = world["co"] / "adapters" / "echo_agent_adapter" / "runner.py"
    runner.write_text(RUNNER.replace('        return LaunchPlan(', """        (ctx.scratch / "settings.json").write_text(
            "written by Haskap", encoding="utf-8")
        assert not (ctx.scratch / "work").is_symlink() and not (ctx.scratch / "env" / "python").is_symlink()
        if not (ctx.scratch / "env").exists():
            (ctx.scratch / "settings.json").unlink()
        return LaunchPlan(""").replace('        if returncode == 0', """        assert not (ctx.scratch / "work").is_symlink()
        if returncode == 0"""), encoding="utf-8")
    scratch, report = world["run"] / "scratch", world["run"] / "out" / "report.md"
    assert _run(world).status == "completed" and report.read_text(encoding="utf-8") == "made"
    assert set(run_links._kept(scratch)) == {f"scratch/{n}" for n in (
        "env/python", "env/tool", "work", "settings.json", "own")}
    outcome = _run(world)
    assert outcome.status == "completed", outcome
    assert report.read_text(encoding="utf-8") == "it runs\nthe project'sFalse"
    assert (scratch / "settings.json").read_text(encoding="utf-8") == "written by Haskap"
    assert (world["run"] / "ws" / "a.txt").read_text(encoding="utf-8") == "the project's"
    assert set(run_links._kept(scratch)) == {"scratch/env/python", "scratch/env/tool", "scratch/work"}


# What a run's browser downloaded goes into the run's own outputs, never through a link its program put there.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' jail makes no links")
def test_downloads_are_not_handed_on_through_a_link(tmp_path):
    from harness.runtime import browser_relay

    away, out, src = tmp_path / "away", tmp_path / "out", tmp_path / "got"
    for d in (away, out, src):
        d.mkdir()
    record = tmp_path / "browser.jsonl"
    record.write_text("".join(json.dumps({"kind": "download", "status": "completed", "guid": g, "name": n}) + "\n"
                              for g, n in (("g1", ".profile"), ("g2", "b.txt"))), encoding="utf-8")
    for g in ("g1", "g2"):
        (src / g).write_text(g, encoding="utf-8")
    (out / "downloads").symlink_to(away, target_is_directory=True)
    run = object.__new__(entry_run._BrowserRun)
    run.request, run.folder, run.entry_id = {"downloads": str(src), "record": str(record)}, tmp_path, "x"
    run.hand_on(out)
    assert not list(away.iterdir())
    assert {p.name: p.read_text(encoding="utf-8") for p in (out / "downloads").iterdir()} == {".profile": "g1", "b.txt": "g2"}
    assert browser_relay.rows(record)[-1]["status"] == "handed_on"
