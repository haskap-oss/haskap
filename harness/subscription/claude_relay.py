# harness/subscription/claude_relay.py
# Purpose: The Claude plan for the pinned Claude Code run as a catalog entry on a machine
#   (Settings, Machines): real Claude Code runs there, its API base at Haskap's model proxy here
#   (through the machine's tunnel, as every machine run reaches the proxy), holding only the
#   run's grant as its OAuth token (its adapter's RELAY_KEY, so it sends its requests exactly as
#   it does signed in with a Claude account: adapters/claude_code_adapter/runner.py); the proxy
#   (harness.runtime.proxy, PLAN_RELAY "claude-code") puts the plan's sign-in, which stays on
#   this computer, in place of the grant and sends the request to Anthropic, billed to the plan
#   as a run here is. This module is the proxy's side of it:
#   * ``access_token``: the plan's current access token, read from Claude Code's own stored
#     sign-in on this computer (CLAUDE_CONFIG_DIR/.credentials.json, its claudeAiOauth
#     accessToken and expiresAt alone; the refresh token is never read, and nothing is
#     written). A token within RENEW_BEFORE_S of its expiry is renewed by Claude Code itself
#     first: its own usage read (harness.providers.quota_claude.get_usage, which needs the
#     sign-in, under the account's one-renewal-at-a-time hold, claude_code.SignInHold), then
#     read again. None when nobody is signed in with a Claude account, the sign-in has expired
#     and was not renewed, or it was revoked by a Disconnect.
#   * ``refusal``: the one request shape the proxy accepts on such a grant, the pinned Claude
#     Code's own: POST to the Messages API (/v1/messages, /v1/messages/count_tokens, with its
#     ?beta=true alone), its own User-Agent (claude-cli/<the pinned version>), x-app "cli",
#     anthropic-version, its OAuth and Claude Code betas, and a JSON body naming a model and its
#     messages; a model request's system prompt opens with Claude Code's own first block (its
#     billing attribution, or its identity line). Anything else is refused unsent.
#   The request headers of its own that are passed on (its betas, version, client identity and
#   session: proxy.PLAN_RELAY_HEADERS), so Anthropic gets the request as Claude Code made it;
#   its Authorization (the grant) never is.
# Used by: harness.runtime.proxy (plan_token, plan_base, _post, _forward);
#   tests/entries/test_claude_code_machine.py.

from __future__ import annotations

import json
import threading
import time

ROUTE = "claude-code"
BASE = "https://api.anthropic.com"
PATHS = ("/v1/messages", "/v1/messages/count_tokens")
# Claude Code renews its sign-in itself when it is within five minutes of its expiry (its own
# check), so a token that close is renewed by it before it is used.
RENEW_BEFORE_S = 300.0
# The shortest time a token may have left to be sent at all.
MIN_LEFT_S = 30.0
# The betas every request of Claude Code on a Claude sign-in names.
BETAS = ("oauth-2025-04-20", "claude-code-20250219")
# How a model request's system prompt opens: Claude Code's billing attribution block, or its
# identity line (as Claude Code, or as the Agent SDK it is built on).
SYSTEM_OPENINGS = ("x-anthropic-billing-header: cc_version=", "You are Claude Code",
                   "You are a Claude agent")
# The scope a token must carry to make model requests.
INFERENCE_SCOPE = "user:inference"
QUERY = ("", "beta=true")

_renewing = threading.Lock()
# Why the last access_token() gave none, in the person's words.
_why = {"text": ""}


# Returns: (access token, expiry as time.time() seconds, scopes) from Claude Code's stored
#   sign-in, or ("", 0.0, ()) when there is none in the shape Claude Code keeps it.
def _stored() -> tuple[str, float, tuple]:
    from harness.subscription import claude_code as cc

    try:
        doc = json.loads((cc.config_dir() / ".credentials.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", 0.0, ()
    oauth = doc.get("claudeAiOauth") if isinstance(doc, dict) else None
    if not isinstance(oauth, dict):
        return "", 0.0, ()
    token = oauth.get("accessToken")
    try:
        expires = float(oauth.get("expiresAt") or 0) / 1000.0
    except (TypeError, ValueError):
        expires = 0.0
    scopes = oauth.get("scopes")
    return (token if isinstance(token, str) else "", expires,
            tuple(s for s in scopes if isinstance(s, str)) if isinstance(scopes, list) else ())


# Has Claude Code renew the account's sign-in (its own usage read needs it, and it renews a
# sign-in this close to its expiry itself, under the account's hold).
def _renew() -> None:
    from harness.providers import quota_claude
    from harness.providers.quota import QuotaError

    try:
        quota_claude.get_usage()
    except (QuotaError, OSError, ValueError):
        pass


# Returns: The Claude plan's current access token for a relayed request (renewed by Claude Code
#   first when it is within RENEW_BEFORE_S of its expiry), or None (why(): the reason).
def access_token(now: float | None = None) -> str | None:
    from harness.subscription import native_claude

    if native_claude.enabled():
        # On a Mac Claude Code keeps its sign-in in the Keychain, which Haskap does not read.
        _why["text"] = ("the Claude plan's sign-in is in this Mac's Keychain, which Haskap "
                        "does not read, so it cannot be used on a machine")
        return None
    token, expires, scopes = _stored()
    clock = time.time if now is None else (lambda: now)
    if token and expires - clock() < RENEW_BEFORE_S:
        with _renewing:
            token, expires, scopes = _stored()
            if token and expires - clock() < RENEW_BEFORE_S:
                _renew()
                token, expires, scopes = _stored()
    if not token:
        _why["text"] = ("Claude Code is not signed in with a Claude account on this computer "
                        "(Settings, Model providers)")
        return None
    if scopes and INFERENCE_SCOPE not in scopes:
        _why["text"] = "the Claude plan's sign-in does not allow model requests"
        return None
    if expires - clock() < MIN_LEFT_S:
        _why["text"] = ("the Claude plan's sign-in has expired and Claude Code could not renew "
                        "it: sign in again (Settings, Model providers)")
        return None
    from harness.providers import accounts
    from harness.runtime import provider_keys

    if accounts.credential_stale(ROUTE, fingerprint=provider_keys.fingerprint(token)):
        _why["text"] = "the Claude plan's sign-in was disconnected"
        return None
    _why["text"] = ""
    return token


# Returns: Why the last access_token() gave none ("" when it gave one).
def why() -> str:
    return _why["text"]


# Returns: Why a request on a relayed Claude Code grant is not in the pinned Claude Code's own
#   shape ("" when it is): ``method``, ``path`` (with its query), ``headers`` (the request's,
#   read by name without case) and ``body`` (its bytes).
def refusal(method: str, path: str, headers, body: bytes) -> str:
    from harness.subscription import claude_code as cc

    route, _, query = path.partition("?")
    if method != "POST" or route not in PATHS:
        return f"only Claude Code's own Messages API requests are relayed on its plan, not {route}"
    if query not in QUERY:
        return "the request's query is not Claude Code's own"
    agent = str(headers.get("User-Agent") or "")
    pinned = cc.pinned_version()
    if not agent.startswith(f"claude-cli/{pinned} " if pinned else "claude-cli/"):
        return (f"the request does not come from the pinned Claude Code {pinned} (its "
                f"User-Agent is {agent[:80]!r})")
    if headers.get("x-app") != "cli" or not headers.get("anthropic-version"):
        return "the request does not carry Claude Code's own client headers"
    betas = {b.strip() for b in str(headers.get("anthropic-beta") or "").split(",")}
    missing = [b for b in BETAS if b not in betas]
    if missing:
        return "the request does not name Claude Code's own betas: " + ", ".join(missing)
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        return "the request is not JSON"
    if not isinstance(doc, dict) or not isinstance(doc.get("model"), str) \
            or not isinstance(doc.get("messages"), list):
        return "the request does not name a model and its messages"
    if route == "/v1/messages" and not _opens_as_claude_code(doc.get("system")):
        return "the request's system prompt is not Claude Code's own"
    return ""


# Returns: Whether system prompt ``system`` opens with Claude Code's own first block.
def _opens_as_claude_code(system) -> bool:
    if isinstance(system, str):
        first = system
    elif isinstance(system, list) and system and isinstance(system[0], dict):
        first = str(system[0].get("text") or "")
    else:
        return False
    return first.startswith(SYSTEM_OPENINGS)
