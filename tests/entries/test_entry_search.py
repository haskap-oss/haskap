# tests/entries/test_entry_search.py
# Purpose: Checks web search for catalog entries under the run's search limit
#   (harness.entries.search_service), through a real Proxy: Haskap's search service on a
#   search grant answers a search with what the search returned, takes one of the run's
#   searches, records the query and every result's URL, refuses a search past the limit
#   before anything is sent, and refuses a grant that is not a search grant, one revoked, and
#   an empty query; a provider's own web search (Anthropic's and OpenAI's web_search tools) is
#   sent only on a grant its manifest allows, capped at what is left of the run's searches
#   (max_uses, max_tool_calls) and counted from the answer, with the rest given back; it is
#   refused once the searches are used up, and on a re-hosted entry; the manifest's search
#   need and route are validated; the support matrix shows where an entry can search; and
#   GPT Researcher's retriever plugin posts to the service and gives what it found as content.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import ClassVar

import pytest

from harness.entries import manifest, search_service
from harness.providers.search import helper_search, routes
from harness.providers.search.search import Hit, SearchResult
from harness.runtime import proxy


# A search backend standing in for RuntimeSearch: takes from the run's count as it does, and
# returns two results for a query.
class FakeBackend:
    name = "claude-websearch"
    model = "anthropic/claude-haiku-5-5"

    def __init__(self, counter):
        self.counter = counter
        self.route = SimpleNamespace(connection="claude-code", name="Claude subscription search")
        self.last: dict = {}
        self.queries: list[str] = []

    def search(self, query, limit=5):
        if not self.counter.take():
            raise helper_search.SearchLimitReached("used up")
        self.queries.append(query)
        self.last = {"usage": {"searches": 1, "requests": 2}}
        return SearchResult(query=query, backend=self.name, cost_usd=0.0, hits=(
            Hit(title="Haskap - Wikipedia", url="https://en.wikipedia.org/wiki/Haskap",
                snippet="Lonicera caerulea is hardy to -46 C."),
            Hit(title="Haskap growing", url="https://example.org/haskap", snippet="Grow it.")))


def _post(base, path, body, token):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_the_search_service_counts_caps_and_records_each_search(tmp_path, monkeypatch):
    runs = tmp_path / "runs" / "r-1"
    with proxy.Proxy({}, log_path=runs / "proxy.jsonl", run_id="r-1", generations={}) as p:
        p.state.search_limit = 2
        made = []
        monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
            made.append(FakeBackend(search_service.counter_of(state))) or made[-1], ""))
        token, gid, why = search_service.mint(p.state, "gpt-researcher", "claude-code",
                                              "call-1", 600)
        assert token and gid and not why
        status, doc = _post(p.base_url, search_service.PATH,
                            {"query": "haskap  cold   hardiness", "max_results": 1}, token)
        assert status == 200, doc
        assert doc["results"] == [{"title": "Haskap - Wikipedia",
                                   "url": "https://en.wikipedia.org/wiki/Haskap",
                                   "snippet": "Lonicera caerulea is hardy to -46 C.",
                                   "date": "", "site_name": ""}]
        assert doc["left"] == 1 and doc["limit"] == 2 and "untrusted" in doc["note"]
        assert _post(p.base_url, search_service.PATH, {"query": "second"}, token)[0] == 200
        # Past the limit: refused before anything is sent.
        status, doc = _post(p.base_url, search_service.PATH, {"query": "third"}, token)
        assert status == 429 and doc["left"] == 0 and "used up" in doc["error"]["message"]
        assert made[0].queries == ["haskap cold hardiness", "second"]
        # Only a search grant, only while it lasts, only a query.
        model_token, _ = p.state.mint(role="entry:x", entry_id="x", ttl=60,
                                      adapter="anthropic")
        assert _post(p.base_url, search_service.PATH, {"query": "q"}, model_token)[0] == 403
        assert _post(p.base_url, search_service.PATH, {"query": " "}, token)[0] == 400
        p.state.revoke(grant_id=gid)
        assert _post(p.base_url, search_service.PATH, {"query": "q"}, token)[0] == 403
    rows = search_service.searches(runs)
    assert [r["status"] for r in rows] == ["searched", "searched", "refused", "refused"]
    first = rows[0]
    assert first["query"] == "haskap cold hardiness" and first["entry_id"] == "gpt-researcher"
    assert first["results"][0]["url"] == "https://en.wikipedia.org/wiki/Haskap"
    assert first["grant_id"] == gid and first["usage"]["requests"] == 2
    calls = [json.loads(ln) for ln in (runs / "proxy.jsonl").read_text(encoding="utf-8").splitlines()]
    searched = [c for c in calls if c["route"] == search_service.PATH]
    assert [c["status"] for c in searched] == [200, 200, 429, 403, 400, 403]
    assert all(c["billing"] == "subscription" for c in searched)


def test_a_run_with_no_search_connection_gets_no_search_grant(monkeypatch):
    s = proxy.ProxyState({}, generations={})
    monkeypatch.setattr(search_service, "route_for",
                        lambda route, rts=None: (None, "this connection is not connected"))
    token, gid, why = search_service.mint(s, "gpt-researcher", "openai", "c", 60)
    assert (token, gid) == ("", "") and "not connected" in why


def test_the_search_route_is_the_runs_own_plan_else_the_settings_fallback(monkeypatch):
    from harness.runtime import search_default, search_settings

    monkeypatch.setattr(search_settings, "current",
                        lambda: SimpleNamespace(strict=False, limit_per_run=7))
    monkeypatch.setattr(search_default, "current", lambda: "")
    ready = SimpleNamespace(disconnected=False, connected=True, on=True, state="ready",
                            reason="")
    rts = {"claude-code": ready, "chatgpt": ready}
    real = routes.route_for
    monkeypatch.setattr(routes, "route_for",
                        lambda c, r=None, **kw: real(c, rts, with_refusal=False))
    r, why = search_service.route_for("claude-code", rts)
    assert r.connection == "claude-code" and not why
    # An API key's run: a connected plan searches for it (Automatic), never a paid route.
    r, why = search_service.route_for("anthropic", rts)
    assert r is not None and r.connection in ("chatgpt", "claude-code") and not why
    # No search limit by default (an old saved "searches per run" is not applied); only a
    # run started with --max-searches has one.
    assert search_service.run_limit() is None and search_service.run_limit(3) == 3


# ------------------------------------------------------------------ provider-hosted search

class Upstream(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []
    answer: ClassVar[dict] = {}

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        Upstream.seen.append({"path": self.path, "body": body})
        out = json.dumps(Upstream.answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def upstream(monkeypatch):
    from harness.runtime import dispatch_gate

    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setitem(proxy.UPSTREAM, "anthropic", base)
    monkeypatch.setitem(proxy.UPSTREAM, "openai", base + "/v1")
    Upstream.seen = []
    yield
    srv.shutdown()


ANTHROPIC_ANSWER = {
    "id": "m1", "type": "message", "role": "assistant", "model": "claude-x",
    "stop_reason": "end_turn",
    "content": [{"type": "server_tool_use", "id": "s1", "name": "web_search",
                 "input": {"query": "haskap hardiness"}},
                {"type": "web_search_tool_result", "tool_use_id": "s1",
                 "content": [{"type": "web_search_result", "url": "https://a.example/h",
                              "title": "A"}]},
                {"type": "text", "text": "Hardy to -46 C."}],
    "usage": {"input_tokens": 10, "output_tokens": 5,
              "server_tool_use": {"web_search_requests": 2}}}


def _messages(p, token, max_uses=10):
    body = {"model": "claude-x", "max_tokens": 50,
            "messages": [{"role": "user", "content": "how hardy is the haskap?"}],
            "tools": [{"type": "web_search_20250305", "name": "web_search",
                       "max_uses": max_uses}]}
    req = urllib.request.Request(p.base_url + "/v1/messages", data=json.dumps(body).encode(),
                                 headers={"x-api-key": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_a_providers_own_search_is_capped_counted_and_recorded(tmp_path, upstream):
    runs = tmp_path / "r-2"
    Upstream.answer = ANTHROPIC_ANSWER
    with proxy.Proxy({"ANTHROPIC_API_KEY": "sk-test"}, log_path=runs / "proxy.jsonl",
                     run_id="r-2", generations={}) as p:
        p.state.search_limit = 3
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="anthropic",
                                hosted_tools=frozenset({"web_search"}))
        status, doc = _messages(p, token)
        assert status == 200, doc
        # Capped at what was left of the run's searches; counted at what it ran.
        assert Upstream.seen[-1]["body"]["tools"][0]["max_uses"] == 3
        counter = search_service.counter_of(p.state)
        assert counter.used == 2 and counter.left == 1
        assert p.state.calls[-1].searches == 2
        status, _doc = _messages(p, token)
        assert status == 200 and Upstream.seen[-1]["body"]["tools"][0]["max_uses"] == 1
        # It reported 2 but could run 1: counted at what it was allowed.
        assert counter.left == 0
        n = len(Upstream.seen)
        status, doc = _messages(p, token)
        assert status == 400 and "used up" in doc["error"]["message"]
        assert len(Upstream.seen) == n
        # An entry whose manifest does not allow it: refused, nothing taken.
        other, _ = p.state.mint(role="entry:f", entry_id="f", ttl=60, adapter="anthropic")
        assert _messages(p, other)[0] == 400 and len(Upstream.seen) == n
    rows = search_service.searches(runs)
    assert rows[0]["backend"] == "provider" and rows[0]["searches"] == 2
    assert rows[0]["queries"] == [{"query": "haskap hardiness", "urls": ["https://a.example/h"]}]


def test_a_responses_search_gets_max_tool_calls_and_counts_its_calls(tmp_path, upstream):
    Upstream.answer = {"id": "r", "object": "response", "model": "gpt-x", "status": "completed",
                       "output": [{"type": "web_search_call", "id": "w1", "status": "completed",
                                   "action": {"type": "search", "query": "haskap",
                                              "sources": [{"url": "https://b.example"}]}},
                                  {"type": "message", "role": "assistant",
                                   "content": [{"type": "output_text", "text": "ok"}]}],
                       "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}}
    with proxy.Proxy({"OPENAI_API_KEY": "sk-test"}, log_path=tmp_path / "proxy.jsonl",
                     run_id="r-3", generations={}) as p:
        p.state.search_limit = 10
        token, _ = p.state.mint(role="entry:e", entry_id="e", ttl=60, adapter="openai",
                                hosted_tools=frozenset({"web_search"}))
        body = {"model": "gpt-x", "input": "how hardy?", "tools": [{"type": "web_search"}]}
        req = urllib.request.Request(p.base_url + "/responses", data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            assert r.status == 200
        assert Upstream.seen[-1]["body"]["max_tool_calls"] == search_service.HOSTED_PER_REQUEST
        assert search_service.counter_of(p.state).used == 1


def test_a_rehosted_entry_is_never_given_a_providers_own_search():
    s = proxy.ProxyState({}, generations={})
    token, _ = s.mint(role="entry:e", entry_id="e", ttl=60, adapter="claude-code",
                      hosted_tools=frozenset({"web_search"}), rehost="claude_sub")
    _body, taken, why = search_service.admit_hosted(s, s.grant_for(token), "anthropic",
                                                    "claude-code", b"{}")
    assert taken is None and "Haskap's search service" in why
    assert search_service.counter_of(s).used == 0


# ------------------------------------------------------------------ the manifest

def _m(**over):
    from tests.entries.test_manifest_and_registry import _m as base

    return base(**over)


def test_the_search_need_and_route_are_validated():
    def controls(cap):
        d = _m()
        d["controls"] = {**d["controls"], "search": cap}
        return d

    ok = controls("recorded")
    ok["network"] = {"search": "haskap"}
    assert manifest.EntryManifest.model_validate(ok).network.search == "haskap"
    with pytest.raises(ValueError, match="search as recorded"):
        manifest.EntryManifest.model_validate(_m(network={"hosted_search": True}))
    bad = controls("recorded")
    with pytest.raises(ValueError, match="without search"):
        manifest.EntryManifest.model_validate(bad)
    hosted = controls("recorded")
    hosted["network"] = {"hosted_search": True}
    protocol = hosted["models"]["protocol"]
    if protocol in ("anthropic-messages", "openai-responses"):
        assert manifest.EntryManifest.model_validate(hosted).network.hosted_search
    else:
        with pytest.raises(ValueError, match="hosted_search"):
            manifest.EntryManifest.model_validate(hosted)
    with pytest.raises(ValueError):
        manifest.EntryManifest.model_validate(_m(network={"search": "web"}))


def test_gpt_researcher_searches_through_haskap_and_its_plugin_posts_to_the_service(
        tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    from harness.entries import registry

    e = registry.entries()["gpt-researcher"]
    assert e.manifest.network.search == "haskap" and not e.manifest.network.hosted_search
    assert e.manifest.controls["search"] == "recorded"
    shim = Path(e.adapter_dir) / "shim"
    eps = (shim / "haskap_gptr_retriever-1.0.dist-info" / "entry_points.txt").read_text(encoding="utf-8")
    assert "haskap = haskap_gptr_retriever:HaskapSearch" in eps
    spec = importlib.util.spec_from_file_location("haskap_gptr_retriever_t",
                                                  shim / "haskap_gptr_retriever.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with proxy.Proxy({}, log_path=tmp_path / "proxy.jsonl", generations={}) as p:
        monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
            FakeBackend(search_service.counter_of(state)), ""))
        token, _gid, _ = search_service.mint(p.state, "gpt-researcher", "claude-code", "c", 60)
        notes = tmp_path / "notes.jsonl"
        monkeypatch.setenv("HASKAP_SEARCH_URL", p.base_url + search_service.PATH)
        monkeypatch.setenv("HASKAP_SEARCH_TOKEN", token)
        monkeypatch.setenv("HASKAP_SEARCH_NOTES", str(notes))
        got = mod.HaskapSearch("haskap hardiness", query_domains=["wikipedia.org"]).search(2)
    assert mod.HaskapSearch.requires_scraping is False
    assert [g["url"] for g in got] == ["https://en.wikipedia.org/wiki/Haskap",
                                       "https://example.org/haskap"]
    assert "hardy to -46 C" in got[0]["raw_content"] and got[0]["href"] == got[0]["url"]
    note = json.loads(notes.read_text(encoding="utf-8").splitlines()[0])
    assert note["query"] == "haskap hardiness site:wikipedia.org" and len(note["results"]) == 2
    monkeypatch.delenv("HASKAP_SEARCH_TOKEN")
    assert mod.HaskapSearch("q").search() == []


def test_the_support_matrix_says_where_an_entry_can_search(monkeypatch):
    from harness.entries import registry
    from harness.ui import entries_routes

    plan = SimpleNamespace(name="Claude subscription search (Claude Code WebSearch)")
    monkeypatch.setattr(search_service, "route_for", lambda route, rts=None: (
        (plan, "") if route == "claude-code" else (None, "no search connection can be used")))
    m = registry.entries()["gpt-researcher"].manifest
    rows = {s["id"]: s["search"] for s in entries_routes.support_of(m)}
    assert rows["claude_sub"]["works"] and "Claude Code WebSearch" in rows["claude_sub"]["how"]
    assert "each search recorded" in rows["claude_sub"]["how"]
    assert "limit" not in rows["claude_sub"]["how"]
    assert not rows["api_key"]["works"] and "No search connection" in rows["api_key"]["how"]
    # An entry that does not search says nothing of search.
    m2 = registry.entries()["gitleaks"].manifest
    assert all(s.get("search") is None for s in entries_routes.support_of(m2))
    hosted = SimpleNamespace(network=SimpleNamespace(search="none", hosted_search=True))
    assert entries_routes.search_of(hosted, "api_key")["works"]
    assert not entries_routes.search_of(hosted, "claude_sub")["works"]


def test_a_search_request_with_a_bad_length_or_deep_json_is_refused_not_dropped(
        tmp_path, monkeypatch):
    runs = tmp_path / "runs" / "r-2"
    with proxy.Proxy({}, log_path=runs / "proxy.jsonl", run_id="r-2", generations={}) as p:
        monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
            FakeBackend(search_service.counter_of(state)), ""))
        token, _gid, why = search_service.mint(p.state, "gpt-researcher", "claude-code",
                                               "call-2", 600)
        assert token and not why
        deep = b"[" * 8000 + b"]" * 8000
        for body, length in ((deep, None), (b'{"query": "q"}', "abc")):
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            if length:
                headers["Content-Length"] = length
            req = urllib.request.Request(p.base_url + search_service.PATH, data=body,
                                         method="POST", headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    status = r.status
            except urllib.error.HTTPError as e:
                status = e.code
            assert status == 400
