# harness/providers/api_limits.py
# Purpose: Keeps what an API key's provider refused (balance, rate, outage, model) beyond the run, per key fingerprint.
# Used by: harness.providers.accounts, harness.agents.chain, harness.subscription.broker.
# A run that finds an API connection out of money, rate-limited or not given a model
# keeps that for its own remaining calls (``harness.agents.chain.Block``). What the
# provider answered is also kept here, so the next run, the cards, the pickers, the
# Task Planner and run setup do not offer or send to a connection the provider has
# already refused, until what stopped it is over. Kinds (``problem_of``): balance used
# up (for example OpenAI's ``insufficient_quota``, Anthropic's credit balance, Kimi
# Platform's ``exceeded_current_quota_error``) for the whole key; a rate limit; an
# outage; a model the account is not given (that model only). How long each lasts and
# how a person's Try again ends it is decided where the records are read
# (``accounts.limit_state``), not here. Only provider answers are kept: never Haskap's
# own allowance or anything inferred from spending. Records are per route for the key
# in use, by fingerprint: a record made for another key reads as empty, and removing
# the key forgets it. Its own file (``paths.api_limits_path``), 0600, written
# atomically under a lock; no key or other secret is written. A run's sandbox cannot
# write it: its supervisor does, told through the run's broker.

from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path

from harness.catalog import capabilities
from harness.paths import api_limits_path

# The per-token routes whose refusals are kept here: every pay-as-you-go
# connection of the provider capability registry.
ROUTES = capabilities.pay_as_you_go_routes()

BALANCE, RATE, OUTAGE, MODEL = "balance", "rate", "outage", "model"


# Which kept refusal kind a classified failure (``classify`` kind) is.
# Returns: BALANCE, RATE (known or unknown reset), OUTAGE or MODEL; "" for a kind not
#   kept here (a refused key, a task's failure, a content refusal, an interruption).
def problem_of(kind: str) -> str:
    from harness.subscription import classify

    return {classify.EXHAUSTED: BALANCE, classify.LIMITED: RATE, classify.RATE_UNKNOWN: RATE,
            classify.OUTAGE: OUTAGE, classify.UNSUPPORTED: MODEL}.get(kind, "")


# The fingerprint of the key ``route`` uses now; "" for a route not kept here or
# without a key. ``cwd`` is unused.
def fingerprint(route: str, cwd: Path | None = None) -> str:
    from harness.runtime import provider_keys

    if route not in ROUTES or route not in provider_keys.PROVIDERS:
        return ""
    key, _ = provider_keys.effective_key(route)
    return provider_keys.fingerprint(key) if key else ""


# Context manager holding the record's exclusive ``flock`` (on a 0600 lock file).
# Side effects: Creates the lock file and its directory when missing.
@contextlib.contextmanager
def _locked():
    p = api_limits_path().with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as fh:
        os.chmod(p, 0o600)
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# Every route's record, or {} when there is none or the file is unreadable.
def _read_all() -> dict:
    from harness.runtime import provider_keys

    raw = provider_keys._read_json(api_limits_path()).get("routes")
    return raw if isinstance(raw, dict) else {}


# Writes every route's record as a private file (provider_keys._write_private).
def _write_all(routes: dict) -> None:
    from harness.runtime import provider_keys

    provider_keys._write_private(api_limits_path(), {"version": 1, "routes": routes})


# The record for the key ``route`` uses now (or for ``fp`` when given).
# Returns: {"key_fingerprint", "limit", "models": {model id: limit}}, empty for a
#   record made for another key; None when the route has no key.
def record(route: str, cwd: Path | None = None, *, fp: str | None = None) -> dict | None:
    fp = fingerprint(route, cwd) if fp is None else fp
    if not fp:
        return None
    rec = _read_all().get(route)
    if not isinstance(rec, dict) or rec.get("key_fingerprint") != fp:
        return {"key_fingerprint": fp, "limit": None, "models": {}}
    models = rec.get("models") if isinstance(rec.get("models"), dict) else {}
    return {"key_fingerprint": fp, "limit": rec.get("limit") if isinstance(rec.get("limit"), dict)
            else None, "models": {str(k): v for k, v in models.items() if isinstance(v, dict)}}


# Keeps ``limit`` (None ends it) for the key the route uses now: for the whole key,
# or with ``model`` (a model id) for that model.
# Inputs: ``fp`` is the key the outcome was for; when the route's key is another now,
#   nothing is written.
# Returns: True when written; False when the route has no key or the key changed.
# Side effects: Rewrites the file under the lock; a route left with no limit and no
#   model limits is removed from it.
def update(route: str, limit: dict | None, *, model: str = "", fp: str | None = None,
           cwd: Path | None = None) -> bool:
    now_fp = fingerprint(route, cwd)
    if not now_fp or (fp is not None and fp != now_fp):
        return False
    with _locked():
        routes = _read_all()
        rec = record(route, cwd, fp=now_fp) or {}
        if model:
            models = dict(rec.get("models") or {})
            if limit is None:
                models.pop(model, None)
            else:
                models[model] = limit
            rec["models"] = models
        else:
            rec["limit"] = limit
        if rec.get("limit") is None and not rec.get("models"):
            routes.pop(route, None)
        else:
            routes[route] = {"key_fingerprint": now_fp, "limit": rec.get("limit"),
                             "models": rec.get("models") or {}}
        _write_all(routes)
    return True


# Deletes the route's record (its key was removed), under the lock.
def forget(route: str) -> None:
    if route not in ROUTES:
        return
    with _locked():
        routes = _read_all()
        if routes.pop(route, None) is not None:
            _write_all(routes)


# Called when a key is saved for the route: drops a record kept for a different
# key, under the lock. The same key saved again changes nothing.
def key_saved(route: str) -> None:
    if route not in ROUTES:
        return
    fp = fingerprint(route)
    with _locked():
        routes = _read_all()
        rec = routes.get(route)
        if isinstance(rec, dict) and rec.get("key_fingerprint") != fp:
            routes.pop(route, None)
            _write_all(routes)
