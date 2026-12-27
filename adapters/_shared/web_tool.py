# adapters/_shared/web_tool.py
# Purpose: Haskap's web tools offered to a host agent as an MCP server (haskap_web_mcp.py,
#   run inside the host's jail): Haskap's fetch, and Haskap's search when the run may search,
#   on the run's search grant (harness.entries.search_service), for a host agent whose
#   manifest needs them (network.fetch or network.search "haskap": Claude Code, Codex and
#   OpenCode) and for a skill pack's run on it. The host agent's own web tools stay off; this
#   is its only way to the web, through the run's single way out, each page and search
#   recorded (neither has a limit unless the run is started with one). A run whose settings
#   turn Haskap's search off holds no grant for it, and is offered neither tool.
# Used by: adapters/claude_code_adapter/runner.py, adapters/codex_adapter/runner.py,
#   adapters/opencode_adapter/runner.py and adapters/hermes_agent_adapter/runner.py (their MCP
#   servers; Hermes Agent is an own-client entry whose manifest needs Haskap's search).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env, search_env
from adapters._shared.injail import helper_bin
from harness.entries.contract import RunContext

NAME = "haskap-web"
# How long a host waits for one answer of it, in seconds: past what its script waits itself.
TOOL_TIMEOUT_S = 180
SCRIPT = Path(__file__).resolve().parent / "injail" / "haskap_web_mcp.py"


# Returns: {NAME: {"command", "args", "env", "tools", "code_tools", "tool_timeout_s"}} (as
#   harness.entries.packs.mcp_servers gives a pack's servers) for a run that holds the run's
#   grant for Haskap's web tools (its entry's manifest, or its skill pack's, needs them):
#   "fetch", and "search" too when the grant may search (a run with no search connection is
#   given pages alone: ctx.search_refusal says why); {} for any other run. ``offered``: given
#   whatever its own manifest needs (an orchestrator's agent, whose orchestrator's manifest is
#   what needs them: pi, which has no web tools as an entry of its own).
def servers(ctx: RunContext, offered: bool = False) -> dict[str, dict]:
    if not getattr(ctx, "search_token", ""):
        return {}
    from harness.entries import registry, search_service

    nets = [ctx.entry.manifest.network]
    if getattr(ctx, "pack", ""):
        pack = registry.get(ctx.pack)
        if pack is not None:
            nets.append(pack.manifest.network)
    if not offered and not any(n is not None and "haskap" in (n.search, n.fetch) for n in nets):
        return {}
    searches = ((offered or any(n is not None and n.search == "haskap" for n in nets))
                and not getattr(ctx, "search_refusal", ""))
    env = {search_env.FETCH_URL_ENV: model_env.base_url(ctx) + search_service.FETCH_PATH,
           search_env.TOKEN_ENV: ctx.search_token,
           **({search_env.URL_ENV: search_env.url(ctx)} if searches else {})}
    command, *args = helper_bin.argv(SCRIPT)
    return {NAME: {"command": command, "args": args, "env": env,
                   "tools": ["fetch", *(["search"] if searches else [])], "code_tools": {},
                   "tool_timeout_s": TOOL_TIMEOUT_S}}
