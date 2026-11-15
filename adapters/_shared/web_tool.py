# adapters/_shared/web_tool.py
# Purpose: Haskap's web tools offered to a host agent as an MCP server (haskap_web_mcp.py,
#   run inside the host's jail): Haskap's fetch, and Haskap's search when the run may search,
#   on the run's search grant (harness.entries.search_service), for a skill pack whose
#   manifest needs them (network.fetch or network.search "haskap"). The host agent's own web
#   tools stay off; this is its only way to the web, through the run's single way out, on
#   the run's fetch and search limits, each page and search recorded.
# Used by: adapters/claude_code_adapter/runner.py and adapters/codex_adapter/runner.py (their
#   pack MCP servers).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env, search_env
from harness.entries.contract import RunContext

NAME = "haskap-web"
SCRIPT = Path(__file__).resolve().parent / "injail" / "haskap_web_mcp.py"


# Returns: {NAME: {"command", "args", "env", "tools", "code_tools"}} (as
#   harness.entries.packs.mcp_servers gives a pack's servers) for a run of a skill pack that
#   needs Haskap's web tools and holds the run's grant for them; {} for any other run.
def servers(ctx: RunContext) -> dict[str, dict]:
    if not getattr(ctx, "pack", "") or not getattr(ctx, "search_token", ""):
        return {}
    from harness.entries import registry, search_service

    pack = registry.get(ctx.pack)
    net = pack.manifest.network if pack is not None else None
    if net is None or (net.search != "haskap" and net.fetch != "haskap"):
        return {}
    searches = net.search == "haskap"
    env = {search_env.FETCH_URL_ENV: model_env.base_url(ctx) + search_service.FETCH_PATH,
           search_env.TOKEN_ENV: ctx.search_token,
           **({search_env.URL_ENV: search_env.url(ctx)} if searches else {})}
    return {NAME: {"command": "/usr/bin/python3", "args": ["-I", str(SCRIPT)], "env": env,
                   "tools": ["fetch", *(["search"] if searches else [])], "code_tools": {}}}
