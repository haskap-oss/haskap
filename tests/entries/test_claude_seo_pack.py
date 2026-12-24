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
#   * The pack: its manifest and pinned source (unchanged, MIT), only its seo-page skill, its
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
    # Every one of its skills, and its agents on every host.
    upstream = {d.name for d in (e.source_dir / "skills").iterdir() if (d / "SKILL.md").is_file()}
    assert set(offered) == upstream and m.pack.python == "venv"
    assert m.pack.plugin.agents == "agents" and m.pack.plugin.everywhere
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
    assert [f["doc"] for f in fetched] == [{"url": "https://example.com/", "html": True}]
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



@pytest.mark.skipif(not _jail_ready(), reason="claude-seo, Codex or bubblewrap is missing")
def test_codex_jailed_audit_fetches_through_the_public_web_way_out(tmp_path, monkeypatch):
    import http.server
    import shutil
    import socket
    import tempfile
    import threading

    from harness.entries import broker, way_out
    from harness.entries import run as entry_run
    from harness.runtime import browser_gate
    from tests.support.standin_responses import Responses, call, text

    page = (b"<html lang='en'><head><title>Haskap farm</title></head>"
            b"<body><h1>Berries</h1></body></html>")

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # The test suite's gate admits only loopback: a public-looking name and address stand for
    # the audited site, pointed at the stand-in (claude-seo's own check sees a public address).
    name, addr = "farm.haskap-stand-in.org", "93.184.215.14"
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host == name:
            return ((socket.AF_INET, (addr, port)),), ""
        if host == addr:
            return ((socket.AF_INET, ("127.0.0.1", server.server_address[1])),), ""
        return real(host, port, local=False)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    out, ws = tmp_path / "out", tmp_path / "ws"
    ws.mkdir()
    scripts = _entry().source_dir / "scripts"
    cmd = ("env -u HTTPS_PROXY -u https_proxy -u HTTP_PROXY -u http_proxy python3 "
           f"{scripts}/fetch_page.py http://{name}/ --output home.html; "
           f"printf '# SEO audit\\n\\nOne page.\\n' > {out}/report.md")
    if sys.platform == "win32":
        # Codex's commands run in Windows PowerShell there; with no proxy setting its scripts
        # reach the page through the jail's Python (harness/platform/windows/windows_python:
        # HASKAP_TUNNEL_WEB), as a Linux jail's transparent way out carries them.
        cmd = ("Remove-Item Env:HTTPS_PROXY, Env:https_proxy, Env:HTTP_PROXY, Env:http_proxy "
               f"-ErrorAction SilentlyContinue; python3 {scripts.as_posix()}/fetch_page.py "
               f"http://{name}/ --output home.html; Set-Content -Encoding utf8 -Path "
               f"'{out}/report.md' -Value '# SEO audit', '', 'One page.'")
    steps = [call("exec_command", {"cmd": cmd, "yield_time_ms": 60000}),
             text("Done: report.md.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text(f"Audit http://{name}/.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=None if sys.platform == "win32"
                                 else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "claude-seo", "audit-site", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=_Allow(tmp_path),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        server.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    said = " | ".join(str(r.get("output"))[-600:] for r in results)
    assert outcome.status == "completed", (outcome, said)
    assert (ws / "home.html").read_bytes() == page, said
    rows = way_out.rows(tmp_path)
    assert any(r["allowed"] and r["target"].startswith(name) for r in rows), rows
