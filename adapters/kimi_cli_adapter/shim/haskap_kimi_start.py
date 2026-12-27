# adapters/kimi_cli_adapter/shim/haskap_kimi_start.py
# Purpose: Starts one of Kimi CLI's own runs in its jail (its print mode or its terminal; the
#   pinned kimi_cli run by its own command line on the arguments it is given), with two things
#   its options cannot give:
#   * its MCP servers' variables: a value "${NAME}" is this process's own variable, so the run's
#     search grant is in no file a command could read (Kimi CLI fills nothing in itself);
#   * its terminal's first message (HASKAP_KIMI_FIRST names the file it is in): its command
#     line's --prompt answers once and closes the terminal, so the message is put to it as if
#     typed first.
#   It runs inside Haskap's grant guard (adapters/_shared/injail/grant_run.py, which starts this
#   script), so the grants stay in this process.
# Used by: adapters/kimi_cli_adapter/runner.py (python grant_run.py haskap_kimi_start.py ARGS).

from __future__ import annotations

import os
import re
import runpy
import sys
from pathlib import Path

FIRST_ENV = "HASKAP_KIMI_FIRST"
_REF = re.compile(r"\$\{(HASKAP_\w+)\}")


# Returns: ``servers`` ({name: entry}) with each "${HASKAP_...}" value of an environment filled in.
def filled(servers: dict, env) -> dict:
    out = {}
    for name, entry in servers.items():
        if isinstance(entry, dict) and isinstance(entry.get("env"), dict):
            entry = {**entry, "env": {
                k: env.get(m.group(1), v) if (m := _REF.fullmatch(str(v))) else v
                for k, v in entry["env"].items()}}
        out[name] = entry
    return out


# Gives every session it creates its MCP servers' variables (the header).
def with_values() -> None:
    from kimi_cli.app import KimiCLI

    create = KimiCLI.create

    async def created(session, **kw):
        kw["mcp_configs"] = [
            {**c, "mcpServers": filled(c["mcpServers"], os.environ)}
            if isinstance(c, dict) and isinstance(c.get("mcpServers"), dict) else c
            for c in kw.get("mcp_configs") or []]
        return await create(session, **kw)

    KimiCLI.create = staticmethod(created)


# Puts ``words`` to its terminal as the first message typed in it.
def with_first(words: str) -> None:
    from kimi_cli.ui.shell import PromptMode, Shell, _PromptEvent
    from kimi_cli.ui.shell.prompt import UserInput
    from kosong.message import TextPart

    route = Shell._route_prompt_events
    left = [words]

    async def routed(self, prompt_session, idle_events, resume_prompt):
        if left:
            text = left.pop()
            resume_prompt.clear()
            await idle_events.put(_PromptEvent(kind="input", user_input=UserInput(
                mode=PromptMode.AGENT, command=text, resolved_command=text,
                content=[TextPart(text=text)])))
        return await route(self, prompt_session, idle_events, resume_prompt)

    Shell._route_prompt_events = routed


def main() -> None:
    first = os.environ.pop(FIRST_ENV, "")
    with_values()
    if first:
        words = Path(first).read_text(encoding="utf-8").strip()
        if words:
            with_first(words)
    sys.argv = ["kimi", *sys.argv[1:]]
    runpy.run_module("kimi_cli", run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    main()
