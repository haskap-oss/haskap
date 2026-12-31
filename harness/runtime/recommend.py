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
from harness.platform import native

# What a setup is computed from (src/runtime/recommend.rs).
_RULES = native.part("recommend")

# The connections Haskap does not support (Adapter.unsupported; none at
# present): never proposed, whatever their records say.
NEVER_ROUTES = frozenset(a.id for a in providers.registry().values() if a.unsupported)
# A usage window at this share or more, in a reading no older than quota.STALE_AFTER_S, makes
# a backup on that account rank later (unknown usage is neutral).
TIGHT_PERCENT = 90.0

# Profiles whose work becomes the candidate (the builder, and Documentation, whose Markdown
# changes become part of it too), and the reviewers who must be independent of it
# (``harness.providers.availability.REVIEWER_PROFILES``), the Evaluator among them.
WRITERS = ("builder", "documentation")
REVIEWERS = ("reviewer-security", "reviewer-architecture", "evaluator")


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
# profile_defaults.ORDERS kind it is ranked by ("" for its profile's own; profile_defaults.propose
# sets it).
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
    # selected instead now (harness.providers.search.routes), by name.
    alternatives: tuple[str, ...] = ()
    # What one of them may still charge beside its plan (``SearchRoute.billing_note``).
    notes: tuple[str, ...] = ()


# Returns which side of the work a profile is on: "writer", "reviewer" or "other".
def side_of(profile: str) -> str:
    if profile in WRITERS:
        return "writer"
    if profile in REVIEWERS:
        return "reviewer"
    return "other"


# Returns whether a usage limit state (accounts.limit_state output) stands now and resets on
# its own: limited true, not persistent, and problem "rate" or absent (a subscription plan
# window records none). A balance, outage or model refusal is not counted. limited is already
# false once the reset time has passed or a person allowed one attempt.
standing_limit = _RULES.standing_limit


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
    return [Option(**o) for o in _RULES.option_list(profile_id, rts)]


# Returns the paid auxiliary routes a setup would use.
# Returns: [] without a research agent or when search.search_route finds no paid search
#   connection this run may spend on; else one web_search Aux for that connection, with the
#   selectable subscription search routes as alternatives and their billing notes.
def aux_routes(rts, research: bool) -> list[Aux]:
    if not research:
        return []
    from harness.providers.search import search

    found = search.search_route(rts)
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
