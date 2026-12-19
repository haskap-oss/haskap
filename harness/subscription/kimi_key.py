# harness/subscription/kimi_key.py
# Purpose: The record kept for Kimi Code's membership-key connection (key fingerprint, last usage limit); never the key.
# Used by: harness.providers.accounts, harness.subscription.broker.
# Kimi Code has two ways in: the Kimi sign-in (``kimi_signin``), whose account
# record holds its usage limit, and a saved membership key sent by Haskap's own
# model client through the egress proxy. That second way is restricted
# (``harness.providers.route_policy``, kimi-code ``CLIENT``); it can only be used
# where the restriction is lifted (a test or isolated local-only process). A run's
# sandbox cannot write records, so a key-mode call's outcome is reported to the
# run's supervisor (``broker``), which keeps it here: the last usage limit Kimi
# reported under the key (``accounts.limit_state`` reads it), for which key (a
# fingerprint, so a replaced key starts a fresh record). Its own file
# (``paths.kimi_code_key_account_path``), 0600 and written atomically through
# ``provider_keys._write_private``, beside the sign-in's record. No key or other
# secret is written here. While a Kimi account is signed in, accounts reads the
# sign-in's record instead of this one.

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from harness.paths import kimi_code_key_account_path
from harness.runtime import file_lock

ROUTE = "kimi-code"


# The fingerprint of the membership key in effect (saved, or exported for a
# command-line run; provider_keys.effective_key), or "" when there is none.
# Inputs: ``cwd`` is unused.
def fingerprint(cwd: Path | None = None) -> str:
    from harness.runtime import provider_keys

    key, _ = provider_keys.effective_key(ROUTE)
    return provider_keys.fingerprint(key) if key else ""


# The lock file beside the record.
def _lock_path() -> Path:
    return kimi_code_key_account_path().with_suffix(".lock")


# Context manager holding the record's exclusive ``flock`` (on a 0600 lock file).
# Side effects: Creates the lock file and its directory when missing.
@contextlib.contextmanager
def _locked():
    p = _lock_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        os.chmod(p, 0o600)
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            yield
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# The stored record, or {} when missing or unreadable (provider_keys._read_json).
def _read() -> dict:
    from harness.runtime import provider_keys

    return provider_keys._read_json(kimi_code_key_account_path())


# The record of the key in use.
# Returns: None when no key is in effect; a fresh {key_fingerprint, limit: None} when
#   the stored record belongs to another key (the file is not changed); else the
#   stored record.
def account(cwd: Path | None = None) -> dict | None:
    fp = fingerprint(cwd)
    if not fp:
        return None
    rec = _read()
    if rec.get("key_fingerprint") != fp:
        return {"key_fingerprint": fp, "limit": None}
    return rec


# Merges ``fields`` (bookkeeping such as ``limit``) into the record of the key in use.
# Returns: The merged record, or None when no key is in effect.
# Side effects: Writes the record under the lock (0600, atomic).
def update_account(cwd: Path | None = None, **fields) -> dict | None:
    from harness.runtime import provider_keys

    with _locked():
        rec = account(cwd)
        if rec is None:
            return None
        rec.update(fields)
        provider_keys._write_private(kimi_code_key_account_path(), {**rec, "version": 1})
        return rec


# Deletes the record, under the lock; called when the key is removed.
def forget() -> None:
    with _locked():
        kimi_code_key_account_path().unlink(missing_ok=True)


# Called when a key is saved (through accounts.key_saved): deletes a record kept
# for a different key, so the old key's limit never applies to the new one.
# Saving the same key again changes nothing.
def key_saved() -> None:
    with _locked():
        rec = _read()
        if rec and rec.get("key_fingerprint") != fingerprint():
            kimi_code_key_account_path().unlink(missing_ok=True)
