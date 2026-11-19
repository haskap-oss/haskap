# harness/providers/models_command.py
# Purpose: `harness models list`: the models each connection's own client lists for this account
#   (harness.providers.client_models), read through the official client; never a model request.
# Used by: harness.providers.check_command (register, under `harness models`).

from __future__ import annotations

import datetime as dt
import json


# Adds `list` to `harness models` (harness.providers.check_command makes the group).
def register(sub) -> None:
    s = sub.add_parser("list", help="list the models a connection's client offers this account")
    s.add_argument("--route", default="claude-code",
                   help="the connection (claude-code, chatgpt, kimi-code, anthropic, openai, "
                        "openrouter, ...)")
    s.add_argument("--refresh", action="store_true", help="ask the client again now")
    s.add_argument("--json", action="store_true", help="the listing as JSON")
    s.set_defaults(func=cmd_list)


def cmd_list(args) -> int:
    from harness.providers import client_models

    got = client_models.listing(args.route, refresh=args.refresh)
    if args.json:
        print(json.dumps(got, indent=1))
        return 0
    when = (dt.datetime.fromtimestamp(got["at"], dt.UTC).astimezone().strftime("%Y-%m-%d %H:%M")
            if got.get("at") else "never")
    print(f"{got['route_name']} (from {got['client']}, as of {when})"
          + ("" if got["fresh"] else f": not read now ({got['error'] or 'stale'})"))
    for m in got["models"]:
        tick = "*" if m.get("default") else " "
        eff = f"  effort: {', '.join(m['efforts'])}" if m.get("efforts") else ""
        # The window and output limit Haskap uses for it, and where each came from.
        lim = "; ".join(f"{m[k]:,} {what}" + (f" ({m[src]})" if m.get(src) else "")
                        for k, what, src in (("context", "context", "context_words"),
                                             ("max_output", "output", "output_words"))
                        if m.get(k))
        print(f" {tick} {m['name']:<28} {m['model']:<34} {m.get('description') or ''}{eff}"
              + (f"  [{lim}]" if lim else ""))
    return 0 if got["models"] else 1
