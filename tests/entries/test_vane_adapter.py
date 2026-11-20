# tests/entries/test_vane_adapter.py
# Purpose: Checks Vane (an answer engine like Perplexity) as a catalog entry: its manifest
#   (pinned, every connection, Haskap's search, recorded), its install (the adapter's lock
#   beside the project's own package.json byte for byte, the build's settings and the native
#   binding placed after npm ci, never over a file it installed), Haskap's search in the shape
#   of a SearxNG instance (through a real Proxy: one search recorded, the grant in its path never
#   recorded, a grant that is not a search grant refused), the runner (Vane's config names only
#   Haskap's proxy and the run's grant, never a provider key; no web search is refused before
#   anything starts; an Anthropic key is given the proxy as any other) and how a run ends (an answer with no source, or citing
#   what no search returned, is failed). The jailed run against a scripted model is run where
#   the entry is installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest

from harness.entries import install, manifest, registry, search_service, support
from harness.entries.contract import OutputFile
from harness.runtime import proxy
from tests.entries.test_entry_search import FakeBackend

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "adapters" / "vane_adapter"
EIGHT = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub",
         "copilot_sub")


def _runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("vane_runner", ADAPTER / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_its_manifest_pins_it_and_it_works_on_every_connection():
    m = registry.load_one("vane").manifest
    assert m.upstream.licence == "MIT" and m.upstream.tag == "v1.12.1"
    assert m.upstream.commit == "3b8d8be6761949cf9034d6b3d9ec82a78115cb81"
    assert m.network.search == "haskap" and m.controls["search"] == "recorded"
    assert m.controls["risky_commands"] == "no-commands"
    assert [o.kind for o in m.entry_points[0].outputs] == ["report", "data"]
    for c in EIGHT:
        assert support.adapter_refusal(m, c, "local") == "", c
    assert "vane" in registry.listed()
    record = json.loads((ROOT / "catalog_upstream" / "vane" / ".haskap-upstream.json")
                        .read_text())
    assert record["commit"] == m.upstream.commit and record["licence"] == "MIT"


def test_the_adapter_keeps_the_projects_package_json_and_locks_a_patched_next():
    up = ROOT / "catalog_upstream" / "vane" / "package.json"
    if up.is_file():
        # Its own package.json, byte for byte: only the lock is the adapter's.
        assert (ADAPTER / "package.json").read_bytes() == up.read_bytes()
    lock = json.loads((ADAPTER / "package-lock.json").read_text())
    pkgs = lock["packages"]
    assert pkgs["node_modules/next"]["version"] == "16.0.11"
    assert json.loads((ADAPTER / "package.json").read_text())["dependencies"]["next"] == "^16.0.7"
    assert all(v.get("integrity") for k, v in pkgs.items() if k and not v.get("link"))


def test_its_build_settings_and_its_binding_are_part_of_the_pin():
    m = registry.load_one("vane").manifest
    assert m.install.build == ("build",) and m.install.node == "22.23.4"
    assert set(m.install.build_env) == {"NEXT_TELEMETRY_DISABLED",
                                        "NEXT_FONT_GOOGLE_MOCKED_RESPONSES"}
    after = [d for d in m.install.data if d.after_packages]
    assert len(after) == 1 and after[0].to == "node_modules/better-sqlite3"
    e = registry.load_one("vane")
    pin = install.lock_sha256(e)
    moved = e.manifest.model_copy(update={"install": e.manifest.install.model_copy(
        update={"build_env": {"NEXT_TELEMETRY_DISABLED": "0"}})})
    assert install.lock_sha256(SimpleNamespace(manifest=moved, adapter_dir=e.adapter_dir,
                                               source_dir=e.source_dir)) != pin


def _install(**kw) -> dict:
    base = {"method": "npm-ci", "lockfile": "package-lock.json", "node": "22.23.4",
            "build": ["build"]}
    return {**base, **kw}


def test_a_build_setting_that_would_change_where_programs_come_from_is_refused():
    for name in ("PATH", "NODE_OPTIONS", "LD_PRELOAD", "HOME", "npm_config_registry"):
        with pytest.raises(ValueError):
            manifest.Install(**_install(build_env={name: "x"}))
    with pytest.raises(ValueError):                      # only with a build
        manifest.Install(method="npm-ci", lockfile="package-lock.json",
                         build_env={"NEXT_TELEMETRY_DISABLED": "1"})
    ok = manifest.Install(**_install(build_env={"NEXT_TELEMETRY_DISABLED": "1"}))
    assert ok.build_env == {"NEXT_TELEMETRY_DISABLED": "1"}


def test_a_file_placed_after_npm_ci_goes_only_into_one_packages_folder():
    d = {"url": "https://example.org/b.tar.gz", "sha256": "0" * 64, "unpack": "tar.gz"}
    manifest.Install(**_install(data=[{**d, "to": "node_modules/x", "after_packages": True}]))
    for bad in ("node_modules", "lib/x"):
        with pytest.raises(ValueError):
            manifest.Install(**_install(data=[{**d, "to": bad, "after_packages": True}]))
    with pytest.raises(ValueError):                      # not without a build
        manifest.Install(method="npm-ci", lockfile="package-lock.json",
                         data=[{**d, "to": "node_modules/x", "after_packages": True}])
    with pytest.raises(ValueError):                      # an ordinary data file: never there
        manifest.Install(**_install(data=[{**d, "to": "node_modules/x"}]))


def test_a_file_placed_after_npm_ci_never_replaces_one_it_installed(tmp_path, monkeypatch):
    import tarfile

    src = tmp_path / "b"
    (src / "build" / "Release").mkdir(parents=True)
    (src / "build" / "Release" / "x.node").write_bytes(b"binding")
    (src / "package.json").write_text("{}")
    arc = tmp_path / "b.tar.gz"
    with tarfile.open(arc, "w:gz") as t:
        t.add(src / "build", arcname="build")
    work = tmp_path / "work"
    (work / "node_modules" / "x").mkdir(parents=True)
    d = manifest.Download(url="https://example.org/b.tar.gz", sha256="0" * 64,
                          unpack="tar.gz", to="node_modules/x", after_packages=True)
    e = SimpleNamespace(manifest=SimpleNamespace(name="X", install=SimpleNamespace(data=(d,))))
    monkeypatch.setattr(install, "_stored", lambda *a, **k: arc)
    install._place_after_packages(e, work, tmp_path / "t")
    assert (work / "node_modules/x/build/Release/x.node").read_bytes() == b"binding"
    with pytest.raises(install.InstallError, match="would replace"):
        install._place_after_packages(e, work, tmp_path / "t2")


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_haskaps_search_answers_in_searxngs_shape_and_records_each_search(tmp_path,
                                                                          monkeypatch):
    runs = tmp_path / "runs" / "r-1"
    with proxy.Proxy({}, log_path=runs / "proxy.jsonl", run_id="r-1", generations={}) as p:
        monkeypatch.setattr(search_service, "backend_for", lambda state, route: (
            FakeBackend(search_service.counter_of(state)), ""))
        token, _gid, why = search_service.mint(p.state, "vane", "claude-code", "call-1", 600)
        assert token and not why
        face = p.base_url + search_service.SEARXNG_PATH
        status, doc = _get(face + token + "/search?format=json&q=haskap+hardiness"
                           "&engines=arxiv")
        assert status == 200, doc
        assert doc["query"] == "haskap hardiness" and doc["number_of_results"] == 2
        assert doc["results"][0] == {"title": "Haskap - Wikipedia",
                                     "url": "https://en.wikipedia.org/wiki/Haskap",
                                     "content": "Lonicera caerulea is hardy to -46 C.",
                                     "engine": "haskap"}
        assert doc["suggestions"] == [] and "untrusted" in doc["note"]
        # Only a search grant; only this path; anything else the proxy does not GET.
        model_token, _ = p.state.mint(role="entry:x", entry_id="x", ttl=60, adapter="openai")
        assert _get(face + model_token + "/search?q=x")[0] == 403
        assert _get(face + token + "/other?q=x")[0] == 403
        assert _get(p.base_url + "/chat/completions")[0] == 404
        assert _get(face + token + "/search?q=")[0] == 400
    rows = search_service.searches(runs)
    assert rows[0]["status"] == "searched" and rows[0]["entry_id"] == "vane"
    assert rows[0]["searxng"] == {"engines": "arxiv"}
    assert rows[0]["results"][1]["url"] == "https://example.org/haskap"
    logged = (runs / "proxy.jsonl").read_text() + (runs / search_service.LOG).read_text()
    assert token not in logged            # the grant in the path is never recorded


def _ctx(tmp_path, *, model="openai/gpt-4.1-mini", connection="api_key", search="hx-s"):
    e = registry.load_one("vane")
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text("How hardy is the haskap berry?\n")
    return SimpleNamespace(entry=e, entry_point=e.manifest.entry_points[0],
                           install_dir=tmp_path / "install", workspace=tmp_path / "ws",
                           outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
                           inputs={"task": task}, connection=connection, model=model,
                           proxy_port=4321, proxy_token="hx-grant", search_token=search,
                           search_refusal="" if search else "no plan can search now")


def test_its_config_names_only_haskaps_proxy_and_the_runs_grant(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-never-appear")
    r = _runner()
    plan = r.RUNNER.prepare(_ctx(tmp_path))
    cfg = json.loads((tmp_path / "scratch/vane/data/config.json").read_text())
    assert cfg["setupComplete"] is True
    [prov] = cfg["modelProviders"]
    assert prov["type"] == "openai" and prov["id"] == "haskap"
    assert prov["config"] == {"apiKey": "hx-grant", "baseURL": "http://127.0.0.1:4321"}
    assert prov["chatModels"] == [{"key": "gpt-4.1-mini", "name": "gpt-4.1-mini"}]
    # Its SearxNG is the in-jail relay; Haskap's search (with the search grant) is the relay's.
    assert cfg["search"]["searxngURL"] == f"http://127.0.0.1:{r.RELAY_PORT}"
    assert plan.env["HASKAP_SEARXNG"] == ("http://127.0.0.1:4321" + search_service.SEARXNG_PATH
                                          + "hx-s")
    assert "sk-should-never-appear" not in json.dumps([cfg, plan.env])
    assert plan.argv[1].endswith("ask.mjs") and plan.env["VANE_MODE"] == "speed"


def test_no_web_search_is_refused_and_an_anthropic_key_works(tmp_path):
    r = _runner()
    with pytest.raises(ValueError, match="no web search"):
        r.RUNNER.prepare(_ctx(tmp_path, search=""))
    # On an Anthropic API key its OpenAI provider is given the proxy as on any other: the
    # proxy sends its Chat Completions to Anthropic as Messages (harness.providers
    # .chat_messages).
    plan = r.RUNNER.prepare(_ctx(tmp_path, model="anthropic/claude-haiku-5-5"))
    cfg = json.loads((tmp_path / "scratch" / "vane" / "data" / "config.json").read_text())
    assert cfg["modelProviders"][0]["type"] == "openai"
    assert cfg["modelProviders"][0]["chatModels"] == [{"key": "claude-haiku-5-5",
                                                      "name": "claude-haiku-5-5"}]
    assert plan.env["VANE_MODEL"] == "claude-haiku-5-5"
    # On the Claude plan it is re-hosted, and its Chat Completions are answered there.
    r.RUNNER.prepare(_ctx(tmp_path, model="claude-code/claude-haiku-5-5",
                          connection="claude_sub"))


def test_the_task_chooses_its_mode_sources_and_instructions(tmp_path):
    r = _runner()
    ctx = _ctx(tmp_path)
    ctx.inputs["task"].write_text("mode: quality\nsources: web, academic, web\n"
                                  "instructions: Answer in French.\nHow hardy is haskap?\n")
    plan = r.RUNNER.prepare(ctx)
    assert (plan.env["VANE_MODE"], plan.env["VANE_SOURCES"]) == ("quality", "web,academic")
    assert plan.env["VANE_INSTRUCTIONS"] == "Answer in French."
    assert (tmp_path / "scratch" / "question.txt").read_text() == "How hardy is haskap?\n"
    # By default, its API's own: speed and the web, no instructions.
    q, s = r.read_task("How hardy is haskap?")
    assert (q, s) == ("How hardy is haskap?", {"mode": "speed", "sources": ["web"],
                                                "instructions": ""})
    for bad in ("mode: turbo\nq", "sources: video\nq"):
        with pytest.raises(ValueError, match="Vane's"):
            r.read_task(bad)
    # Its widgets and page reading reach the public web through Haskap's way out.
    m = registry.load_one("vane").manifest
    assert m.network.web == "public" and m.network.search == "haskap"


def _ended(tmp_path, answer, sources, searched):
    r = _runner()
    ctx = _ctx(tmp_path)
    (ctx.scratch / r.SEARCH_NOTES).write_text(
        json.dumps({"query": "q", "status": 200, "results": searched}) + "\n")
    out = ctx.outputs_dir / "answer.json"
    out.write_text(json.dumps({"question": "q", "answer": answer, "sources": sources}))
    outputs = (OutputFile(name="sources", kind="data", path=out, sha256=""),)
    return r.RUNNER.interpret(ctx, 0, outputs, ())


def test_an_answer_must_cite_what_its_searches_returned(tmp_path):
    src = [{"n": 1, "title": "Haskap", "url": "https://en.wikipedia.org/wiki/Haskap"},
           {"n": 2, "title": "Growing", "url": "https://example.org/haskap"}]
    found = [s["url"] for s in src]
    ok = _ended(tmp_path, "It is a honeysuckle [1]. Hardy to -46 C [2].", src, found)
    assert ok.status == "completed" and "2 of its 2 sources" in ok.detail
    none = _ended(tmp_path, "It is a honeysuckle.", [], found)
    assert none.status == "failed" and "without a source" in none.detail
    made_up = _ended(tmp_path, "It is a honeysuckle [1].",
                     [{"n": 1, "title": "x", "url": "https://elsewhere.example/x"}], found)
    assert made_up.status == "failed" and "did not return" in made_up.detail
    beyond = _ended(tmp_path, "It is a honeysuckle [3].", src, found)
    assert beyond.status == "failed" and any("[3]" in p for p in beyond.problems)


# ------------------------------------------------------------------ the jailed run

TOKEN = "hx-search-grant-test"


def _chunk(delta, finish=None):
    return {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


# The run's proxy, scripted: Chat Completions as Vane's steps ask (its classifier's JSON, its
# researcher's tool calls, its writer's cited answer) and Haskap's SearxNG-shaped search.
class Scripted(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []

    def log_message(self, *a):
        pass

    def _send(self, status, body, ctype="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlsplit(self.path)
        Scripted.seen.append({"get": u.path})
        if u.path != f"{search_service.SEARXNG_PATH}{TOKEN}/search":
            return self._send(403, b"{}")
        q = parse_qs(u.query).get("q", [""])[0]
        self._send(200, json.dumps({"query": q, "results": [
            {"title": "Haskap - Wikipedia", "url": "https://en.wikipedia.org/wiki/Haskap",
             "content": "Haskap (Lonicera caerulea) is a honeysuckle with edible berries."},
            {"title": "Growing haskap", "url": "https://example.org/haskap",
             "content": "Haskap is hardy to about -46 C."}], "suggestions": []}).encode())

    def do_POST(self):
        doc = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        Scripted.seen.append({"post": self.path, "auth": self.headers.get("Authorization"),
                              "model": doc.get("model")})
        if doc.get("response_format"):
            content = json.dumps({"classification": dict.fromkeys(
                ("skipSearch", "personalSearch", "academicSearch", "discussionSearch",
                 "showWeatherWidget", "showStockWidget", "showCalculationWidget"), False),
                "standaloneFollowUp": "How hardy is haskap?"})
            return self._send(200, json.dumps({
                "id": "x", "object": "chat.completion", "created": 0, "model": "m",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": content}}]}).encode())
        if doc.get("tools"):
            searched = any(m.get("role") == "tool" for m in doc.get("messages") or [])
            fn = ({"name": "done", "arguments": "{}"} if searched else
                  {"name": "web_search", "arguments": json.dumps(
                      {"type": "web_search", "queries": ["haskap hardiness"]})})
            chunks = [_chunk({"role": "assistant", "tool_calls": [
                {"index": 0, "id": "c", "type": "function", "function": fn}]}),
                _chunk({}, "tool_calls")]
        else:
            chunks = [_chunk({"role": "assistant", "content": "Haskap is a honeysuckle [1]. "}),
                      _chunk({"content": "It is hardy to about -46 C [2]."}), _chunk({}, "stop")]
        body = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks)
        self._send(200, body + b"data: [DONE]\n\n", "text/event-stream")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.entries().get("vane")
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="Vane is not installed here, or no sandbox")
def test_it_runs_jailed_and_answers_with_cited_sources_from_haskaps_search(tmp_path,
                                                                           monkeypatch):
    from harness.entries import broker
    from harness.entries import run as entry_run
    from tests.entries.test_gpt_researcher_adapter import Checker

    Scripted.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **k: (TOKEN, "g-search", ""))
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("How cold-hardy is the haskap berry?\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxv-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        out = entry_run.run_entry(
            "vane", "ask", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert out.status == "completed", out
    doc = json.loads(next(o for o in out.outputs if o.name == "sources").path.read_text())
    assert doc["answer"].endswith("[2].") and [s["n"] for s in doc["sources"]] == [1, 2]
    # Only its model, through the relay with the grant token, and Haskap's search.
    posts = [s for s in Scripted.seen if "post" in s]
    assert posts and all(s["post"] == "/chat/completions" for s in posts)
    assert all(s["auth"] == "Bearer " + s["auth"].split()[-1] and
               s["auth"].split()[-1].startswith("hx-") for s in posts)
    assert [s["get"] for s in Scripted.seen if "get" in s] == [
        f"{search_service.SEARXNG_PATH}{TOKEN}/search"]
