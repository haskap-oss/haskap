# tests/entries/test_own_web_tools.py
# Purpose: Haskap's web search and page reading in the own runs of pi and Aider, which have none of
#   their own: each pinned program in its real jail, against a stand-in of its model that searches and
#   reads a page, and of Haskap's services. pi's model calls them as tools; Aider's asks for them in its
#   reply (shim/haskap_web_asks.py), its architect too, before its editor starts; in its terminal the
#   person is asked first, and has /search. Both answers reach the model, the run's search grant no
#   program either starts and no file; with no search connection they still read pages.
# Used by: pytest (scripts/run_tests.py collects it). Each jailed one is skipped where its program (or,
#   for the terminal, ttyd) or the sandbox is missing.

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from adapters.aider_adapter.shim import haskap_web_asks as asks
from harness.entries import install, registry, search_service
from harness.entries import run as entry_run
from harness.runtime import toolchains
from tests.entries.test_run_entry import _bwrap_works, _exec_check_works
from tests.support import agent_runs, grant_probe

GRANT = "hx-" + "S" * 32
PAGE = "https://example.com/tides"
RUN = {"via": agent_runs.OPENAI}
EDIT = "made.txt\n```\n<<<<<<< SEARCH\n=======\nmade\n>>>>>>> REPLACE\n```\n"
ASK = f"I look it up.\n\n<haskap-search>tide tables</haskap-search>\n<haskap-page>{PAGE}</haskap-page>\n"


# Marks a test that needs ``entry`` installed and a sandbox.
def needs(entry: str):
    ready = install.installed(registry.get(entry)) is not None and _bwrap_works() and _exec_check_works()
    return pytest.mark.skipif(not ready, reason=f"{entry}, a sandbox or the exec check is missing")


# A model whose way out answers Haskap's search and page reading too, each kept in ``web``. ``answer``:
#   its words or call for a request, a function of the request.
class Stand(agent_runs.Stand):
    def __init__(self, answer) -> None:
        super().__init__()
        self.web, outer = [], self
        self.step = answer

        class Handler(self.handler):
            def do_POST(self):
                if self.path not in (search_service.PATH, search_service.FETCH_PATH):
                    super().do_POST()
                    return
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.web.append((self.path, self.headers["Authorization"], body))
                self._send(json.dumps(
                    {"results": [{"title": "Tide tables", "url": PAGE, "snippet": "TIDESNIPPET"}]}
                    if self.path == search_service.PATH else
                    {"url": PAGE, "final_url": PAGE, "title": "Tides", "text": "TIDEPAGE high at 6",
                     "status": 200, "content_type": "text/html"}).encode(), "application/json")

        self.handler = Handler

    # Returns: What the last request says, as text.
    def last(self) -> str:
        return json.dumps(self.seen[-1]["messages"])


@pytest.fixture(autouse=True)
def _grant(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **kw: (GRANT, "g-search", ""))


# Checks the search and the page of a run in ``tmp`` each went out once on the run's search grant,
#   which is in no file it left.
def _asked_once(tmp, stand: Stand) -> None:
    assert [(p, a) for p, a, _b in stand.web] == [(search_service.PATH, f"Bearer {GRANT}"),
                                                  (search_service.FETCH_PATH, f"Bearer {GRANT}")]
    assert stand.web[0][2]["query"] == "tide tables" and stand.web[1][2]["url"] == PAGE
    kept = [p for p in tmp.rglob("*") if p.is_file() and not p.is_symlink()
            and GRANT.encode() in p.read_bytes()]
    assert not kept


@needs("pi")
def test_pi_searches_and_reads_pages(tmp_path):
    def answer(body):
        done = sum(1 for m in body["messages"] if m["role"] == "tool")
        steps = [("search", {"query": "tide tables"}), ("fetch", {"url": PAGE}),
                 ("bash", {"command": f"{grant_probe.command()} > probe.txt; env | grep -c hx- >> probe.txt; true"})]
        return steps[done] if done < len(steps) else "Done."

    stand = Stand(answer)
    out, _ = agent_runs.run("pi", "change", tmp_path, "Look it up.\n", stand, **RUN)
    assert out.status == "completed", out
    _asked_once(tmp_path, stand)
    assert "TIDESNIPPET" in stand.last() and "TIDEPAGE" in stand.last()
    probed = (tmp_path / "ws" / "probe.txt").read_text()
    assert grant_probe.found(probed) == "none" and probed.split()[-1] == "0", probed


@needs("aider")
def test_aider_asks_in_its_reply_then_makes_its_edit(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "probe.sh").write_text(f"{grant_probe.command()} > probe.txt\nenv | grep -c hx- >> probe.txt; true\n")
    stand = Stand(lambda body: EDIT if "TIDEPAGE" in json.dumps(body["messages"]) else ASK)
    out, _ = agent_runs.run("aider", "change", tmp_path,
                            'aider: --auto-test --test-cmd "sh probe.sh"\nLook it up.\n', stand, **RUN)
    assert out.status == "completed", (out, (tmp_path / "out" / "aider.chat.history.md").read_text()[-3000:])
    _asked_once(tmp_path, stand)
    # Its guide was in the first request, both answers in the next.
    assert "<haskap-search>" in json.dumps(stand.seen[0]["messages"])
    assert any("TIDESNIPPET" in json.dumps(b["messages"]) for b in stand.seen)
    assert (ws / "made.txt").read_text() == "made\n"
    probed = (ws / "probe.txt").read_text()
    assert grant_probe.found(probed) == "none" and probed.split()[-1] == "0", probed


@needs("aider")
def test_an_architects_editor_waits_for_its_answers(tmp_path):
    def answer(body):
        if body["model"] == "gpt-5.4":
            return "made.txt\n```\nmade\n```\n"
        return "PLANWORDS" if "TIDEPAGE" in json.dumps(body["messages"]) else ASK

    stand = Stand(answer)
    out, _ = agent_runs.run("aider", "change", tmp_path,
                            "aider: --architect --editor-model gpt-5.4\nLook it up.\n", stand, **RUN)
    assert out.status == "completed", out
    _asked_once(tmp_path, stand)
    edits = [json.dumps(b["messages"]) for b in stand.seen if b["model"] == "gpt-5.4"]
    assert len(edits) == 1 and "PLANWORDS" in edits[0] and "I look it up" not in edits[0]
    assert (tmp_path / "ws" / "made.txt").read_text() == "made\n"


@needs("aider")
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_in_aiders_terminal_the_person_is_asked_and_has_search(tmp_path):
    def answer(body):
        said = json.dumps(body["messages"])
        return "ANSWERED" if "NEXTWORDS" in said or "TIDESNIPPET" in said else ASK

    stand = Stand(answer)
    with agent_runs.terminal("aider", tmp_path, "aider: --no-git\nFIRSTWORDS\n", stand, **RUN) as (s, _page, _c):
        s.expect("Search the web?", 90)
        s.enter("n")
        s.expect("Read this page?", 30)
        s.enter("n")
        s.rest(1)
        assert not stand.web
        s.enter("/search tide tables")
        s.expect("TIDESNIPPET", 30)
        s.rest(1)
        s.enter("NEXTWORDS")
        s.expect("ANSWERED", 60)
        s.enter("/exit")
        s.rest(1)
    assert [p for p, _a, _b in stand.web] == [search_service.PATH]
    assert "TIDESNIPPET" in stand.last()


# An orchestrator's Aider, in a jail of its own for each attempt, on the orchestrator's search grant.
@needs("aider")
@needs("bernstein")
def test_an_orchestrators_aider_searches_too(tmp_path):
    def answer(body):
        said = json.dumps(body["messages"])
        if "Score the candidate diff" in said:
            return "0.8"
        if "commit message" in said.lower():
            return "Add made.txt"
        return EDIT if "TIDEPAGE" in said else ASK

    stand = Stand(answer)
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "README.md").write_text("A project.\n")
    (tmp_path / "tests.txt").write_text("grep -q made made.txt\n")
    # (As in test_bernstein_adapter: its jail's own command line is checked too, and holds the word "blocked".)
    checker = agent_runs.Checker("blocked.txt")
    out, _ = agent_runs.run("bernstein", "compete", tmp_path, "agent: aider\nMake made.txt.\n", stand,
                            inputs={"tests": tmp_path / "tests.txt"}, checker=checker, **RUN)
    assert out.status == "completed", out
    assert (tmp_path / "ws" / "made.txt").read_text() == "made\n"
    # Each of the two attempts looked both up once.
    assert sorted(p for p, _a, _b in stand.web) == sorted([search_service.PATH, search_service.FETCH_PATH] * 2)
    assert {a for _p, a, _b in stand.web} == {f"Bearer {GRANT}"}


# With no search connection its model is told of pages alone, and only a line that is an ask is one.
def test_its_guide_and_what_is_an_ask():
    assert "haskap-search" in asks.guide(True) and "haskap-search" not in asks.guide(False)
    assert "haskap-page" in asks.guide(False)
    assert asks.asked("a <haskap-page>https://a.example</haskap-page> in a sentence") == []
    assert asks.asked("  <haskap-search> tides </haskap-search>\n<haskap-search>tides</haskap-search>\n") \
        == [("haskap-search", "tides")]


# What a search grant offers them: both tools, or, with no search connection, pages alone.
@pytest.mark.parametrize("entry", ["pi", "aider"])
def test_without_a_search_connection_they_read_pages(entry, tmp_path):
    from adapters._shared import web_tool

    ctx = SimpleNamespace(entry=registry.get(entry), pack="", search_token=GRANT, proxy_port=8899,
                          search_refusal="none here", inputs={}, scratch=tmp_path)
    assert registry.get(entry).manifest.network.search == "haskap"
    assert web_tool.servers(ctx)[web_tool.NAME]["tools"] == ["fetch"]
    ctx.search_token = ""
    assert web_tool.servers(ctx) == {}
