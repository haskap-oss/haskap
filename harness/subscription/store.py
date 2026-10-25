# harness/subscription/store.py
# Purpose: Keeps subscription sign-ins (0600 files outside every sandbox) and the public view of them.
# Used by: harness.subscription (openai_signin, broker, continuation, policy), harness.providers (accounts,
#   connections, quota, quota_codex, usage_windows), harness.research.refusals, harness.ui.server,
#   scripts.demo_walkthrough, scripts.plan_check, scripts.plan_probe.
# One file per provider (``PROVIDERS``) under ``paths.subscriptions_path()``, 0600 in
# a 0700 directory beside the GitHub token, under the settings folder every sandbox
# hides. API keys live elsewhere (``provider-keys.json``); nothing here reads or
# writes them. ``public`` is the view meant for the page: never a field in
# ``SECRET_FIELDS`` (tokens, client id, ID token). Refreshing may rotate the refresh
# token, so two processes must not refresh one sign-in at once (``locked``).

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from pathlib import Path

from harness.paths import guard_write, subscriptions_path

PROVIDERS = ("openai",)
# Fields that are credentials or identify the registration. Never shown,
# exported or recorded.
SECRET_FIELDS = frozenset({"access_token", "refresh_token", "id_token", "client_id",
                           "ext_agent_host_id", "code_verifier"})


# The sign-ins directory, created when missing and set to mode 0700.
def _dir() -> Path:
    d = subscriptions_path()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


# The provider's sign-in file.
# Inputs: ``create`` makes the directory when missing (reads pass False).
# Errors: ValueError for a provider not in ``PROVIDERS``.
def _path(provider: str, *, create: bool = True) -> Path:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}")
    # A read makes nothing: asking whether a plan is signed in must not leave a
    # directory of credentials behind on a computer that has none.
    return (_dir() if create else subscriptions_path()) / f"{provider}.json"


# The stored sign-in, secrets included, or None when missing or unreadable. Its
# secrets must not leave the process; ``public`` is the shown view.
def load(provider: str) -> dict | None:
    try:
        return json.loads(_path(provider, create=False).read_text())
    except (OSError, ValueError):
        return None


# Writes the sign-in atomically (0600 temporary file, fsync, ``os.replace``), making the
# 0700 directory when missing.
# Errors: ValueError through _path for a provider not in ``PROVIDERS``; re-raises any
#   write error after removing the temporary file; harness.paths.RealDataRefused under a
#   test, before anything is made, for a file in the person's data or outside the test's
#   own root.
def save(provider: str, record: dict) -> None:
    guard_write(_path(provider, create=False))
    p = _path(provider)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=p.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(record, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Merges non-secret bookkeeping (model list, limit state) into a stored sign-in,
# under its lock.
# Returns: The merged record, or None when no sign-in is stored.
# Side effects: Rewrites the sign-in file.
def update(provider: str, **fields) -> dict | None:
    with locked(provider):
        rec = load(provider)
        if rec is None:
            return None
        rec.update(fields)
        save(provider, rec)
        return rec


# Deletes the provider's sign-in file.
# Returns: True when deleted, False when there was none.
def remove(provider: str) -> bool:
    try:
        _path(provider, create=False).unlink()
        return True
    except FileNotFoundError:
        return False


# Context manager that serialises refreshes and updates of one provider's sign-in
# across processes (``flock`` on a 0600 lock file): a refresh token rotates, and
# the loser of a race would keep a token the provider has already replaced.
@contextlib.contextmanager
def locked(provider: str):
    lock = _dir() / f".{provider}.lock"
    with open(lock, "a") as fh:
        os.chmod(lock, 0o600)
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# The sign-in's state from its record.
# Returns: ``not_connected`` (no record, or signed out); ``expired`` (marked expired,
#   or no refresh token); ``refresh_due`` (access token past ``expires_at``; renewed
#   on next use); else ``connected``.
def auth_state(rec: dict | None, now: float | None = None) -> str:
    if not rec or rec.get("state") == "signed_out":
        return "not_connected"
    if rec.get("state") == "expired" or not rec.get("refresh_token"):
        return "expired"
    if float(rec.get("expires_at") or 0) <= (now or time.time()):
        return "refresh_due"
    return "connected"


# What the page may show of a provider's sign-in: provider, auth state, connected,
# and when connected the non-empty email, plan, connected_at, models, limit, kind
# and revocation; after a sign-out with the registration kept, ``registered_email``.
# Errors: AssertionError if a secret field would be included.
def public(provider: str, rec: dict | None = None) -> dict:
    rec = load(provider) if rec is None else rec
    state = auth_state(rec)
    out = {"provider": provider, "auth_state": state, "connected": state != "not_connected"}
    if rec and state == "not_connected" and rec.get("client_id"):
        # Signed out: the registration is kept, so the page can offer to
        # sign this account in again, or another one.
        out["registered_email"] = rec.get("email", "")
    if rec and state != "not_connected":
        for k in ("email", "plan", "connected_at", "models", "limit", "kind", "revocation"):
            if rec.get(k) not in (None, "", [], {}):
                out[k] = rec[k]
    assert not (set(out) & SECRET_FIELDS)
    return out
