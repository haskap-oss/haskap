# harness/workflow/agents.py
# Purpose: The agents of one run, each with its own model chain, in a tree.
# Used by: harness.agents.spec, harness.record.resume_needs, harness.subscription.continuation,
#   harness.ui.blueprint_graph, harness.ui.loop_graph, and 10 other modules.
#
# parameters.agents is what a run's team is made of:
#
#     {"<agent id>": {"profile": "<profile id>", "parent": null | "<agent id>",
#                     "chain": [{"route": "<adapter id>", "model": "<model ref>"}, ...1..6],
#                     "edited": false}}
#
#   * A top-level agent is a slot of the workflow's team (builder-a, research,
#     security-reviewer, ...). It is built from the person's saved agent
#     profile (harness.runtime.agent_profiles) and nothing else: no model comes
#     from a mode file, a catalogue default, a preference or a recommendation.
#     chain[0] is the primary, the rest the ordered backups, frozen into the
#     definition at Start. A run-specific edit changes the entry (edited true),
#     never the saved profile.
#   * A child template (parent set) sits under a lead (a profile with lead).
#     The lead may start children of that template through delegation, within
#     the run's delegation limits, each on its own chain and route, and nothing
#     not declared under it.
# Which children a lead may have (allowed_children()): the kinds its profile
# names, any helper that only reads, a helper of the lead's own kind, a lead
# whose kind the parent may have, and a custom agent whose capabilities fit the
# helper protocol (harness.catalog.protocols) with the lead's kind or fewer. One
# rule, the one the run applies when a lead asks
# (harness.delegation.agents.may_serve()): an agent has its lead's permissions or
# fewer. Under a reviewer, at any depth, nothing holds edit permission, and under
# a reader nothing but readers. A custom agent may fill a team slot, a lead slot
# included, when its capabilities fit the slot's protocol (protocols.eligible); in
# a lead slot the slot keeps its lead variant (variants) and the workflow's
# delegation requirement.
#
# derive() turns the agents into the fields other code reads: models[slot]
# (the primary's model; a reviewer slot's list is its chain's models in order)
# and variants (the lead profile a slot runs as). The chains are the run's only
# routing (harness.agents.chain).
#
# Nothing here calls a provider or spends: availability is
# harness.providers.availability over local records.

from __future__ import annotations

import copy
import re
from typing import Any

from harness import providers
from harness.runtime import agent_profiles as ap

MAX_CHAIN = ap.POSITIONS
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
AGENT_KEYS = frozenset({"profile", "parent", "chain", "edited"})
ENTRY_KEYS = frozenset({"route", "model"})
# What happens when a chain is used up (a run-level setting).
EXHAUSTED = ("pause", "save_and_resume")
EXHAUSTED_DEFAULT = "pause"


# Returns: Where an agent's model is changed: Agents and workflows (its View agent's Change;
#   the per-agent page that ``profile_id`` once named is gone).
def anchor(profile_id: str) -> str:
    del profile_id
    return "#agent-profiles"


# Returns: The engine role an agent plays (harness.agents.chain.role_of(): its
#   slot's for a team slot filled by a lead variant, else its profile's).
def role_of(aid: str, entry: dict) -> str:
    from harness.agents import chain as chain_mod

    return chain_mod.role_of(aid, str(entry.get("profile") or ""), entry.get("parent") or None)


# ------------------------------------------------------------------ small helpers

# Returns: True when the parameters carry agents (a definition without them is
#   refused: harness.record.run_build).
def uses_agents(params: Any) -> bool:
    return isinstance(params, dict) and params.get("agents") is not None


# Returns: "subscription", "api", or "" for an unknown route.
def route_kind(route_id: str) -> str:
    a = providers.adapter(route_id) if isinstance(route_id, str) else None
    return a.route if a is not None else ""


# Returns: The well-formed entries of an agent's chain as [{route, model}]
#   (anything else is dropped here and reported by check()).
def chain_of(entry: Any) -> list[dict]:
    raw = entry.get("chain") if isinstance(entry, dict) else None
    out = []
    for e in raw if isinstance(raw, list) else []:
        if isinstance(e, dict) and isinstance(e.get("route"), str) and isinstance(e.get("model"), str):
            out.append({"route": e["route"], "model": e["model"]})
    return out


# Returns: The builder id each builder slot of a definition compiled to
#   ("builder-<adapter>" of its starting model, "-2" for a second on the same
#   connection): {builder id: {slot, letter, model, count}}. A function of the
#   saved definition alone, so records naming a builder id can be joined to its
#   agent id.
def builder_ids_of(params: dict) -> dict[str, dict]:
    from harness.review.families import model_family
    from harness.workflow import definition as wf

    out: dict[str, dict] = {}
    count = int((params or {}).get("builders") or 0)
    for i, slot in enumerate(wf.BUILDER_SLOTS[:count]):
        chain = chain_of(((params or {}).get("agents") or {}).get(slot))
        model = chain[0]["model"] if chain else ((params or {}).get("models") or {}).get(slot)
        if not isinstance(model, str):
            continue
        adapter = providers.adapter_of(model)
        bid = f"builder-{adapter.id if adapter else model_family(model)}"
        while bid in out:
            bid += "-2"
        out[bid] = {"slot": slot, "letter": "AB"[i], "model": model, "count": count}
    return out


# Returns: The profile's display name, else its id.
def name_of_profile(profile_id: str) -> str:
    d = ap.BY_ID.get(profile_id)
    return d.name if d is not None else str(profile_id)


# Returns: Every route as if connected and permitted, for judging what a model
#   can do in a role whatever is connected today.
def static_routes() -> dict:
    from harness.providers import accounts

    return {a.id: accounts.Route(adapter=a, connected=True, permitted=True, state="ready")
            for a in providers.registry().values()}


# Returns: Why this chain entry cannot be used in the profile's role ({kind,
#   reason}), or None. With rts None only what holds whatever is connected is
#   judged (static_routes(): an unknown connection or model, a connection that
#   does not serve the model, catalogue facts, missing capabilities such as
#   image input, a Claude model billed to usage credits on the subscription).
def entry_problem(entry: dict, profile_id: str, rts=None) -> dict | None:
    from harness.providers import availability

    d = ap.BY_ID.get(profile_id)
    needs = d.needs if d is not None else ("tool_calls",)
    a = availability.of(entry, needs, profile=profile_id, rts=rts if rts is not None
                        else static_routes())
    return None if a["available"] else {"kind": a["kind"], "reason": a["reason"]}


# Returns: The profile ids a lead of this profile may have as children, its
#   own declared kinds first, then the enabled custom agents that may serve it
#   (custom_helpers); [] for a profile that does not lead. lead_kind is the
#   permissions of a custom agent leading a slot (kind_in_slot); a built-in
#   lead's are its own.
def allowed_children(profile_id: str, lead_kind: str = "") -> list[str]:
    d = ap.BY_ID.get(profile_id)
    if d is None or not (d.lead or (d.custom and lead_kind)):
        return []
    lk = lead_kind if d.custom else _kind_of_profile(d)
    out = list(d.children)
    for p in ap.PROFILES:
        if p.id not in out and not p.custom and _may_sit_under(p, lk):
            out.append(p.id)
    return out + [c for c in custom_helpers(lk) if c not in out]


# Returns: The ids of the enabled custom agents that may help a lead whose permissions
#   are lead_kind: eligible for the helper protocol, with that kind or fewer
#   (protocols.helper_kind, delegation.agents.may_serve).
def custom_helpers(lead_kind: str) -> list[str]:
    from harness.catalog import protocols
    from harness.delegation.agents import may_serve

    return [cid for cid in protocols.options("helper")
            if may_serve(protocols.helper_kind(protocols.capabilities_of(cid), lead_kind),
                         lead_kind)]


# Returns: What an agent of this built-in profile may do: "builder", "reviewer" or
#   "reader" (harness.delegation.agents.kind_of: its engine role's permissions; a
#   helper's are its lead's).
def _kind_of_profile(p) -> str:
    from harness.delegation.agents import kind_of

    return kind_of(p.id) or "reader"


# Returns: True when child (a built-in helper or lead profile) may be declared under a
#   lead whose permissions are lead_kind: a reader, or the lead's own kind.
def _may_sit_under(child, lead_kind: str) -> bool:
    if not (child.helper or child.lead):
        return False
    ck = _kind_of_profile(child)
    return ck == "reader" or ck == lead_kind


# Returns: The permissions a top-level agent has in team slot s of params (a
#   harness.delegation.PERMISSIONS kind): its slot protocol's, and for a custom agent no
#   more than its capabilities allow (protocols.helper_kind); "" when its slot's role
#   gives none.
def kind_in_slot(params: dict, s, profile_id: str) -> str:
    from harness.catalog import protocols
    from harness.delegation import PERMISSIONS

    kind = PERMISSIONS.get(s.role) or ""
    d = ap.BY_ID.get(profile_id)
    if not kind or d is None or not d.custom:
        return kind
    mine = protocols.helper_kind(protocols.capabilities_of(profile_id), kind)
    return mine if mine == "reader" else kind


# Returns: The ids of the top-level agents of params that lead helpers: those whose profile
#   leads (a lead variant) and those in a slot the workflow has lead (its lead variant in
#   variants) filled by a custom agent.
def lead_slots(params: dict) -> list[str]:
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    leads = _team_leads(params)
    out = []
    try:
        from harness.workflow import v4

        slots = {s.id: s for s in v4.slots_of(params)}
    except Exception:  # noqa: BLE001 - a malformed team is said by check
        slots = {}
    for aid, a in agents.items():
        if not isinstance(a, dict) or a.get("parent") is not None:
            continue
        d = ap.BY_ID.get(str(a.get("profile") or ""))
        if d is None:
            continue
        if d.lead or (d.custom and aid in slots and slots[aid].profile in leads):
            out.append(aid)
    return out


# Returns: Why child_profile cannot be declared under a lead of parent_profile
#   (one sentence), or "" when it can. lead_kind as allowed_children.
def child_refusal(parent_profile: str, child_profile: str, lead_kind: str = "") -> str:
    from harness.catalog import protocols

    pd, cd = ap.BY_ID.get(parent_profile), ap.BY_ID.get(child_profile)
    if pd is None or cd is None or not (pd.lead or (pd.custom and lead_kind)):
        return ("only an agent in a slot that leads (a Lead Builder, Lead Researcher or Lead "
                "Reviewer, or your agent in its place) can lead helpers")
    if child_profile in allowed_children(parent_profile, lead_kind):
        return ""
    lk = lead_kind if pd.custom else _kind_of_profile(pd)
    if cd.custom:
        bad = [x for x in protocols.eligible(child_profile, "helper") if x["blocks"] == "save"]
        if bad:
            return bad[0]["message"]
        if not cd.enabled:
            return f"{cd.name} is turned off"
        ck = protocols.helper_kind(protocols.capabilities_of(child_profile), lk)
    else:
        ck = _kind_of_profile(cd)
    # The sentences do not name the child: the page groups the helpers it cannot offer by them.
    if ck == "builder" and lk == "reviewer":
        return ("it changes files, and a review must not change the candidate it judges: nothing "
                "under a Lead Reviewer, at any depth, can edit")
    if ck == "builder":
        return (f"it changes files, and {pd.name} only reads: a helper has its lead's permissions "
                "or fewer, never more")
    return (f"it works with a reviewer's permissions, which {pd.name} does not have: a helper has "
            "its lead's permissions or fewer, never more")


# Returns: The lead profiles a team slot filled by slot_profile can run as: its
#   catalogue variants that are lead agent profiles ([] when the catalogue
#   cannot load).
def lead_options(slot_profile: str) -> list[str]:
    from harness import catalog as cat_mod

    try:
        cat = cat_mod.catalog()
    except cat_mod.CatalogError:
        return []
    return [v.id for v in cat.variants.values()
            if slot_profile in v.variant_of and v.id in ap.BY_ID and ap.BY_ID[v.id].lead]


# Returns: Base profile id -> the lead variant the parameters' workflow has its
#   slot run as (a delegated blueprint's lead), {} when the team cannot be read.
def _team_leads(params: dict) -> dict[str, str]:
    from harness.workflow import stack as stack_mod

    try:
        return dict(stack_mod.workflow_team(params).variants)
    except Exception:  # noqa: BLE001 - the stack's problem is said elsewhere
        return {}


# Returns: The agent profile a team slot runs as: the lead variant chosen for
#   it, else its catalogue profile.
def slot_agent_profile(slot, variants: dict | None) -> str:
    v = (variants or {}).get(slot.profile)
    return v if isinstance(v, str) and v in ap.BY_ID else slot.profile


# Returns: The id of a new child template under parent: "<parent>--<profile>",
#   then "--2", "--3" on a clash.
def child_id(parent: str, profile_id: str, taken=()) -> str:
    base = f"{parent}--{profile_id}"
    cid, n = base, 2
    while cid in taken:
        cid, n = f"{base}--{n}", n + 1
    return cid


# Returns: The ids of the agents declared directly under parent.
def children_of(agents: dict, parent: str) -> list[str]:
    return [k for k, v in agents.items() if isinstance(v, dict) and v.get("parent") == parent]


# Returns: Levels below the top (0 for a team slot); a cycle counts as
#   len(agents), so a malformed tree cannot loop.
def depth_of(agents: dict, aid: str) -> int:
    d, cur, seen = 0, aid, set()
    while isinstance(agents.get(cur), dict) and agents[cur].get("parent") is not None:
        if cur in seen:
            return len(agents)
        seen.add(cur)
        cur = agents[cur]["parent"]
        d += 1
        if not isinstance(cur, str):
            break
    return d


# Returns: [{id, children: [...]}]: team slots first, in order, each with its
#   children; entries not reachable from a top-level agent are left out
#   (check() names them).
def tree(agents: dict) -> list[dict]:
    seen: set[str] = set()

    # Returns: The subtree of aid (each agent visited once).
    def node(aid: str) -> dict:
        seen.add(aid)
        return {"id": aid, "children": [node(c) for c in children_of(agents, aid)
                                        if c not in seen]}

    return [node(k) for k, v in agents.items()
            if isinstance(v, dict) and v.get("parent") is None and k not in seen]


# ------------------------------------------------------------------ building

# Returns: A configured model and its fallbacks as a chain (once each, at most
#   MAX_CHAIN), each on its model's own connection.
def spec_chain(spec) -> list[dict]:
    out: list[dict] = []
    for m in (spec.model, *getattr(spec, "fallbacks", ())):
        a = providers.adapter_of(m)
        e = {"route": a.id if a is not None else providers.split(m)[0], "model": m}
        if e not in out:
            out.append(e)
    return out[:MAX_CHAIN]


# Returns: Each agent profile's chain as the configuration names it (its
#   role's model and fallbacks; a reviewer's pool in order; a role with no
#   configured model on the builders' models that can do its work), for a
#   command-line run whose person saved no profile for that role.
def config_chains(config) -> dict[str, ap.Config]:
    from harness.models import Role

    out: dict[str, ap.Config] = {}
    pools = {"security_reviewer": config.security_reviewers,
             "architecture_reviewer": config.architecture_reviewers}
    for d in ap.PROFILES:
        if d.helper or d.variant_of:
            continue
        if d.role == "builder":
            specs = [config.builders[0].llm] if config.builders else []
        elif d.role in pools:
            specs = list(pools[d.role])
        else:
            try:
                spec = config.roles.get(Role(d.role))
            except ValueError:
                spec = None
            specs = [spec] if spec is not None else []
        if not specs:
            # A role the configuration names no model for (a specialist) runs on
            # the builders' models that can do its work.
            specs = [b.llm for b in config.builders]
        chain: list[dict] = []
        for s in specs:
            chain += [e for e in spec_chain(s) if e not in chain and _can(e["model"], d.needs)]
        if chain:
            out[d.id] = ap.Config(d.id, chain[0], chain[1:MAX_CHAIN])
    return out


# Returns: True when the model's recorded capabilities cover needs ("text" is
#   always covered).
def _can(model: str, needs) -> bool:
    from harness.catalog.enforcement import model_info

    caps = set(model_info(model).get("caps") or ()) if model else set()
    return all(n == "text" or n in caps for n in needs)


# Returns: A copy of the saved chain of a profile, or [] when none is saved.
def saved_chain(profile_id: str) -> list[dict]:
    cfg = ap.get(profile_id)
    return [dict(e) for e in cfg.chain()] if cfg is not None else []


# Builds a team's agents from the person's saved profiles only: one per slot of
# the workflow's team (a slot whose profile has no saved selection gets an
# empty chain, reported as missing and never filled), and under each lead one
# child per wanted helper kind whose profile is saved (and, where the run
# allows depth 2, a nested lead's own usual helpers). A slot run as a variant
# uses the lead profile's own saved selection.
# Inputs: saved defaults to the saved profiles; children (base or effective lead
#   profile id -> helper kinds, as proposed) narrows the kinds built under that
#   member's lead to those it may have; the lead's own usual helpers are the default.
# Returns: {agent id: {profile, parent, chain, edited}}.
def build(params: dict, saved: dict | None = None, children: dict | None = None) -> dict:
    from harness.workflow import resolve

    saved = saved if saved is not None else ap.saved()
    variants = params.get("variants") if isinstance(params.get("variants"), dict) else {}
    from harness.workflow import stack as stack_mod

    slots = resolve.team_slots(stack_mod.workflow_team(params),
                               int(params.get("builders") or 1))
    out: dict[str, dict] = {}
    for s in slots:
        pid = slot_agent_profile(s, variants)
        cfg = saved.get(pid)
        out[s.id] = {"profile": pid, "parent": None,
                     "chain": [dict(e) for e in cfg.chain()] if cfg else [], "edited": False}
    for s in slots:
        pid = out[s.id]["profile"]
        d = ap.BY_ID.get(pid)
        if d is None or not d.lead:
            continue
        requested = (children or {}).get(pid)
        if requested is None:
            requested = (children or {}).get(s.profile)
        wanted = [k for k in requested or () if k in allowed_children(pid)] or list(d.children)
        for kid in wanted:
            cfg = saved.get(kid)
            if cfg is None:
                continue
            cid = child_id(s.id, kid, out)
            out[cid] = {"profile": kid, "parent": s.id,
                        "chain": [dict(e) for e in cfg.chain()], "edited": False}
            # A lead proposed under this lead must delegate in turn
            # (blueprints.problems): it gets its own usual helpers whose
            # profiles are saved, where the run allows a second level, so the
            # team proposed can start as proposed.
            kd = ap.BY_ID.get(kid)
            if kd is None or not kd.lead or _depth_allowed(params) < 2:
                continue
            for grand in kd.children:
                gd, gcfg = ap.BY_ID.get(grand), saved.get(grand)
                if gcfg is None or gd is None or gd.lead:
                    continue
                out[child_id(cid, grand, out)] = {"profile": grand, "parent": cid,
                                                  "chain": [dict(e) for e in gcfg.chain()],
                                                  "edited": False}
    return out


# Returns: The run's delegation max_depth, or 0 when not set as an int.
def _depth_allowed(params: dict) -> int:
    d = params.get("delegation") if isinstance(params.get("delegation"), dict) else {}
    v = d.get("max_depth")
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


# Returns: The helper kinds a top-level lead would have if their profile were
#   saved: [{agent (the id it would get), parent, profile}]. Not an error: the
#   lead works alone until one is configured.
def unsaved_children(params: dict, agents: dict, saved: dict | None = None) -> list[dict]:
    saved = saved if saved is not None else ap.saved()
    led = set(lead_slots({**params, "agents": agents}))
    leads = _team_leads(params)
    out = []
    for aid, a in agents.items():
        if not isinstance(a, dict) or a.get("parent") is not None or aid not in led:
            continue
        d = ap.BY_ID.get(a.get("profile"))
        if d is None:
            continue
        if d.custom:
            # A custom agent leading a slot: the usual helpers of the slot's lead variant.
            d = ap.BY_ID.get(leads.get(_slot_profile(params, aid), "")) or d
        have = {agents[c].get("profile") for c in children_of(agents, aid)}
        for kid in d.children:
            if kid not in have and kid not in saved:
                out.append({"agent": child_id(aid, kid, agents), "parent": aid, "profile": kid})
    return out


# Returns: The catalogue profile of the team slot aid in params; "" when it is not one.
def _slot_profile(params: dict, aid: str) -> str:
    try:
        from harness.workflow import v4

        return next((s.profile for s in v4.slots_of(params) if s.id == aid), "")
    except Exception:  # noqa: BLE001 - a malformed team is said by check
        return ""


# ------------------------------------------------------------------ deriving

# Returns: Base catalogue profile -> the profile its slot runs as (a lead variant or a
#   custom agent), sorted. A custom agent in a slot the workflow has lead leaves the lead
#   variant there: the slot keeps its lead protocol and delegation requirement, and the
#   agent's capabilities narrow its tools (harness.agents.roles.capability_mask).
def variants_from(params: dict, slots) -> dict[str, str]:
    agents = params.get("agents") or {}
    leads = _team_leads(params)
    out: dict[str, str] = {}
    for s in slots:
        a = agents.get(s.id)
        pid = a.get("profile") if isinstance(a, dict) else None
        if isinstance(pid, str) and pid != s.profile and pid in ap.BY_ID:
            if ap.BY_ID[pid].custom and s.profile in leads:
                pid = leads[s.profile]
            out.setdefault(s.profile, pid)
    return dict(sorted(out.items()))


# Returns: models as other code reads it: a slot's primary model, a reviewer
#   slot's chain models in order (once each); a slot without a chain is left
#   out.
def models_from(params: dict, slots) -> dict[str, Any]:
    agents = params.get("agents") or {}
    out: dict[str, Any] = {}
    for s in slots:
        chain = chain_of(agents.get(s.id))
        if not chain:
            continue
        out[s.id] = (list(dict.fromkeys(e["model"] for e in chain)) if s.pool
                     else chain[0]["model"])
    return out


# Returns: A deep copy of params with the fields derived from agents set
#   (models, variants, and the on_chain_exhausted and allowance_approved
#   defaults); parameters without agents come back as a copy unchanged, and so
#   does a team whose slots cannot be read (check() reports it).
def derive(params: dict) -> dict:
    from harness.workflow import v4

    if not uses_agents(params) or not isinstance(params.get("agents"), dict):
        return copy.deepcopy(params)
    out = copy.deepcopy(params)
    out.setdefault("on_chain_exhausted", EXHAUSTED_DEFAULT)
    out.setdefault("allowance_approved", False)
    try:
        slots = v4.slots_of(out)
    except Exception:  # noqa: BLE001 - a malformed team is said by check
        return out
    out["variants"] = variants_from(out, slots)
    out["models"] = models_from(out, slots)
    return out


# Returns: A deep copy whose helpers inherit agent_parameters through their parent links,
#   nearest first; values declared for a helper itself win. Membership is unchanged: validation
#   still refuses an override that names an agent outside the roster.
def inherit_agent_parameters(params: dict) -> dict:
    out = copy.deepcopy(params)
    agents = out.get("agents") if isinstance(out.get("agents"), dict) else {}
    raw = out.get("agent_parameters")
    if not isinstance(raw, dict):
        return out
    overrides = dict(raw)
    for aid in sorted(agents, key=lambda x: depth_of(agents, x)):
        a = agents.get(aid)
        parent = a.get("parent") if isinstance(a, dict) else None
        if not isinstance(parent, str) or parent not in agents:
            continue
        inherited = overrides.get(parent)
        own = overrides.get(aid)
        values = {**(inherited if isinstance(inherited, dict) else {}),
                  **(own if isinstance(own, dict) else {})}
        if values:
            overrides[aid] = values
    out["agent_parameters"] = overrides
    return out


# ------------------------------------------------------------------ checking

# Checks parameters.agents without today's accounts: the shape of each entry;
# every team slot present once, at the top, and filled by its profile, a lead
# variant of it or an enabled custom agent whose capabilities fit the slot's protocol
# (protocols.eligible; the lead protocol where the workflow has that slot lead), both
# builders the same kind; the hierarchy (a lead that may lead, an allowed child, no cycle, within the depth and per-lead limits, and
# delegation on when there are helpers); each chain (a model for every role,
# at most MAX_CHAIN entries, no duplicates, a supported model the role can use,
# a known price for per-token models); one model of one role not on both a
# subscription and an API across top-level agents; reviewer and evaluator
# independence (_reviewer_family_problems()); and delegation on for a lead
# variant.
# Returns: Problem(path, message) items, one short actionable sentence each,
#   with code "not_configured" and an anchor for a role without a model.
def check(params: dict) -> list:
    from harness import catalog as cat_mod
    from harness.catalog.enforcement import model_info
    from harness.record.prices import price_of
    from harness.workflow import v4
    from harness.workflow.definition import Problem

    agents = params.get("agents")
    if not isinstance(agents, dict):
        return [Problem("parameters.agents", "must be an object of agents")]
    try:
        slots = v4.slots_of(params)
    except Exception as exc:  # noqa: BLE001 - the stack's problem is said elsewhere
        return [Problem("parameters.stack", str(exc))]
    by_slot = {s.id: s for s in slots}
    cat = cat_mod.catalog()
    out: list[Problem] = []
    path = "parameters.agents"

    # Shape of every entry first; the rest reasons only about well-formed ones.
    shaped: dict[str, dict] = {}
    for aid, a in agents.items():
        p = f"{path}.{aid}"
        if not isinstance(aid, str) or not ID_RE.match(aid):
            out.append(Problem(p, "an agent id is lowercase letters, digits, dots, hyphens"))
            continue
        if not isinstance(a, dict) or not set(a) <= AGENT_KEYS or "profile" not in a:
            out.append(Problem(p, "must be an object with profile, parent, chain and edited"))
            continue
        if a["profile"] not in ap.BY_ID:
            from harness.catalog.custom import removed_sentence

            out.append(Problem(f"{p}.profile", removed_sentence(a["profile"])
                               or f"there is no agent profile {a['profile']!r}"))
            continue
        if a.get("parent") is not None and not isinstance(a.get("parent"), str):
            out.append(Problem(f"{p}.parent", "must be an agent id or null"))
            continue
        if not isinstance(a.get("chain", []), list) or not isinstance(a.get("edited", False), bool):
            out.append(Problem(f"{p}.chain", "must be a list of {route, model}"))
            continue
        shaped[aid] = a

    # Team slots: each exactly once, at the top.
    for sid, s in by_slot.items():
        if sid not in agents:
            out.append(Problem(f"{path}.{sid}", f"{s.label} is part of this team and cannot be "
                                                "removed"))
        elif sid in shaped and shaped[sid].get("parent") is not None:
            out.append(Problem(f"{path}.{sid}.parent", f"{s.label} is part of the team and "
                                                       "cannot be moved under another agent"))
    for aid, a in shaped.items():
        if a.get("parent") is None and aid not in by_slot:
            out.append(Problem(f"{path}.{aid}", "is not a place in this team; a helper needs a "
                                                "lead to sit under"))

    # Which profile fills a slot: its own, a lead variant of it, or a custom
    # agent whose capabilities fit the slot's protocol (its lead protocol where the
    # workflow has that slot lead: the slot keeps its lead variant and delegation
    # requirement). Never by a name.
    from harness.catalog import protocols

    leads = _team_leads(params)
    slot_profiles: dict[str, str] = {}
    slot_kind: dict[str, str] = {}
    for sid, s in by_slot.items():
        a = shaped.get(sid)
        if a is None:
            continue
        pdef = ap.BY_ID[a["profile"]]
        # An agent step's slot names its protocol and is filled by the step's agent.
        step = getattr(s, "protocol", "")
        if pdef.custom or step:
            bad = [x["message"] for x in protocols.eligible(
                a["profile"], step or protocols.for_slot(s.profile, s.profile in leads),
                s.needs - {"tool_calls"} if step else ())
                if x["blocks"] == "save"]
            if not bad and not pdef.enabled:
                bad = [f"{pdef.name} is turned off. Turn it on in Agents, or choose another agent"]
            if bad:
                out.append(Problem(f"{path}.{sid}.profile", f"{s.label}: {bad[0]}"))
                continue
        else:
            ok = [s.profile, *lead_options(s.profile)]
            if a["profile"] not in ok:
                names = " or ".join(name_of_profile(x) for x in ok)
                out.append(Problem(f"{path}.{sid}.profile",
                                   f"{s.label} can be {names}, not "
                                   f"{name_of_profile(a['profile'])}"))
                continue
        if not step and slot_profiles.setdefault(s.profile, a["profile"]) != a["profile"]:
            out.append(Problem(f"{path}.{sid}.profile",
                               f"every {name_of_profile(s.profile).lower()} in a run is the same "
                               "kind; switch both builders together"))
        elif pdef.custom and s.profile in leads:
            slot_kind[sid] = kind_in_slot(params, s, a["profile"])

    # The hierarchy.
    d = params.get("delegation") if isinstance(params.get("delegation"), dict) else {}
    max_depth = d.get("max_depth") if v4._is_int(d.get("max_depth")) else 0
    max_children = d.get("max_children") if v4._is_int(d.get("max_children")) else 0
    children = {k: a for k, a in shaped.items() if a.get("parent") is not None}
    per_parent: dict[str, int] = {}
    for aid, a in children.items():
        p = f"{path}.{aid}.parent"
        parent = shaped.get(a["parent"])
        if aid in by_slot:
            out.append(Problem(f"{path}.{aid}", f"{aid} is a team slot's id; a helper needs "
                                                "another id"))
        if a["parent"] == aid:
            out.append(Problem(p, "an agent cannot be its own lead"))
            continue
        if parent is None:
            out.append(Problem(p, f"the lead {a['parent']!r} is not in this team"))
            continue
        pdef, cdef = ap.BY_ID[parent["profile"]], ap.BY_ID[a["profile"]]
        lk = slot_kind.get(a["parent"], "")
        if not (pdef.lead or lk):
            out.append(Problem(p, f"{pdef.name} cannot lead helpers here; only an agent in a "
                                  "slot that leads (a Lead Builder, Lead Researcher or Lead "
                                  "Reviewer, or your agent in its place) can"))
            continue
        if a["profile"] not in allowed_children(parent["profile"], lk):
            out.append(Problem(f"{path}.{aid}.profile",
                               f"{cdef.name} cannot sit under {pdef.name}: "
                               + child_refusal(parent["profile"], a["profile"], lk)))
            continue
        # Cycle: walking up must reach a top-level agent.
        cur, seen = a["parent"], {aid}
        while cur in shaped and shaped[cur].get("parent") is not None and cur not in seen:
            seen.add(cur)
            cur = shaped[cur]["parent"]
        if cur in seen or cur not in shaped:
            out.append(Problem(p, "this would make a lead its own helper; move it under a "
                                  "team member"))
            continue
        per_parent[a["parent"]] = per_parent.get(a["parent"], 0) + 1
        if depth_of(shaped, aid) > max_depth:
            out.append(Problem(p, f"helpers go {max_depth} level(s) deep in this run; raise the "
                                  "depth limit or move this agent up"))
    for parent, n in sorted(per_parent.items()):
        if n > max_children:
            out.append(Problem(f"{path}.{parent}", f"{name_of_profile(shaped[parent]['profile'])} "
                                                   f"has {n} kinds of helper; this run allows "
                                                   f"{max_children}"))
    if children and d.get("enabled") is not True:
        out.append(Problem("parameters.delegation.enabled",
                           "helpers are configured and delegation is off; turn delegation on or "
                           "remove them"))

    # Chains.
    first_kind: dict[tuple[str, str], tuple[str, str]] = {}
    reported: set[tuple[str, str]] = set()
    for aid, a in shaped.items():
        p = f"{path}.{aid}.chain"
        pdef = ap.BY_ID[a["profile"]]
        label = by_slot[aid].label if aid in by_slot else pdef.name
        raw = a.get("chain", [])
        if not raw:
            out.append(Problem(p, f"{label} has no model. Choose one in Agents and workflows."
                               + (" It runs only when the work needs it, but a run needs "
                                  "a model ready for it." if aid in by_slot and conditional(
                                      params, by_slot[aid]) else ""),
                               code="not_configured", anchor=anchor(a["profile"])))
            continue
        if len(raw) > MAX_CHAIN:
            out.append(Problem(p, f"{label} can have a primary and up to {ap.MAX_BACKUPS} "
                                  "backups"))
            continue
        seen_e: set[tuple[str, str]] = set()
        lacking: list[dict] = []
        for i, e in enumerate(raw):
            slot = "Primary" if i == 0 else f"Backup {i}"
            if not (isinstance(e, dict) and set(e) == ENTRY_KEYS
                    and isinstance(e["route"], str) and isinstance(e["model"], str)):
                out.append(Problem(p, f"{label}: {slot.lower()} must be a model and a connection"))
                continue
            key = (e["route"], e["model"])
            if key in seen_e:
                out.append(Problem(p, f"{label}: {slot} is already in this chain."))
                continue
            seen_e.add(key)
            from harness.config import unsupported_model

            if unsupported_model(e["model"]):
                out.append(Problem(p, f"{label}: {slot}: {unsupported_model(e['model'])}"))
                continue
            bad = entry_problem(e, a["profile"])
            if bad is not None and bad["kind"] == "capability":
                # A model that cannot do this agent's work is skipped when it runs
                # (availability.of at each position, as the Agents page says); the chain
                # is refused below only when no model of it can.
                lacking.append(e)
                continue
            if bad is not None:
                out.append(Problem(p, f"{label}: {slot}: {bad['reason']}"))
                continue
            adapter = providers.adapter_of(e["model"])
            per_token = adapter is not None and (adapter.route == providers.API
                                                 or adapter.serves != adapter.id)
            if per_token and price_of(e["model"]) is None and model_info(e["model"]):
                out.append(Problem(p, f"{label}: {slot}: no price is known for {e['model']}; "
                                      "it cannot run under a spending threshold."))
        if lacking and len(lacking) == len([e for e in raw if isinstance(e, dict)]):
            from harness.catalog.enforcement import model_info

            needs = ap.BY_ID[a["profile"]].needs
            missed = [n for n in needs if any(
                n not in (model_info(e["model"]).get("caps") or ()) for e in lacking)]
            note = resolve_note(lacking[0]["model"]) if "vision" in missed else ""
            out.append(Problem(p, no_model_sentence(label, missed) + (f" {note}" if note else ""),
                               code="unavailable", anchor=anchor(a["profile"])))
        # The same model of one role on a subscription for one agent and an API
        # for another: which route a role's model uses is decided per (role,
        # model), so both cannot hold. An agent's own plan primary with an API
        # backup of the same model is not a conflict: it is one agent's chain.
        own: dict[str, str] = {}
        # A nested agent (any agent with a parent) is a helper (``chain.role_of``):
        # each of its calls is billed on the chain entry it runs on, never by its
        # role and model, so it is no part of this rule. A nested Lead Reviewer on a
        # subscription beside the Security reviewer on an API for the same model,
        # or two helpers on different kinds of it, is no conflict.
        for e in ([] if a.get("parent") else chain_of(a)):
            own.setdefault(e["model"], route_kind(e["route"]))
        # The role of a team slot is the slot's (a Lead Reviewer in the Design
        # reviewer slot is the architecture reviewer), not its profile's.
        role = role_of(aid, a)
        for model, kind in own.items():
            prior = first_kind.setdefault((role, model), (kind, aid))
            if prior[1] != aid and prior[0] != kind and (role, model) not in reported:
                reported.add((role, model))
                other = (by_slot[prior[1]].label if prior[1] in by_slot
                         else name_of_profile(shaped[prior[1]]["profile"]))
                out.append(Problem(p, f"{label} and {other} use {model.split('/', 1)[-1]} on a "
                                      "subscription and on an API; use the same kind for it in "
                                      "one run."))
    # Reviewers outside the family of the candidate they review (the builder and
    # every helper under it that is a primary).
    out += _reviewer_family_problems(params, slots, shaped, by_slot)
    # Roles that work from images, on models recorded as reading them: said above
    # entry by entry. Whether a lead may be used needs delegation on, for a custom
    # agent in a slot the workflow has lead too.
    for sid, a in shaped.items():
        if sid not in by_slot or a["profile"] == by_slot[sid].profile:
            continue
        variant = a["profile"] in cat.variants
        if not (variant or (ap.BY_ID[a["profile"]].custom and by_slot[sid].profile in leads)):
            continue
        why = v4.delegation_problem(params)
        if why:
            keep = (f"keep the {name_of_profile(by_slot[sid].profile).lower()}" if variant
                    else f"choose a workflow where the {by_slot[sid].label} works alone")
            out.append(Problem(f"{path}.{sid}.profile",
                               f"{name_of_profile(a['profile'])} works through helpers and "
                               f"{why}; turn delegation on or {keep}"))
    return out


# Returns: True when the team has this slot's profile as a conditional member
#   (the dependency check, the escalation summary); False when the team cannot
#   be compiled.
def conditional(params: dict, slot) -> bool:
    try:
        from harness.workflow import stack as stack_mod

        t = stack_mod.workflow_team(params)
    except Exception:  # noqa: BLE001
        return False
    return any(m.profile == slot.profile and m.part == "conditional" for m in t.members)


# Returns: The one sentence for an agent none of whose models can do its work: none reads
#   images (lacking holds vision), calls tools (tool_calls), or both. Said the same before
#   Start, on the Agents page and for a workflow step.
def no_model_sentence(name: str, lacking) -> str:
    words = [w for n, w in (("vision", "reads images"), ("tool_calls", "calls tools"))
             if n in lacking] or ["can do its work"]
    return f"None of {name}'s models {' and '.join(words)}, so it cannot run. Add one in Agents."


# Returns: A model's name for a sentence: its catalogue display name, else the reference
#   without its connection.
def model_name(model: str) -> str:
    from harness.catalog.enforcement import model_info

    return str(model_info(model).get("name") or model.split("/", 1)[-1])


# Returns: resolve.no_vision_note() for model as a sentence.
def resolve_note(model: str) -> str:
    from harness.workflow import resolve

    note = resolve.no_vision_note(model)
    return note[:1].upper() + note[1:] + "."


# Returns: A web_search_off note on the first research agent when an agent
#   that declares web search has no search route for this run
#   (research_run.search_off_note()), else [].
def _search_notes(params: dict, rts) -> list[dict]:
    from harness.research import run as research_run

    msg = research_run.search_off_note(params, rts)
    if not msg:
        return []
    return [{"agent": research_run.research_agents(params, held=False)[0], "kind": "web_search_off",
             "message": msg}]


# Returns: aid and every agent below it.
def _tree_of(agents: dict, aid: str) -> list[str]:
    out, stack = [], [aid]
    while stack:
        cur = stack.pop()
        if cur not in out:
            out.append(cur)
            stack += children_of(agents, cur)
    return out


# Returns: The index of the entry an agent begins on now: its first available
#   one, else its primary (which will say why it cannot start).
def _begins_on(rows: list[dict]) -> int:
    return next((i for i, r in enumerate(rows) if r["available"]), 0)


# Returns: The model families that take part in a candidate under aid: its own
#   and every helper's primary, or with st (the chains' states now) the entry
#   each would begin on now.
def _contributing(agents: dict, aid: str, st: dict | None = None) -> set[str]:
    from harness.review.families import model_family

    out: set[str] = set()
    stack = [aid]
    while stack:
        cur = stack.pop()
        c = chain_of(agents.get(cur))
        if c:
            rows = (st or {}).get(cur) or []
            out.add(model_family(c[_begins_on(rows)]["model"] if len(rows) == len(c) else
                                 c[0]["model"]))
        stack += children_of(agents, cur)
    return out


# Returns: A model family as the pages name it (availability._FAMILY_WORDS).
def family_word(fam: str) -> str:
    from harness.providers.availability import _FAMILY_WORDS

    return _FAMILY_WORDS.get(fam, fam)


# Returns: {family: [agent label, ...]}: who in the tree under aid brings each
#   model family to its candidate, the lead first, each on the entry it would
#   begin on now.
def authors_of(params: dict, agents: dict, aid: str, st: dict | None = None) -> dict[str, list[str]]:
    from harness.review.families import model_family

    out: dict[str, list[str]] = {}
    for cur in _tree_of(agents, aid):
        c = chain_of(agents.get(cur))
        if not c:
            continue
        rows = (st or {}).get(cur) or []
        fam = model_family(c[_begins_on(rows)]["model"] if len(rows) == len(c) else c[0]["model"])
        out.setdefault(fam, []).append(label_of(params, cur))
    return out


# Returns: The agents behind fams (all when None), each with its family, as
#   one phrase.
def authors_text(authors: dict[str, list[str]], fams=None) -> str:
    parts = [f"{n} ({family_word(f)})" for f, names in sorted(authors.items())
             if fams is None or f in fams for n in names]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


# Returns: For each agent in a builder's tree, and in a contributor's tree
#   (contributor_ids: the Documentation role's, whose work joins each builder's
#   candidate), and each available backup that could take over, a note naming the
#   reviewer slots that would have no independent model if it did. Advice only:
#   the team can start; the run refuses such a move when it comes
#   (harness.agents.chain).
def _backup_independence_notes(params: dict, agents: dict, st: dict, builder_ids: list[str],
                               reviewer_fams: dict[str, set[str]],
                               blocked_builders: set[str],
                               contributor_ids: list[str] = ()) -> list[dict]:
    from harness.review.families import model_family
    from harness.workflow import resolve

    # Returns: The families of the entries the agents of members begin on now.
    def begin_fams(members) -> dict[str, str]:
        out = {}
        for m in members:
            rows = st.get(m) or []
            if rows:
                out[m] = model_family(rows[_begins_on(rows)]["model"])
        return out

    builders = [b for b in builder_ids if b not in blocked_builders and b in agents]
    # Each tree whose backups are judged, with the families every candidate it
    # writes into already holds: none of its own for a builder's tree, each
    # builder's tree for a contributor's.
    trees = [(bid, [set()]) for bid in builders]
    trees += [(cid, [set(begin_fams(_tree_of(agents, b)).values()) for b in builders])
              for cid in contributor_ids if cid in agents and builders]
    out: list[dict] = []
    for bid, holds in trees:
        members = _tree_of(agents, bid)
        now = begin_fams(members)
        for m in members:
            rows = st.get(m) or []
            if len(rows) < 2:
                continue
            began = _begins_on(rows)
            rest = {f for k, f in now.items() if k != m}
            for r in rows[began + 1:]:
                if not r["available"]:
                    continue
                gaps = []
                for held in holds:
                    written = held | rest | {model_family(rows[began]["model"]),
                                             model_family(r["model"])}
                    gaps += [sid for sid, usable in reviewer_fams.items()
                             if not usable - written and sid not in gaps]
                if not gaps:
                    continue
                names = [label_of(params, sid) for sid in gaps]
                adapter = providers.adapter(r["route"])
                fam = family_word(model_family(r["model"]))
                out.append({
                    "agent": m, "kind": "reviewer_independence", "reviewers": gaps,
                    "backup": {"route": r["route"], "model": r["model"]},
                    "message": f"If {label_of(params, m)} moves to its backup "
                               f"{resolve.model_name(r['model'])}"
                               f"{' · ' + adapter.name if adapter else ''} ({fam}), "
                               f"{' and '.join(names)} {'has' if len(names) == 1 else 'have'} no "
                               f"model outside the families that build the change."})
    return out


# Returns: A note for each agent in a reviewer's (or evaluator's) tree whose
#   every chain model shares a family with the candidate's builders: it will
#   never be started, and the review goes on without it. Advice only.
def _review_helper_notes(params: dict, agents: dict, slots: dict,
                         builder_fams: dict[str, set[str]]) -> list[dict]:
    from harness.review.families import model_family

    wrote = set().union(*builder_fams.values()) if builder_fams else set()
    authors: dict[str, list[str]] = {}
    for bid in builder_fams:
        for f, names in authors_of(params, agents, bid).items():
            authors.setdefault(f, []).extend(n for n in names if n not in authors.get(f, []))
    out: list[dict] = []
    for sid, s in slots.items():
        if not s.independent or sid not in agents:
            continue
        for aid in _tree_of(agents, sid):
            fams = {model_family(e["model"]) for e in chain_of(agents.get(aid))}
            if aid == sid or not fams or not wrote or fams - wrote:
                continue
            out.append({"agent": aid, "kind": "review_helper_family", "reviewers": [sid],
                        "message": f"{label_of(params, aid)} under {label_of(params, sid)} shares "
                                   f"a model family with {authors_text(authors, fams)}, who build "
                                   "the change, so it will not be started; the review goes on "
                                   "without it."})
    return out


# Roles besides the builders whose work becomes part of a candidate: the
# reviewers and the Evaluator must be outside their families too.
CONTRIBUTOR_ROLES = frozenset({"documentation"})


# Returns: The slots whose work slot sid judges, each with the families that
#   take part in it: the builders' candidates and the Documentation role's
#   changes; for the evaluator also research's work.
def _judged(slots: dict, sid: str, agents: dict, builder_fams: dict[str, set[str]],
            st: dict | None = None) -> dict[str, set[str]]:
    # The Documentation role's Markdown changes are part of every candidate it
    # documents: its family is one of the work's, for every judge.
    docs = {x: _contributing(agents, x, st) for x, s in slots.items()
            if s.role in CONTRIBUTOR_ROLES and x in agents}
    if slots[sid].role != "evaluator":
        return {**builder_fams, **docs}
    return {**builder_fams, **docs, **{x: _contributing(agents, x, st) for x, s in slots.items()
                                       if s.role == "rnd_compare" and x in agents}}


# Returns: One reviewer_independence problem for each independent slot (a
#   reviewer pool, the evaluator) whose every chain model shares a family with
#   the agents whose work it judges (_judged()), naming who brings the family.
#   A state an edit may pass through; Start refuses it.
def _reviewer_family_problems(params, slots, agents, by_slot) -> list:
    from harness.review.families import model_family
    from harness.workflow.definition import Problem

    builder_families = {s.id: _contributing(agents, s.id) for s in slots if s.role == "builder"}
    out = []
    for s in slots:
        if not s.independent or s.id not in agents:
            continue
        fams = {model_family(e["model"]) for e in chain_of(agents[s.id])}
        if not fams:
            continue
        for bid, bf in sorted(_judged({x.id: x for x in slots}, s.id, agents,
                                      builder_families).items()):
            if not fams - bf:
                who = authors_text(authors_of(params, agents, bid), fams) or by_slot[bid].label
                out.append(Problem(
                    f"parameters.agents.{s.id}.chain",
                    f"{s.label}: every model in its list shares a model family with {who}, "
                    + ("who produce the work it judges" if s.role == "evaluator"
                       else "who build the change") + "; add one from another family",
                    # A state of the team being built, not a refused value: an edit
                    # may pass through it (move the reviewers next); Start may not.
                    code="reviewer_independence"))
                break
    return out


# The keys of parameters.requirements (harness.agents.schemas.RequirementsOut).
REQUIREMENT_KEYS = frozenset({"work", "difficulty", "long_context", "vision"})


# Returns: Problems with the run-level fields: on_chain_exhausted,
#   allowance_approved, web_search (refused: no setting of this version), the search
#   connection, default, required,
#   strict and limit (1 to 100), request_limit (1 to 10000), requirements (the Task
#   Planner's RequirementsOut as data), search_model, and search_policy.check_params().
def check_run_level(params: dict) -> list:
    from harness.workflow.definition import Problem

    out = []
    if "on_chain_exhausted" in params and params["on_chain_exhausted"] not in EXHAUSTED:
        out.append(Problem("parameters.on_chain_exhausted",
                           "must be pause or save_and_resume"))
    if "allowance_approved" in params and not isinstance(params["allowance_approved"], bool):
        out.append(Problem("parameters.allowance_approved", "must be true or false"))
    if "web_search" in params:
        # Not a setting this version has: search_mode and search_connection say it.
        from harness.record.run_build import WORDS

        out.append(Problem("parameters.web_search", f"is a setting {WORDS}"))
    from harness.research import routes as search_routes

    conn = params.get("search_connection")
    if conn is not None and conn != "" and conn not in (*search_routes.SUBSCRIPTION_ROUTES,
                                                        search_routes.KIMI_PLATFORM):
        out.append(Problem("parameters.search_connection",
                           "must be a connection that can search: "
                           + ", ".join((*search_routes.SUBSCRIPTION_ROUTES,
                                        search_routes.KIMI_PLATFORM))))
    default = params.get("search_default")
    if default is not None and default != "" and default not in search_routes.SUBSCRIPTION_ROUTES:
        out.append(Problem("parameters.search_default",
                           "must be a subscription that can search: "
                           + ", ".join(search_routes.SUBSCRIPTION_ROUTES)))
    if "search_required" in params and not isinstance(params["search_required"], bool):
        out.append(Problem("parameters.search_required", "must be true or false"))
    if "search_strict" in params and not isinstance(params["search_strict"], bool):
        out.append(Problem("parameters.search_strict", "must be true or false"))
    lim = params.get("search_limit")
    if lim is not None and (isinstance(lim, bool) or not isinstance(lim, int)
                            or not 1 <= lim <= 100):
        out.append(Problem("parameters.search_limit", "must be a whole number from 1 to 100"))
    req = params.get("requirements")
    if req is not None and not (isinstance(req, dict) and set(req) <= REQUIREMENT_KEYS
                                and req.get("difficulty", "routine") in ("routine", "hard")
                                and isinstance(req.get("work", []), list)
                                and all(isinstance(w, str) for w in req.get("work", []))
                                and all(isinstance(req.get(k, False), bool)
                                        for k in ("long_context", "vision"))):
        out.append(Problem("parameters.requirements",
                           "must be {work: [words], difficulty: routine or hard, long_context: "
                           "true or false, vision: true or false}"))
    rl = params.get("request_limit")
    if rl is not None and (isinstance(rl, bool) or not isinstance(rl, int)
                           or not 1 <= rl <= 10000):
        out.append(Problem("parameters.request_limit",
                           "must be a whole number of model requests from 1 to 10000"))
    if params.get("search_model") is not None and not isinstance(params["search_model"], str):
        out.append(Problem("parameters.search_model", "must be a model id"))
    from harness.research import search_policy

    out += [Problem(f"parameters.{k}", m) for k, m in search_policy.check_params(params)]
    return out


# Returns: True when any agent's chain has a supported API route (the run
#   could spend).
def has_api_route(agents: Any) -> bool:
    return any(route_kind(e["route"]) == providers.API and providers.supported(e["route"])
               for a in (agents.values() if isinstance(agents, dict) else ())
               for e in chain_of(a))


# ------------------------------------------------------------------ availability now

# Returns: What the page calls an agent: its profile's name, with its slot's
#   letter when the team has several of a kind ("Builder A").
def label_of(params: dict, aid: str) -> str:
    from harness.workflow import v4

    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    a = agents.get(aid)
    pid = a.get("profile") if isinstance(a, dict) else None
    name = name_of_profile(pid) if pid else str(aid)
    try:
        slot = next((s for s in v4.slots_of(params) if s.id == aid), None)
    except Exception:  # noqa: BLE001 - a malformed team has no slots to name
        slot = None
    m = re.search(r" [A-Z]$", slot.label) if slot is not None else None
    return name + (m.group(0) if m else "")


# Returns: Each agent's chain as it stands now, entry by entry: {agent id:
#   [{route, model, available, state, kind, reason}]} (availability.of() over
#   local records; nothing is sent).
def states(params: dict, rts=None) -> dict[str, list[dict]]:
    from harness.providers import accounts, availability

    rts = rts if rts is not None else accounts.routes()
    out: dict[str, list[dict]] = {}
    for aid, a in (params.get("agents") or {}).items():
        d = ap.BY_ID.get(a.get("profile")) if isinstance(a, dict) else None
        if d is None:
            continue
        rows = []
        for e in chain_of(a):
            r = availability.of(e, d.needs, profile=d.id, rts=rts)
            rows.append({**e, "available": r["available"], "state": r["state"],
                         "kind": r["kind"], "reason": r["reason"]})
        out[aid] = rows
    return out


# Returns: The allowance a run of these parameters would have
#   (chain.approved_allowance()), or None while it is still to be approved.
def setup_allowance(params: dict) -> float | None:
    from harness.agents import chain as chain_mod

    got = chain_mod.approved_allowance(params)
    return got if got > 0 else None


# Returns: Each agent's status before Start (availability.agent_status(), the
#   one routing decision pages and the run use), judged with the allowance, and
#   for reviewers (and every helper under one) the families that would write
#   each candidate, and for agents in a builder's or the Documentation role's
#   tree the backups execution would refuse because they would leave a reviewer
#   with no independent model, and
#   whether the task requires the agent to search.
def statuses(params: dict, rts=None, st: dict | None = None) -> dict[str, dict]:
    from harness.providers import accounts
    from harness.providers import availability as av
    from harness.review.families import model_family
    from harness.workflow import v4

    rts = rts if rts is not None else accounts.routes()
    st = st if st is not None else states(params, rts)
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    try:
        slots = {s.id: s for s in v4.slots_of(params)}
    except Exception:  # noqa: BLE001 - a malformed team has no slots
        slots = {}
    allowance = setup_allowance(params)
    builder_ids = [sid for sid, s in slots.items() if s.role == "builder" and sid in agents]
    # The Documentation role's work is in every candidate it documents: its
    # families and its name join each builder's (``_judged`` at Start).
    docs = [sid for sid, s in slots.items() if s.role in CONTRIBUTOR_ROLES and sid in agents]
    doc_fams = set().union(*(_contributing(agents, d, st) for d in docs)) if docs else set()
    candidates = tuple((label_of(params, bid), frozenset(_contributing(agents, bid, st) | doc_fams))
                       for bid in builder_ids)
    # Who brings each family to each candidate, so a conflict names the agent.
    authors = {}
    for bid in builder_ids:
        who = {f: list(n) for f, n in authors_of(params, agents, bid, st).items()}
        for d in docs:
            for f, names in authors_of(params, agents, d, st).items():
                who.setdefault(f, []).extend(x for x in names if x not in who.get(f, []))
        authors[label_of(params, bid)] = who
    reviewers: set[str] = set()
    for sid, s in slots.items():
        if s.independent and sid in agents:
            reviewers.update(_tree_of(agents, sid))
    reviewer_fams = {sid: {model_family(r["model"]) for r in st[sid] if r["available"]}
                     for sid, s in slots.items() if s.independent and st.get(sid)}
    veto: dict[str, dict[int, str]] = {}
    for n in _backup_independence_notes(params, agents, st, builder_ids, reviewer_fams, set(),
                                        docs):
        chain = chain_of(agents.get(n["agent"]))
        for i, e in enumerate(chain):
            if i and e == n["backup"]:
                veto.setdefault(n["agent"], {})[i] = n["message"]
    # The agents this task requires to search: an entry whose connection
    # cannot search for them is skipped (``entry_check``).
    from harness.research import search_policy

    must_search = search_policy.required_searchers(params)
    out: dict[str, dict] = {}
    for aid, rows in st.items():
        a = agents.get(aid) or {}
        rev = aid in reviewers
        ctx = av.Context("setup", allowance, reviewer=rev,
                         candidates=candidates if rev and candidates else None,
                         veto=veto.get(aid, {}), authors=authors if rev else {},
                         agent_label=label_of(params, aid),
                         search_required=aid in must_search, search_params=params)
        out[aid] = av.agent_status(a.get("profile") or "", chain_of(a), ctx, rts=rts, rows=rows)
    return out


# Says what can run right now: a team agent whose whole chain is unavailable
# cannot start (a problem); a primary that is unavailable with an available
# backup starts on it (a note); reviewers need, for each candidate, a usable
# model outside its families; a task that needs web search needs a route for
# it; an API route (or paid search) needs the approved allowance. A helper
# whose whole chain is unavailable is a note only: the lead works without it.
# Returns: {"problems": [Problem], "notes": [{agent, message, begins_on?}],
#   "states": {...}}.
def availability(params: dict, rts=None) -> dict:
    from harness.review.families import model_family
    from harness.workflow import resolve, v4
    from harness.workflow.definition import Problem

    rts_now = rts
    if rts_now is None:
        from harness.providers import accounts

        rts_now = accounts.routes()
    st = states(params, rts_now)
    sts = statuses(params, rts_now, st)
    agents = params.get("agents") or {}
    try:
        slots = {s.id: s for s in v4.slots_of(params)}
    except Exception:  # noqa: BLE001
        slots = {}
    problems: list[Problem] = []
    notes: list[dict] = []
    for aid, rows in st.items():
        if not rows:
            continue
        label = label_of(params, aid)
        top = agents[aid].get("parent") is None
        p = f"parameters.agents.{aid}.chain"
        # The agent's status, as every page and the run decide it.
        s = sts[aid]
        if s["index"] == 0:
            continue
        if not s["available"]:
            if s["per_candidate"] and any(e["available"] or e["check"] == "independence"
                                          for e in s["entries"]):
                continue                 # independence: said for the reviewers below
            why = (rows[0]["reason"] if len(rows) == 1 else s["reason"]) or \
                "No connection is available."
            if top:
                problems.append(Problem(p, f"{label} cannot start: {why}", code="unavailable"))
            else:
                notes.append({"agent": aid, "message": f"{label} has no usable model now: {why}"})
            continue
        # Which backup, once; the primary and why it is unavailable are said
        # on the agent itself (the setup tree), not again here.
        ok = s["entries"][s["index"]]
        notes.append({"agent": aid, "begins_on": {"route": ok["route"], "model": ok["model"]},
                      "message": f"{label} will begin on backup {s['index']}, "
                                 f"{resolve.model_name(ok['model'])}, because its primary "
                                 "is unavailable"})
    # Reviewer independence at the start: a usable model outside the family of
    # each candidate (the builder and its helpers), judged on the entries they
    # would begin on now. A later move to a backup that would leave a reviewer
    # nobody independent is said too, and does not stop the start.
    builder_ids = [sid for sid, s in slots.items() if s.role == "builder"]
    builder_fams = {sid: _contributing(agents, sid, st) for sid in builder_ids}
    reviewer_fams = {sid: {model_family(r["model"]) for r in st[sid] if r["available"]}
                     for sid, s in slots.items() if s.independent and st.get(sid)}
    blocked_builders: set[str] = set()
    for sid, usable in reviewer_fams.items():
        if not usable:
            continue
        for bid, bf in sorted(_judged(slots, sid, agents, builder_fams, st).items()):
            if not usable - bf:
                moved = [label_of(params, m) for m in _tree_of(agents, bid)
                         if _begins_on(st.get(m) or []) > 0]
                # Named by who brings the shared family (a helper as much as its lead).
                by = authors_of(params, agents, bid, st)
                n_by = sum(len(v) for f, v in by.items() if f in usable)
                problems.append(Problem(
                    f"parameters.agents.{sid}.chain",
                    f"{label_of(params, sid)} has no available model independent of the agents "
                    + ("that produce the work it judges" if slots[sid].role == "evaluator"
                       else "that build the change") + f": {authors_text(by, usable)} "
                    f"{'shares' if n_by == 1 else 'share'} its model family"
                    + (f"; {' and '.join(moved)} would begin on a backup because its first "
                       "model is unavailable" if moved else ""),
                    code="unavailable", anchor=anchor(agents[sid]["profile"])))
                blocked_builders.add(bid)
                break
    notes += _backup_independence_notes(
        params, agents, st, builder_ids, reviewer_fams, blocked_builders,
        [sid for sid, s in slots.items() if s.role in CONTRIBUTOR_ROLES and sid in agents])
    notes += _review_helper_notes(params, agents, slots, builder_fams)
    notes += _search_notes(params, rts_now)
    from harness.research import routes as search_routes

    # A task that needs web search never starts as repository-only research:
    # first who may search (harness.research.search_policy), then the routes.
    from harness.research import search_policy

    unavailable = search_policy.required_unavailable(params, rts=rts_now)
    searching = unavailable.message if unavailable is not None and not unavailable.route \
        else search_routes.start_refusal(params, rts=rts_now)
    if searching:
        problems.append(Problem("parameters.search_required",
                                searching[:1].upper() + searching[1:].rstrip(".") + ".",
                                code="search_required_no_route",
                                anchor=unavailable.fix if unavailable is not None else ""))
    from harness.agents import chain as chain_mod
    from harness.research import run as research_run

    # The approval as execution reads it (an amount above $0), never the flag alone.
    if (has_api_route(agents) or research_run.paid_search_rows(params, rts_now)) \
            and chain_mod.approved_allowance(dict(params)) <= 0:
        problems.append(Problem(
            "parameters.allowance_approved",
            "Set the API spending limit before starting: this team includes a paid API route.",
            code="allowance_not_approved"))
    return {"problems": problems, "notes": notes, "states": st}


# ------------------------------------------------------------------ the team, for the page

# Returns: A problem as the page reads it: {path, message, code} and anchor
#   when set.
def problem_view(p) -> dict:
    if isinstance(p, dict):
        return dict(p)
    return {"path": p.path, "message": p.message, "code": p.code,
            **({"anchor": p.anchor} if p.anchor else {})}


# Returns: Where the team's money would go before Start
#   (harness.agents.chain.routing_summary()).
def routing_for(params: dict, rts=None) -> dict:
    from harness.agents import chain as chain_mod

    return chain_mod.routing_summary({"parameters": derive(params)}, rts)


# Returns: The run's delegation limits as the page edits them, with defaults
#   and each one's [low, high] bounds.
def delegation_view(params: dict, ceiling: float | None = None) -> dict:
    from harness.delegation import SUBSCRIPTION_HELPERS
    from harness.workflow import v4

    d = params.get("delegation") if isinstance(params.get("delegation"), dict) else {}
    bounds = {**v4.DELEGATION_BOUNDS, **v4.DELEGATION_OPTIONAL}
    defaults = {**v4.DELEGATION_DEFAULT, "subscription_concurrency": SUBSCRIPTION_HELPERS,
                "api_concurrency": 0}
    out = {k: d.get(k, defaults[k]) for k in defaults}
    return {**out, "bounds": {k: list(v) for k, v in bounds.items()}}


# Returns: (effective, blocked) for an agent's chain from its status: the entry
#   it would use now (availability.view_of()), or when none can be used, the
#   message and the links that fix it (a connection to turn back on, the
#   agent's profile); (None, None) without a status that matches the chain.
#   Nothing is ever chosen in place of the chain.
def _effective_of(chain: list[dict], status: dict | None, profile_id: str):
    from harness.providers import availability as av

    if not chain or status is None or len(status["entries"]) != len(chain):
        return None, None
    eff = av.view_of(status)
    if eff is not None:
        return eff, None
    rows = status["entries"]
    off = list(dict.fromkeys(e["route"] for e in rows if e.get("kind") == "not_permitted"))
    links = [{"label": f"Turn {av._route_name(r)} back on",
              "anchor": f"#settings/models/{r}"} for r in off]
    links.append({"label": "Agents and workflows", "anchor": anchor(profile_id)})
    why = ("every connection in its list is turned off" if len(off) == len(rows) and off else
           "no model in its list can be used now")
    return None, {"message": f"Cannot start: {why}.", "links": links,
                  "reason": status["reason"], "primary_note": status["primary_note"]}


# Builds the team as the setup page shows and edits it, from the parameters as
# posted, valid or not. Reads local records only; saved profiles are read,
# never written.
# Returns: {agents (one row per agent, tree order, with its chain entries and
#   status, children allowed and refused, lead and base options), tree,
#   missing (roles without a model, unsaved helper kinds, unreadable images),
#   routing, allowance, delegation, notes, problems, connection_problems}.
def team_view(params: dict, *, problems=(), rts=None, saved: dict | None = None,
              ceiling: float | None = None, notes=()) -> dict:
    from harness.providers import accounts
    from harness.workflow import resolve, v4

    rts = rts if rts is not None else accounts.routes()
    saved = saved if saved is not None else ap.saved()
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    try:
        slots = {s.id: s for s in v4.slots_of(params)}
        from harness.workflow import stack as stack_mod

        team = stack_mod.workflow_team(params)
        member_profiles = set(team.member_ids())
    except Exception:  # noqa: BLE001 - a malformed team still gets a view
        slots, member_profiles = {}, set()
    st = states(params, rts) if agents else {}
    sts = statuses(params, rts, st) if agents else {}
    deleg_on = (params.get("delegation") or {}).get("enabled") is True \
        if isinstance(params.get("delegation"), dict) else False
    order: list[str] = []

    # Appends the agent ids of nodes, depth first, to order.
    def walk(nodes):
        for n in nodes:
            order.append(n["id"])
            walk(n["children"])

    tr = tree(agents)
    walk(tr)
    order += [k for k in agents if k not in order]
    rows, missing = [], []
    vision_note = None

    # Returns: The vision recovery explanation, computed once.
    def vision() -> dict:
        nonlocal vision_note
        if vision_note is None:
            vision_note = resolve.vision_recovery(rts)
        return vision_note

    for aid in order:
        a = agents.get(aid)
        if not isinstance(a, dict) or a.get("profile") not in ap.BY_ID:
            continue
        d = ap.BY_ID[a["profile"]]
        chain = chain_of(a)
        slot = slots.get(aid)
        top = a.get("parent") is None
        base_profile = slot.profile if slot is not None else d.id
        required = bool(slot is not None and base_profile in member_profiles)
        sc = saved_chain(d.id) if d.id in saved or ap.get(d.id) is not None else []
        entries = []
        stat = sts.get(aid)
        for i, e in enumerate(chain):
            # Each entry as the agent's status judges it here (``statuses``):
            # its connection and capability, and the run-level rules setup
            # knows (spending, a reviewer's independence).
            state = stat["entries"][i] if stat and i < len(stat["entries"]) else {}
            adapter = providers.adapter(e["route"])
            entries.append({
                **e, "name": resolve.model_name(e["model"]),
                "route_name": adapter.name if adapter else e["route"],
                "route_kind": adapter.route if adapter else "",
                "available": bool(state.get("available")), "state": state.get("state", "Unavailable"),
                "kind": state.get("kind", ""), "reason": state.get("reason", ""),
                "pending": state.get("pending", "")})
        label = label_of(params, aid)
        eff, blocked = _effective_of(chain, stat, d.id)
        row = {
            "id": aid, "profile": d.id, "name": label, "purpose": d.purpose,
            "description": d.description or d.purpose,
            # The entry used now (``availability.effective``: the first eligible
            # one of the chain as it stands, never rewritten), and, when none is,
            # what to do about it.
            "effective": eff, "blocked": blocked,
            "status": ({k: v for k, v in stat.items() if k != "entries"} if stat else None),
            "parent": a.get("parent"), "lead": d.lead,
            "edited": bool(a.get("edited")) or bool(sc and chain and chain != sc),
            "runs": top and aid in slots or (not top and deleg_on),
            "configured": ap.get(d.id) is not None, "anchor": anchor(d.id),
            "children_allowed": ([{"profile": c, "name": name_of_profile(c)}
                                  for c in allowed_children(d.id)] if d.lead else []),
            # What this lead cannot have, and why: the page says so beside the
            # choices it does offer.
            "children_refused": ([{"profile": c.id, "name": c.name,
                                   "reason": child_refusal(d.id, c.id)}
                                  for c in ap.PROFILES
                                  if (c.helper or c.lead) and c.id not in allowed_children(d.id)]
                                 if d.lead else []),
            "chain": entries, "required": required,
            "lead_options": ([{"profile": v, "name": name_of_profile(v)}
                              for v in lead_options(slot.profile)]
                             if slot is not None and not d.lead else []),
            "depth": depth_of(agents, aid), "removable": not required,
            "saved_chain": sc, "needs": list(d.needs),
            # A lead slot can go back to the plain profile it is a lead of.
            "base_options": ([{"profile": slot.profile, "name": name_of_profile(slot.profile)}]
                             if slot is not None and top and d.lead and d.id != slot.profile
                             else []),
        }
        rows.append(row)
        if not chain:
            item = {"agent": aid, "profile": d.id, "name": label,
                    "why": f"{label} has no model yet. Choose one in Agents and workflows.",
                    "anchor": anchor(d.id), "blocks_start": True}
            if "vision" in d.needs and not any(r.usable for r in resolve.vision_routes(rts)):
                item["recovery"] = vision()
            missing.append(item)
        elif "vision" in d.needs and not any(e["available"] for e in entries):
            # None of its models can do its work: the one sentence check() says; else what
            # stops its first model (a connection turned off, a usage limit).
            cannot = not any(_can(e["model"], d.needs) for e in chain)
            missed = [n for n in d.needs if n != "text"
                      and any(not _can(e["model"], (n,)) for e in chain)]
            missing.append({"agent": aid, "profile": d.id, "name": label,
                            "why": (no_model_sentence(label, missed) if cannot
                                    else entries[0]["reason"]) or "No model is available.",
                            "anchor": anchor(d.id), "blocks_start": True, "recovery": vision()})
    for u in unsaved_children(params, agents, saved):
        d = ap.BY_ID[u["profile"]]
        lead = label_of(params, u["parent"])
        missing.append({"agent": u["agent"], "profile": d.id, "name": d.name,
                        "why": f"{lead} has no {d.name.lower()} model, so it works on its own. "
                               "Choose one in Agents and workflows to give it helpers.",
                        "anchor": anchor(d.id), "blocks_start": False})
    run_usd = float(params.get("run_usd") or 0)
    routing = routing_for(params, rts)
    return {
        "agents": rows, "tree": tr, "missing": missing, "routing": routing,
        "allowance": {"usd": run_usd,
                      "bounds": {"min": 0.01, "max": float(ceiling if ceiling else run_usd)},
                      "approved": params.get("allowance_approved") is True,
                      "required": bool(routing.get("requires_allowance"))},
        "delegation": delegation_view(params),
        "notes": list(notes),
        "problems": [problem_view(p) for p in problems],
        # One item per connection with a problem, the agents that need it named
        # (harness.workflow.connection_problems): the cards do not repeat it.
        "connection_problems": _connection_groups(rows),
    }


# Returns: The connection problems of the rows that run, grouped per
#   connection (connection_problems.group()).
def _connection_groups(rows: list[dict]) -> list[dict]:
    from harness.workflow import connection_problems

    return connection_problems.group([r for r in rows if r.get("runs") is not False])
