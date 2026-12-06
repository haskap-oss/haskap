# harness/providers/__init__.py
# Purpose: Declares one adapter per way of reaching a model (endpoint, protocol, credential, billing, card) and lookups over them.
# Used by: harness.agents (chain, image_gate, roles, sdk_stages, spec),
#   harness.catalog.capabilities, harness.cli, harness.context.observe, harness.decide
#   (image_inspection, postrun), harness.delegation (package, agents), harness.github.drafts,
#   harness.providers (accounts, availability, check_command, connections, last_used, limits, quota,
#   quota_kimi, usage_command), harness.record.prices, harness.research (evidence_gate, fetch,
#   routes, run, search, search_policy, search_switch), harness.review.families, harness.runtime
#   (agent_profiles, credentials, dispatch_gate, profile_defaults, provider_keys, proxy, recommend,
#   switchgate), harness.subscription (broker, claude_code, claude_runtime, claude_signin,
#   continuation, kimi_server, kimi_signin, openai_signin, plan_role, policy), harness.ui
#   (connections, plain, search_settings_view, search_view, server, story), harness.workflow
#   (agents, connection_problems, resolve, v4).
# An adapter says what the harness needs to know about one route to a provider: its
# endpoint and wire protocol, its credential and how it is presented, how it is
# billed (per token or against a subscription, from the capability registry) and
# which Model providers card shows it. Code asks the adapter rather than branching on
# a provider name. A model reference is ``<adapter id>/<model id>``, so a subscription
# alias and an API model are different references even from the same company
# (``kimi-code/kimi-for-coding`` is not ``kimi/kimi-k3``), and a role moves from one to
# the other only through an entry of its agent's chain. The ChatGPT plan and the
# Claude subscription share their model ids with an API adapter (``models_of``): an
# ``openai/...`` or ``anthropic/...`` model is billed by the connection its chain
# entry names (``policy.RunBilling.backend_for``). Adding a provider: an adapter here,
# its models in ``harness/catalog/models.yaml`` and, for per-token routes, its prices
# in ``config/prices.yaml``.

from __future__ import annotations

import re
from dataclasses import dataclass, field

from harness.providers import wire

# The account identifiers a provider documents as request headers, by the
# field a person fills in: OpenAI's (developers.openai.com/api/reference/overview:
# "If you belong to more than one organization or access projects through a
# legacy user API key, pass a header") and Anthropic's
# (platform.claude.com/docs/en/manage-claude/authentication: "If your API key
# isn't scoped to a workspace, you must specify the workspace ID in the
# ``anthropic-workspace-id`` header for each request"). Neither provider
# documents the IDs' format, so only a shape safe in a header is required.
ID_HEADERS = {"organization": "OpenAI-Organization", "project": "OpenAI-Project",
              "workspace": "anthropic-workspace-id"}
ID_SHAPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")

# The protocols the egress proxy forwards, each with the request paths the
# model client posts to (litellm, through the SDK). A path outside its
# adapter's protocol is refused.
PROTOCOL_PATHS: dict[str, tuple[str, ...]] = {
    wire.ANTHROPIC: ("/v1/messages",),
    wire.OPENAI_CHAT: ("/chat/completions",),
    wire.OPENAI_RESPONSES: ("/responses",),
}

API, SUBSCRIPTION = "api", "subscription"

# One of a provider's separately run platforms (Moonshot's and Z.ai's international
# and China sites): its own accounts, keys and endpoint. A key is saved with the
# region it was made on and sent to that region's endpoint only
# (``harness.runtime.provider_keys``).
@dataclass(frozen=True)
class Region:
    id: str
    label: str
    base_url: str
    check_url: str = ""
    # Where its keys are made, for the card's one-line explanation.
    console: str = ""


GLOBAL = "global"


# One route to a provider's models. Frozen declaration; the fields' comments say what
# each one controls. ``unsupported`` marks a connection kept only so old runs read as
# they did.
@dataclass(frozen=True)
class Adapter:
    id: str
    name: str
    # The Model providers card this route appears on, and its label there.
    card: str
    card_label: str
    protocols: tuple[str, ...]              # wire protocols the proxy forwards
    base_url: str                           # endpoint root the request path is appended to
    env: str = ""                           # credential name (key store, environment)
    # How the key is presented: "bearer" (Authorization: Bearer) or "x-api-key".
    auth: str = "bearer"
    extra_headers: tuple[tuple[str, str], ...] = ()
    # A free request that says whether the credential is accepted (a model
    # listing), as a full URL; "" when the provider documents none.
    check_url: str = ""
    # A separate authenticated check when the model list is public.
    credential_check_url: str = ""
    key_prefix: int = 3                     # leading characters that name a key's kind
    # How the model client is told to speak to this route: the litellm
    # provider prefix put in front of the model id.
    client_prefix: str = "openai"
    # Whose model ids this route serves: its own, or another adapter's
    # (the ChatGPT plan serves OpenAI's).
    models_of: str = ""
    # What a subscription route's usage is counted in, as the provider
    # exposes it; per-token routes are counted in dollars at pinned prices.
    usage_units: str = ""
    # Whether the provider documents a way to read a limit's reset time.
    reports_reset: bool = False
    # Who documents no model list for this route (the program or service, in
    # words), or "" when the route has one to read.
    no_model_list: str = ""
    # Whether a streamed Chat Completions answer reports its usage in its last
    # chunk without being asked (Z.ai documents it so and documents no
    # ``stream_options``, so none is added); OpenAI sends it only when asked.
    reports_stream_usage: bool = False
    # The field a request's output limit is written in, when the provider
    # documents one that is not OpenAI's ``max_completion_tokens`` (which the
    # Chat Completions client library sends): Z.ai documents ``max_tokens``
    # only. "" leaves the protocol's own field (``wire.set_output_limit``).
    output_limit_field: str = ""
    # Whether a streamed request that offers tools asks for the tool calls'
    # arguments in pieces (Z.ai's documented ``tool_stream: true``; without it
    # a tool call arrives whole in one chunk, so a reply carried in a tool
    # call's argument cannot be shown while it is written).
    tool_stream: bool = False
    # Whether an error answer's ``Retry-After`` is passed on to the client, so
    # the client library waits the time the provider asked for before it
    # sends the request again (Z.ai's 1302 and 1305 are answered with it).
    forwards_retry_after: bool = False
    # Request fields the client library sends that the provider does not document,
    # removed before the request is forwarded, so it stays inside the provider's
    # documented API: Z.ai documents no ``prompt_cache_key`` (the OpenHands SDK sets
    # one on every call, and litellm 1.110 passes it on to OpenAI-compatible APIs).
    undocumented_fields: tuple[str, ...] = ()
    # JSON Schema keywords removed from a Chat Completions request's tool parameters (at
    # every depth, never a property's own name) because the provider refuses them: Gemini's
    # OpenAI-compatible API reads parameters as OpenAPI and answers 400 "Unknown name" for
    # ``$schema`` and ``propertyNames`` (Claude Code's tools carry both). Neither changes what a
    # tool takes: ``$schema`` names a draft, ``propertyNames`` limits keys' names.
    tool_schema_unsupported: tuple[str, ...] = ()
    # Whether a Chat Completions request is sent with one system message, first: the leading
    # system (and developer) messages joined into one, and any later one sent as a user message
    # where it was. A local server renders messages with its model's own chat template, and
    # Qwen3.5's (llama.cpp, vLLM) refuses a second system message or a later one (500 "System
    # message must be at the beginning"); Pydantic AI sends its instructions as several.
    one_system_message: bool = False
    # Seconds the proxy waits for the provider's next bytes before it answers 502 (timed out).
    # A request that is not streamed gets nothing until its whole answer is written: a hosted
    # API writes one well inside the default; a local server on a computer's CPU (a 4B model at
    # ~20 tokens a second, thinking first) can take far longer, so a local one is given an hour,
    # still ended by the run's own time limit and by Stop like any request.
    answer_timeout: float = 300.0
    # The ``reasoning_effort`` values, in order, of a Chat Completions request of Haskap's own
    # that needs only a short answer (the safety check's verdict, harness.runtime.risk_model):
    # the next is asked for when the server refuses one (400). A local model that thinks first
    # (Qwen3.5) spends a 400-token verdict on thinking and never answers; "none" turns that off
    # on llama.cpp, Ollama and vLLM (enable_thinking=false), and "low" is the least gpt-oss
    # takes (vLLM's Harmony refuses "none"). Empty: the request carries no effort.
    brief_effort: tuple[str, ...] = ()
    # Whether a request's thinking is capped at half its own output limit, in the field the
    # server reads (local_models.thinking_budget_field), when the request sets no reasoning
    # control of its own. A local model that thinks first (Qwen3.5) otherwise spends a whole
    # limit thinking and answers with nothing (GPT Researcher's 4000 tokens, live 2026-11-23).
    cap_thinking: bool = False
    notes: tuple[str, ...] = field(default_factory=tuple)
    # The provider's separately-run platforms, the default (international)
    # first; empty for a provider with one. ``base_url`` and ``check_url``
    # are the first region's.
    regions: tuple[Region, ...] = ()
    # Optional account identifiers the provider documents as request headers,
    # saved beside the key (not secret) and sent to this route only:
    # ``(field, header)``: OpenAI's Organization and Project IDs, Anthropic's
    # Workspace ID (``ID_HEADERS``).
    id_fields: tuple[str, ...] = ()
    # Request headers a client sets that are passed on to this route, by
    # name (Anthropic's ``anthropic-beta``); every other client header is
    # dropped and the adapter's own are sent.
    client_headers: tuple[str, ...] = ()
    # A connection Haskap no longer supports, as one sentence ("" while it is
    # supported). Declared still, so old runs that used it read as they did
    # (its name, models and prices); offered nowhere, never eligible, refused
    # where a request would leave (``supported``). No adapter is marked so at
    # present (the GLM API, once marked, is offered again).
    unsupported: str = ""
    # For a subscription run by a pinned runtime: the plan path's session
    # provider that runs it (``harness.subscription.broker.Session``), the
    # runtime's declaration in config/toolchains.yaml, and its name as a
    # reason says it. The one connection -> runtime table: every other is
    # derived from these (``sessions``).
    session: str = ""
    toolchain: str = ""
    runtime_name: str = ""

    # Whose model ids this route serves: ``models_of``, else its own id.
    @property
    def serves(self) -> str:
        return self.models_of or self.id

    # API or SUBSCRIPTION: how the connection is billed, as the capability registry
    # records it (by connection, never by what its credential looks like).
    @property
    def route(self) -> str:
        from harness.catalog import capabilities

        return SUBSCRIPTION if capabilities.billing_of(self.id) == capabilities.SUBSCRIPTION \
            else API

    # The family of the models it serves, from the registry (GLM through Claude Code is
    # GLM's, not Anthropic's).
    @property
    def family(self) -> str:
        from harness.catalog import capabilities

        return capabilities.family_of(self.id)

    # The named region (the default when ``region_id`` is empty), or None for an unknown
    # one or a provider with none.
    def region(self, region_id: str | None = None) -> Region | None:
        if not self.regions:
            return None
        if not region_id:
            return self.regions[0]
        return next((r for r in self.regions if r.id == region_id), None)

    # The endpoint root a key saved for ``region_id`` is sent to: the region's own, never
    # another's; ``base_url`` for no region; "" for an unknown region.
    def endpoint(self, region_id: str | None = None) -> str:
        if not region_id:
            return self.base_url
        r = self.region(region_id) if self.regions else None
        if r is None:
            return ""
        return self.base_url if r is self.regions[0] else r.base_url

    # The credential check URL of the region (the default when empty); "" for an unknown
    # region.
    def model_list_url(self, region_id: str | None = None) -> str:
        if not region_id:
            return self.check_url
        r = self.region(region_id) if self.regions else None
        if r is None:
            return ""
        return self.check_url if r is self.regions[0] else r.check_url

    # Every request path the proxy accepts for this route.
    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(p for proto in self.protocols for p in PROTOCOL_PATHS.get(proto, ()))

    # The protocol of a request path (query ignored), or None when the path is not one of
    # this route's.
    def protocol_for(self, path: str) -> str | None:
        bare = path.split("?", 1)[0]
        return next((proto for proto in self.protocols
                     if bare in PROTOCOL_PATHS.get(proto, ())), None)

    # The headers that authenticate a request to this route: Haskap's own User-Agent
    # (``wire.user_agent``), the key as ``x-api-key`` or a Bearer token, the adapter's
    # fixed headers, and the identifiers saved with the key (``id_fields``) when they
    # match ``ID_SHAPE``.
    def headers(self, key: str, settings: dict | None = None) -> dict[str, str]:
        out = {"User-Agent": wire.user_agent()}
        if not key:
            # A route whose key is optional (a local model's server started without one).
            pass
        elif self.auth == "x-api-key":
            out[self.auth] = key
        else:
            out["Authorization"] = f"Bearer {key}"
        out.update(dict(self.extra_headers))
        for name in self.id_fields:
            value = str((settings or {}).get(name) or "")
            if value and ID_SHAPE.match(value):
                out[ID_HEADERS[name]] = value
        return out


# Moonshot's and Z.ai's international and China platforms: separate accounts,
# balances and keys, each with its own endpoint.
# * Kimi Platform (platform.kimi.ai/docs/api/errors.md, 2026-10-10): "Keys
#   issued on platform.kimi.ai are independent from keys issued on other
#   regional Kimi platforms. Mixing keys across platforms returns 401."
# * Kimi Code (www.kimi.com/code/docs/en/, 2026-10-10): OpenAI-compatible
#   "China: https://api.kimi.com/coding/v1 Overseas: https://api.kimi.ai/coding/v1".
# * Z.ai / Zhipu BigModel (docs.z.ai/devpack/quick-start; docs.bigmodel.cn
#   coding-plan FAQ and quick-start, 2026-10-10): api.z.ai and open.bigmodel.cn,
#   each with /api/paas/v4 (pay-as-you-go) and /api/anthropic (Coding Plan).
KIMI_PLATFORM_REGIONS = (
    Region(GLOBAL, "International", "https://api.moonshot.ai/v1",
           "https://api.moonshot.ai/v1/models", "platform.kimi.ai"),
    Region("cn", "China", "https://api.moonshot.cn/v1", "https://api.moonshot.cn/v1/models",
           "platform.kimi.com"),
)
KIMI_CODE_REGIONS = (
    Region(GLOBAL, "International", "https://api.kimi.ai/coding/v1", "", "kimi.ai"),
    Region("cn", "China", "https://api.kimi.com/coding/v1", "", "kimi.com"),
)
ZAI_API_REGIONS = (
    Region(GLOBAL, "International", "https://api.z.ai/api/paas/v4", "", "z.ai"),
    Region("cn", "China", "https://open.bigmodel.cn/api/paas/v4", "", "bigmodel.cn"),
)
ZAI_CODING_REGIONS = (
    Region(GLOBAL, "International", "https://api.z.ai/api/anthropic", "", "z.ai"),
    Region("cn", "China", "https://open.bigmodel.cn/api/anthropic", "", "bigmodel.cn"),
)


# Alibaba Cloud Model Studio (DashScope), pay per use, OpenAI-compatible: each region its own
# endpoint, keys and models ("Each region has its own endpoint, API Key, and model list. These
# cannot be used across regions", alibabacloud.com/help/en/model-studio/regions, Nov 2026). The
# region's DashScope domain is the one its regions table gives for existing integrations
# (dashscope-intl.aliyuncs.com for Singapore, dashscope.aliyuncs.com for China (Beijing)); the
# workspace-dedicated domain it recommends needs the workspace's id, which Haskap does not ask
# for. Chat at <domain>/compatible-mode/v1 (/help/en/model-studio/compatibility-of-openai-with-
# dashscope); the models at <domain>/api/v1/models, "providers=qwen" and "page_size=100" as its
# List models page documents them (/help/en/model-studio/list-models: each model's id, prices
# per million tokens and model_info's context_window and max_output_tokens).
QWEN_API_REGIONS = (
    Region(GLOBAL, "International (Singapore)",
           "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
           "https://dashscope-intl.aliyuncs.com/api/v1/models?providers=qwen&page_size=100",
           "modelstudio.console.alibabacloud.com"),
    Region("cn", "China (Beijing)", "https://dashscope.aliyuncs.com/compatible-mode/v1",
           "https://dashscope.aliyuncs.com/api/v1/models?providers=qwen&page_size=100",
           "bailian.console.aliyun.com"),
)


# Z.ai's pay-as-you-go GLM API, OpenAI-compatible, in two regions with separate accounts and
# keys: International at https://api.z.ai/api/paas/v4 (docs.z.ai/api-reference/introduction:
# "https://api.z.ai/api/paas/v4") and China at https://open.bigmodel.cn/api/paas/v4
# (docs.bigmodel.cn/cn/api/introduction: "智谱开放平台的通用 API 端点"), both read 2026-11-20. Z.ai
# documents no model list (its OpenAPI spec at docs.z.ai/openapi.json has no models path), so
# its models are the ones pinned in models.yaml (``glm/...``) from its model pages, each
# priced in config/prices.yaml from docs.z.ai/guides/overview/pricing. Standard API keys and
# Coding Plan keys are separate ("API keys for the standard model API and GLM Coding Plan are
# managed separately", docs.z.ai/devpack/notice/api-key-management): one is never saved as the
# other (harness.runtime.provider_keys.SIBLINGS).
GLM_API_NOTE = ("Pay per use: billed per token to your Z.ai balance. Z.ai has no model list to "
                "read, so its models are the ones Haskap pins from Z.ai's docs (read "
                "2026-11-20), at the prices on Z.ai's pricing page.")

_ADAPTERS: tuple[Adapter, ...] = (
    Adapter(
        id="openrouter", name="OpenRouter", card="openrouter", card_label="API",
        protocols=(wire.OPENAI_CHAT,), base_url="https://openrouter.ai/api/v1",
        env="OPENROUTER_API_KEY", check_url="https://openrouter.ai/api/v1/models",
        credential_check_url="https://openrouter.ai/api/v1/key", key_prefix=6,
        extra_headers=(("HTTP-Referer", "https://github.com/haskap-oss/Haskap"),
                       ("X-OpenRouter-Title", "Haskap")),
        output_limit_field="max_tokens",
        notes=("One API key for supported models from several providers; billed by OpenRouter.",)),
    Adapter(
        id="anthropic", name="Anthropic", card="anthropic", card_label="Anthropic API",
        protocols=(wire.ANTHROPIC,), base_url="https://api.anthropic.com",
        env="ANTHROPIC_API_KEY", auth="x-api-key",
        extra_headers=(("anthropic-version", "2023-06-01"),),
        check_url="https://api.anthropic.com/v1/models", key_prefix=7,
        client_prefix="anthropic",
        id_fields=("workspace",), client_headers=("anthropic-beta",)),
    Adapter(
        id="claude-code", name="Claude subscription", card="anthropic",
        card_label="Claude Code subscription", protocols=(), base_url="",
        models_of="anthropic",
        usage_units=("requests and tokens Claude Code reports; Claude reports whether each "
                     "request was allowed, its limit window and reset time, and whether it "
                     "used usage credits"),
        reports_reset=True, no_model_list="Claude Code",
        session="claude-code", toolchain="claude_code", runtime_name="Claude Code",
        notes=(("Runs through the pinned Claude Code after you sign in with your Claude "
                "account."),)),
    Adapter(
        id="openai", name="OpenAI", card="openai", card_label="API",
        protocols=(wire.OPENAI_CHAT, wire.OPENAI_RESPONSES),
        base_url="https://api.openai.com/v1", env="OPENAI_API_KEY",
        check_url="https://api.openai.com/v1/models", key_prefix=3,
        client_prefix="openai", id_fields=("organization", "project")),
    Adapter(
        id="chatgpt", name="ChatGPT plan", card="openai", card_label="Subscription",
        protocols=(), base_url="", models_of="openai",
        usage_units="requests counted by Haskap; ChatGPT reports limit windows and reset times",
        reports_reset=True, session="openai", toolchain="codex", runtime_name="Codex",
        notes=("Runs through the pinned Codex runtime after Sign in with ChatGPT.",)),
    Adapter(
        id="kimi", name="Kimi Platform", card="kimi", card_label="API",
        protocols=(wire.OPENAI_CHAT,), base_url="https://api.moonshot.ai/v1",
        env="KIMI_API_KEY", check_url="https://api.moonshot.ai/v1/models", key_prefix=3,
        client_prefix="openai",
        notes=("Usage-based billing on the Kimi Open Platform (platform.kimi.ai).",),
        regions=KIMI_PLATFORM_REGIONS),
    Adapter(
        id="kimi-code", name="Kimi Code", card="kimi", card_label="Subscription",
        protocols=(wire.OPENAI_CHAT,),
        base_url="https://api.kimi.ai/coding/v1", env="KIMI_CODE_API_KEY", key_prefix=3,
        client_prefix="openai", no_model_list="Kimi Code",
        session="kimi-code-signin", toolchain="kimi_code", runtime_name="the Kimi Code CLI",
        usage_units=("requests and tokens counted by Haskap; Kimi reports each window's "
                     "used share and reset time only through the Kimi Code CLI's own server "
                     "(harness.providers.kimi_usage)"),
        notes=(("Runs through the pinned Kimi Code CLI after you sign in to your Kimi Code "
                "membership in it. A membership key is kept but not used: Haskap's own "
                "client may not send it (docs/models/providers-policy.md)."),),
        regions=KIMI_CODE_REGIONS),
    Adapter(
        id="glm", name="GLM API", card="glm", card_label="API",
        protocols=(wire.OPENAI_CHAT,), base_url="https://api.z.ai/api/paas/v4",
        env="ZAI_API_KEY", key_prefix=0, client_prefix="openai",
        no_model_list="Z.ai", reports_stream_usage=True,
        output_limit_field="max_tokens", tool_stream=True, forwards_retry_after=True,
        undocumented_fields=("prompt_cache_key",),
        notes=(GLM_API_NOTE,),
        regions=ZAI_API_REGIONS),
    Adapter(
        id="glm-coding", name="GLM Coding Plan", card="glm", card_label="Subscription",
        protocols=(), base_url="https://api.z.ai/api/anthropic",
        env="ZAI_CODING_API_KEY", key_prefix=0, no_model_list="Z.ai",
        usage_units=("requests and tokens Claude Code reports, counted by Haskap; the plan's "
                     "quota is read on Refresh as Z.ai's glm-plan-usage plugin reads it "
                     "(harness.providers.quota_zai), and a limit's reset time also comes in "
                     "the refusal itself"),
        reports_reset=True, session="glm-coding", toolchain="claude_code",
        runtime_name="Claude Code",
        notes=(("Runs through the pinned Claude Code, unmodified, against Z.ai's Anthropic-"
                "compatible coding endpoint; usage counts against the plan's quota."),),
        regions=ZAI_CODING_REGIONS),
    # Google's Gemini API, billed per token: chat through its documented OpenAI-compatible
    # endpoint (ai.google.dev/gemini-api/docs/openai: base_url .../v1beta/openai/, the key as
    # a Bearer token, its model list at .../models). An entry's own Gemini client (its
    # generateContent, Google Search grounding, pictures and speech) reaches the native API
    # through Haskap's Gemini route (harness.runtime.gemini) on the same key.
    Adapter(
        id="gemini", name="Gemini API", card="gemini", card_label="API",
        protocols=(wire.OPENAI_CHAT,),
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        env="GEMINI_API_KEY",
        check_url="https://generativelanguage.googleapis.com/v1beta/openai/models",
        key_prefix=4, client_prefix="openai",
        tool_schema_unsupported=("$schema", "propertyNames"),
        notes=(("Pay per use on Google's Gemini API: billed per token to your Google Cloud "
               "billing account."),)),
    # Qwen models on Alibaba Cloud Model Studio, billed per token (QWEN_API_REGIONS).
    Adapter(
        id="qwen", name="Qwen API", card="qwen", card_label="API",
        protocols=(wire.OPENAI_CHAT,), base_url=QWEN_API_REGIONS[0].base_url,
        env="DASHSCOPE_API_KEY", check_url=QWEN_API_REGIONS[0].check_url, key_prefix=3,
        client_prefix="openai", output_limit_field="max_tokens",
        notes=(("Pay per use on Alibaba Cloud Model Studio: billed per token to your Alibaba "
                "Cloud account."),),
        regions=QWEN_API_REGIONS),
    # A GitHub Copilot plan (Free, Pro, Pro+, Business, Enterprise: the plan as the client
    # reports it), through the pinned GitHub Copilot CLI signed in with GitHub's device flow
    # (harness.subscription.copilot_signin). It serves models of several families (Anthropic's,
    # OpenAI's, Google's), each the family of its own name, never the plan's; the client lists
    # them (harness.providers.client_models) and says what the account has used.
    Adapter(
        id="copilot", name="GitHub Copilot", card="github", card_label="Subscription",
        protocols=(), base_url="",
        usage_units=("premium requests or AI credits, as the GitHub Copilot CLI reports them "
                     "for each turn and for the account's plan"),
        reports_reset=True, session="copilot", toolchain="copilot",
        runtime_name="the GitHub Copilot CLI",
        notes=(("Runs through the pinned GitHub Copilot CLI after you sign in to GitHub in it "
                "with a one-time code. Its own tools stay off; Haskap's tools reach it over "
                "MCP."),)),
    # A local model (harness.providers.local_models): an OpenAI-compatible server the person
    # runs on this computer or their network (llama.cpp's server, Ollama, vLLM), set up in
    # Settings with its address and model names; its endpoint is that address, read at each
    # request (``base_url`` is empty here), and a key is sent only when one is saved (the
    # server was started with one). Priced at $0; limited and recorded like every route.
    Adapter(
        id="local", name="Local model", card="local", card_label="Your own server",
        protocols=(wire.OPENAI_CHAT,), base_url="", env="LOCAL_MODEL_API_KEY", key_prefix=0,
        client_prefix="openai", output_limit_field="max_tokens", one_system_message=True,
        answer_timeout=3600.0, brief_effort=("none", "low"), cap_thinking=True,
        notes=(("A model server you run on this computer or your network (llama.cpp's "
                "server, Ollama, vLLM). Nothing is billed; each request still goes through "
                "Haskap's proxy and your limits."),)),
)


# The Model providers cards, in the order the page shows them, and what each
# card says once whatever route a person uses: short, and only what changes how
# the connections are used or billed. (What each route's own billing and limits
# mean is in each provider's Help section, ``connections.help_id``.)
CARDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("anthropic", "Anthropic", ()),
    ("openai", "OpenAI", ()),
    ("kimi", "Kimi", (
        ("Kimi Code and the Kimi Platform are separate accounts with separate keys and billing: "
         "a key for one does not work on the other."),)),
    ("glm", "GLM (Z.ai)", (
        ("GLM is used for programming and text work. Tasks that need images go to models that "
         "read them (Anthropic, OpenAI and Kimi models)."),)),
    ("gemini", "Gemini (Google)", (
        ("A Gemini API key from Google AI Studio, billed to the Google Cloud project it "
         "belongs to. Entries that use Gemini themselves (Google Search grounding, pictures, "
         "speech) use it too, within your spending cap."),)),
    ("qwen", "Qwen (Alibaba Cloud)", (
        ("A Model Studio key works only in the region it was made in, and is billed to that "
         "Alibaba Cloud account."),)),
    ("openrouter", "OpenRouter", ("Uses your OpenRouter balance and Haskap's approved API spending limit.",)),
    ("github", "GitHub Copilot", (
        ("A Copilot plan's premium requests or AI credits are shared with your other Copilot "
         "apps, such as your editor."),)),
    ("local", "Local model", (
        ("A model on this computer: Haskap installs a pinned runtime and model and runs it for "
         "you, or a model server you run yourself, such as llama.cpp's "
         "server, Ollama or vLLM: its address and the models it serves. A key only if the "
         "server was started with one."),)),
)


# Every declared adapter by id, unsupported ones included.
def registry() -> dict[str, Adapter]:
    return {a.id: a for a in _ADAPTERS}


# Whether Haskap supports the connection now: declared and not marked ``unsupported``.
def supported(adapter_id: str) -> bool:
    a = registry().get(adapter_id)
    return a is not None and not a.unsupported


# Each Model providers card with its supported routes, subscription first.
def cards() -> list[dict]:
    out = []
    for cid, name, notes in CARDS:
        routes = sorted((a for a in _ADAPTERS if a.card == cid and not a.unsupported),
                        key=lambda a: (a.route != SUBSCRIPTION, a.id))
        out.append({"id": cid, "name": name, "notes": list(notes),
                    "routes": [{"id": a.id, "name": a.name, "label": a.card_label,
                                "route": a.route, "key": bool(a.env)}
                               for a in routes]})
    return out


# The adapter ``adapter_id``, or None.
def adapter(adapter_id: str) -> Adapter | None:
    return registry().get(adapter_id)


# {session provider: connection id}: which connection each plan session runs on
# (``Adapter.session``), the one such table.
def sessions() -> dict[str, str]:
    return {a.session: a.id for a in _ADAPTERS if a.session}


# The connection a plan session's provider runs on, or "".
def route_of_session(provider: str) -> str:
    return sessions().get(provider, "")


# Adapters whose credential is a key a person saves.
def with_keys() -> list[Adapter]:
    return [a for a in _ADAPTERS if a.env]


# The adapter whose credential is named ``env``, or None.
def by_env(env: str) -> Adapter | None:
    return next((a for a in _ADAPTERS if a.env and a.env == env), None)


# ``(adapter id, model id)`` of a model reference; ``("", ref)`` when it has no ``/``.
def split(ref: str) -> tuple[str, str]:
    head, sep, rest = (ref or "").partition("/")
    return (head, rest) if sep else ("", ref or "")


# The adapter named by a model reference's head (API or subscription), or None. A
# subscription route that serves another adapter's ids is chosen by the agent's chain
# entry, not here.
def adapter_of(ref: str) -> Adapter | None:
    head, _ = split(ref)
    a = adapter(head)
    return a


# The model name the model client (litellm, through the SDK) is given: the adapter's
# client prefix and the model id. Unchanged for an undeclared adapter or one with no
# wire protocol.
def client_model(ref: str) -> str:
    a = adapter_of(ref)
    if a is None or not a.protocols:
        return ref
    _, model = split(ref)
    return f"{a.client_prefix}/{model}"


# The model family of a reference's adapter, or "" when undeclared.
def family_of(ref: str) -> str:
    a = adapter_of(ref)
    if a is not None and a.id in ("openrouter", "local", "copilot"):
        from harness.review.families import model_family

        return model_family(ref)
    return a.family if a is not None else ""
