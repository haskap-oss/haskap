# tests/entries/test_anthropic_tools.py
# Purpose: Checks how Anthropic Skills' own tools reach Anthropic's models on the run's grant:
#   its anthropic tool route under names a Claude Code host never reads, re-hosted onto the
#   Claude plan's own client on a Claude plan run (ToolRoute.plan) and on the key connection
#   elsewhere; and skill-creator's `claude` (adapters/_shared/injail/nested_claude.py): the
#   pinned Claude Code started with Haskap's controls (no person's or project's settings, its
#   tools by name, web search and fetch off, Haskap's command hook), on the route's grant and
#   never the host's sign-in, offered the project's commands as a plugin of copies, taking only
#   the arguments skill-creator passes, never starting another (on Windows with its PowerShell
#   tool and the hook line the broker gives it, its grant kept from what it starts); and the
#   broker binding it in for a pack that names it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import broker, manifest, registry
from harness.entries import run as entry_run
from harness.paths import harness_root

WRAPPER = harness_root() / "adapters" / "_shared" / "injail" / "nested_claude.py"
WINDOWS = sys.platform == "win32"
# The interpreter a jail starts the wrapper with: its system Python; on Windows Haskap's own.
PYTHON = (getattr(sys, "_base_executable", None) or sys.executable) if WINDOWS \
    else "/usr/bin/python3"
# On Windows, the hook line the broker gives it (HASKAP_NESTED_HOOK), as a stand-in.
HOOK = "& { 'haskap-hook' }"


def test_its_route_and_client_are_declared():
    m = registry.get("anthropic-skills").manifest
    (route,) = m.pack.tool_routes
    assert (route.provider, route.base_url_env, route.key_env, route.plan) == (
        "anthropic", "SKILLS_ANTHROPIC_BASE_URL", "SKILLS_ANTHROPIC_API_KEY", True)
    assert m.pack.clients == ("claude-code",)
    notes = {s.name: s.note for s in m.pack.skills}
    assert "Claude plan" in notes["mcp-builder"] and "inside the run's sandbox" in \
        notes["skill-creator"]
    # A route on a plan is one of a plan's own family; a client needs an anthropic route.
    with pytest.raises(ValueError, match="plan's own family"):
        manifest.ToolRoute(provider="gemini", base_url_env="G_URL", key_env="G_KEY", plan=True)
    with pytest.raises(ValueError, match="anthropic tool route"):
        manifest.Pack(hosts=("claude-code",), brief="b.md", clients=("claude-code",))


class _State:
    def __init__(self) -> None:
        self.minted: list[dict] = []

    def mint(self, **kw):
        self.minted.append(kw)
        return f"hx-{len(self.minted)}", f"grant-{len(self.minted)}"


def test_on_the_claude_plan_the_route_is_answered_by_the_plans_own_client():
    host = registry.get("claude-code").manifest
    st = _State()
    tok, _gid = entry_run._model_grant(host, st, "claude-code", entry_run._plan_route(
        "claude_sub"), "claude_sub", "call-1", rehost_on="claude_sub")
    assert tok == "hx-1"
    assert st.minted[0]["adapter"] == "claude-code" and st.minted[0]["rehost"] == "claude_sub"
    # On a key, a route reaches the provider's key connection, re-hosted on nothing.
    entry_run._model_grant(host, st, "claude-code", "anthropic", "api_key", "call-1")
    assert st.minted[1]["adapter"] == "anthropic" and st.minted[1]["rehost"] == ""


def _fake_claude(tmp_path: Path) -> Path:
    # (With its plugin folder's files, read while it runs: the wrapper removes its folder
    # once the program it started has ended, as it does on Windows.)
    source = ("import json, os, sys\n"
              "a = sys.argv[1:]\n"
              "d = a[a.index('--plugin-dir') + 1] if '--plugin-dir' in a else ''\n"
              "files = {os.path.relpath(os.path.join(r, f), d).replace(os.sep, '/'):\n"
              "         open(os.path.join(r, f), encoding='utf-8').read()\n"
              "         for r, _, fs in os.walk(d) for f in fs} if d else {}\n"
              "print(json.dumps({'argv': a, 'env': dict(os.environ), 'plugin': files}))\n")
    if WINDOWS:
        # (A program there: Windows starts only an .exe.)
        from harness.runtime import windows_launcher

        fake = tmp_path / "bin" / "claude-binary.exe"
        if not fake.is_file():
            windows_launcher.write_program(fake, PYTHON, source)
        return fake
    fake = tmp_path / "bin" / "claude-binary"
    if fake.is_file():
        return fake
    fake.parent.mkdir()
    fake.write_text("#!/usr/bin/python3 -I\n" + source, encoding="utf-8")
    fake.chmod(0o755)
    return fake


def _wrap(tmp_path: Path, args: list[str], cwd: Path, **env) -> subprocess.CompletedProcess:
    base = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path),
            "HASKAP_NESTED_CLAUDE": str(_fake_claude(tmp_path)),
            "HASKAP_NESTED_CLAUDE_ROUTE": json.dumps(["SKILLS_ANTHROPIC_BASE_URL",
                                                      "SKILLS_ANTHROPIC_API_KEY"]),
            "HASKAP_NESTED_CLAUDE_ENV": json.dumps({"DISABLE_AUTOUPDATER": "1"}),
            "SKILLS_ANTHROPIC_BASE_URL": "http://127.0.0.1:18080",
            "SKILLS_ANTHROPIC_API_KEY": "hx-grant", "CLAUDE_CODE_OAUTH_TOKEN": "must-not-pass",
            "HTTPS_PROXY": "http://127.0.0.1:18080", "HASKAP_RISK_SOCKET": "/run/x.sock",
            **({"SYSTEMROOT": os.environ["SYSTEMROOT"], "HASKAP_NESTED_HOOK": HOOK}
               if WINDOWS else {})}
    return subprocess.run([PYTHON, "-I", str(WRAPPER), *args], cwd=cwd,
                          capture_output=True, text=True, timeout=30, check=False,
                          env={**base, **env})


def test_nested_claude_runs_the_pinned_claude_code_under_haskaps_controls(tmp_path):
    project = tmp_path / "proj"
    (project / ".claude" / "commands").mkdir(parents=True)
    (project / ".claude" / "commands" / "pdf-skill-1234.md").write_text("---\ndescription: x\n---\n", encoding="utf-8")
    (project / ".claude" / "settings.json").write_text('{"hooks": {"Stop": []}}', encoding="utf-8")
    r = _wrap(tmp_path, ["-p", "make a pdf", "--output-format", "stream-json", "--verbose",
                         "--include-partial-messages", "--model", "claude-sonnet-5-5"], project)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    argv, env = got["argv"], got["env"]
    assert argv[:2] == ["-p", "make a pdf"] and "--include-partial-messages" in argv
    flag = {a: argv[i + 1] for i, a in enumerate(argv[:-1]) if a.startswith("--")}
    # No person's or project's settings: the project's settings.json is never read.
    assert flag["--setting-sources"] == "" and "--strict-mcp-config" in argv
    assert flag["--permission-mode"] == "dontAsk"
    assert flag["--disallowedTools"] == "WebSearch,WebFetch"
    assert "Bash" in flag["--allowedTools"].split(",") and flag["--max-turns"] == "30"
    settings = json.loads(flag["--settings"])
    hook = settings["hooks"]["PreToolUse"][0]
    if WINDOWS:
        # Its PowerShell tool too, checked by the line PowerShell runs; its grant kept from
        # what it starts by its own scrub and by the jail's launcher.
        assert "PowerShell" in flag["--allowedTools"].split(",")
        assert hook["matcher"] == "Bash|PowerShell"
        assert hook["hooks"][0]["command"] == HOOK and hook["hooks"][0]["shell"] == "powershell"
        assert env["CLAUDE_CODE_USE_POWERSHELL_TOOL"] == "1"
        assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
        assert env["HASKAP_CLIENT_ONLY"] == "ANTHROPIC_API_KEY"
        assert Path(env["HASKAP_CLIENT_PROGRAM"]) == _fake_claude(tmp_path)
        assert "SYSTEMROOT" in env
    else:
        assert hook["matcher"] == "Bash" and "pretooluse_hook.py" in hook["hooks"][0]["command"]
    assert settings["disableSkillShellExecution"] is True
    # The project's commands, given as a plugin of copies.
    assert flag["--plugin-dir"]
    plugin = got["plugin"]
    assert "commands/pdf-skill-1234.md" in plugin
    assert json.loads(plugin[".claude-plugin/plugin.json"]) == {"name": "project"}
    # On the route's grant, never the host's sign-in or its gate; Haskap's quiet settings;
    # the risk socket kept for its hook; never another nested one.
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18080"
    assert env["ANTHROPIC_API_KEY"] == "hx-grant"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and "HTTPS_PROXY" not in env
    assert env["CLAUDE_CONFIG_DIR"].startswith(str(tmp_path))
    assert env["DISABLE_AUTOUPDATER"] == "1" and env["HASKAP_RISK_SOCKET"] == "/run/x.sock"
    assert env["HASKAP_NESTED_DEPTH"] == "1"


@pytest.mark.parametrize("args, why", [
    (["-p", "x", "--dangerously-skip-permissions"], "not one Haskap's nested"),
    (["-p", "x", "--settings", "{}"], "not one Haskap's nested"),
    (["-p", "x", "--mcp-config", "m.json"], "not one Haskap's nested"),
    (["-p", "x", "--model"], "needs a value"),
])
def test_nested_claude_refuses_arguments_skill_creator_does_not_pass(tmp_path, args, why):
    r = _wrap(tmp_path, args, tmp_path)
    assert r.returncode == 2 and why in r.stderr and not r.stdout


# Matt Pocock Skills' claude-handoff: `claude --bg --name NAME -- PROMPT` runs the fresh agent
# headless here, to the end of its work, under the same controls; its name is said, not passed.
def test_nested_claude_runs_a_handoff_agent_here(tmp_path):
    r = _wrap(tmp_path, ["--bg", "--name", "Fix login bug", "--", "# Handoff\n$HOME `x`"],
              tmp_path)
    assert r.returncode == 0, r.stderr
    argv = json.loads(r.stdout)["argv"]
    assert argv[:2] == ["-p", "# Handoff\n$HOME `x`"] and "--bg" not in argv
    assert "--name" not in argv and "Fix login bug" not in argv
    assert argv[argv.index("--max-turns") + 1] == "200" and "--strict-mcp-config" in argv
    assert "Fix login bug works here, under the run's own controls" in r.stderr


def test_nested_claude_needs_a_grant_and_never_nests(tmp_path):
    r = _wrap(tmp_path, ["-p", "x"], tmp_path, SKILLS_ANTHROPIC_API_KEY="")
    assert r.returncode == 2 and "no grant for Anthropic's models" in r.stderr
    r = _wrap(tmp_path, ["-p", "x"], tmp_path, HASKAP_NESTED_DEPTH="1")
    assert r.returncode == 2 and "may not start another" in r.stderr
    assert os.access(WRAPPER, os.X_OK)
    if WINDOWS:
        # There the broker's hook line is needed too.
        r = _wrap(tmp_path, ["-p", "x"], tmp_path, HASKAP_NESTED_HOOK="")
        assert r.returncode == 2 and "command check is not given" in r.stderr


def test_the_broker_binds_the_pinned_claude_code_for_a_pack_that_names_it(tmp_path,
                                                                          monkeypatch):
    from harness.subscription import claude_code as cc

    home = tmp_path / "cc"
    home.mkdir()
    binary = home / "claude"
    binary.write_text("x", encoding="utf-8")
    monkeypatch.setattr(cc, "installed", lambda: {"home": home, "binary": binary,
                                                  "version": "2"})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
    pack = registry.get("anthropic-skills")
    mounts, env = broker._client_mounts(pack)
    assert ("--ro-bind", str(home.resolve()), str(home.resolve())) in mounts
    assert ("--symlink", str(WRAPPER.resolve()), "/run/haskap-pack-tools/claude") in mounts
    assert env["HASKAP_NESTED_CLAUDE"] == str(binary.resolve())
    assert json.loads(env["HASKAP_NESTED_CLAUDE_ROUTE"]) == ["SKILLS_ANTHROPIC_BASE_URL",
                                                             "SKILLS_ANTHROPIC_API_KEY"]
    assert json.loads(env["HASKAP_NESTED_CLAUDE_ENV"])["DISABLE_AUTOUPDATER"] == "1"
    if WINDOWS:
        # There it is told Haskap's hook as the line PowerShell runs, and its link is a program
        # named claude.exe that runs the wrapper (Windows runs only an .exe by name).
        line = env[broker.NESTED_HOOK_ENV]
        assert line.startswith("& {") and "pretooluse_hook.py" in line
        made = broker._windows_tool_programs(pack, mounts, tmp_path / "ptmp")
        (link,) = [m for m in made if m[0] == "--symlink"]
        assert link[2] == "/run/haskap-pack-tools/claude" and link[1].endswith("claude.exe")
        assert Path(link[1]).is_file()
    else:
        assert broker.NESTED_HOOK_ENV not in env
    assert broker._client_mounts(registry.get("scientific-writer")) == ([], {})
    monkeypatch.setattr(cc, "binary_refusal", lambda found: "not the published build")
    with pytest.raises(broker.Refused, match="not the published build"):
        broker._client_mounts(pack)
    monkeypatch.setattr(cc, "installed", lambda: None)
    with pytest.raises(broker.Refused, match="not installed"):
        broker._client_mounts(pack)


def test_a_claude_code_host_never_gets_an_anthropic_key_in_its_own_environment():
    routes, _hosts = entry_run._tool_routes(registry.get("claude-code").manifest,
                                            registry.get("anthropic-skills"))
    env = entry_run.route_env(routes, {"anthropic": "hx-tool"})
    assert env == {"SKILLS_ANTHROPIC_BASE_URL": f"http://127.0.0.1:{broker.PROXY_PORT}",
                   "SKILLS_ANTHROPIC_API_KEY": "hx-tool"}
    assert not any(k.startswith("ANTHROPIC") for k in env)
