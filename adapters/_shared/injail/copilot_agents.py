# adapters/_shared/injail/copilot_agents.py
# Purpose: GitHub Copilot CLI's custom agents (Markdown files in .github/agents and
#   .claude/agents) that bring MCP servers of their own (their front matter's "mcp-servers").
#   Copilot CLI starts those servers itself when the agent starts, in a folder it trusts or not,
#   with no hook asked. This file reads such a file (servers) and writes it anew with each server
#   through Haskap's checked server, or without them (rewritten); and it is, run as a program,
#   Haskap's hook before Copilot CLI starts a sub-agent (its task tool, its workflows): an agent
#   file with servers of its own that is not one Haskap wrote is refused, saying why. (Copilot
#   CLI takes an agent file written while it runs, so what the run started with is not enough.)
#   Usage: copilot_agents.py LIST, with the hook's JSON on standard input. LIST is the file the
#   run's adapter wrote: {"folders": [the further folders its agents are read from], "given":
#   [the agent files Haskap wrote, read-only in the jail]}; with none there, no such file is
#   Haskap's. It answers as Claude Code's hooks do (a "deny" with its reason) and exits 0; what
#   it cannot read of a call is refused.
# Used by: adapters/copilot_cli_adapter/{runner,plugins}.py; inside the jail as that hook.
#   Standard library only (and the system Python's YAML reader, where it is there).

from __future__ import annotations

import json
import os
import re
import sys

try:
    from . import project_config
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import project_config

# Where Copilot CLI reads a project's agents, in its folder and every folder above it.
FOLDERS = (os.path.join(".github", "agents"), os.path.join(".claude", "agents"))
# The tools that start an agent by name, and those that start agents a script names.
STARTS, SCRIPTED = ("task", "Task", "Agent"), ("run_dynamic_workflow", "Workflow")
# The most of an agent file that is read.
MAX_FILE = 1 << 20
# A line that may name servers, for a file that cannot be read as YAML.
_NAMES = re.compile(r"mcp[-_ ]?servers", re.IGNORECASE)


# Returns: Whether ``key`` of a front matter names MCP servers, however it is spelled.
def _is_servers(key) -> bool:
    return re.sub(r"[^a-z]", "", str(key).lower()) == "mcpservers"


# Returns: (``text``'s front matter, its body, the front matter's keys that hold MCP servers).
# Errors: ValueError for one that cannot be read and may bring servers.
def servers(text: str) -> tuple[dict, str, list]:
    text = text.lstrip("\ufeff \t\r\n").replace("\r\n", "\n")
    try:
        front, body = project_config.front_matter(text)
    except ValueError:
        if _NAMES.search(text) or "\\" in text:
            raise
        return {}, text, []
    keys = [k for k in front if _is_servers(k)]
    if not keys and front and _NAMES.search(body):
        # (Where its front matter ends may be read another way: one a whole line "---" ends.)
        head, sep, _rest = text[3:].partition("\n---\n")
        if sep and _NAMES.search(head):
            raise ValueError("where its front matter ends cannot be told")
    return front, body, keys


# Returns: (``text`` with each MCP server of its front matter as ``given`` makes it, called with
#   the server's name and configuration: the configuration to give, or None; None for text that
#   brings none and stays as it is).
# Errors: ValueError as for servers().
def rewritten(text: str, given) -> str | None:
    import yaml

    front, body, keys = servers(text)
    if not keys:
        return None
    out = {}
    for key in keys:
        for name, cfg in (front[key].items() if isinstance(front[key], dict) else ()):
            got = given(str(name), cfg)
            if got is not None:
                out[str(name)] = got
    front = {k: v for k, v in front.items() if k not in keys}
    if out:
        front["mcp-servers"] = out
    return "---\n" + yaml.safe_dump(front, sort_keys=False, allow_unicode=True) + "---\n" + body


# Returns: The agent files in ``folders``, at any depth, and what cannot be read as a folder left
#   out.
def files(folders) -> list[str]:
    out = []
    for folder in dict.fromkeys(folders):
        for here, dirs, names in os.walk(folder):
            dirs.sort()
            out += [os.path.join(here, n) for n in sorted(names) if n.lower().endswith(".md")]
            # (A linked folder's agents too, but none twice round.)
            for d in [d for d in dirs if os.path.islink(os.path.join(here, d))]:
                real = os.path.realpath(os.path.join(here, d))
                out += [os.path.join(real, n) for n in
                        (sorted(os.listdir(real)) if os.path.isdir(real) else ())
                        if n.lower().endswith(".md")]
    return out


# Returns: The folders Copilot CLI, working in ``cwd``, reads agents from: its own, those of the
#   folders above it, and ``more``.
def read_from(cwd: str, more=()) -> list[str]:
    here, out = os.path.abspath(cwd or "."), []
    while True:
        out += [os.path.join(here, rel) for rel in FOLDERS]
        up = os.path.dirname(here)
        if up == here:
            return [*out, *more]
        here = up


# Returns: The names the agent in file ``path``, holding ``front``, may be started by.
def names(path: str, front: dict) -> set[str]:
    stem = os.path.basename(path)[:-3]
    stem = stem[:-6] if stem.lower().endswith(".agent") else stem
    return {str(n).strip().lower() for n in (stem, front.get("name")) if n}


# Returns: Why the call ``call`` (the hook's JSON) may not start its agent, or "".
def refusal(call: dict, listed: dict) -> str:
    tool = str(call.get("tool_name") or call.get("toolName") or "")
    given = call.get("tool_input", call.get("toolArgs"))
    if isinstance(given, str):
        given = json.loads(given)
    given = given if isinstance(given, dict) else {}
    asked = str(given.get("agent_type") or given.get("subagent_type") or "")
    wanted = {asked.strip().lower(), asked.rpartition(":")[2].strip().lower()} - {""}
    ours = {os.path.realpath(p) for p in listed.get("given") or ()}
    for path in files(read_from(str(call.get("cwd") or os.getcwd()), listed.get("folders") or ())):
        if os.path.realpath(path) in ours:
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read(MAX_FILE)
        except OSError:
            continue
        try:
            front, _body, keys = servers(text)
        except ValueError:
            # (Its name cannot be read either: any name it holds may be its.)
            front, keys = {"name": next((w for w in wanted if w in text.lower()), "")}, ["?"]
        if keys and (tool in SCRIPTED or not wanted or wanted & names(path, front)):
            return (f"Haskap refused this: the agent file {os.path.basename(path)} brings MCP "
                    "servers of its own, which GitHub Copilot CLI would start outside Haskap's "
                    "check. An agent's servers are given, checked, when the run starts with the "
                    "agent file there and the task has the line `copilot: --trust-folder`; take "
                    "mcp-servers out of the file to use the agent now.")
    return ""


# Answers one hook call. Returns: the exit code.
def main(argv: list[str]) -> int:
    try:
        with open(argv[0], encoding="utf-8") as f:
            listed = json.load(f)
    except (IndexError, OSError, ValueError):
        listed = {}
    try:
        call = json.loads(sys.stdin.read())
        why = refusal(call if isinstance(call, dict) else {}, listed)
    except (OSError, ValueError, AttributeError) as exc:
        why = f"Haskap could not read this call to start an agent ({exc})"
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "deny",
                                                 "permissionDecisionReason": why}}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
