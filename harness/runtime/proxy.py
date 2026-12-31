# harness/runtime/proxy.py
# Purpose: The loopback egress proxy for model calls: holds the provider keys, decides, reserves, forwards and records each request.
# Used by: adapters.codex_adapter.runner, harness.entries.search_service, harness.entries.step,
#   harness.extract.wire, harness.haskap_agents.gateway, harness.haskap_agents.paid_search and 6
#   other modules.
# Agents hold no provider key. Every model call made through Haskap's own model clients
# leaves through this proxy, which holds the real keys and records what went out, so a
# call is metered by construction. A minted hx- token is useless anywhere but here: an
# agent that reached a provider directly would have no credential to send. Provider
# runtimes (Claude Code, Codex, Kimi Code) are not covered here: harness.subscription.
# Scope: model calls only. What an agent's terminal reaches is decided by
# harness.runtime.terminal_net; where it is open this is not an egress boundary: the
# agent can still reach the internet, only not with a provider credential.
# What is changed in a request: the agent's token is replaced by the provider's
# credential headers (Adapter.headers) and only the client headers the route documents
# are passed on; an API request's output limit is lowered to what its bounds and its
# reservation cover (in the provider's own field where it documents one); on the OpenAI
# Responses route a tool result's parts are merged into one function_call_output
# (one_output_per_call); a streamed Chat Completions request is asked to report usage in
# its last chunk, or, for a provider that reports it unasked (Z.ai), has the client's
# stream_options dropped; a request with tools asks for tool_stream where the provider
# documents it (Z.ai). A redirect is never followed (it would carry the key elsewhere).
# A streamed answer is passed on one server-sent event at a time and accounted from its
# own events (proxy_answer.rs), reserved and limited before it is sent like a whole one.
# Tokens are minted per LLM client (ProxyState.mint). Each carries a
# public grant_id written to the proxy log and returned to the caller for the role's
# record; the token stays in this process. The grant map lives in memory and dies with
# the proxy. What is done with a request is Rust (harness/platform/shared/native/src/runtime:
# proxy_request.rs from its arrival to its answer, proxy_ask.rs what every kind of request goes
# through, proxy_admit.rs what it is reserved at, proxy.rs what is changed in its body,
# proxy_send.rs how it is sent, proxy_answer.rs how its answer is charged and passed on,
# proxy_media.rs pictures, speech, embeddings and Gemini's own API, proxy_state.rs grants, caps
# and records).

from __future__ import annotations

import contextlib
import functools
import http.client
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self

from harness import providers
from harness.platform import native
from harness.providers import wire

_RULES = native.part("proxy")
_STATE = native.part("proxy_state")
_REQUEST = native.part("proxy_request")

# Where each adapter's requests go, from the provider registry. A dict so a
# stand-in can point an adapter at a local listener (tests, the demo).
UPSTREAM = {a.id: a.base_url for a in providers.registry().values() if a.protocols}
# Google Cloud Text-to-Speech's address (harness.runtime.cloud_tts.BASE), on the Gemini API key.
CLOUD_TTS_BASE = "https://texttospeech.googleapis.com"

# A grant minted without an adapter is routed by its path to Anthropic or
# OpenAI (classify_route). A grant with an
# adapter is routed by the adapter, never by the path: Kimi's endpoints use
# OpenAI's paths, and a path alone would send them to OpenAI with its key.
ROUTES = {
    "/v1/messages": "anthropic",
    "/chat/completions": "openai",
    "/responses": "openai",
}
KEY_ENV = {a.id: a.env for a in providers.registry().values() if a.env}

# Plan routes whose requests the proxy relays for a catalog entry that is the plan's own
# official client (harness.entries.support.NATIVE_CLIENTS: the ChatGPT plan's is the pinned
# Codex): for each, the paths relayed and the protocol they speak. The plan's token is read,
# and renewed when due, here at each request (plan_token); it never enters the entry's jail,
# which holds only its grant token. Only an entry's grant is relayed; Haskap's own sessions
# on the plan run its runtime as before (harness.subscription.broker).
# The Claude plan's is the pinned Claude Code run on a machine (harness.subscription
# .claude_relay): relayed only on a grant marked so (Grant.relay, ProxyState.set_relay), each
# request first checked to be in its own shape (claude_relay.refusal), its own headers passed on
# (PLAN_RELAY_HEADERS) and the plan's sign-in on this computer put in place of its grant.
PLAN_RELAY = {"chatgpt": {"/responses": wire.OPENAI_RESPONSES},
              "claude-code": {"/v1/messages": wire.ANTHROPIC,
                              "/v1/messages/count_tokens": wire.ANTHROPIC}}
# The relayed plans whose grants must be marked for it (Grant.relay).
MARKED_RELAY = frozenset({"claude-code"})
# The client's own request headers a relayed plan's requests carry on, by plan route.
PLAN_RELAY_HEADERS = {"claude-code": ("anthropic-beta", "anthropic-version",
                                      "anthropic-dangerous-direct-browser-access", "x-app",
                                      "User-Agent", "X-Claude-Code-Session-Id",
                                      "X-Stainless-Arch", "X-Stainless-Lang", "X-Stainless-OS",
                                      "X-Stainless-Package-Version", "X-Stainless-Retry-Count",
                                      "X-Stainless-Runtime", "X-Stainless-Runtime-Version",
                                      "X-Stainless-Timeout", "Accept")}
# Codex Security's Cloud API (its cloud-endpoint.ts DEFAULT_CLOUD_BASE_URL), which its Cloud
# publication reaches with the person's ChatGPT sign-in: re-hosted here for that entry alone
# (AARDVARK_ENTRIES), its jail holding only its grant (its CODEX_SECURITY_CLOUD_BASE_URL is
# AARDVARK_ROUTE on this proxy: adapters/codex_security_adapter). Each request is checked
# against the requests its pinned CLI makes (aardvark_allowed: cloud-publish.ts,
# external-findings-publish.ts, private-finding-import.ts), sent with the person's ChatGPT
# access token (plan_token, renewed when due) and account id in place of the grant, and
# recorded. AARDVARK_UPSTREAM is a dict entry so a stand-in can take its place.
AARDVARK_ROUTE = _REQUEST.AARDVARK_ROUTE
AARDVARK_UPSTREAM = {"aardvark": "https://chatgpt.com/backend-api/aardvark"}
AARDVARK_ENTRIES = frozenset({"codex-security"})
AARDVARK_CONNECT = ("Codex Security's Cloud uses your ChatGPT plan: connect it (Sign in with "
                    "ChatGPT in Settings, Models), then run it again; not sent")
# ChatGPT's Apps connector server (Codex's codex_apps MCP server, codex-rs/codex-mcp
# codex_apps_mcp_url_for_base_url: <chatgpt_base_url>/ps/mcp, Streamable HTTP), which Codex
# Security's $cloud-findings skill reads Codex Security Cloud through (its
# connector_openai_defense_factory's defense_factory_* tools): re-hosted here for that entry
# alone, the pinned Codex given APPS_ROUTE as its chatgpt_base_url and the run's grant as its
# connectors token (adapters/codex_security_adapter). Only the JSON-RPC of an MCP session
# passes, and of the connectors' tools only the reads that skill uses (apps_refusal,
# apps_filtered): a tools/list answer keeps those alone, a call of any other is refused unsent.
# Sent with the person's ChatGPT token and account id, each recorded.
APPS_ROUTE = _REQUEST.APPS_ROUTE
APPS_UPSTREAM = {"apps": "https://chatgpt.com/backend-api"}


# The Local model connection (harness.providers.local_models): its address is the person's
# server, read from Settings at each request, or the server of the model Haskap runs, started
# on demand before the request is sent (harness.local_llm.server); its key is optional (never
# sent to a model Haskap runs); it is priced at $0.
LOCAL = "local"


# Returns: the request's Content-Length as a byte count: 0 when it is missing, not a number
#   or negative (a malformed request is read as having no body, not as a crash).
def _content_length(headers) -> int:
    return _REQUEST.content_length(headers)


# Returns: The protocol of a request on ``route`` relayed for ``grant`` (PLAN_RELAY), or None
#   when the grant is not an entry's on a relayed plan, or the path is not one it relays.
def relayed_protocol(grant, route: str) -> str | None:
    if grant is None or not grant.entry_id:
        return None
    if grant.adapter in MARKED_RELAY and not getattr(grant, "relay", False):
        return None
    return PLAN_RELAY.get(grant.adapter, {}).get(route.split("?", 1)[0])


# How long revoking a re-hosted grant waits for its open plan turn to report its tokens.
REHOST_SETTLE_SECONDS = 15.0
# The route of the row revoking a re-hosted grant records for its last plan turn's tokens
# (an accounting row, not a request it carried).
REHOST_TURN_END = "/rehost/turn-end"
# Why the proxy refuses a request on a grant that has ended (refusal_of).
ENDED_REFUSALS = ("grant revoked", "grant expired")


# Returns: The model ``name`` a re-hosted or translated client asked for stands for: the run's
#   model it was given that name for (Grant.model_names), and for a Gemini client (which names
#   its own utility models: a router, summaries, checks) any name it gives, since its run has
#   one model; ``name`` itself otherwise.
def _client_model(grant: Grant, name: str) -> str:
    if name in grant.model_names:
        return grant.model_names[name]
    roles = getattr(grant, "role_models", None) or {}
    if name in roles:
        return roles[name]
    if grant.client == "gemini" and grant.model_names:
        return next(iter(grant.model_names.values()))
    return name


# Returns: The plan's current access token for relayed plan ``route`` (renewed first when it
#   is about to expire), or None when nobody is signed in, the sign-in must be made again,
#   or the token is one a Disconnect revoked.
def plan_token(route: str) -> str | None:
    if route == "claude-code":
        # Claude Code's own stored sign-in on this computer, renewed by Claude Code itself.
        from harness.subscription import claude_relay

        return claude_relay.access_token()
    if route != "chatgpt":
        return None
    from harness.providers import accounts
    from harness.runtime import provider_keys
    from harness.subscription import openai_signin

    try:
        token = openai_signin.access_token()
    except (openai_signin.AuthExpired, openai_signin.AuthUnavailable):
        return None
    if not token or accounts.credential_stale(route, fingerprint=provider_keys.fingerprint(token)):
        return None
    return token


# Returns: The API base relayed plan ``route``'s requests go to, or "".
def plan_base(route: str) -> str:
    if route == "claude-code":
        from harness.subscription import claude_relay

        return claude_relay.BASE
    if route != "chatgpt":
        return ""
    from harness.subscription import openai_signin

    return openai_signin.api_base()


# Returns: The pre-adapter provider for a request path (query ignored) from ROUTES, or
#   None when the path is not one of them.
def classify_route(path: str) -> str | None:
    bare = path.split("?", 1)[0]
    return ROUTES.get(bare)


# Who a minted token belongs to: attribution, not authorization. role and builder_id
# are copied onto each CallRecord and never compared with the route. What limits a grant
# is its adapter (a grant with one reaches only that provider route, whatever path the
# request uses; one without is routed by path, ROUTES) and its auth, on which every
# request is decided (dispatch_gate). A grant for a catalog entry (entry_id set) also
# expires (expires_at, extended while the entry runs) and is revoked when the entry
# finishes; a revoked or expired grant is refused before anything is read or sent
# (ProxyState.refusal_of). Other grants are never withdrawn or expired: a disconnected
# route's key is dropped instead (drop_route), so their tokens stay valid until the
# proxy stops. grant_id is the grant's public name, carried by the proxy log and the
# role's record; the token is carried by neither.
@dataclass
class Grant:

    grant_id: str
    role: str
    builder_id: str | None = None
    issued_at: float = field(default_factory=time.time)
    # The admitted call (harness.record.budget) whose requests these are, or
    # "" for a client minted outside one.
    call_id: str = ""
    # The provider route (harness.providers) every request on this grant
    # goes to, whatever path it arrives on; "" for a pre-adapter grant.
    adapter: str = ""
    # What the call holds for its requests (``dispatch_gate.Authorization``:
    # its chain position and the allowance approved): each request is
    # decided on it, with the settings as they are when it is sent.
    auth: Any = None
    # The call its requests are for, as the run's request ledger notes them
    # (where the client was made: role, round and operation): this thread
    # does not run in that context.
    note: dict | None = None
    # The catalog entry (harness.entries) whose process holds this grant, or "".
    entry_id: str = ""
    # When the grant stops being accepted (``time.time``), or None for never; and
    # whether it was revoked. Only entry grants set either.
    expires_at: float | None = None
    revoked: bool = False
    # The provider-hosted tools (HOSTED_TOOLS names) its requests may ask for, or
    # None to pass every request's tools through as sent (grants outside entries).
    hosted_tools: frozenset[str] | None = None
    # For an entry re-hosted on a plan (harness.entries.rehost): the plan's connection
    # kind ("claude_sub", "chatgpt_sub"), whose own runtime answers each request in a
    # turn; "" otherwise.
    rehost: str = ""
    # The directory its entry works in, as the entry's jail names it (ProxyState.set_workdir):
    # what a plan's runtime tells the model it works in, instead of its own private folder.
    # "" when it is not known.
    workdir: str = ""
    # The folders the entry, or an agent it starts, may work in: a request whose client says it
    # works in one of them (harness.entries.rehost.works_in) is answered as from there, not from
    # ``workdir`` (an orchestrator's agents each work in a folder of their own).
    workplaces: tuple[str, ...] = ()
    # Whether its entry is paused (ProxyState.hold): a new request on it waits, unsent,
    # until the entry goes on (or the grant ends). Only entry grants are held.
    held: bool = False
    # Names the entry's client is given for the run's own model ({name: model}), read as
    # that model in each request before anything else is (ProxyState.name_models): for a
    # client that picks its provider's address by the model's name (AIDE sends any "gpt-*"
    # to OpenAI's own), so it is given a name that keeps it on Haskap's proxy. Only the
    # run's model can be named, so a name can never choose another. {} for most.
    model_names: dict = field(default_factory=dict)
    # The other models its entry uses, each on this grant's own connection ({the name its
    # client asks for: the model it stands for, bare}): an entry with several model roles (a
    # fast model for summaries, a strong one for planning) names each, and a request naming
    # one is forwarded to that model on the same connection, not rewritten to the run's
    # model. Each value is a model the connection serves (ProxyState.name_role_models checks
    # it). The run's spending limit and request bound still hold whatever model answers. {}
    # for most.
    role_models: dict = field(default_factory=dict)
    # The run's own model ("provider/model"), which a model listing on the grant (GET
    # /v1/models) names: what an entry's client asks for to learn its model's limits (Roo Code
    # CLI's context window); "" for a grant with none set (ProxyState.set_model).
    model: str = ""
    # Whether its entry may make images (manifest network.images): its requests on the Images
    # API routes (harness.runtime.images.ROUTES) are sent, paid by the connection that makes
    # images, and the provider's own image tool may be asked for.
    images: bool = False
    # Whether its entry uses Gemini itself (manifest network.gemini): its requests on Gemini's
    # native API (harness.runtime.gemini.PATH) are sent, paid by the Gemini API key.
    gemini: bool = False
    # Whether its entry makes speech with OpenAI's voices (manifest network.speech): its
    # requests on the speech route (harness.runtime.speech.ROUTE) are sent, paid by an OpenAI
    # API key.
    speech: bool = False
    # Whether its entry has speech recognised through OpenRouter (manifest network
    # .transcription): its requests on the transcription route (harness.runtime.transcription
    # .ROUTE) are sent, paid by an OpenRouter API key.
    transcription: bool = False
    # Whether its entry makes embeddings (manifest network.embeddings): its requests on the
    # embeddings route (harness.runtime.embeddings.ROUTES) are answered.
    embeddings: bool = False
    # What its requests are decided as (dispatch_gate's purpose): "model" for most; "search" for
    # one paid web search of Haskap's own (harness.providers.search.key_search).
    purpose: str = "model"
    # Its entry's own model client's protocol when that is Gemini's (manifest models.protocol
    # "gemini": Gemini CLI): its requests on Gemini's paths are its own model requests, sent to
    # the run's provider (translated when that is not Gemini), never the Gemini API key's
    # route for an entry's tools. "" for most.
    client: str = ""
    # Whether its requests are relayed to its plan with the plan's sign-in on this computer
    # (a plan in MARKED_RELAY: the pinned Claude Code on a machine, ProxyState.set_relay).
    relay: bool = False


# How long a request on a held grant waits before it is refused unsent (its entry stays
# paused no longer than harness.entries.run.PAUSE_MAX_S, so this is only a backstop).
HOLD_MAX_S = 6 * 3600.0
HOLD_POLL_S = 0.25


# Returns: The run's model on ``grant`` as a model listing's row (GET /v1/models): OpenAI's
#   fields (id, object, created, owned_by) and the window and output limit Haskap uses for it
#   (harness.catalog.capabilities.limits on its connection, else models.dev's snapshot), under
#   the names Roo Code's model list reads (context_window, max_tokens, name, description, type,
#   pricing: the run's spending is Haskap's, so no price is given); 0 for a limit not known.
def model_row(grant) -> dict:
    full = grant.model
    bare = full.split("/", 1)[1] if "/" in full else full
    context = output = 0
    tags: list[str] = []
    route = grant.rehost or grant.adapter
    with contextlib.suppress(Exception):
        from harness.catalog import capabilities

        lim = capabilities.limits(route, bare) or {}
        context, output = int(lim.get("context") or 0), int(lim.get("max_output") or 0)
    # Its vision and reasoning (read on its own, so an unknown limit does not lose them), so a
    # client that reads them from the listing (Roo Code's ``tags``: vision, reasoning) sees what
    # the model can do, not a text-only default.
    with contextlib.suppress(Exception):
        from harness.catalog import capabilities

        cap = capabilities.capability(route, bare)
        if cap is not None:
            if "vision" in cap.caps:
                tags.append("vision")
            if cap.reasoning in ("in_output", "reasons"):
                tags.append("reasoning")
    if not context or not output:
        with contextlib.suppress(Exception):
            from harness.providers import models_dev

            f = models_dev.facts(full) or models_dev.facts(bare)
            context = context or int(f.get("context") or 0)
            output = output or int(f.get("max_output") or 0)
    return {"id": bare, "object": "model", "created": int(grant.issued_at),
            "owned_by": full.split("/", 1)[0] if "/" in full else "haskap", "name": bare,
            "description": f"The run's model, through Haskap ({full})",
            "context_window": context, "max_tokens": output, "type": "language",
            "tags": tags, "pricing": {"input": "0", "output": "0"}}


# The provider-hosted tools a request can ask for, by the name Haskap gives each: tools
# the provider runs itself, so neither the sandbox nor the network rules see them.
HOSTED_TOOLS = ("web_search", "web_fetch", "code_execution", "file_search",
                "image_generation", "mcp")


# Why a request is refused whose JSON cannot be read, where only some hosted tools are allowed.
UNREADABLE = ("the request is not JSON that can be read in one way only, so the tools it asks the provider for are "
              "not known; not sent")


# Returns: The HOSTED_TOOLS names a request body asks for under ``protocol``, in order and
#   without repeats; None for a body that cannot be read, or that names something twice (a
#   provider may read the other one), so what it asks for is not known
#   (refused where only some are allowed), [] for one that asks for none. Anthropic server
#   tools (web_search_*, web_fetch_*, code_execution_*) and its remote MCP servers;
#   OpenAI Responses hosted tools (web_search*, file_search, code_interpreter,
#   image_generation, mcp); Chat Completions' web_search_options; on OpenRouter (``provider``),
#   every way it searches the web (harness.providers.openrouter.asks_search).
def hosted_tools_in(protocol: str, body: bytes, provider: str = "") -> list[str] | None:
    found = _RULES.hosted_tools_in(protocol, body or b"{}")
    if found is None:
        return None
    if protocol == wire.OPENAI_CHAT and provider == "openrouter" and "web_search" not in found:
        from harness.providers import openrouter

        try:
            doc = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            return None
        if openrouter.asks_search(doc):
            found.append("web_search")
    return found


# One request the proxy saw, as written to proxy.jsonl (call_line). Filled in as the
# request is handled; recorded once by ProxyState.record.
@dataclass
class CallRecord:

    grant_id: str
    role: str
    builder_id: str | None
    provider: str
    route: str
    status: int
    tokens: int = 0
    reason: str = ""
    # The request's id in requests.jsonl, the call it belongs to, the model it
    # named, its token counts by category, and their calculated cost at the
    # run's pinned prices (None when there was no answer to count).
    request_id: str = ""
    call_id: str = ""
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    calculated_usd: float | None = None
    # What was reserved for it before it was sent, its worst case, and the
    # output limit it was forwarded with.
    reserved_usd: float | None = None
    forwarded_output: int = 0
    exceeded: bool = False
    # Whether what the provider did with it is unknown (an error that is not
    # a documented refusal, or an answer with no usage): it stays counted at
    # its reservation. And whether the answer stopped at its output limit.
    usage_unknown: bool = False
    truncated: bool = False
    # How the request is paid for: "api" (per token, against the run's
    # allowance) or "subscription" (a membership's usage; no dollars).
    billing: str = "api"
    # The model the answer says produced it, where the provider names one.
    answered_model: str = ""
    # The model family the request went to (providers.family_of), filled in when it is
    # recorded; "" when unknown. And the provider-hosted tools it asked for.
    family: str = ""
    hosted_tools: list[str] = field(default_factory=list)
    # The effective generation settings a Local model request was sent with: the sampling and
    # thinking fields present in the forwarded body ({} for every other connection, and when the
    # body is not JSON). ``set_by_panel`` names the fields the person's per-model Local settings
    # set (harness.providers.local_models), so the record shows what was applied and by whom.
    sampling: dict = field(default_factory=dict)
    # The web searches the provider ran for it, recorded on the run's search count
    # (harness.entries.search_service.settle_hosted; 0 for a request that asked for none).
    searches: int = 0
    # What an error answer was (harness.providers.limits), or None.
    failure: dict | None = None
    # How the answer said the model declined (wire.refusal: "refusal", "content_filter",
    # "sensitive"), or "" (harness.host.refusals reads it).
    refusal: str = ""
    # When the request's bytes were written upstream (``time.monotonic``, the
    # host's clock), under the lease on its connection's switch; None when it
    # was not sent. And whether the connection was turned off while it was
    # on its way: sent before the switch was acknowledged, answered after,
    # its answer kept (a request in flight is never recalled).
    sent_mono: float | None = None
    in_flight_when_turned_off: bool = False
    # The same for a connection disconnected (or signed out of) while the
    # request was on its way: sent before the disconnection was acknowledged.
    in_flight_when_disconnected: bool = False
    # The steering notes it carried (harness.entries.steering): each {"note_id", "by",
    # "again"} (again: a note an earlier request carried, put back where it was given); []
    # for most. And how long it took from its arrival to its record, in milliseconds.
    steering: list[dict] = field(default_factory=list)
    # The entry's own steps whose agent made it, by its instructions (harness.entries.signals ``asks``).
    own_steps: list[str] = field(default_factory=list)
    elapsed_ms: int = 0
    ts: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


# Error statuses the providers document as refusing a request before any
# model work (invalid, unauthorised, not found, too large, rate limited,
# overloaded): nothing was processed, so nothing is billed. Any other error
# may come after the work was done, and is not assumed to be free.
NOT_PROCESSED = frozenset({400, 401, 403, 404, 413, 422, 429, 529})


# Returns: Whether an answer stopped at its output limit (wire.truncated).
def truncated(provider: str, doc) -> bool:
    return wire.truncated(provider, doc)


# The proxy's shared state: the provider keys it holds, the minted grants, the call
# log, per-call failures and subscription counts, and the upstream sockets of requests
# in progress. One per Proxy, shared by every handler thread; _lock guards all of it: what is
# read and then written is done while it is held. Its rules are Rust
# (harness/platform/shared/native/src/runtime/proxy_state.rs):
#   steer, follow, cap         what a step gives its grants: its steering mailbox, the patterns of its own
#                              steps, its spending cap (max_usd dollars and max_requests requests over all of them
#                              together; None: no such bound, and None for both takes it away);
#   cap_refusal, cap_admit,    why a new request would pass its step's cap ("" when it would not); admitted, it counts
#   cap_release                until it is recorded or released, the check and the count in one step, so requests sent
#                              at once cannot pass the cap together;
#   cap_hold, cap_wait         the same for its dollars once the most it can cost is known (Ask::hold_caps): it is held
#                              at that, and waits while only what others are held at is in its way;
#   cap_join                   a paid search's own grant joins the cap of the step that asked, held at its estimate;
#   requests_on                how many requests grants carried (those refused are not counted);
#   mint                       a token for one LLM client: (token "hx-...", for the client; grant_id "grant-...", its
#                              public name). adapter is the route every request goes to ("" by its path), auth the
#                              call's dispatch_gate.Authorization, note where the client was made; entry_id names a
#                              catalog entry, whose grant alone may expire (ttl seconds), be re-hosted or make media,
#                              and whose hosted_tools are none unless named;
#   set_model, name_models, name_role_models, set_rehost, set_workdir, set_relay, set_client, extend, hold, revoke,
#   revoke_grant, refusal_of   what a live grant is given later (Grant says what each is), and its end: whether (or how
#                              many) live grants took it. name_models raises ValueError for a name that stands for
#                              another model than the run's, name_role_models for one the connection does not serve.
#                              A revoked grant is refused from its next request on; one already sent finishes.
#                              revoke_grant says what it carried ({"grant_id", "role", "entry_id", "requests",
#                              "expired"}), None for one unknown or already revoked;
#   note_failure, answered, failure_for, ended_failure
#                              the last classified failure of a call, and the one its latest request ended on (None
#                              once a later one was answered);
#   count_subscription_request, sent_on_plan, subscription_requests
#                              a call's requests on a plan: those tried (with HASKAP_PLAN_MAX_REQUESTS, None when it
#                              is no positive number), and those sent;
#   busy, opened, cut_upstream the requests in progress: a proxy that stops shuts the socket each waits on and waits
#                              for their records (returning how many are still busy);
#   record, record_sent, close_logs
#                              a finished request, kept in calls and appended to proxy.jsonl; one about to be sent,
#                              appended to requests.jsonl beside it and fsynced, so a request with no answer after a
#                              killed run is still on the record. A write that fails is ignored.
class ProxyState(_STATE.State):

    # Inputs: secrets_map maps key variable names to keys (copied); log_path is proxy.jsonl
    #   (None: nothing written); ledger is the run's budget ledger (None: requests are only
    #   recorded, nothing reserved); generations maps routes to the connection generation
    #   the keys were read under (default: credentials.generations_for).
    def __init__(
        self, secrets_map: dict[str, str], log_path: Path | None = None,
        *, run_id: str = "", ledger=None, generations: dict[str, int] | None = None,
    ):
        self._secrets = dict(secrets_map)
        # The connection generation each route's key was read under
        # (``credentials.generations_for``): every request carries it, with the
        # key's fingerprint, to the lease it is sent under, so a key from
        # before a Disconnect is never sent again (harness.runtime.switchgate).
        if generations is None:
            from harness.runtime import credentials

            generations = credentials.generations_for(self._secrets)
        self.generations = dict(generations)
        self._grants: dict[str, Grant] = {}
        # Each re-hosted entry grant's plan conversations, by grant id and by instructions
        # (harness.entries.rehost), oldest first.
        self.rehosted: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.calls: list[CallRecord] = []
        self.log_path = log_path
        self.run_id = run_id
        # The run's ledger, asked before each request is forwarded and told
        # what each one cost (harness.record.budget). None: requests are only
        # recorded.
        self.ledger = ledger
        # The last error answer each admitted call got, classified: what a
        # subscription role's caller reads to decide pause or fallback.
        self.failures: dict[str, Any] = {}
        # The same, only while the call's *latest* request is the one that
        # failed: a call whose later request was answered no longer ended on
        # that failure (``ended_failure``).
        self.last_failed: dict[str, Any] = {}
        # Connections disconnected while this proxy ran, with when: the key it
        # was started with for each is dropped, never used again by it (a
        # connection made again is used from the next run's proxy, or the
        # proxy of the run that resumes this one).
        self.dropped: dict[str, float] = {}
        # A running step's steering mailbox (harness.entries.steering.Mailbox) by each of its
        # grant ids: its notes go into that grant's requests.
        self.steering: dict[str, Any] = {}
        # Which own step a running entry's request is of, by each of its grants: [(step, the pattern of
        # its instructions)] (harness.entries.signals ``asks``).
        self.step_asks: dict[str, list] = {}

    # Returns: The re-hosted conversation of ``grant`` for request ``req``'s instructions
    #   (harness.entries.rehost.Request) and the folder its client works in (the one it says,
    #   rehost.works_in, else the grant's), made on its first request on the model its client
    #   asks for; past rehost.MAX_CONVERSATIONS for the grant, its oldest ends.
    def conversation(self, grant: Grant, req):
        from harness.entries import rehost

        ended = None
        at = rehost.works_in(req, grant.workplaces) or grant.workdir
        # (Two agents of one orchestrator may differ in nothing but their folder.)
        key = req.key if at == grant.workdir else f"{req.key} {at}"
        with self._lock:
            convs = self.rehosted.setdefault(grant.grant_id, {})
            conv = convs.get(key)
            if conv is None:
                conv = convs[key] = rehost.Conversation(grant.rehost, req.model, workspace=at)
                if len(convs) > rehost.MAX_CONVERSATIONS:
                    ended = convs.pop(next(iter(convs)))
        if ended is not None:
            ended.close()
        return conv

    # Returns: The key this proxy holds for the provider route (by the adapter's key
    #   variable, else KEY_ENV), or None; for a relayed plan (PLAN_RELAY) its current token.
    def upstream_key(self, provider: str) -> str | None:
        if provider in PLAN_RELAY:
            return plan_token(provider)
        a = providers.adapter(provider)
        return self._secrets.get(a.env if a is not None and a.env else KEY_ENV.get(provider, ""))

    # Returns: The region and account identifiers saved with key, the route's key
    #   (provider_keys.settings_for_value, bound to it by fingerprint); {} without an
    #   adapter, a key variable or a key.
    def settings_of(self, provider: str, key: str | None) -> dict:
        a = providers.adapter(provider)
        if a is None or not a.env or not key:
            return {}
        from harness.runtime import provider_keys

        return provider_keys.settings_for_value(a.env, key)

    # Returns: Whether this proxy holds a non-empty key for env_name.
    def has_key(self, env_name: str) -> bool:
        return bool(self._secrets.get(env_name))

    # Closes its logs too when the state is no longer referenced (a proxy never stopped).
    def __del__(self) -> None:
        if getattr(self, "_lock", None) is not None:
            self.close_logs()


REQUESTS_FILE = "requests.jsonl"


# Returns: The proxy.jsonl row for call: the artifact envelope (ts, run_id), then the
#   record's fields. One function, so the post-run check reads the file's shape.
def call_line(call: CallRecord, run_id: str) -> dict[str, Any]:
    return _STATE.call_line(call, run_id)


# Merges consecutive Responses API function_call_output items with the same call_id
# into one item whose output is the list of their input_text and input_image parts, in
# order (the SDK writes one item per part; the API documents one item per call, for
# example a browser role's text and screenshot).
# Returns: Whether anything changed.
# Side effects: Replaces doc["input"] when something was merged; the merged item's
#   output is modified in place.
def one_output_per_call(doc: Any) -> bool:
    return _RULES.one_output_per_call(doc)


# Returns: ``body`` with its model read as the run's when it names it by one of the names
#   ``grant``'s entry was given for it (Grant.model_names); ``body`` unchanged otherwise.
def _named_model(grant: Grant, body: bytes) -> bytes:
    roles = getattr(grant, "role_models", None) or {}
    if (not grant.model_names and not roles) or not body:
        return body
    return _RULES.named_model(body, {**grant.model_names, **roles})


# Returns: The model a request ``body`` names, as adapter ``a``'s ("<serves>/<model>"), or ""
#   when it names none or is not JSON.
def _model_named(a, body: bytes) -> str:
    return _RULES.model_named(body or b"{}", getattr(a, "serves", "") or "")


# Returns: ``model``'s output limit on connection ``route_id`` as Haskap uses it
#   (capabilities.capability: the provider's report for the account, Haskap's notes,
#   models.dev), or None when none is known or it cannot be read.
def _model_output_limit(route_id: str, model: str) -> int | None:
    try:
        from harness.catalog import capabilities

        c = capabilities.capability(route_id, model) if route_id and model else None
    except Exception:  # noqa: BLE001 - unknown here: the default applies
        return None
    return c.max_output if c is not None and c.max_output else None


# Returns: Chat Completions ``body`` with one system message, first (Adapter.one_system_message):
#   its leading system and developer messages joined into one system message (their text in
#   order, a blank line between), and any later one a user message in its place, its content
#   unchanged; unchanged when it already has at most one system message, first, or is not
#   JSON. (Qwen3.5's template knows no developer role: vLLM, which passes the role on, would
#   refuse one; llama.cpp renames it itself.)
def _one_system_message(body: bytes) -> bytes:
    return _RULES.one_system_message(body)


# Returns: Chat Completions ``body`` with its thinking capped in ``field``: at half its output
#   limit (max_tokens, else max_completion_tokens), so the model's answer has room; with no
#   limit of its own, at an eighth of the model's ``window`` (a small model can otherwise think
#   until its window is full: PaperQA's one request, half an hour, live 2026-11-23). Unchanged
#   without a field, without a limit or a known window, when it sets a reasoning control of its
#   own, or when it is not JSON.
def _thinking_capped(body: bytes, field: str, window: int = 0) -> bytes:
    return _RULES.thinking_capped(body, field, window)


# Returns: Chat Completions ``body`` with the person's per-model Local generation settings written
#   in, each set field in the wire name its runtime reads (harness.providers.local_models), and
#   the set of field ids they set. A set field OVERRIDES what the calling agent put there; a field
#   left on Auto is not touched, so Auto is exactly today's behaviour (the thinking guard still
#   runs below). Thinking: a token budget goes in the runtime's budget field; Off sets
#   ``enable_thinking`` false where the runtime allows. Only called for the Local connection, so a
#   person's settings never reach any other connection. Unchanged when the body is not JSON.
def _local_sampling(body: bytes) -> tuple[bytes, set[str]]:
    return _RULES.local_sampling(body)


# Returns: What a Local request was effectively sent with, for its proxy.jsonl record: the sampling
#   and thinking fields present in the final ``body`` (the person's, the caller's, and the thinking
#   guard's alike), with ``set_by_panel`` naming the fields the person's Local settings set. {} when
#   the body carries none, or is not JSON.
def _sampling_record(body: bytes, set_by_panel: set[str]) -> dict:
    return _RULES.sampling_record(body, list(set_by_panel))


# A request body without the top-level fields `names` (a provider's undocumented ones,
# Adapter.undocumented_fields), re-encoded only when one was there.
# Returns: the body unchanged when it is not a JSON object or holds none of them.
def _without_fields(body: bytes, names: tuple[str, ...]) -> bytes:
    return _RULES.without_fields(body, list(names))


# Decides whether a request asks for a streamed answer and adjusts its body.
# Inputs: ask_usage is False for a provider that reports stream usage unasked;
#   tool_stream is True for a provider that documents tool_stream (Z.ai).
# Returns: (False, body unchanged) when the body is not JSON or does not ask to stream;
#   else (True, body), re-encoded only when changed: a Chat Completions request is made
#   to report usage in its last chunk (wire.ask_for_stream_usage) when ask_usage, the
#   client's stream_options is dropped when not, and tool_stream is set on a request
#   with tools that does not set it.
def _stream_request(protocol: str, body: bytes, ask_usage: bool = True,
                    tool_stream: bool = False) -> tuple[bool, bytes]:
    return _RULES.stream_request(protocol, body, ask_usage, tool_stream)


# Returns: body with one_output_per_call applied and re-encoded; unchanged when it is
#   not JSON or nothing was merged.
def _documented_tool_outputs(body: bytes) -> bytes:
    return _RULES.documented_tool_outputs(body)


# The proxy's request handler; state is set per Proxy by a subclass (Proxy.__init__). What it does
# with each request is Rust (harness/platform/shared/native/src/runtime/proxy_request.rs), which
# calls back by name what a stand-in may take the place of: _forward, ProxyState's methods and this
# module's names. A method other than POST, GET and DELETE gets BaseHTTPRequestHandler's 501,
# unrecorded.
class _Handler(BaseHTTPRequestHandler):
    state: ProxyState = None  # type: ignore[assignment]

    # Silences the per-request log BaseHTTPRequestHandler writes to stderr.
    def log_message(self, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        _REQUEST.post(self)

    def do_GET(self) -> None:
        _REQUEST.get(self)

    def do_DELETE(self) -> None:
        _REQUEST.delete(self)

    # Records call with status and reason, then answers the client with that status and a
    # JSON error. The record is written first; a client that has gone is told nothing.
    def _reject(self, status: int, reason: str, call: CallRecord) -> None:
        _REQUEST.reject(self, status, reason, call)

    # Answers a request the dispatch decision refused: not sent. A connection turned off or
    # disconnected, or the decision's own reason, is noted as the call's failure; the client gets 403.
    def _refused(self, a, grant: Grant, call: CallRecord, decision) -> None:
        _REQUEST.refused(self, a, grant, call, decision)

    # Waits while ``grant`` is held (its entry paused), at most HOLD_MAX_S.
    # Returns: Why the request is refused after all ("" when it may go on).
    def _wait_while_held(self, grant: Grant) -> str:
        return _REQUEST.wait_while_held(self.state, grant)

    # Notes on ``call`` which of its entry's own steps the request (``said``: read, or its body) is of.
    def _follow(self, grant: Grant, call: CallRecord, protocol: str, said) -> None:
        _REQUEST.follow(self.state, grant, call, protocol, said)

    # Returns: Why a request on ``grant`` that waits for room under a spending cap (its step's, or the
    #   day's on keys) is not to be sent any more: its run ended, its grant did, or its client left. "" when
    #   it may go on; not before its entry does, where that is paused.
    def _given_up(self, grant: Grant) -> str:
        while True:
            if self.state.stopping:
                return "the run ended; not sent"
            why = self.state.refusal_of(grant)
            if why:
                return why
            if not grant.held:
                return "its client left before it was sent" if _left(self.connection) else ""
            time.sleep(HOLD_POLL_S)

    # Returns: The hx- token from Authorization: Bearer, x-api-key, x-goog-api-key or a key= query, or None.
    def _presented_token(self) -> str | None:
        return _REQUEST.presented_token(self)

    # Sends a request upstream with the route's credential (proxy_send.rs: ``named`` holds what
    # differs from a model's request read whole).
    # Returns: (status, body bytes or, for a 200 text/event-stream answer to a streamed
    #   request, the open response, headers or None).
    # Errors: switchgate.Refused (TurnedOff, Disconnected) or switchgate.Unknown through
    #   the lease, before a byte of the request is written; URLError, OSError or
    #   HTTPException through urllib when no answer arrives.
    def _forward(self, provider: str, key: str, body: bytes, **named: Any) -> tuple[int, Any, Any]:
        return _REQUEST.forward(self, provider, key, body, named)

    # Answers OpenAI's Realtime API (a websocket upgrade of GET /v1/realtime?model=...) on a grant
    # on the OpenAI connection (a tool route's or an intercepted api.openai.com's, or the run's
    # own): refused unsent without an OpenAI key, while the connection may not send, or for a
    # model with no pinned price; else a websocket of its own to OpenAI with the key (never the
    # grant), and the session passed on both ways, each response counted, reserved before it
    # runs and charged from its usage (harness.runtime.realtime.Meter), each recorded. A response
    # that cannot be reserved is not let run: the client is told why in an error event.
    def _realtime(self) -> None:
        with contextlib.ExitStack() as after:
            self._session(after)

    # _realtime's session. ``after`` is given what is to be done when it ends.
    def _session(self, after: contextlib.ExitStack) -> None:
        import socket
        import ssl

        from harness.paths import is_loopback, local_only
        from harness.runtime import dispatch_gate, key_spend_cap, switchgate
        from harness.runtime import realtime as rt
        from harness.subscription import request_limit

        route = self.path.split("?", 1)[0]
        token = self._presented_token()
        grant = self.state.grant_for(token) if token else None
        query = dict(urllib.parse.parse_qsl(self.path.split("?", 1)[1])) if "?" in self.path \
            else {}
        model = str(query.get("model") or "")
        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider="openai", route=route, status=0, model=f"openai/{model}")
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        if grant.adapter != "openai":
            return self._reject(403, "OpenAI's Realtime API is reached on an OpenAI grant (a "
                                     "tool route to OpenAI, or its intercepted address); not "
                                     "sent", call)
        after.callback(self.state.cap_release, call)
        refusal = self.state.refusal_of(grant) or self.state.cap_admit(grant, call)
        if refusal:
            return self._reject(403, refusal, call)
        try:
            decision = dispatch_gate.decide("openai", purpose=dispatch_gate.MODEL,
                                            auth=grant.auth, mode="client")
        except switchgate.Unknown as exc:
            return self._reject(503, f"{exc}; not sent", call)
        if not decision.ok:
            return self._refused(providers.adapter("openai"), grant, call, decision)
        key = self.state.upstream_key("openai")
        if not key or "openai" in self.state.dropped:
            return self._reject(403, rt.CONNECT, call)
        price = rt.price_of(model)
        if price is None:
            return self._reject(400, f"no price is pinned for the Realtime model {model or '(none)'}"
                                     ", so its cost cannot be bounded; not sent", call)
        client_key = str(self.headers.get("Sec-WebSocket-Key") or "")
        if not client_key:
            return self._reject(400, "the websocket request has no Sec-WebSocket-Key", call)
        # OpenAI's own websocket, with the key.
        a = providers.adapter("openai")
        base = UPSTREAM.get("openai") or (a.endpoint("") if a is not None else "")
        u = urllib.parse.urlsplit(base)
        if local_only() and not is_loopback(base):
            return self._reject(403, "this instance only reaches local stand-ins; not sent", call)
        secure = u.scheme == "https"
        host, port = u.hostname or "", u.port or (443 if secure else 80)
        path = u.path.rstrip("/") + "/realtime?" + urllib.parse.urlencode({"model": model})
        try:
            up = socket.create_connection((host, port), timeout=30)
            if secure:
                up = ssl.create_default_context().wrap_socket(up, server_hostname=host)
            ukey = rt.new_key()
            head = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                    f"Connection: Upgrade\r\nSec-WebSocket-Key: {ukey}\r\n"
                    f"Sec-WebSocket-Version: 13\r\nAuthorization: Bearer {key}\r\n"
                    f"User-Agent: {wire.user_agent()}\r\n\r\n")
            up.sendall(head.encode())
            uf = up.makefile("rb")
            status_line = uf.readline(65536).decode("latin-1")
            fields = {}
            while True:
                ln = uf.readline(65536).decode("latin-1").strip()
                if not ln:
                    break
                k, _, v = ln.partition(":")
                fields[k.strip().lower()] = v.strip()
        except (OSError, ssl.SSLError) as exc:
            return self._reject(502, f"upstream unreachable: {exc}", call)
        code = int((status_line.split(" ") + ["0", "0"])[1] or 0)
        if code != 101 or fields.get("sec-websocket-accept") != rt.accept_key(ukey):
            with contextlib.suppress(OSError):
                up.close()
            return self._reject(502 if code in (0, 101) else code,
                                f"OpenAI refused the Realtime session (HTTP {code})", call)
        # The client's side: upgraded, with no extension, its "realtime" subprotocol when it
        # offered one (never one that carries a key).
        offered = [p.strip() for p in str(self.headers.get("Sec-WebSocket-Protocol") or "")
                   .split(",") if p.strip() and not p.strip().startswith("openai-insecure")]
        # A session may be quiet for a while: no read timeout from here on.
        up.settimeout(None)
        # (In HTTP/1.1, as a websocket's upgrade is answered, whatever this server's own
        # version.)
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                          "Connection: Upgrade\r\nSec-WebSocket-Accept: "
                          f"{rt.accept_key(client_key)}\r\n"
                          + (f"Sec-WebSocket-Protocol: {offered[0]}\r\n" if offered else "")
                          + "\r\n").encode("latin-1"))
        self.wfile.flush()
        self.close_connection = True
        meter = rt.Meter(model, price)
        lock = threading.Lock()
        ledger = self.state.ledger
        pending: list[dict] = []        # responses reserved, in order, until each is done
        by_id: dict[str, dict] = {}
        closed = threading.Event()

        def to_client(op: int, data: bytes) -> None:
            with lock, contextlib.suppress(OSError):
                self.connection.sendall(rt.frame(op, data, mask=False))

        def to_up(op: int, data: bytes) -> None:
            with contextlib.suppress(OSError):
                up.sendall(rt.frame(op, data, mask=True))

        def tell(words: str) -> None:
            to_client(rt.TEXT, json.dumps({"type": "error", "error": {
                "type": "haskap_refused", "message": words}}).encode())

        # ``waits``: whether it may wait for room under the day's cap (one that runs already cannot).
        def reserve(out: int, waits: bool = True) -> tuple[dict | None, str]:
            rid = "req-" + secrets.token_hex(6)
            why = request_limit.take_one(rid, note=grant.note)
            if why:
                return None, why
            worst = meter.worst(out)
            held, why = key_spend_cap.hold(worst, False, lambda: self._given_up(grant) or (
                "the session ended" if closed.is_set() else "" if waits else
                "what other requests may still cost leaves no room under the spending cap for "
                "pay-per-use keys"))
            reserved = worst
            if not why and ledger is not None:
                _l, reserved, why, _w = ledger.reserve_request(
                    call_id=grant.call_id, request_id=rid, input_usd=worst, output_rate=0.0,
                    requested=1, minimum=1)
            if why:
                key_spend_cap.settle(held, 0.0)
                request_limit.untake(rid)
                if ledger is not None:
                    ledger.refuse(grant.call_id, why)
                return None, why
            # (However the session ends; one that was settled stays so.)
            after.callback(key_spend_cap.settle, held, 0.0)
            self.state.record_sent({
                "request_id": rid, "call_id": grant.call_id, "grant_id": grant.grant_id,
                "role": grant.role, "provider": "openai", "model": call.model,
                "kind": "realtime", "forwarded_output": out,
                "bound_usd": round(reserved, 6), "refused": ""})
            return {"rid": rid, "reserved": reserved, "held": held, "t0": time.monotonic()}, ""

        def settle(r: dict, usage: dict | None, status: int = 200, why: str = "") -> None:
            spent = meter.done(usage) if usage is not None else None
            rec = CallRecord(grant_id=grant.grant_id, role=grant.role,
                             builder_id=grant.builder_id, provider="openai", route=route,
                             status=status, model=call.model, call_id=grant.call_id,
                             request_id=r["rid"], billing="api", reason=why)
            rec._t0 = r["t0"]  # type: ignore[attr-defined]
            rec.reserved_usd = round(r["reserved"], 6)
            if usage is not None:
                rec.usage = {"prompt": int(usage.get("input_tokens") or 0), "cache_read": 0,
                             "cache_write": 0, "output": int(usage.get("output_tokens") or 0)}
                rec.calculated_usd = round(spent, 6)
                rec.exceeded = spent > r["reserved"] + 1e-9
            else:
                rec.usage_unknown = True
            if ledger is not None:
                ledger.request_done(grant.call_id, r["rid"], spent, grant.role, call.model)
            key_spend_cap.settle(r["held"], spent if spent is not None else r["reserved"])
            self.state.record(rec)

        def from_client() -> None:
            try:
                while not closed.is_set():
                    op, data = rt.read_message(self.rfile)
                    if op == rt.CLOSE:
                        to_up(rt.CLOSE, data)
                        break
                    if op == rt.PING:
                        to_client(rt.PONG, data)
                        continue
                    if op == rt.TEXT:
                        try:
                            doc = json.loads(data)
                        except (ValueError, RecursionError):
                            doc = None
                        if isinstance(doc, dict):
                            out = meter.client(doc)
                            if doc.get("type") == "response.create":
                                r, why = reserve(out)
                                if r is None:
                                    tell(f"{why}; the response was not started")
                                    continue
                                with lock:
                                    pending.append(r)
                            data = json.dumps(doc).encode()
                    to_up(op, data)
            except (EOFError, OSError, rt.FrameError, ValueError):
                pass
            finally:
                closed.set()
                with contextlib.suppress(OSError):
                    up.shutdown(socket.SHUT_RDWR)

        reader = threading.Thread(target=from_client, daemon=True)
        reader.start()
        try:
            while not closed.is_set():
                op, data = rt.read_message(uf)
                if op == rt.PING:
                    to_up(rt.PONG, data)
                    continue
                if op == rt.TEXT:
                    try:
                        doc = json.loads(data)
                    except ValueError:
                        doc = None
                    kind = doc.get("type") if isinstance(doc, dict) else None
                    resp = doc.get("response") if isinstance(doc, dict) and isinstance(
                        doc.get("response"), dict) else {}
                    rid = str(resp.get("id") or "")
                    if kind == "response.created":
                        with lock:
                            r = pending.pop(0) if pending else None
                        if r is None:
                            # Started by the server itself (its turn detection): reserved now,
                            # or cancelled.
                            r, why = reserve(meter.max_out, waits=False)
                            if r is None:
                                to_up(rt.TEXT, json.dumps({"type": "response.cancel",
                                                           "response_id": rid}).encode())
                                tell(f"{why}; the response was cancelled")
                        if r is not None:
                            by_id[rid] = r
                    elif kind == "response.done" and rid in by_id:
                        usage = resp.get("usage") if isinstance(resp.get("usage"), dict) \
                            else None
                        settle(by_id.pop(rid), usage)
                to_client(op, data)
                if op == rt.CLOSE:
                    break
        except (EOFError, OSError, rt.FrameError, ValueError):
            pass
        finally:
            closed.set()
            for s in (up, self.connection):
                with contextlib.suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)
            reader.join(timeout=5)
            with contextlib.suppress(OSError):
                up.close()
            # Responses reserved and not done: what OpenAI billed is unknown, so each keeps its
            # reservation.
            with lock:
                left = list(by_id.values()) + pending
            for r in left:
                settle(r, None, status=499, why="the session ended before the response was done")


# Returns: Whether the client on ``conn`` has closed its side (away from Linux, only once nothing of it
#   is left to read).
def _left(conn) -> bool:
    import select
    import socket

    try:
        if hasattr(select, "poll"):
            poll, gone = select.poll(), getattr(select, "POLLRDHUP", 0)
            poll.register(conn, select.POLLIN | gone)
            said = poll.poll(0)
            if said and said[0][1] & (gone | select.POLLHUP | select.POLLERR):
                return True
        else:
            said = select.select([conn], [], [], 0)[0]
        return bool(said) and not conn.recv(1, socket.MSG_PEEK)
    except (OSError, ValueError):
        return True


# Ends a request waiting on a provider: shuts its socket down, so the thread reading it
# sees the connection end. Not closed, since that thread owns the socket, except on Windows,
# where a shutdown wakes no read already waiting and only closing the socket's handle ends it:
# the handle is taken from the socket object first (its reader's file keeps the object open,
# so the object's own close would wait for it), so the reading thread gets an error at once
# and nothing closes that handle again.
def _cut(sock) -> None:
    import socket

    with contextlib.suppress(OSError):
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    if sys.platform == "win32":
        with contextlib.suppress(OSError, ValueError):
            fd = socket.socket.detach(sock)
            if fd >= 0:
                socket.close(fd)


# When this thread's request was written upstream (``time.monotonic``), for
# its record: a request written before a switch was acknowledged is one that
# was on its way, never a new one.
_dispatched = threading.local()


# switchgate.lease for one request, noting in _dispatched.at when it was written.
# Errors: Through switchgate.lease: TurnedOff, Disconnected, Refused or Unknown before
#   the body runs.
@contextmanager
def _dispatch_lease(route: str, *, generation: int | None = None, fingerprint: str | None = None,
                    purpose: str = "", auth=None, mode: str = ""):
    from harness.runtime import switchgate

    with switchgate.lease(route, generation=generation, fingerprint=fingerprint,
                          purpose=purpose, auth=auth, mode=mode):
        yield
        _dispatched.at = time.monotonic()


# Mixin for http.client connections: connects first (no request yet), then writes the
# request inside the lease _haskap_lease gives, so the switch is read as the bytes go.
class _Leased:

    # Connects if needed, then sends the request inside the lease (or without one when
    # _haskap_lease is None).
    # Errors: Through the lease, before anything of the request is written.
    def request(self, *a, **kw):
        if self.sock is None:
            self.connect()
        lease = getattr(self, "_haskap_lease", None)
        if lease is None:
            return super().request(*a, **kw)
        with lease():
            return super().request(*a, **kw)


# HTTP connection that tells the proxy state the socket its request goes out on.
class _TrackedConnection(_Leased, http.client.HTTPConnection):

    # Stores the proxy state and the lease factory beside http.client's own arguments.
    def __init__(self, *a, state: ProxyState, lease=None, **kw) -> None:
        super().__init__(*a, **kw)
        self._haskap_state = state
        self._haskap_lease = lease

    # Connects, then registers the socket (ProxyState.opened; cut at once when stopping).
    def connect(self) -> None:
        super().connect()
        self._haskap_state.opened(self.sock)


# The HTTPS counterpart of _TrackedConnection.
class _TrackedTLSConnection(_Leased, http.client.HTTPSConnection):

    # Stores the proxy state and the lease factory beside http.client's own arguments.
    def __init__(self, *a, state: ProxyState, lease=None, **kw) -> None:
        super().__init__(*a, **kw)
        self._haskap_state = state
        self._haskap_lease = lease

    # Connects (TLS included), then registers the socket (ProxyState.opened).
    def connect(self) -> None:
        super().connect()
        self._haskap_state.opened(self.sock)


# urllib HTTP handler that opens _TrackedConnection with the given state and lease.
class _TrackedHTTP(urllib.request.HTTPHandler):
    # Stores the proxy state (or _Untracked) and the lease factory.
    def __init__(self, state: ProxyState, lease=None) -> None:
        super().__init__()
        self._haskap_state = state
        self._haskap_lease = lease

    # Opens req on a _TrackedConnection.
    def http_open(self, req):
        return self.do_open(functools.partial(_TrackedConnection, state=self._haskap_state,
                                              lease=self._haskap_lease), req)


# How long the certificates this computer trusts are taken as they were last read, in seconds. Reading them takes most
# of a request's time (some hundred certificates, 9 ms on a fast computer) and half a megabyte while it is open.
TLS_SECONDS = 300.0
_TLS: list = []


# Returns: urllib's own TLS context (its default verification), one for the requests of the next TLS_SECONDS; a new one
#   at once where the environment names other certificates.
def tls_context():
    trusts = (os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR"))
    made = next(iter(_TLS), None)
    if made is None or made[0] != trusts or time.monotonic() - made[1] > TLS_SECONDS:
        made = (trusts, time.monotonic(), urllib.request.HTTPSHandler()._context)
        _TLS[:] = [made]
    return made[2]


# urllib HTTPS handler that opens _TrackedTLSConnection with the given state and lease,
# using the handler's TLS context (urllib's default verification: tls_context).
class _TrackedHTTPS(urllib.request.HTTPSHandler):
    # Stores the proxy state (or _Untracked) and the lease factory.
    def __init__(self, state: ProxyState, lease=None) -> None:
        super().__init__(context=tls_context())
        self._haskap_state = state
        self._haskap_lease = lease

    # Opens req on a _TrackedTLSConnection.
    def https_open(self, req):
        return self.do_open(functools.partial(_TrackedTLSConnection, state=self._haskap_state,
                                              lease=self._haskap_lease),
                            req, context=self._context)


# ThreadingHTTPServer whose request threads are kept so Proxy.stop can wait for them.
class _Server(ThreadingHTTPServer):
    # Many requests at once (a lead's helpers, a burst of tool turns) wait to
    # be accepted instead of being reset at the default backlog of 5.
    request_queue_size = 128

    # Starts each request in a daemon thread (a stuck one never holds the process
    # open) and keeps it, finished ones pruned, so Proxy.stop can wait for them to
    # end, not only for their requests to be recorded: the standard server neither
    # keeps nor joins daemon threads.
    def process_request(self, request, client_address):
        t = threading.Thread(target=self.process_request_thread,
                             args=(request, client_address), daemon=True)
        with _THREADS_LOCK:
            live = [x for x in getattr(self, "_request_threads", ()) if x.is_alive()]
            self._request_threads = [*live, t]
        t.start()

    # Ends a request's connection as the standard server does (its sending side shut, then
    # closed), but first reads what the client is still sending (_linger): a request refused
    # before its body was read (_reject: refused unread) would otherwise be closed with that
    # body still coming, and the system then resets the connection, which on Windows throws
    # away the answer the client has not yet read.
    def shutdown_request(self, request):
        try:
            request.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        else:
            _linger(request)
        self.close_request(request)

    # Waits until deadline (time.monotonic()) for the kept request threads to end.
    # Returns: How many are still alive.
    def join_requests(self, deadline: float) -> int:
        with _THREADS_LOCK:
            threads = list(getattr(self, "_request_threads", ()))
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
        return sum(1 for t in threads if t.is_alive())


_THREADS_LOCK = threading.Lock()

# How long, and how much, a closing connection reads of what its client is still sending.
LINGER_SECONDS = 1.0
LINGER_BYTES = 1 << 20


# Reads and drops what the client of ``conn`` (its sending side shut) is still sending, until it
# closes its side, LINGER_SECONDS have passed or LINGER_BYTES were read, whichever comes first.
def _linger(conn) -> None:
    deadline = time.monotonic() + LINGER_SECONDS
    left = LINGER_BYTES
    try:
        while left > 0:
            wait = deadline - time.monotonic()
            if wait <= 0:
                return
            conn.settimeout(wait)
            got = conn.recv(min(65536, left))
            if not got:
                return
            left -= len(got)
    except OSError:
        return


# How long a stopping proxy waits for the requests it ended to be recorded.
STOP_SECONDS = 10.0


# A running model-call proxy on 127.0.0.1 (an ephemeral port): base_url is what a
# ModelSpec points at. Created stopped; start() serves it in a daemon thread and watches
# for disconnections; stop() (or leaving the with block) ends it.
class Proxy:

    # Builds the state and the server bound to 127.0.0.1:0; does not start serving.
    # Inputs: As ProxyState.
    def __init__(
        self, secrets_map: dict[str, str], log_path: Path | None = None,
        *, run_id: str = "", ledger=None, generations: dict[str, int] | None = None,
    ):
        self.state = ProxyState(secrets_map, log_path, run_id=run_id, ledger=ledger,
                                generations=generations)
        handler = type("Handler", (_Handler,), {"state": self.state})
        # (Its own address, for a paid search Haskap sends through it: key_search.)
        native_port = 0
        if sys.platform == "darwin" and os.environ.get("HASKAP_MACOS_OUTER_PROOF"):
            native_port = int(os.environ.get("HASKAP_NATIVE_MODEL_PROXY_PORT", "0"))
            if not 1 <= native_port <= 65535:
                raise ValueError("the native model proxy has no exact listener grant")
        self._server = _Server(("127.0.0.1", native_port), handler)
        self.state.base_url = self.base_url
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)

    # Starts watching disconnections (switchgate.watch, which also drops at once the keys
    # of routes already disconnected) and starts serving.
    # Returns: self.
    def start(self) -> Self:
        # It holds keys: a connection disconnected while it runs (or before it
        # started, from an older copy) has its key dropped here before the
        # disconnection is acknowledged (harness.runtime.switchgate).
        from harness.runtime import switchgate

        self._unwatch = switchgate.watch(self.state.drop_route)
        self._thread.start()
        return self

    # Stops the proxy: no new request is taken, the requests still waiting on a provider
    # are cut and recorded as unanswered (their reservations stay counted), and the request
    # threads are waited for, within about STOP_SECONDS, so nothing reaches the run's call
    # log after the run ends.
    # Side effects: Stops watching disconnections; shuts down and closes the server.
    def stop(self) -> None:
        unwatch = getattr(self, "_unwatch", None)
        if unwatch is not None:
            unwatch()
        deadline = time.monotonic() + STOP_SECONDS
        self._server.shutdown()
        self.state.cut_upstream(STOP_SECONDS)
        self._server.server_close()
        # Recorded is not ended: each request's thread still closes its own
        # connection. Within the same bound, none outlives the stop.
        self._server.join_requests(deadline)
        self.state.close_logs()

    # Returns: The proxy's http://127.0.0.1:PORT URL.
    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    # Starts the proxy. Returns: self.
    def __enter__(self) -> Self:
        return self.start()

    # Stops the proxy.
    def __exit__(self, *exc: object) -> None:
        self.stop()


# The proxy model calls in this context go through, or None to call providers
# directly (the path offline tests use).
#
# A context variable rather than a module global. The UI server is threaded and
# advances two sessions at once; with a global, the second turn to start would
# replace the first's proxy mid-flight, so the first turn's calls would be
# minted against a proxy that then stopped, and logged in the other run's
# directory.
# `asyncio.run` and `gather` copy the context into the tasks they start, so a
# proxy installed before a run reaches every role that run makes.
_PROXY: ContextVar[Proxy | None] = ContextVar("harness_proxy", default=None)


# Starts one run's model-call egress proxy: the one place a Proxy holding this process's
# credentials is made, holding a copy of its credential store
# (credentials._SECRETS) and logging to runs_root/run_id/proxy.jsonl. The caller stops it.
# Used by egress (below) and harness.haskap_agents.gateway (a planning conversation's proxy,
# which lives as long as its session, across calls).
# Returns: The started Proxy.
def start_egress(*, runs_root: Path, run_id: str, ledger=None) -> Proxy:
    from harness.runtime.credentials import _SECRETS

    return Proxy(
        dict(_SECRETS),
        log_path=Path(runs_root).resolve() / run_id / "proxy.jsonl",
        run_id=run_id, ledger=ledger,
    ).start()


# Runs one run's model-call egress: start_egress's proxy, installed in _PROXY for every
# model call made in this context, and stopped on the way out.
# Returns: Yields the started Proxy.
@contextmanager
def egress(*, runs_root: Path, run_id: str, ledger=None) -> Iterator[Proxy]:
    proxy = start_egress(runs_root=runs_root, run_id=run_id, ledger=ledger)
    token = _PROXY.set(proxy)
    try:
        yield proxy
    finally:
        _PROXY.reset(token)
        proxy.stop()
