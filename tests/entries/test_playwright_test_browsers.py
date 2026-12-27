# tests/entries/test_playwright_test_browsers.py
# Purpose: What Playwright's makers give coding agents, in Haskap's playwright-test pack: its three
#   test agents on each host, its test MCP server and its three skills; and its commands in a
#   run's own jail: tests in Chrome, Firefox and WebKit from a project's plain configuration, its
#   command-line browser, a recorded trace and the server's healing tools.
# Used by: pytest. The jailed tests are skipped where the pack, Codex or the sandbox is missing.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from types import SimpleNamespace

import pytest

from adapters._shared import skills as shared_skills
from harness.entries import manifest, packs, registry
from tests.support import pack_run

ID = "playwright-test"
AGENTS = {"playwright-test-planner", "playwright-test-generator", "playwright-test-healer"}
CONFIG = """import { defineConfig, devices } from '@playwright/test';
export default defineConfig({
  testDir: './e2e',
  webServer: { command: 'python3 -m http.server 8791', url: 'http://127.0.0.1:8791' },
  use: { baseURL: 'http://127.0.0.1:8791', trace: 'on', video: 'on' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } },
             { name: 'firefox', use: { ...devices['Desktop Firefox'] } },
             { name: 'webkit', use: { ...devices['Desktop Safari'] } }],
});
"""
SPEC = """import { test, expect } from '@playwright/test';
test('the button greets', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: 'Greet' }).click();
  await expect(page.getByRole('heading')).toHaveText('Hello');
});
"""
APP = """<!doctype html><title>Greeter</title><h1>Hi</h1>
<button onclick="document.querySelector('h1').textContent='Hello'">Greet</button>"""
FILES = {"index.html": APP, "playwright.config.ts": CONFIG, "e2e/app.spec.ts": SPEC}


def test_it_gives_playwrights_agents_server_and_skills():
    e = registry.get(ID)
    pack = e.manifest.pack
    assert packs.problems(e) == []
    skills = e.source_dir / "packages/playwright-core/src/tools/skills"
    assert {s.name for s in pack.skills} == {p.parent.name for p in skills.glob("*/SKILL.md")}
    agents = e.source_dir / "packages/playwright/src/agents"
    assert {f.name for f in packs.more_agents(e)} == {f.name for f in agents.glob("*.agent.md")}
    # Their tools in Claude Code's words, as Playwright's own installer writes them.
    healer = next(f for f in packs.more_agents(e) if "healer" in f.name)
    named = packs.agent_tools(e, packs.frontmatter(healer)["tools"])
    assert named[:7] == ["Glob", "Grep", "Read", "LS", "Edit", "MultiEdit", "Write"]
    assert "mcp__playwright-test__test_debug" in named


def test_its_agents_are_given_on_every_host(tmp_path):
    e = registry.get(ID)
    plugin = tmp_path / "plugin"
    given = shared_skills.link_plugin_parts(ID, plugin, tmp_path)
    assert {packs.frontmatter(f)["name"] for f in (plugin / "agents").iterdir()} == AGENTS
    assert "search" not in (plugin / "agents/playwright-test-healer.agent.md").read_text(
        "utf-8").split("---")[1].split("tools:")[1].split("\n")[0]
    assert given and all(e.source_dir.resolve() in p.parents for p in given)
    from adapters.codex_adapter import runner as codex
    from adapters.opencode_adapter import runner as opencode

    ctx = SimpleNamespace(pack=ID)
    assert codex.agent_roles(ctx, tmp_path / "roles") == 3
    roles = [tomllib.loads(f.read_text("utf-8")) for f in (tmp_path / "roles").iterdir()]
    assert {r["name"] for r in roles} == {f"{ID}:{a}" for a in AGENTS}
    given = opencode.plugin_parts(ctx)["agents"]
    # The healer may edit the tests; the planner and the generator write by the server's tools.
    assert given[f"{ID}/playwright-test-healer"]["permissions"] == [
        {"action": "shell", "resource": "*", "effect": "deny"}]
    assert len(given[f"{ID}/playwright-test-planner"]["permissions"]) == 2


def test_agents_words_and_files_are_checked():
    plugin = registry.get(ID).manifest.pack.plugin.model_dump()
    with pytest.raises(ValueError):
        manifest.PackPlugin(**{**plugin, "more_agents": []})
    server = registry.get(ID).manifest.pack.mcp[ID].model_dump()
    with pytest.raises(ValueError):
        manifest.PackMcp(**{**server, "code_language": "python"})
    # Its tool that runs code in the server is shown to the check as the program it is, by the file
    # it names when it names one.
    from adapters._shared.injail import pretooluse_hook as hook

    spec = packs._checked_tools(registry.get(ID).manifest.pack.mcp[ID])["browser_run_code_unsafe"]
    assert hook._shown(spec, {"code": "async page => 1"}) == "node -e 'async page => 1'"
    assert hook._shown(spec, {"code": "x", "filename": "a b.js"}) == "node -- 'a b.js'"


# WebKit is given its players, its OpenGL and a font from its own installation, and Playwright's look
# for two libraries of the computer finds those installed with it; no other program is changed.
@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("node"), reason="Linux with Node")
def test_webkit_starts_with_the_libraries_installed_with_it(tmp_path):
    lib = tmp_path / "webkit-1/minibrowser-wpe/sys/lib"
    (lib / "gstreamer-1.0").mkdir(parents=True)
    (lib / "libx264.so.163").touch()
    script = tmp_path / "webkit-1/pw_run.sh"
    script.write_text("#!/bin/sh\nenv\n", encoding="utf-8")
    script.chmod(0o755)
    hook = registry.get(ID).adapter_dir / "shim/browsers.cjs"
    code = ("const s=require('child_process').spawn; for (const [c,a] of JSON.parse(process.argv[1]))"
            " s(c,a,{stdio:'inherit',env:{...process.env,GST_PLUGIN_PATH:'/x'}})")
    out = [subprocess.run([shutil.which("node"), "--require", str(hook), "-e", code,
                           json.dumps([command])], check=False, capture_output=True, text=True,
                          timeout=60, env={"PATH": os.environ["PATH"], "TMPDIR": str(tmp_path),
                                           "PLAYWRIGHT_BROWSERS_PATH": str(tmp_path)}).stdout
           for command in ([str(script), []], ["/sbin/ldconfig", ["-p"]], ["env", []])]
    assert f"GST_PLUGIN_SYSTEM_PATH_1_0={lib}/gstreamer-1.0\n" in out[0]
    assert f"LIBGL_DRIVERS_PATH={lib}/dri\n" in out[0] and "GST_PLUGIN_PATH=" not in out[0]
    assert "libx264.so.163" in out[1]
    assert "GST_PLUGIN_PATH=/x" in out[2] and "LIBGL_DRIVERS_PATH" not in out[2]


ready = pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")


@ready
def test_jailed_a_projects_own_configuration_runs_in_three_browsers(tmp_path, monkeypatch):
    said, ws, outcome, _ = pack_run.commands(tmp_path, monkeypatch, ID, "test-app", [
        "PLAYWRIGHT_JSON_OUTPUT_FILE=out.json npx playwright test --reporter=json,list",
        ("npx playwright trace open $(ls test-results/*chromium*/trace.zip) && "
         "npx playwright trace actions; ls test-results/*/video.webm"),
        "npx playwright@1.0.0 --version"], files=FILES)
    report = json.loads((ws / "out.json").read_text("utf-8")) if (ws / "out.json").is_file() else {}
    assert (report.get("stats") or {}).get("expected") == 3, (outcome, said[0])
    assert "click" in said[1].lower() and said[1].count("video.webm") == 3, said[1]
    assert "Version 1.64.1" not in said[2]


@ready
@pytest.mark.parametrize("browser", ["", "--browser=firefox", "--browser=webkit"])
def test_jailed_its_browser_in_the_shell(tmp_path, monkeypatch, browser):
    said, _ws, outcome, _ = pack_run.commands(tmp_path, monkeypatch, ID, "test-app", [
        ("setsid python3 -m http.server 8791 >/dev/null 2>&1 & sleep 1; "
         f"playwright-cli open {browser} http://127.0.0.1:8791/"),
        "playwright-cli reload; playwright-cli click 'button'; playwright-cli eval \"document.querySelector('h1').textContent\"",
        ("playwright-cli eval \"[document.createElement('video').canPlayType('video/mp4; "
         "codecs=avc1.42E01E'), !!document.createElement('canvas').getContext('webgl')].join()\""),
        "npx playwright cli close"], files=FILES)
    assert "opened with pid" in said[0], (outcome, said)
    assert "Hello" in said[1], (outcome, said)
    if "webkit" in browser:
        assert "probably,true" in said[2], (outcome, said)


@ready
def test_jailed_its_server_pauses_a_broken_test(tmp_path, monkeypatch):
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "test_run", "arguments": {"projects": ["chromium"]}}}]
    server = registry.get(ID).manifest.pack.mcp[ID]
    shim = registry.get(ID).adapter_dir / "shim/playwright.mjs"
    text = "\n".join(json.dumps(x) for x in lines)
    said, _ws, outcome, _ = pack_run.commands(tmp_path, monkeypatch, ID, "test-app", [
        f"(cat <<'E'\n{text}\nE\nsleep 25) | node {shim} {' '.join(server.args[1:])}"],
        files={**FILES, "e2e/app.spec.ts": SPEC.replace("'Hello'", "'Bye'").replace(
            "toHaveText('Bye')", "toHaveText('Bye', { timeout: 2000 })")})
    assert "Bye" in said[0] and "failed" in said[0], (outcome, said[0])
