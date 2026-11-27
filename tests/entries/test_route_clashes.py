# tests/entries/test_route_clashes.py
# Purpose: Checks that a skill pack's tool routes (pack.tool_routes) always reach their provider
#   on their own grant, never the host's: a route's variable that its host's runner sets to
#   something else is refused (harness.entries.run.with_routes), the Codex host keeps its own
#   grant under a name of its own (adapters/codex_adapter/runner.KEY_ENV), so academic-research-
#   skills' OPENAI_API_KEY on a Codex host is its own grant, and no listed pack's route clashes
#   with any of its hosts' runners.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from harness.entries import broker, install, manifest, packs, registry
from harness.entries import run as entry_run
from harness.entries.contract import LaunchPlan
from tests.entries.test_skill_packs import _ctx

HOST, TOOL = "hx-" + "h" * 32, "hx-" + "t" * 32
OPENAI = manifest.ToolRoute(provider="openai", base_url_env="OPENAI_BASE_URL",
                            key_env="OPENAI_API_KEY")


def _plan(env: dict) -> LaunchPlan:
    return LaunchPlan(argv=("/bin/true",), env=env, chdir=Path("/"), ro=(), rw=())


def test_a_route_hidden_by_its_hosts_own_variable_is_refused():
    with pytest.raises(entry_run.EntryRefused, match="its host sets OPENAI_API_KEY itself"):
        entry_run.with_routes("X", _plan({"OPENAI_API_KEY": HOST}), (OPENAI,),
                              {"openai": TOOL})
    # The same grant (a run on that provider's key: the host's is the route's) is no clash.
    same = entry_run.with_routes("X", _plan({"OPENAI_API_KEY": TOOL}), (OPENAI,),
                                 {"openai": TOOL})
    assert same.env["OPENAI_API_KEY"] == TOOL
    given = entry_run.with_routes("X", _plan({"PATH": "/usr/bin"}), (OPENAI,), {"openai": TOOL})
    assert given.env["OPENAI_API_KEY"] == TOOL and given.env["PATH"] == "/usr/bin"
    assert given.env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"


def _codex_plan(tmp_path, monkeypatch, pack_id: str, connection: str, model: str):
    from adapters.codex_adapter import runner
    from harness.runtime import toolchains

    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    ctx = dataclasses.replace(_ctx(tmp_path, "codex", connection, model, pack_id),
                              proxy_token=HOST)
    return ctx, runner.RUNNER.prepare(ctx)


# On a ChatGPT plan the Codex host's own grant is the plan's (relayed), and ARS's OpenAI calls
# are re-hosted on a grant of their own (ToolRoute.plan): each must reach its own.
def test_on_a_codex_host_academic_research_skills_gets_its_own_openai_grant(tmp_path,
                                                                            monkeypatch):
    from adapters.codex_adapter import runner

    ars = registry.get("academic-research-skills").manifest
    routes = ars.pack.tool_routes
    assert any(r.key_env == "OPENAI_API_KEY" for r in routes)
    _, plan = _codex_plan(tmp_path, monkeypatch, "academic-research-skills", "chatgpt_sub",
                          "chatgpt/gpt-5.5")
    assert "OPENAI_API_KEY" not in plan.env and plan.env[runner.KEY_ENV] == HOST
    assert f'model_providers.haskap.env_key="{runner.KEY_ENV}"' in plan.argv
    assert registry.get("codex").manifest.models.env.key == runner.KEY_ENV
    given = entry_run.with_routes("Academic Research Skills", plan, routes,
                                  {"openai": TOOL, "gemini": "hx-" + "g" * 32})
    assert given.env["OPENAI_API_KEY"] == TOOL and given.env[runner.KEY_ENV] == HOST
    assert given.env["GOOGLE_AI_API_KEY"] == "hx-" + "g" * 32


def _host_plan(tmp_path, monkeypatch, host: str, pack_id: str):
    # A pack's own MCP servers (claude-seo's banana) play no part in its routes' variables.
    from harness.entries import packs

    monkeypatch.setattr(packs, "mcp_servers", lambda pack: {})
    if host == "codex":
        return _codex_plan(tmp_path, monkeypatch, pack_id, "api_key", "openai/gpt-5.5")[1]
    if host == "claude-code":
        from adapters.claude_code_adapter import runner
        from harness.subscription import claude_code as cc

        binary = tmp_path / "claude"
        binary.touch()
        monkeypatch.setattr(cc, "installed", lambda: {"binary": binary, "home": tmp_path})
        monkeypatch.setattr(cc, "binary_refusal", lambda found: "")
        ctx = dataclasses.replace(_ctx(tmp_path, host, "api_key", "anthropic/claude-haiku-5-5",
                                       pack_id), proxy_token=HOST)
        return runner.RUNNER.prepare(ctx)
    from adapters.opencode_adapter import runner

    program = tmp_path / "opencode"
    program.touch()
    monkeypatch.setattr(install, "program", lambda _e, _d: program)
    ctx = dataclasses.replace(_ctx(tmp_path, host, "api_key", "openai/gpt-5.5", pack_id),
                              proxy_token=HOST)
    return runner.RUNNER.prepare(ctx)


# Every listed pack with tool routes, on each of its hosts on an API key of that host's own
# provider (the run's grant is then the route's grant on that provider, as harness.entries.run
# mints them), every other route on a grant of its own: no route of its is hidden by a variable
# its host's runner sets (the run would be refused).
@pytest.mark.parametrize("pack_id,host", [
    (e.id, h) for e in registry.entries().values()
    if e.manifest.kind == "skill-pack" and e.manifest.pack.tool_routes
    for h in e.manifest.pack.hosts])
def test_no_packs_route_is_hidden_by_its_hosts_runner(tmp_path, monkeypatch, pack_id, host):
    e = registry.get(pack_id)
    if packs.skills(e) == () and not e.manifest.pack.skills:
        pytest.skip("a pack with no skills here")
    plan = _host_plan(tmp_path, monkeypatch, host, pack_id)
    own = {"codex": "openai", "claude-code": "anthropic", "opencode": "openai"}[host]
    tokens = {r.provider: (HOST if r.provider == own else f"hx-{r.provider[:1] * 32}")
              for r in e.manifest.pack.tool_routes}
    entry_run.with_routes(e.manifest.name, plan, e.manifest.pack.tool_routes, tokens)
