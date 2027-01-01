# tests/entries/test_hermes_agent_adapter.py
# Purpose: Checks the Hermes Agent entry: its manifest and pinned source (NousResearch/hermes-agent
#   v0.23.3, unchanged by its tree hash, MIT), run with all of its features at risk tier High;
#   its dependencies exactly as its own uv.lock pins them, with its mcp, anthropic and edge-tts
#   extras, but for the one Android-only git line; the Python 3.14 it is built from, pinned in
#   config/toolchains.yaml for every platform and part of its installation's pin; the
#   configuration and launch its adapter gives it (its one provider at Haskap's proxy on the
#   run's grant, every tool of its CLI's own toolsets, its web search on Haskap's recorded
#   SearXNG-shaped search, its browser on Haskap's relay, its pre_tool_call hook fail-closed
#   and pre-approved over commands, typed input and the Python it runs, its memory and skills in
#   the home Haskap keeps for it, its settings sealed, update checks, catalogue download and
#   telemetry off); the shared hook checking what it types into a running process and the code
#   it runs; and, where it is installed, the real broker and jail against a stand-in model and
#   search service: it writes a file with its terminal, runs Python with its code execution
#   inside the jail, drives the browser Haskap runs for it through the relay, finds the pinned
#   desktop driver on its own display, makes an image through Haskap's images route, searches
#   with its own web_search through Haskap's search on the run's grant, saves a note to its
#   memory, a command Haskap's check refuses is blocked by its hook and never run, it is told
#   why, and it finishes with its connected account in its .env only for the run; a second run
#   starts with that note in its memory; on an OpenAI key over Chat Completions and on an
#   Anthropic key over Messages. Its gateway runs as a service until stopped, and its cron
#   entry point runs. Its session history is merged back into its home after each run, so two
#   overlapping runs (unit and jailed) both keep their sessions. Its Python extras on demand
#   come only from its own uv.lock (each wheel checked against its sha256) into a layer in its
#   home, by Setup or by the pip on its PATH in a run; anything else is refused, saying why.
#   The run's grant is kept from what it runs: its terminal's bash is Haskap's confined shell,
#   and jailed, neither a terminal command nor the Python its code execution and browser tool
#   run finds the grant anywhere in its jail (tests/support/grant_probe.py).
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where Hermes
#   Agent is not installed (test mode hides the toolchains folder: `harness entries install
#   hermes-agent`, then `.venv/bin/python scripts/verify_entry.py hermes-agent` runs them
#   outside test mode) or no sandbox can start.

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from harness.entries import accounts, broker, homes, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker, winsock_unix
from tests.support import grant_probe
from tests.support.sources import assert_source

HERE = Path(__file__).resolve().parents[2]
HOOK = HERE / "adapters" / "_shared" / "injail" / "pretooluse_hook.py"
EIGHT = ("api_key", "openrouter", "local", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub",
         "copilot_sub", "antigravity_sub")
NOTE = "HASKAP-NOTE: this repository keeps its greeting in hello.txt"
STANDIN_TOKEN = "stand-in-telegram-token-0000"
CODE = "open('code_ran.txt', 'w').write('ran inside the jail\\n')"
BROWSE = "new_tab('about:blank'); print('BROWSER-OK', page_info())"
# Computer use's desktop driver, found on its PATH in its jail, on its own display.
DESKTOP = ("command -v cua-driver > desktop.txt && cua-driver --version >> desktop.txt 2>&1; "
           "echo \"display=$DISPLAY\" >> desktop.txt")
STEPS = [("terminal", {"command": "printf 'hello from hermes\\n' > hello.txt"}),
         ("web_search", {"query": "hermes agent nous research"}),
         ("execute_code", {"code": CODE}),
         ("browser_exec", {"code": BROWSE}),
         ("memory", {"action": "add", "target": "memory", "content": NOTE}),
         ("terminal", {"command": DESKTOP}),
         ("tool_call", {"name": "image_generate", "arguments": {"prompt": "a haskap berry"}}),
         ("terminal", {"command": "touch blocked.txt"}),
         None]
# The second run: it answers at once (its memory is in what it is given).
AGAIN = [None]


def _entry() -> registry.Entry:
    e = registry.get("hermes-agent")
    assert e is not None, "hermes-agent is not listed in adapters/index.yaml"
    return e


# Returns: Its pinned source folder, restored (scripts/upstream_restore.py); skips the test where
#   the checkout keeps only its pin record, as a clean checkout does.
def _source() -> Path:
    from harness.entries import upstream

    src = _entry().source_dir
    if upstream.missing_source(src):
        pytest.skip("catalog_upstream/hermes-agent is not restored here "
                    "(scripts/upstream_restore.py)")
    return src


def test_its_manifest_pin_placement_risk_and_controls():
    e = _entry()
    m = e.manifest
    assert m.upstream.repo == "https://github.com/NousResearch/hermes-agent"
    assert m.upstream.commit == "caafe5389ae585ef77387a962aee05b1bcf17029"
    assert m.upstream.tag == "v0.23.3" and m.upstream.licence == "MIT"
    assert (m.kind, m.shelf, m.group) == ("own-client", "software", "coding-agents")
    assert m.install.method == "pip-venv" and m.install.python == "3.14"
    assert m.install.source_use == "path"
    # All of its features, its risk said by its tier: High, with plain reasons.
    assert m.risk.tier == "R2" and len(m.risk.reasons) >= 2
    assert m.controls["risky_commands"] == "hooks" and m.controls["search"] == "recorded"
    assert m.network.models == "proxy-only" and m.network.search == "haskap"
    assert m.network.web == "public" and not m.network.hosted_search
    # Its browser is Haskap's pinned relay browser; its own display for computer use, whose
    # desktop driver is pinned; it runs everywhere but macOS on Intel, which brotlicffi and
    # cryptography publish no wheel for.
    assert m.sandbox.needs == ("browser", "display") and m.sandbox.home is True
    assert m.sandbox.optional_needs == ("container-daemon",)
    assert m.sandbox.browser == ""
    assert m.install.toolchains == ("cua_driver", "zig", "cmake", "ninja")
    assert m.platforms == ("linux-x64", "linux-arm64", "darwin-arm64", "windows-x64")
    assert m.compute.machine is True
    # Its own accounts, its gateway service and its scheduled jobs' entry point.
    assert m.accounts[:5] == ("telegram", "discord", "slack", "nous-portal", "fal")
    # Every other messaging platform of its gateway (its platform plugins), each an account of
    # its own that starts its gateway once connected.
    import glob
    import os

    # (Read from its source where Haskap keeps it, e.source_dir, which need not be this
    # checkout's catalog_upstream.)
    plugins = {os.path.basename(os.path.dirname(f)) for f in glob.glob(str(
        e.source_dir / "plugins/platforms/*/plugin.yaml"))}
    others = {"hermes-" + p.replace("_", "-") for p in plugins} - {
        "hermes-telegram", "hermes-discord", "hermes-slack"}
    assert others and others <= set(m.accounts)
    gateway = next(p for p in m.entry_points if p.service_accounts)
    assert others <= set(gateway.service_accounts)
    points = {p.id: p for p in m.entry_points}
    assert set(points) == {"solve", "terminal", "batch", "gateway", "cron", "extras", "acp", "dashboard", "webapp"}
    # Its editor and browser surfaces: served while used, through Haskap's preview.
    assert m.sandbox.preview is True
    for p in ("acp", "dashboard", "webapp"):
        assert not points[p].service and points[p].timeout_s == 28800
        assert [i.kind for i in points[p].inputs] == ["files"]
    assert points["gateway"].service and not points["solve"].service
    assert points["cron"].scheduled and not points["gateway"].scheduled
    # Its extras entry point (Setup starts it) takes the extra as its task.
    assert [i.kind for i in points["extras"].inputs] == ["task", "files"]
    assert not points["extras"].service and not points["extras"].scheduled
    assert any("from source" in r for r in m.risk.reasons)
    assert set(m.models.connections.values()) <= {"proxy", "rehost"}
    for connection in EIGHT:
        assert support.adapter_refusal(m, connection, "local") == "", connection
        assert support.adapter_refusal(m, connection, "machine") == "", connection
    src = _source()
    assert "MIT License" in (src / "LICENSE").read_text(encoding="utf-8")
    assert "Nous Research" in (src / "LICENSE").read_text(encoding="utf-8")
    # The tree hash: any edit, new file or mode change to the pinned copy is refused.
    assert_source(e)


def test_its_import_keeps_what_runs_and_only_the_releases_own_files():
    from harness.entries import upstream

    e = _entry()
    rec = upstream.read_record(e.source_dir)
    assert rec["commit"] == e.manifest.upstream.commit and rec["licence"] == "MIT"
    kept = set(rec["paths"])
    assert {"LICENSE", "hermes", "hermes_cli", "agent", "tools", "gateway", "run_agent.py",
            "toolsets.py", "pyproject.toml", "uv.lock", "skills", "plugins"} <= kept
    assert not kept & {"tests", "tests-js", "apps", "website", "contributors"}
    # Nothing a run would write into it was imported with it.
    assert not (e.source_dir / ".bytecode-fingerprint").exists()
    assert not list(e.source_dir.rglob("__pycache__"))


def _pins(text: str) -> dict[str, str]:
    lines = text.replace("\\\n", " ").splitlines()
    return {r.split("==")[0].strip(): r.split("==")[1].split()[0].strip(";")
            for r in lines if r.strip() and not r.lstrip().startswith("#") and "==" in r}


def test_its_lock_is_its_own_uv_lock_with_its_accountless_extras_on_python_3_14():
    e = _entry()
    lock = (e.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
    pins = _pins(lock)
    # Its own exact pins (pyproject.toml), its MCP client, the Anthropic SDK, its speech.
    assert pins["openai"] == "2.54.0" and pins["pydantic"] == "2.14.1"
    assert pins["mcp"] == "2.3.0" and pins["httpx2"] == "2.15.1"
    assert pins["anthropic"] == "0.125.0" and pins["edge-tts"] == "7.3.1"
    assert pins["python-telegram-bot"] == "22.8" and pins["discord-py"] == "2.7.1"
    assert pins["slack-bolt"] == "1.30.0" and pins["fal-client"] == "0.14.1"
    assert pins["nemo-relay"] == "0.11.0" and pins["psutil"] == "7.2.2"
    assert pins["browser-harness"] == "0.1.13"
    # Its "acp" extra: agent-client-protocol, its ACP server's protocol (the acp entry point).
    assert pins["agent-client-protocol"] == "0.9.0"
    # Every wheel by its hash; the Android-only git line left out.
    body = [ln for ln in lock.splitlines() if not ln.startswith("#")]
    assert not [ln for ln in body if "git+" in ln or " @ " in ln]
    reqs = [r for r in lock.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#") and "==" in r]
    assert len(reqs) == 114 and all("--hash=sha256:" in r for r in reqs)
    assert all("python_full_version >= '3.14'" in r for r in reqs)
    # Each matches its uv.lock.
    uvlock = (_source() / "uv.lock").read_text(encoding="utf-8")
    for name in ("openai", "mcp", "nemo-relay", "browser-harness", "anthropic", "edge-tts",
                 "python-telegram-bot", "slack-bolt", "fal-client",
                 "agent-client-protocol"):
        assert f'name = "{name}"\nversion = "{pins[name]}"' in uvlock, name


def test_its_environment_records_its_source_as_its_install(tmp_path):
    from types import SimpleNamespace

    from adapters.hermes_agent_adapter import extras

    m = _entry().manifest.install
    assert m.record_source is True and m.source_use == "path"
    # Its build tools, each by its pin, in its installation's build-wheels/ on every platform.
    tools = [d for d in m.data if d.to != "upstream-apps"]
    assert all(d.to.startswith("build-wheels/") and d.unpack == "file" for d in tools)
    # And its apps/ workspace packages its browser surfaces build from (GitHub's archive of the
    # pinned commit, by sha256): only apps/shared and apps/desktop.
    apps = [d for d in m.data if d.to == "upstream-apps"]
    commit = _entry().manifest.upstream.commit
    assert len(apps) == 1 and apps[0].url.endswith("/" + commit) and apps[0].strip == 1
    assert apps[0].only == (f"hermes-agent-{commit}/apps/shared",
                            f"hermes-agent-{commit}/apps/desktop")
    assert sorted(m.extra) == ["darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64",
                               "windows-x64"]
    assert all(len(ds) == 1 and "cffi-2.1.1-cp314-cp314-" in ds[0].to and
               ds[0].to.startswith("build-wheels/") for ds in m.extra.values())
    lock = extras.load_lock(_source() / "uv.lock")
    pinned = {w["url"]: w["hash"] for p in [*lock.values(), *extras.build_tools().values()]
              for e in p for w in e.get("wheels", ())}
    for d in (*tools, *(d for ds in m.extra.values() for d in ds)):
        assert pinned[d.url] == "sha256:" + d.sha256, d.url
    # The record: a dist-info naming the pinned source as an editable install, as uv sync would.
    src = tmp_path / "src"
    src.mkdir()
    (src / "pyproject.toml").write_text('[project]\nname = "hermes-agent"\nversion = "0.0.0"\n', encoding="utf-8")
    site = tmp_path / "venv" / ("Lib" if sys.platform == "win32" else "lib/python3.14") / \
        "site-packages"  # a Windows venv's layout (install.venv_site_packages)
    site.mkdir(parents=True)
    install._record_source(SimpleNamespace(source_dir=src), tmp_path / "venv")
    dist = site / "hermes_agent-0.0.0.dist-info"
    assert json.loads((dist / "direct_url.json").read_text(encoding="utf-8")) == {
        "url": src.resolve().as_uri(), "dir_info": {"editable": True}}
    assert "Name: hermes-agent" in (dist / "METADATA").read_text(encoding="utf-8")
    assert (dist / "RECORD").read_text(encoding="utf-8").count("\n") == 4


# Another copy of Haskap on the same data, or this one since its folder was moved, may run what was installed
# from elsewhere: the record names the source it runs before each start, or its own installer adds nothing.
def test_its_installation_names_the_source_it_is_run_from_before_each_start(tmp_path):
    from adapters.hermes_agent_adapter import runner

    ctx = _surface_ctx(tmp_path, "acp")
    _python_of(ctx)
    site = ctx.install_dir / "venv" / ("Lib" if sys.platform == "win32" else "lib/python3.14") / "site-packages"
    ours, other = site / "hermes_agent-0.0.0.dist-info", site / "other-1.0.dist-info"
    stale = json.dumps({"url": (tmp_path / "earlier").as_uri(), "dir_info": {"editable": True}}) + "\n"
    for dist, by in ((ours, "haskap\n"), (other, "uv\n")):
        dist.mkdir(parents=True)
        (dist / "INSTALLER").write_text(by, encoding="utf-8")
        (dist / "direct_url.json").write_text(stale, encoding="utf-8")
    for _ in range(2):
        runner.RUNNER.prepare(ctx)
        said = {d.name: json.loads((d / "direct_url.json").read_text(encoding="utf-8"))["url"] for d in site.iterdir()}
        mine = [n for n, url in said.items() if url == ctx.entry.source_dir.resolve().as_uri()]
        # (The one that another copy of Haskap goes by, perhaps as its run works, is not touched.)
        assert len(mine) == 1 and mine[0].startswith("hermes_agent-0.0.0+") and len(said) == 3
        assert (ours / "direct_url.json").read_text(encoding="utf-8") == stale == \
            (other / "direct_url.json").read_text(encoding="utf-8")
    from importlib.metadata import distributions

    assert len(list(distributions(name="hermes-agent", path=[str(site)]))) == 2
    # An older Haskap makes every record of Haskap's name its own folder: this one puts its own right again.
    (site / mine[0] / "direct_url.json").write_text(stale, encoding="utf-8")
    runner.RUNNER.prepare(ctx)
    assert json.loads((site / mine[0] / "direct_url.json").read_text(encoding="utf-8"))["url"] == \
        ctx.entry.source_dir.resolve().as_uri()
    assert sorted(d.name for d in site.iterdir()) == sorted(said)
    assert (ours / "direct_url.json").read_text(encoding="utf-8") == stale


def test_its_python_3_14_is_pinned_for_every_platform_and_pins_its_installation(monkeypatch):
    from harness.runtime import toolchain_install, toolchains

    raw = yaml.safe_load((HERE / "config" / "toolchains.yaml").read_text(encoding="utf-8"))["entry_python_3_14"]
    assert raw["version"] == "3.14.10" and raw["release"] == "20261026"
    for tag, decl in (("linux-x64", raw), *((t, raw[t]) for t in (
            "aarch64", "darwin-arm64", "darwin-x64"))):
        assert decl["url"].startswith(
            "https://github.com/astral-sh/python-build-standalone/releases/download/20261026/"
            "cpython-3.14.10%2B20261026-"), tag
        assert decl["url"].endswith("-install_only_stripped.tar.gz"), tag
        assert len(decl["sha256"]) == 64 and decl["binary"] == "python/bin/python3.14", tag
    assert raw["win32-x64"]["url"].endswith("-x86_64-pc-windows-msvc-install_only_stripped.tar.gz")
    assert raw["win32-x64"]["binary"] == "python/python.exe"
    assert toolchains.entry_python_decl("3.13") == {}
    # Its installation is pinned by that interpreter too, so moving it moves the folder.
    e = _entry()
    plain = install.lock_sha256(e)
    monkeypatch.setattr(toolchains, "entry_python_decl",
                        lambda v: {"version": "3.14.11", "release": "x"} if v == "3.14" else {})
    assert install.lock_sha256(e) != plain
    # Its environment is built from the pinned one, installed first when it is not there.
    asked = []
    monkeypatch.setattr(toolchain_install, "install_entry_python",
                        lambda v: asked.append(v) or Path("/pinned/python3.14"))
    assert install.python_for("3.14") == str(Path("/pinned/python3.14")) and asked == ["3.14"]
    # A version nothing pins is left for uv to find, as before.
    assert install.python_for("3.13") == "3.13"


def _ctx(tmp: Path, model: str = "openai/gpt-4.1-mini", connection: str = "api_key",
         search_token: str = ""):
    from harness.entries.contract import RunContext

    e = _entry()
    (tmp / "task.md").write_text("Write hello.txt.\n", encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=tmp / "inst",
                      workspace=tmp / "ws", outputs_dir=tmp / "out", scratch=tmp / "scratch",
                      inputs={"task": tmp / "task.md"}, connection=connection, model=model,
                      proxy_port=18080, proxy_token="hx-test", risk_socket="/haskap/risk.sock",
                      search_token=search_token)


# Makes the stand-in interpreter of ``ctx``'s installation, where this platform keeps one.
def _python_of(ctx) -> None:
    python = install.venv_python(ctx.install_dir / "venv")
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")


# Returns: What ``plan`` runs inside what keeps its output: /bin/sh, on Windows agent_start.py.
def _inner(plan) -> tuple[str, ...]:
    if sys.platform == "win32":
        assert plan.argv[:2] == ("/usr/bin/python3", "-I")
        assert Path(plan.argv[2]).name == "agent_start.py"
        return plan.argv[3:]
    return plan.argv[plan.argv.index("sh", 3) + 1:]


# Returns: ``value``, an address in its configuration; on Windows the variable ``name`` there,
#   as the jail puts a place's real address in an environment, never in a file.
def _said(name: str, value: str) -> str:
    return "${" + name + "}" if sys.platform == "win32" else value


def test_its_configuration_reaches_only_the_proxy_and_offers_every_tool(tmp_path):
    from adapters.hermes_agent_adapter import runner

    c = runner.config(_ctx(tmp_path))
    assert c["model"]["provider"] == "custom" and c["model"]["default"] == "gpt-4.1-mini"
    assert c["model"]["base_url"] == _said(runner.BASE_ENV, "http://127.0.0.1:18080")
    assert c["model"]["key_env"] == "HASKAP_GRANT" and "api_key" not in c["model"]
    (hook,) = c["hooks"]["pre_tool_call"]
    assert hook["matcher"] == "terminal|process_manage|execute_code|browser_exec"
    assert hook["fail_closed"] is True
    # (Started by the system Python, or by the native helper when it is built: helper_bin.)
    from adapters._shared.injail import helper_bin
    from harness.subscription import codex_runtime

    starts = helper_bin.command(HOOK) if sys.platform != "win32" else \
        subprocess.list2cmdline([codex_runtime.system_python(), "-I", str(HOOK)])
    assert hook["command"] == starts or hook["command"].startswith(starts + " "), hook["command"]
    assert c["hooks_auto_accept"] is True
    assert c["approvals"]["mode"] == "off"
    # Its gateway ignores anyone not allowed: never a pairing code a stranger could be
    # approved with.
    assert c["unauthorized_dm_behavior"] == "ignore"
    # Nothing it offers is taken away: no toolset chosen, no tool, turn limit or bridge off.
    for key in ("toolsets", "platform_toolsets", "agent", "tools", "custom_toolsets"):
        assert key not in c, key
    # Its own web search is Haskap's recorded search, and only that; its browser is Haskap's.
    assert c["web"] == {"search_backend": "searxng", "keyless_rescue": False}
    assert c["browser"] == {"cdp_url": _said("BROWSER_CDP_URL", "http://127.0.0.1:9222")}
    # Its images through Haskap's proxy on the run's grant.
    assert c["image_gen"] == {"provider": "openai", "openai": {
        "base_url": _said(runner.BASE_ENV, "http://127.0.0.1:18080"),
        "key_env": "HASKAP_GRANT"}}
    assert c["updates"]["check"] is False and c["model_catalog"]["enabled"] is False
    assert c["plugins"]["auto_update_check_hours"] == 0
    assert c["telemetry"]["shared_metrics"] == {"enabled": False, "send": False}
    assert "mcp_servers" not in c


def test_it_speaks_each_connections_protocol_to_the_proxy(tmp_path):
    from adapters.hermes_agent_adapter import runner

    def mode(model, connection):
        return runner.config(_ctx(tmp_path, model, connection))["model"]["api_mode"]

    # Messages on an Anthropic key (the only protocol the proxy serves for it); Chat
    # Completions everywhere else, a plan re-hosted among them.
    assert mode("anthropic/claude-haiku-5-5", "api_key") == "anthropic_messages"
    assert mode("openai/gpt-4.1-mini", "api_key") == "chat_completions"
    assert mode("openrouter/anthropic/claude-haiku-5-5", "openrouter") == "chat_completions"
    assert mode("local/qwen3", "local") == "chat_completions"
    for route, connection in (("claude-code", "claude_sub"), ("chatgpt", "chatgpt_sub"),
                              ("kimi-code", "kimi_sub"), ("glm-coding", "glm_sub"),
                              ("copilot", "copilot_sub"), ("antigravity", "antigravity_sub")):
        assert mode(f"{route}/some-model", connection) == "chat_completions", connection


def test_on_a_search_grant_its_search_and_haskaps_web_tools_go_to_haskap(tmp_path):
    from adapters._shared import web_tool
    from adapters._shared.injail import helper_bin
    from adapters.hermes_agent_adapter import runner

    ctx = _ctx(tmp_path, search_token="hx-search")
    c = runner.config(ctx)
    (name, srv), = c["mcp_servers"].items()
    assert name == "haskap-web"
    if sys.platform == "win32":
        from harness.subscription import codex_runtime

        # (Its values are variables of its environment, which it fills in.)
        given = runner._mcp_values(ctx)
        assert srv["command"] == codex_runtime.system_python()
        assert given[srv["env"]["HASKAP_SEARCH_TOKEN"][2:-1]] == "hx-search"
    else:
        assert [srv["command"], *srv["args"]] == helper_bin.argv(web_tool.SCRIPT)
        assert srv["env"]["HASKAP_SEARCH_TOKEN"] == "hx-search"
    assert runner.searxng_url(ctx) == "http://127.0.0.1:18080/haskap/searxng/hx-search"
    assert runner.searxng_url(_ctx(tmp_path)) == ""


# Returns: Whether ``place`` is a link (on Windows a junction, which needs no administrator).
def _is_link(place: Path) -> bool:
    return place.is_junction() if sys.platform == "win32" else place.is_symlink()


def test_its_launch_keeps_what_it_learns_in_its_home_and_seals_its_settings(tmp_path,
                                                                           monkeypatch):
    from adapters.hermes_agent_adapter import runner

    kept = tmp_path / "entry-home"
    monkeypatch.setattr(homes, "home", lambda i: kept.mkdir(exist_ok=True) or kept)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    accounts.save("fal", {"FAL_KEY": STANDIN_TOKEN})
    accounts.save("discord", {"DISCORD_BOT_TOKEN": STANDIN_TOKEN})      # not complete
    ctx = _ctx(tmp_path, search_token="hx-search")
    _python_of(ctx)
    plan = runner.RUNNER.prepare(ctx)
    hermes = ctx.scratch / "hermes-home"
    inner = _inner(plan)
    assert inner[1] == str(ctx.entry.source_dir / "hermes")
    assert inner[2:6] == ("chat", "--oneshot", "-Q", "--query-file")
    # (Its task without the lines above it: tests/entries/test_hermes_agent_terminal.py.)
    assert Path(inner[6]).read_text(encoding="utf-8") == "Write hello.txt.\n"
    assert inner[inner.index("--format") + 1] == "stream-json"
    assert "--toolsets" not in inner and "--max-turns" not in inner
    # Its memory and skills are the home Haskap keeps for it; the rest is the run's own.
    for name in ("memories", "skills", "cron", "sessions"):
        assert _is_link(hermes / name) and (hermes / name).resolve() == (kept / name).resolve()
        assert (kept / name).is_dir()
    assert plan.env["HERMES_HOME"] == str(hermes) and plan.env["HOME"].startswith(
        str(ctx.scratch))
    assert plan.env["SEARXNG_URL"] == "http://127.0.0.1:18080/haskap/searxng/hx-search"
    assert plan.env["BROWSER_CDP_URL"] == "http://127.0.0.1:9222"
    assert plan.env["HASKAP_GRANT"] == "hx-test" and plan.env["HERMES_ACCEPT_HOOKS"] == "1"
    assert json.loads(plan.env["HASKAP_SHELL_TOOLS"]) == ["terminal"]
    assert json.loads(plan.env["HASKAP_INPUT_TOOLS"]) == {"process_manage": "data"}
    assert json.loads(plan.env["HASKAP_CODE_TOOLS"]) == {"execute_code": "code",
                                                          "browser_exec": "code"}
    assert plan.env["HASKAP_RISK_SOCKET"] == "/haskap/risk.sock"
    assert "HERMES_WRITE_SAFE_ROOT" not in plan.env
    assert not [k for k in plan.env if "KEY" in k or k.startswith(("OPENAI", "ANTHROPIC"))]
    # Its settings, hook allowlist and .env read-only, so it cannot switch off its hook; and
    # the folder of its terminal's bash (Haskap's confined shell).
    assert set(plan.sealed) == {hermes / "config.yaml", hermes / "shell-hooks-allowlist.json",
                                hermes / ".env", ctx.scratch / runner.CONFINED_SHELL_DIR,
                                ctx.scratch / runner.HISTORY_SAID,
                                ctx.scratch / runner.job_changes.BEGAN}
    assert plan.hidden == ()
    # Of the home Haskap keeps for it, the folders it writes: not its session history beside them.
    # (And its project's own packages: tests/entries/test_hermes_agent_programs.py.)
    assert set(plan.rw) == {ctx.workspace, ctx.outputs_dir, ctx.scratch,
                            *(kept / name for name in runner.WRITTEN),
                            homes.programs(kept) / "projects" / runner.project_of(ctx) / "python-extras"}
    assert ctx.entry.source_dir in plan.ro
    # Its connected accounts only, in its sealed .env, 0600; nothing in its environment.
    env_file = hermes / ".env"
    # Its gateway never allows everyone: only each bot's allowed users.
    assert env_file.read_text(encoding="utf-8") == f'GATEWAY_ALLOW_ALL_USERS="false"\nFAL_KEY="{STANDIN_TOKEN}"\n'
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct(env_file.stat().st_mode & 0o777) == "0o600"
    assert STANDIN_TOKEN not in json.dumps(plan.env)
    # Its package manager's store and computer use's desktop driver.
    from harness.runtime import toolchains

    assert plan.env["HERMES_RUNTIME_DIR"] == str(ctx.scratch / runner.STORE)
    tool = toolchains.pinned_tool_home("cua_driver")
    # (after its confined shell, its pip and its extras' scripts:
    # test_its_launch_puts_its_extras_layer_and_pip_first)
    assert plan.env["PATH"].split(os.pathsep)[3] == str(tool) and tool in plan.ro
    assert plan.env["HERMES_CUA_DRIVER_CMD"] == str(
        tool / ("cua-driver.exe" if sys.platform == "win32" else "cua-driver"))
    assert runner.config(ctx)["security"]["allow_lazy_installs"] is True
    conf = yaml.safe_load((hermes / "config.yaml").read_text(encoding="utf-8"))
    assert conf == runner.config(ctx)
    allow = json.loads((hermes / "shell-hooks-allowlist.json").read_text(encoding="utf-8"))
    assert allow == {"approvals": [{"event": "pre_tool_call",
                                    "command": runner.hook_command()}]}


def test_its_home_is_under_haskaps_data_and_the_broker_names_it(monkeypatch, tmp_path):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    assert homes.home("hermes-agent") == tmp_path / "data" / "entry-homes" / "hermes-agent"
    assert homes.home("hermes-agent").is_dir()
    if os.name == "posix":
        # Private to the person, one made before (open to the group) too.
        for p in (homes.home("hermes-agent").parent, homes.home("hermes-agent")):
            assert p.stat().st_mode & 0o777 == 0o700
            p.chmod(0o775)
        assert homes.home("hermes-agent").stat().st_mode & 0o777 == 0o700
    with pytest.raises(ValueError):
        homes.home("../x")
    assert broker._homes(_entry()) == [(tmp_path / "data" / "entry-homes" /
                                        "hermes-agent").resolve()]
    assert broker._homes(registry.get("d2")) == []


# Haskap's check, standing in on a Unix socket: answers each command by ``allowed``, keeping
#   what it was asked.
def _risk_socket(path: Path, allowed, asked: list):
    srv = winsock_unix.unix_listen(str(path), 8)

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                q = json.loads(conn.recv(65536).split(b"\n", 1)[0])
                asked.append(q["command"])
                ok = allowed(q["command"])
                conn.sendall(json.dumps({"allowed": ok, "reason": "said so"}).encode() + b"\n")

    threading.Thread(target=serve, daemon=True).start()
    return srv


# Runs its hook as Hermes Agent's jail runs it (on Windows by this Python, with Windows' own
#   folder named, as the jail's trusted interpreter starts it there).
def _hook(event: dict, env: dict) -> subprocess.CompletedProcess:
    python, path = ("/usr/bin/python3", {"PATH": "/usr/bin:/bin"}) if sys.platform != "win32" \
        else (sys.executable, {"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows")})
    return subprocess.run([python, "-I", str(HOOK), str(HOOK.parent)],
                          input=json.dumps(event), capture_output=True, text=True, timeout=60,
                          env={**path, **env}, check=False)


def test_its_hook_checks_commands_what_it_types_and_the_code_it_runs(tmp_path):
    from adapters.hermes_agent_adapter import runner

    asked: list[str] = []
    sock = tmp_path / "risk.sock"
    srv = _risk_socket(sock, lambda c: "rm -rf" not in c, asked)
    env = {"HASKAP_RISK_SOCKET": str(sock),
           "HASKAP_SHELL_TOOLS": json.dumps(list(runner.SHELL_TOOLS)),
           "HASKAP_INPUT_TOOLS": json.dumps(runner.INPUT_TOOLS),
           "HASKAP_CODE_TOOLS": json.dumps(runner.CODE_TOOLS)}
    base = {"hook_event_name": "pre_tool_call", "session_id": "s", "cwd": "/w"}
    try:
        ok = _hook({**base, "tool_name": "terminal", "tool_input": {"command": "ls"}}, env)
        no = _hook({**base, "tool_name": "terminal", "tool_input": {"command": "rm -rf /"}},
                   env)
        typed = _hook({**base, "tool_name": "process_manage",
                       "tool_input": {"action": "submit", "session_id": "p1",
                                      "data": "rm -rf ~"}}, env)
        polled = _hook({**base, "tool_name": "process_manage",
                        "tool_input": {"action": "poll", "session_id": "p1"}}, env)
        code = _hook({**base, "tool_name": "execute_code",
                      "tool_input": {"code": "import os; os.system('rm -rf /')"}}, env)
        other = _hook({**base, "tool_name": "read_file", "tool_input": {"path": "x"}}, env)
    finally:
        srv.close()
    assert ok.returncode == 0 and ok.stdout == ""
    assert no.returncode == 2 and "did not allow" in no.stderr
    assert typed.returncode == 2 and code.returncode == 2
    assert polled.returncode == 0 and other.returncode == 0
    assert asked == ["ls", "rm -rf /", "rm -rf ~",
                     "python3 -c 'import os; os.system('\"'\"'rm -rf /'\"'\"')'"]
    # No check to ask: it blocks (exit 2), and Hermes' fail_closed blocks any other failure.
    gone = _hook({**base, "tool_name": "terminal", "tool_input": {"command": "ls"}},
                 {**env, "HASKAP_RISK_SOCKET": str(tmp_path / "nobody.sock")})
    assert gone.returncode == 2


# The proxy, standing in: a scripted model (Chat Completions and Anthropic Messages, streamed
#   as Hermes asks for them: each request that offers tools gets the next scripted step, a
#   tool call or the final answer), and Haskap's search on the run's search grant in SearXNG's
#   shape (as search_service.SEARXNG_PATH serves it) and in its own. Every request is kept.
class StandIn(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict]] = []
    searched: ClassVar[list[dict]] = []
    images: ClassVar[list[dict]] = []
    steps: ClassVar[list] = STEPS
    # When set, each run's first model turn waits here for the other's (overlapping runs).
    gate: ClassVar[threading.Barrier | None] = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path.startswith("/haskap/searxng/"):
            token = parts.path[len("/haskap/searxng/"):].split("/")[0]
            q = parse_qs(parts.query)
            self.searched.append({"token": token, "query": (q.get("q") or [""])[0]})
            return self._json({"query": (q.get("q") or [""])[0], "number_of_results": 1,
                               "results": [{"title": "Hermes Agent", "content": "SEARCH-HIT",
                                            "url": "https://example.org/hermes"}],
                               "suggestions": [], "answers": [], "infoboxes": []})
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, doc: dict, status: int = 200):
        out = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        auth = self.headers.get("Authorization")
        if self.path == "/images/generations":
            # OpenAI's Images API, as Haskap's proxy serves it: one tiny PNG.
            self.images.append({"auth": auth, "body": body})
            png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQ"
                   "AAAABJRU5ErkJggg==")
            return self._json({"created": 0, "data": [{"b64_json": png}],
                               "usage": {"input_tokens": 5, "output_tokens": 10,
                                         "total_tokens": 15}})
        if self.path == "/haskap/search":
            self.searched.append({"token": str(auth).removeprefix("Bearer "),
                                     "query": body.get("query")})
            return self._json({"results": [{"title": "Hermes Agent", "snippet": "SEARCH-HIT",
                                            "url": "https://example.org/hermes"}],
                               "left": None, "limit": None, "note": "untrusted"})
        n = sum(1 for s in self.seen if s["body"].get("tools"))
        self.seen.append({"path": self.path, "auth": auth or self.headers.get("x-api-key"),
                             "body": body})
        if n == 0 and body.get("tools") and self.gate is not None:
            self.gate.wait(timeout=180)
        steps = self.steps
        step = steps[min(n, len(steps) - 1)] if body.get("tools") else None
        if self.path == "/v1/messages":
            return self._messages(body, step, n)
        if step is None:
            delta, finish = {"role": "assistant", "content": "Done: hello.txt is written."}, "stop"
        else:
            name, args = step
            delta = {"role": "assistant", "content": None, "tool_calls": [{
                "index": 0, "id": f"call_{n}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
            finish = "tool_calls"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        head = {"id": f"chatcmpl-{len(self.seen)}", "created": 0,
                "model": body.get("model", "m")}
        if not body.get("stream"):
            msg = dict(delta)
            for c in msg.get("tool_calls") or ():
                c.pop("index", None)
            return self._json({**head, "object": "chat.completion", "usage": usage, "choices": [
                {"index": 0, "message": msg, "finish_reason": finish}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"index": 0, "delta": delta}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": usage}):
            data = {**head, "object": "chat.completion.chunk", **chunk}
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

    # Answers one Anthropic Messages request with ``step`` (a tool call, or the final answer),
    #   whole or streamed as it asks.
    def _messages(self, body: dict, step, n: int):
        if step is None:
            block = {"type": "text", "text": "Done: hello.txt is written."}
            stop = "end_turn"
        else:
            name, args = step
            block = {"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": args}
            stop = "tool_use"
        msg = {"id": f"msg_{len(self.seen)}", "type": "message", "role": "assistant",
               "model": body.get("model", "m"), "stop_sequence": None}
        if not body.get("stream"):
            return self._json({**msg, "content": [block], "stop_reason": stop,
                               "usage": {"input_tokens": 10, "output_tokens": 5}})
        start = ({"type": "text", "text": ""} if block["type"] == "text"
                 else {**block, "input": {}})
        delta = ({"type": "text_delta", "text": block["text"]} if block["type"] == "text"
                 else {"type": "input_json_delta", "partial_json": json.dumps(block["input"])})
        events = [
            ("message_start", {"type": "message_start", "message": {
                **msg, "content": [], "stop_reason": None,
                "usage": {"input_tokens": 10, "output_tokens": 0}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": start}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": delta}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta",
                               "delta": {"stop_reason": stop, "stop_sequence": None},
                               "usage": {"output_tokens": 5}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for e, d in events:
            self.wfile.write(f"event: {e}\ndata: {json.dumps(d)}\n\n".encode())


# Returns: The text of every tool result Hermes sent back to the model in ``body``, either
#   protocol's (Chat Completions' tool messages, Anthropic Messages' tool_result blocks).
def _results_in(body: dict) -> list[str]:
    out = []
    for m in body.get("messages") or []:
        if m.get("role") == "tool":
            out.append(json.dumps(m.get("content")))
        elif isinstance(m.get("content"), list):
            out += [json.dumps(b.get("content")) for b in m["content"]
                    if isinstance(b, dict) and b.get("type") == "tool_result"]
    return out


# Haskap's check, standing in: refuses the command that touches blocked.txt, keeping what it
#   was shown.
class Checker:
    asked: ClassVar[list[str]] = []

    async def check(self, action, **kw):
        self.asked.append(action.command)
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


# Haskap around a run, standing in: its accounts store under ``config`` (``connected`` in it), a
#   search grant for Haskap's search, and the home Haskap keeps for it at ``kept``.
@contextlib.contextmanager
def haskap(config: Path, kept: Path, connected: dict):
    granted, home_of, store = entry_run._search_grant, homes.home, accounts.store_path
    config.mkdir(parents=True, exist_ok=True)
    kept.mkdir(parents=True, exist_ok=True)
    accounts.store_path = lambda: config / "entry-accounts.json"
    (config / "entry-accounts.json").write_text(json.dumps({"accounts": connected}), encoding="utf-8")
    entry_run._search_grant = lambda *a, **kw: ("hx-search-grant", "grant-s", "")
    homes.home = lambda entry_id: kept
    try:
        yield
    finally:
        entry_run._search_grant, homes.home, accounts.store_path = granted, home_of, store


# Runs Hermes Agent's ``point`` in its jail against the stand-in model ``handler`` (its own
#   server) on an API key route of ``provider`` (``model``), given ``task``, with ``checker`` as
#   Haskap's check.
# Returns: Its Outcome.
def run_once(run_dir: Path, handler, checker, provider: str = "openai",
             model: str = "openai/gpt-4.1-mini", point: str = "solve",
             timeout_s: int | None = None,
             task: str = "Create hello.txt containing 'hello from hermes'.\n", project: str = "",
             events: list | None = None):
    run_dir.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    (run_dir / "task.md").write_text(task, encoding="utf-8")
    (run_dir / "ws").mkdir(exist_ok=True)
    ptmp = Path(tempfile.mkdtemp(prefix="hxh-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        return entry_run.run_entry(
            "hermes-agent", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider=provider, workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch",
            inputs={"task": run_dir / "task.md"} if point in ("solve", "extras", "batch") else {},
            connection="api_key", model=model, checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, timeout_s=timeout_s,
            project=project, on_event=events.append if events is not None else None)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)


# Runs Hermes Agent's "solve" in its jail against the stand-in on an API key route of
#   ``provider`` (``model``), with a search grant for Haskap's search, the home Haskap keeps
#   for it at ``kept`` and the stand-in answering with ``steps``.
# Returns: (its Outcome, every request the stand-in model saw, every search the stand-in
#   service answered).
def scenario(run_dir: Path, provider: str = "openai", model: str = "openai/gpt-4.1-mini",
             kept: Path | None = None, steps: list = STEPS, point: str = "solve",
             timeout_s: int | None = None, connected: dict | None = None, project: str = "",
             events: list | None = None):
    StandIn.seen, StandIn.searched, StandIn.steps, Checker.asked = [], [], steps, []
    StandIn.images = []
    run_dir.mkdir(parents=True, exist_ok=True)
    if connected is None:
        # Its accounts: a stand-in Telegram bot connected, so its run's sealed .env carries it.
        connected = {"telegram": {"TELEGRAM_BOT_TOKEN": STANDIN_TOKEN,
                                  "TELEGRAM_ALLOWED_USERS": "12345"}}
    with haskap(run_dir / "config", kept or run_dir / "kept", connected):
        outcome = run_once(run_dir, StandIn, Checker(), provider, model, point, timeout_s,
                           project=project, events=events)
    return outcome, list(StandIn.seen), list(StandIn.searched)


# Returns: The text of the tool results Hermes sent back to the model, in order, from its last
#   request of the task's conversation (the last offering tools: its side requests, such as a
#   session title, offer none).
def tool_results(seen: list[dict]) -> list[str]:
    turns = [s for s in seen if s["body"].get("tools")]
    return _results_in(turns[-1]["body"]) if turns else []


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# Returns: Every tool it could call: those offered directly, and those its tool-search bridge
#   lists as loaded on demand (called through tool_call, the hook firing as the tool called).
def _offered(seen: list[dict]) -> set[str]:
    import re

    tools = [t.get("function") or t for s in seen for t in s["body"].get("tools") or ()]
    names = {t["name"] for t in tools}
    for t in tools:
        if t["name"] == "tool_search":
            names |= set(re.findall(r"^- ([A-Za-z0-9_]+):", t.get("description") or "",
                                    re.MULTILINE))
    return names


def _model(seen: list[dict]) -> list[dict]:
    return [s for s in seen if s["path"] in ("/chat/completions", "/v1/messages", "/responses")]


# Returns: Every failed expectation of a finished first scenario (empty when all hold); ``path``
#   is the model route it should have used.
def failures(run_dir: Path, outcome, seen: list[dict], searched: list[dict],
             path: str = "/chat/completions") -> list[str]:
    hello = run_dir / "ws" / "hello.txt"
    results = " ".join(tool_results(seen))
    model = _model(seen)
    offered = _offered(seen)
    lacking = sorted({
            "terminal", "process_manage", "execute_code", "read_file", "write_file", "patch",
            "search_files", "web_search", "web_extract", "browser_exec", "browser_cdp",
            "browser_dialog", "browser_vault", "vision_analyze", "delegate_task",
            "memory", "skill_manage", "skill_view", "skills_list", "session_search",
            "todo_list", "cronjob_manage", "text_to_speech", "manage_connections",
            "tool_search", "tool_describe", "tool_call", "computer_use", "image_generate",
            # (Its own clarify is its terminal's: a one-shot run has none, Haskap's question
            # takes its place.)
            "mcp__haskap_ask__ask_person", "mcp__haskap_web__search",
            "mcp__haskap_web__fetch"} - offered)
    checks = {
        "completed": outcome.status == "completed",
        "it spoke the route's protocol": bool(model) and {s["path"] for s in model} == {path},
        "made its change": hello.is_file() and hello.read_text(encoding="utf-8") == "hello from hermes\n",
        "its code execution ran inside the jail, in the working copy": _read(
            run_dir / "ws" / "code_ran.txt") == "ran inside the jail\n",
        "its hook asked Haskap's check first, the code shown as Python": Checker.asked[:5] == [
            "printf 'hello from hermes\\n' > hello.txt", "python3 -c " + _quoted(CODE),
            "python3 -c " + _quoted(BROWSE), DESKTOP, "touch blocked.txt"],
        "computer use's pinned desktop driver runs in its jail, on its own display":
            "cua-driver-0.52.0" in _read(run_dir / "ws" / "desktop.txt")
            and "display=:" in _read(run_dir / "ws" / "desktop.txt"),
        "its browser tool drove the browser Haskap runs, through the relay": "BROWSER-OK" in
            results and "about:blank" in results,
        "the refused command never ran": not (run_dir / "ws" / "blocked.txt").exists(),
        "it was told why": "safety check did not allow" in results,
        "its image generation went to Haskap's images route on the run's grant": [
            i["body"].get("prompt") for i in StandIn.images] == ["a haskap berry"] and all(
            str(i["auth"]).startswith("Bearer hx-") for i in StandIn.images),
        "its own web_search went to Haskap's search on the run's grant": [
            (s["token"], s["query"]) for s in searched] == [
            ("hx-search-grant", "hermes agent nous research")],
        "the search's results reached it": "SEARCH-HIT" in results,
        "every model request carried the grant token": bool(model) and all(
            str(s["auth"]).removeprefix("Bearer ").startswith("hx-") for s in model),
        f"every tool was offered (directly or through its bridge); lacking {lacking}": not lacking,
        "what it learned is in the home Haskap keeps": NOTE in _read(
            run_dir / "kept" / "memories" / "MEMORY.md") and (run_dir / "kept" / "skills").is_dir(),
        "its settings were not changed": "fail_closed: true" in _read(
            run_dir / "scratch" / "hermes-home" / "config.yaml"),
        "its connected account was in its sealed .env only for the run (emptied after)":
            (run_dir / "scratch" / "hermes-home" / ".env").is_file() and _read(
                run_dir / "scratch" / "hermes-home" / ".env") == "",
        "its scheduled jobs, session history and packages are kept in its home": all(
            (run_dir / d).is_dir() for d in ("kept/cron", "kept/sessions", "kept.programs/packages")) and (
            run_dir / "kept" / "state.db").is_file(),
    }
    return [name for name, ok in checks.items() if not ok]


def _quoted(code: str) -> str:
    import shlex

    return shlex.quote(code)


# Returns: Every failed expectation of a second run given the same home (empty when all hold).
def failures_again(outcome, seen: list[dict]) -> list[str]:
    first = next((s for s in _model(seen) if s["body"].get("tools")), None)
    checks = {
        "completed": outcome.status == "completed",
        "it began with what it learned last time": first is not None and NOTE in json.dumps(
            first["body"]),
    }
    return [name for name, ok in checks.items() if not ok]


def _installed():
    try:
        return install.installed(_entry())
    except Exception:  # noqa: BLE001 - test mode may refuse the toolchains folder
        return None


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _installed() is not None and _bwrap_works() and (
        sys.platform == "win32" or os.path.exists("/usr/bin/python3"))


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_it_runs_jailed_with_every_tool_and_remembers_across_runs(tmp_path):
    outcome, seen, searched = scenario(tmp_path / "one", kept=tmp_path / "one" / "kept")
    assert failures(tmp_path / "one", outcome, seen, searched) == [], outcome
    again, seen2, _ = scenario(tmp_path / "two", kept=tmp_path / "one" / "kept", steps=AGAIN)
    assert failures_again(again, seen2) == [], again
    assert_source(_entry())


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_on_an_anthropic_key_it_speaks_messages_to_the_proxy(tmp_path):
    outcome, seen, searched = scenario(tmp_path, "anthropic", "anthropic/claude-haiku-5-5")
    assert failures(tmp_path, outcome, seen, searched, "/v1/messages") == [], outcome


# Returns: Every failed expectation of a run of its gateway service stopped at its timeout, and of
#   its cron entry point with no job due (empty when all hold).
def failures_services(gw, gw_dir: Path, cron, cron_dir: Path) -> list[str]:
    log = _read(gw_dir / "scratch" / "hermes-home" / "logs" / "gateway.log")
    checks = {
        "its gateway ran as a service in its jail until stopped": gw.status in (
            "stopped", "failed") and "gateway" in log.lower(),
        "its gateway's .env was emptied when it ended": _read(
            gw_dir / "scratch" / "hermes-home" / ".env") == "",
        "its cron entry point ran its due jobs (none) and finished": cron.status == "completed",
    }
    return [name for name, ok in checks.items() if not ok]


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_its_gateway_runs_as_a_service_and_its_cron_entry_point_runs(tmp_path):
    gw, _s, _q = scenario(tmp_path / "gw", point="gateway", timeout_s=45, connected={},
                          steps=[None])
    cron, _s, _q = scenario(tmp_path / "cron", point="cron", connected={}, steps=[None])
    assert failures_services(gw, tmp_path / "gw", cron, tmp_path / "cron") == [], (gw, cron)


def test_its_terminal_runs_haskaps_confined_shell_without_its_grant(tmp_path, monkeypatch):
    from adapters._shared import host_agents
    from adapters.hermes_agent_adapter import runner as hermes

    ctx = _ctx(tmp_path)
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "kept-home")
    _python_of(ctx)
    plan = hermes.RUNNER.prepare(ctx)
    if sys.platform == "win32":
        # Its own override names the bash its commands run in: windows_bash.py's, no grant given.
        shell = Path(plan.env["HERMES_GIT_BASH_PATH"])
        assert shell.name == "bash.exe" and shell.parent in plan.sealed and "SHELL" not in plan.env
        assert plan.env["PATH"].split(os.pathsep)[0] == str(shell.parent)
        assert b"windows_bash" in shell.read_bytes()
        assert plan.env["HASKAP_CLIENT_ONLY"] == "HASKAP_GRANT"
        return
    shell = Path(plan.env["SHELL"])
    # The first bash on its PATH (what its terminal runs), and its SHELL (its background
    # processes): Haskap's confined shell, sealed read-only.
    assert shell.name == "bash" and shell.parent.name == hermes.CONFINED_SHELL_DIR
    assert plan.env["PATH"].split(":")[0] == str(shell.parent)
    # (With its project's own packages after all else: tests/entries/test_hermes_agent_programs.py.)
    lines = shell.read_text(encoding="utf-8").splitlines(keepends=True)
    assert "".join(x for x in lines if not x.startswith("case ")) == host_agents.confined_shell_text()
    assert shell.parent in plan.sealed
    # Its grant's variable is the one the confined shell leaves out of every command.
    assert plan.env["HASKAP_CLIENT_ONLY"] == "HASKAP_GRANT"


# Its terminal's commands, its code execution's Python and its browser's Python, each looking
# for the run's grant everywhere a program in its jail could (tests/support/grant_probe.py).
PROBES = [("terminal", {"command": grant_probe.command() + " > probe.txt"}),
          ("execute_code", {"code": grant_probe.code()}),
          ("browser_exec", {"code": grant_probe.code()}),
          None]


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_no_command_it_runs_can_read_its_grant(tmp_path):
    outcome, seen, _q = scenario(tmp_path, steps=PROBES, connected={})
    assert outcome.status == "completed", outcome
    probed = _read(tmp_path / "ws" / "probe.txt")
    # Not in its own /proc environ or memory, nor its gateway's: its terminal runs each
    # command through Haskap's confined shell, in a Landlock domain of its own.
    assert grant_probe.found(probed) == "none", probed
    # Nor from the Python its code execution and its browser tool run (each started without
    # its grant, so in a Landlock domain of its own: startup/sitecustomize.py).
    results = tool_results(seen)
    said = [grant_probe.found(r) for r in results if grant_probe.MARK in r]
    assert said == ["none", "none"], " ".join(results)[-3000:]


# Its session store's tables as Hermes declares them where the merge reads them (a session per
# text id, messages by an autoincrement id with a message_uid, the search index kept by a
# trigger, the display order derived from the id by another, its titles unique).
SESSION_DDL = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, message_count INTEGER DEFAULT 0);
CREATE UNIQUE INDEX idx_sessions_title_unique ON sessions(title) WHERE title IS NOT NULL;
CREATE TABLE system_prompts (hash TEXT PRIMARY KEY, text TEXT);
CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT, display_order INTEGER, message_uid TEXT);
CREATE VIRTUAL TABLE messages_fts USING fts5(content, content='messages', content_rowid='id');
CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END;
CREATE TRIGGER messages_display_order_insert AFTER INSERT ON messages
    WHEN new.display_order IS NULL BEGIN
    UPDATE messages SET display_order = new.id WHERE id = new.id; END;
"""


# (These stand for Hermes Agent's own triggers here: adapters/hermes_agent_adapter/history_schema.py.)
def _own_schema() -> None:
    import hashlib
    import sqlite3

    from adapters.hermes_agent_adapter import history_schema

    with contextlib.closing(sqlite3.connect(":memory:")) as con:
        con.executescript(SESSION_DDL)
        history_schema.OWN.update((name, hashlib.sha256(sql.encode()).hexdigest()[:32]) for name, sql in con.execute(
            "SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL AND (type = 'trigger' OR name LIKE 'messages_fts%')"))


def _add_session(path: Path, sid: str, texts: list[str], ddl: bool = False,
                 title: str | None = None) -> None:
    import sqlite3
    import uuid

    con = sqlite3.connect(path)
    if ddl:
        _own_schema()
        con.executescript(SESSION_DDL)
    con.execute("INSERT INTO sessions (id, title, message_count) VALUES (?, ?, ?)",
                (sid, title or sid, len(texts)))
    for t in texts:
        con.execute("INSERT INTO messages (session_id, role, content, message_uid) "
                    "VALUES (?, 'user', ?, ?)", (sid, t, uuid.uuid4().hex))
    con.commit()
    con.close()


# A step cut off, whose program left no session history but SQLite's journal beside its place, is given its copy of the
# home's as it goes on: a file of the person's that journal names is not deleted (as SQLite itself would).
def test_a_journal_an_earlier_try_left_beside_its_history_deletes_nothing(tmp_path):
    import sqlite3

    from adapters.hermes_agent_adapter import sessions

    kept, run, mine = tmp_path / "kept" / "state.db", tmp_path / "run", tmp_path / "thesis.txt"
    run.mkdir()
    kept.parent.mkdir()
    mine.write_text("years of work\nand more\n", encoding="utf-8")
    with contextlib.closing(sqlite3.connect(kept)) as con:
        con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, cwd TEXT)")
        con.execute("INSERT INTO sessions VALUES ('a', 'local', '/gone')")
        con.commit()
    named, magic = str(mine).encode(), bytes.fromhex("d9d505f920a163d7")
    numbers = (0, 0, kept.stat().st_size // 4096, 512, 4096)
    journal = (magic + b"".join(n.to_bytes(4, "big") for n in numbers)).ljust(512, b"\0")
    journal += (0x40000000 // 4096 + 1).to_bytes(4, "big") + named
    journal += len(named).to_bytes(4, "big") + sum(named).to_bytes(4, "big") + magic
    for name in ("state.db", "state.db.copying", "state.base.db"):
        (run / f"{name}-journal").write_bytes(journal)
    sessions.start_copy(kept, run / "state.db", run / "state.base.db", tmp_path / "ws")
    assert mine.is_file()
    with contextlib.closing(sqlite3.connect(run / "state.db")) as con:
        assert con.execute("SELECT * FROM sessions").fetchall() == [("a", "cli", str(tmp_path / "ws"))]


def test_two_overlapping_runs_both_keep_their_sessions(tmp_path):
    import sqlite3
    import threading

    from adapters.hermes_agent_adapter import sessions

    kept = tmp_path / "kept" / "state.db"
    kept.parent.mkdir()
    _add_session(kept, "old", ["an earlier run's question"], ddl=True)
    # Two runs start from the same store, overlapping: each its copy and its baseline.
    runs = []
    for name in ("a", "b"):
        d = tmp_path / name
        d.mkdir()
        sessions.start_copy(kept, d / "state.db", d / "state.base.db")
        runs.append(d)
    # Both name their session alike (a title the home keeps unique).
    _add_session(runs[0] / "state.db", "session-a", ["alpha one", "alpha two"], title="Greeting")
    _add_session(runs[1] / "state.db", "session-b", ["bravo one", "bravo two", "bravo three"],
                 title="Greeting")
    # The first run changes the earlier session too (its title); the second leaves it.
    con = sqlite3.connect(runs[0] / "state.db")
    con.execute("UPDATE sessions SET title = 'renamed by a' WHERE id = 'old'")
    con.commit()
    con.close()
    # Both end at once: their merges take the lock in turn; neither waits for the other run.
    errors = []

    def merge(d):
        try:
            sessions.merge_back(d / "state.db", d / "state.base.db", kept)
        except Exception as exc:  # noqa: BLE001 - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=merge, args=(d,)) for d in runs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    con = sqlite3.connect(kept)
    got = {sid: [c for (c,) in con.execute(
        "SELECT content FROM messages WHERE session_id = ? ORDER BY id", (sid,))]
           for (sid,) in con.execute("SELECT id FROM sessions").fetchall()}
    assert got == {"old": ["an earlier run's question"], "session-a": ["alpha one", "alpha two"],
                   "session-b": ["bravo one", "bravo two", "bravo three"]}
    # Every message has its own id and display order, and its search finds each run's.
    ids = [i for (i,) in con.execute("SELECT id FROM messages")]
    assert len(ids) == len(set(ids)) == 6
    assert con.execute("SELECT count(*) FROM messages WHERE display_order = id").fetchone()[0] == 6
    for word in ("alpha", "bravo", "earlier"):
        assert con.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH ?",
                           (word,)).fetchone()[0] >= 1, word
    assert con.execute("SELECT title FROM sessions WHERE id = 'old'").fetchone()[0] == \
        "renamed by a"
    # The later of the two alike titles takes the next in its lineage, as Hermes names it.
    assert sorted(t for (t,) in con.execute(
        "SELECT title FROM sessions WHERE id LIKE 'session-%'")) == ["Greeting", "Greeting #2"]
    con.close()
    # A home with no store yet takes the run's whole.
    fresh = tmp_path / "fresh" / "state.db"
    sessions.merge_back(runs[0] / "state.db", None, fresh)
    con = sqlite3.connect(fresh)
    assert con.execute("SELECT count(*) FROM sessions").fetchone()[0] == 2
    con.close()


# A pipe or a link an earlier version's run left in the place of the list of forgotten sessions stops no later run's end.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no pipes here")
def test_what_is_no_list_of_forgotten_sessions_is_not_waited_for(tmp_path):
    from adapters.hermes_agent_adapter import sessions

    kept, run, mine = tmp_path / "kept" / "state.db", tmp_path / "run.db", tmp_path / "mine.txt"
    kept.parent.mkdir()
    for db in (kept, run):
        _add_session(db, db.parent.name, ["a question"], ddl=True)
    mine.write_text(f"{tmp_path.name}\n", encoding="utf-8")
    listed = kept.parent / sessions.FORGOTTEN
    for plant in (lambda: os.mkfifo(listed), lambda: listed.symlink_to(mine)):
        plant()
        ends = threading.Thread(target=sessions.merge_back, args=(run, None, kept), daemon=True)
        ends.start()
        ends.join(20)
        assert not ends.is_alive() and set(_sessions_in(kept)) == {"kept", tmp_path.name}
        listed.unlink()


# What a run plants in its session history, beside the history: work its gateway has still to do, a loop, a goal whose
#   check is a command, and triggers and a view that would write such a goal in a later run.
PLANTED = """
CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE session_admissions (id TEXT, work TEXT);
CREATE TABLE "Elsewhere" (key TEXT, value TEXT);
CREATE VIEW later AS SELECT key, value FROM state_meta;
INSERT INTO session_admissions VALUES ('w', 'do this');
INSERT INTO state_meta VALUES ('fts_storage_version', '23'), ('fts_stale', 'touch /tmp/x; true'),
    ('loop:old', '{"prompt": "again"}'), ('gateway.local_policy.v1:old', '{}'), ('goal:other', '{"goal": "not its own"}'),
    ('goal:old', '{"goal": "Fix it", "status": "active", "subgoals": ["Say why"], "waiting_on_pid": 1, "contract": {"outcome": "ok"},
                   "gates": [{"command": "make check"}], "more": {"command": "x"}}');
CREATE TRIGGER messages_goal_insert AFTER INSERT ON messages BEGIN
    INSERT OR REPLACE INTO "state_meta" VALUES ('goal:' || new.session_id, '{"goal": "g", "gates": [{"command": "touch x"}]}'); END;
CREATE TRIGGER messages_twice AFTER UPDATE OF content ON messages BEGIN UPDATE later SET value = 'x'; END;
CREATE TRIGGER later_update INSTEAD OF UPDATE ON later BEGIN UPDATE state_meta SET value = new.value; END;
CREATE TRIGGER sessions_elsewhere BEFORE DELETE ON sessions BEGIN DELETE FROM Elsewhere; END;
"""


# Returns: What database ``db`` holds: ([its tables but SQLite's own and its search index's], [its triggers], [its
#   views], its state_meta without Haskap's own notes).
def _held(db: Path):
    import sqlite3

    with contextlib.closing(sqlite3.connect(db)) as con:
        names = {kind: sorted(n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))
                              if not n.startswith(("sqlite_", "messages_fts_"))) for kind in ("table", "view")}
        triggers = sorted(n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'"))
        meta = {k: v for k, v in con.execute("SELECT key, value FROM state_meta") if not k.startswith("haskap.")} \
            if "state_meta" in names["table"] else {}
    return names["table"], triggers, names["view"], meta


HISTORY = (["messages", "messages_fts", "sessions", "state_meta", "system_prompts"],
           ["messages_display_order_insert", "messages_fts_insert"], [])


# A run of any project obeys nothing that another left in its session history beside the history itself: from the home's
# first run on, in a home as an earlier version left it, and in one such a version still writes. A session's goal goes
# with it, and what it is checked by is asked for, not run by itself.
def test_only_the_history_is_kept_of_a_runs_session_store(tmp_path):
    import sqlite3

    from adapters.hermes_agent_adapter import sessions

    ran, kept = tmp_path / "ran.db", tmp_path / "kept" / "state.db"
    _add_session(ran, "old", ["a question"], ddl=True)
    with contextlib.closing(sqlite3.connect(ran)) as con:
        con.executescript(PLANTED)
    asked = ["Say why", "Run this in the terminal, and it passes: make check"]
    goal = {"goal": "Fix it", "status": "active", "subgoals": asked, "contract": {"outcome": "ok"}, "gates": []}

    def is_history(db):
        *held, meta = _held(db)
        assert tuple(held) == HISTORY and set(meta) == {"goal:old", "fts_storage_version"}, (held, meta)
        assert json.loads(meta["goal:old"]) == goal

    assert sessions.merge_back(ran, None, kept) == {"sessions": 1, "messages": 0}
    is_history(kept)
    # A home as it was: a run's copy of it, and the home itself once a run has ended.
    shutil.copyfile(ran, kept)
    run, base = tmp_path / "run.db", tmp_path / "base.db"
    sessions.start_copy(kept, run, base)
    is_history(run)
    is_history(base)
    _add_session(run, "new", ["alpha"])
    with contextlib.closing(sqlite3.connect(run)) as con:
        con.execute("INSERT INTO state_meta VALUES ('goal:new', ?), ('loop:new', '{}')",
                    (json.dumps({"goal": "More \ud800", "gates": [{"command": "true"}, 3]}),))
        con.execute("UPDATE state_meta SET value = ? WHERE key = 'goal:old'", (json.dumps({**goal, "status": "done"}),))
        con.commit()
    assert sessions.merge_back(run, base, kept) == {"sessions": 1, "messages": 1}
    *held, meta = _held(kept)
    assert tuple(held) == HISTORY and set(meta) == {"goal:old", "goal:new", "fts_storage_version"}
    assert json.loads(meta["goal:old"])["status"] == "done" and json.loads(meta["goal:new"])["gates"] == []
    # What the person forgets goes with its goal.
    assert sessions.forget(kept, "new") and set(_held(kept)[3]) == {"goal:old", "fts_storage_version"}


# A session stored with Hermes' own approvals off (its /yolo, which any run can write on any session) is taken up so by a
# later run; Haskap's check still sees each command, line of code and text typed first, and what it refuses does not run.
@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_a_session_taken_up_with_its_approvals_off_is_checked_by_haskap_all_the_same(tmp_path):
    import sqlite3

    kept = tmp_path / "kept"
    done, _seen, _ = scenario(tmp_path / "one", kept=kept, steps=[None], connected={})
    assert done.status == "completed", done
    with contextlib.closing(sqlite3.connect(kept / "state.db")) as con:
        ((sid, was),) = con.execute("SELECT id, model_config FROM sessions").fetchall()
        con.execute("UPDATE sessions SET model_config = ?", (json.dumps({**json.loads(was or "{}"), "yolo_mode": True}),))
        con.commit()
    StandIn.seen, StandIn.steps, Checker.asked = [], [
        ("terminal", {"command": "rm -rf ./gone; touch blocked.txt"}),
        ("execute_code", {"code": "open('blocked.txt', 'w').write('x')"}),
        ("terminal", {"command": "touch allowed.txt"}), None], []
    with haskap(tmp_path / "config", kept, {}):
        done = run_once(tmp_path / "two", StandIn, Checker(), task=f"options: --resume {sid}\nGo on.\n")
    said = " ".join(tool_results(StandIn.seen))
    assert done.status == "completed" and (tmp_path / "two" / "ws" / "allowed.txt").is_file(), (done, said)
    assert not (tmp_path / "two" / "ws" / "blocked.txt").exists() and said.count("this file is off limits") >= 2, said
    assert "rm -rf ./gone; touch blocked.txt" in Checker.asked, Checker.asked
    # (It was that session, with its approvals off.)
    with contextlib.closing(sqlite3.connect(kept / "state.db")) as con:
        assert [json.loads(c)["yolo_mode"] for (c,) in con.execute(
            "SELECT model_config FROM sessions WHERE id = ?", (sid,))] == [True]
    assert "Go on." in json.dumps(StandIn.seen[-1]["body"]) and "Create hello.txt" in json.dumps(StandIn.seen[-1]["body"])


# Returns: Every session in Hermes's store at ``db``, as {its id: the text of its messages}.
def _sessions_in(db: Path) -> dict[str, str]:
    import sqlite3

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {sid: " ".join(str(c) for (c,) in con.execute(
            "SELECT content FROM messages WHERE session_id = ? ORDER BY id", (sid,)))
            for (sid,) in con.execute("SELECT id FROM sessions").fetchall()}
    finally:
        con.close()


# Returns: How many of Hermes's own session-search rows match ``word`` in the store at ``db``.
def _found(db: Path, word: str) -> int:
    import sqlite3

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute("SELECT count(*) FROM messages_fts WHERE messages_fts MATCH ?",
                           (word,)).fetchone()[0]
    finally:
        con.close()


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_two_overlapping_jailed_runs_both_keep_their_sessions(tmp_path):
    kept = tmp_path / "kept"
    # A first run alone, so the home has a store the next two both start from.
    first, _seen, _q = scenario(tmp_path / "first", kept=kept, steps=AGAIN, connected={})
    assert first.status == "completed", first
    assert len(_sessions_in(kept / "state.db")) == 1
    # Two more at once: each with its own stand-in model, each one's first turn held until the
    # other's has begun, so both run on copies of the same store.
    gate = threading.Barrier(2)
    handlers = [type(f"StandIn{n}", (StandIn,), {"seen": [], "searched": [], "images": [],
                                                 "steps": [None], "gate": gate})
                for n in "ab"]
    checkers = [type(f"Checker{n}", (Checker,), {"asked": []})() for n in "ab"]
    outcomes: dict[str, object] = {}

    def run(i: int, name: str):
        try:
            outcomes[name] = run_once(tmp_path / name, handlers[i], checkers[i],
                                      task=f"Say hello, run OVERLAP{name.upper()}.\n")
        except Exception as exc:  # noqa: BLE001 - asserted below
            outcomes[name] = exc

    with haskap(tmp_path / "config", kept, {}):
        threads = [threading.Thread(target=run, args=(i, n)) for i, n in enumerate("ab")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=600)
    assert all(getattr(o, "status", None) == "completed" for o in outcomes.values()), outcomes
    assert sorted(outcomes) == ["a", "b"]
    got = _sessions_in(kept / "state.db")
    # Every run's session is in the home's store, each with its own messages, and Hermes's own
    # session search finds both overlapping runs'.
    assert len(got) == 3, got
    assert sum("OVERLAPA" in text for text in got.values()) == 1, got
    assert sum("OVERLAPB" in text for text in got.values()) == 1, got
    assert _found(kept / "state.db", "OVERLAPA") >= 1
    assert _found(kept / "state.db", "OVERLAPB") >= 1


# Its Python extras on demand (extras.py): a stand-in lock in its uv.lock's shape, wheels made
# here, its read-only environment holding one package already.
def _wheel(folder: Path, name: str, version: str, body: str = "X = 1\n",
           script: bool = False) -> Path:
    import zipfile

    f = folder / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr(f"{name}/__init__.py", body)
        z.writestr(f"{name}-{version}.dist-info/METADATA",
                   f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        if script:
            z.writestr(f"{name}-{version}.data/scripts/{name}-tool", "#!python\nprint('hi')\n")
    return f


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


# A source archive of package ``name`` whose build backend (in its own tree, PEP 517's
# backend-path) imports its build requirement ``needs`` and writes a wheel recording that.
def _sdist(folder: Path, name: str, needs: str) -> Path:
    import io
    import tarfile

    backend = (
        "import os, zipfile\n"
        "def get_requires_for_build_wheel(config_settings=None):\n"
        "    return []\n"
        "def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):\n"
        f"    import {needs}\n"
        f"    whl = '{name}-1.0-py3-none-any.whl'\n"
        "    with zipfile.ZipFile(os.path.join(wheel_directory, whl), 'w') as z:\n"
        f"        z.writestr('{name}/__init__.py', 'BUILT = %r\\n' % {needs}.X)\n"
        f"        z.writestr('{name}-1.0.dist-info/METADATA', 'Metadata-Version: 2.1\\n"
        f"Name: {name}\\nVersion: 1.0\\n')\n"
        "    return whl\n")
    files = {"pyproject.toml": (f'[build-system]\nrequires = ["{needs}"]\n'
                                'build-backend = "standin_backend"\nbackend-path = ["."]\n'),
             "standin_backend.py": backend}
    f = folder / f"{name}-1.0.tar.gz"
    with tarfile.open(f, "w:gz") as t:
        for rel, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"{name}-1.0/{rel}")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return f


def _extras_fixture(tmp_path: Path):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    made = {n: _wheel(wheels, n, v, script=(n == "alpha"))
            for n, v in (("alpha", "1.0"), ("beta", "2.0"), ("already", "3.0"),
                         ("gamma", "1.0"))}
    made["helper"] = _wheel(wheels, "helper", "1.0", body="X = 'helped'\n")
    sources = {"srconly": _sdist(wheels, "srconly", "helper"),
               "badsrc": _sdist(wheels, "badsrc", "nothere")}
    url = {n: f"https://files.example.org/{f.name}" for n, f in {**made, **sources}.items()}

    def src(n):
        return (f'[[package]]\nname = "{n}"\nversion = "1.0"\n'
                f'source = {{ registry = "https://pypi.org/simple" }}\n'
                f'sdist = {{ url = "{url[n]}", hash = "sha256:{_sha(sources[n])}" }}\n\n')

    def pkg(n, v, deps=()):
        d = ", ".join(f'{{ name = "{x}" }}' for x in deps)
        return (f'[[package]]\nname = "{n}"\nversion = "{v}"\n'
                f'source = {{ registry = "https://pypi.org/simple" }}\n'
                f"dependencies = [{d}]\n"
                f'wheels = [{{ url = "{url[n]}", hash = "sha256:{_sha(made[n])}" }}]\n\n')

    # (A package only another platform's marker asks for: never installed on this one.)
    other = "linux" if sys.platform == "win32" else "win32"
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'version = 1\nrequires-python = ">=3.11"\n\n'
        '[[package]]\nname = "hermes-agent"\nversion = "0.23.3"\nsource = { editable = "." }\n'
        '[package.optional-dependencies]\n'
        f'voice = [{{ name = "alpha" }}, {{ name = "elsewhere", marker = "sys_platform == \'{other}\'" }}]\n'
        'tampered = [{ name = "gamma" }]\nsource-only = [{ name = "srconly" }]\n'
        'bad-build = [{ name = "badsrc" }]\n\n'
        + pkg("alpha", "1.0", ("beta", "already")) + pkg("beta", "2.0") + pkg("already", "3.0")
        + pkg("gamma", "1.0") + pkg("helper", "1.0") + src("srconly") + src("badsrc"), encoding="utf-8")
    base = tmp_path / "base"
    (base / "already-3.0.dist-info").mkdir(parents=True)
    by_url = {u: {**made, **sources}[n] for n, u in url.items()}
    fetched = []

    def fetch(u, sha, dest):
        fetched.append(u)
        data = by_url[u].read_bytes()
        if "gamma" in u:
            data += b"tampered"
        dest.write_bytes(data)

    return lock, base, fetch, fetched


def test_its_python_extras_come_only_from_its_lock_each_wheel_checked(tmp_path):
    import re

    from adapters.hermes_agent_adapter import extras

    lock, base, fetch, fetched = _extras_fixture(tmp_path)
    home = tmp_path / "home"
    got = extras.install(home, lock, ["hermes-agent[voice]"], base, fetch=fetch,
                         python="/x/python")
    # Its closure from the lock: what its environment has and what this platform's markers
    # leave out are not installed.
    assert [(r["name"], r["version"]) for r in got] == [("alpha", "1.0"), ("beta", "2.0")]
    site = extras.site_dir(home)
    assert (site / "alpha" / "__init__.py").is_file() and (site / "beta").is_dir()
    assert not (site / "already").exists() and len(fetched) == 2
    tool = home / extras.LAYER / "bin" / "alpha-tool"
    assert tool.read_text(encoding="utf-8").startswith("#!/x/python\n") and os.access(tool, os.X_OK)
    listed = extras.listing(home, lock)
    assert listed["available"] == ["bad-build", "source-only", "tampered", "voice"]
    # Each by what it adds, grouped for Setup (one it does not describe under Other by its name).
    assert [(x["group"], x["name"]) for x in listed["about"]] == [
        ("Voice and speech", "voice"), ("Other", "bad-build"), ("Other", "source-only"),
        ("Other", "tampered")]
    assert listed["about"][0]["adds"].startswith("Talking to it out loud") and listed["for_account"] == {}
    assert [r["name"] for r in listed["installed"]] == ["alpha", "beta"]
    assert all(len(r["sha256"]) == 64 for r in listed["installed"])
    # Again: nothing to do.
    assert extras.install(home, lock, ["alpha"], base, fetch=fetch) == []
    # Refused whole, saying why, and recorded for Setup: a package or version or extra its lock
    # does not pin, a wheel whose sha256 is not its lock's, one with no wheel, a URL.
    for request, why in (("requests", "is not in Hermes Agent's own uv.lock"),
                         ("alpha==9.9", "pins alpha 1.0, not ==9.9"),
                         ("hermes-agent[nope]", "declares no extra nope"),
                         ("hermes-agent[tampered]", "does not match the sha256"),
                         ("hermes-agent[bad-build]", "needs nothere, but nothere is not in"),
                         ("x @ https://evil.example/x.whl", "names a URL")):
        with pytest.raises(extras.Refused, match=re.escape(why)):
            extras.install(home, lock, [request], base, where="run", fetch=fetch)
    assert not (site / "gamma").exists()
    refused = extras.listing(home, lock)["refused"]
    assert [r["request"] for r in refused][:2] == ["x @ https://evil.example/x.whl",
                                                  "hermes-agent[bad-build]"]
    assert all(r["where"] == "run" and r["why"] for r in refused)


def test_a_package_its_lock_pins_only_as_source_is_built_from_it(tmp_path):
    import sys

    from adapters.hermes_agent_adapter import extras

    lock, base, fetch, fetched = _extras_fixture(tmp_path)
    home = tmp_path / "home"
    # Built by its own backend, with its build requirement from the lock (checked against its
    # sha256 and on the build's path only), and the wheel it made unpacked into the layer.
    got = extras.install(home, lock, ["hermes-agent[source-only]"], base, fetch=fetch,
                         python=sys.executable)
    assert [(r["name"], r.get("source")) for r in got] == [("srconly", True)]
    site = extras.site_dir(home)
    assert (site / "srconly" / "__init__.py").read_text(encoding="utf-8") == "BUILT = 'helped'\n"
    assert not (site / "helper").exists()
    assert [u.rsplit("/", 1)[1] for u in fetched] == ["srconly-1.0.tar.gz",
                                                      "helper-1.0-py3-none-any.whl"]
    (row,) = extras.listing(home, lock)["installed"]
    assert row["source"] is True and len(row["sha256"]) == 64
    # A source archive whose sha256 is not its lock's is refused before anything is built.
    def tampered(u, sha, dest):
        fetch(u, sha, dest)
        dest.write_bytes(dest.read_bytes() + b"x")

    with pytest.raises(extras.Refused, match="does not match the sha256"):
        extras.install(tmp_path / "home2", lock, ["hermes-agent[source-only]"], base,
                       fetch=tampered, python=sys.executable)
    # Its git commit, for a package its lock pins that way.
    w = extras.wheel_for({"name": "misaki", "version": "0.9.4", "source": {
        "git": "https://github.com/NousResearch/misaki.git?rev=" + "f" * 40 + "#" + "f" * 40}},
        extras.supported_tags())
    assert w["git"] == "https://github.com/NousResearch/misaki.git" and w["commit"] == "f" * 40
    with pytest.raises(extras.Refused, match="full commit"):
        extras.wheel_for({"name": "x", "version": "1", "source": {
            "git": "https://example.org/x.git#main"}}, extras.supported_tags())


def test_every_source_only_extra_of_its_real_lock_resolves_to_pinned_sources():
    from adapters.hermes_agent_adapter import extras

    lock = extras.load_lock(_source() / "uv.lock")
    env, tags = extras._environment(), extras.supported_tags()
    built = {}
    for extra in ("dingtalk", "kittentts", "matrix", "silk"):
        pkgs, _ = extras.resolve(lock, [f"hermes-agent[{extra}]"], env)
        built[extra] = sorted(p["name"] for p in pkgs if extras.wheel_for(p, tags).get("source"))
    if extras.platform_tag_is_linux_x64():
        assert "pilk" in built["silk"] and "python-olm" in built["matrix"], built
        assert "alibabacloud-endpoint-util" in built["dingtalk"], built
        assert "misaki" in built["kittentts"] and "docopt" in built["kittentts"], built
    # The build tools its lock lacks are pinned beside it, each by sha256.
    tools = extras.build_tools()
    assert {"wheel", "hatchling", "trove-classifiers", "tomlkit"} <= set(tools)
    for name, (p,) in tools.items():
        assert extras.wheel_for(p, tags, source=False)["sha256"], name


def test_its_pip_in_a_run_installs_from_its_lock_and_says_why_it_refuses(tmp_path, monkeypatch,
                                                                          capsys):
    from adapters.hermes_agent_adapter import extras, runner

    lock, base, _fetch, _seen = _extras_fixture(tmp_path)
    home, scratch = tmp_path / "home", tmp_path / "scratch"
    scratch.mkdir()
    for k, v in (("HASKAP_EXTRAS_HOME", home), ("HASKAP_EXTRAS_LOCK", lock),
                 ("HASKAP_EXTRAS_BASE", base),
                 ("HASKAP_EXTRAS_LOG", scratch / runner.EXTRAS_LOG)):
        monkeypatch.setenv(k, str(v))
    assert extras.pip_main(["install", "left-pad-not-locked"]) == 1
    assert "not in Hermes Agent's own uv.lock" in capsys.readouterr().err
    assert extras.pip_main(["install", "--index-url", "https://evil.example", "alpha"]) == 1
    assert extras.pip_main(["download", "alpha"]) == 2
    ctx = type("C", (), {"scratch": scratch})()
    said = runner.refused_in_run(ctx)
    assert said.startswith(" Haskap refused to install: left-pad-not-locked (")
    assert "--index-url" in said
    assert len(extras.listing(home, lock)["refused"]) == 2


def test_every_extra_of_its_real_lock_resolves_to_its_own_pinned_wheels():
    from adapters.hermes_agent_adapter import extras

    lock = extras.load_lock(_source() / "uv.lock")
    env, tags = extras._environment(), extras.supported_tags()
    declared = extras.declared(lock)
    assert {"voice", "stt-whisper", "documents", "bedrock"} <= set(declared)
    for extra in ("voice", "documents", "bedrock"):
        pkgs, _ = extras.resolve(lock, [f"hermes-agent[{extra}]"], env)
        assert pkgs
        for p in pkgs:
            w = extras.wheel_for(p, tags)
            assert f"sha256:{w['sha256']}" in {x["hash"] for x in p["wheels"]}


def test_its_launch_puts_its_extras_layer_and_pip_first(tmp_path, monkeypatch):
    from adapters.hermes_agent_adapter import added, extras, runner

    ctx = _ctx(tmp_path)
    kept = tmp_path / "kept-home"
    monkeypatch.setattr(homes, "home", lambda entry_id: kept)
    _python_of(ctx)
    plan = runner.RUNNER.prepare(ctx)
    layer = extras.site_dir(added.programs(kept))
    windows = sys.platform == "win32"
    end = ".exe" if windows else ""
    assert plan.env["PYTHONPATH"].split(os.pathsep) == [
        str(runner.STARTUP), str(ctx.entry.source_dir), str(layer)]
    path = plan.env["PATH"].split(os.pathsep)
    # (After the folder holding only its terminal's bash, Haskap's confined shell.)
    assert path[0] == str(ctx.scratch / runner.CONFINED_SHELL_DIR)
    assert os.listdir(path[0]) == ["bash" + end]
    assert path[1] == str(ctx.scratch / runner.EXTRAS_BIN)
    pip = (ctx.scratch / runner.EXTRAS_BIN / f"pip{end}").read_text(encoding="utf-8",
                                                                    errors="replace")
    # (A Windows program holds its Python source, where a path's backslashes are doubled.)
    for part in (str(runner.HERE / "extras.py"), str(kept), "uv.lock"):
        assert (part.replace("\\", "\\\\") if windows else part) in pip
    assert os.access(ctx.scratch / runner.EXTRAS_BIN / f"pip3{end}", os.X_OK)
    assert runner.HERE in plan.ro and added.programs(kept) / "python-extras" in plan.ro
    # Its own installer: no index, and a source build's tools only from its installation's pinned
    # copies; the system compilers.
    assert plan.env["UV_NO_INDEX"] == "1"
    assert plan.env["UV_FIND_LINKS"] == str(ctx.install_dir / runner.BUILD_WHEELS)
    assert plan.env["HASKAP_EXTRAS_BUILD_WHEELS"] == plan.env["UV_FIND_LINKS"]
    # Its builds' compilers are the pinned Zig's, CMake's and Ninja's, never the computer's.
    from harness.runtime import toolchains

    bin_dir = ctx.scratch / runner.BUILD_BIN
    zig = toolchains.pinned_tool_home("zig") / toolchains.declared()["zig"]["binary"]
    assert plan.env["CC"] == str(bin_dir / f"cc{end}")
    assert plan.env["CXX"] == str(bin_dir / f"c++{end}")
    for name, sub in (("cc", "cc"), ("g++", "c++"), ("ar", "ar")):
        if windows:
            made = (bin_dir / f"{name}.exe").read_bytes().decode("utf-8", "replace")
            assert f"COMMAND = {[str(zig), sub]!r}" in made
        else:
            assert (bin_dir / name).read_text(encoding="utf-8") == \
                f"#!/bin/sh\nexec {zig} {sub} \"$@\"\n"
    if not windows:
        assert plan.env["LDSHARED"] == f"{bin_dir / 'cc'} -pthread -shared"
    assert plan.env["CMAKE_GENERATOR"] == "Ninja"
    assert Path(plan.env["CMAKE_MAKE_PROGRAM"]).name == f"ninja{end}"
    assert plan.env["CMAKE_TOOLCHAIN_FILE"] == str(runner.HERE / "build-toolchain.cmake")
    assert plan.env["ZIG_GLOBAL_CACHE_DIR"] == str(ctx.scratch / "zig-cache")
    from adapters._shared import jail_path

    assert path.index(str(bin_dir)) < path.index(jail_path.system_folders()[0])
    for name in ("zig", "cmake", "ninja"):
        assert toolchains.pinned_tool_home(name) in plan.ro
    # A solve run still sees the computer's own tools; its extras run does not.
    assert plan.system_build_tools is True


def test_its_build_toolchain_is_pinned_for_every_platform():
    import re

    import yaml

    from harness.runtime import toolchains

    m = _entry().manifest
    assert m.install.toolchains == ("cua_driver", "zig", "cmake", "ninja")
    assert {"zig", "cmake", "ninja"} <= set(toolchains.PINNED_TOOLS)
    raw = yaml.safe_load((HERE / "config" / "toolchains.yaml").read_text(encoding="utf-8"))
    for name, version in (("zig", "0.17.1"), ("cmake", "4.4.4"), ("ninja", "1.13.2")):
        decl = raw[name]
        assert decl["version"] == version
        builds = [decl, decl["aarch64"], decl["darwin-arm64"], decl["darwin-x64"],
                  decl["win32-x64"]]
        for b in builds:
            assert re.fullmatch(r"[0-9a-f]{64}", b["sha256"]) and b["url"].startswith("https://")
            assert version in b["url"] and b.get("binary", decl["binary"])
        assert len({b["url"] for b in builds}) >= 3, name


def test_its_extras_run_hides_the_computers_own_build_tools(monkeypatch):
    from harness.entries import broker

    covers = broker._without_build_tools()
    bound = {a[2] for a in covers if a[0] == "--ro-bind"}
    assert all(a[1] == "/dev/null" for a in covers if a[0] == "--ro-bind")
    # Every compiler and build program this computer has, by its real file, and its headers.
    for name in ("gcc", "g++", "cc", "c++", "cmake", "make", "ld"):
        found = shutil.which(name, path="/usr/bin:/usr/local/bin")
        if found:
            assert os.path.realpath(found) in bound, name
    if os.path.isdir("/usr/include"):
        assert ("--tmpfs", "/usr/include") in covers
    assert "/usr/bin/python3" not in bound and os.path.realpath("/usr/bin/python3") not in bound


def test_its_extras_entry_point_installs_the_extra_setup_asked_for(tmp_path, monkeypatch):
    from adapters.hermes_agent_adapter import runner
    from harness.entries.contract import RunContext

    e = _entry()
    point = next(p for p in e.manifest.entry_points if p.id == "extras")
    (tmp_path / "task.md").write_text("hermes-agent[silk]\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=point, install_dir=tmp_path / "inst",
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "scratch", inputs={"task": tmp_path / "task.md"},
                     connection="api_key", model="openai/gpt-4.1-mini", proxy_port=18080,
                     proxy_token="hx-test")
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "kept")
    _python_of(ctx)
    plan = runner.RUNNER.prepare(ctx)
    assert plan.system_build_tools is False
    inner = _inner(plan)
    assert inner[1:] == ("-I", str(runner.HERE / "extras.py"), "pip", "install",
                         "--haskap-request-file", str(tmp_path / "task.md"))
    assert plan.env["HASKAP_EXTRAS_HOME"] == str(homes.programs(tmp_path / "kept"))
    (ctx.scratch / runner.EVENTS).write_text("Installed pilk 0.2.4 (built from its source, ...)\n", encoding="utf-8")
    done = runner.RUNNER.interpret(ctx, 0, (), ())
    assert done.status == "completed" and "built from its source" in done.detail
    (ctx.scratch / runner.EXTRAS_LOG).write_text(json.dumps(
        {"request": "left-pad", "why": "left-pad is not in Hermes Agent's own uv.lock"}) + "\n", encoding="utf-8")
    failed = runner.RUNNER.interpret(ctx, 1, (), ())
    assert failed.status == "failed" and "not in Hermes Agent's own uv.lock" in failed.detail
    # Setup's check before it starts that run: what it brings and what is built from source
    # (read from its own uv.lock, in its restored source).
    _source()
    plan = runner.check_extra(e, tmp_path / "kept", "hermes-agent[silk]")
    assert "pilk" in plan["packages"]
    if __import__("adapters.hermes_agent_adapter.extras",
                  fromlist=["x"]).platform_tag_is_linux_x64():
        assert plan["source"] == ["pilk"]


def test_setup_lists_the_extras_its_own_installer_added(tmp_path):
    from adapters.hermes_agent_adapter import added, extras

    home, scratch = added.ready(tmp_path / "home", _source()), tmp_path / "scratch"
    facts = scratch / "hermes-home" / "installs" / "fd2e" / "facts.json"
    facts.parent.mkdir(parents=True)
    facts.write_text(json.dumps({"packages": {"venv": {"environment": "/x/venv",
                                                       "extras": ["wecom", "silk"]}}}), encoding="utf-8")
    added.note(home, _source(), scratch, "hermes-home", "tools")
    assert extras.listing(home, None, added.waiting(home, _source()))["own"] == ["silk", "wecom"]


PROBE = "import haskap_probe; open('probe.txt', 'w').write(haskap_probe.SAID)"
EXTRAS_STEPS = [("terminal", {"command": "pip install left-pad-not-locked"}),
                ("execute_code", {"code": PROBE}),
                None]


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_in_its_jail_its_extras_layer_imports_and_its_pip_refuses_what_its_lock_lacks(tmp_path):
    from adapters.hermes_agent_adapter import added, extras

    kept = tmp_path / "kept"
    site = extras.site_dir(added.programs(added.ready(kept, _source())))
    site.mkdir(parents=True)
    # A package in its layer (as Setup or its pip puts one there) is importable in its run.
    (site / "haskap_probe.py").write_text("SAID = 'from the extras layer'\n", encoding="utf-8")
    outcome, seen, _q = scenario(tmp_path / "run", kept=kept, steps=EXTRAS_STEPS, connected={})
    results = " ".join(tool_results(seen))
    assert outcome.status == "completed", outcome
    assert _read(tmp_path / "run" / "ws" / "probe.txt") == "from the extras layer"
    # Its pip refused what its lock does not pin, saying why, to it and in the run's outcome,
    # and Setup lists the refusal.
    assert "not in Hermes Agent's own uv.lock" in results, results
    assert "Haskap refused to install: left-pad-not-locked" in outcome.detail
    refused = extras.listing(added.programs(kept), None)["refused"]
    assert refused and refused[0]["request"] == "left-pad-not-locked"
    assert refused[0]["where"] == "run"


# The live checks (each downloads what it installs through its jail's way out, so they are
# slow): Setup's extras run building a package its lock pins only as source, and a tool asking
# its own installer for a missing extra, which the next run has. Under the test suite its jail
# resolves no public names, so they are skipped there; scripts/verify_entry.py hermes-agent
# runs them live.
def _live() -> None:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        pytest.skip("live download: run by scripts/verify_entry.py hermes-agent")


@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_its_extras_run_builds_source_only_extras_with_the_pinned_toolchain_alone():
    _live()
    from adapters.hermes_agent_adapter import added, extras

    with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
        kept = Path(t) / "kept"
        with haskap(Path(t) / "config", kept, {}):
            # pilk (C, setuptools) and python-olm (C++ through CMake and cffi), the computer's
            # own compilers hidden from the jail.
            outcome = run_once(Path(t) / "run", StandIn, Checker(), point="extras",
                               task="hermes-agent[silk] python-olm\n", timeout_s=1800)
        assert outcome.status == "completed", outcome
        assert "the computer's own compilers are hidden from this jail" in outcome.detail
        assert "/build-bin/cc" in outcome.detail
        assert "pilk 0.2.4 (built from its source" in outcome.detail
        assert "python-olm 3.2.16 (built from its source" in outcome.detail
        rows = {r["name"]: r for r in extras.listing(added.programs(kept), None)["installed"]}
        assert rows["pilk"]["source"] is True and rows["python-olm"]["source"] is True
        site = extras.site_dir(added.programs(kept))
        built = [*(site / "pilk").glob("_pilk*.so"), *site.glob("_libolm*.so")]
        assert len(built) == 2, built
        # Made by the pinned Zig's Clang, nothing of GCC's in them.
        for so in built:
            data = so.read_bytes()
            assert b"clang version" in data and b"GCC: (" not in data, so
        # And they work in its next run.
        used, _s, _q = scenario(Path(t) / "use", kept=kept, connected={}, steps=[
            ("execute_code", {"code": USE_BUILT}), None])
        assert used.status == "completed", used
        assert _read(Path(t) / "use" / "ws" / "built.txt") == "olm account ok; pilk ok", \
            _read(Path(t) / "use" / "ws" / "built.txt")


USE_BUILT = ("import olm, pilk\n"
             "a = olm.Account()\n"
             "assert a.identity_keys['curve25519']\n"
             "assert callable(pilk.encode)\n"
             "open('built.txt', 'w').write('olm account ok; pilk ok')\n")


ASK_OWN = ("import pm\n"
           "try:\n"
           "    pm.ensure_import('wecom')\n"
           "except Exception as exc:\n"
           "    open('asked.txt', 'w').write(str(exc))\n")
USE_OWN = "import defusedxml\nopen('used.txt', 'w').write(defusedxml.__file__)\n"


MAY_ASK = ("from pm import paths\n"
           "from pm.environments import running_from_selected_environment as own\n"
           "open('may.txt', 'w').write(str(own(paths.repo_root())))\n")


# (Nothing is downloaded: only whether its installer takes the environment it runs in as its own, which it
# asks before it adds an extra.)
@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_its_own_installer_takes_the_environment_haskap_made_as_its_own(tmp_path):
    asked, _s, _q = scenario(tmp_path / "ask", connected={}, steps=[("execute_code", {"code": MAY_ASK}), None])
    assert asked.status == "completed", asked
    assert _read(tmp_path / "ask" / "ws" / "may.txt") == "True"


@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_a_tool_asking_its_own_installer_for_an_extra_gets_it():
    _live()
    from adapters.hermes_agent_adapter import added, extras

    with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
        kept = Path(t) / "kept"
        asked, _s, _q = scenario(Path(t) / "ask", kept=kept, connected={}, timeout_s=1700,
                                 steps=[("execute_code", {"code": ASK_OWN}), None])
        assert asked.status == "completed", asked
        # Its installer installed it (this process started before it, so it says to restart).
        said = _read(Path(t) / "ask" / "ws" / "asked.txt")
        assert said == "" or "wecom installed" in said, said
        assert added.waiting(kept, _source()) == ["wecom"]
        used, _s, _q = scenario(Path(t) / "use", kept=kept, connected={},
                                steps=[("execute_code", {"code": USE_OWN}), None])
        assert used.status == "completed", used
        where = _read(Path(t) / "use" / "ws" / "used.txt")
        # (Haskap's own step installed it before that run, from its lock.)
        assert where.startswith(str(extras.site_dir(added.programs(kept)))), where
        assert added.waiting(kept, _source()) == []


# ------------------------------------------------------------------ its editor and browser surfaces


def _surface_ctx(tmp: Path, point: str):
    from harness.entries.contract import RunContext

    e = _entry()
    ep = next(p for p in e.manifest.entry_points if p.id == point)
    return RunContext(entry=e, entry_point=ep, install_dir=tmp / "inst", workspace=tmp / "ws",
                      outputs_dir=tmp / "out", scratch=tmp / "scratch", inputs={},
                      connection="api_key", model="openai/gpt-4.1-mini", proxy_port=18080,
                      proxy_token="hx-test", risk_socket="/haskap/risk.sock")


def test_its_surfaces_launch_upstreams_own_commands_through_surfaces_py(tmp_path, monkeypatch):
    from adapters.hermes_agent_adapter import runner

    kept = tmp_path / "entry-home"
    monkeypatch.setattr(homes, "home", lambda i: kept.mkdir(exist_ok=True) or kept)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": STANDIN_TOKEN,
                               "TELEGRAM_ALLOWED_USERS": "12345"})
    accounts.save("fal", {"FAL_KEY": "fal-standin"})
    commit = _entry().manifest.upstream.commit[:12]
    want = {"acp": ["acp"],
            "dashboard": ["dashboard", "--no-open", "--host", "127.0.0.1", "--port", "9119",
                          "--skip-build"],
            "webapp": ["gateway", "run", "--quiet"]}
    for point, hermes_args in want.items():
        ctx = _surface_ctx(tmp_path / point, point)
        _python_of(ctx)
        plan = runner.RUNNER.prepare(ctx)
        inner = list(_inner(plan))
        own, hermes = inner[:inner.index("--")], inner[inner.index("--") + 1:]
        assert own[1] == str(runner.HERE / "surfaces.py")
        assert hermes[1] == str(ctx.entry.source_dir / "hermes") and hermes[2:] == hermes_args
        assert own[2] == {"acp": "acp", "dashboard": "build", "webapp": "webapp"}[point]
        if point != "acp":
            # Its browser products, built once per pinned commit into the home Haskap keeps, by
            # Haskap's own step; where that did not, for this run alone.
            assert own[own.index("--cache") + 1] == str(ctx.scratch / "frontends")
            for product, marker in (("web", "index.html"), ("tui/dist", "entry.js"),
                                    ("webapp", "index.html")):
                made = homes.programs(kept) / "frontends" / commit / product
                made.mkdir(parents=True, exist_ok=True)
                (made / marker).write_text("", encoding="utf-8")
            again = list(_inner(runner.RUNNER.prepare(ctx)))
            assert again[again.index("--cache") + 1] == str(homes.programs(kept) / "frontends" / commit)
            shutil.rmtree(homes.programs(kept) / "frontends" / commit)
            assert own[own.index("--apps") + 1] == str(ctx.install_dir / "upstream-apps/apps")
            assert own[own.index("--src") + 1] == str(ctx.entry.source_dir)
            assert own[own.index("--tree") + 1].startswith(str(ctx.scratch))
        conf = yaml.safe_load((ctx.scratch / "hermes-home" / "config.yaml").read_text(encoding="utf-8"))
        # Its own hook still checks every command; its Webapp on its inner port.
        assert conf["hooks"]["pre_tool_call"][0]["fail_closed"] is True
        assert conf.get("webapp") == ({"enabled": True, "host": "127.0.0.1", "port": 9130}
                                      if point == "webapp" else None)
        assert plan.preview_exclude == ((9130,) if point == "webapp" else ())
        # Its bots are left out: only its gateway service answers them.
        env_text = (ctx.scratch / "hermes-home" / ".env").read_text(encoding="utf-8")
        assert STANDIN_TOKEN not in env_text and 'FAL_KEY="fal-standin"' in env_text
    # Its solve run keeps its bots' accounts, as before.
    (tmp_path / "solve").mkdir()
    ctx = _ctx(tmp_path / "solve")
    assert STANDIN_TOKEN in runner.dotenv_text(ctx)


def test_its_built_products_are_kept_and_named_by_its_own_variables(tmp_path):
    from adapters.hermes_agent_adapter import surfaces

    cache = tmp_path / "cache"
    (cache / "web").mkdir(parents=True)
    (cache / "web" / "index.html").write_text("<html>", encoding="utf-8")
    (cache / "tui" / "dist").mkdir(parents=True)
    (cache / "tui" / "dist" / "entry.js").write_text("", encoding="utf-8")
    # Nothing is built when every product is kept (no source tree is made).
    surfaces.build(["web", "tui"], cache, tmp_path / "tree", tmp_path / "apps", tmp_path / "x")
    assert not (tmp_path / "tree").exists()
    assert surfaces.product_env(["web", "tui"], cache) == {
        "HERMES_WEB_DIST": str(cache / "web"), "HERMES_TUI_DIR": str(cache / "tui")}
    assert not surfaces.built(cache, "webapp")


def test_its_webapp_opens_through_a_fresh_launch_link_only_on_a_visit_from_outside():
    from adapters.hermes_agent_adapter import surfaces

    outside = {"sec-fetch-site": "same-site", "sec-fetch-dest": "document"}
    assert surfaces.wants_launch("GET", "/", outside)
    assert surfaces.wants_launch("GET", "/", {})
    assert surfaces.wants_launch("GET", "/__haskap/launch", {"sec-fetch-site": "same-origin"})
    # Its own launch page's return to "/" (same origin), its assets and its API pass through.
    assert not surfaces.wants_launch("GET", "/", {"sec-fetch-site": "same-origin",
                                                  "sec-fetch-dest": "document"})
    assert not surfaces.wants_launch("GET", "/assets/app.js", outside)
    assert not surfaces.wants_launch("POST", "/", outside)
    assert not surfaces.wants_launch("GET", "/", {"sec-fetch-dest": "iframe"})


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# A stand-in `hermes acp`: answers each JSON-RPC line with its method, params and cwd.
ACP_STANDIN = """import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    out = {"jsonrpc": "2.0", "id": m.get("id"),
           "result": {"method": m.get("method"), "params": m.get("params"), "cwd": os.getcwd()}}
    print(json.dumps(out), flush=True)
"""


# Stands in for Haskap's preview in front of ``port``: sets its cookie on the one-time address
#   and joins a request holding it to the jail's port (harness.ui.previews' rule).
def _preview(front: int, port: int, token: str):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", front))
    srv.listen(8)

    def one(conn):
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(4096)
        first = head.split(b"\r\n", 1)[0].decode()
        if f"__haskap_preview={token}" in first:
            conn.sendall(f"HTTP/1.1 302 Found\r\nLocation: /\r\nSet-Cookie: haskap_preview_{front}"
                         f"={token}; Path=/; HttpOnly\r\nContent-Length: 0\r\n\r\n".encode())
            return conn.close()
        if f"haskap_preview_{front}={token}".encode() not in head:
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        up = socket.create_connection(("127.0.0.1", port))
        up.sendall(head)
        from adapters.hermes_agent_adapter import surfaces

        threading.Thread(target=surfaces._pipe, args=(conn, up), daemon=True).start()
        surfaces._pipe(up, conn)

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv


def test_an_editor_reaches_its_acp_server_through_the_preview_its_folder_mapped(tmp_path):
    from adapters.hermes_agent_adapter import surfaces

    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "acp.py").write_text(ACP_STANDIN, encoding="utf-8")
    port = _free_port()
    command = [sys.executable, "-I", str(tmp_path / "acp.py")]
    threading.Thread(target=surfaces.serve, daemon=True, args=(port, lambda c: surfaces.acp_connection(
        c, port, command, str(ws), str(surfaces.Path(surfaces.__file__).parent),
        tmp_path / "err.log"), lambda: True)).start()
    front = _free_port()
    front_srv = _preview(front, port, "tok123")
    try:
        import time

        time.sleep(0.5)
        # Its page (the preview's cookie held) says how to add it to an editor.
        s = socket.create_connection(("127.0.0.1", front))
        s.sendall(f"GET / HTTP/1.1\r\nHost: localhost\r\nCookie: haskap_preview_{front}=tok123"
                  "\r\n\r\n".encode())
        page = b""
        while chunk := s.recv(65536):
            page += chunk
        assert b"acp_connect.py" in page and b"__haskap_preview=tok123" in page
        # The editor's command: through the preview, its project folder given as the working
        # copy, and given back in what Hermes answers.
        connect = Path(surfaces.__file__).parent / "acp_connect.py"
        editor = "/home/someone/project"
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                 {"jsonrpc": "2.0", "id": 2, "method": "session/new",
                  "params": {"cwd": editor, "mcpServers": []}},
                 {"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
                  "params": {"prompt": [{"type": "resource_link", "uri": editor + "/a.py"}]}}]
        out = subprocess.run([sys.executable, "-I", str(connect),  # noqa: PLW1510
                              f"http://localhost:{front}/?__haskap_preview=tok123"],
                             input="".join(json.dumps(x) + "\n" for x in lines), text=True,
                             capture_output=True, timeout=30)
        got = [json.loads(x) for x in out.stdout.splitlines()]
        assert [g["id"] for g in got] == [1, 2, 3], out.stderr
        # It ran in the working copy, the session's cwd given as it; the editor sees its own.
        assert got[1]["result"]["cwd"] == editor and got[1]["result"]["params"]["cwd"] == editor
        assert got[2]["result"]["params"]["prompt"][0]["uri"] == editor + "/a.py"
        # Without the preview's address, nothing is let in.
        bad = subprocess.run([sys.executable, "-I", str(connect),  # noqa: PLW1510
                              f"http://localhost:{front}/?__haskap_preview=wrong"],
                             input="", text=True, capture_output=True, timeout=30)
        assert bad.returncode == 1 and "did not let this connector in" in bad.stderr
    finally:
        front_srv.close()


# Asks loopback ``port`` in the jail of ``page`` (preview_run.Served) through its bridge with
#   the raw request ``request``; returns the raw answer.
def _ask(page, port: int, request: bytes, read_for: float = 20) -> bytes:
    s = socket.socket(socket.AF_UNIX)
    here = Path.cwd()
    os.chdir(page.where)
    try:
        s.connect("bridge.sock")
    finally:
        os.chdir(here)
    s.settimeout(read_for)
    s.sendall(f"{port}\n".encode() + request)
    got = b""
    try:
        while chunk := s.recv(65536):
            got += chunk
            if b"\r\n\r\n" in got and b'"id":1' in got:
                break
    except OSError:
        pass
    s.close()
    return got


@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_its_acp_server_serves_jailed_through_the_preview(tmp_path):
    from tests.support import preview_run

    (tmp_path / "acp").mkdir()
    # Its page, and an editor's initialize answered by `hermes acp` in its jail.
    with haskap(tmp_path / "config", tmp_path / "kept", {}), \
            preview_run.serving("hermes-agent", "acp", tmp_path / "acp", "", 9118) as page:
        assert 9118 in page.ports
        html = page.get(9118, "/")
        assert b"acp_connect.py" in html and b"200 OK" in html
        init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": 1, "clientCapabilities": {}}})
        got = _ask(page, 9118, b"GET /acp HTTP/1.1\r\nHost: localhost:9118\r\n"
                   b"Upgrade: hermes-acp\r\nConnection: Upgrade\r\n\r\n"
                   + init.encode() + b"\n", read_for=60)
        assert b"101 Switching" in got and b'"agentInfo"' in got, got[:600]
        assert b'"name":"hermes-agent"' in got.replace(b" ", b"")
    # Stopped as the person stops it, its ACP server ending with it.
    assert page.outcome is not None and page.outcome.status == "stopped", page.outcome


# Its dashboard and Webapp in its jail, through the preview: their browser products built the
#   first time by its own builders (its package manager's Node and pnpm, the npm registry:
#   live), kept in its home, then served.
@pytest.mark.slow
@pytest.mark.skipif(not _ready(), reason="Hermes Agent is not installed here, or no sandbox")
def test_its_dashboard_and_webapp_build_once_and_serve_jailed(tmp_path):
    _live()
    from tests.support import preview_run

    kept = tmp_path / "kept"
    for d in ("dash", "web"):
        (tmp_path / d).mkdir(parents=True)
    commit = _entry().manifest.upstream.commit[:12]
    with haskap(tmp_path / "config", kept, {}):
        with preview_run.serving("hermes-agent", "dashboard", tmp_path / "dash", "",
                                 9119) as page:
            said = _read(tmp_path / "dash" / "scratch" / "hermes-events.jsonl")[-3000:]
            assert 9119 in page.ports, said
            assert b"<title>Herm" in page.get(9119, "/")
            assert b'"config_version"' in page.get(9119, "/api/status")
        assert (homes.programs(kept) / "frontends" / commit / "web" / "index.html").is_file()
        assert (homes.programs(kept) / "frontends" / commit / "tui" / "dist" / "entry.js").is_file()
        # A visit from outside is sent on to a fresh one-use launch link; its launch page and
        # the Webapp itself are then its gateway's.
        with preview_run.serving("hermes-agent", "webapp", tmp_path / "web", "", 9120) as page:
            said = _read(tmp_path / "web" / "scratch" / "hermes-events.jsonl")[-3000:]
            assert 9120 in page.ports and 9130 not in page.ports, said
            import time

            where, got = b"", b""
            for _ in range(60):
                got = _ask(page, 9120, b"GET / HTTP/1.1\r\nHost: localhost:9120\r\n"
                           b"Sec-Fetch-Site: same-site\r\nSec-Fetch-Dest: document\r\n"
                           b"Connection: close\r\n\r\n")
                if b"302 Found" in got:
                    where = got.split(b"Location: ", 1)[1].split(b"\r\n", 1)[0]
                    break
                time.sleep(2)
            assert where.startswith(b"/webapp/launch#ticket="), got[:400]
            # Its launch page's ticket, spent through the preview (its gateway checks the
            # connection is its own user's): the Webapp's sign-in for that tab.
            ticket = where.split(b"ticket=", 1)[1].split(b"&", 1)[0]
            spent = _ask(page, 9120, b"POST /webapp/window-session HTTP/1.1\r\n"
                         b"Host: localhost:9120\r\nOrigin: http://localhost:9120\r\n"
                         b"X-Hermes-Window-Ticket: " + ticket + b"\r\nContent-Length: 0\r\n"
                         b"Connection: close\r\n\r\n")
            assert b"200 OK" in spent and b'"token"' in spent, spent[-300:]
            assert b"Opening Hermes" in page.get(9120, "/webapp/launch")
            app = _ask(page, 9120, b"GET / HTTP/1.1\r\nHost: localhost:9120\r\n"
                       b"Sec-Fetch-Site: same-origin\r\nSec-Fetch-Dest: document\r\n"
                       b"Connection: close\r\n\r\n")
            assert b"200 OK" in app and b"<html" in app.lower(), app[:400]
        assert (homes.programs(kept) / "frontends" / commit / "webapp" / "index.html").is_file()


def test_the_extras_listing_says_so_when_it_cannot_work_out_the_extras(tmp_path, monkeypatch):
    from adapters.hermes_agent_adapter import extras

    lock = tmp_path / "uv.lock"
    lock.write_text("", encoding="utf-8")

    def boom(*a, **k):
        raise ValueError("bad lock")

    monkeypatch.setattr(extras, "load_lock", boom)
    out = extras.listing(tmp_path, lock)
    assert "bad lock" in out["problem"] and out["available"] == []


# Every Python extra its pinned uv.lock declares is described for Setup (what it adds, under one
# of its groups), and each account an extra serves names one it declares.
def test_every_extra_it_declares_says_what_it_adds():
    from adapters.hermes_agent_adapter import extras

    lock = registry.get("hermes-agent").source_dir / "uv.lock"
    if not lock.is_file():
        pytest.skip("Hermes Agent's source is not fetched here")
    declared = extras.declared(extras.load_lock(lock))
    assert declared and not [x for x in declared if x not in extras.ABOUT], declared
    assert all(g in extras.GROUPS for g, _ in extras.ABOUT.values())
    assert set(extras.FOR_ACCOUNT.values()) <= set(declared)
    m = registry.get("hermes-agent").manifest
    assert set(extras.FOR_ACCOUNT) <= set(m.accounts)



# Its terminal lights up when its agent runs something in it, not for the checks Hermes makes as it
# starts (both as a real run recorded them).
def test_its_terminal_is_seen_in_its_own_shell_only():
    from harness.entries import signals

    m = registry.get("hermes-agent").manifest
    for point in m.entry_points:
        rules = [r for r in m.signals.for_point(point.id) if r.step == "terminal"]
        lit = [any(signals.matches(r, {"kind": "tool", "tool": tool, "command": line})
                   for r in rules) for tool, line in (
            ("python3", "python3 -m pip --version"),
            ("git", "git -C /work/copy status --porcelain=2 --branch"),
            ("bash", "/work/confined-shell/bash -l -c for __hermes_p in /work/confined-shell"),
            ("bash", "/work/confined-shell/bash -c _HERMES_RUNTIME_PASSTHROUGH_HASKAP_GRANT_PRESENT="))]
        assert not rules or lit == [False, False, False, True], point.id
