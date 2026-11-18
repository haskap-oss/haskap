# harness/workflow/resolve.py
# Purpose: The model-bearing slots of a team, and the message when no model can read images.
# Used by: harness.agents.chain,
#   harness.subscription.continuation, harness.subscription.plan_role, harness.ui.context_view, and
#   7 other modules.
#
# Workflows name roles and what each needs; they never name models. This
# module ranks and recommends no model: a person's models come only from the
# agent profiles they saved (harness.runtime.agent_profiles) and the edits they
# make for one run (harness.workflow.agents), and whether a chosen model can
# run is harness.providers.availability's answer.
#
# What is left is structure: the slots a workflow's team has (team_slots(),
# each tied to the catalogue profile that fills it), which of them are reviewer
# pools, and the structured explanation of what would let a picture be read
# (vision_recovery()). That explanation comes from the same availability answer
# the profile pickers show, over the models the catalogue records as reading
# images, so it cannot say nothing reads images while a picker lists one as
# Available. Text-only families (capabilities.text_only_families(), GLM's) never
# serve a role that works from images. No model, network or SDK imports.

from __future__ import annotations

from dataclasses import dataclass

from harness import providers
from harness.providers import accounts
from harness.review.families import model_family

# The model-bearing slots of a team, by the role a profile runs.
ROLE_SLOTS: dict[str, tuple[str, ...]] = {
    "builder": ("builder-a", "builder-b"),
    "rnd_compare": ("research",),
    "synthesizer": ("coordinator",),
    "security_reviewer": ("security-reviewer",),
    "architecture_reviewer": ("design-reviewer",),
    "dependency_check": ("dependency-check",),
    "escalation": ("escalation",),
    "evaluator": ("evaluator",),
    "documentation": ("documentation",),
}
POOL_SLOTS = frozenset({"security-reviewer", "design-reviewer"})
REVIEWER_ROLES = frozenset({"security_reviewer", "architecture_reviewer"})
# What a role that works from pictures needs of a model.
VISION_NEEDS = ("tool_calls", "vision")


# One model-bearing slot of a team: its id, engine role, label, needs and the
# catalogue profile that fills it ("" for a slot built by hand).
@dataclass(frozen=True)
class Slot:
    id: str
    role: str
    label: str
    needs: frozenset[str]
    # The catalogue profile (``harness.catalog``) that fills it: "builder",
    # "reviewer-security", "dependency-check"... Empty for a slot built by hand.
    # For an agent step's slot: the step's agent.
    profile: str = ""
    # The protocol an agent step's slot demands ("step_work" or "step_review",
    # harness.catalog.protocols); "" for a team slot, whose protocol follows its
    # profile (protocols.for_slot).
    protocol: str = ""

    # Returns: True for a reviewer pool slot.
    @property
    def pool(self) -> bool:
        return self.id in POOL_SLOTS

    # Returns: True when the slot judges what the builders make and so needs a
    #   model outside their families: the reviewer pools and the evaluator.
    @property
    def independent(self) -> bool:
        return self.pool or self.role == "evaluator"


# Returns: The model-bearing slots of a compiled stack's team, in team order: a
#   specialist's first model slot, a role's ROLE_SLOTS entries (builders cut to
#   the builder count, at least one).
def team_slots(team, builders: int = 1) -> list[Slot]:
    from harness import catalog as cat_mod

    cat = cat_mod.catalog()
    from harness.runtime import agent_profiles as ap

    t = team
    ids = t.member_ids()
    out: list[Slot] = []
    for pid in ids:
        p = cat.profile(pid)
        needs = frozenset({"tool_calls", *p.model.needs})
        helper = ap.BY_ID[pid].helper if pid in ap.BY_ID else p.role == "helper"
        slots = () if helper else tuple(p.model.slots or ROLE_SLOTS.get(p.role, ()))
        if p.exec.specialist:
            slots = slots[:1]
        elif p.role == "builder":
            slots = slots[:max(1, builders)]
        for i, sid in enumerate(slots):
            label = p.name if len(slots) == 1 else f"{p.name} {chr(ord('A') + i)}"
            out.append(Slot(sid, p.role, label, needs, p.id))
    return out


# Returns: The model slots of a person's agent steps (parameters.steps,
#   harness.workflow.composed): one per step, "step-<id>", run as the step's engine
#   role and filled by the step's agent (profile), needing tool calls, what the agent
#   needs and what the step needs (vision for a visual review).
def step_slots(steps) -> list[Slot]:
    from harness.runtime import agent_profiles as ap
    from harness.workflow import composed

    out: list[Slot] = []
    for s in steps or ():
        if not isinstance(s, dict) or s.get("mode") not in composed.MODES:
            continue
        d = ap.BY_ID.get(str(s.get("agent") or ""))
        needs = frozenset({"tool_calls", *(d.needs if d is not None else ()),
                           *(s.get("needs") or ())})
        label = str(s.get("label") or s.get("agent_name") or (d.name if d else s["agent"]))
        out.append(Slot(composed.slot_id(str(s["id"])), composed.MODES[s["mode"]][0], label,
                        needs, str(s["agent"]),
                        "step_review" if s["mode"] == "review" else "step_work"))
    return out


# Returns: A model's recorded name, else its id without the provider prefix.
def model_name(ref: str) -> str:
    from harness.catalog.enforcement import model_info

    return model_info(ref).get("name") or ref.split("/", 1)[-1]


# Returns: (route, availability answer) for every catalogue model recorded as
#   reading images on each connection that serves it; profile adds that
#   profile's own rule.
def _vision_rows(rts: dict[str, accounts.Route], profile: str = "") -> list[tuple[accounts.Route, dict]]:
    from harness.catalog.enforcement import model_info
    from harness.providers import availability

    out = []
    for route in rts.values():
        for ref in availability.route_models(route.adapter.id):
            if "vision" in (model_info(ref).get("caps") or ()):
                out.append((route, availability.of({"route": route.adapter.id, "model": ref},
                                                   VISION_NEEDS, profile=profile, rts=rts)))
    return out


# Returns: The connections on which a model that reads images is Available
#   now.
def vision_routes(rts: dict[str, accounts.Route], profile: str = "") -> list[accounts.Route]:
    rows = _vision_rows(rts, profile)
    return [r for r in rts.values() if any(a["available"] for rt, a in rows if rt is r)]


# Returns: The names of the provider cards (in page order) whose connections
#   serve a model recorded as reading images.
def vision_cards() -> list[str]:
    from harness import providers
    from harness.catalog.enforcement import known_models, model_info

    served = {providers.split(m)[0] for m in known_models()
              if "vision" in (model_info(m).get("caps") or ())}
    return [name for cid, name, _notes in providers.CARDS
            if any(a.card == cid and a.serves in served for a in providers.registry().values())]


# Returns: names (unique, in order) joined with commas and word before the
#   last.
def _join(names: list[str], word: str = "or") -> str:
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" {word} " + names[-1]


# Returns: text as one sentence: spaces collapsed, capitalised, ending in a
#   full stop ("" for none).
def _sentence(text: str) -> str:
    t = " ".join((text or "").split()).rstrip(".")
    return (t[:1].upper() + t[1:] + ".") if t else ""


# Explains what would let a picture be read, for a role or an attachment no
# connected model can serve.
# Returns: {"capability": "vision", "state", "message", "links": [{label,
#   anchor}]}: state "available" (one can read images now; choose it in Agent
#   profiles), "not_permitted" (a connection that serves one is turned off),
#   "limited" (every connected one is at a usage limit), or "no_credentials"
#   (none connected, or the connected one was rejected or expired).
def vision_recovery(rts: dict[str, accounts.Route], profile: str = "") -> dict:
    from harness.providers import availability

    rows = _vision_rows(rts, profile)
    reachable = [(r, a) for r, a in rows if a["kind"] not in availability.INCOMPATIBLE]

    # Returns: A link to the provider card of route.
    def card_link(route: accounts.Route, label: str) -> dict:
        return {"label": label, "anchor": f"#settings/models/{route.adapter.card}"}

    # Returns: The connections with at least one reachable vision row satisfying
    #   pred.
    def routes_where(pred) -> list[accounts.Route]:
        return [r for r in rts.values() if any(pred(a) and rt is r for rt, a in reachable)]

    if any(a["available"] for _r, a in reachable):
        return {"capability": "vision", "state": "available",
                "message": "A model that reads images is available. Choose one for this agent in "
                           "Agents and workflows.",
                "links": [{"label": "Agents and workflows", "anchor": "#agent-profiles"}]}
    reach = routes_where(lambda a: True)
    off = [r for r in reach if r.connected and not r.permitted]
    held = [r for r in reach if r.connected and r.permitted and not r.usable]
    if off:
        names = _join([r.adapter.name for r in off], "and")
        return {"capability": "vision", "state": "not_permitted",
                "message": (f"{names} is connected but turned off. Turn on Use this "
                            "connection in Model providers."),
                "links": [card_link(r, f"Turn {r.adapter.name} back on") for r in off]}
    if held:
        limited = [r for r in held if r.state == "limited"]
        if len(limited) == len(held):
            return {"capability": "vision", "state": "limited",
                    "message": _sentence(limited[0].reason or "The connected model is at a usage limit"),
                    "links": [card_link(r, r.adapter.name) for r in limited]}
        r = held[0]
        return {"capability": "vision", "state": "no_credentials",
                "message": f"{r.adapter.name}: {_sentence(r.reason or 'is not usable')} Reconnect "
                           "it in Model providers.",
                "links": [card_link(r, f"Reconnect {r.adapter.name}")]}
    unconnected = [r for r in reach if not r.connected]
    keys = [r.adapter.name for r in unconnected if r.adapter.route == providers.API]
    plans = [r.adapter.name for r in unconnected if r.adapter.route != providers.API]
    how = (f"Connect a key for {_join(keys)}" if keys else "")
    if plans:
        how += (", or sign in with " if keys else "Sign in with ") + _join(plans)
    cards = list(dict.fromkeys(r.adapter.card for r in unconnected))
    names = {c["id"]: c["name"] for c in providers.cards()}
    return {"capability": "vision", "state": "no_credentials",
            "message": "No connected model can read images." + (f" {how}." if how else ""),
            "links": [{"label": f"Connect {names.get(c, c)}", "anchor": f"#settings/models/{c}"}
                      for c in cards]}


# Returns: Why a model that does not read images is not offered for a role
#   that works from them, naming the providers whose models do (a note about
#   GLM for a text-only family).
def no_vision_note(model: str) -> str:
    cards = vision_cards()
    who = _join(cards) if cards else "another"
    an = "an" if who[:1].upper() in "AEIOU" else "a"
    from harness.catalog import capabilities

    if model_family(model) in capabilities.text_only_families():
        return f"GLM models are used for programming and text here; images go to {an} {who} model"
    return f"choose a model recorded as reading images ({an} {who} model)"
