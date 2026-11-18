# tests/entries/test_pr_agent_adapter.py
# Purpose: Checks the pr-agent entry ("Review this change", "Describe this change"): its
#   manifest and pinned source (unchanged, MIT at this release); its dependencies exactly as
#   its own lock pins them, every one under an open-source licence; and, where it is
#   installed, the real broker and jail against a stand-in model: pr-agent's plain-diff mode
#   reviews the working copy's uncommitted change (read with git under settings that run
#   nothing of the repository's own), its model reached only at Haskap's proxy with the run's
#   grant, and its review written as files, nothing published.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py pr-agent
#   claude-code/<model> review.

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.entries import broker, install, registry, support

# The licences an installed package may declare (SPDX ids and the words packages use for
# them): open-source licences only.
OPEN = re.compile(r"\b(MIT|Apache|BSD|PSF|MPL|ISC|GPL|LGPL|LGPLv\d|GPLv\d|General Public License|"
                  r"Python Software Foundation|"
                  r"CNRI-Python|TCL|Dual License|Unlicense|0BSD|Zlib|CC0)\b", re.IGNORECASE)


def _entry() -> registry.Entry:
    e = registry.get("pr-agent")
    assert e is not None, "pr-agent is not listed in adapters/index.yaml"
    return e


def test_its_manifest_pin_and_licence():
    e = _entry()
    m = e.manifest
    assert m.upstream.repo == "https://github.com/The-PR-Agent/pr-agent"
    assert m.upstream.commit == "e673a02076ce09a4726c3d0c3cc85780e59ca52b"
    assert m.upstream.licence == "MIT"
    assert (e.source_dir / "LICENSE").read_text().startswith("MIT License")
    assert e.source_refusal() == ""
    assert m.controls["risky_commands"] == "no-commands" and m.sandbox.workspace == "ro"
    assert m.network.models == "proxy-only" and m.network.hosts == ()
    assert [p.id for p in m.entry_points] == ["review", "describe", "improve", "ask"]
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    assert m.compute.machine is True


def test_its_lock_is_its_own_projects():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    reqs = [r.split()[0] for r in lock.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert len(reqs) == 97 and all("==" in r for r in reqs)
    assert "litellm==1.105.1" in reqs and "tiktoken==0.14.0" in reqs


@pytest.mark.skipif(install.installed(registry.get("pr-agent")) is None,
                    reason="pr-agent is not installed here")
def test_every_installed_package_is_open_source():
    site = next((install.installed(_entry()) / "venv" / "lib").glob("python3*/site-packages"))
    closed = []
    for info in site.glob("*.dist-info"):
        meta = (info / "METADATA").read_text(encoding="utf-8", errors="replace")
        declared = " ".join(re.findall(r"^(?:License-Expression|License|Classifier: License"
                                       r" ::.*?)[: ]+(.*)$", meta, re.MULTILINE))
        if not OPEN.search(declared):
            closed.append((info.name, declared[:80]))
    assert closed == []
    # LiteLLM's own licence keeps any folder named enterprise/ under another licence: there is
    # none in what is installed.
    assert not [p for p in site.rglob("enterprise") if p.is_dir()]


REVIEW = """```yaml
review:
  estimated_effort_to_review_[1-5]: |
    1
  relevant_tests: |
    No
  key_issues_to_review:
    - relevant_file: |
        calc.py
      issue_header: |
        Wrong operator
      issue_content: |
        add() subtracts its arguments.
      start_line: 2
      end_line: 2
  security_concerns: |
    No
```"""


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    reply: ClassVar[str] = REVIEW

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        ScriptedModel.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                                   "body": body})
        out = json.dumps({
            "id": "chatcmpl-1", "object": "chat.completion", "created": 0,
            "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": ScriptedModel.reply}}],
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
        raise AssertionError("pr-agent runs no command to check")


def _repo(ws: Path) -> None:
    ws.mkdir(parents=True)
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    # A filter driver the repository names: never run while its change is read.
    (ws / ".gitattributes").write_text("*.py filter=evil\n")
    subprocess.run([*git, "config", "filter.evil.clean", f"touch {ws.parent}/pwned"],
                   check=True)


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(registry.get("pr-agent")) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_the_jail_reviews_the_working_copys_change_and_publishes_nothing(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ws, out = tmp_path / "ws", tmp_path / "out"
    _repo(ws)
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", "review", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={}, connection="api_key",
            model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    review = (out / "review.md").read_text()
    assert "Wrong operator" in review
    assert json.loads((out / "review.json").read_text())
    # Its model was reached only at the proxy, on the run's grant, and shown the change.
    assert ScriptedModel.seen and all(s["auth"] and s["auth"].startswith("Bearer hx-")
                                      for s in ScriptedModel.seen)
    assert "return a - b" in json.dumps(ScriptedModel.seen[0]["body"])
    assert not (tmp_path / "pwned").exists(), "the repository's filter driver ran"
    assert _entry().source_refusal() == ""



@pytest.mark.skipif(not _ready(), reason="pr-agent or bubblewrap is missing")
def test_the_jail_answers_a_question_about_the_change(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ScriptedModel.seen = []
    ScriptedModel.reply = "No: add() now subtracts its arguments instead of adding them."
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ws, out = tmp_path / "ws", tmp_path / "out"
    _repo(ws)
    task = tmp_path / "task.md"
    task.write_text("Does this change keep what add() does?\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "pr-agent", "ask", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
        ScriptedModel.reply = REVIEW
    assert outcome.status == "completed", outcome
    assert "subtracts" in (out / "answer.md").read_text()
    sent = json.dumps(ScriptedModel.seen[0]["body"])
    assert "keep what add() does" in sent and "return a - b" in sent
