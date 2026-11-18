# harness/ui/troubleshooting.py
# Purpose: A connection's name as a person reads it, and the troubleshooting summary and
#   downloadable report of a conversation, from its stored record.
# Used by: harness.ui.server (a conversation's Troubleshooting and report),
#   harness.providers.{availability,chain}, harness.ui.run_troubleshooting, and the old
#   system's harness.subscription.continuation, harness.record.resume_needs and
#   harness.workflow.{designer,drafting}.
#
# A conversation's summary is read from what it recorded: the Task Planner's model and route as
# fixed when it opened, how its last turn ended, what it spent against the allowance it recorded,
# how its pictures were read and which runs it led to. Nothing is taken from today's profiles,
# connections or configuration to describe what ran; secrets are removed afterwards by the
# caller over the whole result (UIState applies harness.record.redaction.Redactor to the
# report). A run's report (the old run page's) is harness.ui.run_troubleshooting.

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any

REPORT_VERSION = 2

# A connection (an adapter id) as a person names it. Static words, not state.
CONNECTION = {
    "anthropic": "Anthropic API", "claude-code": "Claude subscription",
    "openai": "OpenAI API", "chatgpt": "ChatGPT plan",
    "glm": "GLM API", "glm-coding": "GLM Coding Plan",
    "kimi": "Kimi Platform API", "kimi-code": "Kimi Code",
    "local": "Local model",
}
# Kimi Code reached through the Kimi sign-in (Kimi's own CLI, ``kimi_via``
# ``signin``), not a membership key: a plan call names it by its runtime, and a
# run that used it says so in ``billing_routes`` (``SIGNED_IN``).
KIMI_SIGNIN = "Kimi Code (Kimi sign-in)"
# The routes of the run being described that it reached through a sign-in, set
# while one run's report or page is built (``signed_in_routes``).
SIGNED_IN: ContextVar[frozenset[str]] = ContextVar("haskap_signed_in_routes", default=frozenset())
# The plan runtime a plan call names, as the connection that served it.
PLAN_RUNTIME_ROUTE = {"claude-code": "claude-code", "openai": "chatgpt", "chatgpt": "chatgpt",
                      "glm-coding": "glm-coding", "kimi-code": "kimi-code",
                      "kimi-code-signin": "kimi-code"}

# Why a connection could not take the work (a failure kind, as classified).
KIND_WORDS = {
    "allowance_exhausted": "the usage allowance was reached",
    "usage_limit": "the usage limit was reached",
    "rate_limited": "requests stayed rate-limited",
    "rate_limit": "requests stayed rate-limited",
    "rate_limit_unknown": "a rate limit of an unknown kind persisted",
    "auth_expired": "the credentials were refused",
    "model_unsupported": "the connection does not offer this model",
    "permission_refused": "the connection refused permission",
    "provider_outage": "the provider's service failed",
    "connection_ambiguous": "the connection was interrupted",
    "role_failed": "the agent's own work failed",
    "request_bound": "the agent used all the requests it was allowed",
    "allowance_insufficient": "the API spending limit left could not take the call",
    "allowance_used": "the API spending limit was used up",
    "plan_limit": "a usage limit was reached",
    "not_admitted": "the API spending limit did not admit the calls",
    "route_unavailable": "the connection could not be used",
    "constraint": "a check ruled the entry out",
    "credentials_refused": "no connection in the agent's chain could be used",
}
# Returns v as text (JSON when not a string, "" for None), cut to cap characters.
def _s(v: Any, cap: int = 600) -> str:
    return "" if v is None else (v if isinstance(v, str) else json.dumps(v, default=str))[:cap]


# Returns v as a float, 0.0 when it is not a number.
def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# Returns v as an int, 0 when it is not one.
def _i(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


# Returns v when it is a list, else [].
def _list(v: Any) -> list:
    return v if isinstance(v, list) else []


# Returns v when it is a dict, else {}.
def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


# Returns a connection's name from its adapter id; an unknown id is shown as recorded.
# Kimi Code, in a run that reached it through the Kimi sign-in (the SIGNED_IN context
# variable, or the "kimi-code-signin" id), is named KIMI_SIGNIN.
def connection_of(route: str) -> str:
    if route == "kimi-code-signin" or (route == "kimi-code" and route in SIGNED_IN.get()):
        return KIMI_SIGNIN
    return CONNECTION.get(route, route)


# Returns the connection a plan call's runtime name stands for, by name.
def plan_connection(runtime: str) -> str:
    if runtime == "kimi-code-signin":
        return KIMI_SIGNIN
    return connection_of(PLAN_RUNTIME_ROUTE.get(runtime, runtime))


# Returns the routes a run reached through a sign-in rather than a key, from its own
# records only: billing_routes with kimi_via "signin", or a plan_call whose provider is
# "kimi-code-signin" (both give "kimi-code").
def signed_in_routes(records: Iterable[dict]) -> frozenset[str]:
    out: set[str] = set()
    for e in records:
        ev = e.get("event")
        if (ev == "billing_routes" and e.get("kimi_via") == "signin") or (
                ev == "plan_call" and e.get("provider") == "kimi-code-signin"):
            out.add("kimi-code")
    return frozenset(out)


# Returns an API connection by name from the provider, or else the model id's prefix;
# an unknown one is "<name> API", none at all "".
def api_connection(provider: str, model: str = "") -> str:
    name = provider or model.split("/", 1)[0]
    return connection_of(name) if name in CONNECTION else (f"{name} API" if name else "")


# Returns the model family of a model id (harness.review.families.model_family), or ""
# when it cannot be read.
def family_of(model: str) -> str:
    try:
        from harness.review.families import model_family

        return model_family(model or "")
    except Exception:  # noqa: BLE001 - a label
        return ""


# Returns an epoch time as ISO 8601 UTC to the second, or "" when it is not one.
def iso_of(epoch: Any) -> str:
    try:
        from datetime import UTC, datetime

        return datetime.fromtimestamp(float(epoch), UTC).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


# Returns the file's SHA-256 hex digest, or "" when it cannot be read or is larger than
# cap bytes.
def sha256_of(path: Path, cap: int = 1 << 30) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            read = 0
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                read += len(chunk)
                if read > cap:
                    return ""
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


# ------------------------------------------------------------------ the files

# Returns a snake_case word with underscores as spaces.
def _spaced(value: Any) -> str:
    return re.sub(r"_", " ", _s(value))


# Returns a regex match's text with underscores as spaces.
def _unscore(match: re.Match) -> str:
    return _spaced(match.group(0))


# Returns an id nobody named, as words ("builder-a" as "Builder A").
def _pretty(ident: str) -> str:
    words = [w for w in re.split(r"[-_.\s]+", _s(ident)) if w]
    if not words:
        return _s(ident)
    return " ".join([words[0][:1].upper() + words[0][1:]] + [w.upper() if len(w) == 1 else w for w in words[1:]])


# What the page and the report say is removed, once, so the claim is one
# sentence in one place and matches what ``harness.record.redaction`` does.
REDACTION_CLAIM = (
    "Provider keys, sign-in tokens and links, emailed codes, session ids and authorization headers are removed "
    "from this report: by their recognisable shapes, by the name of the field that holds them, and, for any key "
    "this computer holds, wherever its exact value appears. A secret that has none of these, such as a password "
    "written in prose or inside your project's own files, cannot be found by shape: read the report before you "
    "share it.")


# Lists the pictures attached to a conversation (never the picture itself), each shown to the
# Task Planner as an image; [] when the attachments cannot be listed.
def _attachment_reads(tickets_root: Path, session: Any) -> list[dict]:
    from harness.decide import image_inspection

    out = []
    try:
        pairs = image_inspection.images_of(Path(tickets_root), session)
    except Exception:  # noqa: BLE001 - a conversation whose attachments cannot be listed
        return out
    for att, _turn in pairs:
        att = _dict(att) if isinstance(att, dict) else {k: getattr(att, k, "") for k in ("id", "name", "sha256")}
        out.append({"file": _s(att.get("filename") or att.get("name")), "attachment": _s(att.get("id")),
                    "state": "shown to the Task Planner", "sha256": _s(att.get("sha256"))})
    return out


# Builds the troubleshooting summary of a conversation from its stored record (view):
# the Task Planner's model and route as fixed when it opened, how its last turn ended,
# what it spent against the allowance it recorded at opening (none shown when it
# recorded none; today's configuration is not consulted), how its pictures were read
# and which runs it led to.
# Returns: {"conversation_id", "summary"}.
def build_session(view: dict, *, session: Any = None, tickets_root: Path | None = None,
                  runs: Sequence[dict] = ()) -> dict:
    turn = _dict(view.get("turn"))
    gaps: list[str] = []
    planner = _dict(view.get("planner"))
    failed = None
    if _s(turn.get("state")) in ("failed", "interrupted") or turn.get("error"):
        failed = {"state": _s(turn.get("state")), "failure": _s(turn.get("failure")),
                  "failure_plain": KIND_WORDS.get(_s(turn.get("failure")), _spaced(turn.get("failure"))),
                  "provider": _s(turn.get("provider")), "provider_name": connection_of(_s(turn.get("provider"))),
                  "message": _s(turn.get("error")),
                  "detail": _s(turn.get("detail"), 800), "recovery": _s(turn.get("recovery")),
                  "turn": _s(turn.get("id")), "started": _s(turn.get("started")), "ended": _s(turn.get("ended"))}
    images = _attachment_reads(tickets_root, session) if (session is not None and tickets_root) else []
    status = _s(view.get("status"))
    allowance = planner.get("allowance_usd")
    if not planner:
        gaps.append("This conversation recorded no Task Planner model or route when it opened; none is "
                    "shown, and no allowance.")
    running = bool(view.get("in_flight"))
    headline = (f"The agent's last turn {failed['state'] or 'failed'}: {failed['message'] or failed['failure_plain']}"
                if failed else ("The agent is working on a turn." if running else f"Conversation status: {status or 'unknown'}."))
    return {
        "conversation_id": _s(view.get("session_id")),
        "summary": {
            "headline": headline, "status": status, "running": running,
            "created": _s(view.get("created")), "updated": _s(view.get("updated")),
            "mode": _s(view.get("mode")) or None,
            "task_planner": {k: planner.get(k) for k in ("model", "name", "route", "route_name", "route_kind",
                                                          "allowance_usd", "authorized_at") if planner.get(k) not in (None, "")}
                            | ({"connection": connection_of(_s(planner.get("route")))} if planner.get("route") else {}),
            "last_turn_failure": failed,
            "spending": {k: v for k, v in {
                "spent_usd": view.get("spend_usd"), "allowance_usd": allowance,
                # The part of spent_usd held for requests whose usage was not reported.
                "unreported_usd": view.get("spend_unreported_usd") or None,
                "allowance_source": "recorded when the conversation opened" if allowance is not None else "",
                "spend_is": "calculated from token counts at pinned prices, not a provider invoice"}.items()
                if v not in (None, "")},
            "vision": {"pictures": images}, "runs": list(runs), "turns": {
                "count": len(view.get("turns") or []),
                "by": dict(Counter(_s(t.get("who")) for t in view.get("turns") or [] if isinstance(t, dict)))},
            "saved_work": {"ticket": _s(view.get("ticket_path")), "task_saved": bool(view.get("saved_task")),
                           "run_ids": list(view.get("run_ids") or [])},
            "recovery": ({"what_to_do": failed["recovery"] or "Retry this saved message.",
                          "as_of": "when this report was made"} if failed else {}),
            "unresolved_calls": view.get("unresolved_calls"), "gaps": gaps}}


# Returns the conversation's file under tickets_root for ident when it exists as a
# regular file that is not a symlink (readable or not), else None (also for an id
# spec_session refuses).
def session_file(tickets_root: Path, ident: str) -> Path | None:
    from harness.decide import spec_session

    try:
        path = spec_session.path_for(Path(tickets_root), ident)
    except spec_session.SessionError:
        return None
    return path if path.is_file() and not path.is_symlink() else None


# Describes a conversation file this version cannot open (another format, a damaged
# line): the header fields of its first line, its size and SHA-256, and that nothing
# else is shown. A file that disappeared meanwhile is described as not present.
def unreadable_session(ident: str, why: str, path: Path) -> dict:
    header: dict = {}
    try:
        size: int | None = path.stat().st_size
    except OSError:
        size = None
    try:
        with open(path, encoding="utf-8") as fh:
            first = json.loads(fh.readline())
        if isinstance(first, dict):
            header = {k: first.get(k) for k in ("v", "session_id", "status", "created", "updated", "run_ids", "spend_usd")
                      if k in first}
    except (OSError, ValueError):
        header = {}
    return {"conversation_id": ident,
            "binding": {"requested": ident, "record": _s(header.get("session_id")) or "unreadable",
                        "ok": not header.get("session_id") or header.get("session_id") == ident},
            "summary": {"headline": "This conversation's record cannot be opened by this version.",
                        "status": _s(header.get("status")), "running": False,
                        "last_turn_failure": None, "vision": {"pictures": []},
                        "runs": [{"run_id": r} for r in _list(header.get("run_ids"))],
                        "spending": {"spent_usd": header.get("spend_usd")} if header.get("spend_usd") is not None else {},
                        "recovery": {},
                        "gaps": [(f"The conversation file is not readable here: {why}. Only its header "
                                  "fields are shown; the file is untouched.")]},
            "evidence": [{"file": path.name, "present": size is not None, "bytes": size,
                          "sha256": sha256_of(path) if size is not None else ""}],
            "unreadable": why, "header": header}
