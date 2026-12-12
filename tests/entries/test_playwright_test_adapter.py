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
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry, support
from harness.entries import kinds as artifacts
from harness.runtime import winsock_unix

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
# How the brief has the test command unset the proxy variables (the app is on 127.0.0.1).
UNSET = "env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy"
# The configuration the brief gives the host, filled in for the test app.
CONFIG = """import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir: '%(ws)s/e2e',
  outputDir: '%(outputs)s/test-results',
  reporter: [['json', { outputFile: '%(outputs)s/report.json' }],
             ['html', { outputFolder: '%(outputs)s/report', open: 'never' }], ['list']],
  webServer: { command: 'python3 -m http.server 8791', url: 'http://127.0.0.1:8791',
               cwd: '%(ws)s', timeout: 120000 },
  use: { baseURL: 'http://127.0.0.1:8791', headless: true, screenshot: 'on',
         launchOptions: { executablePath: '%(install)s/browser/chrome-headless-shell',
                          args: ['--no-proxy-server', '--enable-features=CDPScreenshotNewSurface,'
                                 + 'NetworkServiceInProcess2,NetworkServiceInProcess'] } },
});
"""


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
    assert e.source_refusal() == ""
    assert packs.problems(e) == []
    assert m.pack.tools == {"playwright": "packages/node_modules/playwright/cli.js",
                            "node": "node/bin/node"}
    outs = {o.name: o.kind for o in m.entry_points[0].outputs}
    assert outs == {"tests": "files", "report": "data", "screenshots": "image"}
    # Where it works is where a host does (no display: the browser is headless).
    assert "display" not in m.sandbox.needs
    for c in manifest.CONNECTIONS:
        if not support.refusal(m, c):
            assert any(not support.refusal(registry.get(h).manifest, c) for h in m.pack.hosts)


def test_every_download_is_pinned_to_the_projects_own_builds():
    m = _pw().manifest.install
    urls = [m.release["linux-x64"].url, *(d.url for d in m.extra["linux-x64"]),
            *(d.url for d in m.data)]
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
            "darwin-arm64": "6239d4cf92d864487ec8cd3615038f7b67e7f58b77b21cd2f09ea9fbd68065fe"}
    tags = {"linux-x64": "linux64", "linux-arm64": "linux-arm64", "darwin-x64": "mac-x64",
            "darwin-arm64": "mac-arm64"}
    for p, sha in shas.items():
        assert m.release[p].url.endswith(
            f"/156.0.8078.4/{tags[p]}/chrome-headless-shell-{tags[p]}.zip"), p
        assert m.extra[p][0].sha256 == sha, p
    assert _pw().manifest.platforms == ("linux-x64", "linux-arm64", "darwin-x64",
                                        "darwin-arm64")


def test_the_brief_is_filled_in_for_the_run(tmp_path, monkeypatch):
    e = _pw()
    inst = tmp_path / "inst"
    for rel in e.manifest.pack.tools.values():
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_bytes(b"#!/bin/sh\n")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    text = packs.brief(e, tmp_path / "outputs")
    assert not text.startswith("<!--") and "Used by:" not in text
    assert f"{UNSET} NODE_PATH={inst.resolve()}/packages/node_modules playwright test --config " \
           f"{tmp_path / 'outputs'}/playwright.config.ts" in text
    assert f"executablePath: '{inst.resolve()}/browser/chrome-headless-shell'" in text
    assert f"outputFile: '{tmp_path / 'outputs'}/report.json'" in text
    for token in ("{install}", "{outputs}"):
        assert token not in text


def _jail_ready() -> bool:
    e = registry.get("playwright-test")
    return (e is not None and shutil.which("bwrap") is not None
            and install.installed(e) is not None)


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
    places = {"ws": ws, "outputs": outputs, "install": inst}
    (ws / "index.html").write_text(APP, encoding="utf-8")
    (ws / "e2e" / "app.spec.ts").write_text(SPEC % places, encoding="utf-8")
    (outputs / "playwright.config.ts").write_text(CONFIG % places, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    script = (f"command -v playwright && {UNSET} NODE_PATH={inst}/packages/node_modules "
              f"playwright test --config {outputs}/playwright.config.ts; echo exit=$?; "
              "curl -sS -m 5 https://example.com >/dev/null 2>&1 || echo no-network")
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "playwright-test", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script],
                    # As its host has it on a plan reached through a gate: the proxy
                    # variables set, which the brief has the test command unset.
                    "env": {"HOME": str(run), "TMPDIR": str(run),
                            "HTTP_PROXY": "http://127.0.0.1:18080",
                            "HTTPS_PROXY": "http://127.0.0.1:18080",
                            "ALL_PROXY": "http://127.0.0.1:18080"},
                    "chdir": str(ws), "ro": [], "rw": [str(ws), str(outputs)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        relay.close()
    return proc, outputs


@pytest.mark.skipif(not _jail_ready(), reason="Playwright Test or bubblewrap is not installed")
def test_the_hosts_jail_runs_playwright_test_against_an_app_it_started(tmp_path):
    proc, outputs = jailed_run(tmp_path)
    out = proc.stdout
    assert f"{packs.TOOLS_INSIDE}/playwright" in out, proc.stderr[-2000:]
    # One test passed and the failing one was reported, not hidden: the run exits 1.
    assert "exit=1" in out and "no-network" in out, out[-3000:] + proc.stderr[-2000:]
    report = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert report["stats"]["expected"] == 1 and report["stats"]["unexpected"] == 1
    shot = outputs / "screenshots" / "the-button.png"
    assert artifacts.check_file("image", shot) == ""
    assert artifacts.check_file("data", outputs / "report.json") == ""
    assert _pw().source_refusal() == ""


# A scripted Anthropic Messages model for Claude Code: its first request offering Bash is
# answered with one Bash call (``command``); every other request with a short text. Requests
# are kept (the tools each offered, and the messages of the last).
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
                first = "Bash" in tools and not any("Bash" in s["tools"] for s in outer.seen)
                outer.seen.append({"tools": tools, "body": body})
                content, stop = ([{"type": "tool_use", "id": "toolu_1", "name": "Bash",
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
    places = {"ws": ws, "outputs": outputs, "install": inst}
    (ws / "index.html").write_text(APP, encoding="utf-8")
    (ws / "e2e" / "app.spec.ts").write_text(SPEC % places, encoding="utf-8")
    (outputs / "playwright.config.ts").write_text(CONFIG % places, encoding="utf-8")
    model = _Messages(f"{UNSET} NODE_PATH={inst}/packages/node_modules playwright test "
                      f"--config {outputs}/playwright.config.ts")
    task = run / "task.md"
    task.write_text("Test the app.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxpw-", dir="/tmp"))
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
    assert all(r.get("decision") == "allow" for r in audit)
