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
# own events (_Handler._relay), reserved and limited before it is sent like a whole one.
# Tokens are minted per LLM client (ProxyState.mint). Each carries a
# public grant_id written to the proxy log and returned to the caller for the role's
# record; the token stays in this process. The grant map lives in memory and dies with
# the proxy.

from __future__ import annotations

import contextlib
import functools
import http.client
import json
import os
import re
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
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self

from harness import providers
from harness.paths import env
from harness.providers import limits, wire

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
# against the requests its pinned CLI makes (AARDVARK_PATHS: cloud-publish.ts,
# external-findings-publish.ts, private-finding-import.ts), sent with the person's ChatGPT
# access token (plan_token, renewed when due) and account id in place of the grant, and
# recorded (_aardvark). AARDVARK_UPSTREAM is a dict entry so a stand-in can take its place.
AARDVARK_ROUTE = "/aardvark"
AARDVARK_UPSTREAM = {"aardvark": "https://chatgpt.com/backend-api/aardvark"}
AARDVARK_ENTRIES = frozenset({"codex-security"})
_SEG = r"[^/?#]+"
AARDVARK_PATHS = tuple((m, re.compile(p)) for m, p in (
    ("POST", r"/cli/findings"),
    ("GET", r"/external/repositories"),
    ("GET", (rf"/external(?:/v2)?/repository_connectors/{_SEG}/repositories/{_SEG}"
             rf"/source_reports(?:/{_SEG})?")),
    ("POST", r"/external(?:/v2)?/finding_imports"),
    ("GET", r"/finding-imports/context"),
    ("POST", r"/finding-imports/files"),
    ("GET", rf"/finding-imports/file-requests/{_SEG}"),
    ("POST", r"/finding-imports/jobs"),
    ("GET", rf"/finding-imports/jobs/{_SEG}")))
AARDVARK_CONNECT = ("Codex Security's Cloud uses your ChatGPT plan: connect it (Sign in with "
                    "ChatGPT in Settings, Models), then run it again; not sent")
# ChatGPT's Apps connector server (Codex's codex_apps MCP server, codex-rs/codex-mcp
# codex_apps_mcp_url_for_base_url: <chatgpt_base_url>/ps/mcp, Streamable HTTP), which Codex
# Security's $cloud-findings skill reads Codex Security Cloud through (its
# connector_openai_defense_factory's defense_factory_* tools): re-hosted here for that entry
# alone, the pinned Codex given APPS_ROUTE as its chatgpt_base_url and the run's grant as its
# connectors token (adapters/codex_security_adapter). Only the JSON-RPC of an MCP session
# (APPS_METHODS) passes, and of the connectors' tools only the reads that skill uses
# (APPS_TOOLS): a tools/list answer keeps those alone, a call of any other is refused unsent.
# Sent with the person's ChatGPT token and account id, each recorded (_apps).
APPS_ROUTE = "/chatgpt-apps/backend-api"
APPS_UPSTREAM = {"apps": "https://chatgpt.com/backend-api"}
APPS_CONNECTOR = "connector_openai_defense_factory"
APPS_TOOLS = frozenset(f"defense_factory_{t}" for t in (
    "bootstrap", "github_search", "github_repositories", "github_get",
    "workflow_repositories", "findings_list", "findings_get", "findings_evidence_read",
    "workflow_get", "workflow_output", "workflow_artifact_read", "scan_history",
    "workflow_list", "monitoring_scan_get"))
APPS_METHODS = frozenset({"initialize", "notifications/initialized", "notifications/cancelled",
                          "ping", "tools/list", "tools/call"})


# Returns: Why the JSON-RPC message ``doc`` may not go to ChatGPT's Apps server (APPS_METHODS,
#   APPS_TOOLS), or "" when it may.
def apps_refusal(doc) -> str:
    if not isinstance(doc, dict) or doc.get("jsonrpc") != "2.0":
        return "not one JSON-RPC message"
    method = doc.get("method")
    if method not in APPS_METHODS:
        return f"{method!r} is not part of an MCP session's reads"
    if method == "tools/call":
        params = doc.get("params") if isinstance(doc.get("params"), dict) else {}
        if params.get("name") not in APPS_TOOLS:
            return (f"the tool {params.get('name')!r} is not one of the Codex Security Cloud "
                    "reads its $cloud-findings skill makes")
    return ""


# Returns: ``doc`` (a JSON-RPC answer to tools/list) with only the tools of APPS_TOOLS from
#   APPS_CONNECTOR (or naming no connector); any other answer as it is.
def apps_filtered(doc):
    result = doc.get("result") if isinstance(doc, dict) else None
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
        return doc
    def ours(t) -> bool:
        meta = t.get("_meta") if isinstance(t.get("_meta"), dict) else {}
        return t.get("name") in APPS_TOOLS and meta.get("connector_id", APPS_CONNECTOR) \
            == APPS_CONNECTOR
    return {**doc, "result": {**result, "tools": [t for t in result["tools"]
                                                  if isinstance(t, dict) and ours(t)]}}


# Returns: A tools/list answer's body ``out`` (JSON, or server-sent events of ``kind``
#   text/event-stream) with each JSON-RPC message in it apps_filtered; a body it cannot read
#   is answered as an empty JSON-RPC error instead, so nothing unfiltered passes.
def _apps_listing(out: bytes, kind: str) -> bytes:
    error = json.dumps({"jsonrpc": "2.0", "id": None, "error": {
        "code": -32603, "message": "Haskap could not read the connectors' tool list"}}).encode()
    if "text/event-stream" not in kind:
        try:
            return json.dumps(apps_filtered(json.loads(out))).encode()
        except ValueError:
            return error
    events = []
    for ev in out.decode("utf-8", "replace").replace("\r\n", "\n").split("\n\n"):
        lines = ev.split("\n")
        data = "\n".join(ln[5:].lstrip(" ") for ln in lines if ln.startswith("data:"))
        if data:
            try:
                doc = apps_filtered(json.loads(data))
            except ValueError:
                return error
            lines = [ln for ln in lines if not ln.startswith("data:")] + [
                "data: " + json.dumps(doc)]
        events.append("\n".join(lines))
    return "\n\n".join(events).encode()


# Returns: Whether ``method`` on ``sub`` (a path below AARDVARK_ROUTE, its query apart) is one
#   of the requests Codex Security's Cloud publication makes (AARDVARK_PATHS); no segment may
#   be, or decode to, a dot segment or hold a slash.
def aardvark_allowed(method: str, sub: str) -> bool:
    for seg in sub.split("/")[1:]:
        plain = urllib.parse.unquote(seg)
        if plain in (".", "..") or "/" in plain or "\\" in plain:
            return False
    return any(m == method and p.fullmatch(sub) for m, p in AARDVARK_PATHS)
# The Local model connection (harness.providers.local_models): its address is the person's
# server, read from Settings at each request, or the server of the model Haskap runs, started
# on demand before the request is sent (harness.local_llm.server); its key is optional (never
# sent to a model Haskap runs); it is priced at $0.
LOCAL = "local"


# Returns: the request's Content-Length as a byte count: 0 when it is missing, not a number
#   or negative (a malformed request is read as having no body, not as a crash).
def _content_length(headers) -> int:
    try:
        return max(0, int(headers.get("Content-Length") or 0))
    except ValueError:
        return 0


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


# Returns: The plans re-hosting serves (harness.entries.rehost.PLANS).
def _rehost_plans() -> dict:
    from harness.entries import rehost

    return rehost.PLANS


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


# Returns: Whether ``route`` is one a re-hosted or translated entry's client may send (its
#   PATHS, or a Gemini generate path: rehost.protocol_of).
def _rehost_path(route: str) -> bool:
    from harness.entries import rehost

    return bool(rehost.protocol_of(route))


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


# The provider-hosted tools a request can ask for, by the name Haskap gives each: tools
# the provider runs itself, so neither the sandbox nor the network rules see them.
# OpenRouter's public model listings a tool may read through the proxy (_openrouter_listing):
# its models, its picture models, and one model's endpoints.
_OPENROUTER_LISTING = re.compile(
    r"^/(models|images/models)(/[A-Za-z0-9._:~-]+){0,3}/?$")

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


HOSTED_TOOLS = ("web_search", "web_fetch", "code_execution", "file_search",
                "image_generation", "mcp")


# Returns: The HOSTED_TOOLS names a request body asks for under ``protocol``, in order and
#   without repeats; [] for a body that is not JSON or asks for none. Anthropic server
#   tools (web_search_*, web_fetch_*, code_execution_*) and its remote MCP servers;
#   OpenAI Responses hosted tools (web_search*, file_search, code_interpreter,
#   image_generation, mcp); Chat Completions' web_search_options; on OpenRouter (``provider``),
#   every way it searches the web (harness.providers.openrouter.asks_search).
def hosted_tools_in(protocol: str, body: bytes, provider: str = "") -> list[str]:
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        return []
    if not isinstance(doc, dict):
        return []
    found: list[str] = []

    def add(name: str) -> None:
        if name not in found:
            found.append(name)

    tools = doc.get("tools") if isinstance(doc.get("tools"), list) else []
    for t in tools:
        kind = str(t.get("type") or "") if isinstance(t, dict) else ""
        if protocol == wire.ANTHROPIC:
            for name in ("web_search", "web_fetch", "code_execution"):
                if kind.startswith(name):
                    add(name)
        elif protocol == wire.OPENAI_RESPONSES:
            if kind.startswith("web_search"):
                add("web_search")
            elif kind == "code_interpreter":
                add("code_execution")
            elif kind in ("file_search", "image_generation", "mcp"):
                add(kind)
    if protocol == wire.ANTHROPIC and doc.get("mcp_servers"):
        add("mcp")
    if protocol == wire.OPENAI_CHAT and "web_search_options" in doc:
        add("web_search")
    if protocol == wire.OPENAI_CHAT and provider == "openrouter":
        from harness.providers import openrouter

        if openrouter.asks_search(doc):
            add("web_search")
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
# in progress. One per Proxy, shared by every handler thread; _lock guards the mutable
# maps and the log descriptors.
class ProxyState:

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
        # Opened once and kept, like the audit log's: a mode an agent changes
        # after the first call does not stop the record.
        self._log_fd: int | None = None
        self._requests_fd: int | None = None
        # The last error answer each admitted call got, classified: what a
        # subscription role's caller reads to decide pause or fallback.
        self.failures: dict[str, Any] = {}
        # The same, only while the call's *latest* request is the one that
        # failed: a call whose later request was answered no longer ended on
        # that failure (``ended_failure``).
        self.last_failed: dict[str, Any] = {}
        # Request attempts and admitted requests per call on a subscription
        # route; the bound is ``HASKAP_PLAN_MAX_REQUESTS`` (count_subscription_request).
        self._sub_requests: dict[str, int] = {}
        self._sub_forwarded: dict[str, int] = {}
        # The upstream socket of each request still waiting on a provider,
        # by the thread forwarding it; and whether the proxy is stopping,
        # which ends those (``cut_upstream``).
        self._upstream: dict[int, Any] = {}
        self._busy: set[int] = set()
        self._settled = threading.Condition(self._lock)
        self.stopping = False
        # Connections disconnected while this proxy ran, with when: the key it
        # was started with for each is dropped, never used again by it (a
        # connection made again is used from the next run's proxy, or the
        # proxy of the run that resumes this one).
        self.dropped: dict[str, float] = {}
        # A running step's steering mailbox (harness.entries.steering.Mailbox) by each of its
        # grant ids: its notes go into that grant's requests. And a step's spending cap by
        # its grant ids ({"max_usd", "max_requests", "grants"}): a request past it is refused
        # unsent (harness.host.modifiers, spending_cap).
        self.steering: dict[str, Any] = {}
        # Which own step a running entry's request is of, by each of its grants: [(step, the pattern of
        # its instructions)] (harness.entries.signals ``asks``).
        self.step_asks: dict[str, list] = {}
        self.caps: dict[str, dict] = {}
        # What each paid search's grant is held at toward its step's cap (cap_join) until its
        # request is on record.
        self.search_holds: dict[str, float] = {}
        # The requests admitted under a spending cap and not on record yet (cap_admit), by the
        # admission's token: each is (its grant id, its CallRecord, whose reserved_usd is held).
        self.inflight: dict[str, tuple[str, Any]] = {}

    # Gives the grants ``grant_ids`` the steering mailbox ``mailbox`` (None takes it away).
    def steer(self, grant_ids, mailbox) -> None:
        with self._lock:
            for g in grant_ids:
                if not g:
                    continue
                if mailbox is None:
                    self.steering.pop(g, None)
                else:
                    self.steering[g] = mailbox

    # Has the requests of the grants ``grant_ids`` say which of the entry's own steps they are of, by
    # ``asks`` ([(step, pattern)]; [] takes it away).
    def follow(self, grant_ids, asks: list) -> None:
        with self._lock:
            for g in filter(None, grant_ids):
                if asks:
                    self.step_asks[g] = list(asks)
                else:
                    self.step_asks.pop(g, None)

    # Holds the grants ``grant_ids`` together to a spending cap: at most ``max_usd`` dollars
    # (at the run's pinned prices) and ``max_requests`` requests across them (None: no such
    # bound); None for both takes it away.
    def cap(self, grant_ids, *, max_usd: float | None = None,
            max_requests: int | None = None, what: str = "this step's spending cap",
            where: str = "") -> None:
        ids = [g for g in grant_ids if g]
        with self._lock:
            for g in ids:
                if max_usd is None and max_requests is None:
                    self.caps.pop(g, None)
                else:
                    self.caps[g] = {"max_usd": max_usd, "max_requests": max_requests,
                                    "what": what, "where": where, "grants": frozenset(ids)}

    # Returns: How many model requests the grants ``grant_ids`` carried so far (those refused
    #   are not counted).
    def requests_on(self, grant_ids) -> int:
        ids = frozenset(grant_ids)
        with self._lock:
            return sum(1 for c in self.calls if c.grant_id in ids and c.status
                       and c.status < 400 and c.route != REHOST_TURN_END)

    # Returns: Why a new request on ``grant`` would pass its step's spending cap ("" when it
    #   would not, or it has none): what its grants carried so far (requests refused unsent
    #   are not counted) and what is still on its way (cap_admit) against the cap.
    def cap_refusal(self, grant) -> str:
        gid = grant if isinstance(grant, str) else grant.grant_id
        with self._lock:
            return self._cap_check(gid)

    # Admits a request on ``grant`` to its step's spending cap, the check and the count made
    # together under the lock, so requests sent at once cannot pass it together: the request
    # counts (and holds its call's reserved_usd) until it is recorded (record) or released
    # (cap_release).
    # Returns: Why it would pass the cap ("" when it was admitted; a grant with no cap is not
    #   counted).
    def cap_admit(self, grant, call) -> str:
        gid = grant if isinstance(grant, str) else grant.grant_id
        with self._lock:
            why = self._cap_check(gid)
            if why or gid not in self.caps:
                return why
            token = secrets.token_hex(8)
            self.inflight[token] = (gid, call)
            call._admit = token
        return ""

    # Takes the admission of ``call`` (cap_admit) back, when it is still held. Never raises.
    def cap_release(self, call) -> None:
        token = getattr(call, "_admit", None)
        if token:
            with self._lock:
                self.inflight.pop(token, None)

    # Returns: Why a new request on grant ``gid`` would pass its cap, or "". The lock is held.
    def _cap_check(self, gid: str) -> str:
        cap = self.caps.get(gid)
        if cap is None:
            return ""
        sent = self._cap_sent(cap)
        # (A paid search's own hold was admitted by cap_join already.)
        holds = self._cap_holds(cap, gid)
        flying = [c for g, c in self.inflight.values() if g in cap["grants"]]
        n = len(sent) + len(flying)
        usd = (sum(c.calculated_usd or c.reserved_usd or 0.0 for c in sent) + holds
               + sum(c.reserved_usd or 0.0 for c in flying))
        if cap["max_requests"] is not None and n >= cap["max_requests"]:
            return (f"{cap['what']} of {cap['max_requests']} model requests is "
                    "reached; not sent" + (f". {cap['where']}" if cap["where"] else ""))
        if cap["max_usd"] is not None and usd >= cap["max_usd"]:
            return f"this step's spending cap of ${cap['max_usd']:g} is reached; not sent"
        return ""

    # Returns: The requests sent under ``cap`` (those refused unsent are not, nor the searches asked
    #   of Haskap, whose own requests are; a paid search that was not answered is). The lock is held.
    def _cap_sent(self, cap: dict) -> list:
        return [c for c in self.calls if c.grant_id in cap["grants"] and c.status
                and (c.status < 400 or (c.usage_unknown and c.grant_id in self.search_holds))
                and c.route != REHOST_TURN_END and c.provider != "haskap-search"]

    # Returns: What the paid searches under ``cap`` still on their way are held at (no request of
    #   theirs is on record yet), but for grant ``but``'s. The lock is held.
    def _cap_holds(self, cap: dict, but: str = "") -> float:
        if not self.search_holds:
            return 0.0
        done = {c.grant_id for c in self.calls} | {but}
        return sum(u for g, u in self.search_holds.items() if g in cap["grants"] and g not in done)

    # Counts grant ``gid`` toward the step's spending cap grant ``like`` is held to, when it is (a
    #   paid search's own grant, toward the cap of the step that asked for it), held at ``usd`` (its
    #   estimate) until its request is on record.
    # Returns: Why it would pass the cap (nothing held), or "".
    def cap_join(self, like: str, gid: str, usd: float = 0.0) -> str:
        with self._lock:
            cap = self.caps.get(like)
            if cap is None:
                return ""
            if usd and cap["max_usd"] is not None:
                used = sum(c.calculated_usd or c.reserved_usd or 0.0
                           for c in self._cap_sent(cap))
                if used + self._cap_holds(cap) + usd > cap["max_usd"] + 1e-9:
                    return (f"this step's spending cap of ${cap['max_usd']:g} leaves no room for "
                            "this search; not sent")
            grown = {**cap, "grants": cap["grants"] | {gid}}
            for g in grown["grants"]:
                self.caps[g] = grown
            if usd:
                self.search_holds[gid] = usd
        return ""

    # Drops the key held for a disconnected route; it is never used again by this proxy.
    # Side effects: Notes the first drop time in dropped; removes the key from this
    #   proxy's secrets; in a sandbox also removes it from this process's credential store
    #   (switchgate.drop_process_credentials).
    def drop_route(self, route: str) -> None:
        from harness.runtime import switchgate

        env_name = KEY_ENV.get(route, "")
        with self._lock:
            self.dropped.setdefault(route, time.time())
            if env_name:
                self._secrets.pop(env_name, None)
        switchgate.drop_process_credentials(route)

    # Mints a token for one LLM client.
    # Inputs: call_id is the admitted call; adapter the provider route every request goes
    #   to ("" routes by path); auth the call's dispatch_gate.Authorization (None: a
    #   primary's); note the call's note (role, round and operation).
    # Returns: (token "hx-...", for the LLM client; grant_id "grant-...", the public name).
    # Side effects: Stores the grant in memory until the proxy is gone.
    #   For a catalog entry: entry_id names it, ttl (seconds) makes the grant expire
    #   unless extended, and hosted_tools are the HOSTED_TOOLS its requests may ask for.
    def mint(self, *, role: str, builder_id: str | None = None,
             call_id: str = "", adapter: str = "", auth=None,
             note: dict | None = None, entry_id: str = "", ttl: float | None = None,
             hosted_tools: frozenset[str] | None = None, rehost: str = "",
             images: bool = False, gemini: bool = False,
             speech: bool = False, embeddings: bool = False, purpose: str = "model",
             client: str = "", transcription: bool = False) -> tuple[str, str]:
        token = "hx-" + secrets.token_urlsafe(24)
        grant_id = "grant-" + secrets.token_hex(6)
        if entry_id and hosted_tools is None:
            hosted_tools = frozenset()
        with self._lock:
            self._grants[token] = Grant(
                grant_id=grant_id, role=role, builder_id=builder_id, call_id=call_id,
                adapter=adapter, auth=auth, note=note, entry_id=entry_id,
                expires_at=(time.time() + ttl) if ttl is not None else None,
                hosted_tools=hosted_tools, rehost=rehost if entry_id else "",
                images=bool(images and entry_id), gemini=bool(gemini and entry_id),
                speech=bool(speech and entry_id),
                transcription=bool(transcription and entry_id),
                embeddings=bool(embeddings and entry_id), purpose=purpose,
                client=client if entry_id else "",
            )
        return token, grant_id

    # Gives the live grant named ``grant_id`` the run's model (Grant.model).
    # Returns: Whether a live grant was given it.
    def set_model(self, grant_id: str, model: str) -> bool:
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked:
                    g.model = str(model)
                    return True
        return False

    # Gives the live grant named ``grant_id`` the names its entry's client is given for the
    # run's model (Grant.model_names); each must name ``model`` (the run's, bare).
    # Returns: Whether a live grant was given them.
    # Errors: ValueError for a name that stands for another model.
    def name_models(self, grant_id: str, names: dict[str, str], model: str) -> bool:
        bad = sorted(n for n, m in names.items() if m != model or not n or n == model)
        if bad:
            raise ValueError(f"a name for the run's model must stand for {model!r}: {bad}")
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked:
                    g.model_names = dict(names)
                    return True
        return False

    # Gives the live grant named ``grant_id`` the other models its entry uses, each on its own
    # connection (Grant.role_models: {the name its client asks for: the model it stands for,
    # bare}): an entry with several model roles, so each role has its own model on the run's
    # connection. Unlike name_models, a value may be a model other than the run's; each is
    # checked to be a model the connection serves (capabilities.models_on), so a name can never
    # reach a model off the connection the person connected.
    # Returns: Whether a live grant was given them.
    # Errors: ValueError for an empty name, or a model the registry knows on another connection and
    #   not on this one (one it does not know at all is allowed, as it is for a run's own model: the
    #   registry does not list every model, and the connection itself refuses one it has not).
    def name_role_models(self, grant_id: str, roles: dict[str, str]) -> bool:
        from harness.catalog import capabilities

        with self._lock:
            grant = next((g for g in self._grants.values()
                          if g.grant_id == grant_id and not g.revoked), None)
            route = (grant.rehost or grant.adapter) if grant is not None else ""
        try:
            # (Its references name the connection first, openai/gpt-5.4; a request does not.)
            served = {str(m).split("/", 1)[-1] for m in capabilities.models_on(route)} \
                if route else set()
            known = {str(m).split("/", 1)[-1] for m in capabilities.models()} if served else set()
        except Exception:  # noqa: BLE001 - an unreadable registry: fall back to the adapter's own check
            served = known = set()
        bad = sorted(n for n, m in roles.items() if not n or not m
                     or (m in known and m not in served))
        if bad:
            raise ValueError(f"these are not models the connection serves: {bad}")
        if grant is None:
            return False
        with self._lock:
            grant.role_models = dict(roles)
        return True

    # Re-hosts the live grant named ``grant_id`` on plan ``connection`` (Grant.rehost), set
    #   after it was minted: an orchestrator's, once its agent is known to reach the plan
    #   re-hosted. Returns: whether a live grant was re-hosted.
    def set_rehost(self, grant_id: str, connection: str) -> bool:
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked and g.entry_id:
                    g.rehost = connection
                    return True
        return False

    # Notes ``path`` as the directory the entry of the live grant named ``grant_id`` works in
    #   (Grant.workdir; "" when it has no one folder), and ``places`` as those it or its agents may
    #   work in (Grant.workplaces), known once its launch is planned. Returns: whether a live
    #   grant took them.
    def set_workdir(self, grant_id: str, path: str, places: tuple[str, ...] = ()) -> bool:
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked and g.entry_id:
                    g.workdir, g.workplaces = str(path), tuple(str(p) for p in places)
                    return True
        return False

    # Marks the live entry grant named ``grant_id`` as relayed to its plan (Grant.relay): the
    #   pinned Claude Code on a machine on the Claude plan. Returns: whether one was marked.
    def set_relay(self, grant_id: str) -> bool:
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked and g.entry_id \
                        and g.adapter in MARKED_RELAY and not g.rehost:
                    g.relay = True
                    return True
        return False

    # Gives the live grant named ``grant_id`` its model client's protocol (Grant.client), set
    #   after it was minted: an orchestrator's, once the agent it hosts is known. Returns:
    #   whether a live grant was given it.
    def set_client(self, grant_id: str, client: str) -> bool:
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked and g.entry_id:
                    g.client = client
                    return True
        return False

    # Moves the grant named grant_id's expiry to ttl seconds from now (an entry still
    # running). Returns: Whether a live grant was extended (False when unknown or revoked).
    def extend(self, grant_id: str, ttl: float) -> bool:
        with self._lock:
            for g in self._grants.values():
                if g.grant_id == grant_id and not g.revoked:
                    g.expires_at = time.time() + ttl
                    return True
        return False

    # Holds (``on``) or releases the grants named ``grant_ids``: while an entry is paused,
    # a new request on its grants waits unsent (``_wait_while_held``).
    # Returns: How many live grants were changed.
    def hold(self, grant_ids, on: bool) -> int:
        n = 0
        wanted = {g for g in grant_ids if g}
        with self._lock:
            for g in self._grants.values():
                if g.grant_id in wanted and not g.revoked and g.held != on:
                    g.held = on
                    n += 1
        return n

    # Revokes the grant named grant_id, or every grant of entry_id. A revoked grant is
    # refused from its next request on; one already sent finishes.
    # Returns: How many grants were revoked.
    def revoke(self, *, grant_id: str = "", entry_id: str = "") -> int:
        n, ended = 0, []
        with self._lock:
            for g in self._grants.values():
                if not g.revoked and ((grant_id and g.grant_id == grant_id)
                                      or (entry_id and g.entry_id == entry_id)):
                    g.revoked = True
                    n += 1
                    ended += [(g, c) for c in self.rehosted.pop(g.grant_id, {}).values()]
        for g, conv in ended:
            # Its plan sessions end with it; a turn still open is cancelled, and the tokens
            # its runtime reports are recorded on the grant (a client that ended on a tool
            # call never saw the answer carrying them).
            usage = conv.close(wait=REHOST_SETTLE_SECONDS)
            if usage:
                from harness.entries import rehost

                route = rehost.PLANS.get(conv.connection, ("", ""))[0]
                a = providers.adapter(route)
                self.record(CallRecord(
                    grant_id=g.grant_id, role=g.role, builder_id=g.builder_id,
                    provider=route, route=REHOST_TURN_END, status=200,
                    call_id=g.call_id, request_id="req-" + secrets.token_hex(6),
                    model=f"{a.serves}/{conv.model}" if a is not None and conv.model else "",
                    usage={"prompt": usage["prompt"], "cache_read": 0, "cache_write": 0,
                           "output": usage["output"]},
                    tokens=usage["prompt"] + usage["output"], billing="subscription",
                    reason="the plan turn's tokens, reported when the entry ended"))
        return n

    # Revokes the grant named grant_id (as revoke does) and says what it carried.
    # Returns: {"grant_id", "role", "entry_id", "requests", "expired"}: its public name and
    #   attribution; how many requests the proxy recorded on it by then (its proxy.jsonl
    #   rows, leaving out requests refused because it had already ended and the accounting
    #   row of a re-hosted plan turn, REHOST_TURN_END); and whether it had already expired
    #   (its keep-alive lapsed) when it was revoked. None for a grant this proxy never minted
    #   or one already revoked.
    def revoke_grant(self, grant_id: str) -> dict | None:
        with self._lock:
            g = next((g for g in self._grants.values() if g.grant_id == grant_id), None)
            if g is None or g.revoked:
                return None
            expired = self.refusal_of(g) == "grant expired"
        if not self.revoke(grant_id=grant_id):
            return None
        with self._lock:
            n = sum(1 for c in self.calls if c.grant_id == grant_id
                    and c.route != REHOST_TURN_END and c.reason not in ENDED_REFUSALS)
        return {"grant_id": g.grant_id, "role": g.role, "entry_id": g.entry_id,
                "requests": n, "expired": expired}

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

    # Returns: Why ``grant`` is no longer accepted ("grant revoked", "grant expired"), or
    #   "" while it is.
    @staticmethod
    def refusal_of(grant: Grant, now: float | None = None) -> str:
        if grant.revoked:
            return "grant revoked"
        if grant.expires_at is not None and (now or time.time()) >= grant.expires_at:
            return "grant expired"
        return ""

    # Returns: The last classified failure any request of the call got, or None.
    def failure_for(self, call_id: str):
        with self._lock:
            return self.failures.get(call_id)

    # Returns: The failure the call's latest request got, or None when that request was
    #   answered (or the call made none); never an earlier failure its client retried past.
    def ended_failure(self, call_id: str):
        with self._lock:
            return self.last_failed.get(call_id)

    # Records failure as the call's last failure and as the one its latest request ended
    # on. Ignored when call_id is empty or failure is None.
    def note_failure(self, call_id: str, failure) -> None:
        if not call_id or failure is None:
            return
        with self._lock:
            self.failures[call_id] = failure
            self.last_failed[call_id] = failure

    # Returns: How many requests were admitted for the call on a subscription route
    #   (decremented when a lease refuses one before it is sent).
    def subscription_requests(self, call_id: str) -> int:
        with self._lock:
            return self._sub_forwarded.get(call_id, 0)

    # Counts one more request attempt on a subscription route for the call.
    # Returns: (attempts so far, this one included; HASKAP_PLAN_MAX_REQUESTS as a positive
    #   int, or None when unset or invalid). The count grows even for an attempt that is
    #   then refused.
    def count_subscription_request(self, call_id: str) -> tuple[int, int | None]:
        raw = env("PLAN_MAX_REQUESTS", "") or ""
        bound = int(raw) if raw.isdigit() and int(raw) > 0 else None
        with self._lock:
            n = self._sub_requests.get(call_id, 0) + 1
            self._sub_requests[call_id] = n
        return n, bound

    # ------------------------------------------------ requests waiting upstream

    # Marks this thread as handling a request (on) or done; when done, forgets its upstream
    # socket and wakes cut_upstream.
    def busy(self, on: bool) -> None:
        me = threading.get_ident()
        with self._lock:
            if on:
                self._busy.add(me)
            else:
                self._busy.discard(me)
                self._upstream.pop(me, None)
                self._settled.notify_all()

    # Registers the upstream socket this thread's request goes out on, and cuts it at once
    # when the proxy is already stopping.
    def opened(self, sock) -> None:
        with self._lock:
            self._upstream[threading.get_ident()] = sock
            cut = self.stopping
        if cut:
            _cut(sock)

    # Ends every request still waiting on a provider and waits for their handlers.
    # Returns: How many handler threads are still busy after up to wait seconds.
    # Side effects: Sets stopping (later upstream sockets are cut as they open); shuts
    #   down every registered upstream socket (_cut).
    def cut_upstream(self, wait: float) -> int:
        with self._lock:
            self.stopping = True
            socks = list(self._upstream.values())
        for sock in socks:
            _cut(sock)
        deadline = time.monotonic() + wait
        with self._lock:
            while self._busy and time.monotonic() < deadline:
                self._settled.wait(timeout=max(0.0, deadline - time.monotonic()))
            return len(self._busy)

    # Returns: The grant minted for token, or None.
    def grant_for(self, token: str) -> Grant | None:
        with self._lock:
            return self._grants.get(token)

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

    # Keeps call in calls and appends it to proxy.jsonl.
    # Side effects: Creates the log's directory and opens the file once (held open, so a
    #   mode change after the first call does not stop the record). A write error is
    #   ignored: the record in memory remains.
    def record(self, call: CallRecord) -> None:
        if not call.family:
            call.family = _family_of(call)
        t0 = getattr(call, "_t0", None)
        if t0 is not None and not call.elapsed_ms:
            call.elapsed_ms = max(0, int((time.monotonic() - t0) * 1000))
        with self._lock:
            self.calls.append(call)
            # Counted as sent from here (cap_admit).
            self.inflight.pop(getattr(call, "_admit", None) or "", None)
            if self.log_path is None:
                return
            try:
                if self._log_fd is None:
                    from harness.record.audit import _open_held

                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    self._log_fd = _open_held(self.log_path, 0o644)
                os.write(self._log_fd,
                         (json.dumps(call_line(call, self.run_id)) + "\n").encode("utf-8"))
            except OSError:
                return

    # Appends a request about to be forwarded (or refused at admission) to requests.jsonl
    # beside proxy.jsonl, fsynced, so a request with no answer after a killed run is still
    # on the record with its size and estimate. Nothing is written without a log_path;
    # write errors are ignored.
    def record_sent(self, row: dict[str, Any]) -> None:
        if self.log_path is None:
            return
        with self._lock:
            try:
                if self._requests_fd is None:
                    from harness.record.audit import _open_held

                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    self._requests_fd = _open_held(self.log_path.with_name(REQUESTS_FILE), 0o644)
                line = {"ts": datetime.now(UTC).isoformat(), "run_id": self.run_id, **row}
                os.write(self._requests_fd, (json.dumps(line) + "\n").encode("utf-8"))
                os.fsync(self._requests_fd)
            except OSError:
                return

    # Closes the descriptors record and record_sent hold (Proxy.stop): a process that runs
    # many proxies keeps none of them. A later write opens its file again.
    def close_logs(self) -> None:
        with self._lock:
            fds, self._log_fd, self._requests_fd = (self._log_fd, self._requests_fd), None, None
        for fd in fds:
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)

    # Closes them too when the state is no longer referenced (a proxy never stopped).
    def __del__(self) -> None:
        if getattr(self, "_lock", None) is not None:
            self.close_logs()


REQUESTS_FILE = "requests.jsonl"


# Returns: The model family a recorded request went to: providers.family_of its model
#   when the model names its provider, else its provider's family; "" when unknown.
def _family_of(call: CallRecord) -> str:
    try:
        if call.model and "/" in call.model:
            return providers.family_of(call.model)
        a = providers.adapter(call.provider)
        return a.family if a is not None else ""
    except (ValueError, KeyError, TypeError):
        return ""


# Returns: The proxy.jsonl row for call: the artifact envelope (ts, run_id), then the
#   record's fields. One function, so the post-run check reads the file's shape.
def call_line(call: CallRecord, run_id: str) -> dict[str, Any]:
    body = asdict(call)
    ts = body.pop("ts")
    return {"ts": ts, "run_id": run_id, **body}


# Merges consecutive Responses API function_call_output items with the same call_id
# into one item whose output is the list of their input_text and input_image parts, in
# order (the SDK writes one item per part; the API documents one item per call, for
# example a browser role's text and screenshot).
# Returns: Whether anything changed.
# Side effects: Replaces doc["input"] when something was merged; the merged item's
#   output is modified in place.
def one_output_per_call(doc: Any) -> bool:
    items = doc.get("input") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        return False
    merged: list[Any] = []
    changed = False

    # Returns: An output as a list of parts: a non-empty string as one input_text part, a
    #   list as is, anything else as [].
    def parts(v: Any) -> list[Any]:
        if isinstance(v, str):
            return [{"type": "input_text", "text": v}] if v else []
        return list(v) if isinstance(v, list) else []

    for item in items:
        last = merged[-1] if merged else None
        if (isinstance(item, dict) and item.get("type") == "function_call_output"
                and isinstance(last, dict) and last.get("type") == "function_call_output"
                and last.get("call_id") == item.get("call_id")):
            last["output"] = parts(last.get("output")) + parts(item.get("output"))
            changed = True
            continue
        merged.append(item)
    if changed:
        doc["input"] = merged
    return changed


# Returns: ``body`` with its model read as the run's when it names it by one of the names
#   ``grant``'s entry was given for it (Grant.model_names); ``body`` unchanged otherwise.
def _named_model(grant: Grant, body: bytes) -> bytes:
    roles = getattr(grant, "role_models", None) or {}
    if (not grant.model_names and not roles) or not body:
        return body
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return body
    mapped = {**grant.model_names, **roles}
    if not isinstance(doc, dict) or doc.get("model") not in mapped:
        return body
    doc["model"] = mapped[doc["model"]]
    return json.dumps(doc).encode()


# Returns: The model a request ``body`` names, as adapter ``a``'s ("<serves>/<model>"), or ""
#   when it names none or is not JSON.
def _model_named(a, body: bytes) -> str:
    try:
        doc = json.loads(body or b"{}")
    except (ValueError, RecursionError):
        return ""
    model = doc.get("model") if isinstance(doc, dict) else None
    if not isinstance(model, str) or not model:
        return ""
    serves = getattr(a, "serves", "") or ""
    return model if not serves or model.startswith(serves + "/") else f"{serves}/{model}"


# Returns: Total tokens in a provider response, cached prompt tokens included
#   (wire.total_tokens), comparable to the SDK's count on the span; 0 when the body is
#   not JSON.
def _extract_usage(body: bytes) -> int:
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return 0
    return wire.total_tokens(data)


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


# Writes a request's output limit in the field its protocol enforces (wire.set_output_limit).
def _set_output_limit(provider: str, doc: dict, limit: int) -> None:
    wire.set_output_limit(provider, doc, limit)


# Returns: Chat Completions ``body`` with JSON Schema keywords ``names`` removed from its tools'
#   parameters at every depth (a property's own name under ``properties`` is kept); unchanged
#   when it names none or is not JSON.
def _without_schema_keywords(body: bytes, names: tuple[str, ...]) -> bytes:
    if not any(f'"{n}"'.encode() in body for n in names):
        return body
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    if not isinstance(doc, dict) or not isinstance(doc.get("tools"), list):
        return body

    def clean(schema):
        if isinstance(schema, list):
            return [clean(x) for x in schema]
        if not isinstance(schema, dict):
            return schema
        out = {}
        for k, v in schema.items():
            if k in names:
                continue
            if k in ("properties", "patternProperties", "$defs", "definitions") \
                    and isinstance(v, dict):
                out[k] = {name: clean(sub) for name, sub in v.items()}
            else:
                out[k] = clean(v)
        return out

    for t in doc["tools"]:
        f = t.get("function") if isinstance(t, dict) else None
        if isinstance(f, dict) and isinstance(f.get("parameters"), dict):
            f["parameters"] = clean(f["parameters"])
    return json.dumps(doc).encode("utf-8")


# Returns: Chat Completions ``body`` with one system message, first (Adapter.one_system_message):
#   its leading system and developer messages joined into one system message (their text in
#   order, a blank line between), and any later one a user message in its place, its content
#   unchanged; unchanged when it already has at most one system message, first, or is not
#   JSON. (Qwen3.5's template knows no developer role: vLLM, which passes the role on, would
#   refuse one; llama.cpp renames it itself.)
def _one_system_message(body: bytes) -> bytes:
    if b'"system"' not in body and b'"developer"' not in body:
        return body
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    msgs = doc.get("messages") if isinstance(doc, dict) else None
    if not isinstance(msgs, list):
        return body

    def system(m):
        return isinstance(m, dict) and m.get("role") in ("system", "developer")

    lead = 0
    while lead < len(msgs) and system(msgs[lead]):
        lead += 1
    if lead <= 1 and not any(system(m) for m in msgs[lead:]) \
            and (not lead or msgs[0].get("role") == "system"):
        return body

    def text(content):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n\n".join(p.get("text", "") for p in content
                                if isinstance(p, dict) and p.get("type") == "text")
        return ""

    head = []
    if lead:
        head = [{"role": "system",
                 "content": "\n\n".join(t for m in msgs[:lead] if (t := text(m.get("content"))))}]
    rest = [{**m, "role": "user"} if system(m) else m for m in msgs[lead:]]
    doc["messages"] = head + rest
    return json.dumps(doc).encode("utf-8")


# Returns: Chat Completions ``body`` with an output limit a client wrote as ``max_tokens`` in
#   the field its provider takes (wire.set_output_limit: max_completion_tokens, which OpenAI's
#   models require; they refuse max_tokens, as BambooAI, ShinkaEvolve and promptfoo send it);
#   unchanged without one, or when it names its own max_completion_tokens.
def _own_limit_field(body: bytes) -> bytes:
    if b'"max_tokens"' not in body:
        return body
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    if not isinstance(doc, dict) or "max_tokens" not in doc:
        return body
    limit = doc["max_tokens"]
    if doc.get("max_completion_tokens") is not None or limit is None:
        doc.pop("max_tokens")
    elif isinstance(limit, int) and not isinstance(limit, bool):
        wire.set_output_limit(wire.OPENAI_CHAT, doc, limit)
    else:
        return body
    return json.dumps(doc).encode("utf-8")


# A request's own reasoning controls: one that sets any is sent as it came (Adapter.cap_thinking).
_REASONING_FIELDS = ("thinking_budget_tokens", "reasoning_budget_tokens", "thinking_token_budget",
                     "reasoning_effort", "chat_template_kwargs", "reasoning", "thinking")


# Returns: Chat Completions ``body`` with its thinking capped in ``field``: at half its output
#   limit (max_tokens, else max_completion_tokens), so the model's answer has room; with no
#   limit of its own, at an eighth of the model's ``window`` (a small model can otherwise think
#   until its window is full: PaperQA's one request, half an hour, live 2026-11-23). Unchanged
#   without a field, without a limit or a known window, when it sets a reasoning control of its
#   own (_REASONING_FIELDS), or when it is not JSON.
def _thinking_capped(body: bytes, field: str, window: int = 0) -> bytes:
    if not field:
        return body
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    if not isinstance(doc, dict) or any(k in doc for k in _REASONING_FIELDS):
        return body
    limit = doc.get("max_tokens") or doc.get("max_completion_tokens")
    if limit is None and window >= 8:
        limit = window // 4
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 2:
        return body
    doc[field] = limit // 2
    return json.dumps(doc).encode("utf-8")


# The sampling and thinking fields read back from a forwarded Local request to record what it was
# effectively sent with (the ``field`` kind thinking budgets, and enable_thinking when off).
_SAMPLING_KEYS = ("temperature", "top_p", "top_k", "min_p", "max_tokens",
                  "thinking_budget_tokens", "thinking_token_budget")


# Returns: Chat Completions ``body`` with the person's per-model Local generation settings written
#   in, each set field in the wire name its runtime reads (harness.providers.local_models), and
#   the set of field ids they set. A set field OVERRIDES what the calling agent put there; a field
#   left on Auto is not touched, so Auto is exactly today's behaviour (the thinking guard still
#   runs below). Thinking: a token budget goes in the runtime's budget field; Off sets
#   ``enable_thinking`` false where the runtime allows. Only called for the Local connection, so a
#   person's settings never reach any other connection. Unchanged when the body is not JSON.
def _local_sampling(body: bytes) -> tuple[bytes, set[str]]:
    from harness.providers import local_models

    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body, set()
    if not isinstance(doc, dict):
        return body, set()
    vals = local_models.params_for(str(doc.get("model") or ""))
    if not vals:
        return body, set()
    kind = local_models.runtime_kind()
    supported = local_models._PARAM_SUPPORT.get(kind, local_models._PARAM_SUPPORT["server"])
    applied: set[str] = set()
    for fid, (wire_name, *_rest) in local_models.PARAM_FIELDS.items():
        if fid in vals and fid in supported:
            doc[wire_name] = vals[fid]
            applied.add(fid)
    t = vals.get("thinking")
    if t is not None and local_models.thinking_supported():
        if t == "off":
            kw = doc.get("chat_template_kwargs")
            if not isinstance(kw, dict):
                kw = {}
            kw["enable_thinking"] = False
            doc["chat_template_kwargs"] = kw
            applied.add("thinking")
        elif isinstance(t, int) and not isinstance(t, bool):
            budget = local_models.thinking_budget_field()
            if budget:
                doc[budget] = t
                applied.add("thinking")
    if not applied:
        return body, set()
    return json.dumps(doc).encode("utf-8"), applied


# Returns: What a Local request was effectively sent with, for its proxy.jsonl record: the sampling
#   and thinking fields present in the final ``body`` (the person's, the caller's, and the thinking
#   guard's alike), with ``set_by_panel`` naming the fields the person's Local settings set. {} when
#   the body carries none, or is not JSON.
def _sampling_record(body: bytes, set_by_panel: set[str]) -> dict:
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return {}
    if not isinstance(doc, dict):
        return {}
    eff = {k: doc[k] for k in _SAMPLING_KEYS if k in doc}
    kw = doc.get("chat_template_kwargs")
    if isinstance(kw, dict) and "enable_thinking" in kw:
        eff["enable_thinking"] = kw["enable_thinking"]
    if not eff and not set_by_panel:
        return {}
    out: dict = {"effective": eff}
    if set_by_panel:
        out["set_by_panel"] = sorted(set_by_panel)
    return out


# A request body without the top-level fields `names` (a provider's undocumented ones,
# Adapter.undocumented_fields), re-encoded only when one was there.
# Returns: the body unchanged when it is not a JSON object or holds none of them.
def _without_fields(body: bytes, names: tuple[str, ...]) -> bytes:
    if not any(f'"{n}"'.encode() in body for n in names):
        return body
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    if not isinstance(doc, dict) or not any(n in doc for n in names):
        return body
    for n in names:
        doc.pop(n, None)
    return json.dumps(doc).encode("utf-8")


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
    if b'"stream"' not in body:
        return False, body
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return False, body
    if not wire.asks_for_stream(protocol, doc):
        return False, body
    changed = ask_usage and wire.ask_for_stream_usage(protocol, doc)
    if not ask_usage and doc.pop("stream_options", None) is not None:
        # A provider that reports the usage unasked documents no such option
        # (Z.ai): the client library's own is not forwarded.
        changed = True
    if tool_stream and doc.get("tools") and "tool_stream" not in doc:
        doc["tool_stream"] = True
        changed = True
    if changed:
        body = json.dumps(doc).encode("utf-8")
    return True, body


# What accounting an answer needs, whole or streamed: provider, protocol, grant,
# price (None for a subscription), the call's record and whether it is a subscription.
@dataclass(frozen=True)
class _Answer:
    provider: str
    protocol: str
    grant: Grant
    price: Any
    call: CallRecord
    subscription: bool
    # For a Chat Completions request sent as Messages: the stream's translator back to Chat
    # Completions (harness.providers.chat_messages.Stream); None for every other answer.
    bridge: Any = None

    # The protocol the client reads: Chat Completions for a bridged answer, else its own.
    @property
    def client_protocol(self) -> str:
        return wire.OPENAI_CHAT if self.bridge is not None else self.protocol


# Returns: body with one_output_per_call applied and re-encoded; unchanged when it is
#   not JSON or nothing was merged.
def _documented_tool_outputs(body: bytes) -> bytes:
    try:
        doc = json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return body
    return json.dumps(doc).encode("utf-8") if one_output_per_call(doc) else body


# Returns: The server-sent error event that ends a stream with finish_reason, in the
#   shape the protocol's client raises on, with Z.ai's detail and code when it documents
#   that finish reason.
def _stream_error(protocol: str, finish_reason: str) -> bytes:
    from harness.providers import zai

    f = zai.finish_failure(finish_reason)
    return wire.stream_error(protocol, f.detail if f else f"the stream ended with {finish_reason}",
                             f.code if f else finish_reason)


# Returns: The failure for a stream that is not a whole answer: Z.ai's own stream
#   network_error for glm and glm-coding when not garbled; else an OUTAGE failure,
#   stream_garbled (an event that is not JSON) or stream_unfinished (ended before its
#   protocol's end).
def _unfinished_failure(provider: str, garbled: bool):
    from harness.providers import zai
    from harness.subscription import classify

    if provider in ("glm", "glm-coding") and not garbled:
        return zai.finish_failure("network_error")
    if garbled:
        return classify.Failure(classify.OUTAGE, "the provider's stream had an event that is "
                                "not JSON; nothing after it can be relied on", None,
                                "stream_garbled")
    return classify.Failure(classify.OUTAGE, "the provider's stream ended before the end its "
                            "protocol documents; what arrived is not known to be the whole "
                            "answer", None, "stream_unfinished")


# The proxy's request handler; state is set per Proxy by a subclass (Proxy.__init__).
# Only POST is handled; any other method gets BaseHTTPRequestHandler's 501, unrecorded.
class _Handler(BaseHTTPRequestHandler):
    state: ProxyState = None  # type: ignore[assignment]
    # The request id whose input this handler holds against the task's token limit
    # (_token_check), "" when none.
    _held_tokens = ""

    # Silences the per-request log BaseHTTPRequestHandler writes to stderr.
    def log_message(self, *args: Any) -> None:
        return

    # Records call with status and reason, then answers the client with that status and a
    # JSON error. The record is written first; a client that has gone is told nothing
    # (OSError ignored).
    # Answers a re-hosted entry's request with one turn of its plan conversation
    # (harness.entries.rehost): checked like any request first (provider-hosted tools the
    # entry is not allowed, the run's request limit, the call's request bound), counted as
    # plan usage, recorded with the turn's tokens. Nothing is sent to a provider by this
    # proxy: the plan's own runtime makes the request.
    def _rehost(self, a, grant: Grant, call: CallRecord) -> None:
        from harness.entries import rehost
        from harness.subscription import request_limit
        from harness.subscription.broker import PlanSessionError

        length = _content_length(self.headers)
        body = self.rfile.read(length) if length else b""
        try:
            doc = json.loads(body or b"{}")
        except (ValueError, RecursionError):
            doc = None
        if not isinstance(doc, dict):
            return self._reject(400, "the request is not a JSON object", call)
        mapped = {**grant.model_names, **(getattr(grant, "role_models", None) or {})}
        if mapped and doc.get("model") in mapped:
            doc["model"] = mapped[doc["model"]]
            body = json.dumps(doc).encode()
        protocol = rehost.protocol_of(self.path)
        if self._steer_into(grant, call, protocol, doc=doc):
            body = json.dumps(doc).encode()
        call.hosted_tools = hosted_tools_in(protocol, body)
        barred = [t for t in call.hosted_tools if t not in (grant.hosted_tools or frozenset())]
        if not barred and "web_search" in call.hosted_tools:
            barred = [("web_search (a provider's own web search does not reach a plan's own "
                       "client; this entry's searches go through Haskap's search service)")]
        if barred:
            return self._reject(400, "provider-hosted tools are not allowed for this entry: "
                                     + ", ".join(barred), call)
        try:
            req = rehost.parse(protocol, doc, self.path)
        except rehost.RehostError as exc:
            return self._reject(exc.status, str(exc), call)
        # A Gemini client names its model in its path: the name it was given stands for the
        # run's model (Grant.model_names), as a model field's does.
        req.model = _client_model(grant, req.model)
        call.billing = "subscription"
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        call.model = f"{a.serves}/{req.model}" if req.model else ""
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        n, bound = self.state.count_subscription_request(grant.call_id)
        if bound is not None and n > bound:
            request_limit.untake(call.request_id)
            return self._reject(400, f"this call reached its bound of {bound} requests on "
                                     f"{a.name}; not sent", call)
        conv = self.state.conversation(grant, req)
        try:
            with conv.lock:
                turn = conv.answer(req)
        except rehost.RehostError as exc:
            return self._reject(exc.status, str(exc), call)
        except PlanSessionError as exc:
            return self._reject(502, f"the plan session did not start: {exc}", call)
        self._steer_sent(grant, call)
        answer, out, kind = rehost.encode(req, turn)
        call.status = 200
        call.answered_model = str(answer.get("model") or "")
        call.usage = {"prompt": turn.prompt, "cache_read": 0, "cache_write": 0,
                      "output": turn.output}
        call.tokens = turn.prompt + turn.output
        self.state.record(call)
        with contextlib.suppress(OSError):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    # Waits while ``grant`` is held (its entry paused), at most HOLD_MAX_S.
    # Returns: Why the request is refused after all ("" when it may go on).
    def _wait_while_held(self, grant: Grant) -> str:
        deadline = time.monotonic() + HOLD_MAX_S
        while grant.held:
            why = self.state.refusal_of(grant)
            if why:
                return why
            if time.monotonic() >= deadline:
                return "the entry stayed paused too long"
            time.sleep(HOLD_POLL_S)
        return self.state.refusal_of(grant)

    # Puts the notes of ``grant``'s steering mailbox (harness.entries.steering) into its
    # request: ``doc`` (read already, changed in place) or the body ``self._body`` holds.
    # Returns: Whether the request changed. The notes taken are held on this handler until it
    #   is sent (_steer_sent) or refused (_reject gives them back).
    def _steer_into(self, grant: Grant, call: CallRecord, protocol: str, doc: dict) -> bool:
        self._follow(grant, call, protocol, doc)
        box = self.state.steering.get(grant.grant_id)
        if box is None:
            return False
        _doc, taken, again = box.apply_doc(protocol, doc)
        self._steered(box, taken, again, call)
        return bool(taken or again)

    # _steer_into, on a body not read yet. Returns: the body, changed when notes went in.
    def _steer_body(self, grant: Grant, call: CallRecord, protocol: str, body: bytes) -> bytes:
        self._follow(grant, call, protocol, body)
        box = self.state.steering.get(grant.grant_id)
        if box is None:
            return body
        body, taken, again = box.apply(protocol, body)
        self._steered(box, taken, again, call)
        return body

    # Notes on ``call`` which of its entry's own steps the request (``said``: read, or its body) is of.
    def _follow(self, grant: Grant, call: CallRecord, protocol: str, said) -> None:
        asks = self.state.step_asks.get(grant.grant_id)
        if not asks:
            return
        from harness.entries import steering

        text = steering.instructions(protocol, said)
        call.own_steps = [step for step, pattern in asks if pattern.search(text)][:1]

    def _steered(self, box, taken: list, again: list, call: CallRecord) -> None:
        self._steer = (box, taken)
        call.steering = ([{"note_id": n["id"], "by": n["by"], "again": False} for n in taken]
                         + [{"note_id": i, "by": "", "again": True} for i in again])

    # Records the notes this handler's request took as given by it (it was sent).
    def _steer_sent(self, grant: Grant, call: CallRecord) -> None:
        got = getattr(self, "_steer", None)
        self._steer = None
        if got and got[1]:
            got[0].delivered(got[1], via="proxy", request_id=call.request_id,
                             grant_id=grant.grant_id)

    # Admits ``call`` to its grant's spending cap (ProxyState.cap_admit); the admission is taken
    # back when the handler ends (_cap_release) if no record settled it.
    # Returns: Why it would pass the cap, or "".
    def _cap_admit(self, grant, call) -> str:
        why = self.state.cap_admit(grant, call)
        if not why and getattr(call, "_admit", None):
            if not hasattr(self, "_admitted"):
                self._admitted = []
            self._admitted.append(call)
        return why

    # Takes back every admission this request made that no record settled. Never raises.
    def _cap_release(self) -> None:
        for call in getattr(self, "_admitted", ()):
            self.state.cap_release(call)
        self._admitted = []

    def _reject(self, status: int, reason: str, call: CallRecord) -> None:
        got = getattr(self, "_steer", None)
        if got and got[1]:
            # Not sent: its notes wait for the next request.
            got[0].give_back(got[1])
            call.steering = [s for s in call.steering if s.get("again")]
        self._steer = None
        call.status = status
        call.reason = reason
        if getattr(self, "_hosted_search", None):
            # Searches taken for it: given back when it was refused unsent.
            from harness.entries import search_service

            search_service.settle_hosted(self.state, self._hosted_search, call, None)
        self.state.record(call)
        payload = json.dumps({"error": {"message": reason}}).encode()
        # Recorded first: a client that has gone (its call ended) is told nothing.
        with contextlib.suppress(OSError):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    # Answers one request of Codex Security's Cloud publication (AARDVARK_ROUTE) on an entry's
    # grant: refused unsent (403) without a live grant of an entry in AARDVARK_ENTRIES, for a
    # request its CLI does not make (aardvark_allowed; a query only on a read), or without
    # the person's ChatGPT plan connected (AARDVARK_CONNECT); else sent to
    # AARDVARK_UPSTREAM's Cloud API with their ChatGPT access token (plan_token) and account
    # id (openai_signin.account_id) in place of the grant and any account header the client
    # gave, its body and its Content-Type and Accept as they came; a redirect is never
    # followed. Its answer (status, body, Content-Type, Retry-After and the CLI's
    # Codex-Security-Private-Import-Providers) is passed back; every request is recorded.
    def _aardvark(self, method: str) -> None:
        from harness.runtime import egress_guard
        from harness.subscription import openai_signin

        route, _, query = self.path.partition("?")
        sub = route[len(AARDVARK_ROUTE):]
        token = self._presented_token()
        grant = self.state.grant_for(token) if token else None
        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider="chatgpt", route=route, status=0, billing="subscription")
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        length = _content_length(self.headers)
        body = self.rfile.read(length) if length else b""
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        if grant.entry_id not in AARDVARK_ENTRIES:
            return self._reject(403, "only Codex Security's Cloud commands reach its Cloud API "
                                     "here; not sent", call)
        if not aardvark_allowed(method, sub) or (query and method != "GET"):
            return self._reject(403, f"{method} {sub} is not a request Codex Security's Cloud "
                                     "publication makes; not sent", call)
        key, account = plan_token("chatgpt"), openai_signin.account_id()
        if not key or not account:
            return self._reject(403, AARDVARK_CONNECT, call)
        url = AARDVARK_UPSTREAM["aardvark"].rstrip("/") + sub + (f"?{query}" if query else "")
        req = urllib.request.Request(url, data=body if method == "POST" else None,
                                     method=method)
        for name in ("Content-Type", "Accept"):
            if self.headers.get(name):
                req.add_header(name, str(self.headers.get(name)))
        req.add_header("Authorization", f"Bearer {key}")
        req.add_header("ChatGPT-Account-ID", account)
        req.add_header("User-Agent", wire.user_agent())
        headers: Any = None
        try:
            with egress_guard.urlopen(req, timeout=120, redirects=False) as resp:
                status, out, headers = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                exc.close()
                return self._reject(502, f"Codex Security's Cloud answered with a redirect "
                                         f"(HTTP {exc.code}); it was not followed", call)
            status, out, headers = exc.code, exc.read(), exc.headers
        except egress_guard.LocalOnlyRefused as exc:
            return self._reject(403, str(exc.reason), call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            return self._reject(502, f"Codex Security's Cloud unreachable: {exc}", call)
        call.status = status
        if status >= 400:
            call.reason = f"Codex Security's Cloud answered {status}"
        self.state.record(call)
        with contextlib.suppress(OSError):
            self.send_response(status)
            for name in ("Content-Type", "Retry-After", "Codex-Security-Private-Import-Providers"):
                if headers is not None and headers.get(name):
                    self.send_header(name, headers.get(name))
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    # Answers one request of Codex's connection to ChatGPT's Apps server (APPS_ROUTE) on an
    # entry's grant, as _aardvark does its Cloud API's: refused unsent (403) without a live grant
    # of an entry in AARDVARK_ENTRIES, for anything but a POST of one JSON-RPC message to
    # /ps/mcp that apps_refusal lets through, or without the person's ChatGPT plan; else sent to
    # APPS_UPSTREAM's /ps/mcp with their ChatGPT access token and account id in place of the
    # grant, with the client's MCP headers (its session, protocol version, product and
    # originator); a redirect is never followed. Its answer (JSON or a server-sent event stream,
    # read whole) is passed back with its session header, a tools/list answer keeping only the
    # tools apps_filtered keeps. Each request is recorded, its route naming its method and tool.
    def _apps(self, method: str) -> None:
        from harness.runtime import egress_guard
        from harness.subscription import openai_signin

        route = self.path.split("?", 1)[0]
        token = self._presented_token()
        grant = self.state.grant_for(token) if token else None
        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider="chatgpt", route=route, status=0, billing="subscription")
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        length = _content_length(self.headers)
        body = self.rfile.read(length) if length else b""
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        if grant.entry_id not in AARDVARK_ENTRIES:
            return self._reject(403, "only Codex Security's Cloud reads reach ChatGPT's Apps "
                                     "server here; not sent", call)
        if method != "POST" or route != APPS_ROUTE + "/ps/mcp" or "?" in self.path:
            return self._reject(403, f"{method} {route} is not Codex's Apps connection; not "
                                     "sent", call)
        try:
            doc = json.loads(body)
        except ValueError:
            doc = None
        why = apps_refusal(doc)
        rpc = doc.get("method", "") if isinstance(doc, dict) else ""
        params = doc.get("params") if isinstance(doc, dict) else None
        tool = params.get("name", "") if rpc == "tools/call" and isinstance(params, dict) else ""
        call.route = f"{route}#{rpc}" + (f"/{tool}" if tool else "")
        if why:
            return self._reject(403, f"{why}; not sent", call)
        key, account = plan_token("chatgpt"), openai_signin.account_id()
        if not key or not account:
            return self._reject(403, AARDVARK_CONNECT, call)
        url = APPS_UPSTREAM["apps"].rstrip("/") + "/ps/mcp"
        req = urllib.request.Request(url, data=body, method="POST")
        for name in ("Content-Type", "Accept", "Mcp-Session-Id", "Mcp-Protocol-Version",
                     "X-OpenAI-Product-Sku", "originator", "User-Agent"):
            if self.headers.get(name):
                req.add_header(name, str(self.headers.get(name)))
        req.add_header("Authorization", f"Bearer {key}")
        req.add_header("ChatGPT-Account-ID", account)
        headers: Any = None
        try:
            with egress_guard.urlopen(req, timeout=300, redirects=False) as resp:
                status, out, headers = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                exc.close()
                return self._reject(502, f"ChatGPT's Apps server answered with a redirect "
                                         f"(HTTP {exc.code}); it was not followed", call)
            status, out, headers = exc.code, exc.read(), exc.headers
        except egress_guard.LocalOnlyRefused as exc:
            return self._reject(403, str(exc.reason), call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            return self._reject(502, f"ChatGPT's Apps server unreachable: {exc}", call)
        kind = str(headers.get("Content-Type") or "") if headers is not None else ""
        if rpc == "tools/list" and 200 <= status < 300:
            out = _apps_listing(out, kind)
        call.status = status
        if status >= 400:
            call.reason = f"ChatGPT's Apps server answered {status}"
        self.state.record(call)
        with contextlib.suppress(OSError):
            self.send_response(status)
            for name in ("Content-Type", "Mcp-Session-Id"):
                if headers is not None and headers.get(name):
                    self.send_header(name, headers.get(name))
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    # Answers the one GET the proxy serves: a web search in SearxNG's shape on an entry's
    # search grant (harness.entries.search_service.handle_searxng), recorded as every search
    # is; anything else is 404 and sends nothing.
    # Reads or deletes one of Google's Interactions or Voices (harness.runtime.gemini
    #   RESOURCE) on an entry's grant (_gemini_resource). Returns: whether the path was one.
    def _gemini_read(self) -> bool:
        from harness.runtime import gemini as gemini_mod

        route = self.path.split("?", 1)[0]
        made = gemini_mod.resource_of(route)
        if made is None:
            return False
        self._steer = self._hosted_search = None
        self._held_tokens = ""
        token = self._presented_token()
        self._gemini_resource(self.state.grant_for(token) if token else None, route, made)
        return True

    def do_DELETE(self) -> None:
        try:
            self._delete()
        finally:
            self._cap_release()

    def _delete(self) -> None:
        if not self._gemini_read():
            payload = b'{"error": {"message": "not found"}}'
            with contextlib.suppress(OSError):
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

    def do_GET(self) -> None:
        try:
            self._get()
        finally:
            self._cap_release()

    def _get(self) -> None:
        from harness.entries import search_service
        from harness.runtime import realtime as realtime_mod

        if self.path.split("?", 1)[0] in realtime_mod.ROUTES \
                and "websocket" in str(self.headers.get("Upgrade") or "").lower():
            # OpenAI's Realtime API, a websocket session (harness.runtime.realtime).
            self._steer = self._hosted_search = None
            self._held_tokens = ""
            self.state.busy(True)
            try:
                return self._realtime()
            finally:
                self.state.busy(False)
        if self.path.startswith((AARDVARK_ROUTE + "/", APPS_ROUTE + "/")):
            # Codex Security's Cloud API (_aardvark) or ChatGPT's Apps server (_apps), on the
            # person's ChatGPT sign-in.
            self.state.busy(True)
            try:
                if self.path.startswith(APPS_ROUTE + "/"):
                    return self._apps("GET")
                return self._aardvark("GET")
            finally:
                self.state.busy(False)
        if self._gemini_read():
            return
        if self._openrouter_listing():
            return
        if self._model_listing():
            return
        if not search_service.claims_get(self):
            payload = b'{"error": {"message": "not found"}}'
            with contextlib.suppress(OSError):
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            return
        self.state.busy(True)
        self._held_tokens = ""
        self._steer = None
        self._hosted_search = None
        try:
            search_service.handle_searxng(self)
        finally:
            self.state.busy(False)

    # Answers OpenAI's Realtime API (a websocket upgrade of GET /v1/realtime?model=...) on a grant
    # on the OpenAI connection (a tool route's or an intercepted api.openai.com's, or the run's
    # own): refused unsent without an OpenAI key, while the connection may not send, or for a
    # model with no pinned price; else a websocket of its own to OpenAI with the key (never the
    # grant), and the session passed on both ways, each response counted, reserved before it
    # runs and charged from its usage (harness.runtime.realtime.Meter), each recorded. A response
    # that cannot be reserved is not let run: the client is told why in an error event.
    def _realtime(self) -> None:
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
        refusal = self.state.refusal_of(grant) or self._cap_admit(grant, call)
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

        def reserve(out: int) -> tuple[dict | None, str]:
            rid = "req-" + secrets.token_hex(6)
            why = request_limit.take_one(rid, note=grant.note)
            if why:
                return None, why
            worst = meter.worst(out)
            why = key_spend_cap.refusal(worst)
            reserved = worst
            if not why and ledger is not None:
                _l, reserved, why, _w = ledger.reserve_request(
                    call_id=grant.call_id, request_id=rid, input_usd=worst, output_rate=0.0,
                    requested=1, minimum=1)
            if why:
                request_limit.untake(rid)
                if ledger is not None:
                    ledger.refuse(grant.call_id, why)
                return None, why
            self.state.record_sent({
                "request_id": rid, "call_id": grant.call_id, "grant_id": grant.grant_id,
                "role": grant.role, "provider": "openai", "model": call.model,
                "kind": "realtime", "forwarded_output": out,
                "bound_usd": round(reserved, 6), "refused": ""})
            return {"rid": rid, "reserved": reserved, "t0": time.monotonic()}, ""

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
            key_spend_cap.add(spent if spent is not None else r["reserved"])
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
                            r, why = reserve(meter.max_out)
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

    # Answers a model listing (GET /v1/models, or /models off the OpenRouter connection) on a
    # grant that has the run's model (Grant.model): that model alone, with its limits
    # (model_row), sent nowhere.
    # Returns: Whether the GET was one (answered here); False leaves it to do_GET.
    def _model_listing(self) -> bool:
        route = self.path.split("?", 1)[0].rstrip("/")
        if route not in ("/v1/models", "/models"):
            return False
        token = self._presented_token()
        grant = self.state.grant_for(token) if token else None
        if grant is None or not grant.model or self.state.refusal_of(grant):
            return False
        body = json.dumps({"object": "list", "data": [model_row(grant)]}).encode()
        with contextlib.suppress(OSError):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        return True

    # Answers a GET of OpenRouter's public model listings (/models, /images/models and a model's
    # /endpoints: what a tool whose openrouter.ai is intercepted reads to choose its parameters)
    # on a grant on the OpenRouter connection while that connection may send: fetched from
    # OpenRouter with no key (they are public and cost nothing), and recorded.
    # Returns: Whether the GET was one (answered here); False leaves it to do_GET.
    def _openrouter_listing(self) -> bool:
        from harness.paths import is_loopback, local_only
        from harness.runtime import dispatch_gate, switchgate

        route = self.path.split("?", 1)[0]
        if not _OPENROUTER_LISTING.match(route):
            return False
        token = self._presented_token()
        grant = self.state.grant_for(token) if token else None
        if grant is None or grant.adapter != "openrouter" or self.state.refusal_of(grant):
            return False
        call = CallRecord(grant_id=grant.grant_id, role=grant.role, builder_id=grant.builder_id,
                          provider="openrouter", route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        try:
            ok = dispatch_gate.decide("openrouter", purpose=dispatch_gate.MODEL,
                                      auth=grant.auth, mode="client").ok
        except switchgate.Unknown:
            ok = False
        a = providers.adapter("openrouter")
        base = UPSTREAM.get("openrouter") or (a.endpoint("") if a is not None else "")
        if not ok or not base or (local_only() and not is_loopback(base)):
            self._reject(403, "OpenRouter may not be reached now; not sent", call)
            return True
        req = urllib.request.Request(base + self.path, headers={
            "Accept": "application/json", "User-Agent": "Haskap"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, out = r.status, r.read(16 * 1024 * 1024)
        except urllib.error.HTTPError as e:
            status, out = e.code, e.read(1024 * 1024)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            self._reject(502, f"upstream unreachable: {exc}", call)
            return True
        call.status, call.calculated_usd = status, 0.0
        self.state.record(call)
        with contextlib.suppress(OSError):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        return True

    # Handles one model request (_post), with this thread marked busy until it is
    # recorded, so a stopping proxy can end it and wait for it (cut_upstream).
    def do_POST(self) -> None:
        # Known to the proxy until it is recorded, so a proxy that stops can
        # end it and wait for its record (``ProxyState.cut_upstream``).
        self.state.busy(True)
        self._held_tokens = ""
        self._steer = None
        # The run's searches a provider-hosted web search took (search_service.admit_hosted).
        self._hosted_search = None
        # What a paid search holds of the day's cap on keys (key_spend_cap.hold) until it is charged.
        self._search_held = None
        # The provider's own image tool a request may call: {"taken": pictures reserved,
        #   "price": the most one picture costs} (harness.runtime.images.hosted_bound).
        self._hosted_images = None
        # An OpenRouter request's charges beyond its tokens (harness.providers.openrouter).
        self._openrouter = None
        try:
            self._post()
        finally:
            # The input it held against the task's token limit (_token_check),
            # when nothing settled it: refused, unanswered or answered with no
            # tokens on record.
            if self._held_tokens:
                from harness.subscription import request_limit

                with contextlib.suppress(Exception):   # the hold never ends the handler
                    request_limit.release_tokens(self._held_tokens)
            got = self._steer
            if got and got[1]:
                # Ended before it was sent or refused: its notes wait for the next request.
                with contextlib.suppress(Exception):
                    got[0].give_back(got[1])
            self._cap_release()
            self.state.busy(False)

    # Handles one model request end to end.
    # Enforcement, in order, each refusal recorded and nothing sent upstream:
    # - an hx- token naming a minted grant is required (403); a grant with an adapter is
    #   routed to that adapter only and only on a path it speaks, a grant without one by
    #   ROUTES (403 "route not permitted" otherwise);
    # - dispatch_gate.decide with the connection's current state and the grant's auth:
    #   refused (403, the call ends on a connection failure), unreadable (503);
    # - a route disconnected while this proxy ran, or with no key held (403, 502);
    # - request_limit.take_one, the run's model-request limit, counted before sending (400);
    # - admission: _admit for API billing (token limits, price known, reservation, output
    #   limit) or _admit_subscription (request bound, token limits) (400; the request-limit
    #   slot is released);
    # - _forward under a lease that decides again as the bytes go: a refusal there releases
    #   the reservation at 0 and the request-limit slot taken above (403 or 503).
    # A request with no answer (connection error) keeps its reservation and is answered 502.
    # An answer is accounted (_account) and passed on: JSON with Content-Length, plus
    # Retry-After on an error where the adapter forwards it; a streamed answer through _relay.
    # Returns: None.
    # Errors: Any other exception from a dependency ends the handler without a record.
    def _post(self) -> None:
        from harness.entries import search_service

        if search_service.claims(self):
            # A web search on an entry's search grant: Haskap's search service, each search
            # recorded (harness.entries.search_service).
            return search_service.handle(self)
        if self.path.startswith(AARDVARK_ROUTE + "/"):
            # Codex Security's Cloud API, on the person's ChatGPT sign-in (_aardvark).
            return self._aardvark("POST")
        if self.path.startswith(APPS_ROUTE + "/"):
            # ChatGPT's Apps server, for Codex Security Cloud's reads (_apps).
            return self._apps("POST")
        token = self._presented_token()
        grant = self.state.grant_for(token) if token else None
        route = self.path.split("?", 1)[0]
        from harness.providers.search import key_search
        from harness.runtime import gemini as gemini_mod
        from harness.runtime import images as images_mod

        made = gemini_mod.resource_of(route)
        if made is not None:
            # Google's Interactions and Voices APIs (harness.runtime.gemini): paid by the Gemini
            # API key, as its generateContent is.
            return self._gemini_resource(grant, route, made)
        got = gemini_mod.parse_path(route)
        if got is not None and not (grant is not None and grant.client == "gemini"
                                    and grant.adapter != gemini_mod.PAYER):
            # An entry's own Gemini client (harness.runtime.gemini): paid by the Gemini API
            # key, whatever the run's own connection is.
            return self._gemini(grant, route, got)
        from harness.runtime import cloud_tts as cloud_tts_mod
        from harness.runtime import native_media
        from harness.runtime import speech as speech_mod

        if key_search.is_fixed(grant, route):
            # A paid web search on a vendor's search API (harness.providers.search.key_search).
            return key_search.handle_fixed(self, grant, route)
        media = native_media.kind_of(grant.adapter, route) if grant is not None else ""
        if media:
            # Pictures and speech on a provider's own API, on its key (harness.runtime
            # .native_media): Z.ai's on the GLM API key, DashScope's on the Qwen API key.
            return self._native_media(grant, route, media)
        if cloud_tts_mod.PATH.match(route):
            # Google Cloud Text-to-Speech (harness.runtime.cloud_tts), from an entry's
            # intercepted texttospeech.googleapis.com: paid by the Gemini API key.
            return self._cloud_tts(grant, route)
        if route == speech_mod.ROUTE:
            # An entry's speech with OpenAI's voices (harness.runtime.speech): paid by an OpenAI
            # API key, whatever the run's own connection is.
            return self._speech(grant, route)
        from harness.runtime import transcription as transcription_mod

        if route == transcription_mod.ROUTE:
            # An entry's speech recognised through OpenRouter (harness.runtime.transcription):
            # paid by an OpenRouter API key, whatever the run's own connection is.
            return self._transcription(grant, route)
        from harness.runtime import embeddings as embeddings_mod

        if route in embeddings_mod.ROUTES:
            # An entry's embeddings (harness.runtime.embeddings): OpenAI's own models on an
            # OpenAI API key, anything else Haskap's own embedding model on this computer.
            return self._embeddings(grant, route)
        if route == "/images" and grant is not None and grant.adapter == "openrouter":
            # OpenRouter's own Image API, from a tool whose openrouter.ai is intercepted
            # (harness.runtime.openrouter_images).
            return self._image_native(grant, route)
        if route in images_mod.ROUTES:
            # An entry's images (harness.runtime.images): paid by the connection that makes
            # them, whatever the run's own connection is.
            return self._image(grant, route)
        # A Chat Completions request on a route that speaks only Anthropic Messages (an
        # entry's OpenAI-compatible client on an Anthropic API key): read as Chat
        # Completions, sent as Messages, answered as Chat Completions (chat_messages).
        # Which translation a request takes is harness.providers.translation's to say.
        bridged = crossed = via_messages = False
        if grant is not None and grant.adapter:
            from harness.providers import translation

            a = providers.adapter(grant.adapter)
            how = translation.way(a, route)
            bridged = bool(not grant.rehost and route == translation.CHAT_PATH
                           and how == translation.VIA_MESSAGES)
            # The other way: an entry's Messages or Responses client (Claude Code, Codex) on
            # a provider that does not speak it: read in its own protocol and sent as Chat
            # Completions (harness.entries.rehost), its answer translated back. On a provider
            # that speaks only Messages (Codex on an Anthropic key), that Chat Completions
            # request then goes on as Messages (chat_messages), and its answer comes back the
            # same two steps.
            # (Chat Completions itself is the bridge's, above, never translated twice.)
            crossed = bool(a is not None and not grant.rehost and grant.entry_id
                           and _rehost_path(route) and route != translation.CHAT_PATH
                           and translation.translated(a, route)
                           and not relayed_protocol(grant, route))
            via_messages = crossed and how == translation.VIA_MESSAGES
            provider = (a.id if a is not None and (
                a.protocol_for(route) or relayed_protocol(grant, route) or bridged or crossed
                or (grant.rehost and _rehost_path(route))) else None)
        else:
            a = None
            provider = classify_route(self.path)
            if provider is not None:
                a = providers.adapter(provider)
        call = CallRecord(
            grant_id=grant.grant_id if grant else "<none>",
            role=grant.role if grant else "<unknown>",
            builder_id=grant.builder_id if grant else None,
            provider=provider or (grant.adapter if grant and grant.adapter else "<unknown>"),
            route=route, status=0,
        )
        call._t0 = time.monotonic()  # type: ignore[attr-defined]  # its elapsed_ms

        if grant is None:
            if classify_route(self.path) is None:
                return self._reject(403, f"route not permitted: {call.route}", call)
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            # Its entry is paused: the request waits here, unsent, until it goes on.
            refusal = self._wait_while_held(grant)
        if not refusal:
            # Its step's spending cap (a run's modifier), reached: refused unsent.
            refusal = self._cap_admit(grant, call)
            if refusal:
                return self._reject(400, refusal, call)
        if refusal:
            # A catalog entry's grant after the entry finished, or past its expiry:
            # refused unread and unsent.
            return self._reject(403, refusal, call)
        if provider is None or a is None:
            # An unrecognised route, or one its adapter does not speak: the
            # case this refuses on purpose.
            return self._reject(403, f"route not permitted: {call.route}", call)
        protocol = (a.protocol_for(route) or relayed_protocol(grant, route)
                    or wire.protocol_of(provider))
        if bridged:
            protocol = wire.OPENAI_CHAT
        # The one dispatch decision (harness.runtime.dispatch_gate), with the
        # connection as it is now (never a copy): a connection no longer
        # supported, restricted by the provider's rules, turned off or
        # disconnected, or a paid entry behind a primary without the approved
        # allowance, is refused here, unsent. The request is sent under a lease
        # that decides again as its bytes go (``_forward``), so one turned off
        # between here and there is refused there; one already on its way
        # finishes. The call ends on a failure the chain reads as the
        # connection's, and moves to its next eligible entry or pauses.
        from harness.runtime import dispatch_gate, switchgate

        try:
            # Sent by the plan's own runtime (a relayed or re-hosted entry's request), or by
            # a model client through this proxy.
            decision = dispatch_gate.decide(
                a.id, purpose=grant.purpose, auth=grant.auth,
                mode="runtime" if grant.rehost or relayed_protocol(grant, route) else "client")
        except switchgate.Unknown as exc:
            self.state.note_failure(grant.call_id, limits.classify_http(provider, 503, None))
            return self._reject(503, f"{exc}; not sent", call)
        subscription = decision.billing == dispatch_gate.SUBSCRIPTION
        call.billing = "subscription" if subscription else "api"
        if not decision.ok:
            return self._refused(a, grant, call, decision)
        if a.id in self.state.dropped:
            # Disconnected while this proxy ran and connected again since: the
            # key it held was dropped, and the new one is for a new process (the
            # next run, or this run resumed by the person: a new run).
            return self._turned_off(a, grant, call, switchgate.DISCONNECTED)

        if grant.rehost and grant.rehost in _rehost_plans():
            return self._rehost(a, grant, call)
        # The pinned Claude Code's own request on its plan from a machine (MARKED_RELAY): in its
        # own shape, or refused unsent before the plan's sign-in is read.
        shaped = None
        if provider in MARKED_RELAY and relayed_protocol(grant, route):
            from harness.subscription import claude_relay

            length = _content_length(self.headers)
            shaped = self.rfile.read(length) if length else b""
            why = claude_relay.refusal(self.command, self.path, self.headers, shaped)
            if why:
                return self._reject(403, why + "; not sent", call)
        key = self.state.upstream_key(provider)
        if provider == LOCAL:
            # A local model's server: its address from Settings, a key only when one is saved;
            # a model Haskap runs is started here first when it does not run (its server comes
            # up on demand, never from a button: harness.local_llm.server), and gets no key.
            from harness.providers import local_models

            why = local_models.prepare()
            if why or not local_models.base_url():
                return self._reject(502, (why or "the local model server is not set up "
                                          "(Settings, Models)") + "; not sent", call)
            key = "" if local_models.haskap_way() else (key or "")
        elif not key and shaped is not None:
            from harness.subscription import claude_relay

            return self._reject(502, (claude_relay.why() or "the Claude plan's sign-in cannot "
                                      "be read") + "; not sent", call)
        elif not key:
            return self._reject(502, f"no upstream key for {provider}", call)

        length = _content_length(self.headers)
        body = _named_model(grant, shaped if shaped is not None
                            else (self.rfile.read(length) if length else b""))
        # The model it names, recorded even for a request refused before it is priced.
        call.model = _model_named(a, body)
        bridge = None
        if bridged:
            # Read as Chat Completions and sent on as the Messages request it means; from
            # here on it is an Anthropic request like any other (its hosted tools checked,
            # its searches bounded, its notes added, its output limited and its cost
            # reserved, all in Messages), and only its answer goes back translated.
            from harness.providers import chat_messages

            try:
                doc = json.loads(body or b"{}")
                translated_req = chat_messages.request(doc if isinstance(doc, dict) else {})
            except (ValueError, TypeError, RecursionError) as exc:
                return self._reject(400, f"the request could not be read: {exc}", call)
            opts = doc.get("stream_options") if isinstance(doc.get("stream_options"), dict) \
                else {}
            bridge = chat_messages.Stream(include_usage=opts.get("include_usage") is True)
            body = json.dumps(translated_req).encode()
            protocol, self.path = wire.ANTHROPIC, "/v1/messages"
        # An entry whose client speaks another protocol than the connection (Codex's
        # Responses API or Claude Code's Messages on OpenRouter): its request is read in
        # its own protocol (and checked for hosted tools so), then sent as Chat Completions
        # through this same path, and the answer translated back (harness.entries.rehost).
        translated = None
        if grant.rehost or crossed:
            from harness.entries import rehost

            protocol = rehost.protocol_of(route)
        if grant.hosted_tools is not None:
            # A catalog entry's request: tools the provider would run itself (its web
            # search, code execution...) are invisible to the sandbox and the network
            # rules, so only those the entry is allowed are sent; the request is
            # refused, never quietly changed.
            call.hosted_tools = hosted_tools_in(protocol, body, provider)
            barred = [t for t in call.hosted_tools if t not in grant.hosted_tools]
            if barred:
                return self._reject(400, "provider-hosted tools are not allowed for this "
                                         "entry: " + ", ".join(barred), call)
            if "image_generation" in call.hosted_tools:
                # The provider's own image tool, for an entry that makes images: each picture it
                # may make reserved at the most one costs, and charged for each it made.
                from harness.runtime import images as images_mod

                self._hosted_images = images_mod.hosted_bound()
                if self._hosted_images is None:
                    return self._reject(400, "no price is pinned for the provider's image tool; "
                                             "not sent", call)
            if "web_search" in call.hosted_tools:
                # Its manifest allows the provider's own web search: bounded per request so
                # its cost can be reserved, and counted from the answer.
                from harness.entries import search_service

                body, self._hosted_search, why = search_service.admit_hosted(
                    self.state, grant, protocol, provider, body)
                if why:
                    return self._reject(400, why, call)
        # Steering notes for its step (harness.entries.steering), in its client's protocol.
        body = self._steer_body(grant, call, protocol, body)
        if grant.rehost or crossed:
            try:
                doc = json.loads(body or b"{}")
                translated = rehost.parse(protocol, doc if isinstance(doc, dict) else {},
                                          route)
                # A Gemini client's model, named in its path (Grant.model_names).
                translated.model = _client_model(grant, translated.model)
            except (ValueError, RecursionError, rehost.RehostError) as exc:
                return self._reject(400, f"the request could not be read: {exc}", call)
            chat_req = rehost.to_chat(translated, doc)
            protocol, self.path = wire.OPENAI_CHAT, "/chat/completions"
            if chat_req.get("max_tokens") and not via_messages and not a.output_limit_field:
                # The provider's own field for the limit (OpenAI's models refuse max_tokens and
                # take max_completion_tokens); one that documents max_tokens (output_limit_field)
                # has it written so in _admit.
                wire.set_output_limit(wire.OPENAI_CHAT, chat_req, chat_req["max_tokens"])
            if via_messages:
                from harness.providers import chat_messages

                try:
                    chat_req = chat_messages.request(chat_req)
                except chat_messages.TranslationError as exc:
                    return self._reject(400, f"the request could not be read: {exc}", call)
                protocol, self.path = wire.ANTHROPIC, "/v1/messages"
            body = json.dumps(chat_req).encode()
        if protocol == wire.OPENAI_RESPONSES:
            body = _documented_tool_outputs(body)
        if a.undocumented_fields:
            body = _without_fields(body, a.undocumented_fields)
        if a.tool_schema_unsupported and protocol == wire.OPENAI_CHAT:
            body = _without_schema_keywords(body, a.tool_schema_unsupported)
        if protocol == wire.OPENAI_CHAT and not a.output_limit_field and not grant.rehost:
            body = _own_limit_field(body)
        if a.one_system_message and protocol == wire.OPENAI_CHAT:
            body = _one_system_message(body)
        local_sampled: set[str] = set()
        if a.id == LOCAL and protocol == wire.OPENAI_CHAT:
            # The person's per-model Local generation settings (override for the fields they set),
            # before the thinking guard: a set thinking budget adds a reasoning field, so the guard
            # below then leaves it be (its _REASONING_FIELDS check); Auto adds none, so the guard
            # runs as today.
            body, local_sampled = _local_sampling(body)
        if a.cap_thinking and protocol == wire.OPENAI_CHAT:
            from harness.providers import local_models

            field = local_models.thinking_budget_field()
            body = _thinking_capped(body, field, local_models.window() if field else 0)
        stream, body = _stream_request(protocol, body, not a.reports_stream_usage, a.tool_stream)
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        # The run's model-request limit (harness.subscription.request_limit):
        # counted before it is sent, every role's and retry's alike.
        from harness.subscription import request_limit

        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        if subscription:
            price, refusal = None, self._admit_subscription(a, grant, body, call)
        else:
            price, refusal, body = self._admit(provider, grant, body, call)
        if refusal:
            request_limit.untake(call.request_id)
            return self._reject(400, refusal, call)
        if a.id == LOCAL and protocol == wire.OPENAI_CHAT:
            # Recorded from the final body (the enforced output limit and the thinking guard
            # included), so the run's proxy record shows the sampling a Local request really used.
            call.sampling = _sampling_record(body, local_sampled)
        if grant.purpose == key_search.PURPOSE:
            # A paid search counts in the day's spending at its estimate from here on, so searches
            # at once cannot run past the cap together.
            from harness.runtime import key_spend_cap

            self._search_held, refusal = key_spend_cap.hold(call.reserved_usd)
            if refusal:
                request_limit.untake(call.request_id)
                if self.state.ledger is not None:
                    self.state.ledger.request_done(grant.call_id, call.request_id, 0.0)
                    self.state.ledger.refuse(grant.call_id, refusal)
                return self._reject(400, refusal, call)
        _dispatched.at = None
        if self._hosted_search:
            self._hosted_search["sent"] = True
        try:
            status, out, headers = self._forward(provider, key, body, stream=stream,
                                                 auth=grant.auth, purpose=grant.purpose)
            call.sent_mono = getattr(_dispatched, "at", None)
            self._steer_sent(grant, call)
        except (switchgate.Refused, switchgate.Unknown) as exc:
            # Turned off after the check above, before a byte was written: not
            # sent, so what was reserved for it is released at nothing, and so is
            # its request-limit slot.
            if self._hosted_search:
                self._hosted_search["sent"] = False
            request_limit.untake(call.request_id)
            if self.state.ledger is not None and not subscription:
                self.state.ledger.request_done(grant.call_id, call.request_id, 0.0)
            if self._search_held:
                key_spend_cap.settle(self._search_held, 0.0)
            if subscription:
                with self.state._lock:
                    self.state._sub_forwarded[grant.call_id] = max(
                        0, self.state._sub_forwarded.get(grant.call_id, 0) - 1)
            if isinstance(exc, switchgate.Unknown):
                self.state.note_failure(grant.call_id, limits.classify_http(provider, 503, None))
                return self._reject(503, f"{exc}; not sent", call)
            return self._refused(a, grant, call, exc.decision)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            # It was on its way: its notes count as given (each is kept, so the client's
            # retry carries it again where it was given).
            self._steer_sent(grant, call)
            # No answer: whatever the provider billed for it is unknown, so
            # its reservation, its worst case, stays counted against the call.
            if self.state.ledger is not None and not subscription:
                self.state.ledger.request_done(grant.call_id, call.request_id, None)
            # (A paid search that was not answered stays counted at its estimate, the day's too, as
            # _search_held held it.)
            call.usage_unknown = grant.purpose == key_search.PURPOSE
            if not self.state.stopping:
                self.state.note_failure(grant.call_id, limits.classify_http(
                    provider, 502, None))
            return self._reject(502, "the run ended before the provider answered"
                                if self.state.stopping else f"upstream unreachable: {exc}", call)

        answer = _Answer(provider=provider, protocol=protocol, grant=grant, price=price,
                         call=call, subscription=subscription, bridge=bridge)
        if not isinstance(out, bytes):
            return self._relay(out, answer)
        self._account(answer, status, out, headers)
        kind = "application/json"
        if bridge is not None:
            # Accounted from Anthropic's own answer above; the client reads Chat Completions.
            from harness.providers import chat_messages

            try:
                out = (json.dumps(chat_messages.answer(json.loads(out))).encode()
                       if status == 200 else chat_messages.error(status, out))
            except (ValueError, AttributeError, TypeError):
                out = json.dumps({"error": {"message": "the provider's answer could not be "
                                                       "translated"}}).encode()
                status = 502
        if translated is not None and status == 200:
            try:
                chat_answer = json.loads(out)
                if via_messages:
                    from harness.providers import chat_messages

                    chat_answer = chat_messages.answer(chat_answer)
                _doc, out, kind = rehost.encode(translated,
                                                rehost.from_chat(translated, chat_answer))
            except (ValueError, AttributeError, TypeError):
                out = json.dumps({"error": {"message": "the provider's answer could not be "
                                                       "translated"}}).encode()
                status = 502
        elif translated is not None:
            # The provider's error in the client's own protocol: a Messages client's as
            # Anthropic's, a Responses client's in OpenAI's shape; a prompt longer than the
            # model's window as each client's own provider says it, which the client reads to
            # compact its conversation (Claude Code) or to stop on a full window (Codex).
            from harness.providers import chat_messages

            out = (chat_messages.messages_error(status, out)
                   if translated.protocol == rehost.MESSAGES
                   else chat_messages.responses_error(status, out))
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(out)))
        wait = (headers.get("Retry-After") if status >= 400 and a is not None
                and a.forwards_retry_after and headers is not None else None)
        if wait:
            self.send_header("Retry-After", str(wait))
        self.end_headers()
        self.wfile.write(out)

    # Answers a request the dispatch decision refused: not sent. A decision whose state is
    # not "on" goes to _turned_off; otherwise the call's failure is a REFUSED one with the
    # decision's code, and the client gets 403.
    # Answers an image request (harness.runtime.images.ROUTES) on an entry grant that may make
    # images: the paying connection is the first that makes images and may send now (an OpenAI
    # key), whatever the grant's own route; the request is read for its model and counts,
    # refused unsent without a pinned price, counted against the run's request limit, reserved
    # at its worst case inside the run's spending limit and the day's cap on keys, sent with
    # that connection's key, charged from the usage OpenAI reports (its worst case when it
    # reports none), and recorded. A streamed answer is read whole and passed on as it came.
    # Without a connection that makes images, the client is told what to connect.
    def _image(self, grant: Grant | None, route: str) -> None:
        from harness.runtime import dispatch_gate, key_spend_cap, switchgate
        from harness.runtime import images as images_mod
        from harness.subscription import request_limit

        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider="<images>", route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        if not grant.images:
            return self._reject(403, "this entry does not make images (its manifest's "
                                     "network.images); not sent", call)
        decisions: dict = {}

        def usable(r: str) -> bool:
            if not self.state.upstream_key(r) or r in self.state.dropped:
                return False
            try:
                decisions[r] = dispatch_gate.decide(r, purpose=dispatch_gate.MODEL,
                                                    auth=grant.auth, mode="client")
            except switchgate.Unknown:
                return False
            return decisions[r].ok

        provider = images_mod.payer(usable)
        if not provider:
            why = next((d.reason for d in decisions.values() if not d.ok), "")
            return self._reject(403, images_mod.CONNECT + (f" ({why.rstrip('.')})" if why
                                                           else ""), call)
        call.provider = provider
        call.billing = "api"
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        kind = str(self.headers.get("Content-Type") or "application/json")
        if "\r" in kind or "\n" in kind:
            return self._reject(400, "the request's Content-Type is not one line", call)
        try:
            req = images_mod.read(raw, kind)
        except images_mod.ImageError as exc:
            return self._reject(400, f"the request could not be read: {exc}", call)
        if provider == "openrouter":
            return self._image_openrouter(grant, call, req, kind)
        price = images_mod.price_of(provider, req.model)
        call.model = f"{provider}/{req.model}"
        if price is None:
            return self._reject(400, f"no price is pinned for the image model {req.model}, so "
                                     "its cost cannot be bounded; not sent", call)
        worst = images_mod.worst_usd(price, req)
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        refusal = key_spend_cap.refusal(worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": provider, "model": call.model, "kind": "images",
            "images_asked": req.n, "images_given": req.given,
            "bound_usd": round(reserved if reserved is not None else worst, 6),
            "refused": refusal})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        if refusal:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        saved, self.path = self.path, route
        try:
            status, out, headers = self._forward(provider, self.state.upstream_key(provider) or "",
                                                 req.body, stream=False, auth=grant.auth,
                                                 content_type=req.content_type)
        except (switchgate.Refused, switchgate.Unknown) as exc:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.add(worst)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        finally:
            self.path = saved
        if not isinstance(out, bytes):
            # A streamed answer: read whole (it ends with the picture), then passed on.
            try:
                out = out.read()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
        call.status = status
        usage = images_mod.usage_of(out, req.stream)
        if usage is not None:
            spent = images_mod.cost(price, usage)
            call.usage = {"prompt": int(usage.get("input_tokens") or 0), "cache_read": 0,
                          "cache_write": 0, "output": int(usage.get("output_tokens") or 0)}
        else:
            spent = 0.0 if status in NOT_PROCESSED else worst
        call.calculated_usd = round(spent, 6)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.add(spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", (headers.get("Content-Type") if headers is not None
                                          else None) or ("text/event-stream" if req.stream
                                                         else "application/json"))
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    # Answers a speech request (harness.runtime.speech.ROUTE) on an entry grant that may make
    # speech: paid by an OpenAI API key whatever the grant's own route; read for its model, text
    # and speed, refused unsent without a pinned price, counted against the run's request limit,
    # reserved at its worst case inside the run's spending limit and the day's cap on keys, sent
    # with the key, charged per character (tts-1, tts-1-hd) or from its usage or its audio's
    # length (gpt-4o-mini-tts; its worst case when neither can be told), and recorded. Without an
    # OpenAI key, the client is told what to connect.
    # Answers one embeddings request of an entry's grant (harness.runtime.embeddings): one of
    # OpenAI's own embedding models with an OpenAI API key connected goes to OpenAI on that
    # key, reserved at its worst case inside the run's spending limit and the day's cap on
    # keys and charged from its usage; anything else is answered by Haskap's own embedding
    # model in its confined worker, at $0, nothing sent. Counted against the run's request
    # limit either way, and recorded.
    def _embeddings(self, grant: Grant | None, route: str) -> None:
        from harness.runtime import embeddings as emb
        from harness.runtime import key_spend_cap, switchgate
        from harness.subscription import request_limit

        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider=emb.LOCAL_PROVIDER, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        if not grant.embeddings:
            return self._reject(403, "this entry does not make embeddings (its manifest's "
                                     "network.embeddings); not sent", call)
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        try:
            req = emb.read(raw)
        except emb.EmbeddingError as exc:
            return self._reject(400, f"the request could not be read: {exc}", call)
        price = emb.price_of(req.model)
        paid = price is not None and not self._picture_payer_refusal(grant, emb.PAYER)
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        if not paid:
            refusal = emb.local_refusal(req)
            call.model = f"{emb.LOCAL_PROVIDER}/{emb.local_model() or req.model}"
            if refusal:
                return self._reject(400, refusal, call)
            refusal = request_limit.take_one(call.request_id, note=grant.note)
            if refusal:
                return self._reject(400, refusal, call)
            self.state.record_sent({
                "request_id": call.request_id, "call_id": grant.call_id,
                "grant_id": grant.grant_id, "role": grant.role, "provider": emb.LOCAL_PROVIDER,
                "model": call.model, "kind": "embeddings", "inputs": req.count,
                "bound_usd": 0.0, "refused": ""})
            try:
                out, tokens = emb.answer_locally(req)
            except emb.EmbeddingError as exc:
                return self._reject(502, f"Haskap's embedding model gave no answer: {exc}",
                                    call)
            call.status, call.calculated_usd = 200, 0.0
            call.usage = {"prompt": tokens, "cache_read": 0, "cache_write": 0, "output": 0}
            self.state.record(call)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
            return None
        call.provider, call.billing = emb.PAYER, "api"
        call.model = f"{emb.PAYER}/{req.model}"
        worst = emb.worst_usd(price, raw, req)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        held, refusal = key_spend_cap.hold(worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": emb.PAYER, "model": call.model,
            "kind": "embeddings", "inputs": req.count,
            "bound_usd": round(reserved if reserved is not None else worst, 9),
            "refused": refusal})
        call.reserved_usd = round(reserved, 9) if reserved is not None else None
        if refusal:
            key_spend_cap.settle(held, 0.0)
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        saved, self.path = self.path, "/embeddings"
        try:
            status, out, headers = self._forward(
                emb.PAYER, self.state.upstream_key(emb.PAYER) or "", raw, stream=False,
                auth=grant.auth)
        except (switchgate.Refused, switchgate.Unknown) as exc:
            key_spend_cap.settle(held, 0.0)
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.settle(held, worst)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        finally:
            self.path = saved
        if not isinstance(out, bytes):
            try:
                out = out.read()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
        call.status = status
        if status == 200:
            spent, usage = emb.cost(price, out)
            if spent is None:
                spent = worst
            call.usage = {"prompt": int(usage.get("prompt") or 0), "cache_read": 0,
                          "cache_write": 0, "output": 0}
        else:
            spent = 0.0 if status in NOT_PROCESSED or 400 <= status < 500 else worst
        # Nine places: an embeddings request often costs less than a millionth of a dollar.
        call.calculated_usd = round(spent, 9)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.settle(held, spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", (headers.get("Content-Type") if headers is not None
                                          else None) or "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
        return None

    def _speech(self, grant: Grant | None, route: str) -> None:
        from harness.runtime import key_spend_cap, switchgate
        from harness.runtime import speech as speech_mod
        from harness.subscription import request_limit

        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider=speech_mod.PAYER, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        if not grant.speech:
            return self._reject(403, "this entry does not make speech with OpenAI's voices (its "
                                     "manifest's network.speech); not sent", call)
        refusal = self._picture_payer_refusal(grant, speech_mod.PAYER)
        if refusal:
            from harness.runtime import images as images_mod

            return self._reject(403, speech_mod.CONNECT if refusal == images_mod.CONNECT
                                else refusal, call)
        call.billing = "api"
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        try:
            req = speech_mod.read(raw)
        except speech_mod.SpeechError as exc:
            return self._reject(400, f"the request could not be read: {exc}", call)
        price = speech_mod.price_of(req.model)
        call.model = f"{speech_mod.PAYER}/{req.model}"
        if price is None:
            return self._reject(400, f"no price is pinned for the speech model {req.model}, so "
                                     "its cost cannot be bounded; not sent", call)
        worst = speech_mod.worst_usd(price, req)
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        refusal = key_spend_cap.refusal(worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": speech_mod.PAYER, "model": call.model,
            "kind": "speech", "characters": req.chars,
            "bound_usd": round(reserved if reserved is not None else worst, 6),
            "refused": refusal})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        if refusal:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        saved, self.path = self.path, route
        try:
            status, out, headers = self._forward(
                speech_mod.PAYER, self.state.upstream_key(speech_mod.PAYER) or "", raw,
                stream=False, auth=grant.auth)
        except (switchgate.Refused, switchgate.Unknown) as exc:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.add(worst)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        finally:
            self.path = saved
        if not isinstance(out, bytes):
            try:
                out = out.read()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
        call.status = status
        if status == 200:
            spent, usage = speech_mod.cost(price, req, out)
            if spent is None:
                spent = worst
            call.usage = {"prompt": int(usage.get("prompt") or 0), "cache_read": 0,
                          "cache_write": 0, "output": int(usage.get("output") or 0)}
        else:
            spent = 0.0 if status in NOT_PROCESSED or 400 <= status < 500 else worst
        call.calculated_usd = round(spent, 6)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.add(spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", (headers.get("Content-Type") if headers is not None
                                          else None) or "application/octet-stream")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    # Answers a transcription request (harness.runtime.transcription.ROUTE: OpenRouter's
    # speech-to-text API, as JSON with its audio inline) on an entry grant that may have speech
    # recognised (manifest network.transcription): paid by an OpenRouter API key whatever the
    # grant's own route; read for its model and its audio's length (measured from the WAV or
    # MP3 it holds), refused unsent without a pinned price or for audio that cannot be measured,
    # counted against the run's request limit, reserved at its worst case (its length at the
    # pinned price per hour) inside the run's spending limit and the day's cap on keys, sent
    # with the key, charged at the usage.cost its answer reports (else its length at the
    # pinned price), and recorded. Without an OpenRouter key, the client is told what to
    # connect.
    def _transcription(self, grant: Grant | None, route: str) -> None:
        from harness.runtime import key_spend_cap, switchgate
        from harness.runtime import transcription as tr
        from harness.subscription import request_limit

        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider=tr.PAYER, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        if not grant.transcription:
            return self._reject(403, "this entry does not have speech recognised through "
                                     "OpenRouter (its manifest's network.transcription); not "
                                     "sent", call)
        refusal = self._picture_payer_refusal(grant, tr.PAYER)
        if refusal:
            from harness.runtime import images as images_mod

            return self._reject(403, tr.CONNECT if refusal == images_mod.CONNECT
                                else refusal, call)
        call.billing = "api"
        length = _content_length(self.headers)
        if length > tr.MAX_BYTES:
            return self._reject(400, f"a transcription request is at most {tr.MAX_BYTES} "
                                     "bytes; not sent", call)
        raw = self.rfile.read(length) if length else b""
        try:
            req = tr.read(raw, self.headers.get("Content-Type") or "")
        except tr.TranscriptionError as exc:
            return self._reject(400, f"the request could not be read: {exc}; not sent", call)
        price = tr.price_of(req.model)
        call.model = f"{tr.PAYER}/{req.model}"
        if price is None:
            return self._reject(400, f"no price is pinned for the transcription model "
                                     f"{req.model}, so its cost cannot be bounded; not sent",
                                call)
        worst = tr.worst_usd(price, req)
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        held, refusal = key_spend_cap.hold(worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": tr.PAYER, "model": call.model,
            "kind": "transcription", "seconds": round(req.seconds, 3),
            "bound_usd": round(reserved if reserved is not None else worst, 9),
            "refused": refusal})
        call.reserved_usd = round(reserved, 9) if reserved is not None else None
        if refusal:
            key_spend_cap.settle(held, 0.0)
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        saved, self.path = self.path, route
        try:
            status, out, headers = self._forward(
                tr.PAYER, self.state.upstream_key(tr.PAYER) or "", raw, stream=False,
                auth=grant.auth)
        except (switchgate.Refused, switchgate.Unknown) as exc:
            key_spend_cap.settle(held, 0.0)
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.settle(held, worst)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        finally:
            self.path = saved
        if not isinstance(out, bytes):
            try:
                out = out.read()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
        call.status = status
        if status == 200:
            spent, secs = tr.cost(price, req, out)
            if spent is None:
                spent, call.usage_unknown = worst, True
            # Its audio's billed seconds, where a text request records its prompt tokens.
            call.usage = {"prompt": tr.billed_seconds(secs), "cache_read": 0,
                          "cache_write": 0, "output": 0}
        else:
            spent = 0.0 if status in NOT_PROCESSED or 400 <= status < 500 else worst
        # Nine places: a few seconds of audio cost a few millionths of a dollar.
        call.calculated_usd = round(spent, 9)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.settle(held, spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", (headers.get("Content-Type") if headers is not None
                                          else None) or "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    # Answers a picture or speech request on a provider's own API (harness.runtime.native_media:
    # Z.ai's image generation on a GLM API grant, DashScope's multimodal generation and CosyVoice
    # on a Qwen API grant), paid by that grant's provider key in its saved region: read and
    # priced, refused unsent without a pinned price, counted against the run's request limit,
    # reserved at its worst case inside the run's spending limit and the day's cap on keys, sent
    # to the provider's own endpoint (its server-sent events too), charged from its answer, and
    # recorded.
    def _native_media(self, grant: Grant, route: str, kind: str) -> None:
        from harness.runtime import dispatch_gate, key_spend_cap, switchgate
        from harness.runtime import native_media as nm
        from harness.subscription import request_limit

        provider = grant.adapter
        call = CallRecord(grant_id=grant.grant_id, role=grant.role, builder_id=grant.builder_id,
                          provider=provider, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        a = providers.adapter(provider)
        try:
            decision = dispatch_gate.decide(provider, purpose=dispatch_gate.MODEL,
                                            auth=grant.auth, mode="client")
        except switchgate.Unknown as exc:
            return self._reject(503, f"{exc}; not sent", call)
        if not decision.ok:
            return self._refused(a, grant, call, decision)
        key = self.state.upstream_key(provider)
        if not key or provider in self.state.dropped:
            return self._reject(502, f"no upstream key for {provider}", call)
        call.billing = "api"
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        region = str(self.state.settings_of(provider, key).get("region") or "")
        try:
            req = nm.read(provider, kind, raw, region)
        except nm.MediaError as exc:
            return self._reject(400, f"{exc}; not sent", call)
        call.model = f"{provider}/{req.model}"
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        refusal = key_spend_cap.refusal(req.worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=req.worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": provider, "model": call.model, "kind": req.kind,
            "images_asked": req.images, "characters": req.chars,
            "bound_usd": round(reserved if reserved is not None else req.worst, 6),
            "refused": refusal})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        if refusal:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        try:
            status, out, headers = self._forward(
                provider, key, raw, stream=False, auth=grant.auth, strip_base=nm.STRIP[provider],
                extra_headers=nm.HEADERS.get(provider, ()))
        except (switchgate.Refused, switchgate.Unknown) as exc:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.add(req.worst)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        if not isinstance(out, bytes):
            try:
                out = out.read()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
        call.status = status
        spent = nm.cost(req, status, out)
        call.usage = {"prompt": req.chars, "cache_read": 0, "cache_write": 0, "output": 0}
        call.calculated_usd = round(spent, 6)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.add(spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", (headers.get("Content-Type") if headers is not None
                                          else None) or "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    # Answers a Google Cloud Text-to-Speech request (harness.runtime.cloud_tts.PATH) on an entry
    # grant that uses Gemini (manifest network.gemini) or a grant on the Gemini connection: paid
    # by the Gemini API key, sent to texttospeech.googleapis.com with it as x-goog-api-key (the
    # grant never sent on); read, refused unsent without a pinned price, counted against the
    # run's request limit, reserved at its worst case inside the run's spending limit and the
    # day's cap on keys, charged per character by its voice's family (or per token and second
    # for a Gemini-TTS model), and recorded. Without a Gemini key, the client is told what to
    # connect.
    def _cloud_tts(self, grant: Grant | None, route: str) -> None:
        from harness.runtime import cloud_tts as ct
        from harness.runtime import images as images_mod
        from harness.runtime import key_spend_cap, switchgate
        from harness.subscription import request_limit

        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider=ct.PAYER, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        if not grant.gemini and grant.adapter != ct.PAYER:
            return self._reject(403, "this entry does not use Google's services itself (its "
                                     "manifest's network.gemini); not sent", call)
        refusal = self._picture_payer_refusal(grant, ct.PAYER)
        if refusal:
            return self._reject(403, ct.CONNECT if refusal == images_mod.CONNECT else refusal,
                                call)
        call.billing = "api"
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        try:
            req = ct.read(raw)
        except ct.TTSError as exc:
            return self._reject(400, f"the request could not be read: {exc}", call)
        call.model = f"google-cloud-tts/{req.model or req.voice or 'default'}"
        worst = ct.worst_usd(req)
        if worst is None:
            return self._reject(400, f"no price is pinned for the speech model {req.model}, so "
                                     "its cost cannot be bounded; not sent", call)
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        refusal = key_spend_cap.refusal(worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": ct.PAYER, "model": call.model, "kind": "speech",
            "characters": req.chars,
            "bound_usd": round(reserved if reserved is not None else worst, 6),
            "refused": refusal})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        if refusal:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        # The query without any key= the client sent (its grant): never sent on.
        query = urllib.parse.parse_qsl(self.path.split("?", 1)[1]) if "?" in self.path else []
        query = [(k, v) for k, v in query if k != "key"]
        saved = self.path
        self.path = route + ("?" + urllib.parse.urlencode(query) if query else "")
        try:
            status, out, _headers = self._forward(
                ct.PAYER, self.state.upstream_key(ct.PAYER) or "", raw, stream=False,
                auth=grant.auth, key_header="x-goog-api-key", base_url=CLOUD_TTS_BASE)
        except (switchgate.Refused, switchgate.Unknown) as exc:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.add(worst)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        finally:
            self.path = saved
        if not isinstance(out, bytes):
            try:
                out = out.read()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
        call.status = status
        if status == 200:
            spent = ct.cost(req, out)
            spent = worst if spent is None else spent
            call.usage = {"prompt": req.chars, "cache_read": 0, "cache_write": 0, "output": 0}
        else:
            spent = 0.0          # Google bills only the speech it made
        call.calculated_usd = round(spent, 6)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.add(spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    # Answers an Images API request whose paying connection is OpenRouter (no OpenAI key): sent
    # as one OpenRouter chat request per picture asked for (harness.runtime.openrouter_images),
    # answered in the Images API's shape. Refused unsent for a model OpenRouter's pinned list has
    # no picture price for, or for what its picture models cannot do (a mask).
    def _image_openrouter(self, grant: Grant, call: CallRecord, req, kind: str) -> None:
        from harness.runtime import openrouter_images as ori

        model = ori.model_for(req.model)
        call.model = f"openrouter/{model or req.model}"
        if not model:
            return self._reject(400, f"no price is pinned for the image model {req.model} on "
                                     "OpenRouter, so its cost cannot be bounded; not sent", call)
        try:
            plan = ori.plan(req, req.body, req.content_type, model)
        except (ori.ImageError, ValueError) as exc:
            return self._reject(400, f"{exc}; not sent", call)

        def settle(outs):
            docs, spent, failed = [], 0.0, None
            for status, out in outs:
                try:
                    doc = json.loads(out)
                except (ValueError, TypeError):
                    doc = None
                cost = ori.cost_of(model, doc) if isinstance(doc, dict) else None
                if status == 200 and isinstance(doc, dict):
                    docs.append(doc)
                    spent += plan.worst_each if cost is None else cost
                else:
                    failed = failed or (status, out)
                    spent += cost if cost is not None else (
                        0.0 if status in NOT_PROCESSED else plan.worst_each)
            if failed and not docs:
                return failed[0], failed[1], "application/json", spent
            return (200, ori.answer(docs, req.stream),
                    "text/event-stream" if req.stream else "application/json", spent)

        return self._paid_pictures(grant, call, plan.worst_each, list(plan.requests),
                                   "/chat/completions", settle, images_asked=req.n,
                                   images_given=req.given)

    # Answers OpenRouter's own Image API (POST /images, a tool's intercepted openrouter.ai) on a
    # grant on the OpenRouter connection: read for its model and counts, refused unsent without a
    # pinned picture price, passed on as sent, charged at the cost OpenRouter reports (its worst
    # case when it reports none).
    def _image_native(self, grant: Grant | None, route: str) -> None:
        from harness.runtime import openrouter_images as ori

        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider="openrouter", route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        refusal = self._picture_payer_refusal(grant, "openrouter")
        if refusal:
            return self._reject(403, refusal, call)
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        try:
            req = ori.read_native(raw)
        except ori.ImageError as exc:
            return self._reject(400, f"{exc}; not sent", call)
        call.model = f"openrouter/{req.model}"

        def settle(outs):
            status, out = outs[0]
            cost = ori.native_cost(out)
            return status, out, "application/json", (
                cost if cost is not None else 0.0 if status in NOT_PROCESSED else req.worst)

        return self._paid_pictures(grant, call, req.worst, [raw], ori.NATIVE_ROUTE, settle,
                                   images_asked=req.n, images_given=req.given)

    # Returns: Why ``provider`` may not pay for a grant's pictures now (its key not held, or its
    #   connection's dispatch decision), or "".
    def _picture_payer_refusal(self, grant: Grant, provider: str) -> str:
        from harness.runtime import dispatch_gate, switchgate

        if not self.state.upstream_key(provider) or provider in self.state.dropped:
            from harness.runtime import images as images_mod

            return images_mod.CONNECT
        try:
            d = dispatch_gate.decide(provider, purpose=dispatch_gate.MODEL, auth=grant.auth,
                                     mode="client")
        except switchgate.Unknown as exc:
            return f"{exc}; not sent"
        return "" if d.ok else d.reason.rstrip(".") + ". Not sent."

    # Sends picture requests ``bodies`` to OpenRouter's ``path`` for ``grant``, in order: each
    # counted against the run's request limit, all reserved together at ``worst_each`` apiece
    # inside the run's spending limit and the day's cap on keys, then sent with the OpenRouter
    # key (stopping at the first that fails); ``settle`` turns the answers ([(status, bytes)])
    # into (status, body, content type, dollars spent). A request sent with no answer is charged
    # at its worst case. Recorded once, and answered.
    def _paid_pictures(self, grant: Grant, call: CallRecord, worst_each: float, bodies: list,
                       path: str, settle, *, images_asked: int, images_given: int) -> None:
        from harness.runtime import key_spend_cap, switchgate
        from harness.subscription import request_limit

        call.provider, call.billing = "openrouter", "api"
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        ids = [call.request_id] + ["req-" + secrets.token_hex(6) for _ in bodies[1:]]
        taken: list[str] = []

        def give_back(keep: int = 0) -> None:
            for rid in taken[keep:]:
                request_limit.untake(rid)

        for rid in ids:
            refusal = request_limit.take_one(rid, note=grant.note)
            if refusal:
                give_back()
                return self._reject(400, refusal, call)
            taken.append(rid)
        worst = worst_each * len(bodies)
        refusal = key_spend_cap.refusal(worst)
        reserved = None
        ledger = self.state.ledger
        if not refusal and ledger is not None:
            _limit, reserved, refusal, _waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=worst,
                output_rate=0.0, requested=1, minimum=1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": "openrouter", "model": call.model, "kind": "images",
            "images_asked": images_asked, "images_given": images_given,
            "bound_usd": round(reserved if reserved is not None else worst, 6),
            "refused": refusal})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        if refusal:
            give_back()
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        key = self.state.upstream_key("openrouter") or ""
        outs: list = []
        lost = 0
        saved, self.path = self.path, path
        try:
            for body in bodies:
                try:
                    status, out, _headers = self._forward("openrouter", key, body, stream=False,
                                                          auth=grant.auth)
                except (switchgate.Refused, switchgate.Unknown) as exc:
                    if not outs:
                        give_back()
                        if ledger is not None:
                            ledger.request_done(grant.call_id, call.request_id, 0.0)
                        return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                            f"{exc}; not sent", call)
                    break
                except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                    lost = 1
                    if not outs:
                        if ledger is not None:
                            ledger.request_done(grant.call_id, call.request_id, None)
                        key_spend_cap.add(worst_each)
                        give_back(1)
                        return self._reject(502, f"upstream unreachable: {exc}", call)
                    break
                if not isinstance(out, bytes):
                    try:
                        out = out.read()
                    finally:
                        with contextlib.suppress(Exception):
                            out.close()
                outs.append((status, out))
                if status != 200:
                    break
        finally:
            self.path = saved
        give_back(len(outs) + lost)
        status, out, kind, spent = settle(outs)
        spent += lost * worst_each
        call.status = status
        call.calculated_usd = round(spent, 6)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.add(spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    # Answers a request on Gemini's native API (harness.runtime.gemini) on an entry grant that
    # uses Gemini (or a grant on the Gemini connection itself): paid by the Gemini API key;
    # refused unsent without one (saying what to connect) or without a pinned price; its
    # Google searches counted against the run's search limit and recorded; counted against the
    # run's request limit; reserved at its worst case inside the run's spending limit and the
    # day's cap on keys, its output limit set to what that covers; sent with the key in
    # x-goog-api-key; charged from its usageMetadata (and the searches it ran); recorded. A
    # streamed answer (streamGenerateContent) is passed on as it arrives.
    def _gemini(self, grant: Grant | None, route: str, got) -> None:
        from harness.entries import search_service
        from harness.record import prices
        from harness.runtime import dispatch_gate, key_spend_cap, switchgate
        from harness.runtime import gemini as gm
        from harness.subscription import request_limit

        _version, model, _method, streamed = got
        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider=gm.PAYER, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        refusal = self._cap_admit(grant, call)
        if refusal:
            return self._reject(400, refusal, call)
        if not (grant.gemini or grant.adapter == gm.PAYER):
            return self._reject(403, "this entry does not use Gemini itself (its manifest's "
                                     "network.gemini); not sent", call)
        key = self.state.upstream_key(gm.PAYER)
        decision = None
        if key and gm.PAYER not in self.state.dropped:
            try:
                decision = dispatch_gate.decide(gm.PAYER, purpose=dispatch_gate.MODEL,
                                                auth=grant.auth, mode="client")
            except switchgate.Unknown:
                decision = None
        if not key or decision is None or not decision.ok:
            why = decision.reason.rstrip(".") if decision is not None and not decision.ok \
                else ""
            return self._reject(403, gm.CONNECT + (f" ({why})" if why else ""), call)
        call.billing = "api"
        call.model = f"{gm.PAYER}/{model}"
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        if grant.client == "gemini":
            # Its own model's requests (Gemini CLI on a Gemini API key): steering notes for
            # its step put in, as on every other route (harness.entries.steering).
            raw = self._steer_body(grant, call, "gemini_generate", raw)
        try:
            req = gm.read(model, raw)
        except gm.GeminiError as exc:
            return self._reject(400, f"the request could not be read: {exc}", call)
        price = gm.price_of(model)
        if price is None:
            return self._reject(400, f"no price is pinned for the Gemini model {model}, so "
                                     "its cost cannot be bounded; not sent", call)
        tokens, rate_in, rate_out, search_usd, searches = gm.bounds(price, req)
        hosted = None
        if searches:
            counter = search_service.counter_of(self.state)
            left = counter.left
            n = searches if left is None else min(left, searches)
            if n <= 0 or not counter.take(n):
                return self._reject(400, "this run's web searches are used up; not sent", call)
            hosted = {"taken": n, "protocol": gm.PROTOCOL, "sent": False, "price": search_usd}
            searches = n
        self._hosted_search = hosted
        call.call_id = grant.call_id
        call.request_id = "req-" + secrets.token_hex(6)
        refusal = request_limit.take_one(call.request_id, note=grant.note)
        if refusal:
            return self._reject(400, refusal, call)
        requested = req.max_output or int(gm.extras().get("default_max_output") or 65536)
        input_usd = tokens * rate_in + searches * search_usd
        refusal = key_spend_cap.refusal(input_usd + requested * rate_out)
        ledger = self.state.ledger
        limit, reserved = requested, None
        if not refusal and ledger is not None:
            limit, reserved, refusal, _w = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id, input_usd=input_usd,
                output_rate=rate_out, requested=requested, minimum=prices.MIN_OUTPUT)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": gm.PAYER, "model": call.model, "kind": "gemini",
            "input_tokens_bound": tokens, "forwarded_output": limit if not refusal else 0,
            "searches_reserved": searches,
            "bound_usd": round(reserved, 6) if reserved is not None else None,
            "refused": refusal})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        call.forwarded_output = limit if not refusal else 0
        if refusal:
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.refuse(grant.call_id, refusal)
            return self._reject(400, refusal, call)
        body = gm.with_output_limit(req, limit)
        if "?" in self.path:
            # Its query without a key= the client sent (the grant's, never passed on).
            bare, query = self.path.split("?", 1)
            kept = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(
                query, keep_blank_values=True) if k != "key"])
            self.path = bare + (f"?{kept}" if kept else "")
        if hosted:
            hosted["sent"] = True
        try:
            status, out, _headers = self._forward(gm.PAYER, key, body, stream=streamed,
                                                 auth=grant.auth, strip_base="/v1beta/openai",
                                                 key_header="x-goog-api-key")
        except (switchgate.Refused, switchgate.Unknown) as exc:
            if hosted:
                hosted["sent"] = False
            request_limit.untake(call.request_id)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(503 if isinstance(exc, switchgate.Unknown) else 403,
                                f"{exc}; not sent", call)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, None)
            key_spend_cap.add(reserved or input_usd + requested * rate_out)
            return self._reject(502, f"upstream unreachable: {exc}", call)
        call.status = status
        if isinstance(out, bytes):
            try:
                doc = json.loads(out)
            except (ValueError, TypeError):
                doc = None
            whole = out
        else:
            read = gm.StreamRead()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                while True:
                    data = out.read1(65536)
                    if not data:
                        break
                    read.feed(data)
                    with contextlib.suppress(OSError):
                        self.wfile.write(data)
                        self.wfile.flush()
            finally:
                with contextlib.suppress(Exception):
                    out.close()
            doc = read.answer()
            whole = None
        usage = gm.usage_of(doc)
        if usage:
            spent = gm.cost(price, model, usage)
            call.usage = {"prompt": int(usage.get("promptTokenCount") or 0),
                          "cache_read": int(usage.get("cachedContentTokenCount") or 0),
                          "cache_write": 0,
                          "output": int(usage.get("candidatesTokenCount") or 0)
                          + int(usage.get("thoughtsTokenCount") or 0)}
        else:
            spent = 0.0 if status in NOT_PROCESSED else (reserved or input_usd
                                                         + requested * rate_out)
        if hosted:
            if isinstance(doc, dict) and model and not doc.get("modelVersion"):
                doc = {**doc, "modelVersion": model}
            search_service.settle_hosted(self.state, hosted, call,
                                         json.dumps(doc).encode() if doc is not None else b"")
            spent += call.searches * search_usd
        call.calculated_usd = round(spent, 6)
        call.exceeded = bool(reserved is not None and spent > reserved + 1e-9)
        if ledger is not None:
            ledger.request_done(grant.call_id, call.request_id, spent, grant.role, call.model)
        key_spend_cap.add(spent)
        self.state.record(call)
        if whole is not None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(whole)))
            self.end_headers()
            self.wfile.write(whole)

    # Answers a request on Google's Interactions or Voices API (harness.runtime.gemini.RESOURCE)
    # on an entry grant that uses Gemini, paid by the Gemini API key: making an interaction or
    # a voice (POST to the collection) is counted against the run's request limit, reserved at
    # its worst case inside the run's spending limit (gemini.made_bounds, at its model's pinned
    # rates) and charged from the usage its answer reports; reading, listing, cancelling or
    # deleting one runs no model and is passed on as it is. Refused unsent without the key,
    # without Gemini for this entry, or without a pinned price.
    def _gemini_resource(self, grant: Grant | None, route: str, made) -> None:
        from harness.runtime import dispatch_gate, key_spend_cap, switchgate
        from harness.runtime import gemini as gm
        from harness.subscription import request_limit

        kind, ident, cancel = made
        method = self.command
        call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                          role=grant.role if grant else "<unknown>",
                          builder_id=grant.builder_id if grant else None,
                          provider=gm.PAYER, route=route, status=0)
        call._t0 = time.monotonic()  # type: ignore[attr-defined]
        if grant is None:
            return self._reject(403, "no valid grant presented", call)
        refusal = self.state.refusal_of(grant)
        if not refusal and grant.held:
            refusal = self._wait_while_held(grant)
        if refusal:
            return self._reject(403, refusal, call)
        if method == "POST" and not ident and not cancel:
            refusal = self._cap_admit(grant, call)
            if refusal:
                return self._reject(400, refusal, call)
        if not (grant.gemini or grant.adapter == gm.PAYER):
            return self._reject(403, "this entry does not use Gemini itself (its manifest's "
                                     "network.gemini); not sent", call)
        key = self.state.upstream_key(gm.PAYER)
        decision = None
        if key and gm.PAYER not in self.state.dropped:
            try:
                decision = dispatch_gate.decide(gm.PAYER, purpose=dispatch_gate.MODEL,
                                                auth=grant.auth, mode="client")
            except switchgate.Unknown:
                decision = None
        if not key or decision is None or not decision.ok:
            why = decision.reason.rstrip(".") if decision is not None and not decision.ok \
                else ""
            return self._reject(403, gm.CONNECT + (f" ({why})" if why else ""), call)
        call.billing = "api"
        length = _content_length(self.headers)
        raw = self.rfile.read(length) if length else b""
        makes = method == "POST" and not ident and not cancel
        reserved, rate_in, rate_out, ledger = None, 0.0, 0.0, self.state.ledger
        held = None
        if makes:
            try:
                doc = json.loads(raw or b"{}")
                if not isinstance(doc, dict):
                    raise gm.GeminiError("not a JSON object")
                if doc.get("stream") is True:
                    raise gm.GeminiError("a streamed interaction is not offered yet")
                model, chars, out_max = gm.made_bounds(kind, doc)
            except gm.GeminiUnbounded as exc:
                return self._reject(403, str(exc), call)
            except (ValueError, gm.GeminiError) as exc:
                return self._reject(400, f"the request could not be read: {exc}", call)
            call.model = f"{gm.PAYER}/{model}"
            price = gm.price_of(model)
            if price is None:
                return self._reject(400, f"no price is pinned for the Gemini model {model}, "
                                         "so its cost cannot be bounded; not sent", call)
            rates = price.rates_for(chars)
            rate_in, rate_out = rates.input / 1e6, rates.output / 1e6
            worst = (chars + 1000) * rate_in + out_max * rate_out
            call.call_id = grant.call_id
            call.request_id = "req-" + secrets.token_hex(6)
            refusal = request_limit.take_one(call.request_id, note=grant.note)
            if refusal:
                return self._reject(400, refusal, call)
            held, refusal = key_spend_cap.hold(worst)
            if not refusal and ledger is not None:
                _limit, reserved, refusal, _w = ledger.reserve_request(
                    call_id=grant.call_id, request_id=call.request_id,
                    input_usd=(chars + 1000) * rate_in, output_rate=rate_out,
                    requested=out_max, minimum=1)
            call.reserved_usd = round(reserved, 6) if reserved is not None else None
            if refusal:
                key_spend_cap.settle(held, 0.0)
                request_limit.untake(call.request_id)
                if ledger is not None:
                    ledger.refuse(grant.call_id, refusal)
                return self._reject(400, refusal, call)
        if "?" in self.path:
            bare, query = self.path.split("?", 1)
            kept = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(
                query, keep_blank_values=True) if k != "key"])
            self.path = bare + (f"?{kept}" if kept else "")
        try:
            status, out, _headers = self._forward(gm.PAYER, key, raw, auth=grant.auth,
                                                 strip_base="/v1beta/openai",
                                                 key_header="x-goog-api-key", method=method)
        except (switchgate.Refused, switchgate.Unknown, urllib.error.URLError, OSError,
                http.client.HTTPException) as exc:
            if makes:
                # (What may have been sent is charged at its worst.)
                key_spend_cap.settle(held, 0.0 if isinstance(
                    exc, (switchgate.Refused, switchgate.Unknown)) else worst)
                request_limit.untake(call.request_id)
                if ledger is not None:
                    ledger.request_done(grant.call_id, call.request_id, 0.0)
            return self._reject(502, f"not sent: {exc}", call)
        call.status = status
        whole = out if isinstance(out, bytes) else out.read()
        if makes:
            try:
                answer = json.loads(whole)
            except (ValueError, TypeError):
                answer = None
            used = gm.made_usage(answer)
            if used:
                spent = used[0] * rate_in + used[1] * rate_out
                call.usage = {"prompt": used[0], "cache_read": 0, "cache_write": 0,
                              "output": used[1]}
            else:
                spent = 0.0 if status in NOT_PROCESSED else (reserved or 0.0)
            call.calculated_usd = round(spent, 6)
            if ledger is not None:
                ledger.request_done(grant.call_id, call.request_id, spent, grant.role,
                                    call.model)
            key_spend_cap.settle(held, spent)
        self.state.record(call)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(whole)))
        self.end_headers()
        self.wfile.write(whole)

    def _refused(self, a, grant: Grant, call: CallRecord, decision) -> None:
        if decision.state != "on":
            return self._turned_off(a, grant, call, decision.state)
        from harness.subscription import classify as _classify

        self.state.note_failure(grant.call_id, _classify.Failure(
            _classify.REFUSED, decision.reason, 403, decision.code))
        return self._reject(403, decision.reason.rstrip(".") + ". Not sent.", call)

    # Answers 403 for a request on a connection turned off or disconnected, not sent.
    # Side effects: For a disconnected one, drops this proxy's key for it (drop_route);
    #   notes the call's failure as the connection's (chain.turned_off_failure); records the
    #   call.
    def _turned_off(self, a, grant: Grant, call: CallRecord, state: str = "off") -> None:
        from harness.providers import chain as chain_mod
        from harness.runtime import switchgate

        gone = state == switchgate.DISCONNECTED
        if gone:
            # A process that was not told (started from an older copy of the
            # keys) drops the key the first time it is refused.
            self.state.drop_route(a.id)
        self.state.note_failure(grant.call_id,
                                chain_mod.turned_off_failure(a.id, disconnected=gone))
        return self._reject(403, f"{a.name} was "
                            + ("disconnected" if gone else "turned off")
                            + " in Model providers; not sent", call)

    # Accounts for an answer, whole or streamed (out is then the tally in the shape of a
    # whole answer, wire.StreamTally).
    # Side effects: Sets the record's status, tokens, answered model and failure; updates
    #   the call's failures; reconciles the cost with the ledger (API) or the token counts
    #   (subscription); tells output_allowance; notes the request's input and output tokens
    #   in the run's request ledger (the reported usage, else the measured input estimate
    #   for a success or an unknown outcome); for a subscription, notes the request in
    #   usage_windows (errors ignored); marks whether the route was turned off or
    #   disconnected while the request was on its way; records the call.
    def _account(self, answer: _Answer, status: int, out: bytes, headers) -> None:
        call, grant = answer.call, answer.grant
        call.status = status
        call.tokens = _extract_usage(out)
        if getattr(self, "_hosted_search", None):
            # The provider's own searches: what the answer reports is counted (and charged
            # below on an API key), the rest given back to the run.
            from harness.entries import search_service

            search_service.settle_hosted(self.state, self._hosted_search, call, out)
        try:
            doc = json.loads(out)
        except (ValueError, TypeError):
            doc = None
        call.answered_model = wire.answered_model(doc)
        call.refusal = wire.refusal(answer.protocol, doc)
        failure = limits.classify_http(answer.provider, status, doc,
                                       limits.reset_from_headers(headers))
        if failure is not None:
            call.failure = failure.view()
            with self.state._lock:
                self.state.failures[grant.call_id] = failure
        with self.state._lock:
            if call.failure:
                self.state.last_failed[grant.call_id] = self.state.failures.get(grant.call_id)
            else:
                self.state.last_failed.pop(grant.call_id, None)
        if answer.subscription:
            self._reconcile_subscription(answer.protocol, out, call)
        else:
            self._reconcile(answer.provider, grant, out, answer.price, call)
        from harness.runtime import output_allowance

        output_allowance.answered(grant.grant_id, call)
        # Its input and output tokens in the run's ledger (the input
        # allowance, harness.subscription.token_enforcement): as reported, or
        # at the request's measured input when the answer reported none.
        from harness.subscription import request_limit

        u = call.usage or {}
        request_limit.note_tokens(
            # (``prompt`` holds the cached part: wire.Counts.)
            call.request_id, input=int(u.get("prompt") or 0) if u
            else (getattr(self, "_input_est", 0) if status < 400 or call.usage_unknown else 0),
            output=int(u.get("output") or 0), cached=int(u.get("cache_read") or 0),
            basis="reported" if u else "estimate")
        if answer.subscription and status:
            # A proxied subscription's answer, in Haskap's own count of the
            # route (harness.providers.usage_windows, its one count).
            from harness.providers import usage_windows

            with contextlib.suppress(OSError, ValueError, TypeError):
                usage_windows.note(grant.adapter or answer.provider, None, requests=1,
                                   input_tokens=int(u.get("prompt") or 0) if u else None,
                                   output_tokens=int(u.get("output") or 0) if u else None)
        state = _state_since(grant.adapter or answer.provider)
        call.in_flight_when_turned_off = state == "off"
        call.in_flight_when_disconnected = state == "disconnected"
        self.state.record(call)

    # Passes a streamed answer on one server-sent event at a time and accounts for it
    # from its own events (wire.StreamTally), exactly once.
    # The cost goes on the ledger before the event that makes the answer whole is passed
    # on, so a role that finishes on its last event is settled against the cost, not a
    # reservation. A stream that ends before its usage arrives keeps its reservation. If the
    # client goes away, the rest is still read for its usage. A stream that is not a whole
    # answer (ended before its protocol's end, or an event that is not JSON, after which
    # nothing more is passed on) or that ends with an abnormal finish reason (ABNORMAL_FINISH)
    # is ended with an error event the client raises on and recorded as failed.
    # Returns: None.
    # Side effects: Writes to the client; closes resp.
    def _relay(self, resp, answer: _Answer) -> None:
        tally = wire.StreamTally(answer.protocol)
        accounted = False
        client = True
        broke = ""

        # Whether the stream is not a whole answer: it had an event that is not JSON, or it
        # ended before its protocol's end (Anthropic message_stop, a Chat Completions finish
        # reason, a Responses API terminal event) without an error event of the provider's own,
        # which the client already has.
        def unfinished() -> bool:
            return tally.garbled or (tally.error is None and not tally.ended)

        # Accounts for the stream once (later calls do nothing): sets the record's reason and
        # failure for an abnormal finish, a garbled stream, an error event, an unfinished stream
        # or missing usage, then calls _account with the tally.
        def account() -> None:
            nonlocal accounted
            if accounted:
                return
            accounted = True
            ended = None
            if tally.stop in wire.ABNORMAL_FINISH:
                answer.call.reason = ("the stream ended abnormally (finish_reason "
                                      f"{tally.stop}); the client was given an error, not an answer")
                from harness.providers import zai

                ended = zai.finish_failure(tally.stop)
            elif tally.garbled:
                ended = _unfinished_failure(answer.provider, True)
                answer.call.reason = ("the stream had an event that is not JSON; nothing after "
                                      "it was passed on and the client was given an error, "
                                      "not an answer")
            elif tally.error is not None:
                answer.call.reason = "the stream ended with an error: " + (
                    wire.error_message(tally.error) or "no detail")
            elif unfinished():
                ended = _unfinished_failure(answer.provider, False)
                answer.call.reason = ("the stream ended before the end its protocol documents"
                                      + ("" if tally.final else
                                         " (before the provider reported its usage)")
                                      + (f" ({broke})" if broke else "")
                                      + "; the client was given an error, not an answer")
            elif not tally.final:
                answer.call.reason = ("the stream ended before the provider reported its usage"
                                      + (f" ({broke})" if broke else ""))
            if ended is not None:
                answer.call.failure = ended.view()
                with self.state._lock:
                    self.state.failures[answer.grant.call_id] = ended
            self._account(answer, resp.status, json.dumps(tally.answer()).encode("utf-8"),
                          resp.headers)

        # Writes data to the client and flushes; after a write error the client is treated as
        # gone and nothing more is written.
        def send(data: bytes) -> None:
            nonlocal client
            if not client or not data:
                return
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except OSError:
                client = False

        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.headers.get("Content-Type") or "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
        except OSError:
            client = False
        try:
            while True:
                try:
                    data = resp.read1(65536)
                except (OSError, http.client.HTTPException) as exc:
                    broke = f"{type(exc).__name__}: {exc}"[:200]
                    break
                if not data:
                    break
                stopped = False
                for event in tally.feed(data):
                    if tally.stop in wire.ABNORMAL_FINISH:
                        # The answer ended abnormally (Z.ai's finish_reason
                        # network_error, model_context_window_exceeded or
                        # sensitive). Its usage is still the run's cost, but a
                        # client library may read the chunk as a normal stop
                        # and take half an answer for the whole one: it is
                        # given an error instead, and the call is recorded as
                        # failed.
                        account()
                        send(_stream_error(answer.client_protocol, tally.stop))
                        stopped = True
                        break
                    if tally.garbled:
                        # Not JSON: nothing from here on is passed on (a
                        # client library may drop everything after such a
                        # line, the error that ends the stream too, as
                        # litellm's Anthropic parser does), but the rest is
                        # still read for the usage it reports.
                        continue
                    if tally.final and tally.ended:
                        # The event that makes the answer whole: what it cost
                        # is on the ledger before the client has it.
                        account()
                    # A bridged stream: each Messages event as the Chat Completions
                    # chunks it means (none for some).
                    send(answer.bridge.event(event) if answer.bridge is not None else event)
                if stopped:
                    break
            rest = tally.rest()
            if tally.stop not in wire.ABNORMAL_FINISH:
                if unfinished():
                    # Not a whole answer: the client is given an error, so it
                    # retries or fails instead of acting on part of one. A
                    # fragment of an event the stream broke off in is not
                    # passed on (it would run into the error event).
                    account()
                    send(_stream_error(answer.client_protocol, "network_error")
                         if not tally.garbled and answer.provider in ("glm", "glm-coding")
                         else wire.stream_error(answer.client_protocol, answer.call.reason,
                                                "stream_garbled" if tally.garbled
                                                else "stream_unfinished"))
                else:
                    account()
                    send(answer.bridge.event(rest) if answer.bridge is not None else rest)
        finally:
            with contextlib.suppress(Exception):
                resp.close()
            account()

    # Admits an API-billed request: measures it, applies the token checks, reserves its
    # worst case with the run's ledger, records it as sent, and sets its output limit.
    # Returns: (price or None, refusal or "", body to forward).
    # Refused: a token check (_token_check); with a ledger, a model with no price in the
    # run's table, a request asking for pricing the table does not model, or the ledger's
    # reservation refusal. Without a ledger nothing is reserved and no price is required.
    # The output limit forwarded is the smallest of the client's (or the model's own on the
    # connection, _model_output_limit, or prices.DEFAULT_OUTPUT_LIMIT),
    # HASKAP_MAX_OUTPUT_TOKENS, the call's output allowance and
    # what the reservation covers. A body that is not JSON is forwarded unchanged.
    # Side effects: requests.jsonl row (record_sent); ledger.reserve_request or
    #   ledger.refuse.
    def _admit(self, provider: str, grant: Grant, body: bytes, call: CallRecord):
        from harness.record import prices

        try:
            doc = json.loads(body) if body else {}
        except (ValueError, RecursionError):
            doc = {}
        size = prices.measure(provider, doc)
        ledger = self.state.ledger
        snap = getattr(ledger, "prices", None)
        a = providers.adapter(provider)
        if a is not None and grant.adapter:
            # An adapter's request is priced as that adapter's model, never by
            # a bare name that another provider's model could also have.
            ref = size.model if size.model.startswith(a.serves + "/") else f"{a.serves}/{size.model}"
            price = (snap.models.get(ref) if snap is not None else prices.price_of(ref))
            if price is None and grant.purpose == "search":
                # A paid search's own small model, which the run did not name: its pinned price.
                price = prices.price_of(ref)
            if price is None and a.id == LOCAL:
                # The person's own server bills nobody: $0 a token, and still every request
                # counted and held to the run's limits.
                price = prices.OWN_SERVER
            full = ref
        else:
            price = snap.price(size.model, provider) if snap is not None else prices.price_of(
                f"{provider}/{size.model}")
            full = snap.full_name(size.model, provider) if snap is not None else ""
        call.model = full or size.model
        routing_refusal = ""
        more = self._openrouter = None
        if provider == "openrouter":
            # Any model on OpenRouter's pinned price list (an entry's own tools name their
            # own), its per-request, picture and search charges reserved with its tokens
            # (harness.providers.openrouter).
            from harness.providers import openrouter

            if price is None:
                price = openrouter.price_of(size.model)
                if price is not None:
                    call.model = full = "openrouter/" + openrouter._base(size.model)
            try:
                doc = openrouter.bound_request(
                    doc, price, input_tokens=size.bound_tokens, one_hour=size.one_hour_cache,
                    searches=bool(getattr(self, "_hosted_search", None)))
                body = json.dumps(doc).encode("utf-8")
                more = self._openrouter = openrouter.charges(doc, len(size.images))
            except ValueError as exc:
                routing_refusal = str(exc)
        # A request that names no output limit is held to the model's on this connection
        # (capabilities.limits: as the provider reported it for the account, else Haskap's
        # notes, else models.dev), and only without one to DEFAULT_OUTPUT_LIMIT.
        requested = (size.max_output
                     or _model_output_limit(grant.adapter or provider, full or size.model)
                     or (more.max_output if more is not None else 0)
                     or prices.DEFAULT_OUTPUT_LIMIT)
        # The configured bound (``HASKAP_MAX_OUTPUT_TOKENS``) lowers the limit
        # before the reservation, which lowers it further to what the
        # allowance covers: the smallest of the three is forwarded.
        owner = prices.owner_output_bound()
        if owner is not None:
            requested = min(requested, owner)
        # A call with its own output allowance (harness.runtime.output_allowance):
        # no more than one answer's limit and than what is left of it.
        from harness.runtime import output_allowance

        allowance = output_allowance.of_grant(grant.grant_id)
        if allowance is not None:
            requested = allowance.limit(requested)
        limit, reserved, waited, refusal = requested, None, 0.0, ""
        rate_in = rate_out = 0.0
        if price is not None:
            rate_in, rate_out = price.bound_rates(size.bound_tokens, one_hour=size.one_hour_cache)
        minimum = prices.MIN_OUTPUT
        if more is not None:
            # Pictures (or speech) out at their own rate, and a request that may make pictures
            # reserved at its whole output limit, as the images route reserves its worst case.
            rate_out = max(rate_out, more.output_rate)
            if more.whole:
                minimum = requested
        # The context one request may carry and the run's input allowance
        # (harness.subscription.token_enforcement): measured, never sent past.
        token_refusal = self._token_check(grant, call, size, requested)
        if routing_refusal:
            refusal = routing_refusal
        elif token_refusal:
            refusal = token_refusal
        elif ledger is not None and price is None:
            refusal = (f"no price is known for {size.model} in this run's price table, so the "
                       "request was not sent")
        elif ledger is not None and size.unmodelled:
            refusal = (f"this request asks for {', '.join(size.unmodelled)}, which the run's price "
                       "table does not model, so its cost cannot be bounded; not sent")
        elif day_refusal := self._day_cap(price, size, rate_in, rate_out, requested):
            # The spending cap for pay-per-use keys (harness.runtime.key_spend_cap): a day's
            # spending on keys, across every run and conversation.
            refusal = day_refusal
        elif ledger is not None:
            hosted = getattr(self, "_hosted_search", None) or {}
            limit, reserved, refusal, waited = ledger.reserve_request(
                call_id=grant.call_id, request_id=call.request_id,
                # The provider's own searches it may start, at their pinned price.
                input_usd=size.bound_tokens * rate_in
                + int(hosted.get("taken") or 0) * float(hosted.get("price") or 0.0)
                + float(hosted.get("content_usd") or 0.0) + self._hosted_images_worst() + (more.extra_usd if more is not None else 0.0),
                output_rate=rate_out,
                requested=requested, minimum=minimum)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": provider, "model": call.model,
            "input_tokens_est": size.input_tokens, "input_tokens_bound": size.bound_tokens,
            "images": [list(i) for i in size.images], "image_tokens": size.image_tokens,
            "max_output_tokens": size.max_output, "forwarded_output": limit if not refusal else 0,
            "bound_usd": round(reserved, 6) if reserved is not None else None,
            "waited_s": round(waited, 2), "refused": refusal, "output_bound": owner})
        call.reserved_usd = round(reserved, 6) if reserved is not None else None
        call.forwarded_output = limit if not refusal else 0
        if refusal:
            if ledger is not None and not token_refusal:
                ledger.refuse(grant.call_id, refusal)
            return price, refusal, body
        if a is not None and a.output_limit_field and doc and not refusal:
            # A provider that documents its own field for the output limit
            # (Z.ai: ``max_tokens``, not the ``max_completion_tokens`` the
            # client library sends): the limit goes in that field only, so it
            # is the one the provider enforces and the reservation covers.
            for name in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
                doc.pop(name, None)
            doc[a.output_limit_field] = limit
            body = json.dumps(doc).encode("utf-8")
        elif limit != size.max_output and doc:
            # The provider enforces this limit: what the reservation covers.
            _set_output_limit(provider, doc, limit)
            body = json.dumps(doc).encode("utf-8")
        return price, "", body

    # Returns: The most the provider's own image tool may add to this request's cost (0 when
    #   it may not be called).
    def _hosted_images_worst(self) -> float:
        imgs = getattr(self, "_hosted_images", None) or {}
        return int(imgs.get("taken") or 0) * float(imgs.get("price") or 0.0)

    # The spending cap for pay-per-use keys (harness.runtime.key_spend_cap) for a request at
    # ``price`` (None: not known) that may cost up to its input bound at ``rate_in`` and
    # ``requested`` output tokens at ``rate_out``, with the provider's own searches it may start.
    # Returns: The refusal, or "" (also when no cap is set).
    def _day_cap(self, price, size, rate_in: float, rate_out: float, requested: int) -> str:
        from harness.runtime import key_spend_cap

        if price is None:
            return key_spend_cap.refusal(None)
        hosted = getattr(self, "_hosted_search", None) or {}
        more = getattr(self, "_openrouter", None)
        worst = (size.bound_tokens * rate_in + int(requested or 0) * rate_out
                 + int(hosted.get("taken") or 0) * float(hosted.get("price") or 0.0)
                 + float(hosted.get("content_usd") or 0.0) + _Handler._hosted_images_worst(self)
                 + (more.extra_usd if more is not None else 0.0))
        return key_spend_cap.refusal(worst, estimate=bool(hosted.get("own_row")))

    # Checks a request's measured input against its model's context window (leaving room
    # for requested output tokens, token_enforcement.context_limit) and the run's input
    # token limit; the input is measured as text at observe.CHARS_PER_TOKEN characters a
    # token plus the image tokens. An unknown window is not checked. Within the limit the
    # measured input is held for the request (request_limit.hold_tokens, one check and
    # hold under the ledger's lock) until its tokens are noted (_account) or the handler
    # gives it back (do_POST), so requests sent at once cannot pass the limit together.
    # Returns: The refusal detail, or "".
    # Side effects: Sets self._input_est (read by _account) and self._held_tokens (the
    #   request id holding input); on a refusal notes the call's failure.
    def _token_check(self, grant: Grant, call: CallRecord, size, requested: int = 0,
                     plan: bool = False) -> str:
        from harness.context import observe
        from harness.subscription import request_limit, token_enforcement

        self._input_est = (-(-int(size.text_chars or 0) // observe.CHARS_PER_TOKEN)
                           + int(size.image_tokens or 0))
        limit = token_enforcement.context_limit(grant.adapter or call.provider,
                                                call.model or size.model, requested)
        code = ""
        if limit is not None and self._input_est > limit:
            code = token_enforcement.CONTEXT_CODE
            detail = (f"a request of the {grant.role} call would carry about "
                      f"{self._input_est:,} input tokens, more than {call.model or size.model} "
                      f"can take with room for its answer ({limit:,}); it was not sent, and "
                      "nothing was cut")
        elif plan:
            # A plan's use is not capped by Haskap (the owner's decision): no task token limit,
            # only the model's own window above.
            pass
        else:
            allowed = token_enforcement.run_input_limit()
            got = request_limit.hold_tokens(call.request_id, self._input_est, allowed)
            if got is None:
                self._held_tokens = call.request_id
            else:
                code = token_enforcement.RUN_INPUT_CODE
                detail = token_enforcement.run_input_words(
                    got["input"], allowed, self._input_est, before=got["before"],
                    unknown=int(got.get("unknown") or 0), held=int(got.get("held") or 0))

        if not code:
            return ""
        self.state.note_failure(grant.call_id, token_enforcement.failure(code, detail))
        return detail

    # Admits a subscription-billed request: no dollars are reserved and the output limit
    # is not changed, but the call's request bound (HASKAP_PLAN_MAX_REQUESTS) and the token
    # checks apply, and the request is recorded before it is sent.
    # Returns: The refusal, or "".
    # Side effects: Counts the attempt; counts it as admitted when not refused; writes a
    #   requests.jsonl row.
    def _admit_subscription(self, a, grant: Grant, body: bytes, call: CallRecord) -> str:
        from harness.record import prices

        try:
            doc = json.loads(body) if body else {}
        except (ValueError, RecursionError):
            doc = {}
        size = prices.measure(a.id, doc)
        call.model = f"{a.serves}/{size.model}" if size.model else ""
        n, bound = self.state.count_subscription_request(grant.call_id)
        refusal = (f"this call reached its bound of {bound} requests on {a.name}; not sent"
                   if bound is not None and n > bound else "")
        refusal = refusal or self._token_check(grant, call, size, size.max_output or 0, plan=True)
        if not refusal:
            with self.state._lock:
                self.state._sub_forwarded[grant.call_id] = (
                    self.state._sub_forwarded.get(grant.call_id, 0) + 1)
        self.state.record_sent({
            "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
            "role": grant.role, "provider": a.id, "model": call.model, "billing": "subscription",
            "input_tokens_est": size.input_tokens, "input_tokens_bound": size.bound_tokens,
            "images": [list(i) for i in size.images], "image_tokens": size.image_tokens,
            "max_output_tokens": size.max_output, "forwarded_output": size.max_output or 0,
            "bound_usd": None, "waited_s": 0.0, "refused": refusal})
        call.forwarded_output = size.max_output or 0
        return refusal

    # Fills in a subscription answer's token counts and truncation; no dollar cost. Usage is
    # unknown when a successful answer reports none.
    def _reconcile_subscription(self, protocol: str, out: bytes, call: CallRecord) -> None:
        try:
            doc = json.loads(out)
        except (ValueError, TypeError):
            doc = None
        counts = wire.usage(protocol, doc)
        call.truncated = wire.truncated(protocol, doc)
        if counts is not None:
            call.usage = {"prompt": counts.prompt, "cache_read": counts.cache_read,
                          "cache_write": counts.cache_write + counts.cache_write_1h,
                          "output": counts.output}
        call.usage_unknown = counts is None and call.status < 400

    # Fills in an API answer's token counts and calculated cost, and tells the ledger in
    # place of the reservation. Usage in an answer is charged, error or not; without usage a
    # NOT_PROCESSED status costs 0 and anything else is unknown (None: the reservation
    # stays counted). A known usage with no price costs 0. Marks exceeded when the cost is
    # above the reservation.
    def _reconcile(self, provider: str, grant: Grant, out: bytes, price, call: CallRecord) -> None:
        from harness.record import prices

        try:
            doc = json.loads(out)
        except (ValueError, TypeError):
            doc = None
        usage = prices.usage_from_response(provider, doc)
        cost: float | None = 0.0 if call.status in NOT_PROCESSED else None
        call.truncated = truncated(provider, doc)
        if usage is not None:
            call.usage = {"prompt": usage.prompt, "cache_read": usage.cache_read,
                          "cache_write": usage.cache_write + usage.cache_write_1h,
                          "output": usage.output}
            cost = price.cost(usage) if price is not None else 0.0
            hosted = getattr(self, "_hosted_search", None)
            if provider == "openrouter":
                # What OpenRouter reports it charged (tokens, searches, pictures and the
                # request together), else its usage at the pinned prices with its charges.
                from harness.providers import openrouter

                reported = openrouter.reported_cost(doc)
                cost = reported if reported is not None else openrouter.cost(
                    price, usage, getattr(self, "_openrouter", None), call.searches,
                    float((hosted or {}).get("price") or 0.0))
                hosted = None
            if hosted:
                # The provider's own searches, at their pinned price (search_service).
                cost += call.searches * float(hosted.get("price") or 0.0)
            imgs = getattr(self, "_hosted_images", None)
            if imgs:
                # The pictures its image tool made (each at the most one costs; a stream's
                # tally does not list them, so it is charged as reserved).
                from harness.runtime import images as images_mod

                made = images_mod.hosted_made(doc)
                cost += (made if made is not None else int(imgs["taken"])) * float(imgs["price"])
            call.calculated_usd = round(cost, 6)
            call.exceeded = bool(call.reserved_usd is not None and cost > call.reserved_usd + 1e-9)
        call.usage_unknown = cost is None
        if self.state.ledger is not None:
            self.state.ledger.request_done(grant.call_id, call.request_id, cost,
                                           grant.role, call.model)
        # Today's spending on keys (harness.runtime.key_spend_cap): its cost, or what was
        # reserved for it when the answer reported no usage.
        from harness.runtime import key_spend_cap

        held = getattr(self, "_search_held", None)
        if held:
            # A paid search: in place of its estimate, what it cost (the estimate, when unknown).
            key_spend_cap.settle(held, cost if cost is not None else call.reserved_usd)
        else:
            key_spend_cap.add(cost if cost is not None else call.reserved_usd)

    # Returns: The hx- token from Authorization: Bearer or x-api-key, or None.
    def _presented_token(self) -> str | None:
        # (Gemini's own clients send their key as x-goog-api-key, or as a key= query.)
        for header, prefix in (("authorization", "bearer "), ("x-api-key", ""),
                               ("x-goog-api-key", "")):
            raw = self.headers.get(header)
            if not raw:
                continue
            value = raw[len(prefix):] if prefix and raw.lower().startswith(prefix) else raw
            if value.startswith("hx-"):
                return value
        if "?" in self.path:
            query = urllib.parse.parse_qs(self.path.split("?", 1)[1])
            value = (query.get("key") or [""])[0]
            if value.startswith("hx-"):
                # Never sent on: the query is rewritten without it before the request leaves.
                return value
        return None

    # Sends a request upstream with the route's credential and returns the answer.
    # Returns: (status, body bytes or, for a 200 text/event-stream answer to a streamed
    #   request, the open response, headers or None). Answered without sending: 403 when
    #   the key's saved region has no endpoint in this build; 403 in a local-only process
    #   for a non-loopback URL. A redirect is answered 502 and never followed (it would
    #   carry the key elsewhere).
    # Errors: switchgate.Refused (TurnedOff, Disconnected) or switchgate.Unknown through
    #   the lease, before a byte of the request is written; URLError, OSError or
    #   HTTPException through urllib when no answer arrives.
    # Sent to UPSTREAM's entry for the route and region, else the adapter's official
    # endpoint for the region (in a local-only process, the loopback-only endpoint override
    # when set), with the client's path and query. Headers: Content-Type, the client headers
    # the adapter documents (without CR or LF), and the adapter's credential headers;
    # nothing else the client sent, so the agent's token never goes upstream.
    def _forward(self, provider: str, key: str, body: bytes,
                 stream: bool = False, auth=None,
                 content_type: str = "application/json", strip_base: str = "",
                 key_header: str = "", base_url: str = "",
                 extra_headers: tuple[str, ...] = (),
                 purpose: str = "model", method: str = "POST") -> tuple[int, Any, Any]:
        a = providers.adapter(provider)
        from harness.paths import is_loopback, local_only

        # The key's own region (Moonshot's and Z.ai's international and China
        # platforms are separate accounts), saved with it: its endpoint and no
        # other. A region this build does not know sends nothing.
        saved_with = self.state.settings_of(provider, key)
        region = saved_with.get("region") or ""
        slot = f"{provider}:{region}" if region else provider
        official = a.endpoint(region) if a is not None else ""
        if region and not official:
            return 403, json.dumps({"error": {"message": f"no endpoint for the region {region!r} "
                                                         "saved with this key; not sent"}}).encode(), None
        # (``base_url``: another of the provider's APIs on its own host, such as Google Cloud
        # Text-to-Speech on a Google API key.)
        base = base_url or UPSTREAM.get(slot) or official or plan_base(provider)
        if not base and provider == LOCAL:
            # The person's own server, at the address saved in Settings (read now), or the
            # server Haskap started for the model it runs (prepared before this request).
            from harness.providers import local_models

            base = local_models.base_url()
        if local_only() and not is_loopback(base):
            # A local-only process (the demo, isolated development state)
            # whose provider stand-in is named by the loopback-only endpoint
            # override goes there, with the adapter's own path: a check's own
            # process cannot be handed UPSTREAM in memory. An UPSTREAM already
            # pointed at a local listener wins.
            from urllib.parse import urlsplit

            from harness.runtime.provider_keys import _override_base

            local = _override_base(slot)
            if local and a is not None:
                base = local + urlsplit(official).path.rstrip("/")
        if strip_base:
            # A route's other API on the same host (Gemini's native API beside its
            # OpenAI-compatible endpoint): the root without that endpoint's own path.
            base = base.removesuffix(strip_base)
        url = base + self.path

        if local_only() and not is_loopback(url):
            # A demo or stand-in pointed at a real provider by mistake: refused
            # unsent (403 is a documented refusal, counted at $0).
            return 403, json.dumps({"error": {"message": "this instance only reaches local "
                                                         "stand-ins; the request was not sent"}}).encode(), None
        req = urllib.request.Request(url, data=body if method in ("POST", "PUT", "PATCH")
                                     else None, method=method)
        req.add_header("Content-Type", content_type)
        client = getattr(self, "headers", None)
        # A relayed plan's client's own headers (PLAN_RELAY_HEADERS: only its relayed requests
        # are sent on its route from here).
        own = PLAN_RELAY_HEADERS.get(provider, ())
        for name in ((*a.client_headers, *extra_headers, *own) if a is not None and client is not None
                     else ()):
            # The few client headers the route documents for a request's
            # features (Anthropic's ``anthropic-beta``); nothing else the
            # client sent is passed on.
            value = client.get(name)
            if value and "\n" not in value and "\r" not in value:
                req.add_header(name, value)
        sent = (a.headers(key, saved_with) if a is not None else
                {"Authorization": f"Bearer {key}", "User-Agent": wire.user_agent()})
        if key_header and key:
            # The key in the header that API documents (Gemini's native x-goog-api-key).
            sent = {k: v for k, v in sent.items() if k != "Authorization"}
            sent[key_header] = key
        if own and client is not None and client.get("User-Agent"):
            # Its own client identity, as it sent it (the request is its own, not Haskap's).
            sent = {k: v for k, v in sent.items() if k.lower() != "user-agent"}
        for name, value in sent.items():
            req.add_header(name, value)
        from harness.runtime import egress_guard

        # Each request is written under a lease on its connection's switch
        # (harness.runtime.switchgate): read when the bytes go, never before;
        # with the generation the key was read under and the key's fingerprint,
        # so a key from before a Disconnect is refused even once the
        # connection is made again (a queued retry, a stale copy).
        from harness.runtime.provider_keys import fingerprint as _fingerprint

        lease = functools.partial(_dispatch_lease, provider,
                                  generation=self.state.generations.get(provider),
                                  fingerprint=_fingerprint(key) if key else None,
                                  purpose=purpose, auth=auth, mode="client")
        try:
            # A redirect is never followed: it would carry the key elsewhere.
            resp = egress_guard.urlopen(req, timeout=a.answer_timeout if a is not None else 300,
                                      redirects=False, handlers=(
                _TrackedHTTP(self.state, lease), _TrackedHTTPS(self.state, lease)))
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                exc.close()
                return 502, json.dumps({"error": {"message": (
                    f"the provider answered with a redirect (HTTP {exc.code}); it was not "
                    "followed, so the key went nowhere else")}}).encode(), None
            return exc.code, exc.read(), exc.headers
        except egress_guard.LocalOnlyRefused as exc:
            return 403, json.dumps({"error": {"message": str(exc.reason)}}).encode(), None
        kind = resp.headers.get("Content-Type") or ""
        if stream and resp.status == 200 and ("text/event-stream" in kind or not kind):
            # Open, for ``_relay`` to pass on as it arrives. An error, or an
            # answer that came back whole although a stream was asked for, is
            # read whole like any other. A streamed answer that names no type
            # (OpenAI's on a ChatGPT plan, observed 2026-11-14) is still the
            # stream asked for: read as one, so its usage is counted, and
            # anything in it that is not an event ends it as garbled.
            return resp.status, resp, resp.headers
        with resp:
            return resp.status, resp.read(), resp.headers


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


# Returns: The route's switch state now (on, off or disconnected), for a request sent
#   while it was on; on when the route is empty or its state cannot be read.
def _state_since(route: str) -> str:
    from harness.runtime import switchgate

    if not route:
        return switchgate.ON
    try:
        return switchgate.state_of(route)
    except switchgate.Unknown:
        return switchgate.ON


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


# urllib HTTPS handler that opens _TrackedTLSConnection with the given state and lease,
# using the handler's TLS context (urllib's default verification).
class _TrackedHTTPS(urllib.request.HTTPSHandler):
    # Stores the proxy state (or _Untracked) and the lease factory.
    def __init__(self, state: ProxyState, lease=None) -> None:
        super().__init__()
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
