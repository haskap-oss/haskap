# dev/tools/catalogue.py
# Purpose: Generates docs/catalogue.md from the agent catalog and workflow blueprints, or checks it is current.
# Used by: run directly; no importer or Makefile target.
#
#     .venv/bin/python scripts/catalogue.py           # rewrite the file
#     .venv/bin/python scripts/catalogue.py --check   # exit 1 if it is out of date
#
# The page is generated so it cannot drift from what the validator and engine
# read; tests/providers/test_catalog.py runs the check.

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from harness import catalog
from harness.catalog.enforcement import (
    AUTHORITY,
    ENVIRONMENTS,
    PERMISSIONS,
    TOOLS,
)

OUT = ROOT / "docs" / "catalogue.md"


# Returns: The text of docs/catalogue.md: the workflow table, the shared gates,
#   the loop workflows and their hand-offs, every agent profile and every
#   variant, read from the built-in catalog, the blueprints and
#   config/pipeline.yaml (for which stages have their own spending threshold).
#   Writes nothing.
def render() -> str:
    cat = catalog.load([catalog.BUILTIN])
    lines = ["# Agent and workflow catalogue", "",
             "Generated from `harness/catalog/` by `scripts/catalogue.py`; do not edit by hand.",
             ("Each agent's restrictions come from the code that enforces them, and each says "
              "whether anything enforces it."), "", "## Workflows (workflow blueprints)", "",
             ("Each workflow (a workflow blueprint) is its own piece of work, with what it uses "
              "and produces, who does it, what it checks and when it is complete "
              "(`harness/catalog/blueprints/`, `harness/workflow/blueprints.py`). The Task "
              "Planner composes blueprints into one plan; each output feeds the later "
              "blueprints and Haskap gates that use it, and the plan runs in the order that "
              "work depends on. Every role of a chosen blueprint takes part; a delegated "
              "blueprint requires its helpers' contributions, which Haskap checks from the "
              "delegation records and the final checks require. The categories are the "
              "Workflows page's (`harness/catalog/library.yaml`): they group the workflows for "
              "reading and do not limit which of them a plan combines."), ""]
    from harness.workflow import blueprints as bp

    categories = bp.library_categories()
    lines += [f"- **{c['title']}**: {c['blurb']}" for c in categories] + [""]
    lines += ["| Category | Workflow | Uses | Produces | Roles | Needs | Not with |",
              "|---|---|---|---|---|---|---|"]
    bps = bp.blueprints()
    category_of = {t["id"]: c["title"] for c in categories for t in c["workflows"]}
    # A part of a workflow (bp.PARTS) is listed after the workflows as the option it is, or
    # as Haskap's independent reviews.
    for pid, wf in bp.PARTS.items():
        o = next((x for x in bp.OPTIONS.get(wf, ()) if pid in bp.option_parts(x)
                  or any(pid in (c.get("legacy") or ()) for c in x.get("choices") or ())), None)
        category_of.setdefault(pid, f"{bps[wf].name}: option {o['label']}" if o and wf in bps
                               else "Haskap: in every change")
    listed = [t["id"] for c in categories for t in c["workflows"]]
    for b in [bps[x] for x in listed] + [b for b in bps.values() if b.id not in listed]:
        roles = []
        for r in b.roles:
            who = cat.variant(r.lead).name if r.lead else cat.profile(r.profile).name
            if r.helpers:
                who += " with " + ", ".join(f"{h.min}+ {h.profile.replace('-', ' ')}"
                                            for h in r.helpers) + " (required)"
            roles.append(who)
        uses = ", ".join(bp.ARTIFACTS[p.artifact][0] + (" (if any)" if p.optional else "")
                         for p in b.inputs)
        makes = ", ".join(bp.ARTIFACTS[p.artifact][0] for p in b.outputs)
        needs = "; ".join(" or ".join(bps[x].name for x in g) for g in b.requires) or "nothing"
        excl = ", ".join(bps[x].name for x in b.excludes) or "nothing"
        lines.append(f"| {category_of.get(b.id, '')} | **{b.name}** `{b.ref}` | {uses} | {makes} "
                     f"| {'; '.join(roles)} "
                     f"| {needs} | {excl} |")
    lines += ["", "### Haskap's shared gates", "",
              ("Part of every run of their kind, never a workflow's own stages: they are "
               "shown on a workflow's boundary and once in a stacked plan."), ""]
    kinds = {"build": "change", "investigate": "report", "loop": "loop"}
    lines += [f"- **{g['label']}** ({' or '.join(kinds[w] for w in g['workflows'])}): {g['does']}"
              for g in bp.GATES.values()]
    from harness.workflow import loop_words as loop_graph

    lines += ["", "### Loop workflows", "",
              ("A loop workflow is a state machine Haskap runs from its records "
               "(`harness/loop`): each state is one agent call, one Haskap check or "
               "measurement, a selection or a verdict, and each transition's condition is "
               "decided by Haskap, never by an agent's own words. Every cycle is bounded; "
               "the bounds below are the defaults a definition may lower. Where a loop drew on "
               "published ideas, they are recorded below."), ""]
    for b in bps.values():
        if b.loop is None:
            continue
        card = bp.loop_card(b)
        st = loop_graph.structure(b)
        ends = sorted({x[6] for x in st["states"] if x[1] == "end"})
        lines += [f"#### {b.name} `{b.ref}`", "",
                  (f"- **States:** {len(b.loop.states)} ({len(st['edges'])} transitions), "
                   f"starting at `{b.loop.start}`; structure sha256 `{st['sha256'][:12]}`."),
                  "- **Bounds:** " + ", ".join(card["bounds"]) + ".",
                  "- **Complete when:** " + "; ".join(card["success"]) + ".",
                  "- **Ends:** " + "; ".join(f"{(b.outcome_titles.get(k) or k.replace('_', ' ')).lower()}"
                                             f": {b.outcomes[k].rstrip('.')}"
                                             for k in ends) + "."]
        if b.informed_by:
            lines.append("- **Informed by:** " + " ".join(f"{x}" for x in b.informed_by))
        lines.append("")
    from harness.loop import handoff

    lines += ["", "### Loops in one run: hand-offs", "",
              ("Several workflows compose into one run only where one hands its work to the "
               "next (`harness/loop/handoff.py`). The later loop starts from the actual artifact "
               "it is handed, recorded before it starts (`loop_handoff`), with the task's "
               "requirements, constraints and the evidence about that artifact carried; every "
               "version it makes is verified afresh, and the shared reviews, browser checks and "
               "final checks run once, on the final candidate. It goes on only when the earlier "
               "one completed with a verified artifact; any other outcome ends the run with "
               "that outcome, saying what did not start. Each loop runs under its own bounds "
               "and the whole run's."), ""]
    for (consumer, art), c in handoff.CONTRACTS.items():
        lines.append(f"- **{' or '.join(bps[x].name for x in c['from'])} → {bps[consumer].name}**: "
                     f"{bp.ARTIFACTS[art][0].lower()} ({handoff.type_of(art)}), into its "
                     f"`{c['into']}` state: {c['how']}.")
    for (a, b), kept in handoff.KEEPS.items():
        lines.append(f"- {bps[b].name} after {bps[a].name} keeps its "
                     f"{' and '.join('fixed evaluator' if k == 'evaluator' else k for k in kept)} "
                     "as a required check: Haskap re-measures every version it judges with the "
                     "pristine evaluator and its correctness tests, and a version that misses the "
                     f"target {bps[a].name} reached is not verified and goes back.")
    lines.append("- Plan a change with Use helpers hands its plan on only when its "
                 "Lead Researcher's plan rests on a helper's finding (its delegation condition); "
                 "otherwise nothing after it starts.")
    lines.append("- Plan a change alone in a new plan runs as Research from sources.")
    for (a, b), why in handoff.NOT_CARRIED.items():
        lines.append(f"- Refused: {bps[a].name} → {bps[b].name}: {why}.")
    for loop, why in handoff.NO_PLAN.items():
        if loop in bps:
            lines.append(f"- Refused: Plan a change (or its delegated form) → "
                         f"{bps[loop].name}: {why}.")
    lines.append("- Any other two loops in one plan are refused before Start, with the reason.")
    import yaml

    shipped = yaml.safe_load((ROOT / "config" / "pipeline.yaml").read_text()) or {}
    staged = set((shipped.get("budget") or {}).get("stage_usd") or {})
    lines += ["", "## Agents", ""]
    for p in sorted(cat.profiles.values(), key=lambda x: (catalog.CLASSES.index(x.agent_class), x.name)):
        d = p.describe()
        lines += [f"### {p.name} `{p.ref}`", "",
                  f"{p.purpose} *Class:* {p.agent_class}. *Useful when:* {p.useful_when}", "",
                  f"- **Runs:** {p.runs}",
                  f"- **Reads:** {', '.join(p.reads)}. **Changes:** {p.changes}",
                  f"- **Output:** {p.outputs.produces} (`{p.outputs.schema_name}`)",
                  f"- **Tools:** {'; '.join(TOOLS[t].rstrip('.') for t in p.tools)}.",
                  f"- **Web:** {d['web']}",
                  f"- **Environment:** {ENVIRONMENTS[p.exec.environment]}",
                  f"- **Model:** needs {', '.join(n.replace('_', ' ') for n in p.model.needs) or 'nothing particular'}; "
                  + ("the models saved in its Agent profile, routed per candidate to the first whose "
                     "family did not write the candidate."
                     if p.model.routed else
                     "the model saved in its Agent profile; nothing is chosen for it."),
                  f"- **Asks for:** {'; '.join(PERMISSIONS[x].rstrip('.').lower() for x in p.permissions)}.",
                  f"- **Authority:** {p.authority.detail} ({AUTHORITY[p.authority.kind]})",
                  "- **Spending:** " + (f"its own stage threshold, {int(p.limits.share_of_run * 100)}% "
                                        "of the run threshold, which adding it does not raise."
                                        if p.limits.share_of_run else
                                        f"the `{p.limits.stage}` threshold the plan sets."
                                        if p.limits.stage in staged else
                                        "the run's threshold (its stage has none of its own).")
                  + (f" {p.limits.shared}" if p.limits.shared else ""),
                  f"- **Stops at:** {', '.join(p.stops)}. **If it fails:** {p.retry}",
                  "- **Needs on the host:** " + (", ".join(sorted(p.exec.host_needs)) or "nothing beyond Haskap"),
                  "- **Restrictions:**"]
        for r in d["restrictions"]:
            lines.append(f"  - {r['what']} "
                         + (f"*Enforced by {r['by']}.*" if r["enforced"] else "*Not enforced.*"))
        lines.append("")
    if cat.variants:
        lines += ["## Variants", "",
                  ("A variant runs in place of one of its base agents when a team chooses it "
                   "(`variants` in the run's parameters). It keeps the base's tools, "
                   "permissions, environment, model slots, output, authority and restrictions, "
                   "and adds the instructions below to the base's. A team without variants "
                   "runs its agents as they are."), ""]
    for v in sorted(cat.variants.values(), key=lambda x: x.name):
        bases = [cat.profile(b) for b in v.variant_of]
        lines += [f"### {v.name} `{v.ref}`", "",
                  f"{v.purpose} *Useful when:* {v.useful_when}", "",
                  "- **Runs in place of:** "
                  + ", ".join(f"{b.name} (`{b.ref}`)" for b in bases) + ".",
                  f"- **Runs:** {v.runs}",
                  "- **Requires:** " + ("; ".join(
                      {"delegation": "delegation on for the run: it works through helpers"}[r]
                      for r in v.requires) or "nothing beyond its base") + ".",
                  f"- **Authority:** {bases[0].authority.detail} {v.authority_note}".rstrip(),
                  "- **Adds to its instructions:**", "", "```text",
                  v.instructions.strip(), "```", ""]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    text = render()
    if "--check" in sys.argv:
        sys.exit(0 if OUT.exists() and OUT.read_text() == text else 1)
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}")
