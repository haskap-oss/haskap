# adapters/_shared/injail/pretooluse_hook.py
# Purpose: The PreToolUse hook a host agent runs inside its jail (Codex CLI and Claude Code
#   take the same hook payload: ``tool_name``, ``tool_input.command``, ``cwd``; the OpenHands
#   SDK's has ``working_dir``): before a shell command (a "Bash" tool, or the tools
#   HASKAP_SHELL_TOOLS names) runs, asks Haskap's safety check (risk_client, in this hook's
#   own folder).
#   Also, before a tool of a skill pack's MCP server that runs code (HASKAP_CODE_TOOLS: {tool
#   name: the argument holding its code}, set by the host's runner), asks the same check
#   about that code, shown to it as the Python it is (`python3 -c '<code>'`); a tool whose
#   code is in another language maps to {"arg", "language"} instead, and GDScript is shown as
#   the script Godot runs (`godot --headless --script /dev/stdin <<'GDSCRIPT' ...`). Code
#   that is not text (a list of editor commands) is shown as its JSON. A tool offered for some
#   of its ops alone (a spec with "ops": a read-only status alone, say) is refused
#   for any other op (the call's "op" argument) before anything is asked; with no "arg" it
#   runs no code, and an allowed op runs.
#   An allowed command's answer may carry a steering note from the person or Haskap
#   (harness.entries.steering, on a connection whose requests do not pass Haskap's proxy): with
#   HASKAP_HOOK_NOTES=1 (set by a host whose hooks read it: Claude Code's PreToolUse
#   ``additionalContext``) the hook prints it as that JSON on stdout and exits 0, so the model
#   sees the note with the command's result; without, it is never asked for.
#   Exit 0 lets it run; exit 2, with the reason on stderr, blocks it, and the agent shows the
#   reason to the model (with HASKAP_HOOK_DENY_JSON=1, set by GitHub Copilot CLI's runner, a
#   refusal is Claude Code's JSON "deny" answer with its reason on stdout and exit 0, the only
#   answer whose reason that host shows; what cannot be decided still exits 2). Anything that cannot be decided (unreadable input, no answer) blocks:
#   the pinned Codex was seen to let a call run on any exit code other than 2, so this never
#   exits otherwise for a shell command.
#   Hermes Agent's shell hooks take the same payload and contract (its pre_tool_call: exit 2
#   blocks; set fail_closed so a hook that cannot run blocks too); its process_manage tool,
#   which types text into a process its terminal started, is checked through
#   HASKAP_INPUT_TOOLS (the text shown to the check as the command line it may be).
# Used by: adapters/codex_adapter/runner.py (hooks.PreToolUse),
#   adapters/claude_code_adapter/runner.py (--settings hooks.PreToolUse),
#   adapters/openhands_adapter/runner.py and adapters/hermes_agent_adapter/runner.py (its
#   hooks.pre_tool_call). Standard library only, run with the system python and -I.
#   Its native form, haskap-helper (harness/platform/shared/sandbox-helpers/src/pretooluse.rs), does exactly what this does and is started in
#   its place where it is built (injail/helper_bin.py): this script is the reference, and a
#   change here is a change there too (tests/entries/test_native_helpers.py compares them;
#   the binary runs this script instead while they differ).

import json
import os
import shlex
import sys

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client


# Returns: The code a code tool's call runs (``spec``: the argument holding it, or {"arg",
#   "language"}, with "file" the argument naming a file whose code it runs instead), as the
#   command line the check is shown.
def _shown(spec, tool_input: dict) -> str:
    arg, language = (spec, "python") if isinstance(spec, str) else (spec["arg"], spec["language"])
    if language == "javascript":
        file = tool_input.get(spec.get("file") or "")
        if isinstance(file, str) and file:
            return "node -- " + shlex.quote(file)
    code = tool_input.get(arg)
    text = code if isinstance(code, str) else json.dumps(code, ensure_ascii=False)
    if language == "gdscript":
        return f"godot --headless --script /dev/stdin <<'GDSCRIPT'\n{text}\nGDSCRIPT"
    program = "node -e " if language == "javascript" else "python3 -c "
    return program + shlex.quote(text if code is not None else "")


# Returns: Where the jail has Haskap's sign-in socket: /run/haskap-signin.sock, or (a Mac or
#   Windows jail, which has no /run) where HASKAP_SIGNIN_SOCKET says (harness.entries.signin_hold.SOCKET_ENV,
#   given on by injail/signin_hold.py).
def _signin_socket() -> str:
    return os.environ.get("HASKAP_SIGNIN_SOCKET") or "/run/haskap-signin.sock"


# Tells Haskap, where this Claude Code holds the plan's sign-in (an orchestrator's jail:
# harness.entries.signin_hold), that it has been answered: it is asking for a tool. Best effort:
# without it the hold is let go as it was (its transcript, its end, its longest).
def _answered() -> None:
    try:
        with unix_client.connect(_signin_socket(), 2) as s:
            s.sendall(b'{"op": "answered"}\n')
            s.recv(1)       # closed once it is done
    except (OSError, AttributeError):
        pass


def main() -> int:
    sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1
                    else os.path.dirname(os.path.abspath(__file__)))
    if os.path.exists(_signin_socket()):
        _answered()
    try:
        from risk_client import ask, ask_with_note

        event = json.loads(sys.stdin.read() or "{}")
        tool = str(event.get("tool_name") or "")
        code_tools = json.loads(os.environ.get("HASKAP_CODE_TOOLS") or "{}")
        # The host's shell tools by name: Claude Code's and Codex's "Bash", else as the
        # runner names them (HASKAP_SHELL_TOOLS: OpenHands' "terminal").
        shell_tools = json.loads(os.environ.get("HASKAP_SHELL_TOOLS") or '["Bash"]')
        # Tools that type into a process a shell tool started (HASKAP_INPUT_TOOLS: {tool name:
        # the argument holding the text}, Hermes Agent's process_manage "data"): the text is
        # checked as the command line it may be; a call that types nothing is not a command.
        input_tools = json.loads(os.environ.get("HASKAP_INPUT_TOOLS") or "{}")
        if tool in code_tools:
            spec, tool_input = code_tools[tool], event.get("tool_input") or {}
            if isinstance(spec, dict) and "ops" in spec:
                op = tool_input.get("op")
                if op not in spec["ops"]:
                    return _refuse(f"Haskap offers {tool} only for {', '.join(spec['ops'])}, "
                                   f"not {op!r}; not run.")
                if "arg" not in spec:
                    return 0
            command = _shown(spec, tool_input)
        elif tool in input_tools:
            command = (event.get("tool_input") or {}).get(input_tools[tool])
            if command is None or command == "":
                return 0
        elif tool not in shell_tools:
            return 0
        else:
            command = (event.get("tool_input") or {}).get("command")
        if isinstance(command, list):
            command = " ".join(str(c) for c in command)
        where = str(event.get("cwd") or event.get("working_dir") or "")
        note = ""
        if os.environ.get("HASKAP_HOOK_NOTES") == "1":
            allowed, reason, note = ask_with_note(str(command or ""), where)
        else:
            allowed, reason = ask(str(command or ""), where)
    except Exception as exc:
        print(f"Haskap's safety check could not decide ({type(exc).__name__}); not run.",
              file=sys.stderr)
        return 2
    if allowed:
        if note:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                     "additionalContext": note}}))
        return 0
    return _refuse(f"Haskap's safety check did not allow this command: {reason}")


# Refuses the call with ``why``, as the host shows a hook's reason. Returns: the exit code.
def _refuse(why: str) -> int:
    if os.environ.get("HASKAP_HOOK_DENY_JSON") == "1":
        # GitHub Copilot CLI gives the model a hook's reason only from Claude Code's JSON
        # answer on stdout with exit 0 (with exit 2 it says only the exit code); its pinned
        # release refuses the command on that answer (tests/entries/test_copilot_cli_adapter).
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                                 "permissionDecision": "deny",
                                                 "permissionDecisionReason": why}}))
        return 0
    print(why, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
