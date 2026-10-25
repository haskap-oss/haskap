# harness/providers/usage_command.py
# Purpose: The ``harness usage`` command: each subscription's plan tier and quota, read as metadata only.
# Used by: harness.cli (``register`` adds the subcommand).
# ``harness usage refresh|show|endpoints [--route ROUTE]`` (``--json`` for refresh and
# show). ``refresh`` reads each subscription connection that ``quota.refusal`` allows
# through its provider's non-inference metadata path (``harness.providers.quota``;
# each reader's ``ENDPOINTS`` lists the calls) and prints a summary: tier, each
# window's share used and left, reset time, balances, read time. No model request is
# sent. Refused connections (not connected, turned off, disconnected, restricted,
# sign-in ended) are skipped with the reason and nothing is sent for them; refreshes
# closer together than ``quota.MIN_INTERVAL_S`` answer from the snapshot. ``show``
# and ``endpoints`` send nothing.

from __future__ import annotations

import argparse
import json
import time


# Adds ``usage refresh|show|endpoints`` to the CLI's subparsers.
def register(subparsers) -> None:
    p = subparsers.add_parser("usage", help="subscription plan tier and quota (metadata only, "
                                            "never a model request)")
    sub = p.add_subparsers(dest="usage_command", required=True)
    for name, func, text in (("refresh", cmd_refresh, ("read each subscription's tier and "
                                                       "quota now (metadata only) and show it")),
                             ("show", cmd_show, "show the last reading; nothing is sent"),
                             ("endpoints", cmd_endpoints, "list what refresh calls; nothing is sent")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--route", default="", choices=("", "chatgpt", "claude-code", "kimi-code",
                                                       "glm-coding"),
                       help="one subscription connection (default: all)")
        if name != "endpoints":
            s.add_argument("--json", action="store_true", help="the sanitized summary as JSON")
        s.set_defaults(func=func)


# ``[route]``, or every route in ``quota.ROUTES`` when ``route`` is "".
def _routes(route: str) -> list[str]:
    from harness.providers import quota

    return [route] if route else list(quota.ROUTES)


# A percentage for printing ("not reported" for None).
def _pct(v) -> str:
    return "not reported" if v is None else f"{float(v):g}%"


# What may be printed of a snapshot view: named fields only. Window and setting
# fields are an allow-list; balances drop ``account``, ``email`` and ``id_token``.
# Returns: A dict with route, skipped, error, tier, read time, staleness, via,
#   windows, balances, settings, and ``deduplicated`` when given.
def summary(route: str, v: dict, *, skipped: str = "", error: str = "",
            deduplicated: bool | None = None) -> dict:
    t = v.get("tier") or {}
    out = {"route": route, "skipped": skipped, "error": error,
           "tier": t.get("name") or None, "tier_source": "provider" if t.get("name") else None,
           "read_at": v.get("read_at"), "stale": v.get("stale"),
           "stale_reasons": v.get("stale_reasons") or [],
           "via": v.get("via") or "",
           "windows": [{k: w.get(k) for k in ("id", "name", "used_percent", "remaining_percent",
                                              "used", "limit", "unit", "resets_at", "status", "over_limit")
                        if k in w} for w in v.get("windows") or []],
           "balances": [{k: b.get(k) for k in b if k not in ("account", "email", "id_token")}
                        for b in v.get("balances") or []],
           "settings": [{k: s.get(k) for k in ("id", "name", "state", "verified")}
                        for s in v.get("settings") or []]}
    if deduplicated is not None:
        out["deduplicated"] = deduplicated
    return out


# Refreshes each route's snapshot (``quota.refresh``) where ``quota.refusal`` allows.
# Returns: One ``summary`` per route; a refused route has ``skipped`` set and a
#   failed read (QuotaError) has ``error`` set, both with the last stored reading.
# Side effects: Metadata requests to the providers through the quota readers.
def refresh_all(route: str = "") -> list[dict]:
    from harness.providers import quota

    out = []
    for rid in _routes(route):
        why = quota.refusal(rid)
        if why is not None:
            out.append(summary(rid, quota.view(rid), skipped=why[1]))
            continue
        try:
            v = quota.refresh(rid)
            out.append(summary(rid, v, deduplicated=bool(v.get("deduplicated"))))
        except quota.QuotaError as exc:
            out.append(summary(rid, quota.view(rid), error=str(exc)))
    return out


# Prints the summaries as text to stdout.
def _print(rows: list[dict]) -> None:
    for r in rows:
        head = r["route"] + ": "
        if r["skipped"]:
            print(head + "skipped, nothing sent (" + r["skipped"] + ")")
            continue
        if r["error"]:
            print(head + "refresh failed: " + r["error"]
                  + ("; showing the earlier reading" if r["read_at"] else ""))
        else:
            print(head + ("answered from the reading of the last "
                          + "few seconds (nothing sent)" if r.get("deduplicated") else "read"))
        if r["read_at"]:
            print(f"  read at {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['read_at']))}"
                  + (" (stale: " + ", ".join(r["stale_reasons"]) + ")" if r["stale"] else ""))
        print("  tier: " + (r["tier"] or "not reported"))
        for w in r["windows"]:
            left = w.get("remaining_percent")
            print(f"  {w.get('name')}: used {_pct(w.get('used_percent'))}, left {_pct(left)}"
                  + (f", resets {w['resets_at']}" if w.get("resets_at") else ""))
        for b in r["balances"]:
            print("  " + str(b.get("name")) + ": " + json.dumps(
                {k: v for k, v in b.items() if k not in ("name", "id")}, default=str))
        for s in r["settings"]:
            print(f"  {s['name']}: " + (str(s["state"]) if s.get("verified") else "not verified"))
        if r["via"]:
            print("  via " + r["via"])


# ``usage refresh``: refreshes and prints.
# Returns: 1 when any read failed, else 0.
def cmd_refresh(args: argparse.Namespace) -> int:
    rows = refresh_all(args.route)
    if args.json:
        print(json.dumps(rows, indent=1, default=str))
    else:
        _print(rows)
    return 0 if not any(r["error"] for r in rows) else 1


# ``usage show``: prints the last readings; nothing is sent. Returns 0.
def cmd_show(args: argparse.Namespace) -> int:
    from harness.providers import quota

    rows = [summary(rid, quota.view(rid)) for rid in _routes(args.route)]
    if args.json:
        print(json.dumps(rows, indent=1, default=str))
    else:
        _print(rows)
    return 0


# ``usage endpoints``: prints each reader's ``ENDPOINTS``; nothing is sent. Returns 0.
# Errors: QuotaError through ``quota._reader`` for a route without a reader.
def cmd_endpoints(args: argparse.Namespace) -> int:
    from harness.providers import quota

    for rid in _routes(args.route):
        m = quota._reader(rid)
        print(rid + ":")
        for line in m.ENDPOINTS:
            print("  " + line)
    return 0
