# harness/providers/eligibility.py
# Purpose: The one deterministic eligibility rule a recommendation, a run suggestion and a pre-dispatch check share.
# Used by: harness.runtime.profile_defaults (eligible, suggest_for_run), harness.runtime.recommend
#   (Option.account), harness.providers.catalog_refresh; tests/providers/test_ranking_independence.py,
#   tests/spending/test_disabled_routes_not_dispatched.py.
# Layer 1 of the model recommendations. An entry (a model on a connection) is eligible for a role
# only when every one of these holds, and nothing (a ranking, a task assessment, local evidence,
# a person's saved order) overrides it:
# * availability.of: the connection exists, is supported and not restricted by the provider's
#   rules (route_policy, run modes), the model is in Haskap's catalogue and served there, not
#   retired, not newer than the pinned runtime, has the capabilities the role needs, is listed for
#   the account where the provider lists models, is in the account's plan, is not at a usage
#   limit, and the connection is connected and its Use this connection switch is on;
# * dispatch_gate.decide, asked as it would be at the send point (state from the same records):
#   the switch, the provider rules for the run or the conversation, and for a paid API entry the
#   spending rule. A stored key or an enabled connection is never spending approval: a paid entry
#   behind the primary, or any paid entry of a run, needs an approved allowance above 0.
# Where no run exists yet (the Agent profiles page, where="profile") a paid backup is eligible
# pending approval ("pending": "spending"), as availability.entry_check says it; the run asks.
# The quota account of an entry is account_of: two models on one subscription share one account
# (their usage limit), so they are never independent quota resilience. Nothing here sends a
# request or writes a record.

from __future__ import annotations

from harness import providers


# Returns the quota account an entry on route_id uses: for a subscription the account its plan
# sessions share (account_slots.account_of: one per subscription connection, so Opus and Sonnet
# on the Claude subscription are one account); for an API key its connection. "" for "".
def account_of(route_id: str) -> str:
    rid = str(route_id or "")
    if not rid:
        return ""
    a = providers.adapter(rid)
    if a is not None and a.route == providers.SUBSCRIPTION:
        from harness.subscription import account_slots

        return account_slots.account_of(rid)
    return rid


# Returns the switch state dispatch_gate.decide would read for a route record: "disconnected"
# when the person disconnected it, "off" when its switch is off, else "on".
def _state(route) -> str:
    if route is None:
        return "off"
    if route.disconnected:
        return "disconnected"
    return "on" if route.on else "off"


# Judges one entry for a role, as a recommendation or a run setup may propose it.
# Inputs: sel {"route", "model"}; profile and needs as availability.of takes them; rts the routes
#   map (None: accounts.routes()); where "profile" (no run yet), "setup" or "run" (a run's
#   billing), or "planner" (a person at the conversation); approved_usd the allowance approved
#   for paid entries (None: not asked yet); position the entry's place (0 primary).
# Returns: {"eligible", "kind", "reason", "billing" ("subscription"|"api"|""), "account",
#   "pending" ("spending" for a paid entry still to be approved on the profile page, else "")}.
# Never raises for an unknown route or model: they are ineligible with availability's reason.
def entry(sel: dict, *, profile: str = "", needs=None, rts=None, where: str = "profile",
          approved_usd: float | None = None, position: int = 0) -> dict:
    from harness.providers import availability
    from harness.runtime import dispatch_gate

    if rts is None:
        from harness.providers import accounts

        rts = accounts.routes()
    route_id = str((sel or {}).get("route") or "")
    if needs is None:
        from harness.runtime.agent_profiles import BY_ID

        d = BY_ID.get(profile)
        needs = tuple(d.needs) if d is not None else ("tool_calls",)
    row = availability.of(sel, tuple(needs), profile=profile, rts=rts)
    billing = dispatch_gate.billing_class(route_id)
    out = {"eligible": bool(row.get("available")), "kind": str(row.get("kind") or ""),
           "reason": str(row.get("reason") or ""), "billing": billing,
           "account": account_of(route_id), "pending": ""}
    if not out["eligible"]:
        return out
    if billing == dispatch_gate.API and where == "profile" and approved_usd is None:
        # No run yet: a paid entry is a last resort the run's spending approval decides.
        out["pending"] = "spending" if position > 0 else ""
        return out
    d = dispatch_gate.decide(route_id, auth=dispatch_gate.Authorization(
        position=position, approved_usd=float(approved_usd or 0.0),
        where="planner" if where == "planner" else "run",
        in_run=where in ("setup", "run")), state=_state(rts.get(route_id)))
    if not d.ok:
        out.update(eligible=False, kind="spending" if d.code == dispatch_gate.NOT_APPROVED
                   else "permitted", reason=d.reason)
    return out


# Returns whether a recommendation may propose option o (recommend.Option) for seat a.
# Inputs: allow_api False drops every paid API option (Exclude API connections).
# Returns: True when o is available now or unavailable only at a standing usage limit
#   (recommend.at_limit, placed after the others), not on an unsupported connection, billed
#   "subscription" (or "api" when allow_api), with every capability the seat needs, and on a
#   connection that sends images when the seat needs vision. availability.of already made an
#   option on a restricted, turned-off or disconnected connection unavailable.
def option_ok(o, a, *, allow_api: bool = True, image_routes=None) -> bool:
    from harness.runtime import recommend as rc

    if not (o.available or rc.at_limit(o)) or o.route in rc.NEVER_ROUTES:
        return False
    if o.billing != "subscription" and not (allow_api and o.billing == "api"):
        return False
    if not rc._suits(o, a):
        return False
    if "vision" in a.needs:
        if image_routes is None:
            from harness.catalog import capabilities

            image_routes = capabilities.image_routes()
        if o.route not in image_routes:
            return False
    return True
