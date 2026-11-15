# harness/runtime/recommend.py
# Purpose: Gathers what the recommended setup is computed from (model options, agent seats, paid routes, usage limits), from local records only.
# Used by: harness.runtime.profile_defaults, harness.providers.eligibility.
# The recommendation engine is harness.runtime.profile_defaults.propose. This module gives it
# its inputs: every model on every connection for a profile with its availability
# (option_list, from harness.providers.availability; profile_defaults proposes only options
# that are available or only at a standing usage limit), the agents as Seats, the paid
# auxiliary routes (aux_routes) and the usage limits that stand. It sends nothing to any
# provider and writes nothing. With Exclude API connections
# (profile_defaults.for_profiles(allow_api=False)) the engine drops every paid API route,
# including paid web search.

from __future__ import annotations

from dataclasses import dataclass

from harness import providers

# The connections Haskap does not support (Adapter.unsupported: the
# paid GLM API; the GLM Coding Plan stays): never proposed, whatever their
# records say.
NEVER_ROUTES = frozenset(a.id for a in providers.registry().values() if a.unsupported)
# Context window in tokens below which profile_defaults ranks a model later where a seat
# needs a long context.
LONG_CONTEXT = 500_000
# A usage window at this share or more, in a reading no older than quota.STALE_AFTER_S, makes
# a backup on that account rank later (unknown usage is neutral).
TIGHT_PERCENT = 90.0

# Profiles whose work becomes the candidate (``harness.workflow.agents._contributing``:
# a builder and everything below it), and the reviewers who must be independent
# of it (``harness.providers.availability.REVIEWER_PROFILES``).
# The Documentation role's Markdown changes become part of the candidate too,
# so it is a writer: reviewers stay outside its family.
WRITERS = ("lead-builder", "builder", "builder-helper", "documentation", "author", "illustrator")
# The Evaluator of a loop workflow judges the work as a reviewer does, and is
# held to the same independence (``harness.agents.chain.is_reviewer``).
REVIEWERS = ("reviewer-security", "reviewer-architecture", "lead-reviewer", "reviewer-helper",
             "evaluator")
# A research helper can serve any lead (``agents.allowed_children``): its
# primary stays with the builders' families, so under a Lead Builder it adds no
# new writer, and its backups include a reviewer family, for a Lead Reviewer.
READER_HELPERS = ("research-helper",)
# The Evaluator of a loop workflow judges what Research produced as much as a
# candidate (``harness.workflow.agents._judged``): Start refuses it when every
# model in its list shares a family with Research's primary or with that of a
# helper under Research. Research then begins outside the Evaluator's family
# (``judged_seats``).
EVALUATOR = "evaluator"


# One model on one connection, as an agent of some profile could use it, with its
# availability now, its catalogue order (legacy models sort 500 places later), the quota
# account it uses (eligibility.account_of: two models on one subscription share one) and
# whether its connection's last usage reading shows a window nearly used up (tight).
@dataclass(frozen=True)
class Option:
    route: str
    model: str
    family: str
    billing: str                      # "subscription" | "api"
    route_name: str = ""
    name: str = ""
    caps: frozenset = frozenset()
    context: int = 0
    available: bool = True
    kind: str = ""                    # availability kind when unavailable
    reason: str = ""
    limit: bool = False               # a usage limit recorded and still standing
    order: int = 0                    # catalogue position, for ties
    account: str = ""                 # quota account; "" reads as the route
    tight: bool = False               # a usage window at TIGHT_PERCENT or more, read lately

    # Returns (route, model), the identity of the option.
    @property
    def key(self) -> tuple[str, str]:
        return (self.route, self.model)

    # Returns the option as a chain selection {"route", "model"}.
    def entry(self) -> dict:
        return {"route": self.route, "model": self.model}


# An agent to propose a chain for: a profile (Agent profiles page) or a team's agent (its id,
# its profile, its parent in the delegation tree). current is its chain now. kind names the
# profile_defaults.ORDERS kind it is ranked by ("" for its profile's own); tiers, when set, are
# those tiers as local evidence reordered them (profile_defaults.propose sets both).
@dataclass(frozen=True)
class Seat:
    id: str
    profile: str
    name: str
    side: str = "other"               # writer | reviewer | reader | other
    needs: tuple[str, ...] = ("tool_calls",)
    current: tuple[dict, ...] = ()
    parent: str | None = None
    kind: str = ""
    tiers: tuple[tuple[str, ...], ...] = ()


# A paid auxiliary route a setup would use (only kind "web_search" is built here), with the
# subscription search routes that can be selected instead.
@dataclass(frozen=True)
class Aux:
    kind: str
    route: str
    name: str
    billing: str = "api"
    agents: tuple[str, ...] = ()
    # For paid web search: the subscription search routes that can be
    # selected instead now (harness.research.routes), by name.
    alternatives: tuple[str, ...] = ()
    # What one of them may still charge beside its plan (``SearchRoute.billing_note``).
    notes: tuple[str, ...] = ()


# Returns (the line a setup shows about paid web search x, whether it is a gap).
# Inputs: excluded is True when API connections are excluded from the setup.
# Returns: Not excluded: a line that paid search can be selected per run, no gap. Excluded
#   with subscription alternatives: a line naming them plus their billing notes, no gap.
#   Excluded with none: a line that no subscription can search, a gap (True).
def search_aux_line(x: Aux, *, excluded: bool) -> tuple[str, bool]:
    if not excluded:
        return ((f"Paid {x.name} search can be selected for a run; it counts against that "
                 "run's API spending cap."), False)
    if x.alternatives:
        line = (f"Paid {x.name} search is left out; research searches through "
                f"{' or '.join(x.alternatives)}, included in that subscription.")
        return " ".join((line, *x.notes)), False
    return ((f"Web search: no subscription here can search, and paid {x.name} search is left "
             "out (paid per search). Research reads the repository and fetches pages you name; "
             "connect a subscription that can search, or select paid search for one run."), True)


# Returns which side of the work a profile is on: "writer", "reviewer", "reader" or "other".
def side_of(profile: str) -> str:
    if profile in WRITERS:
        return "writer"
    if profile in REVIEWERS:
        return "reviewer"
    if profile in READER_HELPERS:
        return "reader"
    return "other"


# Returns the seats' distinct names as "A", or "A, B and C".
# Errors: IndexError for an empty list.
def _who(agents: list[Seat]) -> str:
    names = list(dict.fromkeys(a.name for a in agents))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# Returns whether the option's model has every capability the seat needs ("text" always counts).
def _suits(o: Option, a: Seat) -> bool:
    return all(c == "text" or c in o.caps for c in a.needs)


# Returns the seats whose work an Evaluator judges besides the candidate.
# Inputs: writer tells whether a seat is on the builders' side (default: side == "writer").
# Returns: [] when no seat has the evaluator profile. Otherwise every non-writer seat that is
#   a research profile (engine role rnd_compare) or has one among its ancestors (parent links
#   followed at most 10 steps).
def judged_seats(seats: list[Seat], writer=lambda a: a.side == "writer") -> list[Seat]:
    from harness.runtime import agent_profiles as ap

    if not any(a.profile == EVALUATOR for a in seats):
        return []
    research = {p.id for p in ap.PROFILES if p.role == "rnd_compare"}
    by_id = {a.id: a for a in seats}

    # Returns whether a or one of its ancestors (up to 10 steps) has a research profile.
    def under(a: Seat) -> bool:
        cur, n = a, 0
        while cur is not None and n < 10:
            if cur.profile in research:
                return True
            cur, n = by_id.get(cur.parent or ""), n + 1
        return False

    return [a for a in seats if not writer(a) and under(a)]


# Returns whether a usage limit state (accounts.limit_state output) stands now and resets on
# its own: limited true, not persistent, and problem "rate" or absent (a subscription plan
# window records none). A balance, outage or model refusal is not counted. limited is already
# false once the reset time has passed or a person allowed one attempt.
def standing_limit(state) -> bool:
    return (isinstance(state, dict) and bool(state.get("limited"))
            and not state.get("persistent")
            and str(state.get("problem") or "rate") == "rate")


# Returns whether an option is unavailable only because of a standing usage limit. The
# engine places such options after the others instead of dropping them: the limit resets, and
# which entry a run then uses is the chain's availability fallback (harness.agents.chain).
def at_limit(o: Option) -> bool:
    return o.limit and o.kind == "limited"


# Returns one sorted line per connection with a standing usage limit among the options.
def limit_lines(opts: dict[str, list[Option]]) -> list[str]:
    names = sorted({o.route_name or o.route for os_ in opts.values() for o in os_ if o.limit})
    return [f"{n} is at its usage limit, so its models are placed after others." for n in names]


# Returns whether the connection's kept usage reading (harness.providers.quota, local file
# only) is of the account in use now, no older than quota.STALE_AFTER_S, and shows a window at
# TIGHT_PERCENT or more whose reset has not passed. False when nothing is known (neutral).
def tight(route_id: str, now: float | None = None) -> bool:
    import time

    from harness.providers import quota

    if route_id not in quota.ROUTES:
        return False
    try:
        snap = quota._read(route_id)
        if not snap or snap.get("for") != quota.account_key(route_id):
            return False
        ok = snap.get("ok") if isinstance(snap.get("ok"), dict) else {}
        now = time.time() if now is None else now
        if now - float(ok.get("read_at") or 0) > quota.STALE_AFTER_S:
            return False
        for w in ok.get("windows") or []:
            if not isinstance(w, dict) or w.get("kind") == "TIME_LIMIT":
                continue
            reset = w.get("resets_at")
            if reset and float(reset) <= now:
                continue
            if w.get("over_limit") or float(w.get("used_percent") or 0) >= TIGHT_PERCENT:
                return True
    except (TypeError, ValueError, OSError):
        return False
    return False


# Returns every model on every connection for a profile as Options, from
# availability.options (local records only), each with its quota account and whether that
# account's last usage reading is tight.
# Inputs: rts is the connection routes map; when None, availability reads it and the
#   connection-level limit check below is skipped (only the option's own limit counts).
# Errors: KeyError through availability.options for an unknown profile id.
def option_list(profile_id: str, rts=None) -> list[Option]:
    from harness.catalog import capabilities
    from harness.catalog.enforcement import known_models, model_info
    from harness.providers import availability, eligibility

    order = {m: i for i, m in enumerate(known_models())}
    tights: dict[str, bool] = {}
    out = []
    for o in availability.options(profile_id, rts=rts):
        info = model_info(o["model"])
        route = (rts or {}).get(o["route"]) if rts is not None else None
        # A usage limit standing now, by what its record says (``limit_state``),
        # never the record's mere presence: one whose reset time has passed, or
        # that a person opened for one attempt, is not a limit.
        limit = standing_limit(o.get("limit")) or (
            route is not None and o.get("kind") in ("", "available", "limited")
            and standing_limit(route.limit))
        out.append(Option(route=o["route"], model=o["model"], family=o.get("family") or "",
                          billing=o.get("route_kind") or "", route_name=o.get("route_name") or "",
                          name=o.get("name") or "", caps=frozenset(info.get("caps") or ()),
                          # The window on this connection (the capability
                          # registry's: a ChatGPT plan's is Codex's 272,000,
                          # not the API's), the account's own when its tier
                          # caps it (``availability.of``'s ``context``: Kimi
                          # Plus K3).
                          context=int(o.get("context")
                                      or capabilities.window(o["route"], o["model"]) or 0),
                          available=bool(o["available"]),
                          kind=o.get("kind") or "", reason=o.get("reason") or "",
                          limit=limit,
                          order=order.get(o["model"], 999)
                          + (500 if info.get("lifecycle") == "legacy" else 0),
                          account=eligibility.account_of(o["route"]),
                          tight=tights[o["route"]] if o["route"] in tights
                          else tights.setdefault(o["route"], tight(o["route"]))))
    return out


# Returns the paid auxiliary routes a setup would use.
# Returns: [] without a research agent or when research.run.search_route finds no paid search
#   connection this run may spend on; else one web_search Aux for that connection, with the
#   selectable subscription search routes as alternatives and their billing notes.
def aux_routes(rts, research: bool) -> list[Aux]:
    if not research:
        return []
    from harness.research import run as research_run

    found = research_run.search_route(rts)
    if not found:
        return []
    from harness import providers
    from harness.providers.search import routes

    a = providers.adapter(found["route"])
    name = f"{found['name']} API" if a is not None and a.route == providers.API \
        and not found["name"].endswith("API") else found["name"]
    subs = [r for c, r in routes.routes(rts).items()
            if c in routes.SUBSCRIPTION_ROUTES and r.selectable]
    return [Aux(kind="web_search", route=found["route"], name=name,
                billing=a.route if a is not None else "api",
                alternatives=tuple(r.name for r in subs),
                notes=tuple(dict.fromkeys(r.billing_note for r in subs if r.billing_note)))]
