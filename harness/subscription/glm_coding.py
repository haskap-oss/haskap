# harness/subscription/glm_coding.py
# Purpose: The GLM Coding Plan connection's own record (key fingerprint, last limit, refusal state); never the key.
# Used by: harness.providers.accounts, harness.providers.last_used, harness.providers.quota,
#   harness.providers.quota_zai, harness.providers.search.refusals, harness.providers.search.routes
#   and 1 other modules.
# The plan is reached with a Z.ai coding-plan API key saved on the GLM card
# (``harness.runtime.provider_keys``, adapter ``glm-coding``, ``ZAI_CODING_API_KEY``)
# or, in a command-line run, exported in its shell. There is no sign-in. Haskap sends
# the key only to Z.ai's Anthropic-compatible coding endpoint, through Claude Code, in
# a sandbox whose only way out is the allow-list gate (``zai_gate``). This module
# keeps the connection's own record, apart from Claude Code's configuration: when it
# was connected and for which key (a fingerprint, so a replaced key starts afresh),
# the last limit Z.ai reported, and a refusal state (``rejected``, ``plan_expired``).
# Haskap's count of what its runs sent is ``harness.providers.usage_windows``; the
# plan's quota as Z.ai reports it is read on Refresh (``quota_zai``). No secret is
# written here.

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
from pathlib import Path

from harness.paths import glm_coding_account_path
from harness.runtime import file_lock
from harness.runtime.language import kept
from harness.ui.words import saying

ROUTE = "glm-coding"


# The key work started from the page would use, and its source.
# Returns: (key or None, ``saved`` | ``exported`` (a command-line run) | ``none``),
#   from provider_keys.effective_key.
def key() -> tuple[str | None, str]:
    from harness.runtime import provider_keys

    return provider_keys.effective_key(ROUTE)


# The region the key was saved with ("" for the default, international ``api.z.ai``).
def region() -> str:
    from harness.runtime import provider_keys

    return provider_keys.settings(ROUTE).get("region", "")


# The fingerprint of the key in use, or "" when there is none.
def fingerprint() -> str:
    from harness.runtime import provider_keys

    k, _ = key()
    return provider_keys.fingerprint(k) if k else ""


# The lock file beside the record.
def _lock_path() -> Path:
    return glm_coding_account_path().with_suffix(".lock")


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


# The stored record, or {} when missing, unreadable or not an object.
def _read() -> dict:
    try:
        data = json.loads(glm_coding_account_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Writes the record atomically (0600 temporary file, fsync, ``os.replace``).
# Errors: Re-raises any write error after removing the temporary file.
def _write(rec: dict) -> None:
    p = glm_coding_account_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=p.parent)
    try:
        file_lock.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(rec, fh, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        file_lock.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# The connection's record for the key in use.
# Returns: None when no key is available; a fresh record (state ``connected``) when the
#   stored one is for another key (the file is not changed); else the stored record
#   without ``usage``, with a refusal state reported as ``connected`` once
#   ``_state_outdated`` says it no longer stands.
def account() -> dict | None:
    fp = fingerprint()
    if not fp:
        return None
    rec = _read()
    if rec.get("key_fingerprint") != fp:
        return {"key_fingerprint": fp, "connected_at": None, "limit": None,
                "state": "connected"}
    rec.pop("usage", None)
    rec.setdefault("state", "connected")
    if rec["state"] in ("rejected", "plan_expired") and _state_outdated(rec):
        rec["state"] = "connected"
    return rec


# Whether a recorded refusal no longer stands: the key was saved again since (a
# renewed plan keeps its key; saving it is how a person says so), or, for an expired
# plan, an hour has passed. Nothing is sent to find out.
def _state_outdated(rec: dict) -> bool:
    from harness.runtime import provider_keys

    at = float(rec.get("state_at") or 0)
    saved = float((provider_keys._saved().get("ZAI_CODING_API_KEY") or {}).get("saved_at") or 0)
    if saved > at:
        return True
    return rec["state"] == "plan_expired" and time.time() - at > 3600


# Merges bookkeeping (``limit``, ``state``) into the record of the key in use, under
# the lock. Sets ``connected_at`` on the first write and ``state_at`` whenever
# ``state`` is given.
# Returns: The written record, or None when no key is available.
# Side effects: Writes the record file.
def update_account(**fields) -> dict | None:
    with _locked():
        rec = account()
        if rec is None:
            return None
        if rec.get("connected_at") is None:
            rec["connected_at"] = time.time()
        rec.update(fields)
        if "state" in fields:
            rec["state_at"] = time.time()
        _write(rec)
        return rec


# Why a run may not start a GLM Coding Plan session now: no key, Claude Code not
# installed, or a recorded refusal (``rejected``, ``plan_expired``). Nothing is sent.
# Returns: The reason, or "": kept as its English with its saying (language.kept), which a
#   run and a plan session read by its words and the page says in the person's language.
def run_refusal() -> str:
    from harness.subscription import claude_code

    if key()[0] is None:
        return kept(saying("no GLM Coding Plan key is saved: add it in Settings, Models, or "
                           "choose another model"))
    if claude_code.installed() is None:
        return kept(saying("the GLM Coding Plan runs through Claude Code {version}, which is "
                           "not installed on this computer: run ./setup.sh install claude-code",
                           version=claude_code.pinned_version()))
    rec = account() or {}
    if rec.get("state") == "rejected":
        return kept(saying("Z.ai refused the GLM Coding Plan key; replace it in Settings, Models"))
    if rec.get("state") == "plan_expired":
        return kept(saying("Z.ai says the GLM Coding Plan package has expired: renew it in the "
                           "Z.ai console, then save the key again here (or wait an hour) to try "
                           "again"))
    return ""


# What the page may show of the connection: connected, key source, auth state, state,
# and when keyed the non-empty ``connected_at`` and ``limit``. Never the key.
def public(rec: dict | None = None) -> dict:
    rec = account() if rec is None else rec
    k, source = key()
    out = {"provider": ROUTE, "connected": k is not None, "source": source,
           "auth_state": "not_connected" if k is None else (
               "expired" if (rec or {}).get("state") in ("rejected", "plan_expired")
               else "connected"),
           "state": (rec or {}).get("state", "connected") if k is not None else "not_connected"}
    if rec and k is not None:
        for f in ("connected_at", "limit"):
            if rec.get(f) not in (None, "", [], {}):
                out[f] = rec[f]
    return out
