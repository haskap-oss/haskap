# harness/ui/team.py
# Purpose: Describes the workflow blueprints, Haskap's workflows made agent by agent and the agent profiles a run can use, for the setup and Library pages.
# Used by: harness.ui.server, harness.ui.troubleshooting.
#
# The team a run can have, described for choosing it: the workflow blueprints and the
# agent profile library. Everything comes from the agent library (harness.catalog, the
# blueprints) and the configuration the run will execute with, so what the page offers
# is what the validator accepts and the engine runs. It names no model: each agent's
# model chain is the person's saved agent profile. What a profile may do is not taken
# from its own text: tools, environment and restrictions come from the catalogue's
# describe() (harness.catalog.enforcement), and each restriction says what enforces it,
# or that nothing does.

from __future__ import annotations

from typing import Any

from harness import catalog as cat_mod
from harness.catalog.enforcement import TOOL_LABELS
from harness.config import PipelineConfig

CLASSES = cat_mod.CLASSES

# What the stages a run's workflow uses are called in the budget, and in
# words. Only stages that can spend: the gate and evidence re-runs make no
# model call.
STAGES = {"compare": "Research", "build": "Building", "review": "Reviews",
          "synthesize": "Coordination", "dependency_check": "Dependency check",
          "escalate": "Escalation summary", "test_design": "Acceptance tests",
          "acceptance": "Browser acceptance", "inspection": "Visual inspection"}

# How a profile takes part in the team these parameters describe (the
# ``part`` that ``profiles`` returns):
#   team: a required member of this run's team; auto: a conditional member,
#   which joins only in the case its ``runs`` names; before: runs before the
#   run (the conversation); unused: not in these runs; other: not in this
#   workflow's team. ``before`` and ``unused`` are the catalogue availability.

# Returns a profile's restrictions as one paragraph: the enforced ones first, then those
# nothing enforces.
def _access(desc: dict) -> str:
    enforced = [r["what"] for r in desc["restrictions"] if r["enforced"]]
    open_ = [r["what"] for r in desc["restrictions"] if not r["enforced"]]
    return " ".join(enforced + open_)


# Lists every agent profile in the library with the part it takes in the team these
# parameters describe.
# Returns: per profile its describe() plus "tool_list" (tool ids), "tools" (tool names in
#   words, "None" for finish only), "access" and "part" (team, auto, before, unused or
#   other; see the comment above _access); the builder also gets "instances" (count from
#   parameters["builders"], min, max). When the team cannot be compiled every team
#   profile's part is "other".
def profiles(parameters: dict[str, Any]) -> list[dict]:
    from harness.workflow import stack

    cat = cat_mod.catalog()
    try:
        t = stack.workflow_team(parameters)
    except (stack.StackError, cat_mod.CatalogError):
        t = None
    members = {m.profile: m.part for m in t.members} if t else {}
    n = int(parameters.get("builders") or 0)

    out = []
    for p in cat.profiles.values():
        d = p.describe()
        if p.availability != "team":
            part = p.availability
        elif p.id in members:
            part = "team" if members[p.id] == "required" else "auto"
        else:
            part = "other"
        entry = {**d, "tool_list": d["tools"],
                 "tools": "None" if p.tools == ("finish",) else ", ".join(
                     TOOL_LABELS[x] for x in p.tools if x != "finish"),
                 "access": _access(d), "part": part}
        if p.role == "builder":
            entry["instances"] = {"count": n, "min": p.instances["min"], "max": p.instances["max"]}
        out.append(entry)
    return out


# Describes the workflow team t a stack compiles to (harness.workflow.stack) for the setup page.
# Inputs: bounds gives "max_rounds" and "builders" (the most builders the configured
#   plan allows).
# Returns: the entry dict; for a build workflow its builder range is capped at
#   bounds["builders"], and when the team's minimum is above that the entry has
#   "available": False with the reason in "unavailable".
# Errors: through the catalogue when a member profile is unknown.
def workflow_entry(t, config: PipelineConfig, bounds: dict[str, Any]) -> dict:
    cat = cat_mod.catalog()
    entry = {"id": t.id, "version": t.version, "name": t.name, "summary": t.summary,
             "useful_when": t.useful_when, "workflow": t.workflow, "meta": t.meta,
             "members": [{"profile": m.profile, "part": m.part,
                          "name": cat.profile(m.profile).name} for m in t.members],
             "sharing": [list(x) for x in t.sharing], "max_rounds": bounds["max_rounds"],
             "available": True, "order": t.order}
    if t.workflow == "build":
        lo = t.builders.get("min", 1)
        hi = min(t.builders.get("max", 1), bounds["builders"])
        entry["builders"] = {"default": max(lo, min(t.builders.get("default", 1), hi)),
                             "min": lo, "max": hi}
        if lo > hi:
            entry["available"] = False
            entry["unavailable"] = (f"Needs {lo} builders; this setup allows "
                                    f"{bounds['builders']}.")
    return entry


# What a profile's authority means for the page: can it block, or only advise.
AUTHORITY_WORDS = {
    "blocking": ("block", "Can block: a failure it records makes the candidate ineligible."),
    "selects": ("decide", "Decides among eligible candidates, within rules in code."),
    "advisory": ("advise", "Advises: its findings are recorded and passed on, and block nothing."),
    "produces": ("build", "Produces a candidate, which checks and reviews then judge."),
    "scores": ("score", ("Scores work against criteria it cannot change; Haskap applies the "
                         "thresholds.")),
    "none": ("", "Decides nothing."),
}
# Why a role cannot ask for helpers (harness.delegation.PERMISSIONS).
NO_DELEGATION = {
    "browser_acceptance": "Cannot delegate: it works through one browser session of the "
                          "application, which a helper cannot share.",
    "visual_inspector": "Cannot delegate: it sees only its own screenshots, which a helper "
                        "is not given.",
    "evaluator": "Cannot delegate: its judgement is its own, independent of who made the work.",
    "documentation": "Cannot delegate: it changes Markdown only, in its own copy of the "
                     "candidate, and a helper would hold more than that.",
    "": "Cannot delegate.",
}
DELEGATION_WORDS = {
    "builder": "Can ask helpers to build parts in their own working copies; it merges what "
               "it takes, and the checks judge the combined result.",
    "reviewer": "Can ask helpers to investigate or reproduce findings on their own copies of "
                "the candidate; they cannot change the candidate, and only its own verdict counts. "
                "Helpers run on their own models and connections and may lead helpers of their own; "
                "none of them is an independent review.",
    "reader": "Can ask helpers to read and investigate; they change nothing.",
}


# Builds both Library pages from the catalogue: each workflow card and its steps
# (components_library), and each profile and variant with what it may read, run and
# change, what it returns, its authority, whether it can delegate (with the default
# limits), and the workflows that use it.
# Inputs: capabilities are the host capabilities present; a profile whose host_needs
#   are not all in it gets "ready": False and the rest in "missing".
# Returns: {"workflows", "profiles", "categories", "classes"}. No model or provider is called.
def library(capabilities=frozenset()) -> dict:
    from harness.delegation import PERMISSIONS
    from harness.workflow import blueprints as bp
    from harness.workflow import v4

    cat = cat_mod.catalog()
    variants_of: dict[str, list[str]] = {}
    for v in cat.variants.values():
        for b in v.variant_of:
            variants_of.setdefault(b, []).append(v.id)
    # A variant is listed as it runs in place of its first base, under its
    # own name, with the profiles it can run in place of (``variant_of``).
    # It is chosen per run, in the team's variants, wherever a base is used.
    listed = [(p, None) for p in cat.profiles.values()] + [
        (v.as_base(cat.profile(v.variant_of[0])), v) for v in cat.variants.values()]
    profiles = []
    for p, variant in listed:
        desc = p.describe()
        kind = p.authority.kind
        perm = PERMISSIONS.get(p.role)
        missing = sorted(set(desc["host_needs"]) - set(capabilities))
        if variant is not None:
            desc = {**desc, "name": variant.name,
                    "variant_of": list(variant.variant_of),
                    "variant_of_names": [cat.profile(b).name for b in variant.variant_of],
                    "requires": list(variant.requires), "variants": [],
                    "workflows": []}
        else:
            desc = {**desc, "variant_of": [], "variant_of_names": [], "requires": [],
                    "variants": variants_of.get(p.id, []), "workflows": []}
        profiles.append({
            **desc, "authority_kind": kind,
            "authority_tag": AUTHORITY_WORDS.get(kind, ("", ""))[0],
            "authority_text": AUTHORITY_WORDS.get(kind, ("", desc["authority"]))[1],
            "delegation": ({"can": True, "permissions": perm, "text": DELEGATION_WORDS[perm],
                            "limits": dict(v4.DELEGATION_DEFAULT)} if perm else
                           {"can": False, "text": NO_DELEGATION.get(p.role, NO_DELEGATION[""])}),
            "ready": not missing, "missing": missing})
    categories = bp.library_categories()
    comps = components_library(categories)
    # A profile is used in the workflows that bring it (a variant: those its
    # base is in).
    for c in comps:
        for m in c["team"]:
            for p in profiles:
                if c["id"] not in p["workflows"] and (
                        p["id"] in (m["profile"], m["lead"]) or m["profile"] in p["variant_of"]):
                    p["workflows"] = [*p["workflows"], c["id"]]
    # The page's categories (catalog/library.yaml), in order; a blueprint none
    # lists (from another catalogue root) is drawn after them. Haskap's workflows made
    # agent by agent are listed in their category after its blueprints.
    from harness.catalog import agent_settings

    return {"workflows": comps, "profiles": profiles,
            "setting_choices": agent_settings.declarations(),
            "steps_workflows": steps_library(categories),
            "categories": [{"id": c["id"], "title": c["title"], "blurb": c["blurb"],
                            "ids": [t["id"] for t in c["workflows"]]
                            + [t["id"] for t in c.get("steps_workflows") or ()]}
                           for c in categories],
            "classes": [c for c in cat_mod.CLASSES if any(p.agent_class == c
                                                           for p in cat.profiles.values())],
            "entries": entries_library()}


# Returns: The catalog's entries for the library page, read-only: each entry's name, what
#   a person would ask it for, its project (repository, pinned version, licence, its area,
#   licence line, what the licence allows and the non-free entries it needs:
#   harness.entries.areas), whether it is installed as pinned, and for every connection kind whether it
#   works here or what is missing (harness.entries.support). [] when the catalog cannot be
#   read (the page shows the rest).
def entries_library() -> list[dict]:
    from harness.entries import areas, install, registry, support

    try:
        listed = registry.entries()
    except ValueError:
        return []
    out = []
    for e in listed.values():
        m = e.manifest
        out.append({
            "id": m.id, "name": m.name, "summary": m.summary, "outcome": m.outcome,
            "repo": m.upstream.repo, "version": m.upstream.tag or m.upstream.commit[:12],
            "commit": m.upstream.commit, "licence": m.upstream.licence,
            **{k: v for k, v in areas.facts(m).items() if k != "licence"},
            "risk": m.risk.tier, "installed": install.installed(e) is not None,
            "entry_points": [{"id": p.id, "summary": p.summary} for p in m.entry_points],
            "support": {c: support.refusal(m, c, "local") for c in support.CONNECTIONS},
            "catalog": support.fully_supported(m)})
    return out


# Builds the Workflows page's cards of Haskap's workflows made agent by agent
# (harness.workflow.builtin_workflows, such as Design a CAD part), listed in categories: the card's
# words, the full description, the steps and checks in the Proposed plan's words
# (harness.ui.plan_view, from the compiled steps), its agents, whether this computer has what
# it needs (an installation component missing says so), and its record for View graph.
# Returns: [{"id", "name", "steps_workflow": True, "category", "summary", "best_for",
#   "limits", "differs", "purpose", "outcome", "steps", "rounds", "team", "available", "why",
#   "record"}]. A workflow whose record cannot be compiled is left out.
# What a workflow made agent by agent is, by whether its steps change files: it runs as the
# whole plan.
STEPS_OUTCOME = {True: "A whole plan on its own: a change, checked and reviewed before your "
                       "approval.",
                 False: "A whole plan on its own: a report; nothing is changed."}


def steps_library(categories: list[dict]) -> list[dict]:
    from harness.catalog import agent_settings, custom
    from harness.ui import plan_view
    from harness.workflow import blueprints as bp
    from harness.workflow import builtin_workflows as bw
    from harness.workflow import composed
    from harness.workflow import custom_workflows as cw

    out = []
    for c in categories:
        for t in c.get("steps_workflows") or ():
            w = bw.get(t["id"])
            body = cw.parse(w["body"])[0] if w is not None else None
            if body is None:
                continue
            steps = cw.compile_steps(body)
            ids = cw.stack_of(body, steps)
            words = plan_view.steps({"parameters": {"stack": ids, "steps": steps}})
            # Its agents (Haskap's capability agents and built-in team profiles), then the
            # roles of the workflows the compiler adds (its review).
            team = []
            for s in w["body"].get("stages") or ():
                aid = s.get("agent") if isinstance(s, dict) else None
                a = custom.builtin_agent(aid)
                p = cat_mod.catalog().profiles.get(aid) if a is None and isinstance(aid, str) \
                    else None
                who = (a.id, a.name, a.purpose or a.description) if a is not None else \
                    (p.id, p.name, p.purpose) if p is not None else None
                if who is not None and who[0] not in {m["profile"] for m in team}:
                    team.append({"profile": who[0], "name": who[1], "lead": "",
                                 "part": "required", "purpose": who[2], "runs": "",
                                 "sometimes": False,
                                 "parameters": dict(s.get("parameters") or {}),
                                 "agent_settings": agent_settings.workflow_view(
                                     who[0], s.get("parameters") or {})})
            for x in ids:
                if x in bp.blueprints():
                    team += [{"profile": r["profile"], "name": r["name"], "lead": r["lead"],
                              "part": "required", "purpose": r["responsibility"],
                              "runs": cat_mod.catalog().profile(r["profile"]).runs,
                              "sometimes": bool(r["conditional"]),
                              "parameters": dict(r["parameters"]),
                              "agent_settings": agent_settings.workflow_view(
                                  r["lead"] or r["profile"], r["parameters"])}
                             for r in bp.library_card(bp.blueprint(x))["roles"]]
            av = bw.availability(t["id"])
            differs = t["differs"] and {**t["differs"],
                                        "from_name": bp.blueprints()[t["differs"]["from"]].name}
            out.append({"id": t["id"], "name": w["name"], "steps_workflow": True,
                        "category": c["id"], "summary": t["summary"], "best_for": t["best_for"],
                        "limits": t["limits"], "differs": differs, "purpose": w["description"],
                        "outcome": STEPS_OUTCOME[composed.writes(steps)],
                        "steps": words["steps"], "rounds": words["checks"], "team": team,
                        "available": av["ok"], "why": av["why"], "record": dict(w["body"])})
    return out


COMPONENT_OUTCOME = {
    ("build",): "Part of a change: composed with other workflows into one plan.",
    ("investigate",): "Part of a report: nothing is changed.",
    ("build", "investigate"): "Part of a change, or on its own for a report.",
    # Loop workflows, by whether they offer a candidate.
    ("loop", "change"): "Part of a change: a loop Haskap runs within its bounds.",
    ("loop", "report"): "Part of a report: a loop Haskap runs within its bounds.",
    # A workflow that runs a report alone as another one (blueprints.REPORT_ONLY).
    ("build", "report-as-research"): ("Part of a change. On its own, a new report runs as "
                                      "Research from sources instead."),
}
REPORT_ALONE = COMPONENT_OUTCOME[("build", "report-as-research")]


# Builds the Library's workflow cards from the blueprints (harness.workflow.blueprints):
# each with what it uses and produces, its roles (leads and their helpers), checks,
# completion conditions, the Haskap gates around it and its own steps only (a loop
# blueprint's steps are its loop states), plus its category, summary, best_for, limits
# and differs (with the other workflow's name) from categories
# (blueprints.library_categories() when None).
# Returns: the list of cards, marked "component" and "blueprint".
# Errors: through stack.compile_stack and the catalogue (not caught).
def components_library(categories: list[dict] | None = None) -> list[dict]:
    from harness.catalog import agent_settings
    from harness.workflow import blueprints as bp
    from harness.workflow import presentation, stack, v4

    cat = cat_mod.catalog()
    words = {t["id"]: {**t, "category": c["id"]}
             for c in (bp.library_categories() if categories is None else categories)
             for t in c["workflows"]}
    out = []
    for b in bp.blueprints().values():
        if b.id in bp.PARTS:
            continue            # a part of a workflow: shown as its option or Haskap's
        card = bp.library_card(b)
        said = words.get(b.id) or {"category": "", "summary": b.purpose,
                                   "best_for": b.useful_when, "limits": "", "differs": None}
        differs = said["differs"] and {**said["differs"],
                                       "from_name": bp.blueprints()[said["differs"]["from"]].name}
        ids = bp.context_of(b.id)
        t = stack.compile_stack(ids).team
        profs = [cat.profile(m.profile) for m in t.members]
        n = t.builders.get("default", 1) if t.workflow == "build" else 0
        leads = v4.team_variants({"variants": t.variants})
        flow = presentation.steps(t, profs, n, leads)
        own = set(b.steps)

        # Returns the step entries (recursively) that are this blueprint's own steps, with gate
        # steps prefixed "Haskap: ".
        def mine(entries, own=own):
            kept = []
            for e in entries:
                if e.get("steps"):
                    inner = mine(e["steps"])
                    if inner:
                        kept.append({**e, "steps": inner})
                elif e["id"] in own:
                    text = e["text"]
                    if e["id"] in bp.GATES:
                        text = "Haskap: " + text[:1].lower() + text[1:]
                    kept.append({**e, "text": text})
            return kept

        team = []
        # Its own roles, then those its options bring (bp.OPTIONS), each named with its option.
        for opt, rs in [("", card["roles"])] + [
                (o["label"] + (f": {c['label']}" if o.get("choices") else ""),
                 bp.library_card(bp.blueprint(c["part"]))["roles"])
                for o in bp.OPTIONS.get(b.id, ()) for c in (o.get("choices") or (o,))]:
            for r in rs:
                if opt and any(m["profile"] == r["profile"] and m["lead"] == r["lead"]
                               for m in team):
                    continue
                selected = r["lead"] or r["profile"]
                team.append({"profile": r["profile"], "name": r["name"], "lead": r["lead"],
                             "part": "required", "purpose": r["responsibility"],
                             "runs": cat.profile(r["profile"]).runs,
                             "sometimes": bool(r["conditional"]) or bool(opt),
                             "parameters": dict(r["parameters"]),
                             "agent_settings": agent_settings.workflow_view(
                                 selected, r["parameters"]),
                             **({"option": opt} if opt else {})})
                for h in r["helpers"]:
                    team.append({"profile": h["profile"], "name": h["name"], "lead": "",
                                 "part": "helper", "purpose": h["responsibility"],
                                 "runs": f"Asked by the {r['name']}; at least {h['min']} "
                                         f"contribution{'s' if h['min'] != 1 else ''} required.",
                                 "sometimes": bool(opt), "helper_of": r["profile"],
                                 "min": h["min"],
                                 "agent_settings": agent_settings.profile_view(h["profile"]),
                                 **({"option": opt} if opt else {})})
        out.append({
            **card, "component": True, "blueprint": True,
            "workflow": t.workflow if len(b.workflows) == 1 else "either",
            # A report of Plan a change alone runs as Research from sources
            # (blueprints.report_now): the card says so.
            "outcome": (REPORT_ALONE if b.id in bp.REPORT_ONLY else
                        COMPONENT_OUTCOME[tuple(b.workflows)] if b.loop is None else
                        COMPONENT_OUTCOME[("loop", "change" if any(
                            p.artifact == "candidate" for p in b.outputs) else "report")]),
            "stage": bp._stage_word(b), "category": said["category"],
            "summary": said["summary"], "best_for": said["best_for"],
            "limits": said["limits"], "differs": differs,
            "preview_stack": [b.id], "own_steps": sorted(own),
            "team": team,
            "team_summary": ", ".join(x["name"] + (f" (with {x['option']})" if x.get("option")
                                                   else " (helper, required)"
                                                   if x["part"] == "helper" else "")
                                      for x in team) + ".",
            "optional": [], "builders": dict(b.builders),
            "steps": (mine(flow["steps"]) if b.loop is None else
                      [{"id": x["id"], "text": x["words"], "when": x["when"] or None}
                       for x in card["loop"]["states"]]),
            "rounds": flow["rounds"] if "rounds" in own else "",
            "in_context": []})
    return out
