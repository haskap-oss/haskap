# harness/providers/check_command.py
# Purpose: The ``harness models status`` command: each connection's state and each model as Available or Unavailable.
# Used by: harness.cli (``register`` adds the subcommand).
# ``harness models status [--route ROUTE] [--json]`` prints each connection's state
# and, for a connected one, each model as Available or Unavailable with one short
# reason (``harness.providers.availability`` through ``connections._models``). It
# reads local records only: no request is sent, no quota is used, and it never
# claims a model was tested.

from __future__ import annotations

import argparse
import json


# Adds the ``models status`` subcommand to the CLI's subparsers.
def register(subparsers) -> None:
    p = subparsers.add_parser("models", help="which models are Available on each connection")
    sub = p.add_subparsers(dest="models_command", required=True)
    s = sub.add_parser("status", help="each model on each connection: Available or Unavailable")
    s.add_argument("--route", default="", help="one connection: anthropic, openai, chatgpt, kimi, "
                                               "kimi-code, claude-code, glm, glm-coding")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)
    # `harness models list`: what each connection's own client lists (a model-list request only).
    from harness.providers import models_command

    models_command.register(sub)


# Builds each connection's state from local records, optionally for one route.
# Returns: {route id: {connected, state, reason, models}}; empty when ``route``
#   names no connection.
def status(route: str = "") -> dict:
    from harness.providers import accounts, connections

    rts = accounts.routes()
    out = {}
    for rid, r in rts.items():
        if route and rid != route:
            continue
        out[rid] = {"connected": r.connected, "state": r.state, "reason": r.reason,
                    "models": connections._models(r, rts)}
    return out


# Prints ``status`` as text, or as JSON with ``--json``.
# Returns: 0 always.
# Side effects: Writes to stdout.
def cmd_status(args: argparse.Namespace) -> int:
    out = status(args.route)
    if args.json:
        print(json.dumps(out, indent=1, default=str))
        return 0
    for rid, v in out.items():
        print(f"{rid}: {'connected' if v['connected'] else 'not connected'}"
              + (f" ({v['reason']})" if v["reason"] else ""))
        for m in v["models"]:
            print(f"  {m['id']}: {m['state']}" + (f": {m['reason']}" if m["reason"] else ""))
    return 0

