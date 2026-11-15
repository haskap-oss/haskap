# tests/entries/test_promptfoo_adapter.py
# Purpose: promptfoo ("Refine against a rubric") through its adapter: its manifest (both entry
#   points able to act as checks, its scripts checked at the kernel), its pinned source
#   unchanged, the provider it is given for each kind of connection, the launch (its
#   telemetry, update check, sharing and remote generation off by its own settings, its state
#   in the scratch, its clients at the proxy with the grant token), and a real run of the
#   pinned promptfoo in its own jail against a scripted Chat Completions stand-in reached only
#   through Haskap's relay: its judge grades each file against the rubric, writes the failing
#   one as a SARIF error that decides a check, and its own eval runs a person's config with
#   its providers replaced by the run's model.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where
#   promptfoo is not installed, or there is no sandbox.

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.checks import findings
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import risk_checker

ENTRY = "promptfoo"
RUBRIC = "The text says what the shop sells (berries)."


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    return e is not None and install.installed(e) is not None and _bwrap_works() \
        and support._exec_check_here()


def test_its_manifest_both_entry_points_act_as_checks():
    e = _entry()
    if e is None:
        pytest.skip("promptfoo is not listed")
    m = e.manifest
    assert m.upstream.licence == "MIT" and m.upstream.tag == "0.125.1"
    assert [p.id for p in m.entry_points] == ["judge", "eval"]
    assert all(p.check is not None for p in m.entry_points)
    assert m.controls["risky_commands"] == "execve-audit" and e.source_refusal() == ""
    pkg = json.loads((e.adapter_dir / "package.json").read_text())
    assert pkg["dependencies"]["promptfoo"] == "0.125.1"


def _ctx(tmp_path: Path, point: str, connection: str, model: str) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(RUBRIC)
    p = next(x for x in e.manifest.entry_points if x.id == point)
    return RunContext(entry=e, entry_point=p, install_dir=install.installed(e) or tmp_path,
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs={"task": task},
                      connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-grant-token")


@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_provider_and_launch(tmp_path):
    runner = entry_run.load_runner(_entry())
    from adapters.promptfoo_adapter import runner as mod

    plan_ctx = _ctx(tmp_path, "judge", "claude_sub", "claude-code/claude-haiku-5-5")
    assert mod.provider_of(plan_ctx) == "openai:chat:claude-haiku-5-5"
    key = dataclasses.replace(plan_ctx, connection="api_key",
                              model="anthropic/claude-haiku-5-5")
    assert mod.provider_of(key) == "anthropic:messages:claude-haiku-5-5"
    (plan_ctx.workspace / "a.md").write_text("x")
    plan = runner.prepare(plan_ctx)
    for k, v in mod.QUIET.items():
        assert plan.env[k] == v
    assert plan.env["OPENAI_API_KEY"] == "hx-grant-token"
    assert str(plan_ctx.scratch) in plan.env["PROMPTFOO_CONFIG_DIR"]
    with pytest.raises(ValueError, match="promptfooconfig"):
        runner.prepare(_ctx(tmp_path / "b", "eval", "claude_sub",
                            "claude-code/claude-haiku-5-5"))


# The scripted grader: Chat Completions; an llm-rubric request passes text naming berries.
class Grader(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Grader.seen.append({"path": self.path, "body": body,
                            "auth": self.headers.get("Authorization", "")})
        flat = json.dumps(body)
        if "rubric" in flat.lower():
            good = "We sell berries" in flat
            text = json.dumps({"reason": "It names berries." if good else
                               "It does not say what the shop sells.", "pass": good,
                               "score": 1.0 if good else 0.0})
        else:
            text = "Haskap"
        out = {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
               "choices": [{"index": 0, "finish_reason": "stop",
                            "message": {"role": "assistant", "content": text}}],
               "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Checker:
    async def check(self, action, **kw):
        return risk_checker.Decision(True, "fine")


def _run(tmp_path: Path, point: str, ws: Path, task_text: str):
    from harness.runtime import proxy

    task = tmp_path / "task.md"
    task.write_text(task_text)
    Grader.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Grader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        return entry_run.run_entry(
            ENTRY, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="openrouter", model="openrouter/qwen/qwen3-coder",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_judge_grades_each_file_against_the_rubric_in_its_jail(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "good.md").write_text("# About\n\nWe sell berries from our farm.\n")
    (ws / "bad.md").write_text("# About\n\nWelcome to our page.\n")
    outcome = _run(tmp_path, "judge", ws, RUBRIC)
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 1 and found[0]["where"] == "bad.md" and found[0]["level"] == "error"
    assert not findings.decide(found)["passed"]
    assert Grader.seen and all("hx-" in s["auth"] for s in Grader.seen)
    assert {s["body"]["model"] for s in Grader.seen} == {"qwen/qwen3-coder"}
    assert len(Grader.seen) == 2
    assert "1 of 2 passed" in (tmp_path / "out" / "report.md").read_text()


@pytest.mark.skipif(not _ready(), reason="promptfoo is not installed, or no sandbox")
def test_its_eval_runs_a_config_on_the_runs_model(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "promptfooconfig.yaml").write_text(
        "prompts: ['Say the name of the berry company.']\n"
        "providers: ['openai:chat:gpt-4o']\n"
        "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n"
        "  - assert:\n      - {type: contains, value: Nope}\n")
    outcome = _run(tmp_path, "eval", ws, "")
    assert outcome.status == "completed", outcome.detail
    found, total = findings.read(tmp_path / "out" / "findings.sarif.json")
    assert total == 1 and found[0]["where"] == "promptfooconfig.yaml"
    assert {s["body"]["model"] for s in Grader.seen} == {"qwen/qwen3-coder"}
