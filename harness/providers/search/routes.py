# harness/providers/search/routes.py
# Purpose: Where a web search can run, how it is billed and limited, and which route a role call gets.
# Used by: harness.research.run, harness.research.search_policy, harness.research.helper_search,
#   harness.providers.availability, harness.record.resume_identity and 19 other modules.
#   Also harness.entries.search_service, harness.runtime.dispatch_gate, harness.subscription.broker.
#   Moved from harness.research.routes, kept there as a re-export of this module for the old
#   system until it is deleted.

# One record per connection (SearchRoute) says where a web search can run, what it is
# billed to and whether it is usable now; pages, profiles, Haskap, team review,
# Start and the run read it. Nothing here sends a request: it reads local records
# (harness.providers.accounts.routes, harness.research.refusals, the Kimi Code sign-in
# state) and the fixed facts of each runtime below.
# Included search (billing INCLUDED, executes RUNTIME): the subscription's runtime runs
# the search itself with its own sign-in, through the one tool in SearchRoute.tool. It
# uses the plan's usage; how much one search takes is not reported.
# Paid search (billing API, executes HASKAP): a search on one of the person's API keys (PAID_ROUTES),
# sent by the Haskap process with the key. resolve gives Kimi Platform's to a call only when it
# is the run's selected search connection, the run has an approved API allowance and
# that allowance is at least one search's maximum cost. A catalog entry and the Researcher search
# on a key only when no connected plan can search and the person turned Paid web search on in
# Settings, Models (paid_choice; harness.providers.search.key_search sends it).
# resolve never falls back from a selected route to another one: a selection that
# cannot run is a refusal. Fetching a known URL and reading the repository are not
# search and are not decided here.

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass

from harness import providers

# billing
INCLUDED, API = "included", "api"
# who sends the search
RUNTIME, HASKAP = "runtime", "haskap"
# status
AVAILABLE, DISABLED, DISCONNECTED, UNSUPPORTED, LIMITED = (
    "available", "disabled", "disconnected", "unsupported", "limited")
# The provider refused search for this sign-in on the pinned runtime version
# (``harness.research.refusals``): unavailable until that version changes or
# the person chooses Check again.
REFUSED = "refused"
# how a call reaches its route
OWN, HELPER, PAID = "own", "helper", "paid"

CHATGPT, CLAUDE, KIMI_CODE, GLM_CODING, KIMI_PLATFORM = (
    "chatgpt", "claude-code", "kimi-code", "glm-coding", "kimi")
ANTHROPIC_API, OPENAI_API, OPENROUTER, GLM_API = "anthropic", "openai", "openrouter", "glm"

# The exact tool each runtime is allowed when search is granted, and nothing
# else of its own: Codex's is its config switch (``web_search``), not a tool
# name it could be offered under another one.
CODEX_TOOL = "web_search"
CLAUDE_TOOL = "WebSearch"
KIMI_CODE_TOOL = "WebSearch"
GLM_MCP_SERVER = "web-search-prime"
# The name Z.ai's live server lists (its page says ``webSearchPrime``).
GLM_TOOL = f"mcp__{GLM_MCP_SERVER}__web_search_prime"
GLM_MCP_URL = "https://api.z.ai/api/mcp/web_search_prime/mcp"
KIMI_PLATFORM_TOOL = "web_search"
# Codex's search mode: "cached" (OpenAI's index) unless a run needs live pages.
CODEX_MODE = "cached"
CODEX_LIVE = "live"
# What a search's ``mode`` says of how fresh its results are, where that
# differs by mode (Codex alone has both): shown with the search and handed on.
FRESHNESS_WORDS = {CODEX_MODE: "cached index: pages as OpenAI last indexed them",
                   CODEX_LIVE: "live: pages as they are now"}


# Returns Codex's search mode for a run: live pages when its research must have current
# evidence (required), else OpenAI's cached index.
def codex_mode(required: bool) -> str:
    return CODEX_LIVE if required else CODEX_MODE

INCLUDED_WORDS = "included in the subscription; it uses the plan's usage"
API_WORDS = "paid per search on the Kimi Platform API; it counts against the run's API spending cap"
PAID_WARNING = ("Kimi Platform search uses the Kimi Platform API and counts against the "
                "API spending cap.")
# What an included search may still be charged to, by connection, beside its
# plan's usage. Kimi Code: past the membership's limit, the account's Extra
# Usage balance when Extra Usage is on, which Kimi documents no way to read
# (``harness.providers.kimi_usage``), so it is said, never assumed off.
BILLING_NOTES = {
    KIMI_CODE: ("If Extra Usage is on in your Kimi account, searches past the membership limit "
                "may be charged to its Extra Usage balance; Haskap can't read that setting."),
}
# How a run's search limit is kept on each route (``ENFORCEMENT`` below,
# docs/guides/research.md "Search limits"), in the words of its Model providers card.
LIMIT_NOTES = {
    CHATGPT: ("Search limit: on GPT-6 and GPT-5.6, searches past a run's limit are refused "
              "before Codex sends them, while Haskap's search hook answers; on a model given "
              "OpenAI's hosted search tool instead, Haskap can only stop the turn after one "
              "starts, so it is best effort and not used under Strict search limits."),
    KIMI_CODE: ("Search limit: searches past a run's limit are refused before the Kimi Code "
                "CLI sends them, while Haskap's search hook answers; if the hook fails, "
                "search is turned off for that session."),
    CLAUDE: ("Search limit: hard for Haskap's count. Claude Code asks Haskap before each "
             "search, but one search may run up to 8 backend searches inside Anthropic's "
             "request, which Haskap cannot cap; it shows how many Claude Code reports."),
    GLM_CODING: "Search limit: hard. Claude Code asks Haskap before each search.",
    KIMI_PLATFORM: "Search limit: hard. Haskap sends each search itself, within the run's limit.",
    **{c: ("Search limit: hard. Haskap sends each search itself, one a request, within the run's "
           "spending limit.") for c in (ANTHROPIC_API, OPENAI_API, OPENROUTER, GLM_API)},
}


# What one connection can do for web search now. Immutable; built by route_for.
@dataclass(frozen=True)
class SearchRoute:
    connection: str          # the connection (adapter id) the search runs on
    route: str               # this search route's id ("<connection>-search")
    engine: str              # what answers: chatgpt-plan, claude-websearch, ...
    name: str                # plain name for the page
    mode: str                # how it searches: cached, server, membership, mcp, api
    billing: str             # INCLUDED or API
    executes: str            # RUNTIME (the runtime itself) or HASKAP (this process)
    tool: str                # the exact tool name allowed; "" when none
    needs_approval: bool     # paid: the person's approval and a spending cap
    max_cost_usd: float      # the most one search can cost the run (0 when included)
    status: str              # AVAILABLE, DISABLED, DISCONNECTED, UNSUPPORTED, LIMITED, REFUSED
    reason: str = ""         # plain words when not available
    refused_at: str = ""     # REFUSED: when the provider refused it
    # When a search on it last went through for this sign-in and runtime
    # version (``refusals.confirmed``); "" while not known: a runtime that
    # offers its search tool says nothing of whether the provider allows it.
    confirmed_at: str = ""

    # Whether the connection can search now (status AVAILABLE).
    @property
    def available(self) -> bool:
        return self.status == AVAILABLE

    # Returns what an included search may still be charged to (BILLING_NOTES), or "" for
    # paid search and connections without a note.
    @property
    def billing_note(self) -> str:
        return BILLING_NOTES.get(self.connection, "") if self.billing == INCLUDED else ""

    # Returns how a search on this route is billed, in words, with the billing note appended.
    @property
    def billing_words(self) -> str:
        if self.billing != INCLUDED:
            if self.connection != KIMI_PLATFORM:
                from harness.providers.search import key_search

                return f"billed to your {key_search.key_name(self.connection)} key: " \
                       f"{key_search.words(self.connection)}"
            return API_WORDS
        note = self.billing_note
        return INCLUDED_WORDS + (f"; {note[:1].lower()}{note[1:].rstrip('.')}" if note else "")

    # Whether the person can pick it as the run's search connection now: available and
    # it has a search tool.
    @property
    def selectable(self) -> bool:
        return self.available and bool(self.tool)

    # Returns the record as a dict for the pages: every field plus id, label, available,
    # selectable, billing words and note, check_again (only for REFUSED), confirmed, and the
    # paid warning for the API route.
    def view(self) -> dict:
        return {**asdict(self), "id": self.connection, "label": self.name,
                "available": self.available, "selectable": self.selectable,
                "billing_words": self.billing_words, "billing_note": self.billing_note,
                # Check again (``refusals.check_again``): offered only for a
                # route the provider refused search on.
                "check_again": self.status == REFUSED and self.billing == INCLUDED,
                "confirmed": bool(self.confirmed_at),
                **({"warning": PAID_WARNING} if self.connection == KIMI_PLATFORM else {})}


# The search route one role call gets (route and via), or why it gets none (refusal).
@dataclass(frozen=True)
class Resolution:
    route: SearchRoute | None
    via: str = ""            # OWN, HELPER or PAID; "" when refused
    refusal: str = ""

    # Whether the call gets a route (a route and no refusal).
    @property
    def ok(self) -> bool:
        return self.route is not None and not self.refusal

    # Returns the resolution as a dict for the pages, with the route viewed.
    def view(self) -> dict:
        return {"ok": self.ok, "via": self.via, "refusal": self.refusal,
                "route": self.route.view() if self.route is not None else None}


# connection -> (engine, name, mode, billing, executes, tool, max cost)
_FACTS: dict[str, tuple[str, str, str, str, str, str, float]] = {
    CHATGPT: ("chatgpt-plan", "ChatGPT plan search (Codex)", CODEX_MODE, INCLUDED, RUNTIME,
              CODEX_TOOL, 0.0),
    CLAUDE: ("claude-websearch", "Claude subscription search (Claude Code WebSearch)",
             "server", INCLUDED, RUNTIME, CLAUDE_TOOL, 0.0),
    KIMI_CODE: ("kimi-code-websearch", "Kimi Code membership search (Kimi Code CLI)",
                "membership", INCLUDED, RUNTIME, KIMI_CODE_TOOL, 0.0),
    GLM_CODING: ("zai-web-search-prime", "GLM Coding Plan search (Z.ai Web Search MCP)",
                 "mcp", INCLUDED, RUNTIME, GLM_TOOL, 0.0),
    KIMI_PLATFORM: ("kimi-platform", "Kimi Platform web search (paid API)", "api", API,
                    HASKAP, KIMI_PLATFORM_TOOL, 0.002),
    # (What a search on these is held at depends on the model it runs on:
    # key_search.estimate_usd; the cost here is the vendor's price of one search.)
    GLM_API: ("glm-web-search", "Z.ai Web Search (your GLM API key)", "api", API, HASKAP,
              "web_search", 0.01),
    OPENROUTER: ("openrouter-web-search", "OpenRouter web search (your OpenRouter key)", "api",
                 API, HASKAP, "openrouter:web_search", 0.007),
    OPENAI_API: ("openai-web-search", "OpenAI web search (your OpenAI API key)", "api", API,
                 HASKAP, "web_search", 0.01),
    ANTHROPIC_API: ("anthropic-web-search", "Anthropic web search (your Anthropic API key)",
                    "api", API, HASKAP, "web_search", 0.01),
}
SUBSCRIPTION_ROUTES = (CHATGPT, CLAUDE, KIMI_CODE, GLM_CODING)
# The API keys a search can be sent on, in the order Automatic takes them: the lowest known price
# first (key_search.price); at one price, the one billed for the search alone before those billed
# for a model's tokens too, then the one whose search is held at less.
PAID_ROUTES = (KIMI_PLATFORM, OPENROUTER, GLM_API, OPENAI_API, ANTHROPIC_API)
# Connections that cannot search through Haskap, and why (plain words).
_NO_SEARCH = {
    "copilot": "the GitHub Copilot CLI's web search can't be limited or checked by Haskap, so it "
               "stays off",
    "local": "a local model has no web search of its own",
}


# ------------------------------------------------------------------ how a run's search limit is kept

# How each route and model keeps a run's search limit: the one
# record the cards, the docs (docs/guides/research.md "Search limits") and Strict
# search limits read.
#
# * ``HARD``: Haskap answers before each search is sent, and a search it did
#   not answer is not sent (the control fails closed).
# * ``HOOKED``: the runtime runs Haskap's ``PreToolUse`` hook before each
#   search and sends nothing the hook blocks, but the runtime lets the call
#   run when its hook cannot start, is killed or times out (it fails open).
#   Haskap runs the hook as the runtime would before the session is granted
#   search (``search_gate_check``) and, under strict limits, grants none when
#   it does not answer; a search that still runs without asking stops the
#   turn and turns the session's search off. That one search may have been
#   sent: hard while the hook answers, never called hard without that.
# * ``BEST_EFFORT``: nothing asks before the search is sent; Haskap counts it
#   as it starts and stops the turn past the limit. Not used under strict
#   limits (``strict_refusal``).
HARD, HOOKED, BEST_EFFORT = "hard", "hard_while_hook_answers", "best_effort"
# What strict search limits do with each kind.
STRICT_ALLOWED, STRICT_CHECKED, STRICT_DISABLED = "allowed", "allowed_once_checked", "disabled"
KIND_WORDS = {HARD: "Hard", HOOKED: "Hard while Haskap's hook answers", BEST_EFFORT: "Best effort"}
STRICT_WORDS = {STRICT_ALLOWED: "used", STRICT_CHECKED: "used once its hook answered a check",
                STRICT_DISABLED: "not used"}
# Codex 0.160's models whose search is its standalone tool (asks the hook),
# matched by name prefix; every other model gets OpenAI's hosted
# ``web_search`` tool, run inside OpenAI's request (checked on the pinned
# binary against the stand-in). A model not known to ask is best effort.
CODEX_HOOKED_MODELS = ("gpt-6", "gpt-5.6")


# How one route (and, for Codex, one group of models) keeps a run's search limit: a row
# of ENFORCEMENT, read by the provider cards, the docs and Strict search limits.
@dataclass(frozen=True)
class Enforcement:
    connection: str
    models: str              # which models, in plain words
    kind: str                # HARD, HOOKED or BEST_EFFORT
    how: str                 # how the limit is kept
    residual: str            # what can still happen
    tool: str = ""           # the runtime's search tool
    # The most backend searches (the provider's own search operations) one of
    # Haskap's counted searches can run: 1 where each is at most one, a
    # number where the runtime may run more and Haskap cannot cap them, None
    # where nothing bounds them (``backend_refusal``).
    backend_max: int | None = 1

    # Whether each search Haskap counts is at most one backend search.
    @property
    def backend_capped(self) -> bool:
        return self.backend_max == 1

    # Returns what Strict search limits do with this route: STRICT_ALLOWED for HARD,
    # STRICT_CHECKED for HOOKED, STRICT_DISABLED otherwise.
    @property
    def under_strict(self) -> str:
        return {HARD: STRICT_ALLOWED, HOOKED: STRICT_CHECKED}.get(self.kind, STRICT_DISABLED)

    # Returns the enforcement kind in words (KIND_WORDS).
    @property
    def label(self) -> str:
        return KIND_WORDS[self.kind]

    # Returns the row as a dict for the pages and docs, with label, strict words and
    # backend_capped added.
    def view(self) -> dict:
        return {**asdict(self), "label": self.label, "under_strict": self.under_strict,
                "strict_words": STRICT_WORDS[self.under_strict],
                "backend_capped": self.backend_capped}


_HOOK_FAILS = ("the runtime lets a call run when its hook cannot start, is killed or times out "
               "(120 s; the hook itself blocks after 60 s and on any error of its own). Under "
               "strict limits, search is granted only once the hook answered a check run as the "
               "runtime runs it; a search that still runs without asking stops the turn and "
               "turns search off for the rest of the session, but that one search may have been "
               "sent")
# The most searches Claude Code 2.1.296 lets Anthropic run for one WebSearch
# call: the ``max_uses`` of the web search tool in its own request, the same
# whatever CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION says (which caps calls);
# seen on the pinned binary against the stand-in. Haskap sends
# nothing of that request, so it cannot lower it.
CLAUDE_BACKEND_MAX = 8
ENFORCEMENT: tuple[Enforcement, ...] = (
    Enforcement(CLAUDE, "every model", HARD,
                "Claude Code asks Haskap before each WebSearch call (permission prompt over its "
                "control channel); Haskap takes one search from the run's limit or says no. A "
                "question Haskap does not answer is a no.",
                f"one WebSearch call may run up to {CLAUDE_BACKEND_MAX} backend searches inside "
                "Anthropic's request (Claude Code sets that maximum; Haskap cannot lower it), so "
                "the run's limit counts calls, not backend searches; Haskap records how many "
                "Claude Code reports (backend_searches)", CLAUDE_TOOL,
                backend_max=CLAUDE_BACKEND_MAX),
    Enforcement(GLM_CODING, "every model", HARD,
                "the same question before each call of Z.ai's web_search_prime MCP tool, so a "
                "search past the limit never reaches Z.ai",
                "none known on the pinned Claude Code", GLM_TOOL),
    Enforcement(KIMI_CODE, "every model", HOOKED,
                "the Kimi Code CLI runs Haskap's PreToolUse hook before each WebSearch; the hook "
                "waits for Haskap's answer and blocks the call unless a search was taken for it",
                _HOOK_FAILS + "; a search run without asking also fails its turn",
                KIMI_CODE_TOOL),
    Enforcement(CHATGPT, "GPT-6 and GPT-5.6 (Codex's standalone search tool)", HOOKED,
                "Codex runs Haskap's PreToolUse hook (trusted by Haskap, the only hook it runs) "
                "before its standalone search; the hook blocks the call unless a search was "
                "taken for each query it lists", _HOOK_FAILS + " (or, without strict limits, a hook Codex does "
                "not trust)", "web.run"),
    Enforcement(CHATGPT, "any other model (OpenAI's hosted search tool)",
                BEST_EFFORT,
                "nothing asks before OpenAI's hosted search runs inside the model's request; "
                "Haskap counts it as Codex reports it starting and interrupts the turn at the "
                "first one past the limit",
                "that search, and any other the same response started, may already have been "
                "sent (recorded sent: \"unknown\"); how many backend searches one runs is not "
                "bounded", CODEX_TOOL, backend_max=None),
    Enforcement(KIMI_PLATFORM, "every model", HARD,
                "Haskap sends each search itself, taken from the run's limit and held against "
                "the API spending cap before it is sent", "none", KIMI_PLATFORM_TOOL),
    Enforcement(GLM_API, "every model", HARD,
                "Haskap sends each search itself, held against the run's spending limit and the "
                "spending cap for keys before it is sent", "none", "web_search"),
    Enforcement(OPENROUTER, "the small model its search runs on", HARD,
                "Haskap sends each search itself, one a request (max_uses 1, on the Exa engine), "
                "held against the run's spending limit and the spending cap for keys before it is "
                "sent", "none", "openrouter:web_search"),
    Enforcement(OPENAI_API, "the small model its search runs on", HARD,
                "Haskap sends each search itself, one a request (max_tool_calls 1), held against "
                "the run's spending limit and the spending cap for keys before it is sent",
                "none", "web_search"),
    Enforcement(ANTHROPIC_API, "the small model its search runs on", HARD,
                "Haskap sends each search itself, one a request (max_uses 1), held against the "
                "run's spending limit and the spending cap for keys before it is sent",
                "none", "web_search"),
)


# Returns a model id without its provider prefix, lower-cased.
def _slug(model: str) -> str:
    return str(model or "").strip().rsplit("/", 1)[-1].lower()


# Returns the ENFORCEMENT row for a connection, or None for a connection without search.
# For Codex the model decides: a model matching CODEX_HOOKED_MODELS gets the HOOKED row,
# any other model (or none named) the BEST_EFFORT row.
def enforcement(connection: str, model: str = "") -> Enforcement | None:
    rows = [e for e in ENFORCEMENT if e.connection == connection]
    if connection == CHATGPT:
        hooked = _slug(model).startswith(CODEX_HOOKED_MODELS)
        return next(e for e in rows if (e.kind == HOOKED) == hooked)
    return rows[0] if rows else None


# Returns the ENFORCEMENT rows as dicts, of one connection when given, else all.
def enforcement_rows(connection: str | None = None) -> list[dict]:
    return [e.view() for e in ENFORCEMENT if connection in (None, e.connection)]


# Whether a run keeps Strict search limits.
# Inputs: a run's parameters or definition (its "parameters" mapping is used when present).
# Returns: parameters.search_strict when it is a bool, else the kept
#   search_policy.strict when it is a bool, else the current Settings value
#   (harness.runtime.search_settings.current().strict).
# Errors: through search_settings.current when Settings are read.
def strict_of(params: Mapping | None) -> bool:
    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    if isinstance(params, Mapping):
        if isinstance(params.get("search_strict"), bool):
            return params["search_strict"]
        pol = params.get("search_policy")
        if isinstance(pol, Mapping) and isinstance(pol.get("strict"), bool):
            return pol["strict"]
    from harness.runtime import search_settings

    return search_settings.current().strict


# Says why a connection's search cannot be used where every counted search must be at
# most one billed backend search (the paid-search approval and API cap rely on that).
# Returns: the reason, or "" when each counted search is at most one backend search or
#   the connection has no enforcement row.
def backend_refusal(connection: str, model: str = "") -> str:
    e = enforcement(connection, model)
    if e is None or e.backend_capped:
        return ""
    most = f"up to {e.backend_max}" if e.backend_max else "an unknown number of"
    return (f"one search on it may run {most} backend searches, which Haskap cannot cap, and "
            "a search paid for one by one needs a cap Haskap keeps")


# Says why a connection's search on a model is not used under Strict search limits.
# Returns: the reason (only a BEST_EFFORT route, today Codex on a model that gets
#   OpenAI's hosted search tool), or "" when it is used or strict is False.
def strict_refusal(connection: str, model: str = "", *, strict: bool = True) -> str:
    e = enforcement(connection, model) if strict else None
    if e is None or e.under_strict != STRICT_DISABLED:
        return ""
    on = f" on {_slug(model)}" if model else ""
    return (f"strict search limits are on for this run, and Codex's search{on} uses OpenAI's "
            "hosted search tool, which Haskap can only stop after it is sent; new runs have no "
            "search limit")


# Returns (status, reason) for a connection from its accounts.Route record r (None when
# not set up). Also marks the Kimi Code membership-key connection and a GLM Coding Plan
# key saved for a non-default region as UNSUPPORTED.
# Errors: through glm_coding.region (reads the saved key settings).
def _status(connection: str, r) -> tuple[str, str]:
    if r is None:
        return DISCONNECTED, "this connection is not set up"
    if r.disconnected or not r.connected:
        return DISCONNECTED, "this connection is not connected"
    if not r.on:
        return DISABLED, "this connection is turned off in Model providers"
    if r.state in ("unsupported", "restricted"):
        return UNSUPPORTED, r.reason or "this connection cannot be used"
    if r.state == "limited":
        return LIMITED, r.reason or "this connection is at its usage limit"
    if r.state != "ready":
        return DISCONNECTED, r.reason or f"this connection is not ready ({r.state})"
    if connection == KIMI_CODE and _kimi_via() == "key":
        # Haskap's Kimi Code membership-key connection sends model requests
        # itself, without the Kimi Code CLI, which is what provides the search.
        return UNSUPPORTED, ("Haskap's Kimi Code key connection has no search: only the Kimi "
                             "Code CLI (Continue with Kimi) does; sign in with Kimi, or choose "
                             "another search connection")
    if connection == GLM_CODING:
        from harness.subscription import glm_coding

        if glm_coding.region():
            # Z.ai documents the search MCP's address for api.z.ai only.
            return UNSUPPORTED, ("the GLM Coding Plan search server's address is documented "
                                 "for the international region only")
    if connection in PAID_ROUTES and connection != KIMI_PLATFORM:
        return _key_status(connection, r)
    return AVAILABLE, ""


# Returns: (status, reason) of a search on API key ``connection`` (route record ``r``, ready): not
#   when its price is not known, its region's search is not documented, or no model it offers can
#   run one. Paid search being off is not said here (paid_choice).
def _key_status(connection: str, r) -> tuple[str, str]:
    from harness.providers.search import key_search

    if key_search.price(connection).per_search is None:
        return UNSUPPORTED, "its price per search is not published"
    if connection == GLM_API:
        from harness.runtime import provider_keys

        try:
            region = provider_keys.settings(GLM_API).get("region") or ""
        except (OSError, ValueError):
            region = ""
        if region and region != providers.GLOBAL:
            return UNSUPPORTED, ("Z.ai documents its search and its price for international "
                                 "keys only")
    if connection in key_search.MODEL_PATHS \
            and not key_search.model_for(connection, r.offered):
        return UNSUPPORTED, "none of the models this key offers can run a search"
    return AVAILABLE, ""


# Returns how Kimi Code is reached ("signin", "key" or ""): inside a run's sandbox the
# value its supervisor passed in kimi_signin.VIA_ENV, elsewhere kimi_signin.via().
# An error reading the records gives "".
def _kimi_via() -> str:
    import os

    from harness.subscription import kimi_signin

    told = os.environ.get(kimi_signin.VIA_ENV)
    if told is not None:
        return told
    try:
        return kimi_signin.via()
    except Exception:  # noqa: BLE001 - unreadable records: not known to be the key way
        return ""


# Builds the SearchRoute of one connection.
# Inputs: rts is accounts.routes() (read when None); with_refusal=False ignores a recorded
#   provider refusal (used by Check again only).
# Returns: the route. A connection without search facts is UNSUPPORTED with the reason. An
#   available included route that the provider refused for this sign-in and runtime
#   version (refusals.current) is REFUSED; otherwise its confirmed_at is filled from
#   refusals.confirmed.
# Side effects: reads the connection records and the refusal records.
def route_for(connection: str, rts: Mapping | None = None, *,
              with_refusal: bool = True) -> SearchRoute:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    facts = _FACTS.get(connection)
    if facts is None:
        from harness.providers.search import key_search

        why = _NO_SEARCH.get(connection) or key_search.unusable(connection) \
            or "this connection has no search Haskap can use"
        return SearchRoute(connection=connection, route=f"{connection}-search", engine="",
                           name=connection, mode="", billing=INCLUDED, executes=RUNTIME,
                           tool="", needs_approval=False, max_cost_usd=0.0,
                           status=UNSUPPORTED, reason=why)
    engine, name, mode, billing, executes, tool, cost = facts
    status, reason = _status(connection, rts.get(connection))
    refused_at = confirmed_at = ""
    if status == AVAILABLE and with_refusal and (billing == INCLUDED
                                                 or connection in PAID_ROUTES):
        from harness.providers.search import refusals

        entry = refusals.current(connection)
        if entry is not None:
            status, reason = REFUSED, refusals.words(connection, entry)
            refused_at = str(entry.get("at") or "")
        else:
            confirmed_at = str((refusals.confirmed(connection) or {}).get("at") or "")
    return SearchRoute(connection=connection, route=f"{connection}-search", engine=engine,
                       name=name, mode=mode, billing=billing, executes=executes, tool=tool,
                       needs_approval=billing == API, max_cost_usd=cost, status=status,
                       reason=reason, refused_at=refused_at, confirmed_at=confirmed_at)


# Returns every search-capable connection's SearchRoute, keyed by connection:
# subscriptions first, the paid Kimi Platform route last.
def routes(rts: Mapping | None = None) -> dict[str, SearchRoute]:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    return {c: route_for(c, rts) for c in (*SUBSCRIPTION_ROUTES, KIMI_PLATFORM)}


# Returns every API key's SearchRoute (PAID_ROUTES), in Automatic's order.
def paid_routes(rts: Mapping | None = None) -> dict[str, SearchRoute]:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    return {c: route_for(c, rts) for c in PAID_ROUTES}


# Decides which API key a search goes to when no connected plan can search.
# Inputs: ``settings`` the search settings (harness.runtime.search_settings, read as saved when
#   None): paid_on, and paid_connection ("" Automatic: the first of PAID_ROUTES that can now).
# Returns: (the key's route, "") or (None, why none is used): paid search off (naming the key that
#   could, what it costs and where to turn it on), the chosen key not able to search, or no key.
def paid_choice(rts: Mapping | None = None, settings=None) -> tuple[SearchRoute | None, str]:
    from harness.providers.search import key_search

    if settings is None:
        from harness.runtime import search_settings

        settings = search_settings.saved()
    table = paid_routes(rts)
    can = [r for r in table.values() if r.available]
    chosen = settings.paid_connection
    if not settings.paid_on:
        if not can:
            return None, "no connected plan or API key can search the web"
        r = next((x for x in can if x.connection == chosen), can[0])
        return None, (f"no connected plan can search; your {key_search.key_name(r.connection)} key "
                      f"can ({key_search.words(r.connection)}): turn on Paid web search in "
                      "Settings, Models")
    if chosen:
        r = table.get(chosen)
        if r is not None and r.available:
            return r, ""
        return None, (f"the key chosen for paid web search ({key_search.key_name(chosen)}) can't "
                      f"search now: {(r.reason if r else 'it has no search').rstrip('.')}")
    if not can:
        return None, "paid web search is on, but no connected API key can search now"
    return can[0], ""


# Returns: Key ``conn``'s SearchRoute as a paid search on it would be decided now: not available
#   while Paid web search is off, whatever the key can do.
def paid_now(conn: str) -> SearchRoute:
    from dataclasses import replace

    from harness.runtime import search_settings

    r = route_for(conn)
    if r.available and not search_settings.saved().paid_on:
        return replace(r, status=DISABLED, reason="paid web search is off (Settings, Models)")
    return r


# Decides the search route one role call on role_connection gets.
# Inputs: selected is the run's separately selected search connection (None for none);
#   paid_approved and cap_usd are the run's API allowance approval and amount; default is
#   the saved fallback search connection (a subscription's); model is the call's model;
#   strict is Strict search limits (strict_of).
# Returns: a Resolution. Without a selection: the role's own included search (via OWN)
#   unless strict refuses it on this model; then the same subscription through a helper
#   turn (via HELPER) when its helper model is not refused; then the saved default, when
#   it is another subscription and available; with no default saved (Automatic), the
#   first available other subscription, confirmed ones first; otherwise a refusal. The
#   paid route is never used without being selected. With a selection: that route or a
#   refusal, never another route. A selected paid route also needs paid_approved and
#   cap_usd of at least one search's maximum cost (SearchRoute.max_cost_usd), and a
#   backend cap (backend_refusal); it then gets via PAID.
# Side effects: reads the connection and refusal records through route_for.
def resolve(role_connection: str, *, selected: str | None = None, paid_approved: bool = False,
            cap_usd: float = 0.0, rts: Mapping | None = None,
            default: str | None = None, model: str = "", strict: bool = False) -> Resolution:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    if not selected:
        own = route_for(role_connection, rts)
        denied = strict_refusal(role_connection, model, strict=strict) if model else ""
        if own.billing == INCLUDED and own.available and not denied:
            return Resolution(own, via=OWN)
        if denied and own.available and not helper_strict_refusal(role_connection, strict=strict):
            # The same subscription's search, through its helper model.
            return Resolution(own, via=HELPER)
        if default and default in SUBSCRIPTION_ROUTES and default != role_connection:
            fallback = route_for(default, rts)
            if fallback.available:
                return Resolution(fallback, via=HELPER)
        if not default:
            # Automatic (no saved fallback): a subscription that can search
            # now serves a role whose own runtime cannot: one whose search is
            # confirmed for its sign-in first, then in the fixed order; never
            # the paid route, never one the provider refused.
            can = [r for c in SUBSCRIPTION_ROUTES if c != role_connection
                   and (r := route_for(c, rts)).available]
            if can:
                return Resolution(min(can, key=lambda r: not r.confirmed_at), via=HELPER)
        if own.billing == API:
            # A role on the paid connection's model does not search on it
            # unless that search was selected.
            return Resolution(None, refusal=(
                "paid Kimi Platform search is used only when it is selected as the search "
                "connection" if own.connection == KIMI_PLATFORM else
                "no connected plan can search, and a search on an API key is not used for this"))
        if not own.available:
            return Resolution(None, refusal=f"{own.name}: {own.reason}; select a search "
                                            "connection that can search")
        if denied:
            return Resolution(None, refusal=f"{own.name}: {denied}")
        return Resolution(own, via=OWN)
    chosen = route_for(selected, rts)
    if not chosen.available:
        return Resolution(None, refusal=f"{chosen.name}: {chosen.reason}")
    if chosen.billing == API and chosen.connection != KIMI_PLATFORM:
        return Resolution(None, refusal=f"{chosen.name} is chosen in Settings, Models (Paid web "
                                        "search), never for one run")
    if chosen.billing == INCLUDED and selected == role_connection and model \
            and strict_refusal(selected, model, strict=strict):
        # Its own runtime's search is best effort on this model: a helper
        # turn on the same subscription, when that one keeps the limit.
        why = helper_strict_refusal(selected, strict=strict)
        return Resolution(None, refusal=f"{chosen.name}: {why}") if why \
            else Resolution(chosen, via=HELPER)
    if chosen.billing == INCLUDED and selected != role_connection \
            and helper_strict_refusal(selected, strict=strict):
        return Resolution(None, refusal=f"{chosen.name}: "
                                        f"{helper_strict_refusal(selected, strict=strict)}")
    if chosen.billing == API:
        if backend_refusal(selected):
            # An absolute cap is required here: never a route that cannot keep one.
            return Resolution(None, refusal=f"{chosen.name}: {backend_refusal(selected)}")
        if not paid_approved:
            return Resolution(None, refusal=("paid Kimi Platform search needs your approval of "
                                             "the run's API spending"))
        if not cap_usd or cap_usd < chosen.max_cost_usd:
            return Resolution(None, refusal=("paid Kimi Platform search needs an API spending "
                                             "cap above zero for this run"))
        return Resolution(chosen, via=PAID)
    return Resolution(chosen, via=OWN if selected == role_connection else HELPER)


# A run's search choices, read from its team parameters by selection().
@dataclass(frozen=True)
class Selection:
    connection: str = ""     # the separately selected search connection; "" for none
    required: bool = False   # the run's research needs search (external discovery)
    off: bool = False        # the person turned search off for the run
    # The saved default search connection (a subscription's): used only for an
    # agent whose own runtime cannot search, never in place of a selection.
    default: str = ""


# Reads the search choices from a team's parameters (or a definition's "parameters").
# Inputs: search_connection (a connection id), search_default (the saved fallback,
#   kept only when it is a subscription route), search_required (bool), and the run's
#   search mode (search_policy.run_mode).
# Returns: a Selection; when search is off for the run, connection and default are "".
def selection(params: Mapping | None) -> Selection:
    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    if not isinstance(params, Mapping):
        return Selection()
    from harness.providers.search import search_policy

    # The run level as the permissions read it (``search_policy.run_mode``):
    # one answer to whether the person turned search off for the run.
    off = search_policy.run_mode(params) == search_policy.DISABLE
    conn = params.get("search_connection")
    conn = conn.strip() if isinstance(conn, str) else ""
    default = params.get("search_default")
    default = default.strip() if isinstance(default, str) else ""
    return Selection(connection="" if off else conn, required=bool(params.get("search_required")),
                     off=off, default="" if off or default not in SUBSCRIPTION_ROUTES else default)


# Describes for the page what a role on role_connection can do for search by itself.
# Returns: own (its route viewed), searches_itself, limitation in words when it cannot,
#   and alternatives (the other selectable routes, subscriptions first, the paid route
#   last; listed as choices, never chosen).
def role_view(role_connection: str, rts: Mapping | None = None) -> dict:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    own = route_for(role_connection, rts)
    itself = own.available and own.billing == INCLUDED
    limitation = "" if itself else (
        f"{own.name} cannot search here: {own.reason}" if own.reason
        else "paid Kimi Platform search runs only when it is selected"
        if own.connection == KIMI_PLATFORM else
        f"{own.name} runs only when no connected plan can search and Paid web search is on")
    alts = [r.view() for c, r in routes(rts).items() if c != role_connection and r.selectable]
    return {"connection": role_connection, "own": own.view(), "searches_itself": itself,
            "limitation": limitation, "alternatives": alts}


# ------------------------------------------------------------------ runtimes and launch

# The plan path's runtime (``broker.Session``'s provider) of each subscription
# search connection, and the other way round.
CONNECTION_OF = {p: c for p, c in providers.sessions().items() if c in SUBSCRIPTION_ROUTES}
PROVIDER_OF = {c: p for p, c in CONNECTION_OF.items()}
# The model a separately selected search connection's helper turn runs on when
# the run names none (``parameters.search_model``): a small one of each plan.
HELPER_MODELS = {CHATGPT: "openai/gpt-6-luna", CLAUDE: "anthropic/claude-haiku-5-5",
                 KIMI_CODE: "kimi-code/kimi-for-coding",
                 GLM_CODING: "glm-coding/glm-5.3-flash"}
# What a sandboxed run's supervisor decided its broker may grant
# (``broker_grants``): the runtimes searching is granted on, as a JSON list.
# A run reads it to ask only for what will be granted; absent outside a
# sandbox, where the session is in the same process.
GRANTS_ENV = "HASKAP_SEARCH_GRANTS"


# Whether a session on a broker provider may be granted search in this process.
# Returns: True when GRANTS_ENV is not set (no supervisor decided it); else whether the
#   provider is in the JSON list it holds (False when that JSON is invalid).
def granted_here(provider: str) -> bool:
    import json
    import os

    raw = os.environ.get(GRANTS_ENV)
    if raw is None:
        return True
    try:
        return provider in (json.loads(raw) or [])
    except ValueError:
        return False


# Bounds of search, per run unless said: how many searches a run may make (None: no
# limit; web search is on with no search limit, by the owner's decision, 2026-11-20:
# every search is still recorded), how long one helper turn may take, and the most
# model requests a helper turn may make.
MAX_SEARCHES_PER_RUN: int | None = None
HELPER_TIMEOUT_SECONDS = 180
HELPER_MAX_REQUESTS = 4

# Where each route's search goes, and why that host may be reached. No
# allow-list is widened for search: each host is one the connection already
# uses for its model requests (the GLM Coding Plan's sandbox allows api.z.ai,
# which serves both its coding endpoint and its search MCP server).
EGRESS = {
    CHATGPT: (("api.openai.com",),
              ("Codex sends a standalone search to /v1/alpha/search on the ChatGPT plan's own "
               "Responses host, with the plan's sign-in")),
    CLAUDE: (("api.anthropic.com",),
             ("Claude Code's WebSearch is a server tool run by Anthropic inside a Messages "
              "request on the Claude sign-in")),
    KIMI_CODE: (("api.kimi.ai", "api.kimi.com"),
                ("Kimi Code CLI sends WebSearch to <its provider's base>/search with the "
                 "membership sign-in (international api.kimi.ai, China api.kimi.com)")),
    GLM_CODING: (("api.z.ai",),
                 ("the web-search-prime MCP server is at api.z.ai/api/mcp/web_search_prime/mcp, "
                  "the host the GLM sandbox's allow-list already carries")),
    KIMI_PLATFORM: (("api.moonshot.ai", "api.moonshot.cn"),
                    ("Kimi Platform search is sent by Haskap with the Kimi Platform key, "
                     "through its leased connection")),
    # Each at the host its model requests go to already.
    GLM_API: (("api.z.ai",), "Z.ai's Web Search API, posted by Haskap with the GLM API key"),
    OPENROUTER: (("openrouter.ai",),
                 "OpenRouter's web search runs inside the request Haskap posts with its key"),
    OPENAI_API: (("api.openai.com",),
                 "OpenAI's web search runs inside the Responses request Haskap posts with its key"),
    ANTHROPIC_API: (("api.anthropic.com",),
                    ("Anthropic's web search runs inside the Messages request Haskap posts with "
                    "its key")),
}


# Returns the most searches a run may make: parameters.search_limit when it is a
# positive int (an older run's record), else the kept search_policy.limit when it is
# one, else MAX_SEARCHES_PER_RUN (None: no limit); capped at 100. Callers build the run's
# SearchCounter with it (harness.research.run, planner_search, the broker).
def search_limit(params: Mapping | None) -> int | None:
    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    raw = params.get("search_limit") if isinstance(params, Mapping) else None
    if not (isinstance(raw, int) and not isinstance(raw, bool) and raw > 0) \
            and isinstance(params, Mapping) and isinstance(params.get("search_policy"), Mapping):
        raw = params["search_policy"].get("limit")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return min(raw, 100)
    return MAX_SEARCHES_PER_RUN


# Returns the model a helper search turn on a connection runs on: parameters.search_model
# when it belongs to that connection's provider prefix, else HELPER_MODELS ("" for a
# connection without one).
def helper_model(connection: str, params: Mapping | None = None) -> str:
    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    raw = params.get("search_model") if isinstance(params, Mapping) else None
    prefix = {CHATGPT: "openai/", CLAUDE: "anthropic/", KIMI_CODE: "kimi-code/",
              GLM_CODING: "glm-coding/"}.get(connection)
    if isinstance(raw, str) and prefix and raw.strip().startswith(prefix):
        return raw.strip()
    return HELPER_MODELS.get(connection, "")


# Says why a helper search turn on a connection is not used under Strict search limits:
# its helper model's search is best effort. Returns "" when it is used.
def helper_strict_refusal(connection: str, params: Mapping | None = None, *,
                          strict: bool = True) -> str:
    return strict_refusal(connection, helper_model(connection, params), strict=strict)


# Returns each research agent (harness.research.run.research_agents) with the
# connections of its chain, in order, without repeats.
def agent_connections(params: Mapping | None) -> dict[str, list[str]]:
    from harness.agents import chain as chain_mod
    from harness.research import run as research_run

    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    chains = chain_mod.chains_of(dict(params or {}))
    return {aid: list(dict.fromkeys(e.route for e in chains[aid].entries))
            for aid in research_run.research_agents(params)}


# Returns each research agent with the (connection, model) entries of its chain, in
# order, without repeats.
def agent_entries(params: Mapping | None) -> dict[str, list[tuple[str, str]]]:
    from harness.agents import chain as chain_mod
    from harness.research import run as research_run

    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    chains = chain_mod.chains_of(dict(params or {}))
    return {aid: list(dict.fromkeys((e.route, e.model) for e in chains[aid].entries))
            for aid in research_run.research_agents(params)}


# Returns the research agents none of whose chain entries can search for this run (by
# itself or through the selected search connection), each with the first entry's
# refusal ("it has no connection" for an empty chain).
def agents_without_search(params: Mapping | None, *, rts: Mapping | None = None) -> dict[str, str]:
    sel = selection(params)
    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    out: dict[str, str] = {}
    for aid, conns in agent_entries(params).items():
        why = ""
        for c, model in conns:
            refused = entry_refusal(params, c, model, rts=rts, selected=sel)
            if not refused:
                why = ""
                break
            why = why or refused
        if why or not conns:
            out[aid] = why or "it has no connection"
    return out


# Says why one chain entry (connection, model) of an agent cannot search for this run,
# by itself or through the selected search connection. The per-entry search check used
# by harness.providers.availability.entry_check.
# Inputs: params are the team parameters; selected defaults to selection(params).
# Returns: the refusal, or "" when resolve gives the entry a route (and a helper route's
#   helper model is not refused under strict limits). The approved allowance
#   (chain.approved_allowance) is passed as both the paid approval and the cap.
def entry_refusal(params: Mapping | None, connection: str, model: str, *,
                  rts: Mapping | None = None, selected: Selection | None = None) -> str:
    from harness.agents import chain as chain_mod

    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    sel = selected if selected is not None else selection(params)
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    cap = chain_mod.approved_allowance(dict(params or {})) if params else 0.0
    strict = strict_of(params)
    r = resolve(connection, selected=sel.connection or None, paid_approved=cap > 0, cap_usd=cap,
                rts=rts, default=sel.default or None, model=model, strict=strict)
    if r.ok and r.via == HELPER and helper_strict_refusal(r.route.connection, params,
                                                          strict=strict):
        return f"{r.route.name}: " + helper_strict_refusal(r.route.connection, params,
                                                           strict=strict)
    return "" if r.ok else r.refusal


# Says why a run whose research must search (search_required) cannot start.
# Returns: "" when search is not required or every research agent has an entry that can
#   search. Otherwise, in order: the search_policy reason when search is turned off by
#   the person, restricted by a profile or paid search is not authorized; search off for
#   the run; no research agent; or the first agent (by id) without search, with the
#   connections that could be chosen instead (named, never chosen for the person).
def start_refusal(params: Mapping | None, *, rts: Mapping | None = None) -> str:
    sel = selection(params)
    if not sel.required:
        return ""
    # The run's permissions first (``search_policy``): search turned off, an
    # agent's profile Off, paid search not allowed, in the words the person
    # can act on. A connection that cannot search is said below, by name.
    try:
        from harness.providers.search import search_policy

        why = search_policy.required_unavailable(params, rts=rts)
    except ImportError:
        why = None
    if why is not None and why.code in (search_policy.USER_DISABLED,
                                        search_policy.PROFILE_RESTRICTED,
                                        search_policy.PAID_NOT_AUTHORIZED):
        return why.message
    if sel.off:
        return ("this task needs web search, and web search is turned off for the run: "
                "turn it on or choose a search connection")
    if not agent_connections(params):
        return ("this task needs web search, and no agent of the team may search: add a "
                "research agent")
    missing = agents_without_search(params, rts=rts)
    if not missing:
        return ""
    aid, why = next(iter(sorted(missing.items())))
    from harness.agents import chain as chain_mod

    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    c = chain_mod.chains_of(dict(params or {})).get(aid)
    # The choices the person has, named; none is taken for them.
    alts = alternatives(params, rts=rts)
    offer = (f". Search connections that can search now: {', '.join(r.name for r in alts)}"
             if alts else ". No search connection can search now")
    return (f"this task needs web search, and {c.name if c is not None else aid} has no search "
            f"connection that can run: {why.rstrip('.')}{offer}")


# Returns the search routes a person could select for a run now: each selectable one
# except the one already selected, subscriptions first, the paid route last.
def alternatives(params: Mapping | None = None, *, rts: Mapping | None = None) -> list[SearchRoute]:
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    chosen = selection(params).connection
    return [r for c, r in routes(rts).items() if r.selectable and c != chosen]


# Decides, before the run starts, what a run's broker may grant.
# Inputs: usable is the subscription connections the run may open now (None for all).
# Returns: (the broker providers whose sessions may have web search, the (provider,
#   plan model) sessions of helper search turns). Both are empty when search is off for
#   the run or no agent may search. Only agents the kept permissions let search (plus
#   Dependency check agents that search, search_policy.dependency_searchers) count; an
#   entry whose resolve fails, is paid, is not usable, or whose helper model is refused
#   under strict limits grants nothing. Paid Kimi Platform search is never granted to a
#   runtime: the Haskap process sends it.
def broker_grants(params: Mapping | None, *, usable: set[str] | None = None,
                  rts: Mapping | None = None) -> tuple[set[str], set[tuple[str, str]]]:
    from harness.agents import chain as chain_mod
    from harness.subscription import policy

    sel = selection(params)
    if sel.off:
        return set(), set()
    if isinstance(params, Mapping) and isinstance(params.get("parameters"), Mapping):
        params = params["parameters"]
    # Who may search, as the run's kept permissions say (``search_policy.for_run``;
    # read here, outside the run's sandbox): an agent that may not search is granted nothing.
    allowed_agents = _searching_agents(params)
    # And a Dependency check whose Auto searches when it judges a dependency
    # (``search_policy.dependency_searchers``): its call is granted search then.
    from harness.providers.search import search_policy

    deps = search_policy.dependency_searchers(params)
    if allowed_agents is not None:
        allowed_agents = allowed_agents | deps
    if allowed_agents is not None and not allowed_agents:
        return set(), set()
    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    approved = chain_mod.approved_allowance(dict(params or {}))
    strict = strict_of(params)
    search: set[str] = set()
    extra: set[tuple[str, str]] = set()
    conns: list[tuple[str, str]] = []
    entries = agent_entries(params)
    chains = chain_mod.chains_of(dict(params or {}))
    for aid in sorted(deps - set(entries)):
        if aid in chains:
            entries[aid] = list(dict.fromkeys((e.route, e.model) for e in chains[aid].entries))
    for aid, cs in entries.items():
        if allowed_agents is None or aid in allowed_agents:
            conns += [c for c in cs if c not in conns]
    for conn, model in conns:
        r = resolve(conn, selected=sel.connection or None, paid_approved=approved > 0,
                    cap_usd=approved, rts=rts, default=sel.default or None, model=model,
                    strict=strict)
        if not r.ok or r.via == PAID:
            continue
        c = r.route.connection
        if usable is not None and c not in usable:
            continue
        if r.via == HELPER and helper_strict_refusal(c, params, strict=strict):
            continue
        search.add(PROVIDER_OF[c])
        if r.via == HELPER:
            model = helper_model(c, params)
            extra.add((PROVIDER_OF[c], policy.plan_model(model)))
    return search, extra


# Returns the agents the run's permissions let search (search_policy.searching_agents),
# None when search_policy cannot be imported or the parameters are not a mapping (then
# every research agent may), and an empty set when the permissions cannot be read.
def _searching_agents(params: Mapping | None) -> set[str] | None:
    try:
        from harness.providers.search import search_policy
    except ImportError:
        return None
    try:
        return search_policy.searching_agents(params)
    except Exception:  # noqa: BLE001 - unreadable permissions grant nothing
        return set()
