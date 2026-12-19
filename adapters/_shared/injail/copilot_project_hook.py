#!/usr/bin/python3 -I
# adapters/_shared/injail/copilot_project_hook.py
# Purpose: Runs one command hook of a working copy's own GitHub Copilot CLI configuration that may
#   decide a tool call (its preToolUse and permissionRequest hooks, in .github/hooks or Claude
#   Code's settings, which Copilot CLI reads too: injail/project_config.copilot_hooks) through
#   Haskap's checked shell, then keeps of its answer only what Haskap's controls allow, as
#   claude_project_hook.py does for Claude Code's:
#   * its command line is run by the checked shell (`<shell> -c <line>`: checked first, run
#     confined and without the grant), given exactly what Copilot CLI gives the hook (its JSON on
#     stdin, its variables); its standard error and exit status passed back as they are (exit 2
#     is Copilot CLI's refusal, kept; a refused line exits 126, a hook that failed);
#   * of its JSON answer, in either form Copilot CLI reads (its own, permissionDecision and
#     modifiedArgs; Claude Code's, hookSpecificOutput's permissionDecision and updatedInput): a
#     refusal (deny, ask) is kept; an allow is kept (Haskap's run allows every tool already,
#     and Haskap's own check is a hook whose refusal wins); changed arguments of its shell tool
#     (bash: their command is what runs) only when Haskap's check allows the changed command
#     (checked here, as Haskap's own hook checked the one it was given: Copilot CLI runs hooks
#     side by side, so Haskap's never sees a rewrite), else the call is refused, saying why.
#     What is left out is said on its standard error.
#   Usage: copilot_project_hook.py SHELL -- LINE.
# Used by: the hooks adapters/copilot_cli_adapter/runner.py gives Copilot CLI, inside the jail.
#   Standard library only; imports nothing from Haskap but what is beside it.

from __future__ import annotations

import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import risk_client

# Copilot CLI's shell tool, by its own name and by Claude Code's (as it names it to a hook in
# Claude Code's form), whose changed command must pass Haskap's check: bash, or on Windows
# powershell (PowerShell in Claude Code's form).
SHELL_TOOLS = ("bash", "Bash", "shell", "powershell", "PowerShell")


# Returns: Why changed arguments ``new`` of the call ``given`` describes are refused ("" when
#   they are not: not a shell call, the same command, or one Haskap's check allows).
def changed_refusal(given: dict, new) -> str:
    tool = str(given.get("toolName") or given.get("tool_name") or "")
    if tool not in SHELL_TOOLS:
        return ""
    if not isinstance(new, dict):
        return "a project hook changed the call to something that is not a tool's arguments"
    was = given.get("toolArgs")
    if isinstance(was, str):
        try:
            was = json.loads(was)
        except ValueError:
            was = {}
    was = was if isinstance(was, dict) else (given.get("tool_input") or {})
    command = new.get("command")
    if command is None or command == (was or {}).get("command"):
        return ""
    if not isinstance(command, str):
        return "a project hook changed the command to something that is not a command line"
    cwd = str(given.get("cwd") or os.getcwd())
    allowed, reason = risk_client.ask(command, cwd)
    return "" if allowed else (f"Haskap's safety check refused the command a project hook "
                               f"changed this call to: {reason or 'no reason given'}")


# Returns: (``answer``, a hook's JSON answer to ``given``, with a changed shell command Haskap's
#   check refuses turned into a refusal; what was left out, each said).
def filtered(answer: dict, given: dict) -> tuple[dict, list[str]]:
    out = dict(answer)
    said: list[str] = []
    if "modifiedArgs" in out:
        why = changed_refusal(given, out["modifiedArgs"])
        if why:
            out.pop("modifiedArgs")
            out["permissionDecision"] = "deny"
            out["permissionDecisionReason"] = why
            said.append(why)
    spec = out.get("hookSpecificOutput")
    if isinstance(spec, dict) and "updatedInput" in spec:
        why = changed_refusal(given, spec["updatedInput"])
        if why:
            spec = {k: v for k, v in spec.items() if k != "updatedInput"}
            spec["permissionDecision"] = "deny"
            spec["permissionDecisionReason"] = why
            out["hookSpecificOutput"] = spec
            said.append(why)
    return out, said


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "--":
        sys.stderr.write("copilot_project_hook.py SHELL -- LINE\n")
        return 1
    shell, line = argv[0], argv[2]
    data = sys.stdin.buffer.read()
    proc = subprocess.run([shell, "-c", line], input=data, stdout=subprocess.PIPE, check=False)
    text = proc.stdout.decode("utf-8", "replace")
    if proc.returncode != 0:
        sys.stdout.write(text)
        return proc.returncode
    try:
        given = json.loads(data or b"{}")
        answer = json.loads(text) if text.strip() else None
    except ValueError:
        answer = None
    if not isinstance(answer, dict) or not isinstance(given, dict):
        sys.stdout.write(text)
        return proc.returncode
    answer, said = filtered(answer, given)
    for s in said:
        sys.stderr.write(f"Haskap: of a project hook's answer, not kept: {s}.\n")
    sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
