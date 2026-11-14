# adapters/codex_adapter/shim/codex_risk_hook.py
# Purpose: Codex's PreToolUse hook inside its jail: before a shell command ("Bash") runs, asks
#   Haskap's safety check (risk_client, whose folder is the first argument). Exit 0 lets it
#   run; exit 2, with the reason on stderr, blocks it, and Codex shows the reason to the
#   model. Anything that cannot be decided (unreadable input, no answer) blocks: the pinned
#   Codex was seen to let a call run on any exit code other than 2, so this never exits
#   otherwise for a shell command.
# Used by: adapters/codex_adapter/runner.py (the hooks.PreToolUse setting). Standard library
#   only, run with the system python and -I.

import json
import sys


def main() -> int:
    sys.path.insert(0, sys.argv[1] if len(sys.argv) > 1 else "")
    try:
        from risk_client import ask

        event = json.loads(sys.stdin.read() or "{}")
        tool = str(event.get("tool_name") or "")
        if tool != "Bash":
            return 0
        command = (event.get("tool_input") or {}).get("command")
        if isinstance(command, list):
            command = " ".join(str(c) for c in command)
        allowed, reason = ask(str(command or ""), str(event.get("cwd") or ""))
    except Exception as exc:  # noqa: BLE001 - every failure blocks
        print(f"Haskap's safety check could not decide ({type(exc).__name__}); not run.",
              file=sys.stderr)
        return 2
    if allowed:
        return 0
    print(f"Haskap's safety check did not allow this command: {reason}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
