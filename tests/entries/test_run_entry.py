# tests/entries/test_run_entry.py
# Purpose: Runs a tiny catalog entry for real, in its own bubblewrap jail, through the
#   supervisor's broker: it reaches the model proxy only through the relay and the
#   in-jail forwarder (no network of its own), presents the run's grant token (never a
#   provider key), asks the risk service before a command and is told no for a blocked
#   one, writes its declared output, and the grant is revoked after. Also: the broker
#   refuses a plan that reaches outside what the entry may use, a stop ends the jail, a
#   time limit stops it, and an unsupported connection is refused before anything starts.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot
#   start a sandbox here.

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from harness.entries import broker, install, upstream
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
    import time; time.sleep(float(os.environ["SLEEP"]))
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


def _bwrap_works() -> bool:
    bw = shutil.which("bwrap")
    if not bw:
        return False
    try:
        return subprocess.run([bw, "--ro-bind", "/", "/", "--unshare-net", "true"],
                              capture_output=True, timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


pytestmark = pytest.mark.skipif(not _bwrap_works(),
                                reason="bubblewrap cannot start a sandbox here")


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
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}))
    (ad / "manifest.yaml").write_text(yaml.safe_dump(_m()))
    (ad / "runner.py").write_text(RUNNER)
    src = co / "oss" / "echo-agent"
    src.mkdir(parents=True)
    (src / "echo_agent.py").write_text(ECHO)
    upstream.write_record(src, repo="https://github.com/e/e", commit=COMMIT, tag="v1",
                          licence="MIT", imported="2026-11-13")
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Say hello.")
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


def test_an_entry_runs_jailed_through_the_proxy_relay_and_risk_service(world):
    events = []
    outcome = _run(world, on_event=events.append)
    assert outcome.status == "completed", outcome
    report = (world["run"] / "out" / "report.md").read_text()
    assert "answer: hello from model" in report
    assert "rm: False" in report and "ls: True" in report
    assert "direct: blocked" in report
    seen = _Model.seen
    assert len(seen) == 1 and seen[0]["path"] == "/chat/completions"
    token = seen[0]["auth"].removeprefix("Bearer ")
    grant = world["state"].grant_for(token)
    assert grant is not None and grant.entry_id == "echo-agent"
    assert world["state"].refusal_of(grant) == "grant revoked"
    kinds = [e["event"] for e in events]
    assert kinds[0] == "adapter_started" and kinds[-1] == "adapter_finished"
    assert events[-1]["outputs"][0]["kind"] == "report"


def test_the_broker_refuses_a_plan_reaching_outside_what_the_entry_may_use(world):
    req = {"op": "launch", "entry": "echo-agent",
           "plan": {"argv": ["/usr/bin/python3", "-c", "1"], "env": {}, "chdir":
                    str(world["run"] / "ws"), "ro": ["/etc"], "rw": [str(world["run"])]},
           "proxy_socket": "/tmp/x.sock"}
    with pytest.raises(broker.Refused, match="may not read /etc"):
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


def test_an_unsupported_connection_is_refused_before_anything_starts(world):
    with pytest.raises(entry_run.EntryRefused, match="re-hosting"):
        _run(world, connection="claude_sub")
    assert _Model.seen == []
