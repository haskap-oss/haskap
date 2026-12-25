# adapters/_shared/ask_tool.py
# Purpose: Haskap's tool for asking the person a question while an entry runs, offered to a
#   host agent as an MCP server (haskap_ask_mcp.py, run inside the host's jail), the same for
#   every run that can ask (RunContext.asks: harness.entries.ask_person). Its tool
#   `ask_person` waits for the person's answer with the whole run held; so the host's own
#   limit on one MCP tool call is set past the longest a question waits (``tool_timeout_s``).
#   Its tool `cannot_do_this` tells Haskap that the agent cannot or will not do the work, and why.
#   A host agent that leads a team in its run (RunContext.team: harness.host.lead) is offered the
#   tools for it as a second server of the same script, over the same socket; so is a saved agent
#   that was given custom entries as its tools (RunContext.entry_tools: harness.host.given_tools).
# Used by: the runners of the agents that take MCP servers (claude_code, codex, opencode,
#   gemini_cli, qwen_code, kimi_cli, copilot_cli, goose, roo_cli, jcode, openhands and
#   hermes_agent: their MCP servers, beside Haskap's web tools and a pack's).

from __future__ import annotations

from pathlib import Path

from harness.entries.contract import RunContext

NAME = "haskap-ask"
TOOL = "ask_person"
CANNOT = "cannot_do_this"
TEAM = "haskap-team"
TEAM_TOOLS = ("team", "start_work", "wait_for_work", "bring_in", "stop_work")
TOOLS = "haskap-tools"
SCRIPT = Path(__file__).resolve().parent / "injail" / "haskap_ask_mcp.py"
TOOLS_SCRIPT = SCRIPT.with_name("haskap_tools_mcp.py")
# How much longer than the longest a question waits the host lets one call of it take.
MARGIN_S = 120


# Returns: The longest one call of the tool may take, in seconds: the longest a question waits
#   (harness.entries.ask_person.question_max_s) and a margin.
def tool_timeout_s() -> int:
    from harness.entries import ask_person

    return ask_person.question_max_s() + MARGIN_S


# Returns: {NAME: {"command", "args", "env", "tools", "code_tools", "tool_timeout_s"}} (as
#   harness.entries.packs.mcp_servers gives a pack's servers) for a run that can ask the person
#   (RunContext.asks), with TEAM's for one whose agent leads a team and TOOLS' for one whose agent
#   has tools of its own; {} for any other run.
def servers(ctx: RunContext) -> dict[str, dict]:
    if not getattr(ctx, "asks", False):
        return {}
    from adapters._shared.injail import helper_bin
    from harness.entries import ask_person

    def server(tools: list[str], *args: str, script: Path = SCRIPT) -> dict:
        command, *rest = helper_bin.argv(script, *args)
        return {"command": command, "args": rest,
                "env": {ask_person.SOCKET_ENV: ask_person.SOCKET_INSIDE},
                "tools": tools, "code_tools": {}, "tool_timeout_s": tool_timeout_s()}

    return {NAME: server([TOOL, CANNOT]),
            **({TEAM: server(list(TEAM_TOOLS), "--team")} if getattr(ctx, "team", False) else {}),
            **({TOOLS: server(list(ctx.entry_tools), script=TOOLS_SCRIPT)}
               if getattr(ctx, "entry_tools", ()) else {})}
