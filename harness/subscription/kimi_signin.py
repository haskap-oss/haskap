# harness/subscription/kimi_signin.py
# Purpose: Continue with Kimi: the Kimi Code CLI's device-code sign-in, the account record, status, sign-out and model list.
# Used by: harness.ui.server, harness.cli, harness.agents.spec, harness.github.drafts,
#   harness.subscription (broker, continuation),
#   harness.providers (accounts, connections, kimi_usage, last_used, quota, quota_kimi),
#   harness.research (refusals, routes).
# A Kimi Code account signed in to Haskap's own Kimi Code CLI through the CLI's
# documented device-code login (its server API ``/api/v1/oauth/login``; ``kimi login``
# is the same flow in a terminal). ``POST`` starts a device authorization: Kimi
# answers with its verification page, a ``user_code``, ``expires_in`` and
# ``interval``. The person opens Kimi's page in any browser (nothing returns to an
# address of Haskap's) and signs in there. Haskap polls ``GET`` for ``pending``,
# ``authenticated``, ``denied``, ``expired`` or ``cancelled``; Cancel is ``DELETE``;
# Disconnect is ``POST /api/v1/oauth/logout``. On ``authenticated`` the account
# (``/api/v1/oauth/userinfo``) is kept: display name, membership level, region, and a
# salted hash of the user id. The credential stays in the CLI's own file
# (``kimi_server.cli_home()``); Haskap never reads, asks for or shows it. One login
# at a time: a second Continue with Kimi joins the pending flow. Whether a model is
# Available on the signed-in route is ``harness.providers.availability``'s answer.

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from harness.paths import kimi_code_home
from harness.runtime.language import kept
from harness.subscription import kimi_server as ks
from harness.ui.words import saying

ROUTE = "kimi-code"
# How a run's Kimi Code roles reach the model, decided where the accounts can be read
# (the run's supervisor) and handed to the run: ``signin`` (the Kimi Code CLI with the
# Kimi sign-in) or ``key`` (Haskap's model client with the membership key through the
# egress proxy; only where route_policy's restriction on that way is lifted).
VIA_ENV = "HASKAP_KIMI_VIA"
REGIONS = ("global", "mainland-cn")
STATUSES = ("pending", "authenticated", "denied", "expired", "cancelled")
# What Kimi lists for the membership and the console, for the card's links.
CONSOLE_URL = "https://www.kimi.com/code/console"
SETTINGS_URL = "https://www.kimi.com/membership/subscription?tab=quota"
DEVICES_HELP = "https://www.kimi.ai/help/others/device-management"
MESSAGES = {
    "pending": "Waiting for you to approve on Kimi’s page.",
    "authenticated": "Signed in.",
    "denied": "Kimi says the sign-in was not approved. Nothing was connected.",
    "expired": "The code expired before it was approved. Start again.",
    "cancelled": "Sign-in cancelled.",
}

_lock = threading.Lock()
_attempt: dict = {}


# The account record file beside the Kimi Code home.
def _account_path() -> Path:
    return kimi_code_home().parent / "kimi-code-account.json"


# The signed-in account as Haskap last saw it (state ``connected`` or ``expired``),
# or None. No secret.
def account() -> dict | None:
    try:
        rec = json.loads(_account_path().read_text())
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


# Merges ``fields`` into the saved account record under the module lock.
# Returns: The record, or None when there is none.
def update_account(**fields) -> dict | None:
    with _lock:
        rec = account()
        if rec is None:
            return None
        rec.update(fields)
        _save_account(rec)
        return rec


# A salted fingerprint of Kimi's user id (the id itself is not kept).
def account_id_hash(user_id: str) -> str:
    from harness.runtime.provider_keys import salted_fingerprint

    return salted_fingerprint("kimi-account", user_id)


# The documented ``userinfo`` answer as much as Haskap keeps: nickname, level
# (``userLevelName``), region (each at most 80 characters) and the account hash.
# Errors: kimi_server.ServerError ``account_error`` when it names no account.
def _profile(data) -> dict:
    info = data.get("userInfo") if isinstance(data, dict) and data.get("kind") == "ok" else None
    if not isinstance(info, dict) or not isinstance(info.get("userId"), str):
        raise ks.ServerError("account_error", "Kimi did not return the account that signed in.",
                             [str((data or {}).get("message") or "")[:200]]
                             if isinstance(data, dict) else [])
    keep = {"nickname": info.get("nickname"), "level": info.get("userLevelName"),
            "region": info.get("region")}
    return {**{k: str(v)[:80] for k, v in keep.items() if isinstance(v, str) and v},
            "account": account_id_hash(info["userId"])}


# ------------------------------------------------------------------ the flow

# The loopback hosts a sign-in page may be on over plain http (a local stand-in).
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


# Says whether Haskap may open uri as a sign-in page: https with a host name, or http on
# exactly a LOOPBACK_HOSTS host with a port; never with a user name or password in it.
def _openable(uri: str) -> bool:
    try:
        u = urlsplit(uri)
        port = u.port
    except ValueError:
        return False
    if not u.hostname or u.username is not None or u.password is not None:
        return False
    if u.scheme == "https":
        return True
    return u.scheme == "http" and u.hostname in LOOPBACK_HOSTS and port is not None


# A login flow as Haskap shows it: status, flow id and, while pending or with a code,
# Kimi's page, the code, the expiry time and the poll interval.
# Errors: kimi_server.ServerError ``malformed`` for an unknown status or a sign-in page
#   (verification_uri or verification_uri_complete, as kept: 500 characters) that
#   _openable refuses.
def _flow(data) -> dict:
    if not isinstance(data, dict) or data.get("status") not in STATUSES:
        raise ks.ServerError("malformed", "The Kimi Code CLI server answered the sign-in in a "
                                          "shape Haskap does not know.")
    out = {"status": data["status"], "flow": str(data.get("flow_id") or "")[:80]}
    if data["status"] == "pending" or data.get("user_code"):
        uri = str(data.get("verification_uri_complete") or data.get("verification_uri") or "")[:500]
        page = str(data.get("verification_uri") or uri)[:500]
        if not (_openable(uri) and _openable(page)):
            raise ks.ServerError("malformed", "The Kimi Code CLI server named a sign-in page "
                                              "Haskap will not open.")
        exp = data.get("expires_at")
        try:
            expires_at = float(exp) / (1000 if float(exp) > 1e11 else 1)
        except (TypeError, ValueError):
            expires_at = time.time() + float(data.get("expires_in") or 0)
        out.update(verification_uri=page, verification_uri_complete=uri,
                   user_code=str(data.get("user_code") or "")[:40], expires_at=expires_at,
                   interval=max(1, int(data.get("interval") or 5)))
    if data.get("error_message"):
        out["detail"] = str(data["error_message"])[:200]
    return out


# Starts a sign-in, or joins the pending one, for ``region`` (``global`` or
# ``mainland-cn``).
# Returns: The attempt's ``view``, or ``_finish``'s when the CLI was already signed in.
# Errors: kimi_server.ServerError for an unknown region, a server failure or a
#   malformed answer.
# Side effects: Starts the CLI server through ``kimi_server.request`` and holds it
#   open (``hold("signin")``) while the sign-in is pending.
def start(region: str = "global") -> dict:
    if region not in REGIONS:
        raise ks.ServerError("bad_region", "The account region must be global or mainland-cn.")
    with _lock:
        current = ks.request("GET", f"/api/v1/oauth/login?provider={ks.PROVIDER}")
        if isinstance(current, dict) and current.get("status") == "pending":
            flow = _flow(current)
            if flow.get("expires_at", 0) > time.time():
                _attempt.update(flow, id=_attempt.get("id") or uuid.uuid4().hex[:16],
                                joined=True)
                ks.hold("signin", True)
                return view()
        data = ks.request("POST", "/api/v1/oauth/login", {"provider": ks.PROVIDER,
                                                          "region": region})
        flow = _flow(data)
        _attempt.clear()
        _attempt.update(flow, id=uuid.uuid4().hex[:16], joined=False, region=region,
                        started_at=time.time())
    if flow["status"] == "authenticated":
        # The CLI was already signed in: the account, as it is.
        return _finish()
    ks.hold("signin", True)
    return view()


# The attempt as the page may show it (status, Kimi's page, the code, the message,
# and the account once signed in); {"status": "none"} when there is none.
def view() -> dict:
    a = dict(_attempt)
    if not a:
        return {"status": "none"}
    out = {k: a[k] for k in ("id", "status", "verification_uri", "verification_uri_complete",
                             "user_code", "expires_at", "interval", "joined") if k in a}
    out["message"] = a.get("message") or MESSAGES.get(a["status"], "")
    if a.get("account"):
        out["account"] = a["account"]
    return out


# The attempt now, from the server: at most one ``GET`` per call.
# Returns: ``view``; {"status": "unknown"} for no attempt or another id. A stopped
#   server or a server error fails the attempt; an empty answer cancels it.
# Errors: kimi_server.ServerError ``malformed`` through ``_flow``.
# Side effects: Releases the server hold once the attempt is no longer pending.
def poll(attempt_id: str = "") -> dict:
    with _lock:
        if not _attempt or (attempt_id and attempt_id != _attempt.get("id")):
            return {"status": "unknown", "message": "No sign-in with that id is in progress."}
        if _attempt["status"] != "pending":
            return view()
        if ks.running() is None:
            # The server stopped (a crash or a restart): its flow went with it.
            _attempt.update(status="failed", message="The Kimi Code CLI stopped before the "
                                                     "sign-in finished. Start again.")
            ks.hold("signin", False)
            return view()
        try:
            data = ks.request("GET", f"/api/v1/oauth/login?provider={ks.PROVIDER}")
        except ks.ServerError as exc:
            _attempt.update(status="failed", message=str(exc))
            ks.hold("signin", False)
            return view()
        if data is None:
            _attempt.update(status="cancelled", message=MESSAGES["cancelled"])
            ks.hold("signin", False)
            return view()
        flow = _flow(data)
        if flow["status"] == "pending":
            _attempt.update(flow)
            return view()
        _attempt.update(status=flow["status"], message=MESSAGES[flow["status"]])
    ks.hold("signin", False)
    if flow["status"] == "authenticated":
        return _finish()
    return view()


# Signed in: reads the account from the server and saves it (keeping
# ``connected_at`` and the chosen region for the same account), clears the route's
# disconnection marker, and reads the model list and the quota snapshot (their
# failures are ignored).
# Returns: ``view``; a failed ``userinfo`` read fails the attempt instead.
def _finish() -> dict:
    try:
        prof = _profile(ks.request("GET", f"/api/v1/oauth/userinfo?provider={ks.PROVIDER}"))
    except ks.ServerError as exc:
        with _lock:
            _attempt.update(status="failed", message=str(exc))
        return view()
    with _lock:
        prior = account() or {}
        same = prior.get("account") == prof["account"]
        rec = {"version": 1, "state": "connected", **prof,
               "connected_at": prior.get("connected_at") if same else time.time(),
               "cli_version": ks.pinned_version()}
        # The Kimi service the person chose to sign in to (kimi.ai or
        # kimi.com): the card's links go to that service's pages.
        chosen = _attempt.get("region") or (prior.get("signin_region") if same else None)
        if chosen in REGIONS:
            rec["signin_region"] = chosen
        _save_account(rec)
    # Signing in again is connecting the route again: a disconnection marker
    # (harness.providers.accounts) ends here.
    from harness.providers import accounts

    try:
        accounts.clear_disconnected("kimi-code")
    except OSError:
        pass
    try:
        refresh_models()
    except ks.ServerError:
        pass
    with _lock:
        _attempt.update(status="authenticated", message=MESSAGES["authenticated"],
                        account=public())
    from harness.providers import quota

    try:
        # What the account has used and its tier, read once now (free; the
        # CLI's own routes), into the connection's one shared snapshot.
        quota.refresh("kimi-code")
    except quota.QuotaError:
        pass
    return view()


# Ends the pending sign-in on the CLI server (``DELETE``) and releases the hold.
# Returns: ``view``.
# Errors: kimi_server.ServerError through the ``DELETE`` request.
def cancel() -> dict:
    with _lock:
        pending = _attempt.get("status") == "pending"
        if ks.running() is not None:
            ks.request("DELETE", f"/api/v1/oauth/login?provider={ks.PROVIDER}")
        if pending:
            _attempt.update(status="cancelled", message=MESSAGES["cancelled"])
    ks.hold("signin", False)
    return view()


# Signs out as the CLI documents it (the stored credential is discarded, a pending
# login ended). When the CLI cannot run here (``not_installed``, ``incompatible``)
# its credentials directory is removed instead. Haskap's account record goes only
# when the sign-out succeeded.
# Returns: {"removed", "error", "account"}.
def disconnect() -> dict:
    error = ""
    try:
        data = ks.request("POST", "/api/v1/oauth/logout", {"provider": ks.PROVIDER})
        done = isinstance(data, dict) and data.get("logged_out") is True
    except ks.ServerError as exc:
        done, error = False, str(exc)
        if exc.code in ("not_installed", "incompatible"):
            # The CLI cannot run here: its credential, in Haskap's own
            # directory, is removed as its logout would remove it.
            import shutil

            shutil.rmtree(ks.cli_home() / "credentials", ignore_errors=True)
            done, error = True, ""
    with _lock:
        if done:
            _save_account(None)
        _attempt.clear()
    ks.hold("signin", False)
    return {"removed": done, "error": error, "account": public()}


# Whether the CLI still holds a usable sign-in (``GET /api/v1/auth``), read now; the
# account record is marked ``connected`` or ``expired`` to match.
# Returns: {"state", "models_ready"}.
# Errors: kimi_server.ServerError through the request.
def status() -> dict:
    data = ks.request("GET", "/api/v1/auth")
    mp = (data or {}).get("managed_provider") if isinstance(data, dict) else None
    state = (mp or {}).get("status") or "unauthenticated"
    rec = account()
    if rec is not None:
        if state == "authenticated" and rec.get("state") != "connected":
            update_account(state="connected")
        elif state != "authenticated":
            # Kimi ended it (expired, revoked, or refused at renewal): shown
            # as ended, so it is signed in again rather than lost silently.
            update_account(state="expired")
    return {"state": state, "models_ready": bool((data or {}).get("models_ready"))}


# How Kimi Code roles reach the model now: ``signin`` when a Kimi account is signed
# in; ``key`` only when a membership key is in effect (saved, or exported for a
# command-line run) and route_policy does not restrict the client way in; ""
# otherwise. The key is kept but not used while restricted.
def via(cwd: Path | None = None) -> str:
    if account() is not None:
        return "signin"
    from harness.providers import route_policy

    if route_policy.restriction(ROUTE, "client") is not None:
        # The membership key is kept but never used (docs/models/providers-policy.md).
        return ""
    from harness.runtime import provider_keys

    key, _ = provider_keys.effective_key(ROUTE)
    return "key" if key else ""


# Why a run cannot use the Kimi sign-in now (none, ended, or the pinned CLI not
# installed), or "". Kept as its English with its saying (language.kept): a run and a chain
# read the English; the page says it in the person's language (language.shown).
def run_refusal() -> str:
    rec = account()
    if rec is None:
        return kept(saying("no Kimi account is signed in. Choose Continue with Kimi in "
                           "Settings, Models"))
    if rec.get("state") == "expired":
        return kept(saying("the Kimi sign-in has ended. Choose Continue with Kimi again in "
                           "Settings, Model providers"))
    if ks.installed() is None:
        return kept(saying("Kimi sign-in needs Kimi Code CLI {version} on the execution "
                           "computer. Run ./setup.sh install kimi-code there",
                           version=ks.pinned_version()))
    return ""


# The models the CLI lists for this account, ids without the ``kimi-code/`` prefix,
# saved on the account record with each one's window as Kimi reported it for this account
# (``windows``: {id: tokens}). A listing, not an entitlement check.
# The pinned CLI 2.1.1 reads Kimi's ``GET /models`` for the signed-in account and keeps each
# entry's ``context_length`` (required, positive) as the model's ``maxContextSize``
# (dist/main.mjs toModelInfo$1, toManagedModelAlias); its server's ``GET /api/v1/models``
# gives it back as ``max_context_size`` (toProtocolModel). Kimi's list carries no output limit.
# Errors: kimi_server.ServerError when the server does not list models.
def refresh_models() -> list[str]:
    data = ks.request("GET", "/api/v1/models")
    items = (data or {}).get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ks.ServerError("malformed", "The Kimi Code CLI server did not list its models.")
    ours = [i for i in items
            if isinstance(i, dict) and str(i.get("model") or "").startswith("kimi-code/")]
    models = sorted({str(i["model"])[len("kimi-code/"):] for i in ours})
    windows = {str(i["model"])[len("kimi-code/"):]: int(i["max_context_size"]) for i in ours
               if isinstance(i.get("max_context_size"), int)
               and not isinstance(i.get("max_context_size"), bool) and i["max_context_size"] > 0}
    update_account(models=models, windows=windows)
    return models


# Returns: Each listed model's window as Kimi reported it for this account ({id: tokens}; {}
#   before a list with windows was read).
def windows() -> dict[str, int]:
    got = (account() or {}).get("windows")
    return {str(k): int(v) for k, v in got.items() if isinstance(v, int) and v > 0} \
        if isinstance(got, dict) else {}


# The membership tier as Kimi names it now (``userLevelName``), saved when it changed
# since the sign-in: what the catalogue's tiers and a kept model refusal are judged
# against (``accounts.plan_limits``). Called on Refresh model list
# (``accounts``) and by the quota read (``quota_kimi``).
# Returns: The tier kept, or "" when none is known or the account differs.
# Errors: kimi_server.ServerError through the ``userinfo`` read.
def refresh_level() -> str:
    prof = _profile(ks.request("GET", f"/api/v1/oauth/userinfo?provider={ks.PROVIDER}"))
    rec = account()
    if rec is None or rec.get("account") != prof["account"]:
        return ""
    if prof.get("level") and prof["level"] != rec.get("level"):
        update_account(level=prof["level"])
    return str(prof.get("level") or rec.get("level") or "")


# What the page may show of the account: connected, auth state, and the non-empty
# nickname, level, region, connected_at, limit and models. Never a credential,
# token or user id.
def public(rec: dict | None = None) -> dict:
    rec = account() if rec is None else rec
    if not rec:
        return {"connected": False, "auth_state": "not_connected"}
    out = {"connected": True, "auth_state": rec.get("state", "connected")}
    for k in ("nickname", "level", "region", "connected_at", "limit", "models"):
        if rec.get(k) not in (None, "", [], {}):
            out[k] = rec[k]
    return out
