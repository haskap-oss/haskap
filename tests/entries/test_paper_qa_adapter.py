# tests/entries/test_paper_qa_adapter.py
# Purpose: Runs the real, pinned PaperQA through its adapter in its own bubblewrap jail,
#   against a scripted model reached only through Haskap's relay with the run's grant
#   token: its own agent searches the given paper, gathers evidence, answers and completes
#   (each a tool call the scripted model makes), its embeddings are local (no embeddings
#   request is ever sent), and it writes a Markdown report whose answer cites the paper.
#   Also checks its manifest, that its upstream copy is the pinned commit unchanged, and
#   that the release wheels it runs are that commit's source byte for byte.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where the
#   entry is not installed (test mode hides the toolchains folder) or bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import filecmp
import json
import re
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

PAPER = ("Haskap field notes. The haskap (Lonicera caerulea) is a blue honeysuckle berry. "
         "Its plants survive winters down to about -46 C, and its berries ripen in early "
         "summer, about two weeks before strawberries.\n")
QUESTION = "How cold-hardy is the haskap berry?"
# The agent's tool calls, in order (PaperQA's default tools).
AGENT_STEPS = [
    ("paper_search", {"query": "haskap cold hardiness", "min_year": None, "max_year": None}),
    ("gather_evidence", {"question": QUESTION}),
    ("gen_answer", {}),
    ("complete", {"has_successful_answer": True}),
]


# Returns: The scripted model's reply to a request without tools: a citation, an evidence
#   summary (JSON), or the answer citing the first context key in the prompt.
def text_for(body: dict) -> str:
    prompt = json.dumps(body.get("messages") or [])
    if "Provide the citation" in prompt:
        return "Haskap Growers. Haskap Field Notes. 2026."
    if "relevance_score" in prompt:
        return json.dumps({"summary": "Haskap plants survive winters to about -46 C.",
                           "relevance_score": 9})
    if "Answer the question below with the context" in prompt:
        context = prompt.split("Context:", 1)[1].split("---", 1)[0]
        key = re.search(r"pqac-[0-9a-f]{8}", context)
        return f"The haskap survives winters down to about -46 C ({key.group(0) if key else ''})."
    return "Done."


class ScriptedModel(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    agent_turns: ClassVar[int] = 0
    lock = threading.Lock()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        with ScriptedModel.lock:
            ScriptedModel.seen.append({"path": self.path,
                                       "auth": self.headers.get("Authorization"),
                                       "body": body})
            n = len(ScriptedModel.seen)
            message: dict = {"role": "assistant", "content": None}
            finish = "stop"
            if body.get("tools"):
                step = AGENT_STEPS[min(ScriptedModel.agent_turns, len(AGENT_STEPS) - 1)]
                ScriptedModel.agent_turns += 1
                message["tool_calls"] = [{"id": f"call_{n}", "type": "function",
                                          "function": {"name": step[0],
                                                       "arguments": json.dumps(step[1])}}]
                finish = "tool_calls"
            else:
                message["content"] = text_for(body)
        out = json.dumps({
            "id": f"chatcmpl-{n}", "object": "chat.completion", "created": 0,
            "model": body.get("model", "m"),
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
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
        return risk_checker.Decision(True, "fine")


# Runs the answer entry point over ``run_dir``/papers with the scripted model.
# Returns: (its Outcome, the requests the scripted model saw).
def scenario(run_dir: Path) -> tuple[entry_run.Outcome, list[dict]]:
    ScriptedModel.seen = []
    ScriptedModel.agent_turns = 0
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    task = run_dir / "task.md"
    task.write_text(QUESTION + "\n")
    papers = run_dir / "papers"
    papers.mkdir(exist_ok=True)
    (papers / "haskap-notes.txt").write_text(PAPER)
    try:
        outcome = entry_run.run_entry(
            "paper-qa", "answer", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai",
            workspace=run_dir / "ws", outputs_dir=run_dir / "out",
            scratch=run_dir / "scratch", inputs={"task": task, "documents": papers},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, ScriptedModel.seen


def test_its_manifest_and_upstream_copy():
    e = registry.entries()["paper-qa"]
    assert e.source_refusal() == ""
    m = e.manifest
    # One search per question through Haskap's search service, under the run's limits.
    assert m.network.search == "haskap" and m.controls["search_cap"] == "run-limit"
    assert m.controls["risky_commands"] == "no-commands"
    assert [o.kind for o in m.entry_points[0].outputs] == ["report", "data"]
    for connection in ("api_key", "openrouter", "claude_sub", "chatgpt_sub"):
        assert support.refusal(m, connection) == "", connection
    # Its release wheels, pinned by hash: the versions the pinned tag released.
    lock = (e.adapter_dir / m.install.lockfile).read_text()
    assert "paper-qa==2026.8.12 \\" in lock and "paper-qa-pypdf==2026.8.12 \\" in lock


def _installed():
    e = registry.entries().get("paper-qa")
    return install.installed(e) if e is not None else None


@pytest.mark.skipif(_installed() is None, reason="PaperQA is not installed here")
def test_the_wheels_it_runs_are_the_pinned_source():
    e = registry.entries()["paper-qa"]
    site = next((_installed() / "venv" / "lib").glob("python3*/site-packages"))
    for package, src in (("paperqa", e.source_dir / "src" / "paperqa"),
                         ("paperqa_pypdf", e.source_dir / "packages" / "paper-qa-pypdf" / "src"
                          / "paperqa_pypdf")):
        built = site / package
        theirs = {p.relative_to(built).as_posix() for p in built.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        ours = {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()}
        # The only file the build adds is the version it writes from git.
        assert theirs - ours == {"version.py"}, package
        assert ours <= theirs, package
        assert all(filecmp.cmp(built / f, src / f, shallow=False) for f in ours), package


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="PaperQA is not installed here, or no sandbox")
def test_it_runs_jailed_and_answers_from_the_paper_with_citations(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, seen = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    report = next(o for o in outcome.outputs if o.name == "report")
    assert report.kind == "report" and report.path.name == "report.md"
    text = report.path.read_text()
    assert "-46 C" in text and "## References" in text and "haskap-notes.txt" in text
    record = json.loads(next(o for o in outcome.outputs if o.name == "answer").path.read_text())
    assert record["status"] == "success" and record["evidence"]
    # Only its model, only through the relay, only with the grant token; no embeddings.
    assert seen and all(s["path"] == "/chat/completions" for s in seen)
    assert all(s["auth"].startswith("Bearer hx-") for s in seen)
    assert any("Lonicera caerulea" in json.dumps(s["body"]) for s in seen)
    # Its own agent ran: it chose each of its tools.
    called = [s["body"] for s in seen if s["body"].get("tools")]
    assert len(called) >= len(AGENT_STEPS)
