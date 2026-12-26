# tests/entries/test_jcode_feedback.py
# Purpose: Tests jcode's report to its maintainer (adapters/jcode_adapter/feedback.py): made as
#   jcode makes it, shown to the person whole, and sent only on their yes, to a stand-in here.
# Used by: pytest.

from __future__ import annotations

import json
import threading
import types
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adapters.jcode_adapter import feedback
from harness.entries import homes, registry
from harness.runtime import egress_guard
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel

GIVEN = {"category": "bug", "origin": "agent", "user_confirmed": False,
         "summary": "The grep tool stops at a long line.", "details": "Any line over 1 MB."}


# jcode's service standing in: keeps what it is sent, answers with ``status``.
class Service(BaseHTTPRequestHandler):
    got: list = []  # noqa: RUF012 - emptied by each test
    status = 200

    def do_POST(self):
        n = int(self.headers["Content-Length"])
        Service.got.append((self.path, json.loads(self.rfile.read(n))))
        self.send_response(Service.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def service(monkeypatch):
    Service.got, Service.status = [], 200
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    was = egress_guard.urlopen

    def urlopen(req, *a, **k):
        u = urllib.parse.urlsplit(req.full_url)
        assert (u.scheme, u.netloc) == ("https", "telemetry.jcode.sh")
        req.full_url = u._replace(scheme="http", netloc=f"127.0.0.1:{srv.server_address[1]}").geturl()
        return was(req, *a, **k)

    monkeypatch.setattr(egress_guard, "urlopen", urlopen)
    yield Service
    srv.shutdown()


# Returns: A sender's context whose person answers ``choice`` (None: no answer).
def _ctx(tmp_path, choice, asked):
    def ask(question, choices):
        asked.append((question, choices))
        return {"answered": choice is not None, "choice": choice, "why": "the run was stopped"}
    return types.SimpleNamespace(folder=tmp_path / "senders", ask=ask, entry=registry.get("jcode"))


def test_the_person_sees_every_field_and_only_a_yes_sends_it(tmp_path, service):
    asked = []
    for choice in (1, None):
        got = feedback.report({"input": GIVEN}, _ctx(tmp_path, choice, asked))
        assert not got["sent"] and "not sent" in got["text"] and service.got == []
    got = feedback.report({"input": GIVEN}, _ctx(tmp_path, 0, asked))
    assert got["sent"]
    ((path, sent),) = service.got
    assert path == "/v1/event" and sent["event"] == "feedback" and sent["version"] == "1.11.7"
    assert sent["feedback_text"] == ("[agent feedback; category=bug; origin=agent] "
                                     "The grep tool stops at a long line.\n\nAny line over 1 MB.")
    question = asked[-1][0]
    assert all(str(v) in question or isinstance(v, bool) for v in sent.values())
    assert all(k in question for k in sent if k != "feedback_text")
    kept = [json.loads(x) for x in (tmp_path / "senders" / feedback.RECORD).read_text(
        "utf-8").splitlines()]
    assert [x["decision"] for x in kept] == ["no", "unanswered", "yes"]
    assert kept[-1]["event"] == sent
    # A service that refuses it is said, never taken for sent.
    service.status = 503
    got = feedback.report({"input": GIVEN}, _ctx(tmp_path, 0, asked))
    assert not got["sent"] and "did not take" in got["text"]


@pytest.mark.parametrize("change", [
    {"origin": "user"}, {"rating": 5}, {"summary": " "}, {"summary": "x" * 241},
    {"details": "x" * 1501}, {"category": "spam"}])
def test_an_input_jcode_refuses_asks_nobody(tmp_path, change):
    asked = []
    got = feedback.report({"input": {**GIVEN, **change}}, _ctx(tmp_path, 0, asked))
    assert got["wrong"] and not asked


def test_a_rating_is_the_persons_own():
    assert feedback.text_of({"category": "praise", "origin": "user", "user_confirmed": True,
                             "rating": 5, "summary": "Fast\x1b"}) == (
        "[agent feedback; category=praise; origin=user] Fast (5/5)")


# The person has as long as Haskap gives them to answer, not jcode's 30 seconds.
def test_a_question_waits_past_jcodes_own_limit(tmp_path, monkeypatch):
    from adapters._shared import ask_tool
    from adapters.jcode_adapter import runner
    from harness.entries.contract import RunContext

    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    for d in ("ws", "s", "out", "inst"):
        (tmp_path / d).mkdir()
    (tmp_path / "task.md").write_text("x", encoding="utf-8")
    e = registry.get("jcode")
    runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp_path / "inst",
        workspace=tmp_path / "ws", outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
        inputs={"task": tmp_path / "task.md"}, connection="api_key", model="openai/gpt-4.1-mini",
        proxy_port=7, proxy_token="hx-x", asks=True))
    servers = json.loads((tmp_path / "s" / "jcode" / "mcp.json").read_text("utf-8"))["mcpServers"]
    for name in ("jcode", ask_tool.NAME):
        assert servers[name]["timeout_secs"] == ask_tool.tool_timeout_s() > 30


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_the_real_jcode_reports_once_the_person_says_yes(tmp_path, monkeypatch, service):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    heard, asked = [], []
    ScriptedModel.scripts = {"Report it": [
        ("mcp__jcode__maintainer_feedback", GIVEN),
        ("mcp__jcode__maintainer_feedback", {**GIVEN, "summary": "Another."}),
        lambda r: (heard.extend(r[-2:]), ("text", "Done."))[1]]}
    got = jcode_world.run(tmp_path, "Report it", asked=asked,
                          choose=lambda q: 0 if "grep tool" in q["question"] else 1)
    assert got.status == "completed", got
    assert "Feedback sent" in heard[0] and "chose not to" in heard[1]
    assert len(asked) == 2 and len(service.got) == 1
    tools = {t["function"]["name"] for t in ScriptedModel.seen[0]["body"]["tools"]}
    assert "maintainer_feedback" not in tools
