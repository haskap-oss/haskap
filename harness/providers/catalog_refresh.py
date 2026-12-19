# harness/providers/catalog_refresh.py
# Purpose: Refreshes what each connection offers from supported discovery only (model lists, pinned runtimes), never by inference.
# Used by: harness.ui.server (POST /api/catalog/refresh), harness.runtime.profile_defaults (summary:
#   view, not_supported), harness.providers.accounts (key_saved: forget); tests/providers/test_catalog_refresh.py.
# Layer 2 of the model recommendations. Haskap's catalogue (harness/catalog/models.yaml, read
# through harness.catalog.capabilities) is the only source of model ids, capabilities and
# routes; discovery only narrows it. A refresh, per connection:
# * reads the provider's own model list where one is documented (accounts.refresh_models: the
#   ChatGPT plan 1 GET; when its sign-in is renewed during the read, 3 sign-in requests (token,
#   configuration, keys) and, after a refused token, the list once more; Kimi Code 1 list read and
#   1 membership read through the Kimi Code CLI; the Anthropic, OpenAI and Kimi Platform APIs 1
#   GET each). The Claude subscription and the GLM Coding Plan document no list: nothing is sent.
#   A model the provider lists that the catalogue does not have is "listed, not supported by
#   Haskap yet": recorded here, shown, never an option (availability.options lists catalogue
#   models only). An announcement or a listing is never support; no web page is read.
# * checks compatibility locally: each catalogue model on the connection against the runtime
#   Haskap pins for it and the provider's retirement days (availability.catalogue_refusal).
# Never: an inference request, a quota read, a switch change, an enabled connection, a spending
# approval, a catalogue edit. A connection that is not connected, turned off, disconnected,
# restricted or unsupported is skipped: nothing is sent for it.
# When: on a person's request (why "user"), after a provider configuration change (why "connect";
# a saved key calls forget, so the next refresh reads it), when the pinned runtime changed (why
# "runtime") and when a connection's last refresh is older than EXPIRY_S (why "expiry", asked by
# the Agent profiles page when it opens; nothing polls). A connection refreshed less than
# MIN_INTERVAL_S ago with the same connection generation and runtime answers from the cache
# ("deduplicated"). Cache: <state>/catalog-refresh.json (0600), ids and numbers only.

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from pathlib import Path

from harness import providers
from harness.runtime import file_lock

FILE = "catalog-refresh.json"
EXPIRY_S = 24 * 3600
MIN_INTERVAL_S = 10 * 60
WHYS = ("user", "connect", "runtime", "expiry")
# At most this many listed-not-supported ids are kept per connection.
MAX_LISTED = 200


# Returns the cache file's path.
def _path() -> Path:
    from harness.paths import state_dir

    return state_dir() / FILE


# Returns the cache: {route: entry}; {} when missing, unreadable or not this shape.
def _read() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("routes") if isinstance(data, dict) and data.get("version") == 1 else None
    return {k: v for k, v in (rows or {}).items() if isinstance(k, str) and isinstance(v, dict)}


# Writes the cache atomically (0600 temporary file, os.replace).
def _write(rows: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=p.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "routes": rows}, fh, indent=1, sort_keys=True)
        file_lock.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Context manager holding the cache's exclusive flock (<state>/catalog-refresh.lock).
@contextlib.contextmanager
def _locked():
    p = _path().with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX)
        yield
    finally:
        os.close(fd)


# Forgets a connection's cached refresh (a key was saved, a sign-in completed), so the next
# refresh reads it again. Never raises.
def forget(route_id: str) -> None:
    with contextlib.suppress(OSError), _locked():
        rows = _read()
        if rows.pop(route_id, None) is not None:
            _write(rows)


# Returns why a connection is not refreshed now: "" when it may be, else one sentence. Only a
# connected, supported, unrestricted connection whose switch is on is ever read.
def _skip(route) -> str:
    if route is None:
        return "Not a connection Haskap knows."
    a = route.adapter
    if a.unsupported or route.state == "unsupported":
        return "Not supported by Haskap."
    if route.state == "restricted":
        return route.reason or "The provider's rules do not let Haskap use it."
    if route.disconnected or not route.connected:
        return "Not connected: not checked."
    if not route.on:
        return "Turned off: not checked."
    return ""


# Returns the facts a cached refresh is bound to: the connection's generation (a Disconnect
# starts a new one) and the runtime version Haskap pins for it.
def _binding(route_id: str) -> dict:
    from harness.providers import accounts, availability

    try:
        gen = accounts.generation(route_id)
    except Exception:  # noqa: BLE001 - an unreadable switch file: never matches a cache
        gen = -1
    return {"generation": gen, "runtime": availability.pinned_runtime(route_id)}


# Returns the compatibility of the catalogue's models on a connection, checked locally:
# {"runtime": pinned version or "", "refused": [{"model", "kind", "reason"}]}.
def _compat(route_id: str) -> dict:
    from harness.catalog import capabilities
    from harness.providers import availability

    refused = []
    for ref in capabilities.models_on(route_id):
        why = availability.catalogue_refusal(route_id, ref)
        if why:
            refused.append({"model": ref, "kind": why[0], "reason": why[1]})
    return {"runtime": availability.pinned_runtime(route_id), "refused": refused}


# Returns (number listed, the listed ids the catalogue does not serve on the connection), from
# the connection's model list as accounts.routes keeps it; (None, []) when it has none.
def _listing(route) -> tuple[int | None, list[str]]:
    from harness.catalog import capabilities

    offered = route.offered if route is not None else None
    if offered is None:
        return None, []
    rid = route.adapter.id
    unknown = sorted(m for m in offered if capabilities.capability(rid, str(m)) is None)
    return len(offered), unknown[:MAX_LISTED]


# Returns the one line a refresh says for a connection.
def _line(name: str, e: dict) -> str:
    st = e.get("state")
    if st == "skipped":
        return f"{name}: {e.get('reason') or 'not checked.'}"
    if st == "failed":
        return f"{name}: the model list could not be read. Haskap kept what it knew."
    if st == "unsupported":
        rt = (e.get("compat") or {}).get("runtime")
        return (f"{name}: no model list is documented; Haskap checked its models against the "
                + (f"pinned runtime ({rt})." if rt else "catalogue."))
    n, extra = e.get("offered_count"), len(e.get("listed_not_supported") or [])
    text = (f"{name}: {n} model{'' if n == 1 else 's'} listed." if n is not None
            else f"{name}: checked.")
    if extra:
        text += (f" {extra} of them {'is' if extra == 1 else 'are'} not supported by Haskap "
                 "yet.")
    return text + (" (from the last check)" if st == "deduplicated" else "")


# Refreshes what the connections offer, from supported discovery only.
# Inputs: routes, the connection ids to refresh (None: every connection); why one of WHYS
#   ("expiry" refreshes only those due, see due); now overrides the time; rts the routes map
#   (None: accounts.routes(), read again after the lists are read).
# Returns: {"why", "at", "requests" (metadata requests sent), "inference_requests": 0,
#   "routes": {id: {"name", "state": "refreshed"|"deduplicated"|"unsupported"|"failed"|"skipped",
#   "at", "offered_count", "listed_not_supported", "compat", "requests", "reason", "line"}}}.
#   "unsupported" is a connection whose provider documents no model list (only the local
#   compatibility check ran); "skipped" one that is not read (not connected, turned off,
#   disconnected, restricted, or not supported by Haskap), with its reason.
# Errors: ValueError for an unknown why.
# Side effects: The model-list reads accounts.refresh_models makes (and the records they keep);
#   writes the cache. Nothing else.
def refresh(routes=None, *, why: str = "user", now: float | None = None, rts=None) -> dict:
    from harness.providers import accounts

    if why not in WHYS:
        raise ValueError(f"unknown refresh reason {why!r}")
    now = time.time() if now is None else now
    rts = rts if rts is not None else accounts.routes()
    ids = [r for r in (routes if routes is not None else list(providers.registry()))
           if isinstance(r, str)]
    due_now = set(due(now=now, rts=rts)) if why == "expiry" else None
    out: dict = {"why": why, "at": now, "requests": 0, "inference_requests": 0, "routes": {}}
    # The lists are read without holding the cache lock (a key saved meanwhile is not kept
    # waiting); what was read is merged into the cache under it afterwards.
    with _locked():
        cache = _read()
    done: dict = {}
    for rid in ids:
        route = rts.get(rid)
        name = route.adapter.name if route is not None else rid
        e: dict = {"name": name, "at": now, "offered_count": None,
                   "listed_not_supported": [], "compat": {}, "requests": 0, "reason": ""}
        if why_not := _skip(route):
            e.update(state="skipped", reason=why_not)
            e["line"] = _line(name, e)
            out["routes"][rid] = e
            continue
        bind = _binding(rid)
        old = cache.get(rid) or {}
        # Within MIN_INTERVAL_S of the last read of the same generation and runtime the
        # cache answers; a configuration change ("connect") always reads again.
        fresh = (all(old.get(k) == v for k, v in bind.items())
                 and isinstance(old.get("at"), int | float)
                 and now - old["at"] < MIN_INTERVAL_S)
        if (due_now is not None and rid not in due_now) or (fresh and why != "connect"):
            e.update({k: old.get(k, e[k]) for k in ("offered_count", "listed_not_supported")},
                     at=old.get("at", now), compat=_compat(rid), state="deduplicated")
            e["line"] = _line(name, e)
            out["routes"][rid] = e
            continue
        e.update(_read_list(rid, route))
        out["requests"] += e["requests"]
        fresh_route = accounts.routes().get(rid) if e["state"] == "refreshed" else route
        if e["state"] == "refreshed":
            e["offered_count"], e["listed_not_supported"] = _listing(fresh_route)
        e["compat"] = _compat(rid)
        e["line"] = _line(name, e)
        out["routes"][rid] = e
        if e["state"] in ("refreshed", "unsupported"):
            done[rid] = {**bind, "at": now, "state": e["state"],
                          "offered_count": e["offered_count"],
                          "listed_not_supported": e["listed_not_supported"]}
    if done:
        with _locked():
            cache = _read()
            cache.update(done)
            _write(cache)
    return out


# The ChatGPT plan's sign-in requests when its access token is renewed during a list read: the
# token request, the sign-in configuration and the signing keys (openai_signin._refresh_locked).
RENEWAL_REQUESTS = 3


# Returns the ChatGPT plan's sign-in record fields a renewal changes: (access token, expiry).
def _chatgpt_token() -> tuple[str, float]:
    from harness.subscription import store

    rec = store.load("openai") or {}
    return str(rec.get("access_token") or ""), float(rec.get("expires_at") or 0)


# Returns the requests the ChatGPT plan's list read sent: 1, or with a renewal RENEWAL_REQUESTS
# more, and one more list read when the renewal followed a refused token (the token was not
# due for early renewal before the read, openai_signin.REFRESH_MARGIN).
def _chatgpt_requests(before: tuple[str, float], at: float) -> int:
    from harness.subscription import openai_signin

    if _chatgpt_token()[0] == before[0]:
        return 1
    early = before[1] - openai_signin.REFRESH_MARGIN <= at
    return 1 + RENEWAL_REQUESTS + (0 if early else 1)


# Reads one connection's model list (accounts.refresh_models).
# Returns: {"state": "refreshed"|"unsupported"|"failed", "requests", "reason"}; a failure's reason
#   is a fixed sentence (the provider's words may name the account).
def _read_list(rid: str, route) -> dict:
    from harness.providers import accounts
    from harness.runtime import provider_keys

    a = route.adapter
    token = _chatgpt_token() if rid == "chatgpt" else ("", 0.0)
    began = time.time()
    try:
        got = accounts.refresh_models(rid)
    except Exception:  # noqa: BLE001 - a refused sign-in, an unreachable CLI or provider
        return {"state": "failed", "requests": 1 if rid in ("chatgpt", "kimi-code") or a.check_url
                else 0, "reason": "The model list could not be read."}
    if not got.get("supported"):
        return {"state": "unsupported", "requests": 0, "reason": ""}
    if rid == "kimi-code":
        return {"state": "refreshed", "requests": 2, "reason": ""}
    if rid == "chatgpt":
        return {"state": "refreshed", "requests": _chatgpt_requests(token, began), "reason": ""}
    st = provider_keys.status(rid) if rid in provider_keys.PROVIDERS else {}
    detail = str((st.get("check") or {}).get("detail") or "")
    sent = 0 if "not sent" in detail else 1
    if got.get("state") == "accepted":
        return {"state": "refreshed", "requests": sent, "reason": ""}
    return {"state": "failed", "requests": sent, "reason": "The model list could not be read."}


# Returns the connections whose cached refresh is due: connected, supported, turned on, and with
# no cache entry, one older than EXPIRY_S, or one bound to another generation or runtime.
def due(*, now: float | None = None, rts=None) -> list[str]:
    from harness.providers import accounts

    now = time.time() if now is None else now
    rts = rts if rts is not None else accounts.routes()
    cache = _read()
    out = []
    for rid, route in rts.items():
        if _skip(route):
            continue
        old = cache.get(rid) or {}
        at = old.get("at")
        if not isinstance(at, int | float) or now - at >= EXPIRY_S or any(
                old.get(k) != v for k, v in _binding(rid).items()):
            out.append(rid)
    return out


# Returns each connection's last refresh as the Agent profiles page shows it, from the cache
# only: {id: {"name", "at", "state", "offered_count", "listed_not_supported", "due"}}. Nothing is
# sent.
def view(rts=None, *, now: float | None = None) -> dict:
    from harness.providers import accounts

    rts = rts if rts is not None else accounts.routes()
    cache = _read()
    late = set(due(now=now, rts=rts))
    out = {}
    for rid, route in rts.items():
        old = cache.get(rid) or {}
        out[rid] = {"name": route.adapter.name, "at": old.get("at"), "state": old.get("state", ""),
                    "offered_count": old.get("offered_count"),
                    "listed_not_supported": list(old.get("listed_not_supported") or []),
                    "due": rid in late}
    return out


# Returns the models providers list that Haskap does not support yet, from view's answer:
# [{"route", "name", "ids"}] for each connection that has any. Never options.
def not_supported(cat: dict) -> list[dict]:
    return [{"route": rid, "name": e.get("name") or rid, "ids": list(e["listed_not_supported"])}
            for rid, e in (cat or {}).items() if e.get("listed_not_supported")]
