# tests/entries/test_playwright_test_adapter.py
# Purpose: Checks the Playwright Test entry ("Test my app in a browser"): a skill pack that
#   gives its host agent the pinned Playwright Test 1.64.1 (its npm packages on the pinned
#   Node) with the pinned Chrome Headless Shell, and a brief. Its manifest and pinned source
#   (unchanged, Apache-2.0, its controls its hosts'); every download pinned (npm tarballs,
#   Node, the browser build); the brief filled in per run; and, where it is installed, the
#   real broker and jail of its host running Playwright Test from PATH as the brief says: the
#   app started by Playwright's own webServer inside the jail (no network), the tests run in
#   the headless browser, a JSON report and screenshots written, each valid for its kind.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   playwright-test claude-code/<model> test-app.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry, support
from harness.entries import kinds as artifacts
from harness.runtime import winsock_unix
from tests.support.sources import assert_source

APP = ("<html><head><title>Haskap Demo</title></head><body><h1>Hello</h1>"
       "<button onclick=\"document.getElementById('m').textContent='clicked'\">Go</button>"
       "<p id=\"m\"></p></body></html>\n")
SPEC = """import { test, expect } from '@playwright/test';
test('the button says clicked', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveTitle('Haskap Demo');
  await page.getByRole('button', { name: 'Go' }).click();
  await expect(page.locator('#m')).toHaveText('clicked');
  await page.screenshot({ path: '%(outputs)s/screenshots/the-button.png' });
});
test('a check that fails is reported', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('h1')).toHaveText('Goodbye', { timeout: 1000 });
});
"""
# The configuration the brief gives the host, filled in for the test app.
CONFIG = """import { defineConfig, devices } from '@playwright/test';
export default defineConfig({
  testDir: './e2e',
  webServer: { command: 'python3 -m http.server 8791', url: 'http://127.0.0.1:8791', timeout: 120000 },
  use: { baseURL: 'http://127.0.0.1:8791', screenshot: 'on' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
});
"""
# The same on Windows, as its brief's Windows section has it: Windows' paths as
# TypeScript keeps them (String.raw), Chrome Headless Shell's .exe, and the app served by the
# pinned Node (no python3 in a host's jail there).
SERVE = ("node -e \"require('http').createServer((q,s)=>require('fs').readFile('.'+"
         "decodeURIComponent((q.url.split('?')[0]=='/'?'/index.html':q.url.split('?')[0])),"
         "(e,d)=>{s.writeHead(e?404:200);s.end(e?'':d)})).listen(8791,'127.0.0.1')\"")
WIN_SPEC = SPEC.replace("'%(outputs)s/screenshots/the-button.png'",
                        "String.raw`%(outputs)s\\screenshots\\the-button.png`")
WIN_CONFIG = """import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir: String.raw`%(ws)s\\e2e`,
  outputDir: String.raw`%(outputs)s\\test-results`,
  reporter: [['json', { outputFile: String.raw`%(outputs)s\\report.json` }],
             ['html', { outputFolder: String.raw`%(outputs)s\\report`, open: 'never' }], ['list']],
  webServer: { command: `%(serve)s`, url: 'http://127.0.0.1:8791',
               cwd: String.raw`%(ws)s`, timeout: 120000 },
  use: { baseURL: 'http://127.0.0.1:8791', headless: true, screenshot: 'on',
         launchOptions: { executablePath: String.raw`%(install)s\\browsers\\chromium_headless_shell-1248\\chrome-headless-shell-win64\\chrome-headless-shell.exe`,
                          args: ['--no-proxy-server', '--enable-features=CDPScreenshotNewSurface,'
                                 + 'NetworkServiceInProcess2,NetworkServiceInProcess'] } },
});
"""
# How the Windows brief has the test command remove the proxy variables (PowerShell).
WIN_UNSET = ("Remove-Item Env:HTTP_PROXY, Env:HTTPS_PROXY, Env:ALL_PROXY "
             "-ErrorAction SilentlyContinue")
WIN = sys.platform == "win32"


# Returns: The test command its brief gives, on this platform.
def _command(inst: Path, outputs: Path) -> str:
    if WIN:
        return (f"{WIN_UNSET}; $env:NODE_PATH = '{inst.as_posix()}/packages/node_modules'; "
                f"playwright test --config '{outputs.as_posix()}/playwright.config.ts'")
    return (f"PLAYWRIGHT_JSON_OUTPUT_FILE={outputs}/report.json "
            f"PLAYWRIGHT_HTML_OUTPUT_DIR={outputs}/report playwright test "
            f"--output {outputs}/test-results --reporter=json,html,list")


# Writes the test app, its tests and its configuration (this platform's) into ``ws`` and
# ``outputs``, as a host following the brief would.
def _write_app(ws: Path, outputs: Path, inst: Path) -> None:
    places = {"ws": ws, "outputs": outputs, "install": inst, "serve": SERVE}
    (ws / "index.html").write_text(APP, encoding="utf-8")
    (ws / "e2e" / "app.spec.ts").write_text((WIN_SPEC if WIN else SPEC) % places,
                                            encoding="utf-8")
    ((outputs if WIN else ws) / "playwright.config.ts").write_text((WIN_CONFIG if WIN else CONFIG) % places,
                                                  encoding="utf-8")


def _pw() -> registry.Entry:
    e = registry.get("playwright-test")
    assert e is not None, "playwright-test is not listed in adapters/index.yaml"
    return e


def test_it_is_a_sound_pack_on_its_hosts():
    e = _pw()
    m = e.manifest
    assert m.kind == "skill-pack" and m.models is None
    assert m.outcome == "Test my app in a browser"
    assert m.upstream.licence == "Apache-2.0" and (e.source_dir / "LICENSE").is_file()
    assert_source(e)
    assert packs.problems(e) == []
    assert set(m.pack.adapter_tools) == {"playwright", "playwright-cli", "npx"}
    # Its pinned Node on every platform, Windows' as Windows runs it.
    assert m.pack.platform_tools == {p: {"node": "node/node.exe" if p == "windows-x64"
                                         else "node/bin/node"} for p in m.platforms}
    outs = {o.name: o.kind for o in m.entry_points[0].outputs}
    assert outs == {"tests": "files", "report": "data", "screenshots": "image"}
    # Where it works is where a host does (no display: the browser is headless).
    assert "display" not in m.sandbox.needs
    for c in manifest.CONNECTIONS:
        if not support.refusal(m, c):
            assert any(not support.refusal(registry.get(h).manifest, c) for h in m.pack.hosts)


def test_every_download_is_pinned_to_the_projects_own_builds():
    m = _pw().manifest.install
    urls = [m.release["linux-x64"].url, m.extra["linux-x64"][0].url, *(d.url for d in m.data)]
    assert urls[0].endswith("/156.0.8078.4/linux64/chrome-headless-shell-linux64.zip")
    assert urls[1] == "https://nodejs.org/dist/v24.21.0/node-v24.21.0-linux-x64.tar.xz"
    assert {u.rsplit("/", 1)[1] for u in urls[2:]} == {
        "test-1.64.1.tgz", "playwright-1.64.1.tgz", "playwright-core-1.64.1.tgz"}
    # Nothing lands in a folder an installer reserves; only Node's program and licence kept.
    assert all(d.to.startswith("packages/node_modules/") for d in m.data)
    assert m.extra["linux-x64"][0].only == ("node-v24.21.0-linux-x64/bin/node",
                                            "node-v24.21.0-linux-x64/LICENSE")
    # The same, for every platform: Chrome for Testing's headless shell and Node's own builds,
    # each by the sha256 its project's published files have: the entry's own Node 24.21.0, by
    # nodejs.org/dist/v24.21.0/SHASUMS256.txt (read 2026-11-22). The entry keeps its own pin;
    # Haskap's own Node (config/toolchains.yaml) moves separately.
    shas = {"linux-x64": "fd8e59d5a511510f6a298afb548f18c7d2b1be404d8b4a27d94fbe49f56cb2d6",
            "linux-arm64": "6ad1325edbdb5649c379b75a237147a666c95d4f9ae8d340fef2d1575d289ad2",
            "darwin-x64": "0ae5a24c24bb7d015cd816c5036b3f90f2945aa872fcf54e58da054753b3a299",
            "darwin-arm64": "6239d4cf92d864487ec8cd3615038f7b67e7f58b77b21cd2f09ea9fbd68065fe",
            "windows-x64": "158f7685b44de51f6c0df1d153526cbcd3e1bc739a8dfc607721cef75de9e541"}
    tags = {"linux-x64": "linux64", "linux-arm64": "linux-arm64", "darwin-x64": "mac-x64",
            "darwin-arm64": "mac-arm64", "windows-x64": "win64"}
    for p, sha in shas.items():
        assert m.release[p].url.endswith(
            f"/156.0.8078.4/{tags[p]}/chrome-headless-shell-{tags[p]}.zip"), p
        assert m.extra[p][0].sha256 == sha, p
    assert _pw().manifest.platforms == ("linux-x64", "linux-arm64", "darwin-x64",
                                        "darwin-arm64", "windows-x64")
    # On Windows the archive's node.exe and licence alone, and the same browser build as
    # Haskap's own relay browser (config/toolchains.yaml relay_browser).
    assert m.extra["windows-x64"][0].only == ("node-v24.21.0-win-x64/node.exe",
                                              "node-v24.21.0-win-x64/LICENSE")
    assert m.release["windows-x64"].sha256 == \
        "5af4c82cf4b351ec4bad4c71dcf938af14fccea8a0eb0d5c2a7b49ccc922698c"


def test_the_brief_is_filled_in_for_the_run(tmp_path, monkeypatch):
    e = _pw()
    inst = tmp_path / "inst"
    m = e.manifest
    for rel in (*m.pack.tools.values(),
                *m.pack.platform_tools.get(install.platform_key(), {}).values()):
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    out = tmp_path / "outputs"
    text = packs.brief(e, out)
    assert not text.startswith("<!--") and "Used by:" not in text
    here = inst.resolve()
    assert _command(here, out) in text
    if WIN:
        # Its Windows form: PowerShell's commands, the paths as TypeScript keeps them.
        assert (f"executablePath: String.raw`{here.as_posix()}/browsers/chromium_headless_shell-1248/"
                "chrome-headless-shell-win64/chrome-headless-shell.exe`"
                in text)
        assert f"outputFile: String.raw`{out.as_posix()}/report.json`" in text
        assert "env -u" not in text
    else:
        assert "devices['Desktop Firefox']" in text or "'Desktop Firefox'" in text
    for token in ("{install}", "{outputs}"):
        assert token not in text


# Its Windows brief is the same brief: the same sections and steps, in PowerShell's words.
def test_its_windows_brief_has_the_same_steps():
    text = (_pw().adapter_dir / "brief.md").read_text(encoding="utf-8").split("-->", 1)[1]
    linux, win = (packs.platform_sections(text, windows) for windows in (False, True))
    heads = [[line for line in t.splitlines() if line.startswith("#")] for t in (linux, win)]
    assert heads[0] == heads[1] and len(heads[0]) == 6
    assert "Remove-Item Env:HTTP_PROXY" in win and "python3" not in win
    assert "Remove-Item" not in linux


def _jail_ready() -> bool:
    e = registry.get("playwright-test")
    from tests.entries.test_run_entry import _bwrap_works

    return e is not None and install.installed(e) is not None and _bwrap_works()


# Runs, in its host's real jail (the broker's command for Claude Code with this pack), what
# the brief has the host run: the tests and configuration written, then
# `NODE_PATH=... playwright test --config ...` from PATH.
# Returns: (the finished process, the outputs folder).
def jailed_run(tmp_path: Path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws, outputs = run / "ws", run / "outputs"
    for d in (ws / "e2e", outputs, ptmp):
        d.mkdir(parents=True)
    inst = install.installed(_pw()).resolve()
    _write_app(ws, outputs, inst)
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    if WIN:
        # Use the host's own launcher. The broker starts its system Python, and the
        # launcher runs the tool's shell inside the jail, with output in HASKAP_STREAM.
        from adapters.claude_code_adapter.runner import AGENT_START, streamed

        script = ("(Get-Command playwright).Source; " + _command(inst, outputs)
                  + "; 'exit=' + $LASTEXITCODE; try { Invoke-WebRequest -UseBasicParsing "
                  "-TimeoutSec 5 https://example.com | Out-Null } catch { 'no-network' }")
        system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        shell = streamed([str(system / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
                          "-NoProfile", "-NonInteractive", "-Command"])
    else:
        script = (f"command -v playwright && {_command(inst, outputs)}; echo exit=$?; "
                  "curl -sS -m 5 https://example.com >/dev/null 2>&1 || echo no-network")
        shell = ["/bin/sh", "-c"]
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "playwright-test", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*shell, script],
                    # As its host has it on a plan reached through a gate: the proxy
                    # variables set, which the brief has the test command unset.
                    "env": {"HOME": str(run), "TMPDIR": str(run),
                            "HTTP_PROXY": "http://127.0.0.1:18080",
                            "HTTPS_PROXY": "http://127.0.0.1:18080",
                            "ALL_PROXY": "http://127.0.0.1:18080"},
                    "chdir": str(ws), "ro": [], "rw": [str(ws), str(outputs)]}}
    if WIN:
        from harness.runtime import execve_guard

        # As in the host's run, record the process tree. The Windows launcher handles
        # Playwright's taskkill of its web server there, since WMI is closed to the jail.
        req["exec_record"] = str(run / execve_guard.RECORD_NAME)
        req["plan"]["ro"] = [str(AGENT_START.parent)]
        stream = outputs / "host.log"
        req["plan"]["env"]["HASKAP_STREAM"] = str(stream)
    try:
        cmd, env, tok = b.command(req)
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
        if WIN and stream.exists():
            proc.stdout = stream.read_text(encoding="utf-8", errors="replace")
    finally:
        b.stop()
        relay.close()
    return proc, outputs


@pytest.mark.skipif(not _jail_ready(), reason="Playwright Test or bubblewrap is not installed")
def test_the_hosts_jail_runs_playwright_test_against_an_app_it_started(tmp_path):
    proc, outputs = jailed_run(tmp_path)
    out = proc.stdout
    assert (f"{packs.TOOLS_INSIDE}/playwright" if not WIN else "playwright.exe") in out, \
        out[-2000:] + proc.stderr[-2000:]
    # One test passed and the failing one was reported, not hidden: the run exits 1.
    assert "exit=1" in out and "no-network" in out, out[-3000:] + proc.stderr[-2000:]
    report = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert report["stats"]["expected"] == 1 and report["stats"]["unexpected"] == 1
    shot = outputs / "screenshots" / "the-button.png"
    assert artifacts.check_file("image", shot) == ""
    assert artifacts.check_file("data", outputs / "report.json") == ""
    assert_source(_pw())


# A scripted Anthropic Messages model for Claude Code: its first request offering its shell tool
# (Bash; on Windows PowerShell) is answered with one call of it (``command``); every other
# request with a short text. Requests are kept (the tools each offered, and the messages of the
# last).
class _Messages:
    def __init__(self, command: str):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        from tests.support.stream_standin import anthropic_events

        self.seen: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))
                                  or b"{}")
                tools = [x.get("name") for x in body.get("tools") or ()]
                # Its shell tool: Bash, or on Windows its PowerShell tool.
                shell = "PowerShell" if "PowerShell" in tools else "Bash"
                first = shell in tools and not any(shell in s["tools"] for s in outer.seen)
                outer.seen.append({"tools": tools, "body": body})
                content, stop = ([{"type": "tool_use", "id": "toolu_1", "name": shell,
                                   "input": {"command": command, "description": "Run tests"}}],
                                 "tool_use") if first else (
                    [{"type": "text", "text": "Done."}], "end_turn")
                whole = {"id": "msg_1", "type": "message", "role": "assistant",
                         "model": body.get("model"), "content": content, "stop_reason": stop,
                         "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for e in anthropic_events(whole):
                    self.wfile.write(e)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


class _Checker:
    def __init__(self, run_dir: Path):
        self.run_dir = str(run_dir)

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        return risk_checker.Decision(True, "fine")


# Runs the pack through Haskap's own path on its host Claude Code (an Anthropic key route to
# the scripted model above), the run's exec record on, so the kernel exec check sees every
# program: the scripted model runs the brief's command once through Claude Code's Bash.
# Returns: (the Outcome, the run's outputs folder, the run folder).
def host_scenario(run: Path):
    import tempfile

    from harness.entries import run as entry_run
    from harness.runtime import proxy

    ws, outputs = run / "ws", run / "outputs"
    for d in (ws / "e2e", outputs):
        d.mkdir(parents=True)
    inst = install.installed(_pw()).resolve()
    _write_app(ws, outputs, inst)
    model = _Messages(_command(inst, outputs))
    task = run / "task.md"
    task.write_text("Test the app.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpw-", dir=None if WIN else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run]).start()
    try:
        outcome = entry_run.run_entry(
            "playwright-test", "test-app", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=model.srv.server_address[1], provider="anthropic", workspace=ws,
            outputs_dir=outputs, scratch=run / "scratch", inputs={"task": task},
            connection="api_key", model="anthropic/claude-haiku-5-5", checker=_Checker(run),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        model.srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, outputs, run


def _host_ready() -> bool:
    c = registry.get("claude-code")
    return _jail_ready() and c is not None and install.installed(c) is not None


@pytest.mark.skipif(not _host_ready(), reason="Playwright Test, Claude Code or bubblewrap "
                    "is not installed")
def test_its_host_runs_it_under_the_exec_check_and_reports_with_screenshots(tmp_path):
    outcome, outputs, run = host_scenario(tmp_path)
    assert outcome.status == "completed", outcome
    kinds = {o.name: o.kind for o in outcome.outputs}
    assert kinds == {"report": "data", "screenshots": "image"}
    stats = json.loads((outputs / "report.json").read_text(encoding="utf-8"))["stats"]
    assert stats["expected"] == 1 and stats["unexpected"] == 1
    # The kernel exec check saw the browser start, and refused nothing it needed.
    from harness.runtime import execve_guard

    audit = [json.loads(line) for line in
             (run / execve_guard.RECORD_NAME).read_text(encoding="utf-8").splitlines()]
    assert any("chrome-headless-shell" in str(r.get("program")) for r in audit)
    # (A program that became another before the check saw it, as the tool shell becomes bash at
    # once, is checked again as it now is: changed-allow is that second check allowing it.)
    assert all(r.get("decision") in ("allow", "changed-allow") for r in audit), \
        [r for r in audit if r.get("decision") not in ("allow", "changed-allow")]
