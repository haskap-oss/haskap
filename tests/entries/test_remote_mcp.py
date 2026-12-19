# tests/entries/test_remote_mcp.py
# Purpose: A skill pack's remote MCP servers on the person's own accounts (manifest
#   pack.remote_mcp, harness.entries.packs.remote_mcp_servers), the same for every host: given
#   only when the person connected the account; each host given the server's address with the
#   token read from its own environment (Claude Code's ${VAR}, Codex's bearer_token_env_var,
#   OpenCode's {env:VAR}), so no token is written into a file or a command line; the server's
#   host opened on the run's way out. And OpenCode given a pack's local MCP servers with only
#   their named tools allowed and their code tools checked by Haskap's plugin.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import accounts, manifest, packs, registry

HERE = Path(__file__).resolve().parents[2]
TOKEN = "secret-token-never-written"


def _runner(name: str):
    spec = importlib.util.spec_from_file_location(
        f"haskap_test_{name}_runner", HERE / "adapters" / f"{name}_adapter" / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Knowledge Work's public servers (literature and biomedical databases): given on every run.
def _public() -> set[str]:
    return {n for n, r in registry.get("knowledge-work").manifest.pack.remote_mcp.items()
            if r.token_optional}


# The person's connected accounts, as the store would give them (and no local server of the
# pack's: its PDF server is from its installation, another test's).
@pytest.fixture
def connected(monkeypatch):
    monkeypatch.setattr(packs, "mcp_servers", lambda pack: {})
    saved = {"SNOWFLAKE_MCP_URL": "https://acme.snowflakecomputing.com/api/v2/databases/d/"
                                  "schemas/s/mcp-servers/m",
             "SNOWFLAKE_PAT": TOKEN, "DEFINITE_API_KEY": TOKEN}
    monkeypatch.setattr(accounts, "env_for", lambda m: dict(saved))
    return saved


def _ctx(tmp_path, pack="knowledge-work"):
    return SimpleNamespace(pack=pack, scratch=tmp_path, workspace=tmp_path, search_token="",
                           ask_socket="", inputs={})


def test_only_connected_servers_are_given_with_their_hosts(connected):
    e = registry.get("knowledge-work")
    got = packs.remote_mcp_servers(e)
    assert set(got) == {"snowflake", "definite"} | _public()
    assert got["snowflake"]["host"] == "acme.snowflakecomputing.com"
    assert got["definite"]["url"] == "https://api.definite.app/v3/mcp/http"
    assert all(TOKEN not in json.dumps(r) for r in got.values())


def test_nothing_is_given_without_a_connected_account(monkeypatch):
    monkeypatch.setattr(accounts, "env_for", lambda m: {})
    assert set(packs.remote_mcp_servers(registry.get("knowledge-work"))) == _public()
    assert _public() >= {"pubmed", "biorxiv", "chembl"}


def test_a_saved_address_that_is_not_https_is_refused(monkeypatch):
    monkeypatch.setattr(accounts, "env_for", lambda m: {
        "SNOWFLAKE_MCP_URL": "http://acme.example/mcp", "SNOWFLAKE_PAT": TOKEN})
    with pytest.raises(ValueError, match="https://"):
        packs.remote_mcp_servers(registry.get("knowledge-work"))


def test_claude_code_reads_the_token_from_its_environment(tmp_path, connected):
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
    args, _code = _runner("claude_code")._mcp(_ctx(tmp_path), settings, "HOOK")
    text = (tmp_path / "pack-mcp.json").read_text(encoding="utf-8")
    assert TOKEN not in text and TOKEN not in " ".join(args)
    servers = json.loads(text)["mcpServers"]
    assert servers["snowflake"] == {"type": "http", "url": connected["SNOWFLAKE_MCP_URL"],
                                    "headers": {"Authorization": "Bearer ${SNOWFLAKE_PAT}"}}
    assert "mcp__snowflake" in args and "mcp__definite" in args


def test_codex_reads_the_token_by_its_variable(tmp_path, connected):
    over, _hooks, _code = _runner("codex")._mcp(_ctx(tmp_path), "HOOK")
    assert TOKEN not in " ".join(over)
    assert 'mcp_servers.snowflake.bearer_token_env_var="SNOWFLAKE_PAT"' in over
    assert 'mcp_servers.definite.url="https://api.definite.app/v3/mcp/http"' in over


def test_opencode_reads_the_token_from_its_environment(tmp_path, connected):
    got = _runner("opencode")._mcp(_ctx(tmp_path))
    assert TOKEN not in json.dumps(got)
    s = got["mcp"]["servers"]["snowflake"]
    assert s == {"type": "remote", "url": connected["SNOWFLAKE_MCP_URL"], "oauth": False,
                 "codemode": False, "headers": {"Authorization": "Bearer {env:SNOWFLAKE_PAT}"}}


def test_opencode_gets_a_packs_local_servers_with_only_their_tools(tmp_path, monkeypatch):
    oc = _runner("opencode")
    fake = {"blender": {"command": "/i/venv/bin/python", "args": ["-I", "serve.py"],
                        "env": {"X": "1"}, "tools": ["look", "execute_blender_code"],
                        "code_tools": {"execute_blender_code": "code"}}}
    monkeypatch.setattr(packs, "mcp_servers", lambda pack: fake)
    monkeypatch.setattr(packs, "remote_mcp_servers", lambda pack: {})
    got = oc._mcp(_ctx(tmp_path, pack="blender-mcp"))
    assert got["mcp"]["servers"]["blender"]["type"] == "local"
    rules = got["permissions"]
    assert rules[0] == {"action": "blender_*", "resource": "*", "effect": "deny"}
    assert {r["action"] for r in rules[1:]} == {"blender_look", "blender_execute_blender_code"}
    assert all(r["effect"] == "allow" for r in rules[1:])
    assert oc.code_tools(_ctx(tmp_path, pack="blender-mcp")) == {
        "blender_execute_blender_code": "code"}
    assert oc.mcp_tool_id("my.server", "a tool") == "my_server_a_tool"


def test_a_remote_server_names_a_field_of_its_declared_account():
    with pytest.raises(ValueError, match="url or its account's url_env"):
        manifest.PackRemoteMcp(account="snowflake", token_env="SNOWFLAKE_PAT")
    with pytest.raises(ValueError, match="https://"):
        manifest.PackRemoteMcp(account="x", url="http://a.example", token_env="T")


# DataForSEO's hosted server takes HTTP Basic credentials: Haskap makes the header value from
# the account's login and password for the run, and every host reads it from its environment.
def test_basic_credentials_are_made_for_the_run_and_read_from_the_environment(tmp_path,
                                                                             monkeypatch):
    import base64

    saved = {"DATAFORSEO_LOGIN": "me@example.com", "DATAFORSEO_PASSWORD": TOKEN}
    monkeypatch.setattr(accounts, "_read", lambda: {"dataforseo": dict(saved)})
    e = registry.get("claude-seo")
    env = accounts.env_for(e.manifest)
    want = "Basic " + base64.b64encode(f"me@example.com:{TOKEN}".encode()).decode()
    assert env[manifest.basic_auth_env("DATAFORSEO_PASSWORD")] == want
    assert env["DATAFORSEO_USERNAME"] == "me@example.com"
    (r,) = packs.remote_mcp_servers(e).values()
    assert r["url"] == "https://mcp.dataforseo.com/mcp" and r["scheme"] == ""
    ctx = _ctx(tmp_path, pack="claude-seo")
    monkeypatch.setattr(packs, "mcp_servers", lambda pack: {})
    over, _h, _c = _runner("codex")._mcp(ctx, "HOOK")
    assert 'mcp_servers.dataforseo.env_http_headers={"Authorization"="DATAFORSEO_PASSWORD_BASIC_AUTH"}' in over
    assert TOKEN not in " ".join(over)
    got = _runner("opencode")._mcp(ctx)["mcp"]["servers"]["dataforseo"]
    assert got["headers"] == {"Authorization": "{env:DATAFORSEO_PASSWORD_BASIC_AUTH}"}
