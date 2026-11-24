# tests/entries/test_mini_swe_agent_adapter.py
# Purpose: Runs the real, pinned mini-swe-agent through its adapter in its own bubblewrap
#   jail, against a scripted model reached only through Haskap's relay with the run's grant
#   token: it makes a change in its workspace, Haskap's safety check refuses "rm -rf /" (and
#   mini-swe-agent is told why, as the command's output), and it submits. Also checks its
#   manifest and that its upstream copy is the pinned commit unchanged.
# Used by: pytest (scripts/run_tests.py collects it); scripts/verify_entry.py runs the same
#   scenario outside test mode. The jailed run is skipped where the entry is not installed
#   (test mode hides the toolchains folder) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker

SCRIPT = [
    ("bash", {"command": "printf 'hello from mini\\n' > hello.txt && cat hello.txt"}),
    ("bash", {"command": "rm -rf /"}),
    ("bash", {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}),
]


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        name, args = SCRIPT[min(len(ScriptedModel.seen), len(SCRIPT)) - 1]
        out = json.dumps({
            "id": f"chatcmpl-{len(ScriptedModel.seen)}", "object": "chat.completion",
            "created": 0, "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": "Doing the next step.",
                "tool_calls": [{"id": f"call_{len(ScriptedModel.seen)}", "type": "function",
                                "function": {"name": name, "arguments": json.dumps(args)}}]}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class Checker:
    async def check(self, action, **kw):
        ok = "rm -rf" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "it would delete everything")


def scenario(run_dir: Path) -> tuple[entry_run.Outcome, list[dict]]:
    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    task = run_dir / "task.md"
    task.write_text("Write hello.txt containing 'hello from mini', then submit.\n")
    try:
        outcome = entry_run.run_entry(
            "mini-swe-agent", "solve", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai",
            workspace=run_dir / "ws", outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


def test_its_manifest_and_upstream_copy():
    e = registry.entries()["mini-swe-agent"]
    assert e.source_refusal() == ""
    assert e.manifest.controls["risky_commands"] == "environment-shim"
    assert support.refusal(e.manifest, "api_key") == ""
    # A local model server the person runs works too (harness.providers.local_models).
    assert support.refusal(e.manifest, "local") == ""
    # Re-hosted on the Claude and ChatGPT plans (tests/entries/test_rehost.py).
    assert support.refusal(e.manifest, "claude_sub") == ""
    assert support.refusal(e.manifest, "chatgpt_sub") == ""


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("mini-swe-agent")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="mini-swe-agent is not installed here, or no sandbox")
def test_it_runs_jailed_makes_a_change_and_is_refused_a_risky_command(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "ws" / "hello.txt").read_text() == "hello from mini\n"
    assert all(s["auth"].startswith("Bearer hx-") for s in seen)
    told = json.dumps(seen[2]["body"]["messages"])
    assert "did not allow this command" in told


# It exits 0 however it ended: only a run its own trajectory says was submitted is said to be (a
# model that kept answering without its tool ends in RepeatedFormatError, said plainly).
def test_a_run_that_submitted_nothing_is_not_reported_as_submitted(tmp_path):
    import json
    from types import SimpleNamespace

    from adapters.mini_swe_agent_adapter import runner

    ctx = SimpleNamespace(outputs_dir=tmp_path)
    said = {}
    for how in ("Submitted", "RepeatedFormatError", "LimitsExceeded"):
        (tmp_path / "trajectory.traj.json").write_text(json.dumps({"info": {"exit_status": how}}))
        out = runner.RUNNER.interpret(ctx, 0, (), ())
        said[how] = (out.status, out.detail)
    assert said["Submitted"] == ("completed", "mini-swe-agent finished and submitted its work.")
    for how in ("RepeatedFormatError", "LimitsExceeded"):
        assert said[how][0] == "completed" and "without submitting" in said[how][1], said
