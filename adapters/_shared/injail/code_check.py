#!/usr/bin/python3 -I
# adapters/_shared/injail/code_check.py
# Purpose: Shows code that is about to be loaded into an agent's own process to Haskap's safety
#   check (the run's risk service, HASKAP_RISK_SOCKET, through risk_client.py), for a caller
#   that cannot ask the socket itself synchronously (Haskap's preload in OpenCode's Bun
#   process, adapters/opencode_adapter/preload/haskap_preload.js, which runs this by
#   Bun.spawnSync as it loads a module). Reads one JSON object on its standard input,
#   {"commands": [<each part of the code as the check is shown it>], "cwd"}, asks about each
#   in order and writes one JSON line, {"allowed", "reason"}: the first refusal, else allowed.
#   Fails closed: input it cannot read, or no answer, is a refusal.
# Used by: adapters/opencode_adapter/preload/haskap_preload.js, inside the jail. Standard
#   library only; imports nothing from Haskap but risk_client beside it.

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import risk_client

# How long one part's check may take (its answer can wait for the person's approval), seconds.
TIMEOUT_S = 600.0


def main() -> int:
    try:
        asked = json.loads(sys.stdin.read() or "{}")
        commands = [str(c) for c in asked["commands"]]
        cwd = str(asked.get("cwd") or os.getcwd())
    except (ValueError, KeyError, TypeError) as exc:
        answer = {"allowed": False, "reason": f"Haskap could not read what to check ({exc})"}
    else:
        answer = {"allowed": True, "reason": ""}
        for command in commands:
            allowed, reason = risk_client.ask(command, cwd, timeout=TIMEOUT_S)
            if not allowed:
                answer = {"allowed": False, "reason": reason or "no reason given"}
                break
    sys.stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
