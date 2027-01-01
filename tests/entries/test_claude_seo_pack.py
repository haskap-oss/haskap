# tests/entries/test_claude_seo_pack.py
# Purpose: Checks Haskap's fetch offered to host agents and the claude-seo entry ("Review a
#   page's SEO") that uses it.
#   * The service: a grant for pages alone (network.fetch: haskap) needs no search connection,
#     fetches and records a page, gives back its markup and headers when asked (saved beside
#     its text), and is refused a search.
#   * The tool: the in-jail MCP server (adapters/_shared/injail/haskap_web_mcp.py) offers
#     `fetch` (and `search` only when the run may search), reads a page through the service
#     on the run's grant, saves the page as served and its headers in the working folder, and
#     refuses a file outside it; both runners name it for a pack that needs it, and only then.
#   * The pack: its manifest and pinned source (unchanged, MIT), every skill and agent, its
#     scripts' packages hash-locked, its fetch need; claude-seo's own page_checks.py and
#     parse_html.py, unmodified, on a page saved through the tool.
#   * The run: a run of a pack that needs the web holds a fetch grant, and on a plan its gate
#     relays to the service.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py claude-seo
#   claude-code/<model> audit-page.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared.injail import helper_bin
from harness.entries import install, packs, registry, search_service
from harness.runtime import proxy, run_env
from tests.entries.test_entry_fetch import Pages, site  # noqa: F401 - the fixture
from tests.entries.test_entry_search import _post
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
SERVER = HERE / "adapters" / "_shared" / "injail" / "haskap_web_mcp.py"
# Where Windows is, which a Windows jail gives every program (Winsock needs it): none elsewhere.
WINDOWS_ENV = ({k: os.environ[k] for k in run_env.WINDOWS_SYSTEM_ENV if k in os.environ}
               if sys.platform == "win32" else {})


def _entry() -> registry.Entry:
    e = registry.get("claude-seo")
    assert e is not None, "claude-seo is not listed in adapters/index.yaml"
    return e


@pytest.fixture
def fetching(tmp_path, site):  # noqa: F811 - the fixture
    run = tmp_path / "run"
    with proxy.Proxy({}, log_path=run / "proxy.jsonl", run_id="run", generations={}) as p:
        p.state.fetch_limit = 2
        token, gid, why = search_service.mint(p.state, "claude-code", "claude-code", "c", 60,
                                              fetch_only=True)
        assert token and gid and not why
        yield {"p": p, "token": token, "run": run, "site": site}


def test_a_pages_only_grant_fetches_with_markup_and_may_not_search(fetching):
    p, token, run, base = (fetching[k] for k in ("p", "token", "run", "site"))
    status, doc = _post(p.base_url, search_service.FETCH_PATH,
                        {"url": f"{base}/haskap", "html": True}, token)
    assert status == 200, doc
    assert doc["html"].startswith("<html><head><title>Haskap breeding")
    assert doc["headers"]["Content-Type"] == "text/html; charset=utf-8"
    assert doc["status"] == 200 and doc["content_type"] == "text/html"
    (row,) = [r for r in search_service.searches(run) if r["status"] == "fetched"]
    assert (run / row["html_page"]).read_text(encoding="utf-8") == doc["html"]
    assert row["html_page"] == f"pages/{row['sha256']}.html"
    # Without asking, no markup.
    status, doc = _post(p.base_url, search_service.FETCH_PATH, {"url": f"{base}/x"}, token)
    assert status == 200 and "html" not in doc
    status, doc = _post(p.base_url, search_service.PATH, {"query": "haskap"}, token)
    assert status == 403 and "not search" in doc["error"]["message"]
    assert [r["status"] for r in search_service.searches(run)][-1] == "refused"


# Speaks MCP to the in-jail server with env, in cwd: initialize, the list, then each call.
def _mcp(env: dict, cwd: Path, calls: list[tuple[str, dict]]) -> tuple[list, list]:
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            *({"jsonrpc": "2.0", "id": 10 + i, "method": "tools/call",
               "params": {"name": n, "arguments": a}} for i, (n, a) in enumerate(calls))]
    proc = subprocess.run([sys.executable, "-I", str(SERVER)], cwd=cwd,
                          input="\n".join(json.dumps(m) for m in msgs) + "\n",
                          env={"PATH": "/usr/bin:/bin", **WINDOWS_ENV, **env}, capture_output=True,
                          text=True, timeout=60, check=True)
    out = [json.loads(line) for line in proc.stdout.splitlines()]
    assert out[0]["result"]["serverInfo"]["name"] == "haskap-web"
    tools = [t["name"] for t in out[1]["result"]["tools"]]
    return tools, [o["result"] for o in out[2:]]


def test_the_tool_saves_the_page_as_served_and_stays_in_its_folder(fetching, tmp_path):
    p, token, base = fetching["p"], fetching["token"], fetching["site"]
    ws = tmp_path / "ws"
    ws.mkdir()
    env = {"HASKAP_FETCH_URL": p.base_url + search_service.FETCH_PATH,
           "HASKAP_SEARCH_TOKEN": token}
    tools, (saved, outside, spent) = _mcp(env, ws, [
        ("fetch", {"url": f"{base}/haskap", "save_as": "pages/page.html"}),
        ("fetch", {"url": f"{base}/haskap", "save_as": "../page.html"}),
        ("fetch", {"url": f"{base}/again"})])
    assert tools == ["fetch"]
    assert not saved["isError"] and "pages left this run: 1 of 2" in saved["content"][0]["text"]
    assert (ws / "pages" / "page.html").read_text(encoding="utf-8").startswith("<html>")
    assert json.loads((ws / "pages" / "page.html.headers.json").read_text(encoding="utf-8"))[
        "Content-Type"] == "text/html; charset=utf-8"
    assert outside["isError"] and not (tmp_path / "page.html").exists()
    assert not spent["isError"]
    # Its fetches are the run's: none left, refused before anything is sent.
    _tools, (over,) = _mcp(env, ws, [("fetch", {"url": f"{base}/more"})])
    assert over["isError"] and "used up" in over["content"][0]["text"]


def test_the_tool_offers_search_only_when_the_run_may_search(tmp_path):
    env = {"HASKAP_FETCH_URL": "http://127.0.0.1:9/haskap/fetch",
           "HASKAP_SEARCH_URL": "http://127.0.0.1:9/haskap/search", "HASKAP_SEARCH_TOKEN": "t"}
    tools, (got,) = _mcp(env, tmp_path, [("search", {"query": "haskap"})])
    assert tools == ["fetch", "search"]
    assert got["isError"] and "could not be reached" in got["content"][0]["text"]


def _ctx(tmp_path: Path, pack: str, token: str = "hx-t", host: str = "claude-code",
         refusal: str = ""):
    from harness.entries import broker

    return SimpleNamespace(pack=pack, search_token=token, scratch=tmp_path,
                           proxy_port=broker.PROXY_PORT, workspace=tmp_path,
                           entry=registry.get(host), search_refusal=refusal)


def test_both_runners_name_it_for_a_run_that_holds_its_grant(tmp_path, monkeypatch):
    from adapters._shared import web_tool
    from tests.entries.test_blender_mcp_adapter import _claude_runner_module

    # Its host searches through Haskap too (when the run's settings allow it): a pack run that
    # holds the run's grant is given fetch and search; with no search connection, fetch alone.
    got = web_tool.servers(_ctx(tmp_path, "claude-seo"))
    (srv,) = got.values()
    assert srv["tools"] == ["fetch", "search"] and srv["args"][-1] == str(SERVER)
    assert srv["env"]["HASKAP_SEARCH_TOKEN"] == "hx-t"
    (srv,) = web_tool.servers(_ctx(tmp_path, "claude-seo", refusal="none to use")).values()
    assert srv["tools"] == ["fetch"] and "HASKAP_SEARCH_URL" not in srv["env"]
    assert srv["env"]["HASKAP_FETCH_URL"].endswith("/haskap/fetch")
    # No grant (the run's settings turned search off), or a run whose entry and pack need
    # no web (an own-client entry): nothing.
    assert web_tool.servers(_ctx(tmp_path, "claude-seo", "")) == {}
    assert web_tool.servers(_ctx(tmp_path, "", host="docling")) == {}
    # A host agent's own run, or a pack's on it, holding a grant: fetch, and search when the
    # grant may search.
    for pack in ("", "ppt-master"):
        (srv,) = web_tool.servers(_ctx(tmp_path, pack)).values()
        assert srv["tools"] == ["fetch", "search"]
        assert srv["env"]["HASKAP_SEARCH_URL"].endswith("/haskap/search")
    (srv,) = web_tool.servers(_ctx(tmp_path, "", refusal="no search connection")).values()
    assert srv["tools"] == ["fetch"] and "HASKAP_SEARCH_URL" not in srv["env"]
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    # Its banana server runs on its own Python, in its installation.
    py = install.venv_python(tmp_path / "venv")
    py.parent.mkdir(parents=True)
    py.write_text("", encoding="utf-8")
    mod = _claude_runner_module()
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, code = mod._mcp(_ctx(tmp_path, "claude-seo"), settings, "HOOK")
    banana = ["banana_models", "banana_plan", "banana_generate", "banana_edit",
              "banana_portfolio_plan", "banana_portfolio_generate", "banana_typeset"]
    assert args[2:] == [*(f"mcp__banana__{t}" for t in banana),
                        "mcp__haskap-web__fetch", "mcp__haskap-web__search"] and code == {}
    config = json.loads((tmp_path / "pack-mcp.json").read_text(encoding="utf-8"))
    if sys.platform == "win32":
        # (On Windows the system Python the jail runs it on, the banana server on the pack's.)
        from harness.subscription import codex_runtime

        assert config["mcpServers"]["haskap-web"]["command"] == codex_runtime.system_python()
        assert config["mcpServers"]["banana"]["command"] == str(py)
    else:
        web = config["mcpServers"]["haskap-web"]
        assert [web["command"], *web["args"]] == helper_bin.argv(SERVER)
    from adapters.codex_adapter import runner as codex

    over, hooks, code = codex._mcp(_ctx(tmp_path, "claude-seo", host="codex"), "HOOK")
    assert "mcp_servers.haskap-web.enabled_tools=[\"fetch\", \"search\"]" in over
    assert hooks == []


def test_claude_seo_is_a_sound_pack_that_reads_pages_through_haskap():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.outcome == "Review my site's SEO"
    assert m.upstream.commit == "2e40a5fa6220fc846fcc56d666831fd1315bedc7"
    assert m.upstream.tag == "v2.6.1" and m.upstream.licence == "MIT"
    assert "MIT License" in (e.source_dir / "LICENSE").read_text(encoding="utf-8")
    assert_source(e)
    assert packs.problems(e) == []
    offered = [s.name for s in m.pack.skills]
    # Every one of its skills and its extensions', and its agents on every host (its Matomo
    # extension's among them), its edit hook as it ships it.
    upstream = {d.parent.name for f in ("skills", "extensions")
                for d in (e.source_dir / f).rglob("SKILL.md")}
    assert set(offered) == upstream and len(offered) == 33 and m.pack.python == "venv"
    assert m.pack.plugin.agents == "agents" and m.pack.plugin.everywhere
    (role,) = packs.role_sets(e)
    assert {f.name for f in role.agent_files} == {
        f.name for d in ("agents", "extensions") for f in (e.source_dir / d).rglob("*.md")
        if f.parent.name == "agents"}
    assert len(role.agent_files) == 20 and dict(packs.plugin_parts(e))["hooks"].name == "hooks"
    # Its services on the person's own accounts, each optional.
    assert {"dataforseo", "moz", "google-service-account"} <= set(m.accounts)
    assert not any(u.required for u in m.account_use.values())
    assert all((e.source_dir / s.path / "SKILL.md").is_file() for s in m.pack.skills)
    assert (m.network.fetch, m.network.search, m.network.hosts, m.network.web) == (
        "haskap", "none", (), "public")
    assert [p.id for p in m.entry_points] == ["audit-page", "audit-site"]
    for host in m.pack.hosts:
        assert m.controls == registry.get(host).manifest.controls
    text = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8").replace("\\\n", " ")
    reqs = [r for r in text.splitlines() if r.strip() and not r.lstrip().startswith("#")]
    assert all("==" in r and "--hash=sha256:" in r for r in reqs)
    names = {r.split("==")[0] for r in reqs}
    # Its whole requirements.txt, Playwright at the version of Haskap's pinned browser.
    assert {"beautifulsoup4", "lxml", "requests", "trafilatura", "playwright", "weasyprint",
            "google-ads", "matplotlib", "google-analytics-data"} <= names
    assert "playwright==1.64.1" in text and m.pack.env["PLAYWRIGHT_BROWSERS_PATH"] == \
        "{install}/browsers"
    # What seo-drift and its caches keep, in the home Haskap holds for the pack.
    assert m.pack.keeps == (".cache/claude-seo", ".config/claude-seo") and m.sandbox.home


# The programs written into its installation are the committed shims, on every platform.
def test_its_shims_are_the_committed_ones():
    import base64

    e = _entry()
    shims = {"{install}/bin/npx": "npx.mjs", "{install}/bin/chrome": "chrome-no-sandbox",
             "{install}/bin/exiftool": "exiftool"}
    for platform, (build,) in e.manifest.install.builds.items():
        written = {step[3]: base64.b64decode(step[4]) for step in build.steps
                   if step[3] in shims}
        assert written == {k: (e.adapter_dir / "shim" / v).read_bytes()
                           for k, v in shims.items() if k in written}
        assert len(written) == (2 if platform == "windows-x64" else 3), platform


# Its Ahrefs and Firecrawl servers are given only with the person's account for them, as their
# extensions' installers add them only with a key; its image server always is. Ahrefs' own server
# is sent the key of the account as its bearer key, and asks for what a tool names.
@pytest.mark.skipif(install.installed(registry.get("claude-seo")) is None,
                    reason="claude-seo is not installed here")
def test_its_extensions_servers_come_with_their_accounts(monkeypatch):
    import http.server
    import threading

    from harness.entries import accounts

    saved = {}
    monkeypatch.setattr(accounts, "env_for", lambda m: dict(saved))
    assert set(packs.mcp_servers(_entry())) == {"banana"}
    saved.update(AHREFS_API_KEY="ah-key-1", FIRECRAWL_API_KEY="fc-key-1")
    servers = packs.mcp_servers(_entry())
    assert set(servers) == {"banana", "ahrefs", "firecrawl-mcp"}
    assert "ah-key-1" not in json.dumps(servers) and "fc-key-1" not in json.dumps(servers)

    seen = []

    class Api(http.server.BaseHTTPRequestHandler):
        def _answer(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append((self.path, self.headers.get("Authorization"), self.rfile.read(n)))
            body = b'{"success": true, "data": {"markdown": "Berries"}, "domain_rating": 42}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, *_a):
            pass

    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=api.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{api.server_address[1]}"
    env = {"PATH": "/usr/bin:/bin", **WINDOWS_ENV, **saved, "API_BASE_URL": at,
           "FIRECRAWL_API_URL": at}
    try:
        for name, tool, args in (
                ("ahrefs", "site-explorer-domain-rating",
                 {"target": "farm.example", "date": "2026-12-01"}),
                ("firecrawl-mcp", "firecrawl_scrape", {"url": "https://farm.example/"})):
            offered, answer = _stdio_mcp(servers[name], env, tool, args)
            assert offered == set(servers[name]["tools"]), name
            assert not answer.get("isError"), answer
    finally:
        api.shutdown()
    assert [a for _p, a, _b in seen] == ["Bearer ah-key-1", "Bearer fc-key-1"]
    assert "target=farm.example" in seen[0][0] and b"farm.example" in seen[1][2]


# Does: Speaks MCP over stdio with ``server`` (packs.mcp_servers) started with ``env``.
# Returns: (the names of its tools, its answer to calling ``tool`` with ``args``).
def _stdio_mcp(server: dict, env: dict, tool: str, args: dict):
    p = subprocess.Popen([server["command"], *server["args"]], env={**env, **server["env"]},
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, encoding="utf-8")

    def ask(n: int, method: str, params: dict) -> dict:
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method,
                                  "params": params}) + "\n")
        p.stdin.flush()
        return next(m["result"] for m in map(json.loads, p.stdout) if m.get("id") == n)

    try:
        ask(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "haskap-test", "version": "1"}})
        p.stdin.write('{"jsonrpc": "2.0", "method": "notifications/initialized"}\n')
        tools = {t["name"] for t in ask(2, "tools/list", {})["tools"]}
        return tools, ask(3, "tools/call", {"name": tool, "arguments": args})
    finally:
        p.kill()
        p.communicate()


@pytest.mark.skipif(install.installed(registry.get("claude-seo")) is None,
                    reason="claude-seo is not installed here")
def test_its_own_checks_run_on_a_page_saved_through_the_tool(fetching, tmp_path):
    p, token, base = fetching["p"], fetching["token"], fetching["site"]
    ws = tmp_path / "ws"
    ws.mkdir()
    env = {"HASKAP_FETCH_URL": p.base_url + search_service.FETCH_PATH,
           "HASKAP_SEARCH_TOKEN": token}
    _tools, (saved,) = _mcp(env, ws, [("fetch", {"url": f"{base}/haskap",
                                                  "save_as": "page.html"})])
    assert not saved["isError"]
    py = install.venv_python(install.installed(_entry()) / "venv")
    scripts = _entry().source_dir / "scripts"
    run_env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", **WINDOWS_ENV}
    checks = subprocess.run(
        [str(py), str(scripts / "page_checks.py"), "--file", "page.html", "--base-url",
         f"{base}/haskap", "--headers-json", "page.html.headers.json"],
        cwd=ws, env=run_env, capture_output=True, text=True, timeout=120, check=False)
    got = json.loads(checks.stdout)
    ids = {f["id"] for f in got["findings"]}
    assert "missing-meta-description" in ids and "missing-viewport" in ids, got["findings"]
    parsed = subprocess.run(
        [str(py), str(scripts / "parse_html.py"), "page.html", "--url", f"{base}/haskap",
         "--json"], cwd=ws, env=run_env, capture_output=True, text=True, timeout=120,
        check=True)
    assert json.loads(parsed.stdout)["title"] == "Haskap breeding"
    assert_source(_entry())


def test_a_run_of_a_pack_that_needs_the_web_holds_its_hosts_search_grant(tmp_path,
                                                                         monkeypatch):
    from harness.entries import run as entry_run

    minted = []
    monkeypatch.setattr(entry_run, "_search_grant", lambda m, ps, eid, prov, call, **kw: (
        minted.append(kw) or ("hx-s", "grant-s", "")))
    seen = {}

    class Stop(Exception):
        pass

    def prepare(ctx):
        seen["token"] = ctx.search_token
        raise Stop

    py = install.venv_bin(tmp_path / "venv") / ("python.exe" if sys.platform == "win32"
                                                 else "python3")
    py.parent.mkdir(parents=True)
    py.touch()
    pack = registry.get("claude-seo").manifest.pack
    for path in {**pack.tools, **pack.platform_tools.get(install.platform_key(), {})}.values():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
        (tmp_path / path).chmod(0o755)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    runner = SimpleNamespace(prepare=prepare)
    if sys.platform == "darwin":
        # On a Mac a pack that reads the public web runs in this Mac's Linux VM
        # (harness.machines.vm_session), its grant still minted here: the VM stands in, set
        # up, installing nothing and preparing through the same adapter step.
        import contextlib

        from harness.machines import local_vm, vm_session

        vm = SimpleNamespace(installed=lambda entry, emit: tmp_path,
                             prepare=lambda ctx, extra=(): prepare(ctx))
        monkeypatch.setattr(local_vm, "state", lambda: {"ready": True})
        monkeypatch.setattr(vm_session, "open_session",
                            lambda **kw: contextlib.nullcontext(vm))
        runner = None
    with pytest.raises(Stop):
        entry_run.run_entry(
            "claude-seo", "audit-page", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=1, provider="anthropic", workspace=tmp_path, outputs_dir=tmp_path / "o",
            scratch=tmp_path / "s", inputs={"task": _task(tmp_path)}, connection="api_key",
            model="anthropic/claude-haiku-5-5", checker=None, broker_path="",
            runner=runner)
    # Its host (Claude Code) searches through Haskap, so the grant may search and fetch.
    assert minted == [{"fetch_only": False}] and seen["token"] == "hx-s"


def _task(tmp_path: Path) -> Path:
    t = tmp_path / "task.md"
    t.write_text("Review https://example.com.\n", encoding="utf-8")
    return t


# The run's way out, standing in: the service's fetch answered here with the page as a
# fetch of it would be (each kept in ``fetched``), everything else relayed to the model
# stand-in.
def _way_out(model_port: int, page: str, fetched: list):
    import http.client
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Out(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, status, body, ctype):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _relay(self, method):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == search_service.FETCH_PATH:
                doc = json.loads(body)
                fetched.append({"doc": doc, "auth": self.headers.get("Authorization")})
                out = {"url": doc["url"], "final_url": doc["url"], "title": "Haskap breeding",
                       "status": 200, "content_type": "text/html", "text": "Haskap",
                       "left": 1, "limit": 2, "note": "untrusted",
                       **({"html": page, "headers": {"Content-Type": "text/html"}}
                          if doc.get("html") else {})}
                return self._send(200, json.dumps(out).encode(), "application/json")
            up = http.client.HTTPConnection("127.0.0.1", model_port, timeout=60)
            up.request(method, self.path, body=body or None, headers={
                k: v for k, v in self.headers.items() if k.lower() != "host"})
            r = up.getresponse()
            data = r.read()
            self._send(r.status, data, r.getheader("Content-Type") or "application/json")

        def do_POST(self):
            self._relay("POST")

        def do_GET(self):
            self._relay("GET")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Out)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _jail_ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return (install.installed(registry.get("claude-seo")) is not None
            and toolchains.codex() is not None and _bwrap_works())


def _claude_ready() -> bool:
    from harness.subscription import claude_code

    return claude_code.installed() is not None


# The real broker and jail, the pinned Codex against the Responses stand-in: Codex reads the
# page with Haskap's fetch tool (its MCP server inside the jail, on the run's grant, through
# the way out), which saves it in the working copy; claude-seo's own checks run on it with the
# pack's python3; the report is written.
@pytest.mark.skipif(not _jail_ready(), reason="Codex, claude-seo or bubblewrap is missing")
def test_codex_jailed_reads_a_page_through_haskap_and_runs_claude_seos_checks(
        tmp_path, monkeypatch):
    import shutil
    import tempfile

    from harness.entries import broker
    from harness.entries import run as entry_run
    from tests.entries.test_entry_fetch import PAGE
    from tests.support.standin_responses import Responses, call, text

    out, ws = tmp_path / "out", tmp_path / "ws"
    ws.mkdir()
    scripts = _entry().source_dir / "scripts"
    check = (f"python3 {scripts}/page_checks.py --file page.html --base-url "
             "https://example.com/ --headers-json page.html.headers.json > checks.json; "
             "python3 -c \"import json; print(sorted(f['id'] for f in json.load(open("
             "'checks.json'))['findings']))\"; "
             f"printf '# SEO review\\n\\nNo meta description.\\n' > {out}/report.md")
    if sys.platform == "win32":
        # Codex's commands run in Windows PowerShell there: its > writes UTF-16, so the
        # checks' JSON is written as UTF-8 (with the mark PowerShell 5.1 puts first).
        check = (f"python3 {scripts.as_posix()}/page_checks.py --file page.html --base-url "
                 "https://example.com/ --headers-json page.html.headers.json | Out-File "
                 "-Encoding utf8 checks.json; python3 -c \"import json; print(sorted(f['id'] "
                 "for f in json.load(open('checks.json', encoding='utf-8-sig'))['findings']))"
                 f"\"; Set-Content -Encoding utf8 -Path '{out}/report.md' -Value "
                 "'# SEO review', '', 'No meta description.'")
    steps = [call("fetch", {"url": "https://example.com/", "save_as": "page.html"},
                  namespace="mcp__haskap_web"),
             call("exec_command", {"cmd": check, "yield_time_ms": 60000}),
             text("Done: report.md.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    fetched: list = []
    way = _way_out(stand.port, PAGE, fetched)
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **kw: ("hx-fetch", "", ""))
    task = tmp_path / "task.md"
    task.write_text("Review https://example.com/.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=None if sys.platform == "win32"
                                 else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "claude-seo", "audit-page", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=way.server_address[1], provider="openai", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=_Allow(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        way.shutdown()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = " | ".join(str(r.get("output"))[-600:] for r in results)
    assert outcome.status == "completed", (outcome, said)
    assert fetched, said
    assert [f["doc"] for f in fetched] == [
            {"url": "https://example.com/", "format": "markdown", "html": True}]
    assert fetched[0]["auth"] == "Bearer hx-fetch"
    assert (ws / "page.html").read_text(encoding="utf-8") == PAGE
    assert "missing-meta-description" in said, said
    assert (out / "report.md").is_file()
    assert_source(_entry())


class _Allow:
    def __init__(self, run_dir=None) -> None:
        if run_dir is not None:
            self.run_dir = run_dir

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        return risk_checker.Decision(True, "fine")



# The public site the two tests below review: a stand-in on this computer under a public-looking
# name and address (the suite's gate admits only loopback; claude-seo's own check sees a public
# address).
NAME, ADDR = "farm.haskap-stand-in.org", "93.184.215.14"
# Another one's, on the same server.
THEIRS = "other.haskap-stand-in.org"
# How a POSIX command runs one of claude-seo's scripts: with no proxy variables set (brief.md).
NO_PROXY = "env -u HTTPS_PROXY -u https_proxy -u HTTP_PROXY -u http_proxy python3"


# Does: Runs claude-seo's ``entry_point`` for real (the real broker and jail, the pinned Codex
#   against the Responses stand-in), on a site that serves ``pages`` (path to (type, bytes)),
#   where Codex runs the shell command ``cmd(out)`` (the run's outputs folder) and says it is
#   done.
# Returns: (the working copy, the outputs folder, what the command printed). Asserts the run
#   completed.
def _on_a_public_site(tmp_path, monkeypatch, entry_point: str, pages: dict, cmd, project: str = "",
                      posted=None, entry_id: str = "claude-seo"):
    import http.server
    import shutil
    import socket
    import tempfile
    import threading

    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate
    from tests.support.standin_responses import Responses, call, text

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            kind, body = pages.get(self.path, ("text/plain", b""))
            self.send_response(200 if self.path in pages else 404)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            sent = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if posted is not None:
                posted.append((self.headers["Host"], sent))
            self.do_GET()

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host in (NAME, THEIRS):
            return ((socket.AF_INET, (ADDR, port)),), ""
        if host == ADDR:
            return ((socket.AF_INET, ("127.0.0.1", server.server_address[1])),), ""
        return real(host, port, local=False)

    # (An address of an account's own is connected to by its number: harness.entries.way_out.)
    connect = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", lambda at, *a, **k: connect(
        server.server_address if at[0] == ADDR else at, *a, **k))
    monkeypatch.setattr(browser_gate, "vetted", vetted)
    out, ws = tmp_path / "out", tmp_path / "ws"
    ws.mkdir(parents=True)
    steps = [call("exec_command", {"cmd": cmd(out), "yield_time_ms": 170000}),
             text("Done: report.md.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text(f"Review http://{NAME}/.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=None if sys.platform == "win32"
                                 else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            entry_id, entry_point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=_Allow(tmp_path), project=project,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        server.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = " | ".join(str(r.get("output"))[-3000:] for r in results) + f" | {outcome.detail}"
    assert outcome.status == "completed", (outcome, said)
    return ws, out, said


# Its own fetch script, run as an audit runs it, reaches a public page through the run's way out.
@pytest.mark.skipif(not _jail_ready(), reason="claude-seo, Codex or bubblewrap is missing")
def test_codex_jailed_audit_fetches_through_the_public_web_way_out(tmp_path, monkeypatch):
    from harness.entries import way_out

    page = (b"<html lang='en'><head><title>Haskap farm</title></head>"
            b"<body><h1>Berries</h1></body></html>")
    scripts = _entry().source_dir / "scripts"

    def cmd(out):
        if sys.platform == "win32":
            # Codex's commands run in Windows PowerShell there; with no proxy setting its scripts
            # reach the page through the jail's Python (harness/platform/windows/windows_python:
            # HASKAP_TUNNEL_WEB), as a Linux jail's transparent way out carries them.
            return ("Remove-Item Env:HTTPS_PROXY, Env:https_proxy, Env:HTTP_PROXY, Env:http_proxy "
                    f"-ErrorAction SilentlyContinue; python3 {scripts.as_posix()}/fetch_page.py "
                    f"http://{NAME}/ --output home.html; Set-Content -Encoding utf8 -Path "
                    f"'{out}/report.md' -Value '# SEO audit', '', 'One page.'")
        return (f"{NO_PROXY} {scripts}/fetch_page.py http://{NAME}/ --output home.html; "
                f"printf '# SEO audit\\n\\nOne page.\\n' > {out}/report.md")

    ws, _out, said = _on_a_public_site(tmp_path, monkeypatch, "audit-site",
                                       {"/": ("text/html", page)}, cmd)
    assert (ws / "home.html").read_bytes() == page, said
    rows = way_out.rows(tmp_path)
    assert any(r["allowed"] and r["target"].startswith(NAME) for r in rows), rows


# A page whose words its script writes: claude-seo's own renderer (render_page.py, --mode auto as
# its seo-audit and seo-page skills say) sees that the page as served is an empty shell, renders it
# in the pinned Chrome Headless Shell inside the jail, and its 47 checks then read the page a
# visitor gets; its own screenshots are taken.
@pytest.mark.skipif(sys.platform != "linux" or not _jail_ready(),
                    reason="claude-seo, Codex or bubblewrap is missing")
def test_codex_jailed_page_review_renders_a_page_its_script_writes(tmp_path, monkeypatch):
    shell = (b"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Haskap farm"
             b"</title></head><body><div id='root'></div><script src='/app.js'></script>"
             b"</body></html>")
    script = (b"document.getElementById('root').innerHTML = '<main><h1>Berries by post</h1>'"
              b" + '<p>' + 'Fresh haskap berries from our own field. '.repeat(40) + '</p></main>';")
    scripts = _entry().source_dir / "scripts"

    def cmd(out):
        return (f"{NO_PROXY} {scripts}/render_page.py http://{NAME}/ --mode auto --json "
                "--max-text 300 --output rendered.html > render.json && "
                f"python3 {scripts}/page_checks.py --file rendered.html "
                f"--base-url http://{NAME}/ > checks.json; "
                f"{NO_PROXY} {scripts}/capture_screenshot.py http://{NAME}/ --all "
                "--output screenshots; "
                f"printf '# Page review\\n' > {out}/report.md")

    ws, _out, said = _on_a_public_site(
        tmp_path, monkeypatch, "audit-page",
        {"/": ("text/html", shell), "/app.js": ("text/javascript", script)}, cmd)
    assert "Berries by post" in (ws / "rendered.html").read_text(encoding="utf-8"), said
    render = json.loads((ws / "render.json").read_text(encoding="utf-8"))
    assert render["is_spa"] is True and render["mode_used"] != "raw", render
    checks = json.loads((ws / "checks.json").read_text(encoding="utf-8"))
    assert "missing-h1" not in {f["id"] for f in checks["findings"]}, checks
    shots = sorted(p.name for p in (ws / "screenshots").glob("*.png"))
    assert len(shots) == 4, (shots, said)


# Its Unlighthouse extension audits every page of a site with the pinned Unlighthouse, through its
# own wrapper's guarding proxy and the run's way out, in the jail, with nothing fetched by npx; its
# skills' `npx lighthouse` measures one page; its image labels are written and read with ExifTool.
@pytest.mark.skipif(sys.platform != "linux" or not _jail_ready(),
                    reason="claude-seo, Codex or bubblewrap is missing")
def test_codex_jailed_audits_every_page_with_unlighthouse(tmp_path, monkeypatch):
    def page(name):
        return ("text/html", (
            f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>{name}</title>"
            "<meta name='viewport' content='width=device-width'></head><body>"
            f"<h1>{name}</h1><a href='/'>Home</a> <a href='/berries'>Our berries</a></body>"
            "</html>").encode())

    scripts = _entry().source_dir / "scripts"

    def cmd(out):
        return (f"{NO_PROXY} {scripts}/unlighthouse_run.py http://{NAME}/ --max-routes 5 --json "
                "--output-dir audit > audit.json; "
                f"env -u HTTPS_PROXY -u https_proxy -u HTTP_PROXY -u http_proxy npx "
                f"lighthouse@latest http://{NAME}/ --only-categories=agentic-browsing "
                "--output=json --output-path=agentic.json --quiet; "
                "python3 -c \"from PIL import Image; Image.new('RGB', (8, 8)).save('a.jpg')\"; "
                f"python3 {scripts}/iptc_ai_label.py inject a.jpg --source-type "
                "trainedAlgorithmicMedia; "
                f"python3 {scripts}/iptc_ai_label.py audit a.jpg --json > label.json; "
                f"printf '# SEO audit\\n' > {out}/report.md")

    ws, _out, said = _on_a_public_site(
        tmp_path, monkeypatch, "audit-site",
        {"/": page("Haskap farm"), "/berries": page("Berries")}, cmd)
    audit = json.loads((ws / "audit.json").read_text(encoding="utf-8"))
    assert audit["ok"] and {r["path"] for r in audit["routes"]} == {"/", "/berries"}, audit
    assert audit["aggregate_scores"]["performance"] > 0.5 and (ws / "audit/index.html").is_file()
    one = json.loads((ws / "agentic.json").read_text(encoding="utf-8"))
    assert one["lighthouseVersion"] == "13.9.0" and "agentic-browsing" in one["categories"], said
    label = json.loads((ws / "label.json").read_text(encoding="utf-8"))
    assert label["summary"]["trainedAlgorithmicMedia"] == 1, label


# What seo-drift stores in one run is there in the next: the baseline of a page made in the first
# run is what the second compares the changed page with, on a new working copy.
@pytest.mark.skipif(sys.platform != "linux" or not _jail_ready(),
                    reason="claude-seo, Codex or bubblewrap is missing")
def test_codex_jailed_drift_baseline_is_kept_for_the_next_run(tmp_path, monkeypatch):
    pages = {"/": ("text/html", (b"<html lang='en'><head><title>Haskap farm</title></head>"
                                b"<body><h1>Berries</h1></body></html>"))}
    scripts = _entry().source_dir / "scripts"

    def cmd(script, name):
        return lambda out: (f"{NO_PROXY} {scripts}/{script}.py http://{NAME}/ > {name}; "
                            f"printf '# Drift\\n' > {out}/report.md")

    ws, _out, said = _on_a_public_site(tmp_path / "one", monkeypatch, "audit-page", pages,
                                       cmd("drift_baseline", "made.json"))
    assert (ws / "made.json").read_text(encoding="utf-8").strip(), said
    pages["/"] = ("text/html", pages["/"][1].replace(b"Haskap farm", b"Another title"))
    ws, _out, said = _on_a_public_site(tmp_path / "two", monkeypatch, "audit-page", pages,
                                       cmd("drift_compare", "drift.json"))
    drift = (ws / "drift.json").read_text(encoding="utf-8")
    assert "Haskap farm" in drift and "Another title" in drift, (drift, said)


# On Claude Code its edit hook runs as its plugin ships it, checked first: a page the agent writes
# with a placeholder left in its JSON-LD is answered with what is wrong.
@pytest.mark.skipif(sys.platform != "linux" or not _jail_ready() or not _claude_ready(),
                    reason="claude-seo, Claude Code or bubblewrap is missing")
def test_claude_code_jailed_is_told_of_bad_json_ld_by_its_hook(tmp_path):
    import http.server
    import shutil
    import tempfile
    import threading

    from harness.entries import broker
    from harness.entries import run as entry_run
    from tests.support.claude_standin import _message, _sse

    ws, out, seen = tmp_path / "ws", tmp_path / "out", []
    ws.mkdir()
    page = ('<!doctype html><script type="application/ld+json">{"@context": '
            '"https://schema.org", "@type": "Organization", "name": "[Business Name]"}</script>')

    class Claude(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            seen.append(json.dumps(body.get("messages")))
            done = "tool_result" in seen[-1]
            blocks = [{"type": "text", "text": "Done."}] if done or not body.get("tools") else [
                {"type": "tool_use", "name": "Write",
                 "input": {"file_path": str(ws / "page.html"), "content": page}}]
            data = _sse(_message(str(body.get("model") or "claude"), blocks,
                                 "tool_use" if blocks[0]["type"] == "tool_use" else "end_turn"))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Claude)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    task = tmp_path / "task.md"
    task.write_text("Write page.html.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        entry_run.run_entry(
            "claude-seo", "audit-page", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=server.server_address[1], provider="anthropic", workspace=ws,
            outputs_dir=out, scratch=tmp_path / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-sonnet-5", checker=_Allow(tmp_path),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        server.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert (ws / "page.html").read_text(encoding="utf-8") == page
    told = [m for m in seen if "tool_result" in m]
    assert told and "placeholder" in told[0].lower() and "[Business Name]" in told[0], told
