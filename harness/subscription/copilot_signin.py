# harness/subscription/copilot_signin.py
# Purpose: Sign in to GitHub Copilot: the GitHub Copilot CLI's own device-flow login, the account
#   record, status, refresh (plan, models, usage) and sign-out.
# Used by: harness.ui.server (/api/providers/copilot/signin/*), harness.providers (accounts,
#   client_models, quota, quota_copilot), harness.subscription.broker,
#   tests/subscriptions/test_copilot_*.
#
# The sign-in is the CLI's own: ``copilot login --device-code`` runs in its sandbox
# (harness.subscription.copilot_cli) and prints GitHub's page and a one-time code, which the
# page shows as "Open github.com/login/device and enter CODE". The person approves on GitHub in
# any browser; the CLI polls GitHub itself and keeps the credential in its own configuration
# folder, in Haskap's data directory. Haskap reads only those two printed things (the page,
# checked to be GitHub's, and the code) and whether the login ended well; it never reads, asks
# for or shows the credential. Once signed in, what the account is comes from the CLI's own SDK
# server (``copilot_cli.read_account``): the login, the plan exactly as GitHub reports it
# (``copilot_plan``, ``access_type_sku``: shown as reported, never mapped to a ladder of
# Haskap's), the models the account may use and its premium-request or AI-credit usage. One
# sign-in at a time: a second Sign in joins the pending one.

from __future__ import annotations

import contextlib
import json
import re
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from harness.paths import copilot_home
from harness.runtime import run_control
from harness.runtime.language import kept
from harness.subscription import copilot_cli as cli
from harness.ui.words import saying, tr

ROUTE = "copilot"
STATUSES = ("pending", "authenticated", "failed", "expired", "cancelled")
# GitHub's device-code page: a code is valid for 15 minutes (GitHub's OAuth device flow).
CODE_SECONDS = 900
SETTINGS_URL = "https://github.com/settings/copilot"
USAGE_URL = "https://github.com/settings/billing"
MESSAGES = {
    "pending": "Waiting for you to enter the code on GitHub.",
    "authenticated": "Signed in.",
    "failed": "The sign-in did not finish. Nothing was connected.",
    "expired": "The code expired before it was entered. Start again.",
    "cancelled": "Sign-in cancelled.",
}
# What the CLI prints for the device flow ("To authenticate, visit https://github.com/login/device
# and enter code ABCD-1234").
_CODE = re.compile(r"(https?://[^\s]+?)/?\s+and\s+enter\s+(?:the\s+)?code\s+([A-Z0-9]{4}-[A-Z0-9]{4})")
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_lock = threading.Lock()
_attempt: dict = {}
_proc: dict = {}


# ------------------------------------------------------------------ the account record

# The account record file (no secret) beside the CLI's folder.
def _account_path() -> Path:
    return copilot_home() / "account.json"


# Returns: The signed-in account as Haskap last saw it (state ``connected`` or ``expired``), or
#   None. No secret.
def account() -> dict | None:
    try:
        rec = json.loads(_account_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if isinstance(rec, dict) and rec.get("state") in ("connected", "expired") else None


# Writes the account record as a private file, or removes it (None).
def _save_account(rec: dict | None) -> None:
    from harness.runtime.provider_keys import _write_private

    if rec is None:
        _account_path().unlink(missing_ok=True)
        return
    _write_private(_account_path(), rec)


# Merges ``fields`` into the saved account record.
# Returns: The record, or None when there is none.
def update_account(**fields) -> dict | None:
    with _lock:
        rec = account()
        if rec is None:
            return None
        rec.update(fields)
        _save_account(rec)
        return rec


# Returns: A salted fingerprint of the GitHub account (host and login; the login itself is
#   kept for the card, the fingerprint for records that must not name it).
def account_id_hash(host: str, login: str) -> str:
    from harness.runtime.provider_keys import salted_fingerprint

    return salted_fingerprint("copilot-account", f"{host}|{login}")


# Returns: The plan as GitHub reports it, for the card: the plan's own word and its seat or SKU
#   word ("individual", "free_limited_copilot"), or "" when the client reported none.
def plan_name(rec: dict | None) -> str:
    rec = rec or {}
    plan, sku = str(rec.get("plan") or ""), str(rec.get("sku") or "")
    if plan and sku and sku != plan:
        return f"{plan} ({sku})"
    return plan or sku


# Builds the record of ``read`` (copilot_cli.read_account) for the account it names, keeping
#   ``connected_at`` for the same account.
def _record(read: dict, prior: dict | None) -> dict:
    acc = read.get("account") or {}
    ident = account_id_hash(str(acc.get("host") or ""), str(acc.get("login") or ""))
    same = (prior or {}).get("account") == ident
    rec = {"version": 1, "state": "connected", "account": ident,
           "login": str(acc.get("login") or ""), "host": str(acc.get("host") or ""),
           "connected_at": (prior or {}).get("connected_at") if same else time.time(),
           "cli_version": str(read.get("version") or cli.pinned_version()),
           "read_at": time.time()}
    if acc.get("copilot_plan"):
        rec["plan"] = acc["copilot_plan"]
    if acc.get("access_type_sku"):
        rec["sku"] = acc["access_type_sku"]
    if isinstance(acc.get("token_based_billing"), bool):
        rec["billing"] = "ai_credits" if acc["token_based_billing"] else "premium_requests"
    if acc.get("quota_reset_date_utc"):
        rec["quota_reset"] = acc["quota_reset_date_utc"]
    rows = read.get("models") or []
    rec["models"] = [r["id"] for r in rows]
    rec["model_rows"] = rows
    if read.get("quota"):
        rec["quota"] = read["quota"]
    if same and prior:
        for k in ("limit", "model_limits"):
            if prior.get(k):
                rec[k] = prior[k]
    return rec


# ------------------------------------------------------------------ the flow

# Says whether ``uri`` may be shown as the sign-in page: https on GitHub's own host (or a GitHub
# Enterprise host named by the CLI), or http on a loopback host with a port (a local stand-in);
# never with a user name or password in it.
def _openable(uri: str) -> bool:
    try:
        u = urlsplit(uri)
        port = u.port
    except ValueError:
        return False
    if not u.hostname or u.username is not None or u.password is not None:
        return False
    if u.scheme == "https":
        return u.hostname == "github.com" or u.hostname.endswith(".ghe.com")
    return (u.scheme == "http" and u.hostname in LOOPBACK_HOSTS and port is not None
            and cli.local_only())


# Returns: The attempt as the page may show it: id, status, GitHub's page, the code, its expiry,
#   the message and, once signed in, the account. {"status": "none"} when there is none.
def view() -> dict:
    a = dict(_attempt)
    if not a:
        return {"status": "none"}
    out = {k: a[k] for k in ("id", "status", "verification_uri", "user_code", "expires_at",
                             "joined") if k in a}
    out["message"] = a.get("message") or MESSAGES.get(a["status"], "")
    if a.get("account"):
        out["account"] = a["account"]
    return out


# Starts the login process for attempt ``aid`` and watches it (``_watch``) on this thread.
def _spawn_and_watch(aid: str, argv: list[str]) -> None:
    from harness.runtime.run_env import subprocess_env

    try:
        # (cli.env is built by subprocess_env already; passed through it here too, so this
        # spawn is seen to strip every credential.)
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                env=subprocess_env(cli.env(), harness_tools=False),
                                cwd=str(cli.work_dir()), start_new_session=True)
    except OSError as exc:
        with _lock:
            if _attempt.get("id") == aid:
                _attempt.update(status="failed", message=f"The GitHub Copilot CLI did not start: "
                                                         f"{exc}")
                _attempt["ready"].set()
        return
    with _lock:
        if _attempt.get("id") != aid or _attempt.get("status") != "starting":
            # Cancelled before it started.
            with contextlib.suppress(OSError, ProcessLookupError):
                run_control.signal_popen_group(proc, signal.SIGTERM)
            proc.wait()
            return
        _proc[aid] = proc
    _watch(aid, proc)


# Watches the login process: its first line naming GitHub's page and a code makes the attempt
# pending with them; its end decides the attempt (``_ended``).
def _watch(attempt_id: str, proc: subprocess.Popen) -> None:
    tail: list[str] = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        tail = (tail + [line])[-4:]
        m = _CODE.search(line)
        with _lock:
            if _attempt.get("id") != attempt_id or _attempt.get("status") != "starting" or not m:
                continue
            page, code = m.group(1)[:200], m.group(2)
            if not _openable(page):
                _attempt.update(status="failed", message="The GitHub Copilot CLI named a sign-in "
                                                         "page Haskap will not show.")
                with contextlib.suppress(OSError, ProcessLookupError):
                    run_control.signal_popen_group(proc, signal.SIGTERM)
                continue
            _attempt.update(status="pending", verification_uri=page, user_code=code,
                            expires_at=time.time() + CODE_SECONDS)
            _attempt["ready"].set()
    rc = proc.wait()
    _ended(attempt_id, rc, tail)


# The login process ended with ``rc``: signed in (0), else failed, expired or cancelled.
def _ended(attempt_id: str, rc: int, tail: list[str]) -> None:
    with _lock:
        if _attempt.get("id") != attempt_id:
            return
        _proc.pop(attempt_id, None)
        _attempt["ready"].set()
        if _attempt.get("status") in ("cancelled", "failed"):
            return
        if rc != 0:
            expired = float(_attempt.get("expires_at") or 0) and time.time() >= float(
                _attempt["expires_at"])
            said = " ".join(t for t in tail if "code" not in t.lower())[:200]
            _attempt.update(status="expired" if expired else "failed",
                            message=MESSAGES["expired"] if expired else (
                                MESSAGES["failed"] + (f" The CLI said: {said}" if said else "")))
            return
    _finish()


# Starts the sign-in, or joins the pending one.
# Returns: The attempt's ``view`` once the CLI has printed GitHub's page and code (or failed);
#   ``_finish``'s when the CLI already held a sign-in.
# Errors: copilot_cli.Unavailable when the CLI cannot run here.
def start(wait: float = 30.0) -> dict:
    with _lock:
        exp = float(_attempt.get("expires_at") or 0)
        if (_attempt.get("status") in ("starting", "pending") and _attempt.get("id") in _proc
                and (exp == 0 or exp > time.time())):
            _attempt["joined"] = True
            return view()
    with cli.LOCK:
        try:
            if cli.read_account(models=False, quota=False)["account"].get("signed_in"):
                # The CLI already holds a sign-in: that account, as it is.
                with _lock:
                    _attempt.clear()
                    _attempt.update(id=uuid.uuid4().hex[:16], status="starting", joined=False,
                                    ready=threading.Event())
                return _finish()
        except cli.RpcError:
            pass
        argv = cli.command("--no-auto-update", "login", "--device-code")
    aid = uuid.uuid4().hex[:16]
    ready = threading.Event()
    with _lock:
        _attempt.clear()
        _attempt.update(id=aid, status="starting", joined=False, started_at=time.time(),
                        ready=ready)
    # Started on the watcher's own thread: the CLI's sandbox ends with the thread that started
    # it (bubblewrap's --die-with-parent), and a page's request thread ends at its answer.
    threading.Thread(target=_spawn_and_watch, args=(aid, argv), daemon=True).start()
    ready.wait(wait)
    with _lock:
        if _attempt.get("id") == aid and _attempt.get("status") == "starting":
            _attempt.update(status="failed", message="The GitHub Copilot CLI did not give a "
                                                     "sign-in code in time. Start again.")
            _kill(aid)
    return view()


# Ends the login process of attempt ``aid`` (its process group).
def _kill(aid: str) -> None:
    proc = _proc.pop(aid, None)
    if proc is not None and proc.poll() is None:
        with contextlib.suppress(OSError, ProcessLookupError):
            run_control.signal_popen_group(proc, signal.SIGTERM)


# Returns: The attempt now (``view``); {"status": "unknown"} for no attempt or another id. A
#   code past its expiry ends the attempt.
def poll(attempt_id: str = "") -> dict:
    with _lock:
        if not _attempt or (attempt_id and attempt_id != _attempt.get("id")):
            return {"status": "unknown", "message": tr("No sign-in with that id is in progress.")}
        if (_attempt.get("status") == "pending" and _attempt.get("expires_at")
                and time.time() > float(_attempt["expires_at"])):
            _attempt.update(status="expired", message=MESSAGES["expired"])
            _kill(_attempt["id"])
    return view()


# Ends the pending sign-in.
# Returns: ``view``.
def cancel() -> dict:
    with _lock:
        if _attempt.get("status") in ("starting", "pending"):
            _attempt.update(status="cancelled", message=MESSAGES["cancelled"])
        if _attempt.get("id"):
            _kill(_attempt["id"])
    return view()


# Signed in: reads the account from the CLI (plan, models, usage) and saves it, and clears the
# connection's disconnection marker.
# Returns: ``view``; a read that fails fails the attempt instead.
def _finish() -> dict:
    try:
        with cli.LOCK:
            read = cli.read_account()
    except (cli.Unavailable, cli.RpcError) as exc:
        with _lock:
            _attempt.update(status="failed", message=f"Signed in, but the account could not be "
                                                     f"read: {str(exc)[:200]}")
        return view()
    acc = read.get("account") or {}
    if not acc.get("signed_in") or acc.get("kind") != "user":
        with _lock:
            _attempt.update(status="failed", message=(
                "The GitHub Copilot CLI does not hold a GitHub sign-in of its own. Start again."))
        return view()
    with _lock:
        _save_account(_record(read, account()))
    from harness.providers import accounts

    with contextlib.suppress(OSError):
        accounts.clear_disconnected(ROUTE)
    _note_listing(read)
    from harness.providers import quota

    with contextlib.suppress(quota.QuotaError):
        # What the account has used, kept as the connection's one shared snapshot (the read
        # just made: harness.providers.quota_copilot reads the record again, nothing more).
        quota.refresh(ROUTE)
    with _lock:
        _attempt.update(status="authenticated", message=MESSAGES["authenticated"],
                        account=public())
        if "ready" in _attempt:
            _attempt["ready"].set()
    return view()


# Gives the model list the client just reported to the connection's listing
# (harness.providers.client_models), so the catalogue and the model picker have it.
def _note_listing(read: dict) -> None:
    with contextlib.suppress(Exception):
        from harness.providers import client_models

        client_models.note(ROUTE, client_models.copilot_rows(read.get("models") or []),
                           {"subscription": plan_name(account())} if account() else {})


# Reads the account again from the CLI (plan, models, usage) and keeps it; an account the CLI no
# longer holds is marked ended.
# Returns: ``public()``.
# Errors: copilot_cli.Unavailable or RpcError.
def refresh() -> dict:
    with cli.LOCK:
        read = cli.read_account()
    acc = read.get("account") or {}
    prior = account()
    if prior is None:
        return public()
    if not acc.get("signed_in") or acc.get("kind") != "user":
        update_account(state="expired")
        return public()
    rec = _record(read, prior)
    if rec["account"] != prior.get("account"):
        # Another GitHub account signed in to the CLI: that one, as it is.
        rec["connected_at"] = time.time()
    with _lock:
        _save_account(rec)
    _note_listing(read)
    return public()


# Signs out as the CLI does it (its own credential discarded by it). When the CLI cannot run
# here, its configuration file (which holds the sign-in) is removed instead, unread. Haskap's
# account record goes only when the sign-out succeeded.
# Returns: {"removed", "error", "account"}.
def disconnect() -> dict:
    error = ""
    try:
        with cli.LOCK:
            cli.logout()
        done = True
    except cli.Unavailable:
        (cli.config_home() / "config.json").unlink(missing_ok=True)
        done = True
    except cli.RpcError as exc:
        done, error = False, str(exc)[:200]
    with _lock:
        if done:
            _save_account(None)
        if _attempt.get("id"):
            _kill(_attempt["id"])
        _attempt.clear()
    return {"removed": done, "error": error, "account": public()}


# Returns: Why a run cannot use the Copilot sign-in now (none, ended, or the CLI not runnable
#   here), or "": kept as its English with its saying (language.kept), which the page says
#   in the person's language (language.shown).
def run_refusal() -> str:
    rec = account()
    if rec is None:
        return kept(saying("no GitHub account is signed in to GitHub Copilot. Sign in in "
                           "Settings, Models"))
    if rec.get("state") == "expired":
        return kept(saying("the GitHub Copilot sign-in has ended. Sign in again in Settings, "
                           "Models"))
    return cli.refusal()


# Returns: What the page may show of the account: connected, its state, the login, the plan as
#   reported, the billing kind, connected_at, limit and models. Never a credential or token.
def public(rec: dict | None = None) -> dict:
    rec = account() if rec is None else rec
    if not rec:
        return {"connected": False, "auth_state": "not_connected"}
    out = {"connected": True, "auth_state": rec.get("state", "connected")}
    for k in ("login", "plan", "sku", "billing", "quota_reset", "connected_at", "limit",
              "models", "read_at"):
        if rec.get(k) not in (None, "", [], {}):
            out[k] = rec[k]
    if plan_name(rec):
        out["plan_name"] = plan_name(rec)
    return out
