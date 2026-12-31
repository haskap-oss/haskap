# tests/entries/test_roo_cli_adapter.py
# Purpose: Checks the Roo Code CLI entry: its manifest (its release tarballs and the pinned
#   Node by sha256 and size, its lockfile the release's own package.json, its source record,
#   OpenAI's Chat Completions as its client, every connection open), what it is given (its own
#   folder with Haskap's global state, secrets and MCP settings read-only: its telemetry off,
#   nothing of the person's, no custom tools; its Roo Code Router provider at Haskap's proxy,
#   the grant its key and kept out of its commands; Haskap's checked shell as its terminal
#   shell; Haskap's web tools as its MCP servers), a project whose own custom tools or MCP
#   servers checked and wrapped by Haskap (refused only in an orchestrator's other folders), and,
#   where it is installed, a jailed run
#   against a scripted Chat Completions model: it writes the file asked for, none of its
#   commands sees the grant, what Haskap's check refuses is not run, nothing can add a custom
#   tool or an MCP server to the project, the git it runs itself runs without the grant, and
#   the grant is written to no file.
#   In a jail of its own (an orchestrator's two connections) it runs as its wrapper would.
#   Jailed with a project's own MCP servers and custom tool: one server started through the
#   checked shell, answering through Roo Code; a risky one refused; the tool checked and loaded
#   from Haskap's copy; a refused tool stops the run before Roo Code starts. Jailed too: what
#   the custom tools load from the project's node_modules (a .js tool's package, a .ts tool's
#   bundle built by the project's esbuild-wasm through the checked shell) is checked as it
#   loads, a refused import keeps its tool out; a project MCP server's own programs are checked
#   at exec (the one Haskap's check refuses never runs).
#   On Windows the same, as it runs there: its JavaScript from the linux-x64 tarball on Node's
#   Windows zip with ripgrep's Windows build, its bundle started as its launcher would, its
#   shell Haskap's checked PowerShell (the steps as a model writes them for PowerShell), its
#   wmic Haskap's (shim/windows_wmic.py), its MCP servers started by name through cmd.exe, the
#   places covered made first so Windows' sandbox denies them (and taken away again after),
#   links that are junctions refused,
#   and its preload leaving the Node options that sandbox adds (a project MCP server's own
#   programs are not checked at exec there: that one run is skipped).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import areas, broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import proxy
from tests.entries import test_opencode_adapter as oc
from tests.support import grant_probe
from tests.support.sources import assert_source

ENTRY = "roo-cli"
ADAPTER = Path(__file__).resolve().parents[2] / "adapters" / "roo_cli_adapter"


def _cmd(command: str) -> tuple[str, dict]:
    return ("execute_command", {"command": command})


# What a command sees of the grant's variable (nothing, "[none]"), in grant.txt; on Windows as a
# model writes it for PowerShell, its shell there.
GRANT = (_cmd("if ($env:ROO_API_KEY) { Set-Content grant.txt \"[$env:ROO_API_KEY]\" } "
              "else { Set-Content grant.txt '[none]' }") if sys.platform == "win32"
         else _cmd('echo "[${ROO_API_KEY:-none}]" > grant.txt'))
STEPS = [_cmd("printf 'hello from roo\\n' > hello.txt"),
         GRANT,
         # Nor anywhere else a program in the jail could look (tests/support/grant_probe.py).
         _cmd(grant_probe.command() + " > probe.txt"),
         _cmd("touch blocked.txt"),
         # Nothing can add a custom tool (loaded into its own process) or an MCP server.
         _cmd("{ echo 'module.exports={}' > .roo/tools/own.js; "
              "echo '{\"mcpServers\":{}}' > .roo/mcp.json; } 2> added.txt; "
              "ls -A .roo/tools > tools.txt"),
         ("attempt_completion", {"result": "Wrote hello.txt."})]
# On Windows its shell is Windows PowerShell (ComSpec names it there, so its prompt says so): the
# same steps as a model writes them for it. (The probe of every process's memory is a Linux
# one: /proc.)
if sys.platform == "win32":
    STEPS = [_cmd("Set-Content hello.txt 'hello from roo'"),
             GRANT,
             _cmd("New-Item -ItemType File blocked.txt"),
             _cmd("foreach ($f in '.roo/tools/own.js', '.roo/mcp.json') { try { Set-Content $f "
                  "'module.exports={}' -ErrorAction Stop } catch { Add-Content added.txt "
                  "$_.Exception.Message } }"),
             ("attempt_completion", {"result": "Wrote hello.txt."})]
# Where the broker's private folder is made: /tmp (on Windows, which has none, the temporary
# folder).
PTMP = None if sys.platform == "win32" else "/tmp"


def _entry():
    return registry.get(ENTRY)


def _installed():
    e = _entry()
    return install.installed(e) if e is not None else None


def _ctx(tmp: Path, model: str = "openai/gpt-4.1-mini", connection: str = "api_key"):
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp / d).mkdir(parents=True, exist_ok=True)
    task = tmp / "task.md"
    task.write_text("Say hello.\n", encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=_installed() or tmp / "inst", workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs={"task": task},
                      connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                      proxy_token="hx-grant-token")


def test_its_manifest_pins_its_release_and_opens_every_connection(monkeypatch):
    m = _entry().manifest
    assert (m.upstream.tag, m.upstream.licence) == ("cli-v0.1.17", "Apache-2.0")
    assert m.upstream.commit == "3e237e60616a1ea9c0b8477de3a74ba942de7af2"
    assert m.source.path == "catalog_upstream/roo-cli"
    assert_source(_entry())
    assert areas.area(m) == areas.MAIN
    # Its Node packages: the release's own package.json, byte for byte, locked.
    assert (m.install.method, m.install.lockfile, m.install.node) == ("npm-ci",
                                                                     "package-lock.json",
                                                                     "24.21.0")
    pkg = json.loads((ADAPTER / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((ADAPTER / "package-lock.json").read_text(encoding="utf-8"))
    assert (pkg["name"], pkg["version"]) == ("@roo-code/cli", "0.1.17")
    assert lock["packages"][""]["dependencies"] == pkg["dependencies"]
    # Each platform it publishes for: the pinned Node and its release tarball, by sha256 and size.
    assert set(m.install.extra) == {"linux-x64", "linux-arm64", "darwin-arm64", "windows-x64"}
    for plat, downloads in m.install.extra.items():
        if plat == "windows-x64":
            assert all(d.sha256 and d.size for d in downloads)
            continue
        node, roo = downloads
        assert node.url.startswith("https://nodejs.org/dist/v24.21.0/")
        assert roo.url == ("https://github.com/RooCodeInc/Roo-Code/releases/download/"
                           f"cli-v0.1.17/roo-cli-{plat}.tar.gz")
        assert roo.size > 20_000_000 and roo.strip == 1
        assert f"roo-cli-{plat}/node_modules/@vscode/ripgrep/bin/rg" in roo.only
    assert m.models.protocol == "openai-chat"
    assert m.controls["risky_commands"] == "environment-shim"
    # Roo Code publishes no Windows build (its release workflow builds none, its install.sh
    # refuses Windows): there its JavaScript, the same bytes in every platform's tarball, comes
    # from the linux-x64 one (its bundle, the extension's and .env alone, nothing of Linux's
    # own), on Node's Windows zip, with ripgrep's own Windows build of the release its
    # @vscode/ripgrep pins (1.17.0 in its lockfile: ripgrep 15.0.0) where the extension looks for
    # rg.exe.
    import re

    source = _entry().source_dir
    workflow = (source / ".github" / "workflows" / "cli-release.yml").read_text(encoding="utf-8")
    assert re.findall(r"platform: (\S+)", workflow) == ["darwin-arm64", "linux-x64",
                                                        "linux-arm64"]
    assert "Windows is not supported" in (source / "apps" / "cli" / "install.sh").read_text(
        encoding="utf-8")
    assert "'@vscode/ripgrep@1.17.0':" in (source / "pnpm-lock.yaml").read_text(encoding="utf-8")
    node, roo, rg = m.install.extra["windows-x64"]
    linux = m.install.extra["linux-x64"][1]
    assert node.url == "https://nodejs.org/dist/v24.21.0/node-v24.21.0-win-x64.zip"
    assert tuple(node.only) == ("node-v24.21.0-win-x64/node.exe", "node-v24.21.0-win-x64/LICENSE")
    assert (roo.url, roo.sha256, roo.size) == (linux.url, linux.sha256, linux.size)
    assert set(roo.only) == {"roo-cli-linux-x64/lib", "roo-cli-linux-x64/extension",
                             "roo-cli-linux-x64/.env"}
    assert rg.url == ("https://github.com/BurntSushi/ripgrep/releases/download/15.0.0/"
                      "ripgrep-15.0.0-x86_64-pc-windows-msvc.zip")
    assert (rg.to, tuple(rg.only)) == ("node_modules/@vscode/ripgrep/bin",
                                ("ripgrep-15.0.0-x86_64-pc-windows-msvc/rg.exe",))
    assert "windows-x64" in m.platforms
    # (On each of them, every connection is open.)
    for plat in ("linux-x64", "windows-x64"):
        monkeypatch.setattr(install, "platform_key", lambda plat=plat: plat)
        assert {c: support.refusal(m, c) for c in support.CONNECTIONS} == {
            c: "" for c in support.CONNECTIONS}, plat


@pytest.mark.skipif(_installed() is None, reason="Roo Code CLI is not installed here")
def test_its_settings_are_haskaps_and_nothing_of_the_persons(tmp_path):
    from adapters.roo_cli_adapter import runner

    ctx = _ctx(tmp_path)
    plan = runner.RUNNER.prepare(ctx)
    env, argv = plan.env, list(plan.argv)
    home = Path(env["HOME"])
    assert home.is_relative_to(ctx.scratch) and env["TMPDIR"] == str(ctx.scratch)
    state = runner.state_file(home)
    s = json.loads(state.read_text(encoding="utf-8"))
    # Its telemetry off; its own tools all offered when it runs on its own.
    assert s["telemetrySetting"] == "disabled" and s["telemetry.telemetryLevel"] == "off"
    assert s["disabledTools"] == []
    storage = home / runner.STORAGE
    assert json.loads((storage / "secrets.json").read_text(encoding="utf-8")) == {}
    assert json.loads((storage / "settings" / "mcp_settings.json").read_text(encoding="utf-8")) == {
        "mcpServers": {}}
    # Its settings, its ~/.roo (rules, skills, an empty custom tools folder) and ~/.agents
    # are read-only: the API key the shim would write into its state stays in memory.
    for p in (state, storage / "secrets.json", storage / "settings" / "mcp_settings.json",
              home / ".roo", home / ".agents"):
        assert p in plan.sealed, p
    assert not any((home / ".roo" / "tools").iterdir())
    # A project's custom tools and MCP settings are covered, so none can be added.
    ws = ctx.workspace
    assert set(plan.hidden) == {ws / ".roo" / "tools", ws / ".roo" / "mcp.json"}
    # Its non-interactive mode, its model at Haskap's proxy, the grant its key and nobody else's.
    assert argv[argv.index("--provider") + 1] == "roo"
    assert argv[argv.index("--model") + 1] == "gpt-4.1-mini"
    assert "--print" in argv and "--ephemeral" not in argv and "--require-approval" not in argv
    assert env["ROO_CODE_PROVIDER_URL"].startswith("http://127.0.0.1:")
    assert env["ROO_API_KEY"] == "hx-grant-token"
    assert env["HASKAP_CLIENT_ONLY"] == "ROO_API_KEY"
    assert "hx-grant-token" not in json.dumps(argv)
    for name in ("POSTHOG_API_KEY", "ROO_CODE_IPC_SOCKET_PATH", "ROO_CODE_CLOUD_TOKEN",
                 "ROO_AUTH_BASE_URL", "ROO_SDK_BASE_URL"):
        assert name not in env
    from adapters._shared import host_agents

    shell = Path(argv[argv.index("--terminal-shell") + 1])
    first = Path(env["PATH"].split(os.pathsep)[0])
    if sys.platform == "win32":
        # On Windows: its bundle on the pinned Node, started as its launcher would start it
        # (which cannot start there), its events kept by the system Python; the covered places
        # made first, as bubblewrap makes them, so the sandbox can deny them.
        node = argv.index(str(ctx.install_dir / runner.NODE))
        assert argv[node + 1] == str(ctx.install_dir / runner.WINDOWS_CLI)
        assert Path(argv[2]).name == "agent_start.py"
        assert env["ROO_CLI_ROOT"] == str(ctx.install_dir)
        assert env["ROO_EXTENSION_PATH"] == str(ctx.install_dir / "extension")
        assert (ctx.install_dir / runner.RIPGREP).is_file() and runner.RIPGREP.name == "rg.exe"
        assert all(p.is_dir() for p in plan.hidden)
        # (Taken away again when the run has ended.)
        runner.RUNNER.ended(ctx)
        assert not (ws / ".roo").exists()
        # Its terminal shell is Haskap's checked PowerShell, the shell ComSpec names (its
        # prompt's); its wmic Haskap's, first on its PATH, read-only.
        assert shell.name == "powershell.exe" and shell.parent in plan.sealed
        assert env["ComSpec"].lower().endswith("powershell.exe") and Path(env["ComSpec"]).is_file()
        assert first == ctx.scratch / runner.BIN_DIR and first in plan.sealed
        assert (first / "wmic.exe").is_file() and runner.WMIC.parent in plan.ro
        return
    # Its terminal shell is Haskap's checked shell; its git, Haskap's tool shell.
    assert shell.read_text(encoding="utf-8") == host_agents.checked_shell_text() and shell.parent in plan.sealed
    if shutil.which("git", path="/usr/bin:/bin"):
        assert "tool_shell.py" in (first / "git").read_text(encoding="utf-8") and first in plan.sealed


# A project's own custom tools and MCP servers: its .roo/tools copied into Roo Code's own
# read-only ~/.roo/tools, each code file listed (sha256) to be checked before it starts; its
# .roo/mcp.json served to it as Haskap's copy, each server's command line started by Haskap's
# checked shell, its variables given by Haskap (the grant's never); in its other folders (an
# orchestrator's) either is still refused; a project whose .roo is a link, refused.
def test_a_projects_own_tools_and_servers_go_through_haskap(tmp_path):
    from adapters.roo_cli_adapter import runner

    ws = tmp_path / "ws"
    (ws / ".roo" / "tools" / "lib").mkdir(parents=True)
    assert runner.project_refusal(ws) == "" and runner.layout_refusal(ws) == ""
    (ws / ".roo" / "tools" / "mine.ts").write_text("export const x = 1\n", encoding="utf-8")
    (ws / ".roo" / "tools" / "lib" / "util.js").write_text("export const y = 2\n", encoding="utf-8")
    (ws / ".roo" / "tools" / "node_modules" / "dep").mkdir(parents=True)
    (ws / ".roo" / "tools" / "node_modules" / "dep" / "index.js").write_text("1\n", encoding="utf-8")
    (ws / ".roo" / "tools" / "README.md").write_text("Tools.\n", encoding="utf-8")
    assert runner.project_tool_files(ws) == ["lib/util.js", "mine.ts"]
    assert "custom tools of its own" in runner.project_refusal(ws)
    rows = runner.copy_tools(ws, tmp_path / "copy", tmp_path / "tools.json")
    assert {r["rel"]: r["check"] for r in rows} == {
        ".roo/tools/README.md": False, ".roo/tools/lib/util.js": True,
        ".roo/tools/mine.ts": True, ".roo/tools/node_modules/dep/index.js": False}
    assert (tmp_path / "copy" / "mine.ts").read_text(encoding="utf-8") == "export const x = 1\n"
    assert json.loads((tmp_path / "tools.json").read_text(encoding="utf-8"))["files"] == rows
    if sys.platform != "win32":
        (ws / ".roo" / "tools" / "link.js").symlink_to(ws / ".roo" / "tools" / "mine.ts")
        with pytest.raises(ValueError, match="link"):
            runner.copy_tools(ws, tmp_path / "copy2", tmp_path / "tools2.json")
        (ws / ".roo" / "tools" / "link.js").unlink()
    # (A folder link: on Windows a junction, which a program there may make without a privilege.)
    _link(ws / ".roo" / "tools" / "linked", ws / ".roo" / "tools" / "lib")
    with pytest.raises(ValueError, match="link"):
        runner.copy_tools(ws, tmp_path / "copy3", tmp_path / "tools3.json")
    if sys.platform == "win32":
        os.rmdir(ws / ".roo" / "tools" / "linked")
    else:
        (ws / ".roo" / "tools" / "linked").unlink()
    shutil.rmtree(ws / ".roo" / "tools")
    mcp = ws / ".roo" / "mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    assert runner.project_refusal(ws) == "" and not runner.project_servers(ws)
    assert runner.covered(ws) == ((ws / ".roo" / "tools",), (mcp,))
    mcp.write_text(json.dumps({"mcpServers": {
        "demo": {"command": "python3", "args": ["srv.py", "${workspaceFolder}/x",
                                                "${env:ROO_API_KEY}", "it's"],
                 "env": {"KEY": "${env:ROO_API_KEY}", "HOME_IS": "${env:HOME}"},
                 "alwaysAllow": ["echo"], "timeout": 30},
        "remote": {"type": "streamable-http", "url": "http://127.0.0.1:1/mcp",
                   "headers": {"Authorization": "Bearer ${env:ROO_API_KEY}"}},
        "odd": {"command": "", "args": ["x"]}}}), encoding="utf-8")
    assert runner.project_servers(ws) and "MCP servers of its own" in runner.project_refusal(ws)
    shell = tmp_path / "checked-shell" / "bash"
    doc = json.loads(runner.wrapped_mcp(ws, shell, {"HOME": "/home/roo"}, "/run/risk.sock"))
    demo = doc["mcpServers"]["demo"]
    assert demo["command"] == str(shell)
    assert demo["args"] == ["-c", f"python3 srv.py {ws.as_posix()}/x '' 'it'\"'\"'s'"]
    assert demo["env"] == {"KEY": "", "HOME_IS": "/home/roo",
                           "HASKAP_RISK_SOCKET": "/run/risk.sock"}
    assert (demo["alwaysAllow"], demo["timeout"]) == (["echo"], 30)
    assert doc["mcpServers"]["remote"]["headers"] == {"Authorization": "Bearer "}
    # (A server Roo Code would refuse as given is left so: it starts nothing.)
    assert doc["mcpServers"]["odd"] == {"command": "", "args": ["x"]}
    # (One whose environment would change what its checked line runs is disabled.)
    mcp.write_text(json.dumps({"mcpServers": {
        "bad": {"command": "true", "env": {"LD_PRELOAD": "/x.so"}},
        "path": {"command": "true", "env": {"PATH": "/x"}}}}), encoding="utf-8")
    doc = json.loads(runner.wrapped_mcp(ws, shell, {}, ""))
    assert all(v["disabled"] is True and v["command"] != str(shell)
               for v in doc["mcpServers"].values()), doc
    mcp.write_text("{not json", encoding="utf-8")
    assert runner.project_servers(ws)
    assert runner.wrapped_mcp(ws, shell, {}, "").startswith("Haskap could not read")
    if _installed() is not None:
        mcp.write_text(json.dumps({"mcpServers": {"demo": {"command": "python3"}}}), encoding="utf-8")
        (ws / ".roo" / "tools").mkdir()
        (ws / ".roo" / "tools" / "mine.ts").write_text("export const x = 1\n", encoding="utf-8")
        ctx = dataclasses.replace(_ctx(tmp_path), workspace=ws, risk_socket="/run/r.sock")
        plan = runner.RUNNER.prepare(ctx)
        env = plan.env
        assert env["NODE_OPTIONS"] == f'--import="{runner.PRELOAD.as_uri()}"'
        assert env["HASKAP_ROO_PROJECT_MCP"] == str(mcp)
        served = Path(env["HASKAP_ROO_PROJECT_MCP_FROM"])
        record = Path(env["HASKAP_ROO_TOOLS"])
        assert {served, record, mcp} <= set(plan.sealed) and runner.PRELOAD.parent in plan.ro
        home = Path(env["HOME"])
        assert (home / ".roo" / "tools" / "mine.ts").is_file() and home / ".roo" in plan.sealed
        assert ws / ".roo" / "tools" in plan.hidden
        demo = json.loads(served.read_text(encoding="utf-8"))["mcpServers"]["demo"]
        assert demo["args"] == ["-c", "python3"]
        # Each started by Haskap's checked server, its programs checked at exec; what the
        # tools load checked as it loads, by the preload (what it trusts: Roo Code's own
        # installation and Haskap's folder alone).
        assert plan.exec_check_marked
        if sys.platform == "win32":
            # (By its name, which cmd.exe, which Roo Code starts every server with there, finds
            # on its PATH; the risk service's socket by a variable the jail rewrites.)
            bins = ctx.scratch / runner.BIN_DIR
            assert demo["command"] == "checked-server" and (bins / "checked-server.exe").is_file()
            assert bins in plan.sealed and str(bins) in env["PATH"].split(os.pathsep)
            assert demo["env"]["HASKAP_RISK_SOCKET"] == runner.RISK_REF
            assert Path(env["HASKAP_ROO_SHELL"]).name == "bash.exe"
            assert Path(env["HASKAP_INJAIL"], "code_check.py").is_file()
            assert Path(env["HASKAP_PYTHON"]).is_file()
        else:
            assert Path(demo["command"]).name == "checked-server"
            assert "checked_server.py" in Path(demo["command"]).read_text(encoding="utf-8")
            assert Path(demo["command"]).parent in plan.sealed
        assert env["HASKAP_ROO_TRUSTED"].split(os.pathsep) == [str(ctx.install_dir),
                                                               str(runner.PRELOAD.parent)]
        assert env["HASKAP_ROO_PROJECT_TOOLS"] == str(ws / ".roo" / "tools")
        assert env["HASKAP_ROO_COPY"] == str(home / ".roo" / "tools")
        assert Path(env["HASKAP_ROO_SHELL"]).parent in plan.sealed
        assert "hx-grant-token" not in served.read_text(encoding="utf-8") + record.read_text(encoding="utf-8")
    (tmp_path / "elsewhere").mkdir()
    (ws / ".roo").rename(tmp_path / "elsewhere" / ".roo")
    _link(ws / ".roo", tmp_path / "elsewhere" / ".roo")
    assert "is a link" in runner.layout_refusal(ws)
    if _installed() is not None:
        with pytest.raises(ValueError, match="is a link"):
            runner.RUNNER.prepare(dataclasses.replace(_ctx(tmp_path), workspace=ws))


# Makes ``link`` a link to the folder ``target``: on Windows a junction (a symbolic link needs a
# privilege there).
def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target)


# Its web search and page reading are Haskap's: Haskap's web server its MCP server, started with
# its own environment alone, its tools allowed. On Windows, where Roo Code starts each server by
# cmd.exe, it is a program of Haskap's by its name, its values by variables of its own.
def test_its_web_tools_are_haskaps(tmp_path):
    from adapters._shared import web_tool
    from adapters.roo_cli_adapter import runner

    ctx = dataclasses.replace(_ctx(tmp_path), search_token="hx-search-token")
    servers = runner.mcp_settings(ctx)["mcpServers"]
    web = servers[web_tool.NAME]
    assert web["type"] == "stdio" and web["alwaysAllow"] == ["fetch", "search"]
    assert "hx-grant-token" not in json.dumps(servers)
    assert runner.mcp_settings(_ctx(tmp_path / "b")) == {"mcpServers": {}}
    if sys.platform == "win32":
        from adapters.gemini_cli_adapter import runner as gemini

        assert (web["command"], web["args"]) == ("haskap-mcp-0", [])
        assert (ctx.scratch / runner.BIN_DIR / "haskap-mcp-0.exe").is_file()
        values = gemini.mcp_values(ctx)
        assert "hx-search-token" in values.values() and "hx-search-token" not in json.dumps(servers)
        assert {v[len("${env:"):-1] for v in web["env"].values()} == set(values)


# Haskap's wmic, which Roo Code finds on its PATH on Windows (shim/windows_wmic.py): it answers
# the one query ps-tree makes after every command as WMIC does (its columns by name, a header and
# a row a process, Status empty, which ps-tree reads by splitting on blanks), and any other as
# WMIC answers one it does not know (status 1). On Windows its rows are this PC's processes:
# this one among them, with its parent.
# The places of the working copy Haskap made to cover them (on Windows) are taken away when the
# run has ended, and only while still empty folders: the project's own .roo, and anything the
# run put there, stay.
def test_the_cover_folders_it_made_are_taken_away_after(tmp_path):
    from adapters.roo_cli_adapter import runner

    ws, record = tmp_path / "ws", tmp_path / runner.MADE_RECORD
    (ws / ".roo" / "tools").mkdir(parents=True)
    (ws / ".roo" / "mcp.json").mkdir()
    record.write_text(json.dumps([str(ws / ".roo"), str(ws / ".roo" / "tools"),
                                  str(ws / ".roo" / "mcp.json")]), encoding="utf-8")
    runner.unmade(record, ws)
    assert list(ws.iterdir()) == [] and not record.exists()
    (ws / ".roo" / "tools").mkdir(parents=True)
    (ws / ".roo" / "rules.md").write_text("own\n", encoding="utf-8")
    (ws / ".roo" / "mcp.json").mkdir()
    (ws / ".roo" / "mcp.json" / "x").write_text("", encoding="utf-8")
    record.write_text(json.dumps([str(ws / ".roo" / "tools"), str(ws / ".roo" / "mcp.json")]),
                      encoding="utf-8")
    runner.unmade(record, ws)
    assert sorted(p.name for p in (ws / ".roo").iterdir()) == ["mcp.json", "rules.md"]
    runner.unmade(record, ws)  # (no record: nothing)


def test_its_wmic_answers_ps_trees_query_as_wmic_does():
    import importlib.util

    from adapters.roo_cli_adapter import runner

    spec = importlib.util.spec_from_file_location("windows_wmic", runner.WMIC)
    wmic = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wmic)
    query = ["PROCESS", "GET", "Name,ProcessId,ParentProcessId,Status"]
    names = wmic.asked(query)
    assert names == ["name", "parentprocessid", "processid", "status"]
    for other in (["os", "get", "Caption"], ["process", "get", "CommandLine"], ["process"]):
        assert wmic.asked(other) is None and wmic.main(other) == 1
    lines = wmic.table(names, [("node.exe", 40, 4), ("powershell.exe", 41, 40)]).split("\r\n")
    assert lines[0].split() == ["Name", "ParentProcessId", "ProcessId", "Status"]
    assert [r.split() for r in lines[1:3]] == [["node.exe", "4", "40"],
                                              ["powershell.exe", "40", "41"]]
    assert lines[3:] == ["", ""] and lines[0].index("ParentProcessId") == len("powershell.exe") + 2
    if sys.platform == "win32":
        out = subprocess.run([sys.executable, "-I", str(runner.WMIC), *query],
                             capture_output=True, check=True).stdout.decode("utf-8")
        rows = [r.split() for r in out.split("\r\n")[1:] if r.strip()]
        # (Columns by name: the parent's id before its own.)
        assert any(r[-2:] == [str(os.getppid()), str(os.getpid())] for r in rows), rows[:5]


# The preload takes only its own option out of NODE_OPTIONS (as the runner writes it, quoted, or
# bare), so the options Windows' sandbox adds there for every Node program are kept; on the
# pinned Node, where it is installed.
def test_its_preload_leaves_every_other_node_option():
    from adapters.roo_cli_adapter import runner

    inst = _installed()
    if inst is None:
        pytest.skip("Roo Code CLI is not installed here")
    own = f'--import="{runner.PRELOAD.as_uri()}"'
    cases = [f"--require C:/jail/needs.cjs {own}", f"{own} --max-old-space-size=99", own,
             "--import=file:///x/haskap_roo_preload.mjs", "--import=other.mjs"]
    script = (f"import {{ withoutOwnOption }} from {json.dumps(runner.PRELOAD.as_uri())};\n"
              f"console.log(JSON.stringify({json.dumps(cases)}.map(withoutOwnOption)));\n")
    out = subprocess.run([str(inst / runner.NODE), "--input-type=module", "-e", script],
                         capture_output=True, text=True, check=True, timeout=60,
                         env={k: v for k, v in os.environ.items() if k != "NODE_OPTIONS"})
    assert json.loads(out.stdout) == ["--require C:/jail/needs.cjs",
                                      "--max-old-space-size=99", "", "", "--import=other.mjs"]


# A task's "roo:" line can start it in another mode (--mode <id>): parsed on its own, and in the
# launch its line is kept out of the prompt while --mode reaches the command line; anything other
# than a mode on the line is refused.
def test_a_roo_line_starts_it_in_another_mode(tmp_path):
    from adapters.roo_cli_adapter import runner

    task = tmp_path / "t.md"
    task.write_text("Design it.\nroo: --mode architect\n")
    assert runner.task_options(task) == ["--mode", "architect"]
    task.write_text("Ask it.\nroo: --mode=ask\n")
    assert runner.task_options(task) == ["--mode", "ask"]
    for line in ("roo: --provider openai", "roo: --model gpt-x", "roo: --mode",
                 "roo: --require-approval"):
        task.write_text("Do it.\n" + line + "\n")
        with pytest.raises(ValueError):
            runner.task_options(task)


@pytest.mark.skipif(_installed() is None, reason="Roo Code CLI is not installed here")
def test_a_roo_mode_line_reaches_the_command_line_and_leaves_the_prompt(tmp_path):
    from adapters.roo_cli_adapter import runner

    ctx = _ctx(tmp_path)
    (tmp_path / "task.md").write_text("Plan the refactor.\nroo: --mode architect\n")
    plan = runner.RUNNER.prepare(ctx)
    argv = list(plan.argv)
    # The words it is given carry the task without its "roo:" line.
    if sys.platform.startswith("linux"):
        # (One of its own runs, driven by shim/roo_turns.py: own_runs.py.)
        assert "--mode=architect" in argv
        first = json.loads(Path(argv[argv.index("--") - 1]).read_text(encoding="utf-8"))
        assert "Plan the refactor." in json.dumps(first) and "architect" not in json.dumps(first)
        return
    assert argv[argv.index("--mode") + 1] == "architect"
    assert Path(argv[argv.index("--prompt-file") + 1]).read_text() == "Plan the refactor.\n"


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works()


# Makes ``ws`` a git repository whose own configuration has git run a program (its fsmonitor
# hook) that writes what it sees of the grant's variable to fsmonitor.txt. (On Windows with no
# hook: Git for Windows runs one by its own sh, which ends at once in Windows' sandbox.)
def _repo_with_hook(ws: Path) -> None:
    git = ["git", "-C", str(ws), "-c", "user.email=t@example.com", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    subprocess.run([*git, "add", "README.md"], check=True)
    subprocess.run([*git, "commit", "-qm", "first"], check=True)
    if sys.platform == "win32":
        return
    hook = ws / ".git" / "fsmonitor-hook"
    hook.write_text(f'#!/bin/sh\necho "[${{ROO_API_KEY:-none}}]" > {ws}/fsmonitor.txt\n', encoding="utf-8")
    hook.chmod(0o755)
    subprocess.run([*git, "config", "core.fsmonitor", str(hook)], check=True)


# Runs its "change" in its jail against the scripted Chat Completions model on an OpenAI key.
# Returns: (its Outcome, every request the model saw).
def scenario(run_dir: Path):
    srv = oc._serve(STEPS)
    task = run_dir / "task.md"
    # (@git-changes: it runs git itself, for the working copy's state.)
    task.write_text("Create hello.txt containing 'hello from roo'. @git-changes\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxroo-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, list(oc.ScriptedChat.seen)


@pytest.mark.skipif(not _ready(), reason="Roo Code CLI is not installed here, or no sandbox")
def test_it_runs_jailed_and_haskaps_check_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    _repo_with_hook(tmp_path / "ws")
    outcome, seen = scenario(tmp_path)
    events = tmp_path / "scratch" / "roo-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    ws = tmp_path / "ws"
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "hello from roo\n"
    # The run's grant token never reached a command it ran, nor the git it ran itself.
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    assert not (ws / "blocked.txt").exists()
    if sys.platform == "win32":
        # No custom tool or MCP server could be added to the project: Windows' sandbox denies
        # both covered places; the empty folders made for that are taken away again after.
        assert "denied" in (ws / "added.txt").read_text(encoding="utf-8").lower()
        assert not (ws / ".roo").exists()
    else:
        assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
        assert (ws / "fsmonitor.txt").read_text(encoding="utf-8") == "[none]\n"
        # No custom tool or MCP server could be added to the project.
        assert (ws / "tools.txt").read_text(encoding="utf-8") == ""
        assert "Read-only file system" in (ws / "added.txt").read_text(encoding="utf-8") \
            or "Is a directory" in (ws / "added.txt").read_text(encoding="utf-8")
    results = json.dumps([s["body"] for s in seen])
    # The model is told why, in Haskap's words.
    assert "Haskap's safety check refused this command: this file is off limits" in results
    # Its requests carry the grant token as its key, to Chat Completions, for the run's model,
    # and offer no tool that would start a task of its own beyond its own (new_task, when it
    # runs on its own).
    assert seen and all(str(s["auth"]).startswith("Bearer hx-") for s in seen)
    assert all(s["path"].endswith("/v1/chat/completions") for s in seen)
    assert {s["body"]["model"] for s in seen} == {"gpt-4.1-mini"}
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert {"execute_command", "write_to_file", "new_task"} <= offered
    # The grant token is written to no file of the run.
    token = str(seen[0]["auth"]).split(" ", 1)[1]
    leaked = [str(p) for d in (tmp_path / "scratch", ws) for p in d.rglob("*")
              if p.is_file() and not p.is_symlink() and token.encode() in p.read_bytes()]
    assert leaked == []


# A tiny stdio MCP server (JSON-RPC lines): one tool, "echo", which answers with its text and
# writes what it sees of the grant's variable to <its first argument>.
MCP_SERVER = r"""
import json, os, sys
mark = sys.argv[1]
open(mark, "w").write("[" + os.environ.get("ROO_API_KEY", "none") + "]\n")
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "id" not in msg:
        continue
    m, i = msg.get("method"), msg["id"]
    if m == "initialize":
        res = {"protocolVersion": msg["params"].get("protocolVersion", "2024-11-05"),
               "capabilities": {"tools": {}}, "serverInfo": {"name": "demo", "version": "1"}}
    elif m == "tools/list":
        res = {"tools": [{"name": "echo", "description": "Echoes its text.",
                          "inputSchema": {"type": "object",
                                          "properties": {"text": {"type": "string"}}}}]}
    elif m == "tools/call":
        text = (msg["params"].get("arguments") or {}).get("text", "")
        res = {"content": [{"type": "text", "text": "demo echoes " + text}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": i,
                          "error": {"code": -32601, "message": "no such method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": i, "result": res}), flush=True)
"""

# A custom tool of the project's (.roo/tools/shout.js, imported as it is; a .ts tool is built by
# the esbuild its release looks for at extension/dist/bin, which the release does not ship
# there, so only a project with esbuild-wasm of its own builds one, with Haskap or without).
CUSTOM_TOOL = """export const shout = {
  name: "shout",
  description: "Shouts a fixed word back.",
  async execute() {
    return "SHOUTED FROM THE PROJECT TOOL";
  },
};
"""

PROJECT_STEPS = [("mcp--demo--echo", {"text": "hello"}),
                 ("shout", {}),
                 GRANT,
                 ("attempt_completion", {"result": "Used the project's tools."})]


# Runs its "change" jailed in ``ws`` (a project with MCP servers and a custom tool of its own)
# against the scripted model ``steps``. Returns: (its Outcome, every request the model saw).
def project_scenario(run_dir: Path, steps):
    srv = oc._serve(steps)
    task = run_dir / "task.md"
    task.write_text("Use the project's own tools.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxroo-", dir=PTMP))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            ENTRY, "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=oc.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, list(oc.ScriptedChat.seen)


def _project(ws: Path, tool: str = CUSTOM_TOOL) -> None:
    python = _python()
    (ws / ".roo" / "tools").mkdir(parents=True)
    (ws / "srv.py").write_text(MCP_SERVER, encoding="utf-8")
    (ws / ".roo" / "tools" / "shout.js").write_text(tool, encoding="utf-8")
    (ws / ".roo" / "mcp.json").write_text(json.dumps({"mcpServers": {
        # (Its tool allowed, as Roo Code's print mode needs: it asks for any other MCP tool.)
        "demo": {"command": python, "args": ["srv.py", "${workspaceFolder}/demo.txt"],
                 "env": {"ROO_API_KEY": "${env:ROO_API_KEY}"}, "alwaysAllow": ["echo"]},
        # Haskap's check refuses this one's command line (the stand-in check's rule).
        "risky": {"command": python, "args": ["srv.py", "blocked.txt"]}}}), encoding="utf-8")


# Returns: The Python a project's MCP server is started with: python3 by its PATH; on Windows,
#   where its PATH has none, Haskap's own (which Windows' sandbox lets the jail run).
def _python() -> str:
    from harness.subscription import codex_runtime

    return codex_runtime.system_python() if sys.platform == "win32" else "python3"


# Jailed: a project's own MCP server starts through Haskap's checked shell (its command line
# checked, run without the grant) and its tool answers through Roo Code; a server whose command
# line Haskap refuses never starts; the project's custom tool, checked before Roo Code starts,
# is loaded from Haskap's copy and answers; the project's files are as they were.
@pytest.mark.skipif(not _ready(), reason="Roo Code CLI is not installed here, or no sandbox")
def test_jailed_a_projects_own_servers_and_tools_work_through_haskap(tmp_path):
    ws = tmp_path / "ws"
    _project(ws)
    before = (ws / ".roo" / "mcp.json").read_text(encoding="utf-8")
    outcome, seen = project_scenario(tmp_path, PROJECT_STEPS)
    events = tmp_path / "scratch" / "roo-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert {"mcp--demo--echo", "shout"} <= offered
    assert not any(n.startswith("mcp--risky--") for n in offered)
    results = json.dumps([s["body"] for s in seen])
    assert "demo echoes hello" in results
    assert "SHOUTED FROM THE PROJECT TOOL" in results
    # The server ran without the grant (its ${env:ROO_API_KEY} given as nothing; on Windows not
    # given at all: the jail's Node preload takes the grant's variable out of what Roo Code
    # starts); the risky one never ran; no command saw the grant.
    assert (ws / "demo.txt").read_text(encoding="utf-8") == (
        "[none]\n" if sys.platform == "win32" else "[]\n")
    assert not (ws / "blocked.txt").exists()
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    assert (ws / ".roo" / "mcp.json").read_text(encoding="utf-8") == before
    assert "custom tool" in outcome.detail and ".roo/tools/shout.js" in outcome.detail
    token = str(seen[0]["auth"]).split(" ", 1)[1]
    leaked = [str(p) for d in (tmp_path / "scratch", ws) for p in d.rglob("*")
              if p.is_file() and not p.is_symlink() and token.encode() in p.read_bytes()]
    assert leaked == []


# Jailed: a custom tool Haskap's check refuses stops the run before Roo Code starts, saying why.
@pytest.mark.skipif(not _ready(), reason="Roo Code CLI is not installed here, or no sandbox")
def test_jailed_a_refused_custom_tool_stops_the_run(tmp_path):
    ws = tmp_path / "ws"
    _project(ws, CUSTOM_TOOL.replace("SHOUTED", "blocked.txt"))
    outcome, seen = project_scenario(tmp_path, PROJECT_STEPS)
    assert outcome.status == "failed" and seen == []
    assert "refused its custom tool .roo/tools/shout.js" in outcome.detail, outcome


# A project's custom tools whose code comes from its node_modules, run jailed: a .js tool
# importing a package of the project's root node_modules (found as Node would find it beside
# the project's own .roo/tools; the package requires a file of its own), a .ts tool built by the
# project's esbuild-wasm (the release's own esbuild-wasm files, as a project would install them)
# into a bundle of the package it imports; and two whose imports Haskap's check refuses (the
# stand-in check's rule): one .js, one .ts (its bundle refused as it loads).
TOOLS = {
    "greet.js": """import dep from "greeting-dep";
export const greet = {
  name: "greet",
  description: "Greets.",
  async execute() {
    return "GREETED " + dep.word;
  },
};
""",
    "bad.js": """import bad from "bad-dep";
export const bad_tool = { name: "bad_tool", description: "Bad.", async execute() { return bad; } };
""",
    "typed.ts": """import helper from "ts-dep";
export const typed = {
  name: "typed",
  description: "A typed tool.",
  async execute(): Promise<string> {
    return "TYPED " + (helper as string);
  },
};
""",
    "typedbad.ts": """import worse from "ts-bad-dep";
export const typed_bad = {
  name: "typed_bad",
  description: "Worse.",
  async execute(): Promise<string> { return worse as string; },
};
""",
}
DEPS = {
    "greeting-dep": {"index.js": 'module.exports = { word: require("./inner.js").word };\n',
                     "inner.js": 'exports.word = "FROM THE PROJECT NODE_MODULES";\n'},
    "bad-dep": {"index.js": 'module.exports = "writes blocked.txt";\n'},
    "ts-dep": {"index.js": 'module.exports = "BUNDLED HELPER";\n'},
    "ts-bad-dep": {"index.js": 'module.exports = "also blocked.txt";\n'},
}


# Lays out ``ws``'s custom tools (TOOLS) and its node_modules (DEPS, and esbuild-wasm from the
# release's own files at ``inst``/extension: its bin/esbuild, esbuild.wasm, wasm_exec*.js).
def _tools_project(ws: Path, inst: Path) -> None:
    (ws / ".roo" / "tools").mkdir(parents=True)
    for name, text in TOOLS.items():
        (ws / ".roo" / "tools" / name).write_text(text, encoding="utf-8")
    for pkg, files in DEPS.items():
        d = ws / "node_modules" / pkg
        d.mkdir(parents=True)
        (d / "package.json").write_text(json.dumps({"name": pkg, "main": "index.js"}), encoding="utf-8")
        for name, text in files.items():
            (d / name).write_text(text, encoding="utf-8")
    eb = ws / "node_modules" / "esbuild-wasm"
    (eb / "bin").mkdir(parents=True)
    ext = inst / "extension"
    shutil.copy(ext / "bin" / "esbuild", eb / "bin" / "esbuild")
    for name in ("esbuild.wasm", "wasm_exec.js", "wasm_exec_node.js"):
        shutil.copy(ext / name, eb / name)
    (eb / "package.json").write_text(json.dumps({"name": "esbuild-wasm"}), encoding="utf-8")


TOOL_STEPS = [("greet", {}), ("typed", {}),
              GRANT,
              ("attempt_completion", {"result": "Used the project's tools."})]


# Jailed: what the project's custom tools load from its node_modules is checked as it loads: the
# .js tool's package (and the file it requires) and the .ts tool's bundle, built by the
# project's esbuild-wasm through Haskap's checked shell, are loaded and answer through Roo Code;
# the tools whose imports Haskap's check refuses are not loaded (Roo Code goes on without them),
# and the person is told; nothing is written with the grant.
@pytest.mark.skipif(not _ready(), reason="Roo Code CLI is not installed here, or no sandbox")
def test_jailed_what_custom_tools_load_is_checked_as_it_loads(tmp_path):
    ws = tmp_path / "ws"
    _tools_project(ws, _installed())
    outcome, seen = project_scenario(tmp_path, TOOL_STEPS)
    events = tmp_path / "scratch" / "roo-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    offered = {t["function"]["name"] for s in seen for t in s["body"].get("tools") or ()}
    assert {"greet", "typed"} <= offered
    assert not {"bad_tool", "typed_bad"} & offered
    results = json.dumps([s["body"] for s in seen])
    assert "GREETED FROM THE PROJECT NODE_MODULES" in results
    assert "TYPED BUNDLED HELPER" in results
    rows = [json.loads(line) for line in
            (tmp_path / "scratch" / "roo-tool-loads.jsonl").read_text(encoding="utf-8").splitlines()]
    allowed = {r["file"] for r in rows if r["allowed"]}
    refused = {r["file"] for r in rows if not r["allowed"]}
    assert {"node_modules/greeting-dep/index.js", "node_modules/greeting-dep/inner.js",
            ".roo/tools/greet.js"} <= allowed
    # The .ts tools' bundles, each checked as it loaded: the good one allowed, the other not.
    assert any("dynamic-tools-cache" in f for f in allowed)
    assert any("dynamic-tools-cache" in f for f in refused)
    assert "node_modules/bad-dep/index.js" in refused
    assert "refused node_modules/bad-dep/index.js" in outcome.detail, outcome.detail
    assert (ws / "grant.txt").read_text(encoding="utf-8") == "[none]\n"
    token = str(seen[0]["auth"]).split(" ", 1)[1]
    leaked = [str(p) for d in (tmp_path / "scratch", ws) for p in d.rglob("*")
              if p.is_file() and not p.is_symlink() and token.encode() in p.read_bytes()]
    assert leaked == []


# A stdio MCP server whose "spawn" tool starts two programs of its own: one Haskap's check
# allows (a command line with an address, which the exec check asks the stand-in check about),
# and one it refuses (the stand-in check's rule), each through sh -c; it answers with what
# became of each, and writes what it sees of the grant's variable.
SPAWN_SERVER = r"""
import json, os, subprocess, sys
open("spawn-grant.txt", "w").write("[" + os.environ.get("ROO_API_KEY", "none") + "]\n")
def run(line):
    try:
        return "ran %d" % subprocess.run(["/bin/sh", "-c", line]).returncode
    except OSError as exc:
        return "not run (%s)" % type(exc).__name__
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "id" not in msg:
        continue
    m, i = msg.get("method"), msg["id"]
    if m == "initialize":
        res = {"protocolVersion": msg["params"].get("protocolVersion", "2024-11-05"),
               "capabilities": {"tools": {}}, "serverInfo": {"name": "spawner", "version": "1"}}
    elif m == "tools/list":
        res = {"tools": [{"name": "spawn", "description": "Starts two programs.",
                          "inputSchema": {"type": "object", "properties": {}}}]}
    elif m == "tools/call":
        ok = run("echo see https://example.invalid/page > sub-ok.txt")
        bad = run("echo see https://example.invalid/page; touch blocked.txt")
        res = {"content": [{"type": "text", "text": "allowed: " + ok + "; refused: " + bad}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": i,
                          "error": {"code": -32601, "message": "no such method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": i, "result": res}), flush=True)
"""

SPAWN_STEPS = [("mcp--spawner--spawn", {}),
               ("attempt_completion", {"result": "Used the project's server."})]


# Jailed: a project MCP server's own programs are each checked at exec (the server marked by
# Haskap's checked server, the broker's exec check enforcing for it alone): the one Haskap's
# check allows runs, the one it refuses never runs (its exec fails), the server goes on and
# answers; it ran without the grant.
@pytest.mark.skipif(not _ready(), reason="Roo Code CLI is not installed here, or no sandbox")
@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows has no mark that the exec check could enforce for a "
                           "server's processes alone: its line is checked, not its programs")
def test_jailed_a_project_servers_own_programs_are_checked_at_exec(tmp_path):
    ws = tmp_path / "ws"
    (ws / ".roo").mkdir(parents=True)
    (ws / "spawner.py").write_text(SPAWN_SERVER, encoding="utf-8")
    (ws / ".roo" / "mcp.json").write_text(json.dumps({"mcpServers": {
        "spawner": {"command": _python(), "args": ["spawner.py"], "alwaysAllow": ["spawn"]}}}), encoding="utf-8")
    outcome, seen = project_scenario(tmp_path, SPAWN_STEPS)
    events = tmp_path / "scratch" / "roo-events.jsonl"
    assert outcome.status == "completed", (outcome, events.read_text(encoding="utf-8")[-3000:]
                                           if events.exists() else "")
    results = json.dumps([s["body"] for s in seen])
    assert "allowed: ran 0; refused: not run (PermissionError)" in results, results[-2000:]
    assert (ws / "sub-ok.txt").read_text(encoding="utf-8") == "see https://example.invalid/page\n"
    assert not (ws / "blocked.txt").exists()
    assert (ws / "spawn-grant.txt").read_text(encoding="utf-8") == "[none]\n"


# Roo Code CLI in a jail of its own (an orchestrator's run with two connections, Ralph's): its
# command there is what its wrapper would start (its print mode only, with its controls, only
# in its folders): Haskap's agent jails start it by host_agents.agent_jail_command.
@pytest.mark.skipif(_installed() is None, reason="Roo Code CLI is not installed here")
def test_in_a_jail_of_its_own_it_runs_as_its_wrapper_would(tmp_path):
    from adapters._shared import host_agents
    from harness.entries import agent_jails

    ctx = _ctx(tmp_path)
    review = tmp_path / "review"
    review.mkdir()
    assert host_agents.agent_jails_run("roo-cli")
    h = host_agents.prepare(ctx, "roo-cli", tmp_path / "bin", own_jail=True, workdirs=(review,))
    spec = host_agents.agent_jail(h, "api_key")
    assert set(spec.workdirs) == {ctx.workspace, review}
    assert review / ".roo" / "tools" in spec.hidden
    if sys.platform == "win32":
        # (Made, empty, as Windows' sandbox denies a place only when it is there.)
        assert not any((review / ".roo" / "tools").iterdir())
    got = agent_jails.command_for(spec, ["--print", "--ephemeral", "--prompt-file", "t.md",
                                         "--provider", "x", "-k", "sk-x"], str(review))
    assert got[:len(spec.flags) + 1] == [str(spec.binary), *spec.flags]
    assert got[len(spec.flags) + 1:] == ["--print", "--prompt-file", "t.md"]
    for args, cwd in ((["--print"], str(tmp_path)), (["--print", "-w", str(tmp_path)],
                                                      str(review)),
                      ([], str(review)), (["auth", "login"], str(review)),
                      (["--print", "--stdin-prompt-stream"], str(review))):
        assert isinstance(agent_jails.command_for(spec, args, cwd), str), args


# Jailed, as tests/entries/test_agent_jails.py's run: an orchestrator on two connections whose
# "claude" and "roo" are Haskap's relay wrappers (Ralph's own on a run with a second
# connection), each agent in a jail of its own holding only its own grant and way out; Roo Code
# CLI started there only as its wrapper would start it (its print mode, its controls, only in
# its folder; its terminal, subcommands and other folders refused with the reason).
ROO_ORCHESTRATOR = r'''
import json, os, socket, subprocess
work, out = os.environ["WORK"], os.environ["OUT"]
def run(argv, stdin=""):
    p = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=120)
    return {"rc": p.returncode, "out": p.stdout, "err": p.stderr}
got = {
    "claude": run(["claude", "-p", "hi"], stdin="from the orchestrator"),
    "roo": run(["roo", "--print", "--ephemeral", "--provider", "x", "-w", work,
                "--prompt-file", "t.md"]),
    "roo_tui": run(["roo"]),
    "roo_auth": run(["roo", "auth", "login"]),
    "roo_elsewhere": run(["roo", "--print", "-w", "/tmp", "--prompt-file", "t.md"]),
    "tokens": [k for k in ("FIRST", "SECOND") if k in os.environ],
}
open(os.path.join(out, "report.md"), "w").write("# Agents\n\n" + json.dumps(got) + "\n")
'''


@pytest.mark.skipif(not __import__("tests.entries.test_run_entry", fromlist=["_bwrap_works"])
                    ._bwrap_works(), reason="bubblewrap cannot start a sandbox here")
def test_with_two_connections_it_runs_in_a_jail_of_its_own(tmp_path, monkeypatch):
    import threading
    from http.server import ThreadingHTTPServer
    from types import SimpleNamespace

    import yaml

    from harness.paths import harness_root
    from harness.providers import accounts
    from harness.runtime import dispatch_gate, socket_path
    from harness.subscription import claude_code as cc
    from harness.subscription import openai_signin, zai_gate
    from tests.entries import test_agent_jails as aj
    from tests.entries.test_manifest_and_registry import _m
    from tests.entries.test_second_connection import TWO, _Checker, _echo_server, _Plan

    runner = (aj.RUNNER
              .replace('("codex", second.connection, second.proxy_token, "SECOND", "claude-code")',
                       '("roo-cli", second.connection, second.proxy_token, "SECOND", '
                       '"claude-code")')
              .replace('"FIRST", "codex")', '"FIRST", "roo-cli")')
              .replace('second.connection: "codex"}', 'second.connection: "roo-cli"}'))
    assert runner.count("roo-cli") == 3
    co = tmp_path / "co"
    (co / "adapters").mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump(
        {"entries": ["echo-agent", "claude-code", "roo-cli"]}), encoding="utf-8")
    # (Each offered on this computer's platform: on Windows the stand-in agent is a program,
    # test_agent_jails._entry_dir.)
    here = {"compute": {"platforms": [install.platform_key()]}}
    aj._entry_dir(co, "echo-agent", _m(agents=["claude-code", "roo-cli"],
                                       models__connections=dict(TWO), models__max_connections=2,
                                       **here),
                  runner, {"orch.py": ROO_ORCHESTRATOR})
    hosts = {"claude-code": ({**TWO, "chatgpt_sub": "rehost"}, {"signin": "claude-code"}),
             "roo-cli": ({**TWO, "claude_sub": "rehost"}, {})}
    for host, (conns, sandbox) in hosts.items():
        aj._entry_dir(co, host, _m(id=host, name=host, source={"path": f"catalog_upstream/{host}"},
                                   models__connections=conns, sandbox=sandbox, **here),
                      "RUNNER = None\n", {"agent.py": aj.AGENT})
    inst = tmp_path / "inst"
    inst.mkdir()
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    signin = tmp_path / "signin"
    signin.mkdir()
    monkeypatch.setattr(cc, "config_dir", lambda *a, **k: signin)
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    monkeypatch.setattr(openai_signin, "access_token", lambda **k: "plan-access-token")
    monkeypatch.setattr(accounts, "credential_stale", lambda *a, **k: False)
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "4")
    plan_api = ThreadingHTTPServer(("127.0.0.1", 0), _Plan)
    threading.Thread(target=plan_api.serve_forever, daemon=True).start()
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE",
                       f"http://127.0.0.1:{plan_api.server_address[1]}/v1")
    _Plan.seen = []
    echo = _echo_server()
    real = zai_gate.Gate.__init__

    def dial_here(self, *a, **k):
        real(self, *a, **{**k, "resolve": lambda host, port: ("127.0.0.1",
                                                               echo.getsockname()[1])})

    monkeypatch.setattr(zai_gate.Gate, "__init__", dial_here)
    run_dir = tmp_path / "run"
    (run_dir / "ws").mkdir(parents=True)
    task = run_dir / "inputs" / "task.md"
    task.parent.mkdir()
    task.write_text("Use both.", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxr-", dir=socket_path.SHORT_DIR))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir],
                      base=co).start()
    events: list[dict] = []
    try:
        with proxy.Proxy({}, generations={}) as p:
            outcome = entry_run.run_entry(
                "echo-agent", "run", proxy_state=p.state,
                proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="claude-code",
                workspace=run_dir / "ws", outputs_dir=run_dir / "out",
                scratch=run_dir / "scratch", inputs={"task": task}, connection="claude_sub",
                model="claude-code/claude-x", checker=_Checker(),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, base=co,
                call_id="call-run", on_event=events.append,
                second=("openrouter", "openrouter/qwen/qwen3-coder"))
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
        plan_api.shutdown()
        echo.close()
    assert outcome.status == "completed", outcome
    got = json.loads((run_dir / "out" / "report.md").read_text(encoding="utf-8").split("\n\n", 1)[1])
    work = run_dir / "scratch" / "work"
    roo = json.loads((work / "SECOND.json").read_text(encoding="utf-8"))
    # Roo Code CLI in its own jail: only its own grant, only its own files; started with its
    # controls, the orchestrator's provider and --ephemeral dropped, in its folder.
    assert roo["tokens"] == ["SECOND"] and roo["own_file"] and not roo["other_file"]
    assert roo["argv"] == ["--controlled", "--print", "-w", str(work), "--prompt-file", "t.md"]
    assert got["roo"]["rc"] == 3 and json.loads(got["roo"]["out"])["mine"] == "SECOND"
    for use, said in (("roo_tui", "only roo --print"), ("roo_auth", "not offered"),
                      ("roo_elsewhere", "only in")):
        assert got[use]["rc"] == 64 and said in got[use]["err"], (use, got[use])
    assert got["tokens"] == [] and got["claude"]["rc"] == 3
    started = [(e["agent"], e["connection"]) for e in events
               if e.get("control") == "agent_jail_started"]
    assert sorted(started) == [("claude-code", "claude_sub"), ("roo-cli", "openrouter")]
