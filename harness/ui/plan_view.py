# harness/ui/plan_view.py
# Purpose: The Proposed plan in words: the steps a resolved definition runs, the resources it
#   is given, and the plan a person sends with Adjust plan, checked; whether a spending or
#   request-limit approval carries over to the revised plan.
# Used by: harness.ui.server (workflow_check, change_task, start_run).
#
# The steps are generated from the definition the run executes (harness.workflow.presentation
# over definition.steps_of(), and each loop blueprint's own states), never from a list of their
# own; Haskap's gates are said once, in one line. Nothing here chooses or authorizes anything:
# carry_over only says whether an approval the person gave on the earlier version of the task
# still covers the revised one (no new paid route, the same or a lower amount, and an
# adjustment that did not ask about spending).

from __future__ import annotations

import math
import re
from typing import Any

from harness.ui.words import tr, tr_n

# The step ids that are Haskap's own (its gates) or an agent it runs only at the edges of a run
# (the escalation summary): said in the one "Haskap adds" line, not as steps.
EDGE_STEPS = frozenset({"escalate", "rounds", "loop"})
# The longest step or condition sentence the card shows (the full text is in Plan details).
MAX_WORDS = 170
# A sentence longer than this is cut at its first ", " after 60 characters.
LONG = 120


# Haskap's CAD check in a plan's checks line (harness.cad.check, the loop engine's "cad" check),
#   said "the CAD check of each candidate (its source run again, exported, measured)".
CAD_CHECK = "cad-check"


# Returns: The Proposed plan's words for agent steps (harness.workflow.composed steps), one line
#   each with its rules: "<agent>: <assignment>"; a review "<agent> reviews step N (<agent>):
#   <assignment> Sends it back at most n times."; a step run alongside another "At the same
#   time as step N."; a repeat "Repeats until <condition>, at most n more times."; a condition
#   in "when".
def _agent_step_words(steps: list[dict]) -> list[dict]:
    from harness.workflow import composed

    num = {s.get("id"): i for i, s in enumerate(steps, 1)}
    by_id = {s.get("id"): s for s in steps}
    out = []
    for s in steps:
        who = str(s.get("agent_name") or s.get("agent") or s.get("id"))
        what = _short(s.get("assignment") or s.get("label") or "", colon=True)
        rules = []
        if s.get("mode") == "review":
            of = by_id.get(s.get("of")) or {}
            n = int(s.get("revisions") or 0)
            step, agent = num.get(s.get("of"), "?"), of.get("agent_name")
            if agent:
                text = tr("{who} reviews step {step} ({agent}): {what}", who=who, step=step,
                          agent=agent, what=what) if what else \
                    tr("{who} reviews step {step} ({agent}).", who=who, step=step, agent=agent)
            else:
                text = tr("{who} reviews step {step}: {what}", who=who, step=step, what=what) \
                    if what else tr("{who} reviews step {step}.", who=who, step=step)
            if n:
                rules.append(tr_n(n, "Sends it back at most {n} time.",
                                  "Sends it back at most {n} times."))
        else:
            text = tr("{who}: {what}", who=who, what=what) if what else who
        if s.get("with") in num:
            rules.append(tr("At the same time as step {step}.", step=num[s["with"]]))
        rep = s.get("repeat") if isinstance(s.get("repeat"), dict) else None
        if rep and rep.get("until"):
            cond = composed.CONDITIONS.get(str(rep["until"]), str(rep["until"]))
            cond = cond.removeprefix("When ")
            n = int(rep.get("max") or 1)
            back = rep.get("from") if rep.get("from") in num and rep.get("from") != s.get("id") else ""
            cond = cond[:1].lower() + cond[1:]
            rules.append(
                tr_n(n, "Repeats from step {step} until {condition}, at most {n} more time.",
                     "Repeats from step {step} until {condition}, at most {n} more times.",
                     step=num[back], condition=cond) if back else
                tr_n(n, "Repeats until {condition}, at most {n} more time.",
                     "Repeats until {condition}, at most {n} more times.", condition=cond))
        out.append({"id": f"{composed.COMPONENT}:{s.get('id')}",
                    "text": " ".join([text, *rules]),
                    "when": composed.CONDITIONS.get(str(s.get("when") or ""), "")})
    return out


# Returns: The first sentence of text (to its first "; " or ": " too), at most MAX_WORDS
#   characters, cut at a word with "…" when longer.
def _short(text: str, *, colon: bool = False) -> str:
    t = " ".join(str(text or "").split())
    m = re.search(r"(?<=[a-z0-9)'\"])\.\s", t)
    if m:
        t = t[:m.start() + 1]
    for sep in (";",) + ((":",) if colon else ()):
        i = t.find(sep + " ")
        if i > 0:
            t = t[:i] + "."
    cut = t.find(", ", 60)
    if len(t) > LONG and 0 < cut < LONG:
        # A long sentence ends at its first clause boundary after its opening words.
        t = t[:cut].rstrip(",;:") + "."
    if len(t) > MAX_WORDS:
        t = t[:MAX_WORDS - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return t


# Returns: The entries of presentation.steps (nested "Each round:" lists flattened), in order.
def _flat(entries: list[dict]) -> list[dict]:
    out = []
    for e in entries:
        if e.get("steps"):
            out += _flat(e["steps"])
        else:
            out.append(e)
    return out


# Returns: The steps a resolved definition (or its parameters) runs, for the Proposed plan:
#   {"steps": [{"id", "text", "when"}], "checks": "Haskap adds: ..."}; the agents' steps in run
#   order, each a short sentence, a conditional one with its condition; Haskap's gates in the
#   one checks line. {"steps": [], "checks": ""} when the stack cannot be read.
def steps(definition: dict | None) -> dict:
    definition = definition if isinstance(definition, dict) else {}
    params = definition.get("parameters")
    params = params if isinstance(params, dict) else definition
    ids = [str(x) for x in params.get("stack") or [] if isinstance(x, str)]
    defined = [str(s.get("id")) for s in definition.get("steps") or [] if isinstance(s, dict)]
    try:
        return _steps(params, ids, defined)
    except Exception:  # noqa: BLE001 - words for a page; Plan details still has the team
        return {"steps": [], "checks": ""}


# Returns: steps() for parameters params with stack ids and the definition's step ids
#   (errors pass through).
def _steps(params: dict, ids: list[str], defined: list[str]) -> dict:
    from harness import catalog as cat_mod
    from harness.workflow import blueprints as bp
    from harness.workflow import presentation, stack, v4

    if not ids:
        return {"steps": [], "checks": ""}
    from harness.workflow import composed

    agent_steps = composed.steps_of(params)
    compiled = stack.compile_stack(ids, agent_steps or None)
    if not compiled.ok:
        return {"steps": [], "checks": ""}
    t = compiled.team
    cat = cat_mod.catalog()
    profs = [cat.profile(m.profile) for m in t.members]
    n = int(params.get("builders") or t.builders.get("default", 1)) if t.workflow == "build" else 0
    variants = v4.team_variants(params)
    flow = _flat(presentation.steps(t, profs, n, variants)["steps"])
    names = {p.role: variants[p.id].name if p.id in variants else p.name for p in profs}
    out: list[dict] = []
    gates: list[str] = []
    sometimes: set[str] = set()
    for e in flow:
        sid = e.get("id") or ""
        if sid in bp.GATES:
            gates.append(sid)
            if e.get("when") and sid == "deps":
                sometimes.add(sid)
            continue
        if sid in EDGE_STEPS:
            continue
        out.append({"id": sid, "text": _short(e.get("text")), "when": _short(e.get("when") or "",
                                                                              colon=True)})
    if t.workflow == "loop":
        # A loop stack: each loop blueprint's own agent states, and the steps of the other
        # blueprints in it (an independent review), in the stack's order.
        out = []
        for bid in compiled.components:
            if bid == composed.COMPONENT and agent_steps:
                # Agent steps: each step by its agent, and Haskap's own steps in the machine
                # (the CAD check after a step that makes a CAD model) in the checks line.
                out += _agent_step_words(agent_steps)
                if any(st.get("action") == "check" and st.get("check") == "cad"
                       for st in composed.machine(agent_steps)["states"].values()):
                    gates.append(CAD_CHECK)
                continue
            b = bp.blueprints().get(bid)
            if b is None:
                continue
            if b.loop is not None:
                for st in bp.loop_card(b)["states"]:
                    if st["words"].startswith("Haskap: ") or st["action"] == "end":
                        continue
                    who, _, what = st["words"].partition(": ")
                    out.append({"id": f"{bid}:{st['id']}", "when": "",
                                "text": tr("{who}: {what}", who=who,
                                           what=_short(what, colon=True)) if what
                                else _short(who)})
            else:
                # Its agents' steps; the coordinator's feedback for another round belongs
                # to build rounds, which a loop does not have.
                for sid in b.steps:
                    if sid in bp.GATES or sid in EDGE_STEPS or sid == "decide" \
                            or sid not in presentation.BUILD_STEPS:
                        continue
                    e = presentation._entry(presentation.BUILD_STEPS, sid, max(n, 1), names)
                    out.append({"id": sid, "text": _short(e["text"]),
                                "when": _short(e.get("when") or "", colon=True)})
    seen, kept = set(), []
    for s in out:
        if s["text"] and s["text"] not in seen:
            seen.add(s["text"])
            kept.append(s)
    gates += [g for g in defined if g in bp.GATES and g not in gates]
    if CAD_CHECK in gates:
        # Right after the task check: it runs on every candidate, before any review.
        rest = [g for g in gates if g != CAD_CHECK]
        gates = [*rest[:1], CAD_CHECK, *rest[1:]]
    labels = []
    for g in dict.fromkeys(gates):
        if g == CAD_CHECK:
            labels.append(tr("the CAD check of each candidate (its source run again, exported, "
                             "measured)"))
            continue
        label = bp.GATES[g]["label"][:1].lower() + bp.GATES[g]["label"][1:]
        labels.append(tr("{check} when needed", check=label) if g in sometimes else label)
    checks = tr("Haskap adds: {checks}.", checks=", ".join(labels)) if labels else ""
    return {"steps": kept, "checks": checks}


# Returns: What shows each acceptance criterion of a CAD plan (a definition whose agent steps
#   write CAD source), in one sentence for the plan card: the criteria Haskap's CAD check
#   measures (their words take a form harness.cad.criteria reads), those the CAD Reviewer
#   judges in 3D (records:cad_review, and those stated for the CAD check in words it cannot
#   read, said so: harness.cad.check.unread; the person's on Approve in a plan without a CAD
#   review) and the rest; "" for any other plan or no ticket.
def cad_evidence(definition: dict | None, ticket) -> str:
    from harness.cad import check as cad_check
    from harness.cad import criteria as cad_criteria
    from harness.decide.completeness import criteria_of
    from harness.workflow import artifacts, composed

    params = (definition or {}).get("parameters") if isinstance(definition, dict) else None
    steps = composed.steps_of(params if isinstance(params, dict) else {})
    if ticket is None or not any("cad" in artifacts.checks_for([s]) for s in steps):
        return ""
    unread = cad_check.unread(ticket)
    # Without a CAD review in the plan, the person judges those on Approve (criteria_plan.for_plan).
    looked = any(s.get("mode") == "review" and s.get("cad_view") for s in steps)
    judged = {str(c.id).upper() for c in getattr(ticket, "criteria_checks", ()) or ()
              if c.verify_by == "records:cad_review"} | (set(unread) if looked else set())
    measured, reviewer, rest = [], [], []
    for c in criteria_of(ticket)[0]:
        if c.id in judged or c.id not in unread:
            (reviewer if c.id in judged else measured if cad_criteria.parse(c.text)
             else rest).append(c.id)
    ids = ", ".join(unread)
    unread_words = tr_n(
        len(unread), "{ids} was to be shown by Haskap's CAD check, but its words take no form "
        "the check reads, so the CAD Reviewer judges it instead.", "{ids} were to be shown by "
        "Haskap's CAD check, but their words take no form the check reads, so the CAD Reviewer "
        "judges them instead.", ids=ids) if looked else tr_n(
        len(unread), "{ids} was to be shown by Haskap's CAD check, but its words take no form "
        "the check reads, so you judge it on Approve instead.", "{ids} were to be shown by "
        "Haskap's CAD check, but their words take no form the check reads, so you judge them on "
        "Approve instead.", ids=ids)
    parts = [tr("Haskap's CAD check measures {ids}.", ids=", ".join(measured)) if measured else
             tr("Haskap's CAD check measures none of the criteria as worded."),
             *([tr("The CAD Reviewer judges {ids} in 3D (reviewer-judged).",
                   ids=", ".join(reviewer))] if reviewer else []),
             *([unread_words] if unread else []),
             *([tr("Tests or reviews show {ids}.", ids=", ".join(rest))] if rest else [])]
    return " ".join(parts)


# Returns: The paid API routes a definition can use, as sorted (route, model) pairs: each
#   agent's paid primary and paid backups and paid web search (chain.routing_summary).
def paid_routes(definition: dict | None) -> list[tuple[str, str]]:
    from harness.agents import chain

    try:
        r = chain.routing_summary(definition)
    except Exception:  # noqa: BLE001 - a team that cannot be read has no route to approve
        return []
    rows = [*(r.get("api_assigned") or []), *(r.get("possible_api_routes") or [])]
    return sorted({(str(x.get("route") or ""), str(x.get("model") or "")) for x in rows})


# Returns: The Resources of the Proposed plan: {"requests": {"limit", "expected",
#   "approve_above", "asked"} or None, "billing": "api" | "subscriptions", "search": one line or
#   ""}, from the request-limit info and the team view (routing, search) of the check.
def resources(info: dict | None, team: dict | None) -> dict:
    team = team or {}
    routing = team.get("routing") or {}
    req = None
    if isinstance(info, dict) and isinstance(info.get("limit"), int):
        req = {k: info.get(k) for k in ("limit", "expected", "approve_above", "asked")}
    return {"requests": req,
            "billing": "api" if routing.get("requires_allowance") else "subscriptions",
            "search": search_line(team.get("search"))}


# Returns: One line for the plan's web search: "Web search: on, <connection line>" when an
#   agent may search in this run, "Web search: needed" when the task requires it, else "".
def search_line(search: dict | None) -> str:
    s = search or {}
    pol = s.get("policy") or {}
    on = bool(pol.get("global")) and pol.get("mode") != "disable" \
        and any(a.get("search") for a in pol.get("agents") or [])
    if not pol and s.get("agents"):
        on = not s.get("off")
    if on:
        line = str((s.get("connection") or {}).get("line") or "").strip()
        return tr("Web search: on. {line}", line=line) if line else tr("Web search: on.")
    if s.get("required"):
        return tr("Web search: needed for this task.")
    return ""


# ------------------------------------------------------------------ Adjust plan

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$")
# What a change request asks about money: then an approval to spend is asked again.
_SPENDING = re.compile(r"\$|\busd\b|dollar|\bspend|\bpaid\b|\bpay\b|\bcost|\bprice|billing|"
                       r"api key|\bapi\b", re.IGNORECASE)


# Returns: Whether text (the person's adjustment) asks about spending or paid routes.
def asks_spending(text: str) -> bool:
    return bool(_SPENDING.search(str(text or "")))


# Returns: The plan a change request sent (Adjust plan) as Haskap keeps it: only known keys, of
#   the right types and sizes: {"stack" [ids], "builders", "search_mode", "request_limit",
#   "request_limit_approved", "run_usd", "allowance_approved", "paid_routes" [{route, model}],
#   "edited_agents" [ids], "custom_workflow"} plus "asked_spending" from text. None when raw is
#   not a dict (no plan sent).
def clean_plan(raw: Any, text: str = "") -> dict | None:
    if not isinstance(raw, dict):
        return None

    def ids(xs, most):
        return [str(x) for x in (xs if isinstance(xs, list) else [])
                if isinstance(x, str) and _ID.match(x)][:most]

    def whole(x, lo, hi):
        return x if isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi else None

    usd = raw.get("run_usd")
    usd = float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) \
        and math.isfinite(usd) and 0 < usd <= 1_000_000 else None
    routes = []
    for r in raw.get("paid_routes") if isinstance(raw.get("paid_routes"), list) else []:
        if isinstance(r, dict) and all(isinstance(r.get(k), str) and 0 < len(r[k]) <= 120
                                       and r[k].isprintable() for k in ("route", "model")):
            routes.append({"route": r["route"], "model": r["model"]})
    out = {"stack": ids(raw.get("stack"), 12),
           "builders": whole(raw.get("builders"), 0, 8) or 0,
           "search_mode": raw.get("search_mode") if raw.get("search_mode") in (
               "profile", "enable", "disable") else "",
           "request_limit": whole(raw.get("request_limit"), 1, 10000),
           "request_limit_approved": raw.get("request_limit_approved") is True,
           "run_usd": usd,
           "allowance_approved": raw.get("allowance_approved") is True and usd is not None,
           "paid_routes": routes[:40],
           "edited_agents": ids(raw.get("edited_agents"), 40),
           "asked_spending": asks_spending(text)}
    cw = raw.get("custom_workflow")
    if isinstance(cw, str) and _ID.match(cw):
        out["custom_workflow"] = cw
    return out


# Returns: Whether the approvals of the version before the latest change carry over to a
#   revised plan whose resolved definition is `definition`: {"spending": bool, "requests":
#   bool, "from_sha256", "why"}. Both need a plan recorded with that change; spending needs
#   it approved there, an amount now at most that amount, every paid route now among those
#   then, and an adjustment that did not ask about spending; requests need a larger request
#   limit approved there, the same paid-route rule, and a limit now at most that limit.
def carry_over(session, definition: dict | None, *, request_limit: int | None = None) -> dict:
    versions = list(getattr(session, "ticket_versions", None) or [])
    last = versions[-1] if versions else {}
    plan = last.get("plan_state") if isinstance(last.get("plan_state"), dict) else {}
    out = {"spending": False, "requests": False, "from_sha256": str(last.get("sha256") or ""),
           "why": ""}
    if not plan:
        out["why"] = "no plan was recorded with the change"
        return out
    then = {(r.get("route"), r.get("model")) for r in plan.get("paid_routes") or []}
    now = set(paid_routes(definition))
    new_routes = sorted(now - then)
    params = (definition or {}).get("parameters") or {}
    usd = params.get("run_usd") if params.get("allowance_approved") else None
    if plan.get("asked_spending"):
        out["why"] = "the change asked about spending"
    elif new_routes:
        out["why"] = "the revised plan uses another paid route (" + ", ".join(
            f"{m} on {r}" for r, m in new_routes) + ")"
    else:
        if plan.get("allowance_approved") and isinstance(usd, (int, float)) \
                and plan.get("run_usd") and float(usd) <= float(plan["run_usd"]):
            out["spending"] = True
        elif plan.get("allowance_approved"):
            out["why"] = "the amount is higher than the one approved"
        lim = plan.get("request_limit")
        if plan.get("request_limit_approved") and isinstance(lim, int) and (
                request_limit is None or request_limit <= lim):
            out["requests"] = True
    return out


# Returns: The workflow of a definition (or parameters) in words: Haskap's own workflow made
#   agent by agent by its name, the person's own workflow as "My workflow: <name>", else its
#   workflows' names joined (stack.names: agent steps as "Your steps").
def workflow_words(definition: dict | None) -> str:
    from harness.workflow import builtin_workflows
    from harness.workflow import stack as stack_mod

    d = definition if isinstance(definition, dict) else {}
    params = d.get("parameters") if isinstance(d.get("parameters"), dict) else d
    own = builtin_workflows.of(params)
    if own is not None:
        return own["name"]
    cw = params.get("custom_workflow") if isinstance(params.get("custom_workflow"), dict) else {}
    if cw.get("name") and not cw.get("builtin"):
        return tr("My workflow: {name}", name=str(cw["name"]))
    shown = stack_mod.names(params)
    return ", ".join(shown.get(str(x), str(x)) for x in params.get("stack") or [])


# Returns: The record of a plan Start started (Session.started_plans): {"run_id", "at",
#   "workflow" (workflow_words), "steps" (how many), "requests" (the run's request limit),
#   "billing" ("api" or "subscriptions"), "run_usd" (the approved API spending limit, or
#   None), "search" (the plan's web search line)}, from the check Start made (checked:
#   workflow_check's answer), the limit the run was given and the name of the steps the
#   Haskap proposed (name; their definition does not carry it). A definition that
#   names its workflow (parameters.custom_workflow) is said by that name.
def started_record(run_id: str, checked: dict, limit: int | None, name: str = "") -> dict:
    from datetime import UTC, datetime

    definition = checked.get("definition") or {}
    params = definition.get("parameters") or {}
    plan = checked.get("plan") or {}
    info = checked.get("request_limit") or {}
    named = isinstance(params.get("custom_workflow"), dict)
    return {"run_id": run_id, "at": datetime.now(UTC).isoformat(),
            "workflow": ((not named and name) or workflow_words(definition))[:300],
            "steps": len(plan.get("steps") or []),
            "requests": limit if isinstance(limit, int) else info.get("limit"),
            "billing": plan.get("billing") or "subscriptions",
            "run_usd": params.get("run_usd") if params.get("allowance_approved") else None,
            "search": str(plan.get("search") or "")[:200]}
