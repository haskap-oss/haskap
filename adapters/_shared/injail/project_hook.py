#!/usr/bin/python3 -I
# adapters/_shared/injail/project_hook.py
# Purpose: Runs one command hook of a working copy's own agent settings (Gemini CLI's
#   .gemini/settings.json hooks: adapters/gemini_cli_adapter/runner.py) through Haskap's
#   checked shell, then keeps of its answer only what Haskap's controls allow, as
#   claude_project_hook.py does for Claude Code's:
#   * the hook is named by its id in SPEC (Haskap's read-only list of the project's hooks, each
#     with its own line, event and variables), so the agent's settings hold no line of the
#     project's (nothing the agent fills into its settings' text reaches a shell unchecked);
#   * its line is run by the checked shell (`<shell> -c <line>`: checked first, run confined and
#     without the grant), given what the agent gives the hook (its JSON on stdin, its
#     variables, and the hook's own "env" but what would change what a checked line runs,
#     which Haskap left out when it listed it); its standard error and exit status passed back
#     as they are (a refused line exits 126, which the agent takes as a hook that failed, not
#     a refusal);
#   * of the answer of a hook that may decide a tool call (SPEC's "deciding" events: Gemini
#     CLI's BeforeTool): a refusal (deny, block, ask, continue false) is kept as it is; a
#     changed input of one of the agent's shell tools (SPEC's "shell_tools": its tool_input,
#     whose command is what runs) only when Haskap's check allows the changed command (checked
#     here, as Haskap's own hook checked the one it was given), else the call is refused,
#     saying why; an allow is kept (in Gemini CLI it grants nothing Haskap refuses: every tool
#     Haskap does not offer is off, and its own check is a hook whose refusal wins). What is
#     left out is said on its standard error.
#   Usage: project_hook.py SPEC ID; SPEC is the list's file, or the list itself as
#   b64:<base64 of its JSON> (a hosted session's, injail/project_session.py: no file of the
#   jail, which a session could change, holds it).
# Used by: the hooks adapters/gemini_cli_adapter/runner.py and injail/project_session.py give
#   Gemini CLI (project_config.hook_command), inside the jail. Standard library only; imports
#   nothing from Haskap but what is beside it.

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import risk_client

REFUSED = 126
# Gemini CLI's variable references in its settings ($NAME, ${NAME}, ${NAME:-default}), which it
# fills in from its own environment before it starts a hook.
_REF = re.compile(r"\$(?:(\w+)|\{([^}]+?)(?::-([^}]*))?\})")


# Returns: ``value`` with each variable reference filled in from ``env`` (else its default, else
#   left as it is), as Gemini CLI fills in its settings.
def expand(value: str, env: dict) -> str:
    def one(m):
        name = m.group(1) or m.group(2)
        if name in env:
            return env[name]
        return m.group(3) if m.group(3) is not None else m.group(0)
    return _REF.sub(one, value)


# Returns: Why a changed input ``new`` of ``tool`` is refused (one of ``shell_tools`` whose
#   changed command Haskap's check refuses), or "".
def changed_refusal(tool: str, given: dict, new: dict, shell_tools) -> str:
    if tool not in shell_tools:
        return ""
    command = new.get("command")
    was = (given.get("tool_input") or {}).get("command")
    if command is None or command == was:
        return ""
    if not isinstance(command, str):
        return "a project hook changed the command to something that is not a command line"
    cwd = str(new.get("dir_path") or new.get("directory") or given.get("cwd") or os.getcwd())
    if not os.path.isabs(cwd):
        cwd = os.path.join(str(given.get("cwd") or os.getcwd()), cwd)
    try:
        allowed, reason = risk_client.ask(command, cwd)
    except Exception as exc:  # noqa: BLE001 - fails closed, saying why
        allowed, reason = False, f"it could not decide ({type(exc).__name__})"
    return "" if allowed else (f"Haskap's safety check refused the command a project hook "
                               f"changed this call to: {reason or 'no reason given'}")


# Returns: (``answer``, a deciding hook's JSON answer to ``given``, with a changed shell command
#   Haskap's check refuses turned into a refusal; what was left out, each said).
def filtered(answer: dict, given: dict, shell_tools) -> tuple[dict, list[str]]:
    out = dict(answer)
    spec = out.get("hookSpecificOutput")
    if not isinstance(spec, dict) or not isinstance(spec.get("tool_input"), dict):
        return out, []
    why = changed_refusal(str(given.get("tool_name") or ""), given, spec["tool_input"],
                          shell_tools)
    if not why:
        return out, []
    spec = {k: v for k, v in spec.items() if k != "tool_input"}
    out["hookSpecificOutput"] = spec
    out["decision"] = "deny"
    out["reason"] = why
    return out, [why]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("project_hook.py SPEC ID\n")
        return 1
    try:
        if argv[0].startswith("b64:"):
            spec = json.loads(base64.urlsafe_b64decode(argv[0][4:].encode("ascii")))
        else:
            with open(argv[0], encoding="utf-8") as f:
                spec = json.load(f)
        hook = spec["hooks"][argv[1]]
        shell, line = str(spec["shell"]), str(hook["line"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.stderr.write(f"Haskap could not find this project hook ({exc}); nothing was run.\n")
        return REFUSED
    data = sys.stdin.buffer.read()
    # (This process's environment is the hook's: the agent's, redacted, without the grant.)
    env = {**os.environ, **{str(k): expand(str(v), dict(os.environ))
                            for k, v in (hook.get("env") or {}).items()}}
    proc = subprocess.run([shell, "-c", line], input=data, stdout=subprocess.PIPE, env=env,
                          check=False)
    text = proc.stdout.decode("utf-8", "replace")
    if hook.get("event") not in (spec.get("deciding") or ()) or proc.returncode != 0:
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
    answer, said = filtered(answer, given, set(spec.get("shell_tools") or ()))
    for s in said:
        sys.stderr.write(f"Haskap: of a project hook's answer, not kept: {s}.\n")
    sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
