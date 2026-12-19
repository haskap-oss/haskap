# tests/entries/test_review_skill_packs.py
# Purpose: Checks the three review skill packs added on 2026-12-12 (Sentry Skills, Jeff Allan's
#   Claude Skills and Cloudflare Security Audit): pin, licence, shelf and every skill each ships
#   offered under its SKILL.md's name; Claude Skills' whole plugin (its commands in sub-folders,
#   its hooks) and Sentry's sub-agents and browser; the tools their skills run on their hosts'
#   PATH; their accounts (GitHub, Sentry, Linear, Notion, Atlassian) given on the person's own
#   account; what each fetches declared; and each brief asking the person through Haskap's
#   ask_person tool.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import re
import sys

import pytest

from harness.entries import accounts, areas, install, packs, registry, upstream
from tests.support import pack_jail
from tests.support.sources import assert_source

PINS = {
    "sentry-skills": ("https://github.com/getsentry/skills",
                      "c6bfe453920f579a497019f3b03e8adbf182c32d", "", "Apache-2.0", "skills", 32),
    "claude-skills": ("https://github.com/jeffallan/claude-skills",
                      "c2ab1d07c2fff462407b0ef85423a5422a176f94", "v0.5.4", "MIT",
                      "plugin/skills", 72),
    "cloudflare-security-audit": ("https://github.com/cloudflare/security-audit-skill",
                                  "b76cf16b6b6b9d386f37ca15dbc8b4d292c9a7f6", "", "MIT",
                                  "skills", 1),
}


def _name(skill_md) -> str:
    m = re.match(r"---\n(.*?)\n---", skill_md.read_text(encoding="utf-8"), re.DOTALL)
    n = re.search(r"^name:\s*(.+?)\s*$", m.group(1), re.MULTILINE) if m else None
    return n.group(1).strip("'\"") if n else ""


@pytest.mark.parametrize("pack_id", sorted(PINS))
def test_its_pin_licence_and_every_skill(pack_id):
    repo, commit, tag, licence, folder, count = PINS[pack_id]
    e = registry.load_one(pack_id)
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag) == (repo, commit, tag)
    assert m.upstream.licence == licence and areas.area(m) == areas.MAIN
    assert_source(e)
    assert packs.problems(e) == []
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    skills = sorted((e.source_dir / folder).glob("*/SKILL.md"))
    assert len(skills) == count == len(m.pack.skills)
    assert {s.name: s.path for s in m.pack.skills} == {
        _name(f): f"{folder}/{f.parent.name}" for f in skills}
    brief = (e.adapter_dir / m.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in brief and "nobody is there" not in brief.lower()
    assert m.risk.tier >= m.pack.tier and m.risk.reasons


def test_sentry_skills_has_its_tools_and_its_accounts():
    m = registry.load_one("sentry-skills").manifest
    # Each computer's own build of each, on Windows too (a .exe; npm's own npm-cli.js).
    assert not m.pack.tools and "windows-x64" in m.platforms
    for plat in m.platforms:
        assert set(m.pack.platform_tools[plat]) == {"uv", "uvx", "gh", "node", "npm", "npx"}
    assert m.pack.platform_tools["windows-x64"]["npm"] == \
        "node/bin/node_modules/npm/bin/npm-cli.js"
    assert m.network.web == "public"
    # Its security-review references are CC BY-SA 4.0, kept with their licence file.
    assert "skills/security-review/LICENSE" in m.upstream.licence_files
    assert set(m.accounts) == {"github", "sentry", "linear-mcp", "notion"}
    remote = m.pack.remote_mcp
    assert {k: r.url for k, r in remote.items()} == {
        "sentry": "https://mcp.sentry.dev/mcp", "linear": "https://mcp.linear.app/mcp",
        "notion": "https://mcp.notion.com/mcp"}
    for r in remote.values():
        assert accounts.ACCOUNTS[r.account].oauth.resource == r.url
    assert all(m.account_use[a].why for a in m.accounts)


def test_claude_skills_gives_its_whole_plugin_and_its_trackers():
    e = registry.load_one("claude-skills")
    m = e.manifest
    # Its plugin whole, under the name its commands call its skills and agents by.
    assert m.pack.plugins == ("plugin",) and m.pack.plugin is None
    (p,) = packs.pack_plugins(e)
    assert p.name == "fullstack-dev-skills" and p.hooks is not None
    assert len(list(p.agents.glob("*.md"))) == 8
    # Its 13 slash commands as Claude Code names them (commands/ and its sub-folders; its YAML
    # companion files are not commands), the same as its plugin.json's own map.
    named = dict(packs.plugin_commands(p.commands))
    own = json.loads((p.root / ".claude-plugin" / "plugin.json").read_text())["commands"]
    assert set(named) == set(own) and len(named) == 13
    assert {k: f.relative_to(p.root).as_posix() for k, f in named.items()} == {
        k: v["source"].removeprefix("./") for k, v in own.items()}
    assert (p.commands / "ticket" / "execute.yaml").is_file()
    # Its ticket-guard hooks, each command checked by Haskap first, running its guard with uv
    # and the pinned Python.
    hooks = json.loads((p.hooks / "hooks.json").read_text())["hooks"]
    assert set(hooks) == {"PreToolUse", "PostToolUse", "Stop", "SessionStart"}
    assert not m.pack.tools and m.pack.python == "venv"
    assert all({"uv", "uvx", "gh"} == set(m.pack.platform_tools[p]) for p in m.platforms)
    assert m.pack.platform_tools["windows-x64"]["uv"] == "uv/uv.exe"
    assert m.install.python == "3.12" and m.pack.env["UV_OFFLINE"] == "1"
    r = m.pack.remote_mcp["atlassian"]
    assert r.url == "https://mcp.atlassian.com/v2/mcp" and r.account == "atlassian-v2"
    assert accounts.ACCOUNTS["atlassian-v2"].oauth.resource == r.url
    assert m.pack.remote_mcp["linear"].url == "https://mcp.linear.app/mcp"
    assert set(m.accounts) == {"atlassian-v2", "github", "linear-mcp"}
    assert "api.github.com" in m.network.hosts and not m.notices
    assert sorted(upstream.read_record(e.source_dir)["paths"]) == ["LICENSE", "plugin"]


def test_sentry_skills_gives_its_agents_and_a_browser():
    e = registry.load_one("sentry-skills")
    m = e.manifest
    # Its two sub-agents, unmodified, whose front matter Claude Code itself ignores.
    assert m.pack.plugin.agents == "agents"
    agents = dict(packs.plugin_parts(e))["agents"]
    reads = {f.name: packs.frontmatter_read(f)[1] for f in agents.glob("*.md")}
    assert reads == {"code-simplifier.md": False, "senpai.md": False}
    assert packs.plugin_problems(e) == []
    # Chrome DevTools MCP 1.12.0 (browse-local-sentry's pin) on the pinned Chrome Headless Shell.
    s = m.pack.mcp["chrome-devtools"]
    assert "chrome-devtools-mcp-1.12.0.tgz" in m.install.data[0].url
    assert "--executablePath={install}/browser/chrome-headless-shell" in s.args
    assert {"list_pages", "new_page", "take_screenshot", "emulate"} <= set(s.tools)
    assert s.env["CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS"] == "1"
    for downloads in m.install.extra.values():
        assert any("chrome-headless-shell" in d.url and d.to == "browser" for d in downloads)
    # Only the dev-ui mode, on the person's own Chrome, stays out.
    assert len(m.notices) == 1 and "dev-ui" in m.notices[0]


# Its MCP server as its host starts it, from its installation: on Windows the Windows builds
# there, node.exe and an option's chrome-headless-shell.exe (the names with .exe); elsewhere
# the manifest's paths as they are.
def test_sentry_skills_mcp_server_starts_its_platforms_programs(tmp_path, monkeypatch):
    e = registry.load_one("sentry-skills")
    exe = ".exe" if sys.platform == "win32" else ""
    for rel in (f"node/bin/node{exe}", f"browser/chrome-headless-shell{exe}",
                "chrome-devtools-mcp/build/src/bin/chrome-devtools-mcp.js"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"")
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    server = packs.mcp_servers(e)["chrome-devtools"]
    assert server["command"] == str(tmp_path / f"node/bin/node{exe}")
    assert server["args"][:3] == [
        f"{tmp_path}/chrome-devtools-mcp/build/src/bin/chrome-devtools-mcp.js",
        f"--executablePath={tmp_path}/browser/chrome-headless-shell{exe}",
        "--chromeArg=--no-sandbox"]


def test_cloudflare_security_audit_runs_on_node_and_asks_before_osv():
    e = registry.load_one("cloudflare-security-audit")
    m = e.manifest
    # Node first on its host's PATH: node.exe on Windows, nodejs.org's own zip of the same pin.
    assert m.install.method == "release" and not m.pack.tools
    assert {p: t for p, t in m.pack.platform_tools.items()} == {
        **{p: {"node": "node/bin/node"} for p in ("linux-x64", "linux-arm64", "darwin-x64",
                                                  "darwin-arm64")},
        "windows-x64": {"node": "node/node.exe"}}
    assert "windows-x64" in m.platforms and m.install.programs["windows-x64"] == "node/node.exe"
    # Its benchmark folder is not imported; the skill, its README and licence are.
    assert sorted(upstream.read_record(e.source_dir)["paths"]) == ["LICENSE", "README.md",
                                                                    "skills"]
    assert not (e.source_dir / "bench").exists()
    assert m.network.web == "public" and any("OSV" in r for r in m.risk.reasons)
    assert "ask the person first" in (e.adapter_dir / m.pack.brief).read_text()


def _installed(pack_id: str) -> bool:
    return install.installed(registry.get(pack_id)) is not None and pack_jail.jail_works()


# In its host's real jail (offline), on its own pinned Node: its advisor reads a checkout and
# plans the audit, and its findings check passes a valid report and refuses a broken one.
@pytest.mark.skipif(not _installed("cloudflare-security-audit"),
                    reason="Cloudflare Security Audit is not installed, or no sandbox")
def test_cloudflare_security_audit_runs_its_scripts_jailed(tmp_path):
    skill = (registry.get("cloudflare-security-audit").source_dir / "skills" / "security-audit"
             ).as_posix()
    ws = tmp_path / "run" / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("def login(token):\n    return token\n",
                                       encoding="utf-8")
    (ws / "good.json").write_text("[]", encoding="utf-8")
    (ws / "bad.json").write_text('{"x": 1}', encoding="utf-8")
    steps = [f"node '{skill}/advise.cjs' --repo .",
             f"node '{skill}/validate-findings.cjs' good.json"]
    bad = f"node '{skill}/validate-findings.cjs' bad.json"
    proc, ws = pack_jail.run(
        tmp_path, "cloudflare-security-audit",
        " && ".join(steps) + f"; {bad}; echo rc=$?",
        windows="; ".join(f"{c}; if ($LASTEXITCODE) {{ exit 1 }}" for c in steps)
                + f"; {bad}; echo rc=$LASTEXITCODE")
    assert proc.returncode == 0, (proc.stdout[-2000:], proc.stderr[-2000:])
    assert "advise: 1 units, 3 files" in proc.stdout and "Run, in this order" in proc.stdout
    assert "PASS: 0 findings valid" in proc.stdout and "rc=1" in proc.stdout
    assert "FAIL: 1 validation error(s)" in proc.stdout + proc.stderr


# In its host's real jail (offline): its ticket guard starts as its hooks start it, `uv run
# --no-project --python ">=3.11"` on the pinned uv, offline and finding the pack's own Python
# first on PATH (never downloading one), and GitHub CLI runs; each its Windows build on Windows.
@pytest.mark.skipif(not _installed("claude-skills"),
                    reason="Claude Skills is not installed, or no sandbox")
def test_claude_skills_runs_its_ticket_guard_and_gh_jailed(tmp_path):
    guard = (registry.get("claude-skills").source_dir / "plugin" / "runtime" / "guard.pyz"
             ).as_posix()
    run = f'uv run -q --no-project --python ">=3.11" "{guard}" --help'
    proc, _ws = pack_jail.run(
        tmp_path, "claude-skills", f"gh --version && uv --version && {run} && echo made",
        windows=f"gh --version; uv --version; {run}; if ($LASTEXITCODE) {{ exit 1 }}; "
                "echo made")
    assert proc.returncode == 0 and "made" in proc.stdout, (proc.stdout[-2000:],
                                                            proc.stderr[-2000:])
    assert "gh version 2.105.0" in proc.stdout and "uv 0.12.23" in proc.stdout
    assert "hook" in proc.stdout


# Speaks MCP to the pack's own Chrome DevTools MCP server, started inside the jail by the
# pinned Node as its host starts it (packs.mcp_servers: its command and arguments, on Windows
# the .exe builds): initialize, its tools, a page opened, its snapshot.
DRIVER = r"""
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const [command, ...args] = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const srv = spawn(command, args, { stdio: ["pipe", "pipe", "inherit"] });
let buf = "", next = 1;
const waiting = new Map();
srv.stdout.on("data", (d) => {
  buf += d;
  let i;
  while ((i = buf.indexOf("\n")) >= 0) {
    const line = buf.slice(0, i); buf = buf.slice(i + 1);
    if (!line.trim()) continue;
    const msg = JSON.parse(line);
    if (waiting.has(msg.id)) { waiting.get(msg.id)(msg); waiting.delete(msg.id); }
  }
});
const call = (method, params) => new Promise((ok) => {
  const id = next++; waiting.set(id, ok);
  srv.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
});
(async () => {
  await call("initialize", { protocolVersion: "2025-06-18", capabilities: {},
                             clientInfo: { name: "t", version: "0" } });
  srv.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
  const tools = (await call("tools/list", {})).result.tools.map((t) => t.name);
  console.log("TOOLS " + tools.length + " " + tools.includes("new_page"));
  const page = await call("tools/call", { name: "new_page", arguments: {
    url: "data:text/html,<title>Haskap</title><h1>Berries</h1>" } });
  console.log("PAGE " + JSON.stringify(page.result || page.error).slice(0, 400));
  // The page it opened, by the number its list gives it.
  const listed = JSON.stringify(page.result || {}).match(/(\d+): Haskap/);
  const snap = await call("tools/call", { name: "take_snapshot", arguments: {
    pageId: Number(listed ? listed[1] : 1) } });
  console.log("SNAP " + JSON.stringify(snap.result || snap.error).slice(0, 2000));
  srv.kill();
  process.exit(0);
})().catch((e) => { console.log("ERR " + e); srv.kill(); process.exit(1); });
setTimeout(() => { console.log("TIMEOUT"); srv.kill(); process.exit(1); }, 240000);
"""


# In its host's real jail (offline): its skills' uv, GitHub CLI, Node and npm run, and its
# Chrome DevTools MCP server drives the pinned Chrome Headless Shell (a page opened and read);
# each its Windows build on Windows.
@pytest.mark.skipif(not _installed("sentry-skills"),
                    reason="Sentry Skills is not installed, or no sandbox")
def test_sentry_skills_runs_its_tools_and_browser_jailed(tmp_path):
    srv = packs.mcp_servers(registry.get("sentry-skills"))["chrome-devtools"]
    ws = tmp_path / "run" / "ws"
    ws.mkdir(parents=True)
    (ws / "driver.cjs").write_text(DRIVER, encoding="utf-8")
    (ws / "server.json").write_text(json.dumps([srv["command"], *srv["args"]]),
                                    encoding="utf-8")
    steps = ["uv --version", "gh --version", "npm --version", "npx --version",
             "node driver.cjs server.json"]
    proc, ws = pack_jail.run(
        tmp_path, "sentry-skills", " && ".join(steps) + " && echo made",
        windows="; ".join(f"{c}; if ($LASTEXITCODE) {{ exit 1 }}" for c in steps)
                + "; echo made",
        env={k: v for k, v in srv["env"].items()})
    out = proc.stdout
    assert proc.returncode == 0 and "made" in out, (out[-3000:], proc.stderr[-3000:])
    assert "uv 0.12.23" in out and "gh version 2.105.0" in out
    assert "TOOLS " in out and " true" in out.split("TOOLS ", 1)[1].splitlines()[0]
    assert "Berries" in out.split("SNAP ", 1)[1], out[-3000:]
