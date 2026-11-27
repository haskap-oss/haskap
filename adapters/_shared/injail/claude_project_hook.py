#!/usr/bin/python3 -I
# adapters/_shared/injail/claude_project_hook.py
# Purpose: Runs one command hook of a project's own Claude Code settings that may decide a tool
#   call (its PreToolUse and PermissionRequest hooks: adapters/_shared/claude_project.py) through
#   Haskap's checked shell, then keeps of its answer only what Haskap's controls allow:
#   * its command line is run by the checked shell (`<shell> -c <line>`: checked first, run
#     confined and without the grant), given exactly what Claude Code gives the hook (its JSON
#     on stdin, its variables); its standard error and exit status passed back as they are (a
#     refused line exits 126, which Claude Code takes as a hook that failed, not a refusal);
#   * of its JSON answer: a refusal (deny, ask, defer, a block) is kept; an "allow" (or the
#     older "approve") only for a tool Haskap already lets the session use (``allowed``: its
#     --allowedTools, "mcp__<server>" naming each of a server's tools), since Claude Code would
#     run on an allowed call a tool Haskap refuses by not allowing it; a changed input
#     (updatedInput) of its shell tool only when Haskap's check allows the changed command (it
#     is checked here, as Haskap's own hook checked the command it was given), else the call is
#     refused, saying why; a PermissionRequest's updatedPermissions (rules or a mode for the
#     rest of the session) never. What is left out is said on its standard error.
#   Usage: claude_project_hook.py SHELL ALLOWED -- LINE (ALLOWED: comma-separated tool names).
# Used by: the hooks adapters/_shared/claude_project.py gives a Claude Code session (the
#   claude-code entry's, a hosted one's), inside the jail. Standard library only; imports
#   nothing from Haskap but what is beside it.

from __future__ import annotations

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import risk_client

# Claude Code's shell tool, whose changed command must pass Haskap's check.
SHELL_TOOLS = ("Bash",)


# Returns: Whether ``tool`` is among ``allowed`` (a tool by name, or every tool of an MCP server
#   by "mcp__<server>").
def allows(allowed: set[str], tool: str) -> bool:
    if tool in allowed:
        return True
    parts = tool.split("__")
    return len(parts) >= 3 and parts[0] == "mcp" and f"mcp__{parts[1]}" in allowed


# Returns: (``answer``, a hook's JSON answer to ``given`` (what Claude Code gave it), with only
#   what Haskap's controls allow kept; what was left out, each said).
def filtered(answer: dict, given: dict, allowed: set[str], cwd: str) -> tuple[dict, list[str]]:
    said: list[str] = []
    tool = str(given.get("tool_name") or "")
    out = dict(answer)
    if out.get("decision") == "approve" and not allows(allowed, tool):
        out.pop("decision")
        said.append(f"its approval of {tool}, which Haskap does not let this session use")
    spec = out.get("hookSpecificOutput")
    if not isinstance(spec, dict):
        return out, said
    spec = dict(spec)
    event = spec.get("hookEventName") or given.get("hook_event_name")
    if event == "PermissionRequest" and isinstance(spec.get("decision"), dict):
        decision = dict(spec["decision"])
        if "updatedPermissions" in decision:
            decision.pop("updatedPermissions")
            said.append("its updatedPermissions (the session's rules and mode are Haskap's)")
        if decision.get("behavior") == "allow" and not allows(allowed, tool):
            said.append(f"its approval of {tool}, which Haskap does not let this session use")
            decision = {}
        new = decision.get("updatedInput")
        if isinstance(new, dict):
            why = _changed_refusal(tool, given, new, cwd)
            if why:
                said.append(why)
                decision = {"behavior": "deny", "message": why}
        if decision:
            spec["decision"] = decision
        else:
            spec.pop("decision")
    if spec.get("permissionDecision") == "allow" and not allows(allowed, tool):
        spec.pop("permissionDecision")
        spec.pop("permissionDecisionReason", None)
        said.append(f"its approval of {tool}, which Haskap does not let this session use")
    new = spec.get("updatedInput")
    if isinstance(new, dict):
        why = _changed_refusal(tool, given, new, cwd)
        if why:
            said.append(why)
            spec.pop("updatedInput")
            spec["permissionDecision"] = "deny"
            spec["permissionDecisionReason"] = why
    out["hookSpecificOutput"] = spec
    return out, said


# Returns: Why a changed input ``new`` of ``tool`` is refused (its shell tool's changed command
#   refused by Haskap's check), or "".
def _changed_refusal(tool: str, given: dict, new: dict, cwd: str) -> str:
    if tool not in SHELL_TOOLS:
        return ""
    command = new.get("command")
    was = (given.get("tool_input") or {}).get("command")
    if command is None or command == was:
        return ""
    if not isinstance(command, str):
        return "a project hook changed the command to something that is not a command line"
    try:
        allowed, reason = risk_client.ask(command, cwd)
    except Exception as exc:  # noqa: BLE001 - fails closed, saying why
        allowed, reason = False, f"it could not decide ({type(exc).__name__})"
    return "" if allowed else (f"Haskap's safety check refused the command a project hook "
                               f"changed this call to: {reason or 'no reason given'}")


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[2] != "--":
        sys.stderr.write("claude_project_hook.py SHELL ALLOWED -- LINE\n")
        return 1
    shell, allowed = argv[0], {t.strip() for t in argv[1].split(",") if t.strip()}
    data = sys.stdin.buffer.read()
    proc = subprocess.run([shell, "-c", argv[3]], input=data, stdout=subprocess.PIPE,
                          check=False)
    text = proc.stdout.decode("utf-8", "replace")
    try:
        given = json.loads(data or b"{}")
        answer = json.loads(text) if text.strip() else None
    except ValueError:
        answer = None
    if proc.returncode != 0 or not isinstance(answer, dict) or not isinstance(given, dict):
        sys.stdout.write(text)
        return proc.returncode
    answer, said = filtered(answer, given, allowed, str(given.get("cwd") or os.getcwd()))
    for s in said:
        sys.stderr.write(f"Haskap: of a project hook's answer, not kept: {s}.\n")
    sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
