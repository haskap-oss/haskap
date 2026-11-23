# harness/catalog/capabilities.py
# Purpose: The provider capability registry, read from harness/catalog/models.yaml.
# Used by: harness.agents.roles, harness.config, harness.context.observe, harness.providers,
#   harness.providers.accounts, and 17 other modules.
#
# What each connection and each model on it can do, read from
# harness/catalog/models.yaml and nowhere else.
#
# One record per connection (route()): its billing (subscription or
# pay_as_you_go, by the connection, whatever its credential looks like), the
# model family it serves (evaluator independence), the runtime that sends its
# requests, the ways of running it the provider's rules allow (interactive,
# unattended), how that runtime compacts a conversation and whether Haskap can
# choose where with a documented setting, and how a request's output and a
# turn's request grant are held.
#
# One record per model on each connection that serves it (capability()): its
# window there (for example a ChatGPT plan's is Codex's, not the API's), its
# output limit, whether its hidden reasoning counts as output, and how a larger
# window is asked for. Every figure carries its standing (verified, reported,
# documented, provisional, unknown) and its sources; an unknown figure is None,
# never a guess. No model, network or SDK imports.
#
# A model's window and output limit on a connection, in one order (limits()):
# first what the connection's own client or provider reported for this account
# (harness.providers.client_models.reported: "as Kimi reported"), then this
# file's entry ("Haskap's notes": ``plan_context`` by tier, the connection's or
# the model's figure), then the pinned models.dev snapshot ("models.dev"). A
# figure this file marks ``unknown`` is not filled from models.dev: the provider
# states none there. capability(), window() and so everything that sizes a
# request, compacts, shows a model or checks a context need read them this way.

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

PATH = Path(__file__).with_name("models.yaml")

VERIFIED, DOCUMENTED, PROVISIONAL, UNKNOWN = "verified", "documented", "provisional", "unknown"
# A figure the connection's own client or provider reported for this account.
REPORTED = "reported"
STANDINGS = (VERIFIED, REPORTED, DOCUMENTED, PROVISIONAL, UNKNOWN)
# Where a limit Haskap uses came from (limits()), first to last.
FROM_CLIENT, FROM_NOTES, FROM_MODELS_DEV = "client", "haskap", "models.dev"
SUBSCRIPTION, PAY_AS_YOU_GO = "subscription", "pay_as_you_go"
BILLINGS = (SUBSCRIPTION, PAY_AS_YOU_GO)
INTERACTIVE, UNATTENDED = "interactive", "unattended"
MODES = (INTERACTIVE, UNATTENDED)
ELIGIBLE = "eligible"
HARD, BEST_EFFORT, MONITORED = "hard", "best_effort", "monitored"
# Whether Haskap can choose where a runtime compacts with a setting the
# provider documents.
THRESHOLDS = ("documented", "undocumented", "absent")
# What each model figure is, as a model or a connection states it.
FIGURES = ("context", "context_max", "max_input", "max_output")



# One compaction setting of a runtime: whether the provider documents it,
# whether it was seen to work on the pinned runtime (None: not tried), and what
# it does.
@dataclass(frozen=True)
class Control:
    setting: str
    documented: bool
    # Seen to move compaction in Haskap's sessions on the pinned runtime;
    # None: not tried.
    effective: bool | None
    does: str
    # The figures the runtime holds the setting to (its accepted range...).
    params: dict = field(default_factory=dict, compare=False)


# How a connection's runtime compacts a conversation (native, threshold) and
# the settings that move it.
@dataclass(frozen=True)
class Compaction:
    native: str
    threshold: str
    controls: tuple[Control, ...] = ()

    # Returns: The settings the provider documents that were seen to work.
    def documented_controls(self) -> tuple[Control, ...]:
        return tuple(c for c in self.controls if c.documented and c.effective)


# How a request's output limit is held on a connection (kind, for example
# MONITORED).
@dataclass(frozen=True)
class OutputLimit:
    setting: str
    kind: str
    documented: bool


# How a turn's request grant is held on a connection, and by how many requests
# it may be overshot.
@dataclass(frozen=True)
class RequestBound:
    kind: str
    overshoot: int
    by: str


# One connection's record in the registry (routes in models.yaml). modes maps
# each mode to ELIGIBLE or the sentence why it is not.
@dataclass(frozen=True)
class Route:
    id: str
    billing: str
    overage: str
    family: str
    runtime: str
    # Each mode: ``ELIGIBLE``, or the one sentence why it is not.
    modes: dict[str, str]
    compaction: Compaction
    output: OutputLimit
    request_bound: RequestBound
    sources: tuple[str, ...]
    # How image bytes reach the model here ("": none are sent).
    images: str = ""
    # The runtime's reasoning setting ("" none), the levels it takes, and why
    # it has none.
    effort: str = ""
    effort_levels: frozenset[str] = frozenset()
    no_effort: str = ""

    # Returns: True when mode is recorded as ELIGIBLE.
    def eligible(self, mode: str) -> bool:
        return self.modes.get(mode) == ELIGIBLE

    # Returns: Why mode is not allowed on this connection ("" when it is); a mode
    #   the record does not name is not allowed.
    def ineligible(self, mode: str) -> str:
        got = self.modes.get(mode)
        if got == ELIGIBLE:
            return ""
        return got or f"{mode} use of this connection is not recorded as allowed."


# What one model can do on one connection: its window, output limit and
# reasoning, each with its standing, and the route's facts.
@dataclass(frozen=True)
class Capability:
    route: str
    ref: str
    name: str
    caps: frozenset[str]
    # The window that applies on this connection (the smallest a plan tier
    # gets, where it depends on the tier: ``plan_context``); None: unknown.
    context: int | None
    # The most any configuration of this connection is recorded to reach.
    context_max: int | None
    max_input: int | None
    max_output: int | None
    # "in_output": it reasons, and the hidden reasoning counts toward the
    # output limit and is billed as output; "reasons": it reasons, counted
    # how is not stated; "none"; "unknown": not recorded.
    reasoning: str
    # How the larger window is asked for on this connection ("" for nothing
    # to ask: the window is the default).
    large_window: str
    # ``{ladder: {tier: tokens}}``: the window from a tier up.
    plan_context: dict
    status: dict[str, str]
    sources: tuple[str, ...]
    facts: Route = field(repr=False, compare=False, default=None)  # type: ignore[assignment]
    # Where ``context`` and ``max_output`` came from ({figure: FROM_CLIENT, FROM_NOTES or
    # FROM_MODELS_DEV}), and who reported a client's figure ("Kimi").
    limit_source: dict = field(default_factory=dict, compare=False)
    reported_by: str = field(default="", compare=False)

    # Returns: The connection's model family.
    @property
    def family(self) -> str:
        if self.facts.family:
            return self.facts.family
        from harness import providers

        return providers.family_of(self.ref)

    # Returns: The connection's billing.
    @property
    def billing(self) -> str:
        return self.facts.billing

    # Returns: The connection's compaction record.
    @property
    def compaction(self) -> Compaction:
        return self.facts.compaction

    # Returns: The connection's output limit record.
    @property
    def output_limit(self) -> OutputLimit:
        return self.facts.output

    # Returns: The connection's request bound record.
    @property
    def request_bound(self) -> RequestBound:
        return self.facts.request_bound

    # Returns: "verified", "documented", "provisional" or "unknown" for one figure;
    #   an unrecorded figure is unknown, a recorded one without a status is
    #   documented.
    def standing(self, figure: str) -> str:
        value = getattr(self, figure, None)
        if value is None or value == "" or value == UNKNOWN:
            return UNKNOWN
        return self.status.get(figure, DOCUMENTED)

    # Returns: The capability as a JSON-ready dict, with the standing of each
    #   figure.
    def view(self) -> dict:
        return {"route": self.route, "ref": self.ref, "name": self.name,
                "family": self.family, "billing": self.billing,
                **{f: getattr(self, f) for f in FIGURES},
                "reasoning": self.reasoning, "large_window": self.large_window,
                "status": {f: self.standing(f) for f in FIGURES},
                "compaction": {"threshold": self.compaction.threshold,
                               "documented": [c.setting for c in self.compaction.documented_controls()]},
                "output_limit": self.output_limit.kind,
                "request_bound": {"kind": self.request_bound.kind,
                                  "overshoot": self.request_bound.overshoot},
                "modes": dict(self.facts.modes), "sources": list(self.sources),
                "limit_source": dict(self.limit_source),
                **({"reported_by": self.reported_by} if self.reported_by else {})}


# ------------------------------------------------------------------ loading

_RAW: dict = {}


# Returns: The registry file as read (once per process; {} for a file that is
#   not a mapping).
# Errors: OSError and yaml.YAMLError through reading and parsing.
def raw() -> dict:
    if not _RAW:
        import yaml

        data = yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}
        _RAW.update(data if isinstance(data, dict) else {})
    return _RAW


# Forgets the cached file and routes, so the next call reads it again (for a
# test that edits it).
def reload() -> None:
    _RAW.clear()
    _ROUTES.clear()


# Returns: The registry's sources table, as strings.
def sources() -> dict[str, str]:
    return {str(k): str(v) for k, v in (raw().get("sources") or {}).items()}


# Returns: Every model's own record, by reference: models.yaml's, and each model a
#   connection's own client listed (harness.providers.client_models.additions: a model
#   models.yaml never heard of, or one it has but not on that connection, is served there).
# Errors: Raises ValueError when a record is not a mapping (never read as a
#   list of capabilities).
def models() -> dict[str, dict]:
    # Inside a catalogue pin (harness.catalog.pinned) one answer serves the block, which
    # only reads it: a pick asks for the table for every model it checks.
    from harness.catalog import pin_memo
    from harness.providers import client_models

    memo = pin_memo()
    key = client_models.token()
    if memo is not None:
        hit = memo.get("models")
        if hit is not None and hit[0] == key and hit[1] is raw():
            return hit[2]
    out = _models()
    if memo is not None:
        memo["models"] = (key, raw(), out)
    return out


# Returns: models() worked out afresh.
def _models() -> dict[str, dict]:
    out = {}
    for k, v in (raw().get("models") or {}).items():
        if not isinstance(v, dict):
            raise ValueError(  # noqa: TRY004 - a file error, not a type error
                f"harness/catalog/models.yaml: models.{k} must be a mapping "
                f"(caps, max_output, ...), not {type(v).__name__}")
        out[str(k)] = dict(v)
    from harness.providers import client_models

    for k, v in client_models.additions().items():
        if k in out:
            out[k]["served_on"] = {**(out[k].get("served_on") or {}), **v["served_on"]}
        else:
            out[k] = {**v, "served_on": dict(v["served_on"])}
    return out


_ROUTES: dict[str, Route] = {}


# Returns: v when it is an int (not a bool), else None.
def _int(v) -> int | None:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) else None


# Returns: A Route from its models.yaml entry, with defaults for what the entry
#   leaves out (threshold "absent", output kind MONITORED, request bound
#   BEST_EFFORT).
def _route(rid: str, doc: dict) -> Route:
    comp = doc.get("compaction") or {}
    out = doc.get("output") or {}
    bound = doc.get("request_bound") or {}
    modes = {str(k): str(v) for k, v in (doc.get("modes") or {}).items()}
    return Route(
        id=rid, billing=str(doc.get("billing") or ""), overage=str(doc.get("overage") or ""),
        family=str(doc.get("family") or ""), runtime=str(doc.get("runtime") or ""), modes=modes,
        compaction=Compaction(
            native=str(comp.get("native") or ""), threshold=str(comp.get("threshold") or "absent"),
            controls=tuple(Control(str(c.get("setting") or ""), c.get("documented") is True,
                                   c.get("effective") if isinstance(c.get("effective"), bool)
                                   else None, str(c.get("does") or ""),
                                   dict(c.get("params") or {}))
                           for c in comp.get("controls") or () if isinstance(c, dict))),
        output=OutputLimit(str(out.get("setting") or ""), str(out.get("kind") or MONITORED),
                           out.get("documented") is True),
        request_bound=RequestBound(str(bound.get("kind") or BEST_EFFORT),
                                   _int(bound.get("overshoot")) or 0, str(bound.get("by") or "")),
        sources=tuple(str(s) for s in doc.get("sources") or ()),
        images=str(doc.get("images") or ""),
        effort=str((doc.get("effort") or {}).get("setting") or ""),
        effort_levels=frozenset(str(x) for x in (doc.get("effort") or {}).get("levels") or ()),
        no_effort=str((doc.get("effort") or {}).get("none") or ""))


# Returns: The connection's record (all routes are built on first use), or
#   None for one the registry does not know.
def route(route_id: str) -> Route | None:
    if not _ROUTES:
        for rid, doc in (raw().get("routes") or {}).items():
            if isinstance(doc, dict):
                _ROUTES[str(rid)] = _route(str(rid), doc)
    return _ROUTES.get(route_id)


# Returns: The first compaction setting of the connection whose name contains
#   setting, or None.
def control(route_id: str, setting: str) -> Control | None:
    r = route(route_id)
    if r is None:
        return None
    return next((c for c in r.compaction.controls if setting in c.setting), None)


# Returns: Every connection id, in the file's order.
def route_ids() -> list[str]:
    route("")
    return list(_ROUTES)


# Returns: The connection a plan runtime's provider name or an API adapter id
#   is (harness.providers.route_of_session()), else the name unchanged.
def route_of(provider: str) -> str:
    from harness import providers

    return providers.route_of_session(provider) or provider


# Returns: "subscription" or "pay_as_you_go" for the connection; "" when
#   unknown.
def billing_of(route_id: str) -> str:
    r = route(route_id)
    return r.billing if r is not None else ""


# Returns: The connection's model family, or "" when unknown.
def family_of(route_id: str) -> str:
    r = route(route_id)
    return r.family if r is not None else ""


# Returns: (allowed, why not): whether the provider's rules as recorded allow
#   running route_id in mode. An unknown connection is not eligible.
def eligible(route_id: str, mode: str) -> tuple[bool, str]:
    r = route(route_id)
    if r is None:
        return False, f"{route_id!r} is not a connection Haskap knows."
    why = r.ineligible(mode)
    return (not why), why


# ------------------------------------------------------------------ models

# Returns: The reference of model (a reference or a bare id) as served on
#   route_id; "" when no model of that id is served there.
def _ref(route_id: str, model: str) -> str:
    table = models()
    if model in table:
        return model
    for ref, info in table.items():
        if ref.split("/", 1)[-1] == model and route_id in (info.get("served_on") or {}):
            return ref
    return ""


# Returns: The references served on the connection, in the file's order.
def models_on(route_id: str) -> list[str]:
    return [ref for ref, info in models().items() if route_id in (info.get("served_on") or {})]


# Returns: What model can do on route_id: its own record with what the
#   connection's served_on entry overrides; None when the connection does not
#   serve it.
def capability(route_id: str, model: str) -> Capability | None:
    facts = route(route_id)
    ref = _ref(route_id, model)
    if facts is None or not ref:
        return None
    info = models()[ref]
    on = (info.get("served_on") or {})
    if route_id not in on:
        return None
    over = on.get(route_id) or {}

    # Returns: The connection's value for name when it sets one, else the
    #   model's.
    def pick(name):
        return over[name] if name in over else info.get(name)

    status = {**(info.get("status") or {}), **(over.get("status") or {})}
    plan_ctx = ((info.get("plan_context") or {}).get(route_id)) or {}
    # Each limit in its order: the client's report for this account, Haskap's notes, the
    # models.dev snapshot (not for a figure the notes mark unknown).
    told = _reported(route_id, ref)
    snap: dict | None = None
    got: dict = {}
    where: dict = {}
    for figure in ("context", "max_output"):
        if told.get(figure):
            got[figure], where[figure] = int(told[figure]), FROM_CLIENT
            status[figure] = REPORTED
        elif _int(pick(figure)) is not None:
            # (A model only a client listed has no notes of Haskap's: its record's figures
            # are the snapshot's, client_models.additions.)
            got[figure] = _int(pick(figure))
            where[figure] = FROM_MODELS_DEV if info.get("listed") else FROM_NOTES
        elif status.get(figure) != UNKNOWN:
            snap = _snapshot(ref) if snap is None else snap
            if _int(snap.get(figure)):
                got[figure], where[figure] = int(snap[figure]), FROM_MODELS_DEV
    ctx = got.get("context")
    sizes = [s for steps in plan_ctx.values() if isinstance(steps, dict)
             for s in steps.values() if isinstance(s, int)]
    ctx_max = _int(pick("context_max")) or max([*sizes, *([ctx] if ctx else [])], default=None)
    src = over.get("sources") or ([info["source"]] if info.get("source") else [])
    return Capability(
        route=route_id, ref=ref, name=str(info.get("name") or ref),
        caps=frozenset(str(c) for c in info.get("caps") or ()),
        context=ctx, context_max=ctx_max, max_input=_int(pick("max_input")),
        max_output=got.get("max_output"),
        reasoning=str(pick("reasoning") or UNKNOWN), large_window=str(over.get("large_window") or ""),
        plan_context={str(k): dict(v) for k, v in plan_ctx.items() if isinstance(v, dict)},
        status={str(k): str(v) for k, v in status.items()},
        sources=tuple(str(s) for s in src), facts=facts, limit_source=where,
        reported_by=str(told.get("by") or "") if where.get("context") == FROM_CLIENT
        or where.get("max_output") == FROM_CLIENT else "")


# Returns: What route_id's own client or provider reported of ``ref``'s limits for this
#   account (harness.providers.client_models.reported), or {} when nothing was, or it
#   cannot be read here.
def _reported(route_id: str, ref: str) -> dict:
    try:
        from harness.providers import client_models

        return client_models.reported(route_id, ref)
    except Exception:  # noqa: BLE001 - no report readable here (a sandbox): Haskap's notes
        return {}


# Returns: The pinned models.dev snapshot's context and output limit of ``ref`` ({} without).
def _snapshot(ref: str) -> dict:
    try:
        from harness.providers import models_dev

        f = models_dev.facts(ref)
    except Exception:  # noqa: BLE001 - no snapshot: nothing from it
        return {}
    return {k: f[k] for k in ("context", "max_output") if _int(f.get(k))}


# Returns: The window model has on route_id for an account of tier level (None:
#   the account's recorded tier where it can be read; an unknown tier gets the
#   smallest window); None when the connection does not serve the model.
def window(route_id: str, model: str, level: str | None = None) -> int | None:
    c = capability(route_id, model)
    if c is None:
        return None
    if not c.plan_context or c.limit_source.get("context") == FROM_CLIENT:
        # (The client's report is this account's window: its tier's, whatever the tier.)
        return c.context
    from harness.providers import availability

    if level is None:
        try:
            from harness.providers import accounts

            level = accounts.plan_level(route_id)
        except Exception:  # noqa: BLE001 - unreadable here (a sandbox): the smallest
            level = ""
    return availability.plan_context(route_id, c.ref, level or "") or c.context


# Returns: The window and output limit ``model`` has on ``route_id`` for this account, in
#   order (the client's report, Haskap's notes with the tier's ``plan_context``, models.dev),
#   with where each came from and the words the picker shows for it: {"context",
#   "context_source", "context_words", "max_output", "output_source", "output_words",
#   "reported_by"}; None when the connection does not serve the model.
def limits(route_id: str, model: str, level: str | None = None) -> dict | None:
    c = capability(route_id, model)
    if c is None:
        return None
    out = {"context": window(route_id, model, level), "max_output": c.max_output,
           "context_source": c.limit_source.get("context", ""),
           "output_source": c.limit_source.get("max_output", ""), "reported_by": c.reported_by}
    out["context_words"] = source_words(route_id, "context", out["context_source"],
                                        c.reported_by, c.status.get("context", ""))
    out["output_words"] = source_words(route_id, "max_output", out["output_source"],
                                       c.reported_by, c.status.get("max_output", ""))
    return out


# What each connection's own client or provider reports for the account, and who: {route:
#   (who, figures)}. While Haskap's notes stand in for a provisional figure one of these
#   reports, the picker says "until <who> reports it".
REPORTS = {"kimi-code": ("Kimi", ("context",)),
           "copilot": ("GitHub Copilot", ("context", "max_output")),
           "claude-code": ("Claude Code", ("context", "max_output")),
           "chatgpt": ("Codex", ("context",)),
           "openrouter": ("OpenRouter", ("context", "max_output")),
           "anthropic": ("Anthropic", ("context", "max_output")),
           "kimi": ("Kimi", ("context",))}


# Returns: Where ``figure``'s limit came from, as the picker's details say it: "as Kimi
#   reported", "Haskap's notes" (", until Kimi reports it" for a provisional figure the
#   connection's client reports), "models.dev"; "" for none.
def source_words(route_id: str, figure: str, source: str, by: str = "",
                 standing: str = "") -> str:
    if source == FROM_CLIENT:
        return f"as {by or 'the client'} reported"
    if source == FROM_MODELS_DEV:
        return "models.dev"
    if source == FROM_NOTES:
        who, figures = REPORTS.get(route_id, ("", ()))
        until = who and figure in figures and standing == PROVISIONAL
        return "Haskap's notes" + (f", until {who} reports it" if until else "")
    return ""


REASONS = ("in_output", "reasons")


# Returns: True when the model is recorded as reasoning before it answers,
#   False when recorded as not, None when not recorded.
def reasons(ref: str) -> bool | None:
    info = models().get(ref)
    if info is None:
        return None
    got = str(info.get("reasoning") or UNKNOWN)
    return None if got == UNKNOWN else got in REASONS


# Returns: The model's own recorded output limit, or None.
def max_output(ref: str) -> int | None:
    return _int((models().get(ref) or {}).get("max_output"))


# Returns: Every subscription connection id, sorted.
def subscription_routes() -> tuple[str, ...]:
    return tuple(sorted(r for r in route_ids() if billing_of(r) == SUBSCRIPTION))


# Returns: Every per-token connection id, in the registry's order.
def pay_as_you_go_routes() -> tuple[str, ...]:
    return tuple(r for r in route_ids() if billing_of(r) == PAY_AS_YOU_GO)


# Returns: The connections that send image bytes to the model (of that billing
#   only, when given), each with the code that does it.
def image_routes(billing: str = "") -> dict[str, str]:
    return {r: route(r).images for r in route_ids()
            if route(r).images and (not billing or billing_of(r) == billing)}


# Returns: The model families none of whose recorded models has the vision
#   capability.
def text_only_families() -> frozenset[str]:
    seen: dict[str, bool] = {}
    for info in models().values():
        for rid in info.get("served_on") or {}:
            fam = family_of(rid)
            if fam:
                seen[fam] = seen.get(fam, False) or "vision" in (info.get("caps") or ())
    return frozenset(f for f, vision in seen.items() if not vision)
