# tests/planning/test_recommended_setup.py
# Purpose: Checks the generated recommended setup (harness.runtime.profile_defaults) as invariants
#   over the configuration it produces for every agent profile in a range of connection worlds.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs through the real availability, capability registry and profile save check and, for the
# scenarios, the real chain checks (chain.evaluate) and dispatch decision (dispatch_gate.decide).
# Invariants:
# - every role has a valid chain of at most six positions from what is usable now, each position
#   one the profile's save check accepts, Primary the best-ordered eligible model of its side
#   (profile_defaults.ORDERS) and Backup 1 a suited model on another subscription when there is one;
# - a paid API position never comes before a subscription one, and none at all when API
#   connections are excluded; every paid position says it is used only if enabled and approved;
# - independent review: reviewers and the Evaluator begin outside every writer's primary family,
#   no writer position can leave a reviewer without an entry outside the writers' families, and
#   Research begins outside the Evaluator's;
# - Kimi Code is proposed to every role its models suit, run roles included, like any other
#   subscription, and the Kimi Platform API never stands in for it;
# - a second model on one subscription is never counted as another subscription: it is marked
#   shared and comes only after every other usable subscription;
# - refreshing the recommendation writes nothing, and nothing the person chose is changed by a
#   refresh, an Apply or a new connection; a change the person unticks is not applied.
# The scenarios walk the generated chains at the routing and dispatch boundary (stand-in
# connection states; no provider is asked anything) and say which position served each role, or
# why it stopped. The connections are simulated: accounts.routes answers from a fixed state.

from __future__ import annotations

import dataclasses

import pytest

from harness import providers
from harness.agents import chain as chain_mod
from harness.catalog import capabilities
from harness.providers import accounts, availability, route_policy
from harness.runtime import agent_profiles as ap
from harness.runtime import dispatch_gate
from harness.runtime import profile_defaults as pd
from harness.runtime import recommend as rc

SUBS = ("claude-code", "chatgpt", "glm-coding", "kimi-code")
APIS = ("anthropic", "openai", "kimi")
WORLDS = {
    "all": SUBS + APIS,
    "subscriptions": SUBS,
    "no-claude": tuple(x for x in SUBS + APIS if x != "claude-code"),
    "no-chatgpt": tuple(x for x in SUBS + APIS if x != "chatgpt"),
    "no-glm": tuple(x for x in SUBS + APIS if x != "glm-coding"),
    "no-kimi-code": tuple(x for x in SUBS + APIS if x != "kimi-code"),
    "claude-chatgpt": ("claude-code", "chatgpt"),
    "one-api": SUBS + ("openai",),
    "claude-glm-kimi-api": ("claude-code", "glm-coding", "kimi"),
    # The states a connection can be in beside connected: turned off, a model
    # the plan lacks, a usage limit standing now.
    "chatgpt-off": SUBS + APIS,
    "no-haiku": SUBS + APIS,
    "claude-at-limit": SUBS + APIS,
}
NO_HAIKU = {"claude-haiku-5-5": {"problem": "plan", "limited": True, "persistent": True,
                                 "reason": "Not included in your Claude plan."}}
PLUS_HS = {"kimi-for-coding-highspeed": {"problem": "plan", "limited": True, "persistent": True,
                                          "reason": "Not included in your Kimi Code plan (Plus)."}}


# Builds a route as accounts.routes answers it, including the provider's refused ways of
# running (route_policy) and Kimi Code's high-speed model marked as outside the Plus plan.
# Returns: The accounts.Route.
def _route(aid: str, state: str = "ready") -> accounts.Route:
    a = providers.adapter(aid)
    if a.unsupported and state != "not_connected":
        state = "unsupported"
    r = accounts.Route(adapter=a, connected=state != "not_connected", permitted=True, state=state,
                       reason="" if state == "ready" else "Connect it.",
                       model_limits=PLUS_HS if aid == "kimi-code" else None)
    modes = {m: why for m in (route_policy.INTERACTIVE, route_policy.UNATTENDED)
             if (why := route_policy.reason(aid, m))}
    return dataclasses.replace(r, refused_modes=modes) if modes else r


# Builds the routes for a world (connected ids ready, the rest not connected), applies the named
# variant (ChatGPT switched off, no Haiku on the plan, Claude at its limit) and patches
# accounts.routes to return them.
# Returns: The route dict.
def world(monkeypatch, connected, name: str = "") -> dict:
    rts = {a.id: _route(a.id, "ready" if a.id in connected else "not_connected")
           for a in providers.registry().values()}
    if name == "chatgpt-off":
        rts["chatgpt"] = dataclasses.replace(rts["chatgpt"], switch=False)
    elif name == "no-haiku":
        rts["claude-code"] = dataclasses.replace(rts["claude-code"], model_limits=NO_HAIKU)
    elif name == "claude-at-limit":
        rts["claude-code"] = dataclasses.replace(rts["claude-code"], state="limited", limit={
            "limited": True, "problem": "rate", "reason": "At its 5-hour limit."})
    monkeypatch.setattr(accounts, "routes", lambda cwd=None: rts)
    return rts


# Returns: The recommended setup for routes with no saved profiles (pd.for_profiles).
def generated(rts, *, allow_api=True) -> dict:
    return pd.for_profiles(rts, saved={}, allow_api=allow_api)


# Returns: The model family of a chain entry.
def fam(e: dict) -> str:
    return chain_mod.entry_family(e["route"], e["model"])


# Returns: The billing kind of an entry's route ("subscription" or "pay_as_you_go").
def billing(e: dict) -> str:
    return capabilities.billing_of(e["route"])


# Returns: The options profile pid may be given on these routes, as the setup filters them.
def options_for(pid: str, rts, *, allow_api=True) -> list[rc.Option]:
    seat = next(s for s in pd.profile_seats({}) if s.profile == pid)
    return pd.eligible(rc.option_list(pid, rts), seat, allow_api=allow_api)


# Returns: The setup's seat for profile pid.
def seat(pid: str) -> rc.Seat:
    return next(s for s in pd.profile_seats({}) if s.profile == pid)


# Returns: Where the evidence order (profile_defaults.ORDERS) puts a model for this role, as
#   (tier, position); an unlisted model comes after every listed one.
def place(o: rc.Option, pid: str) -> tuple[int, int]:
    flat = [m for tier in pd.ORDERS[pd.ROLE_ORDER[pid]] for m in tier]
    tier = next((t for t, ms in enumerate(pd.ORDERS[pd.ROLE_ORDER[pid]]) if o.model in ms), 99)
    return (tier, flat.index(o.model) if o.model in flat else len(flat))


# Returns: Whether the model is in the role's first evidence tier.
def suited(o: rc.Option, pid: str) -> bool:
    return place(o, pid)[0] == 0


WRITERS = tuple(p.id for p in ap.PROFILES if pd._side(seat(p.id)) == "writer")
REVIEWERS = tuple(p.id for p in ap.PROFILES if pd._side(seat(p.id)) == "reviewer")
RESEARCH = tuple(p.id for p in ap.PROFILES if p.role == "rnd_compare")
CASES = [(w, api) for w in WORLDS for api in (True, False)]


# Returns: The setup's agent rows keyed by profile id.
def _rows(out) -> dict[str, dict]:
    return {a["profile"]: a for a in out["agents"]}


# Returns: The subscriptions this role may hold in its chain: a writer never on the reviewers'
#   family (except a reader that serves a Lead Reviewer), a reviewer's primary only outside the
#   writers' families.
def usable_subscriptions(pid: str, rts, out, primary: dict) -> set[str]:
    reviewers_f = set(out["families"]["reviewers"])
    side = pd._side(seat(pid))
    return {o.route for o in options_for(pid, rts) if o.billing == "subscription"
            and not (side == "writer" and pid not in pd.DUAL_READERS
                     and o.family in reviewers_f - {fam(primary)})}


# ------------------------------------------------------------------ invariants


# In every world, with and without API connections, each role has a valid, duplicate-free chain
# of usable positions whose Primary is the best-ordered eligible model and whose Backup 1 is on
# another subscription when a suited one exists; a role with nothing usable is named in a gap.
@pytest.mark.parametrize("name,allow_api", CASES)
def test_every_role_has_a_valid_six_position_chain_quality_ordered_first(
        monkeypatch, name, allow_api):
    rts = world(monkeypatch, WORLDS[name], name)
    out = generated(rts, allow_api=allow_api)
    rows = _rows(out)
    assert set(rows) == {p.id for p in ap.PROFILES}
    writer_f = set(out["families"]["writers"]) or {fam(rows[p]["proposed"][0]) for p in WRITERS
                                                   if rows[p]["proposed"]}
    eval_f = {fam(rows["evaluator"]["proposed"][0])} if rows["evaluator"]["proposed"] else set()
    for pid, a in rows.items():
        chain = a["proposed"]
        if not chain:
            # Nothing usable: said as a gap that names the agent.
            assert any(a["name"] in g for g in out["gaps"]), (name, pid, out["gaps"])
            continue
        assert len(chain) <= ap.POSITIONS
        assert len({(e["route"], e["model"]) for e in chain}) == len(chain), (pid, chain)
        assert ap.validate(pid, chain[0], chain[1:], rts=rts) == [], (name, pid, chain)
        for e in chain:
            row = availability.of(e, ap.BY_ID[pid].needs, profile=pid, rts=rts)
            # Usable now, or at a usage limit that resets (placed after the others).
            assert row["available"] or row["kind"] == "limited", (name, pid, e, row["reason"])
        # Primary: the best-ordered eligible model of the families its side
        # may begin on (a subscription first).
        opts = options_for(pid, rts, allow_api=allow_api)
        side = pd._side(seat(pid))
        allowed = [o for o in opts if (side != "reviewer" or o.family not in writer_f)
                   and (pid not in RESEARCH or o.family not in eval_f
                        or not any(x.family not in eval_f for x in opts))
                   and (side != "writer" or o.family in writer_f)]
        subs = [o for o in allowed if o.billing == "subscription"] or allowed
        # A connection at a usage limit that stands goes after the others.
        subs = [o for o in subs if not o.limit] or subs
        best = min(place(o, pid) for o in subs)
        p = next(o for o in opts if (o.route, o.model) == (chain[0]["route"], chain[0]["model"]))
        assert place(p, pid) == best, (name, pid, chain[0], best)
        assert not p.limit or all(o.limit for o in subs), (name, pid, chain[0])
        # Backup 1: suited, on another subscription when one has a suited model.
        if len(chain) > 1 and billing(chain[0]) == "subscription":
            b1 = next(o for o in opts if (o.route, o.model) == (chain[1]["route"],
                                                                chain[1]["model"]))
            others = [o for o in opts if o.billing == "subscription" and suited(o, pid)
                      and o.route != chain[0]["route"] and o.key != p.key
                      and not (side == "writer" and o.family in out["families"]["reviewers"]
                               and pid not in pd.DUAL_READERS)]
            if others:
                assert b1.route != chain[0]["route"] and suited(b1, pid), (
                    name, pid, chain[:2])
        # The reasons cite the evidence the positions rest on.
        if a["evidence"].get("primary"):
            assert set(a["evidence"]["sources"]) <= set(pd.SOURCES), (pid, a["evidence"])


# A paid API position never precedes a subscription the role could use (except a reviewer whose
# only independent model is paid), is absent when APIs are excluded, and carries the paid note.
@pytest.mark.parametrize("name,allow_api", CASES)
def test_a_paid_api_never_comes_before_an_eligible_subscription(
        monkeypatch, name, allow_api):
    rts = world(monkeypatch, WORLDS[name], name)
    out = generated(rts, allow_api=allow_api)
    for a in out["agents"]:
        kinds = [billing(e) for e in a["proposed"] or ()]
        if not allow_api:
            assert "pay_as_you_go" not in kinds, (name, a["profile"], a["proposed"])
        if "pay_as_you_go" in kinds:
            first_paid = kinds.index("pay_as_you_go")
            later = [e for e in a["proposed"][first_paid:] if billing(e) == "subscription"]
            # Only a reviewer whose one independent model is paid begins on it;
            # its subscriptions of the writers' families then follow.
            w_prim = {fam(x["proposed"][0]) for x in out["agents"]
                      if x["proposed"] and x["profile"] in WRITERS}
            assert not later or (a["profile"] in REVIEWERS and first_paid == 0
                                 and all(fam(e) in w_prim for e in later)), (
                name, a["profile"], kinds)
            # A subscription this role could have used is in the chain first.
            subs = usable_subscriptions(a["profile"], rts, out, a["proposed"][0])
            assert subs <= {e["route"] for e in a["proposed"]} or kinds.count("subscription") \
                >= ap.MAX_BACKUPS, (name, a["profile"], subs, a["proposed"])
        for i, pos in enumerate(a["positions"]):
            assert pos["billing"] == ("api" if kinds[i] == "pay_as_you_go" else "subscription")
            if pos["billing"] == "api":
                assert pos["note"] == pd.PAID_NOTE


# Reviewers begin outside every writer's primary family, every writer position leaves each
# reviewer an entry outside the writers' families, and Research begins outside the Evaluator's.
@pytest.mark.parametrize("name", WORLDS)
def test_review_stays_independent_of_every_writer_position(monkeypatch, name):
    rts = world(monkeypatch, WORLDS[name], name)
    out = generated(rts)
    rows = _rows(out)
    w_prim = {fam(rows[p]["proposed"][0]) for p in WRITERS if rows[p]["proposed"]}
    reviewers = [rows[p]["proposed"] for p in REVIEWERS if rows[p]["proposed"]]
    if len({o.family for p in REVIEWERS for o in options_for(p, rts)} - w_prim) == 0:
        # One family only: no reviewer is proposed, and that is said.
        assert not reviewers and any("No independent reviewer" in g for g in out["gaps"])
        return
    for rv in reviewers:
        assert fam(rv[0]) not in w_prim, (name, rv[0], w_prim)
    for p in WRITERS:
        for e in rows[p]["proposed"] or ():
            if p in pd.DUAL_READERS and fam(e) in out["families"]["reviewers"]:
                continue        # its Lead Reviewer's entry; refused under a Lead Builder at run time
            written = w_prim | {fam(e)}
            for rv in reviewers:
                assert any(fam(x) not in written for x in rv), (name, p, e, rv)
    ev = rows["evaluator"]["proposed"]
    for r_ in RESEARCH:
        got = rows[r_]["proposed"]
        if ev and got and any(o.family != fam(ev[0]) for o in options_for(r_, rts)):
            assert fam(got[0]) != fam(ev[0]), (name, r_, got[0], ev[0])


# Kimi Code is in the chain of every role it suits, run roles included, and the Kimi Platform API
# appears only after the subscriptions, never before Kimi Code.
@pytest.mark.parametrize("name", WORLDS)
def test_kimi_code_serves_every_role_it_suits_and_the_platform_never_stands_in(monkeypatch,
                                                                              name):
    rts = world(monkeypatch, WORLDS[name], name)
    out = generated(rts)
    in_runs = set()
    for a in out["agents"]:
        chain = a["proposed"] or []
        routes = [e["route"] for e in chain]
        kinds = [billing(e) for e in chain]
        if chain and "kimi-code" in usable_subscriptions(a["profile"], rts, out, chain[0]):
            # Usable for this role, whatever its way of running: in the chain
            # like any other usable subscription, unless subscriptions fill it.
            assert "kimi-code" in routes or kinds.count("subscription") >= ap.MAX_BACKUPS, (
                name, a["profile"], a["proposed"])
            if "kimi" in routes:
                assert "kimi-code" in routes[:routes.index("kimi")], (name, a["profile"], routes)
        if "kimi-code" in routes and ap.BY_ID[a["profile"]].mode == route_policy.UNATTENDED:
            in_runs.add(a["profile"])
        # The Kimi Platform only as any other paid last resort.
        if "kimi" in routes:
            assert routes.index("kimi") >= kinds.count("subscription"), (name, a["profile"], routes)
    if "kimi-code" in WORLDS[name]:
        # Run roles (unattended) are given Kimi Code too, where it ranks.
        assert in_runs, name


# A second position on the same subscription is marked shared with the earlier one, notes the
# shared usage limit, and comes only after every other usable subscription.
@pytest.mark.parametrize("name", WORLDS)
def test_two_models_on_one_subscription_are_not_counted_as_two(monkeypatch,
                                                               name):
    rts = world(monkeypatch, WORLDS[name], name)
    out = generated(rts)
    for a in out["agents"]:
        chain, pos = a["proposed"] or [], a["positions"]
        assert len(pos) == len(chain)
        for i, e in enumerate(chain):
            earlier = [j for j in range(i) if chain[j]["route"] == e["route"]]
            shared = billing(e) == "subscription" and bool(earlier)
            assert (pos[i]["shared_with"] is not None) is shared, (a["profile"], i, pos[i])
            if shared:
                assert pos[i]["shared_with"] == earlier[0]
                assert "usage limit" in pos[i]["note"]
            if shared and i >= 2:
                # Backups 2-5: every other subscription this role may use
                # came first (Backup 1 is chosen for quality, and checked so).
                usable = usable_subscriptions(a["profile"], rts, out, chain[0])
                assert usable <= {x["route"] for x in chain[:i]}, (name, a["profile"], i, usable)
        if len(chain) > 1 and chain[1]["route"] == chain[0]["route"]:
            assert "same subscription" in a["reason"], a["reason"]


# Connects Claude, ChatGPT and GLM and saves custom chains for the builder and research.
# Returns: The routes and the saved chains.
def _owner_world(monkeypatch):
    rts = world(monkeypatch, ("claude-code", "chatgpt", "glm-coding"))
    mine = {"builder": [{"route": "chatgpt", "model": "openai/gpt-6.1-sol"},
                        {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}],
            "research": [{"route": "chatgpt", "model": "openai/gpt-6-luna"}]}
    for pid, ch in mine.items():
        ap.save(pid, ch[0], ch[1:], rts=rts)
    return rts, mine


# Returns: Every saved profile's chain, keyed by profile id.
def _saved() -> dict:
    return {pid: c.chain() for pid in pd._profiles_raw() if (c := ap.get(pid)) is not None}


# Refreshing writes nothing; Apply keeps custom chains and an unticked profile, fills the rest
# around the custom ones; a later connection does not change the custom chains.
def test_refreshing_never_changes_a_custom_selection_and_unticked_changes_stay(monkeypatch):
    rts, mine = _owner_world(monkeypatch)
    path = ap.config_dir() / "agent-profiles.json"
    before = path.read_bytes()
    # Refreshing the recommendation (the page, the command line) writes nothing.
    pd.summary(rts)
    pd.plan(rts)
    pd.for_profiles(rts)
    assert path.read_bytes() == before
    # Apply, with one empty profile unticked: the owner's own and the unticked
    # one stay as they are; the rest is filled.
    p = pd.plan(rts, skip=["documentation"])
    assert {a["profile"]: a["action"] for a in p["proposal"]["agents"]}["documentation"] == "skip"
    pd.apply(rts, skip=["documentation"], expected=p["digest"])
    got = _saved()
    for pid, ch in mine.items():
        assert got[pid] == ch, pid
    assert "documentation" not in got
    assert got.get("reviewer-security"), "the empty ones are filled"
    # The others are fitted around the owner's: reviewers begin outside the
    # builder's family, the Evaluator outside Research's.
    assert fam(got["reviewer-security"][0]) != "openai"
    assert fam(got["evaluator"][0]) != "openai"
    # A later connection fills only what is still empty or still as filled.
    rts2 = world(monkeypatch, ("claude-code", "chatgpt", "glm-coding", "kimi-code", "kimi"))
    pd.fill_new_connections(rts2)
    pd.apply(rts2, expected=pd.plan(rts2)["digest"])
    got2 = _saved()
    for pid, ch in mine.items():
        assert got2[pid] == ch, pid


# ------------------------------------------------------------------ routing and dispatch scenarios

CHATGPT, CLAUDE, GLM, KCODE = "chatgpt", "claude-code", "glm-coding", "kimi-code"


# Returns: An AgentChain for each profile with a proposed chain.
def _chains(out) -> dict[str, chain_mod.AgentChain]:
    return {a["profile"]: chain_mod.AgentChain(
        a["profile"], a["profile"], chain_mod.role_of(a["profile"], a["profile"]),
        tuple(chain_mod.Entry(e["route"], e["model"]) for e in a["proposed"]))
        for a in out["agents"] if a["proposed"]}


# One routing scenario: which subscriptions are exhausted, which paid connections are on, the
# approved allowance, connections turned off at dispatch, search settings, the context the task
# needs and the families that wrote the candidate.
@dataclasses.dataclass
class Scene:
    exhausted: tuple = ()           # subscriptions whose usage limit was hit in this run
    paid_on: tuple = APIS           # paid connections enabled in Settings now
    approved: float = 0.0           # the run's approved API allowance
    off_at_dispatch: tuple = ()     # turned off after the entry was chosen (paused run)
    search: str = "on"              # web search in Settings: on | off
    agent_search: bool = True       # the agent's own permission
    search_required: tuple = ()
    need_tokens: int | None = None
    written: frozenset | None = None  # families that wrote the candidate (reviewers)


# Walks pid's chain as a run does: the run's checks (chain.evaluate), then the dispatch decision
# at the moment of sending.
# Returns: The serving position and the reasons earlier positions were skipped, or None with
#   each position's reason.
# Side effects: Sets and resets chain_mod.NEED_TOKENS and CANDIDATE_FAMILIES.
def serve(chains, pid: str, rts, sc: Scene) -> tuple[int | None, list[str]]:
    from harness.subscription import policy

    c = chains[pid]
    bill = policy.RunBilling(allowance_usd=sc.approved, chains=dict(chains))
    bill.search_required = set(sc.search_required)
    for r in sc.exhausted:
        chain_mod.block(bill, r, "", chain_mod.Cause(chain_mod.LIMIT, "exhausted", "limit"))
    tok = chain_mod.NEED_TOKENS.set(sc.need_tokens)
    tok2 = chain_mod.CANDIDATE_FAMILIES.set(sc.written)
    why = []
    try:
        for i, e in enumerate(c.entries):
            checks = chain_mod.evaluate(c, i, billing=bill, routes=rts, role=c.role)
            if chain_mod.failed(checks):
                why.append(f"{i}: {chain_mod.reason_of(checks)}")
                continue
            paid = dispatch_gate.billing_class(e.route) == dispatch_gate.API
            state = "off" if (paid and e.route not in sc.paid_on) or e.route in sc.off_at_dispatch \
                else "on"
            d = dispatch_gate.decide(e.route, auth=dispatch_gate.Authorization(
                position=i, approved_usd=sc.approved,
                where="planner" if ap.BY_ID[pid].mode == "interactive" else "run"), state=state)
            if not d.ok:
                why.append(f"{i}: {d.reason}")
                continue
            return i, why
        return None, why
    finally:
        chain_mod.NEED_TOKENS.reset(tok)
        chain_mod.CANDIDATE_FAMILIES.reset(tok2)


# Returns: The position that should serve under the scenario, from the routing rules alone
#   (independent of the production checks), or None.
def oracle(chain, pid: str, sc: Scene) -> int | None:
    for i, e in enumerate(chain.entries):
        paid = capabilities.billing_of(e.route) == "pay_as_you_go"
        if e.route in sc.exhausted or e.route in sc.off_at_dispatch:
            continue
        if paid and (e.route not in sc.paid_on or (i > 0 and sc.approved <= 0)):
            continue
        if sc.need_tokens and (capabilities.window(e.route, e.model) or 0) < sc.need_tokens:
            continue
        if sc.written and chain_mod.entry_family(e.route, e.model) in sc.written:
            continue
        return i
    return None


SCENES = {
    "1 all available": Scene(),
    "2 Claude unavailable": Scene(exhausted=(CLAUDE,)),
    "3 Codex unavailable": Scene(exhausted=(CHATGPT,)),
    "4 GLM unavailable": Scene(exhausted=(GLM,)),
    "5 Kimi Code unavailable": Scene(exhausted=(KCODE,)),
    "6 several exhausted": Scene(exhausted=(CLAUDE, CHATGPT)),
    "7 every subscription out, all paid off": Scene(exhausted=SUBS, paid_on=(), approved=5.0),
    "8 one paid on and approved": Scene(exhausted=SUBS, paid_on=("kimi",), approved=5.0),
    "8b one paid on, not approved": Scene(exhausted=SUBS, paid_on=("kimi",), approved=0.0),
    "9 paid off during a paused run": Scene(exhausted=SUBS, paid_on=APIS, approved=5.0,
                                            off_at_dispatch=APIS),
    "13 long context on a long window": Scene(need_tokens=700_000),
    # The 1M windows used up: a task that fits 272K goes on there; one that
    # does not skips it, before any request, to an approved 1M paid window.
    "14 long to shorter context": Scene(exhausted=(CLAUDE, GLM), need_tokens=250_000),
    "14b too long for the shorter one": Scene(exhausted=(CLAUDE, GLM), need_tokens=300_000,
                                              approved=5.0),
    "17 five-layer exhaustion": Scene(exhausted=SUBS, paid_on=(), approved=0.0),
}


# For each scenario, every role is served on the position the oracle names; a stopped role has a
# reason for each of its positions.
@pytest.mark.parametrize("scene", SCENES)
def test_the_generated_setup_is_served_where_the_rules_say(monkeypatch, scene):
    rts = world(monkeypatch, WORLDS["all"])
    chains = _chains(generated(rts))
    sc = SCENES[scene]
    for pid, c in chains.items():
        got, why = serve(chains, pid, rts, sc)
        assert got == oracle(c, pid, sc), (scene, pid, got, why)
        if got is None:
            # Stopped: every position was skipped before a request, each with why.
            assert len(why) == len(c.entries), (scene, pid, why)


# Scenarios 10 to 12: an agent without search permission is refused at dispatch, and a run
# disabled for itself is refused before it starts. The legacy global value has no effect.
@pytest.mark.usefixtures("web_search_on")
def test_search_off_or_prohibited_is_refused_at_dispatch_and_required_search_stops(
        monkeypatch):
    from harness.runtime import search_settings as ss

    rts = world(monkeypatch, WORLDS["all"])
    chains = _chains(generated(rts))
    ss.save({"paid_enabled": True})
    settings = ss.saved()
    for pid, c in chains.items():
        for i, e in enumerate(c.entries):
            auth = dispatch_gate.Authorization(position=i, approved_usd=5.0, search=True,
                                               paid_search=True)
            assert dispatch_gate.decide(e.route, purpose=dispatch_gate.SEARCH, auth=auth,
                                        state="on", search=settings).ok
            no_agent = dataclasses.replace(auth, search=False)
            d = dispatch_gate.decide(e.route, purpose=dispatch_gate.SEARCH, auth=no_agent,
                                     state="on", search=settings)
            assert not d.ok and d.code == dispatch_gate.SEARCH_PROHIBITED, (pid, e, d)
    # Required but disabled for this run: refused before it starts, saying so.
    from harness.research import search_policy

    params = {"search_required": True, "search_mode": "disable",
              "agents": {"research": {"profile": "research",
                                      "chain": [e.view() for e in chains["research"].entries]}}}
    why = search_policy.required_unavailable(params, rts=rts, settings=settings)
    assert why is not None and "for this run" in why.message, why


# Scenarios 15, 16 and 18: the Builder moves off Claude when it is used up, reviewers then skip
# every family that wrote the candidate; a composed hand-off carries the run's blocks, and a
# resume finds the limit on the connection and starts where the run left off.
def test_independence_after_a_builder_fallback_and_a_composed_handoff_and_resume(
        monkeypatch):
    rts = world(monkeypatch, WORLDS["all"])
    out = generated(rts)
    chains = _chains(out)
    sc = Scene(exhausted=(CLAUDE,))
    b, _ = serve(chains, "builder", rts, sc)
    built = chains["builder"].entries[b]
    assert built.route != CLAUDE
    written = frozenset({chain_mod.entry_family(built.route, built.model),
                         chain_mod.entry_family(*_first(chains["documentation"]))})
    for pid in REVIEWERS:
        sc2 = dataclasses.replace(sc, written=written, exhausted=(CLAUDE, CHATGPT), approved=5.0)
        got, why = serve(chains, pid, rts, sc2)
        assert got == oracle(chains[pid], pid, sc2), (pid, got, why)
        if got is not None:
            e = chains[pid].entries[got]
            assert chain_mod.entry_family(e.route, e.model) not in written, (pid, e)
        # Each served model's own output limit is the registry's for that
        # connection (no global output number).
        if got is not None:
            from harness.runtime import context_strategy

            e = chains[pid].entries[got]
            cap = capabilities.capability(e.route, e.model)
            assert context_strategy.effective(pid, e.route, e.model).max_output == cap.max_output
    # Hand-off: the next stage sees the blocks the first one found.
    from harness.subscription import policy

    bill = policy.RunBilling(chains=dict(chains))
    chain_mod.block(bill, CLAUDE, "", chain_mod.Cause(chain_mod.LIMIT, "exhausted", "limit"))
    first_ok = [i for i in range(len(chains["builder"].entries))
                if not chain_mod.failed(chain_mod.evaluate(chains["builder"], i, billing=bill,
                                                           routes=rts, role="builder"))]
    assert chains["builder"].entries[first_ok[0]].route != CLAUDE
    # Resume: a new run object; the limit is the connection's recorded state.
    rts_r = dict(rts)
    rts_r[CLAUDE] = dataclasses.replace(rts[CLAUDE], state="limited",
                                        limit={"limited": True, "problem": "rate"})
    fresh = policy.RunBilling(chains=dict(chains))
    again = [i for i in range(len(chains["builder"].entries))
             if not chain_mod.failed(chain_mod.evaluate(chains["builder"], i, billing=fresh,
                                                        routes=rts_r, role="builder"))]
    assert again and again[0] == first_ok[0], (again, first_ok)


# Returns: The route and model of the chain's first entry.
def _first(c: chain_mod.AgentChain) -> tuple[str, str]:
    return c.entries[0].route, c.entries[0].model
