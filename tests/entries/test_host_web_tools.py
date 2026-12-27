# tests/entries/test_host_web_tools.py
# Purpose: The host agents' web search and pages through Haskap (adapters/_shared/web_tool.py,
#   harness.entries.run): a run of Claude Code, Codex or OpenCode holds a grant for Haskap's
#   search and fetch and is given them as its web tools; with no search connection it still
#   gets pages alone; a run whose settings turn search off (harness host run --no-search)
#   holds no grant and is given neither. The jailed runs are in
#   tests/entries/test_host_subagents.py (Claude Code's tools) and
#   tests/entries/test_opencode_adapter.py (OpenCode's).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from harness.entries import install, registry
from harness.entries import run as entry_run
from harness.runtime import proxy

HOST = "codex"
OTHER_HOST = "claude-code"


class _Stop(Exception):
    pass


# Runs ``entry`` (its entry point ``point``) up to its runner's prepare, the search grant minted by ``mint``.
# Returns: (each grant asked for, the context its runner was given).
def _prepared(tmp_path, monkeypatch, entry: str, mint, *, off: bool = False,
              point: str = "change"):
    asked, seen = [], {}
    monkeypatch.setattr(entry_run, "_search_grant", lambda m, ps, eid, prov, call, **kw: (
        asked.append(kw) or mint(kw)))
    monkeypatch.setattr(install, "installed", lambda e: tmp_path)
    # Installed as stubbed above: its pinned source is not fetched again here (a checkout
    # that never fetched it, offline).
    monkeypatch.setattr(entry_run, "_restore_missing_source", lambda e: None)

    def prepare(ctx):
        seen["ctx"] = ctx
        raise _Stop

    task = tmp_path / "task.md"
    task.write_text("Look something up.\n", encoding="utf-8")
    state = proxy.ProxyState({}, generations={})
    state.search_off = off
    with pytest.raises(_Stop):
        entry_run.run_entry(
            entry, point, proxy_state=state, proxy_port=1, provider="openai",
            workspace=tmp_path, outputs_dir=tmp_path / "o", scratch=tmp_path / "s",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4", checker=None,
            broker_path="", runner=SimpleNamespace(prepare=prepare))
    return asked, seen["ctx"]


@pytest.mark.parametrize("entry", ["claude-code", "codex", "opencode"])
def test_a_host_agents_run_holds_a_grant_for_haskaps_search_and_pages(tmp_path, monkeypatch,
                                                                       entry):
    from adapters._shared import web_tool

    assert registry.get(entry).manifest.network.search == "haskap"
    asked, ctx = _prepared(tmp_path, monkeypatch, entry, lambda kw: ("hx-s", "grant-s", ""))
    assert asked == [{"fetch_only": False}] and ctx.search_token == "hx-s"
    (srv,) = web_tool.servers(ctx).values()
    assert srv["tools"] == ["fetch", "search"]


def test_with_no_search_connection_a_host_agent_still_reads_pages(tmp_path, monkeypatch):
    from adapters._shared import web_tool

    def mint(kw):
        return ("hx-p", "grant-p", "") if kw["fetch_only"] else ("", "", "no search connection")

    asked, ctx = _prepared(tmp_path, monkeypatch, HOST, mint)
    assert asked == [{"fetch_only": False}, {"fetch_only": True}]
    assert ctx.search_token == "hx-p" and ctx.search_refusal == "no search connection"
    (srv,) = web_tool.servers(ctx).values()
    assert srv["tools"] == ["fetch"]


def test_a_run_with_search_off_gets_no_grant_and_no_web_tools(tmp_path, monkeypatch):
    from adapters._shared import web_tool

    asked, ctx = _prepared(tmp_path, monkeypatch, OTHER_HOST,
                           lambda kw: ("hx-s", "grant-s", ""), off=True)
    assert asked == [] and ctx.search_token == ""
    assert ctx.search_refusal == "web search is off for this run"
    assert web_tool.servers(ctx) == {}


def test_each_host_names_haskaps_web_tools_as_its_own_tools(tmp_path):
    from adapters.claude_code_adapter import runner as claude
    from adapters.codex_adapter import runner as codex
    from adapters.opencode_adapter import runner as opencode
    from harness.entries import broker

    def ctx(host):
        return SimpleNamespace(pack="", search_token="hx-t", search_refusal="", scratch=tmp_path,
                               workspace=tmp_path, proxy_port=broker.PROXY_PORT,
                               entry=registry.get(host), model="openai/gpt-5.4")

    settings = {"hooks": {"PreToolUse": []}}
    args, _code = claude._mcp(ctx("claude-code"), settings, "HOOK")
    assert args[2:] == ["mcp__haskap-web__fetch", "mcp__haskap-web__search"]
    over, _hooks, _code = codex._mcp(ctx("codex"), "HOOK")
    assert 'mcp_servers.haskap-web.enabled_tools=["fetch", "search"]' in over
    web = opencode._web(ctx("opencode"))["mcp"]["servers"]["haskap-web"]
    assert web["type"] == "local" and web["codemode"] is False
    token = web["environment"]["HASKAP_SEARCH_TOKEN"]
    if sys.platform == "win32":
        # (On Windows a variable of its environment it fills in, which holds the token:
        # gemini_cli_adapter.runner.mcp_values.)
        from adapters.gemini_cli_adapter import runner as gemini

        assert token.startswith("{env:HASKAP_MCP_") and token.endswith("}"), token
        token = gemini.mcp_values(ctx("opencode"))[token[5:-1]]
    else:
        # (Elsewhere one too, so its settings, which a command can read, hold no token.)
        assert token == "{env:HASKAP_OWN_SEARCH}"
        token = opencode.search_env(ctx("opencode"))[token[5:-1]]
    assert token == "hx-t"
