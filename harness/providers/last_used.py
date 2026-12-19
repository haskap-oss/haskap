# harness/providers/last_used.py
# Purpose: Records and reads when each connection last completed a real model request, bound to its generation and key.
# Used by: harness.providers.accounts (``api_outcome`` notes an API call), harness.subscription.broker
#   (notes a completed plan turn), harness.providers.connections (the card's "Last used" line).
# Written only where a request Haskap made came back completed: a subscription
# turn its runtime completed (the broker's session) and an API call its provider
# answered (``accounts.api_outcome``, which a sandboxed run reaches through its
# broker). A sign-in, a saved key, a model-list read, a usage read or a switch
# does not write here. Each record is bound to the connection's generation
# (``accounts.generation``, advanced by a Disconnect) and, for a key connection,
# the key's fingerprint; a record from before a Disconnect or for a replaced key
# reads as none. The file (``state_dir()/inference-seen.json``, 0600) holds no
# secret: route ids, model references, times, generations and key fingerprints.

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path

from harness import providers
from harness.runtime import file_lock


# The record file's path.
def _path() -> Path:
    from harness.paths import state_dir

    return state_dir() / "inference-seen.json"


# Context manager holding the record's exclusive ``flock`` (on a 0600 lock file).
# Side effects: Creates the lock file and its directory when missing.
@contextlib.contextmanager
def _locked():
    p = _path().with_suffix(".lock")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        os.chmod(p, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Each route's record, or {} when there is none or the file is unreadable.
def _read() -> dict:
    from harness.runtime import provider_keys

    raw = provider_keys._read_json(_path()).get("routes")
    return raw if isinstance(raw, dict) else {}


# The fingerprint of the key a key connection uses now.
# Returns: "" for a signed-in connection, a connection without a key, or a key
#   that cannot be read.
def _key_fingerprint(route_id: str) -> str:
    from harness.runtime import provider_keys

    try:
        if route_id == "glm-coding":
            from harness.subscription import glm_coding

            key = glm_coding.key()[0]
        elif route_id in provider_keys.PROVIDERS and not _signed_in(route_id):
            key = provider_keys.effective_key(route_id)[0]
        else:
            return ""
    except Exception:  # noqa: BLE001 - a key that cannot be read binds nothing
        return ""
    return provider_keys.fingerprint(key) if key else ""


# Whether ``route_id`` is Kimi Code with a Kimi sign-in held: it then runs on the
# sign-in, not on its membership key.
def _signed_in(route_id: str) -> bool:
    if route_id != "kimi-code":
        return False
    from harness.subscription import kimi_signin

    return kimi_signin.account() is not None


# Records that a real request on ``route_id`` for ``model`` completed.
# Inputs: ``fp`` is the key fingerprint the request was made with when the caller
#   knows it (a run's broker does); None uses the key in use now.
# Returns: True when written; False for an unknown route or an OSError.
# Side effects: Rewrites the record file under the lock.
def note(route_id: str, model: str, *, at: float | None = None, fp: str | None = None) -> bool:
    a = providers.adapter(route_id)
    if a is None:
        return False
    from harness.providers import accounts
    from harness.runtime import provider_keys

    try:
        with _locked():
            routes = _read()
            routes[route_id] = {"at": float(at if at is not None else time.time()),
                                "model": str(model or ""),
                                "generation": accounts.generation(route_id),
                                "fingerprint": fp if fp is not None else _key_fingerprint(route_id)}
            provider_keys._write_private(_path(), {"version": 1, "routes": routes})
    except OSError:
        return False
    return True


# The last completed request on this connection as it is connected now.
# Returns: {"at", "model"}, or None when there is none, or the record's
#   generation or key fingerprint no longer matches (a key connection's record
#   without a fingerprint also reads as none).
def of(route_id: str) -> dict | None:
    from harness.providers import accounts

    rec = _read().get(route_id)
    if not isinstance(rec, dict) or not isinstance(rec.get("at"), int | float):
        return None
    try:
        if int(rec.get("generation") or 0) != accounts.generation(route_id):
            return None
    except (TypeError, ValueError):
        return None
    fp = str(rec.get("fingerprint") or "")
    if fp and fp != _key_fingerprint(route_id):
        return None
    if not fp and _key_fingerprint(route_id) and not _signed_in(route_id):
        return None
    return {"at": float(rec["at"]), "model": str(rec.get("model") or "")}
