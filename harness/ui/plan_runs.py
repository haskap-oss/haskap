# harness/ui/plan_runs.py
# Purpose: The conversation box's plan flow with Haskap (harness.haskap_agents): which
#   connection a new conversation with Haskap runs on, the Proposed plan's start form (its
#   catalog steps with their credit and whether each is installed, the workflow that runs it,
#   the connections every step works on, what it works on, the spending limit, the approval
#   mode, what must be done first: an install, a required sign-in with a vendor, an account a
#   step's task needs, the person's own confirmation for a dual-use entry) and Start, the one
#   way a page starts a run: it runs the plan on the LangGraph host
#   (harness.ui.host_runs.launch: `harness host run`, the same controls, the same run page and
#   decisions), and records the run on the conversation.
# Used by: harness.ui.agents_routes (the paths below, after the owner's session and the
#   same-site rule were checked); harness.ui.server (GET /api/planner's "catalog");
#   harness/ui/page/plan.js and page/new_planner.js; tests/ui/test_plan_on_host.py.
#
# The workflow a plan runs is the plan's own (workflow_of_plan: its steps in order, then
# Haskap's checks of what they made, then the person's decision as the approval mode decides;
# asking for changes runs the steps again with the note, at most host_runs.REVISIONS times),
# or the one Haskap made itself for this version of the plan, when the person chooses it.
# Both are shown with the plan (the start form's "workflows").
# Nothing here runs the old loop engine or a built-in workflow. Each step's task carries the
# text of the project memory facts the planner named for it (harness.memory), as they are when
# the run starts (a fact out of date by then is left out); "don't use memory for this run"
# gives none, and nothing is kept from that run.
#
# Where it runs and a second connection follow the rules of one entry's start
# (harness.ui.host_runs.start_form): a machine is offered when every step's entry can run there
# (`harness host run --machine`), and a second connection when a step's entry takes two, on
# another connection than the first that every such step works on (`--second-model`).
#
# GET  /api/agents/c/<planner id>/plan    the start form of its plan
# GET  /api/agents/c/<planner id>/plan?version=N
#                         an earlier version's card, one Haskap has replaced since
#                         (harness.haskap_agents.plan_versions): the same, read only (nothing
#                         starts from it, and what must be done before a start is left out)
# POST /api/agents/c/<planner id>/start {task_version, workflow ("plan" | "haskap"), model,
#                                        second_model, works_on, documents, compute, max_usd,
#                                        memory (false: don't use memory for this run),
#                                        protected ([the files, folders and patterns it may not
#                                        change]; not given: the project's last ones), request_id}
#                                                               starts its run (202 {run_id})
# POST /api/agents/c/<planner id>/protected {entries}
#                         which of entries match no file of its project (200 {"unmatched"})
# POST /api/agents/c/<planner id>/licence-forget {entry}
#                         the plan card's Forget on "Non-commercial use of <entry> confirmed for
#                         <project>": forgets the licence answer remembered for the project
#                         (harness.haskap_agents.licence_memory); Start then waits for Haskap to
#                         ask again (200 {"ok", "licence_remembered"})

from __future__ import annotations

import functools
import re
import threading
import time

from harness.entries import manifest as manifest_mod
from harness.record import library_inputs
from harness.runtime import once
from harness.ui import host_runs
from harness.ui.words import tr, tr_n

# How long git may take to say which files a project has, for the entries that match none.
LOOK_SECONDS = 30
# The longest name a path can have (PATH_MAX, here and on a Mac no longer).
PATH_BYTES = 4096
_PLAN = re.compile(r"^/api/agents/c/(planner-[0-9a-f]{16})/(plan|start|protected|licence-forget)$")


# Returns: Which connection a new conversation with Haskap runs on: {"connection" (a
#   "route/model" reference of a plan Haskap's agents run on, or ""), "why" (why not, or "")}.
#   selected is Haskap's profile's chosen model (GET /api/planner "selected": {route,
#   model}): on a plan its own client hosts the planner, on an API key, OpenRouter, a local
#   model's server or Kimi Code's membership key Codex through Haskap's proxy (Claude Code on
#   an Anthropic key: harness.haskap_agents.gateway);
#   "why" says when neither can (harness.haskap_agents.hosting.refusal), and then nothing is
#   sent.
def catalog_connection(selected) -> dict:
    from harness import providers
    from harness.haskap_agents import hosting

    if not isinstance(selected, dict) or not selected.get("route") or not selected.get("model"):
        return {"connection": "", "why": tr("Haskap has no model yet.")}
    route = str(selected["route"])
    model = providers.split(str(selected["model"]))[1] or str(selected["model"])
    ref = f"{route}/{model}"
    why = hosting.refusal(ref)
    return {"connection": "" if why else ref, "why": why}


# Returns: The host workflow (haskap-host/1) that runs a plan (harness.haskap_agents.planner.
#   plan_to_workflow: each step in order, then Haskap's checks of what they made, then the
#   person's decision as the approval mode decides; asking for changes runs the steps again, at
#   most host_runs.REVISIONS times). shared: the steps work in the run's copy of the project or
#   documents (else each in a folder of its own); code: a step makes a code change there (the
#   check then needs one); memory: {step number: the text of the project memory facts it names
#   (harness.memory.step_text)}, added to that step's task.
def workflow_of_plan(task: dict, plan: list[dict], *, shared: bool, code: bool,
                     memory: dict | None = None) -> dict:
    from harness.haskap_agents import planner

    return planner.plan_to_workflow(task, plan, shared=shared, code=code, memory=memory,
                                    revisions=host_runs.REVISIONS)


# Returns: The workflow Haskap made itself for planner conversation view ``v`` (its
#   propose_workflow, kept for the plan's version it was made for), or None when its plan runs
#   on the workflow built from its steps.
def own_workflow(v: dict) -> dict | None:
    wf = v.get("workflow")
    return wf if v.get("workflow_from") == "haskap" and isinstance(wf, dict) else None


# Returns: The Library items planner conversation view ``v`` holds for its next run (as
#   harness.record.library_inputs.brief keeps them).
def library_of(v: dict) -> list[dict]:
    return [dict(x) for x in v.get("library") or []
            if isinstance(x, dict) and library_inputs.ITEM_ID.match(str(x.get("id") or ""))]


# Returns: Why version ``version`` of the plan of conversation view ``v`` (a crew this Haskap
#   hosts) cannot start yet: the people whose yes it waits for, by the crew's "Changing the
#   plan" rule (harness.crews.runs.Runs.waiting_for); "" when it waits for no one.
def crew_yes_blocker(v: dict, version: int) -> str:
    from harness.crews import planning

    try:
        rec, node = planning.hosted(v)
    except Exception:  # noqa: BLE001 - Crews that cannot be read waits for no one
        return ""
    if rec is None:
        return ""
    waiting = node.runs.waiting_for(rec, version, node.place.my_id())
    if not waiting:
        return ""
    from harness.crews import rules as crew_rules

    rule = crew_rules.words_shown("plan_change", (rec.get("rules") or {}).get("plan_change",
                                                                         "affected"))
    return tr("Waiting for a yes from {names} (this crew's rule for approving a new plan: "
              "{rule}).", names=_and(waiting), rule=rule)


# Returns: This Haskap's person's id when conversation view ``v`` is a crew open here, else "".
def _crew_me(v: dict) -> str:
    from harness.crews import planning

    try:
        rec, node = planning.crew_of(v)
    except Exception:  # noqa: BLE001 - Crews that cannot be read: no crew
        return ""
    return node.place.my_id() if rec is not None else ""


# Returns: Whether this Haskap has entry ``eid`` installed, as it tells its crew (its catalog
#   card ``card`` when it cannot say).
def _crew_has(v: dict, eid: str, card: dict) -> bool:
    from harness.crews import planning

    try:
        _rec, node = planning.crew_of(v)
        can = planning._can(node) if node is not None else None
    except Exception:  # noqa: BLE001 - Crews that cannot be read: the catalog says
        can = None
    return bool(card.get("installed")) if can is None else eid in can


# Returns: Steps ``plan`` of conversation ``v`` with their custom entries as this Haskap has them. A
#   member's copy of a crew's plan names the host's (another entry may have that id here): one
#   whose version is here goes by its id here, any other is marked "elsewhere", its credit
#   saying that a teammate made it.
def _custom_here(v: dict, plan: list[dict]) -> list[dict]:
    from harness.crews import capabilities, planning

    if not any(str(s.get("entry") or "").startswith("custom-") for s in plan):
        return plan
    try:
        rec, node = planning.crew_of(v)
    except Exception:  # noqa: BLE001 - Crews that cannot be read: no crew
        return plan
    if rec is None or rec.get("role") != "member":
        return plan
    out = []
    for s in plan:
        if str(s.get("entry") or "").startswith("custom-"):
            owner = s.get("owner") if isinstance(s.get("owner"), dict) else {}
            mine = capabilities.here(owner.get("entry") or "")
            if mine:
                s = {**s, "entry": mine, "credit": None}
            else:
                c = dict(s.get("credit") or {})
                by = c.get("made_by") if isinstance(c.get("made_by"), dict) else {}
                if by.get("who") == "you":
                    c["made_by"] = {"who": "name", "name": node._name_in(rec, rec["host"])}
                s = {**s, "elsewhere": True, "credit": c}
        out.append(s)
    return out


# Returns: In a crew, what the plan card says of the steps waiting for an install
#   (harness.crews.planning): {"crew_waits": [...]} on the host, {"crew_mine": [step numbers]}
#   on a member's copy; {} otherwise.
def crew_installs(v: dict, plan: list[dict]) -> dict:
    from harness.crews import planning

    try:
        rec, node = planning.crew_of(v)
        if rec is None:
            return {}
        if rec.get("role") == "host":
            return {"crew_waits": planning.install_waits(rec, node, plan)}
        return {"crew_mine": planning.mine_to_install(rec, node, plan)}
    except Exception:  # noqa: BLE001 - Crews that cannot be read says nothing
        return {}


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else tr("{items} and {last}",
                                               items=", ".join(names[:-1]), last=names[-1])


# Returns: Why a plan cannot start while step entry ``name`` is not installed, in the person's
#   words: its install under way ("Installing Godogen… 40%. Start run waits for it."), waiting,
#   failed (its error), or not asked for (its size, and that its step offers Install).
def install_blocker(name: str, job: dict | None, size: dict) -> str:
    state = (job or {}).get("state")
    if state == "installing":
        pct = job.get("percent")
        return tr("Installing {name}… {percent}%. Start run waits for it.", name=name,
                  percent=pct) if pct is not None else \
            tr("Installing {name}…. Start run waits for it.", name=name)
    if state == "queued":
        return tr("Waiting to install {name}. Start run waits for it.", name=name)
    if state == "failed":
        said = str(job.get("error") or tr("{name} could not be installed.", name=name)).strip()
        return said + ("" if said.endswith(".") else ".") + " " + tr("Try again to start.")
    words = (size or {}).get("words") or tr("size not known")
    return tr("{name} isn't installed yet ({size}). Install it to start.",
              name=name, size=words)


# Returns: Whether the person's saved agent ``ref`` ({"id", "version"}), at that version, may
#   change files (its Edit files capability); False when it is gone.
def _saved_agent_edits(ref: dict) -> bool:
    from harness.host import saved_agents

    a = saved_agents.at_version(str(ref.get("id")), int(ref.get("version") or 0))
    return a is not None and saved_agents.EDITS in a.capabilities


# Returns: Whether Spread models chose plan step ``s``'s model: {"spread", "model_name"
#   (what its model is called, also of one the plan itself gave the step: planner.step_models;
#   "" on the run's model), "model_why" (Spread's reason)}.
def _spread_of(s: dict) -> dict:
    name = ""
    if s.get("model"):
        from harness.ui import step_details

        name = step_details.model_name(str(s["model"]))
    on = bool(s.get("spread"))
    return {"spread": on, "model_name": name,
            "model_why": str(s.get("model_why") or "") if on else ""}


# Returns: What the plan card says of the two agents that try step ``s`` of conversation view ``v`` at the
#   same time (harness.host.race): {"names" (each, with its model as far as is known now), "entry" (the
#   second's, "" for the step's own agent)}; plan_form adds "second" for another entry: {"entry", "name",
#   "installed", "size", "install"}.
def race_of_step(s: dict, v: dict) -> dict:
    from harness.haskap_agents import planner
    from harness.ui import race_view

    names: list[str] = []
    try:
        wf = planner.plan_to_workflow({"goal": ""}, [{**s, "uses": [], "route": "", "led_by": None}])
        node = next(n for n in wf["nodes"] if n.get("race") is not None)
        names = [x["name"] for x in race_view.planned(
            {**node, **({"model": str(s["model"])} if s.get("model") else {})}, str(v.get("connection") or ""))]
    except Exception:  # noqa: BLE001 - names that cannot be told are left out; the step is still said to race
        names = []
    return {"names": names, "entry": str((s.get("race") or {}).get("entry") or "")}


# Returns: (status, GET /api/agents/c/<id>/plan): {"conversation", "task_version", "title",
#   "goal", "steps": [{"n", "entry", "entry_point", "agent", "name", "does", "credit",
#   "installed", "install_command", "size" (its size once installed, harness.entries.sizes),
#   "install" (its install's job when one is queued, under way or failed:
#   harness.entries.install_queue), "needs_model", "code", "documents", "machine",
#   "machine_label", "needs", "needs_words", "asked" ([{"text", "said"}]: the standing requests
#   it follows), "route"? ({"name", "with" (the routes that run at the same time), "lead"? (the agent
#   whose team it is on)}), "leads"? (its agent leads the steps after it), "race"? (race_of_step),
#   "own_agents"? (own_agents' words), "spread",
#   "model_name", "model_why", "time" (how long it should take:
#   harness.host.step_time.expected, or null), "whole" (why a long one is not split), "places"? (on the first
#   step of a route, and on each other step: where it can run, harness.machines.beside.choices),
#   "placed_by" ("haskap", "you", "")}], "needs_model",
#   "connections": [{"ref", "route", "route_name", "model", "connection_name", "works",
#   "why"}] (works: every step that calls a model works on it), "second_connection" (whether a
#   step's entry takes a second connection), "second_connections" (the refs offered as the
#   second), "second_steps" (those entries' names), "compute" (compute_of_plan), "model" (the
#   one offered
#   first: the planner's own when the plan works on it), "works_on": [{"id", "name", "text",
#   "available", "why"}], "workflows": [{"id" ("haskap": the one Haskap made itself, listed
#   first when there is one; "plan": its steps in order), "name", "text", "version", "current",
#   "workflow" (the haskap-host/1 document, as it would run), "graph" (it drawn: harness.ui.
#   plan_graph)}], "project", "max_usd",
#   "max_usd_limit", "approval" (the mode
#   in words), "blockers" (why it cannot start now: an install, a required sign-in with a
#   vendor, an account a step needs), "answering" (the one of them that passes by itself, while
#   Haskap answers; "" otherwise), "install_blockers" ({entry: the place in blockers of the
#   one saying its install}), "signins" and "signin_blockers" (the same for each required
#   sign-in not done, with its sign-in card), "accounts_missing" (the accounts its steps need,
#   not connected), "accounts_optional" (the optional ones not connected), "outside_limit"
#   ({"rows", "words"}: the accounts in use that bill the person outside the limit),
#   "confirm" (what the person confirms for a dual-use entry's run), "spread" (spread_switch), "runs" (started from it,
#   newest last)};
#   (404 | 409, {"error"}) for no such conversation or no plan yet. With ``version`` (an earlier
#   version, kept by harness.haskap_agents.plan_versions; the plan's own: as without it): what
#   its card shows ("read_only": True, with its "task", "plan" and "alternatives"; _read_only);
#   404 for one that is not kept.
@once.answer()
def plan_form(state, cid: str, version: int | None = None) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner
    from harness.ui import entries_routes

    earlier = False
    try:
        v = planner.get(cid, did=False)
        if version is not None and version != int((v.get("task") or {}).get("version") or 0):
            v, earlier = planner.plan_version(cid, version), True
            if v is None:
                return 404, {"error": tr("That version of the plan is not kept.")}
    except conversation.AgentError:
        return 404, {"error": tr("There is no such conversation with Haskap.")}
    task, plan = v.get("task"), v.get("plan") or []
    if not task or not plan:
        return 409, {"error": tr("Haskap has not proposed a plan yet.")}
    from harness.entries import target, vendor_signins
    from harness.ui import before_merge

    good, bad = entries_routes._entries()
    plan = _custom_here(v, plan)
    if any(str(s.get("entry") or "").startswith("custom-") for s in plan):
        from harness.custom_entries import registry as custom_registry

        good, bad = dict(good), dict(bad)
        custom_registry.add_to(good, bad, (s.get("entry") for s in plan))
    steps, blockers, models, manifests = [], [], [], []
    installing: dict[str, int] = {}     # entry -> its install's place among the blockers
    signing: dict[str, int] = {}        # entry -> its sign-in's place among the blockers
    signins: list[dict] = []            # the required sign-ins not done, with Sign in
    confirms: list[dict] = []           # what the person confirms for this run
    # The addresses of the person's app its steps open, by entry, in either workflow it can run on.
    opens: dict[str, list[str]] = {}
    for wf in (own_workflow(v), workflow_of_plan(task, plan, shared=False, code=False)):
        for entry, urls in target.opened(wf or {}).items():
            opens[entry] = list(dict.fromkeys([*opens.get(entry, ()), *urls]))
    # The routes that run at the same time: each step's, and those beside it.
    leaders = {s["n"]: str((s.get("saved_agent") or {}).get("name") or (
        good[s["entry"]].manifest.name if s["entry"] in good else s["entry"])) for s in plan}
    beside = {s["n"]: {"name": str(s["route"]), "with": [str(x[0]["route"]) for x in part
                                                         if x[0]["route"] != s["route"]],
                       **({"lead": leaders.get(s["led_by"], "")} if s.get("led_by") else {})}
              for part in planner._side_by_side(plan) if isinstance(part[0], list)
              for route in part for s in route}
    leads = {s["led_by"] for s in plan if s.get("led_by")}
    crew_me = _crew_me(v)               # in a crew: this Haskap's person's id
    # (The Catalog's card of each entry, worked out once: several steps may be one entry's.)
    card_of = functools.cache(lambda eid: entries_routes.card(good[eid]))

    # What Start waits for of an agent of the plan: its install, its sign-in, what the person confirms
    #   and a connection it works on.
    # ``calls``: whether its step calls the run's model.
    def ask_of(e, m, card: dict, calls: bool = True) -> None:
        if not card["installed"] and m.id not in installing:
            # Never a silent failure: Start waits, and the step offers its install (the
            # Catalog's: harness.entries.install_queue), with its progress or its error.
            installing[m.id] = len(blockers)
            blockers.append(install_blocker(m.name, card["install"], card["size"]))
        why_signin = vendor_signins.blocker(e)
        if why_signin and m.id not in signing:
            # A required sign-in with its vendor (Impeccable): Start waits, and the card offers
            # Sign in with its steps (harness.entries.vendor_signin_session).
            signing[m.id] = len(blockers)
            blockers.append(why_signin)
            signins.append({"entry": m.id, "name": m.name, **(card["signin"] or {})})
        if (m.risk.confirm or m.id in opens) and m.id not in {c["entry"] for c in confirms}:
            # A dual-use entry, or one that opens an app of the person's: they tick this for the
            # run; Start sends it.
            confirms.append({"entry": m.id, "name": m.name,
                             "text": before_merge.confirm_text(m, opens.get(m.id))})
        if card["needs_model"] and calls:
            models.append((m, host_runs.connections_for(m)))

    for s in plan:
        e = good.get(s["entry"])
        if e is None and s.get("elsewhere"):
            # A teammate's custom entry this Haskap does not have: shown as the plan has it, with
            # nothing to do here (its step's offer says to ask for it, when it is this person's).
            c = s.get("credit") or {}
            steps.append({"n": s["n"], "entry": s["entry"], "name": str(c.get("name") or ""),
                          "entry_point": s.get("entry_point") or "", "agent": "",
                          "title": str(s.get("title") or ""), "does": s.get("does") or "",
                          "credit": c, "installed": True, "code": False, "documents": "",
                          "workspace": "none", "asked": [], "spread": False, "elsewhere": True,
                          **({"owner": {k: str(s["owner"].get(k) or "") for k in ("id", "name")}}
                             if isinstance(s.get("owner"), dict) else {})})
            continue
        if e is None:
            from harness.entries import leftovers

            why = bad.get(s["entry"], leftovers.gone(s["entry"]) if s["entry"] in leftovers.RETIRED
                          else tr("it is not in the catalog"))
            blockers.append(tr("Step {n} names {entry}, which cannot be used: {why}", n=s["n"],
                               entry=s["entry"], why=why[:300]))
            if earlier:
                # An earlier version's card keeps its step, as it was proposed.
                steps.append({"n": s["n"], "entry": s["entry"], "name": s["entry"],
                              "entry_point": s.get("entry_point") or "", "agent": "",
                              "does": s.get("does") or "", "credit": s.get("credit") or {},
                              "installed": True, "code": False, "documents": "",
                              "workspace": "none", "asked": [], "spread": False})
            continue
        m = e.manifest
        # The second agent that tries it at the same time, when it is another one.
        other = str((s.get("race") or {}).get("entry") or "")
        second = good.get(other) if other and other != s["entry"] else None
        if other and other not in good:
            blockers.append(tr("Step {n} names {entry}, which cannot be used: {why}", n=s["n"], entry=other,
                               why=bad.get(other, tr("it is not in the catalog"))[:300]))
        # A crew's step its owner's Haskap runs (harness.crews.planning): their Haskap installs,
        # signs in, connects and confirms it, so none of that waits here.
        owned = s.get("owner") if isinstance(s.get("owner"), dict) else None
        if not owned:
            manifests.append(m)
        p = next((x for x in m.entry_points if x.id == s["entry_point"]), None)
        card = card_of(s["entry"])
        mine = s.get("saved_agent") if isinstance(s.get("saved_agent"), dict) else None
        if mine:
            # One of the person's saved agents, checked again now: one deleted, turned off or
            # without the version the plan pinned stops Start, said plainly.
            from harness.host import saved_agents

            why_mine = saved_agents.problem(str(mine.get("id")), int(mine.get("version") or 0),
                                            str(mine.get("name") or ""))
            mine = {**{k: mine.get(k) for k in ("id", "version", "name")},
                    **({"missing": why_mine} if why_mine else {})}
            if why_mine:
                blockers.append(tr("Step {n}: {why}", n=s["n"], why=why_mine))
        # A step of a plan made before its entry was replaced (Android SDK by Android Skills): the
        # entry it runs as now, its credit that entry's, and what it was called.
        was = str(s.get("was_entry") or "")
        steps.append({"n": s["n"], "entry": m.id, "entry_point": s["entry_point"],
                      **({"was": _was_name(was)} if was else {}), "run_by": card["run_by"],
                      "agent": s.get("agent") or "",
                      "name": str(mine["name"]) if mine and mine.get("name") else m.name,
                      **({"saved_agent": mine} if mine else {}),
                      "title": str(s.get("title") or ""), "does": s.get("does") or "",
                      "expected": bool(s.get("expected")),
                      "credit": (s.get("credit") if not was else None) or card["credit"],
                      "installed": card["installed"], "install_command": card["install_command"],
                      "size": card["size"], "install": card["install"],
                      "needs_model": card["needs_model"]
                      and (p is None or manifest_mod.calls_model(m, p)),
                      # (A saved agent changes code only with Edit files.)
                      "code": bool(p is not None and host_runs._code(p))
                      and (not mine or _saved_agent_edits(mine)),
                      "documents": host_runs._documents_input(p) if p is not None else "",
                      "workspace": manifest_mod.workspace_of(m, p),
                      # Where the plan places it, and what Haskap inferred it needs (shown as
                      # Haskap's inference; the person asks Haskap to change it).
                      "machine": s.get("machine") or "",
                      "machine_label": s.get("machine_label") or "",
                      "needs": s.get("needs") or {}, "needs_words": s.get("needs_words") or "",
                      # The standing requests it follows ("you asked on <date>") and the
                      # model Spread models chose for it, with why (said quietly).
                      "asked": [{"text": str(a.get("text") or ""), "said": str(a.get("said") or "")}
                                for a in s.get("asked") or [] if isinstance(a, dict)],
                      **_spread_of(s),
                      **({"route": beside[s["n"]]} if s["n"] in beside else {}),
                      **({"leads": True} if s["n"] in leads else {}),
                      **({"race": race_of_step(s, v)} if s.get("race") is not None else {}),
                      **({"owner": {"id": str(owned.get("id") or ""),
                                    "name": str(owned.get("name") or "")}} if owned else {})})
        # In a crew, an entry like it used in place of the one their Haskap doesn't have
        # (owner "instead_of"), or the person it was asked for, whose Haskap doesn't have it
        # ("asked_for"): said on the step (harness.crews.planning).
        if owned and isinstance(owned.get("instead_of"), dict):
            steps[-1]["owner"]["instead_of"] = str(owned["instead_of"].get("name") or "")
        asked_for = s.get("asked_for") if isinstance(s.get("asked_for"), dict) else None
        if asked_for:
            on = asked_for.get("on") if isinstance(asked_for.get("on"), dict) else {}
            you = bool(crew_me and asked_for.get("id") == crew_me)
            steps[-1]["asked_for"] = {"name": str(asked_for.get("name") or ""),
                                      "entry_name": str(asked_for.get("entry_name") or ""),
                                      "on": str(on.get("name") or ""),
                                      **({"you": True} if you else {}),
                                      # (Your Haskap still without it: its install offered,
                                      # for next time; nothing waits for it.)
                                      **({"missing": True} if you and not _crew_has(v, m.id,
                                                                                   card) else {}),
                                      **({"on_you": True} if crew_me
                                         and on.get("id") == crew_me else {})}
        if owned:
            if owned.get("id") and owned.get("id") == crew_me:
                steps[-1]["owner"]["you"] = True
            continue
        ask_of(e, m, card, p is None or manifest_mod.calls_model(m, p))
        if second is not None:
            its = card_of(other)
            steps[-1]["race"]["second"] = {"entry": second.manifest.id, "name": second.manifest.name,
                                           **{k: its[k] for k in ("installed", "size", "install")}}
            ask_of(second, second.manifest, its)
            manifests.append(second.manifest)
    needs_model = bool(models)
    connections = shared_connections(models)
    working = [c["ref"] for c in connections if c["works"]]
    # A second connection, for the steps whose entry takes two: one every such step works on.
    twos = [(m2, o) for m2, o in models if m2.models is not None and m2.models.max_connections > 1]
    seconds = [c["ref"] for c in connections if c["works"] and all(
        any(x["ref"] == c["ref"] and x["works"] for x in o) for _m2, o in twos)] if twos else []
    compute = compute_of_plan(manifests)
    if needs_model and not working:
        blockers.append(tr("None of your connections can run every step of this plan: connect "
                           "one they work on in Settings, Models, or ask Haskap for another "
                           "plan."))
    # An entry whose licence limits its use (free for non-commercial use only) starts only
    # once the person said the work is within it (harness.haskap_agents.planner).
    blockers += planner.licence_blockers(v)
    # In a crew this Haskap hosts: the yes this version needs by the crew's rule
    # (harness.crews.runs), before it starts.
    said = crew_yes_blocker(v, int(task.get("version") or 0))
    if said and not earlier:
        blockers.append(said)
    # The entries whose licence check an answer remembered for the project satisfies: one quiet
    # line each, with Forget (licence_forget).
    remembered = v.get("licence_remembered")
    if remembered is None:
        remembered = planner.licence_remembered(v)
    answering = tr("Haskap is still answering: wait for it to finish.") if v.get("speaking") else ""
    if answering:
        blockers.append(answering)
    if manifests and not any(c["startable"] for c in compute):
        blockers.append(tr("It cannot run on this computer or on a machine: {why}.",
                           why=(compute[0]["why"] if compute
                                else tr("no step can run here")).rstrip(".")))
    # The project the conversation was started on, while it is there; else the one chosen now.
    project = _project_of(state, v)
    code = any(s["code"] for s in steps)
    first = steps[0] if steps else {}
    works_on = []
    if first.get("documents"):
        works_on.append({"id": "documents", "name": tr("Documents you attach"),
                         "text": tr("Copied into its working folder; your files are never "
                                    "changed."),
                         "available": True, "why": ""})
    if any(s["workspace"] != "none" for s in steps):
        works_on.append({"id": "project",
                         "name": (tr("Your project ({name})", name=project["name"]) if project
                                  else tr("Your project")),
                         "text": (tr("It works on a copy. A change it makes is put on a branch "
                                     "of your project only after Haskap's checks pass and you "
                                     "approve.")
                                  if code else
                                  tr("It reads a copy; your project is never changed.")),
                         "available": project is not None,
                         "why": "" if project else tr("Choose a project first (the project "
                                                      "picker at the top).")})
    if code:
        works_on.append({"id": "empty", "name": tr("New empty project"), "available": True,
                         "why": "",
                         "text": tr("A new empty project of its own; your other projects are "
                                    "never touched.")})
    if not code:
        works_on.append({"id": "nothing", "name": tr("Nothing else"), "available": True,
                         "why": "",
                         "text": tr("Only the task: each step works in a folder of its own.")})
    version = int(task.get("version") or 0)
    workflows = []
    own = own_workflow(v)
    if own is not None:
        from harness.haskap_agents import planner as planner_mod

        missing = sorted(planner_mod.entries_of(own) - {s["entry"] for s in steps}
                         - {s["race"]["entry"] for s in steps if s.get("race")})
        turns = any(n.get("type") == "agent" for n in own.get("nodes") or [])
        why = (tr("Made for an earlier version of the plan: ask Haskap to make it again.")
               if v.get("workflow_task_version") != version else
               tr("It uses {entries}, which the plan's steps do not: ask Haskap to change it.",
                  entries=", ".join(missing)) if missing else
               tr("It has a host agent's turn, but no step of the plan calls a model, so there "
                  "is no connection to run it on: ask Haskap to change it.")
               if turns and not needs_model else "")
        # (A plan from a saved workflow of the person's runs on that workflow: "Your workflow".)
        mine = isinstance(v.get("from_workflow"), dict) \
            and str(v.get("workflow_notes") or "").startswith("From your workflow")
        named = own.get("name") or ""
        workflows.append({"id": "haskap",
                          "name": (tr("Your workflow: {name}", name=named) if mine
                                   else tr("Haskap's workflow: {name}", name=named))
                          .rstrip(": "), "version": version, "current": not why,
                          "text": why or str(v.get("workflow_notes") or "")
                          or tr("The workflow Haskap made for this plan."), "workflow": own})
    workflows.append({"id": "plan", "name": tr("The plan's steps in order"), "version": version,
                      "current": True,
                      "text": tr("Each step in order, then Haskap's checks, then your decision."),
                      "workflow": workflow_of_plan(
                          task, plan, shared=any(s["workspace"] != "none" for s in steps),
                          code=code, memory=memory_texts(v))})
    # The person's Library items for this run, each given to every step whose entry takes its
    # kind (harness.record.library_inputs.attach); one no step takes is said plainly, and Start
    # waits until the plan changes or the item is removed.
    items = library_of(v)
    library = []
    for w in workflows:
        w["workflow"], w["library_refused"] = library_inputs.attach(w["workflow"], items)
    if items:
        plan_wf = workflows[-1]["workflow"]
        step_of = {planner._nid(s): s["n"] for s in plan}
        for it in items:
            given = [step_of.get(n["id"], n["id"]) for n in plan_wf.get("nodes") or []
                     if any(x["item"] == it["id"] for x in n.get("library") or [])]
            library.append({**it, "steps": given, "taken": bool(given)})
        said = library_inputs.refusal(workflows[-1]["library_refused"])
        if said:
            blockers.append(said)
    # The accounts its steps need that are not connected: an entry's required ones, and those
    # a step's own task needs (GPT Researcher's "images: modelslab"): Start waits, each with
    # Connect in place. The optional ones are listed on one quiet line.
    agents = [x for s in steps if not s.get("owner")
              for x in dict.fromkeys((s["entry"], (s.get("race") or {}).get("entry") or s["entry"]))]
    needed = accounts_missing(agents)
    for n in needed:
        blockers.append(tr("Connect {accounts} first: {name} needs it.",
                           accounts=", ".join(a["name"] for a in n["accounts"]),
                           name=n["name"]))
    for node in workflows[-1]["workflow"].get("nodes") or []:
        e = good.get(str(node.get("entry") or "")) if node.get("type") == "entry" \
            and not node.get("crew") else None
        if e is None:
            continue
        for x in task_accounts_missing(e, str(node.get("entry_point") or ""),
                                       str(node.get("task") or "")):
            if any(a["id"] == x["account"]["id"] for n in needed for a in n["accounts"]):
                continue
            blockers.append(x["words"])
            needed.append({"entry": e.id, "name": e.manifest.name, "accounts": [x["account"]],
                           "for": x["for"]})
        own = own_agents(e, str(node.get("task") or ""), project)
        blockers += own["blockers"]
        for st in steps:
            if own["words"] and planner._nid(st) == node.get("id"):
                st["own_agents"] = own["words"]
    taken = {a["id"] for n in needed for a in n["accounts"]}
    optional = [{**o, "accounts": [a for a in o["accounts"] if a["id"] not in taken]}
                for o in accounts_missing(agents, required=False)]
    optional = [o for o in optional if o["accounts"]]
    # How long each step and the whole should take (harness.host.step_time).
    from harness.host import step_time

    for w in workflows:
        try:
            w["time"] = step_time.of_workflow(w["workflow"], host_runs.root_of(state),
                                              str(v.get("connection") or ""))
        except Exception:  # noqa: BLE001 - a plan whose times cannot be read is shown without them
            w["time"] = None
    # Each workflow as its graph, each step with that time (harness.ui.plan_graph).
    from harness.ui import plan_graph

    for w in workflows:
        try:
            w["graph"] = plan_graph.of_workflow(
                w["workflow"], seconds={k: x["seconds"] for k, x in ((w["time"] or {}).get("steps") or {}).items()},
                modifiers=planner.modifiers_of(v) if w.get("current") else None,
                model=str(v.get("connection") or ""))
        except Exception:  # noqa: BLE001 - the card says it could not be drawn, with the download
            w["graph"] = None
    each = (workflows[-1]["time"] or {}).get("steps") or {}
    whole = {s["n"]: str(s.get("whole") or "") for s in plan}
    for s in steps:
        s["time"] = each.get(planner._nid(s))
        s["whole"] = whole.get(s["n"], "")
    # Where each part can run, said on its first step (harness.machines.beside), when the person has
    # a machine besides this PC.
    from harness.entries import support
    from harness.haskap_agents import hosting
    from harness.machines import beside as on_machines

    raw = {s["n"]: s for s in plan}
    first: set[int] = set()
    for s in steps:
        s["placed_by"] = str((raw.get(s["n"]) or {}).get("placed_by") or "")
        part = planner.placed_with(plan, s["n"])
        if earlier or s.get("owner") or s.get("leads") or not part or part[0]["n"] in first:
            continue
        first.add(part[0]["n"])
        try:
            s["places"] = on_machines.choices(part, support.connection_of(hosting.split(
                str(v.get("connection") or ""))[0]))
        except Exception:  # noqa: BLE001 - machines that cannot be read are not offered
            s["places"] = []
    try:
        from harness.runtime import approval_settings

        approval = approval_settings.mode_words(approval_settings.current()["mode"])
    except Exception:  # noqa: BLE001 - the host applies the mode itself; this is only words
        approval = ""
    mine = v.get("connection") or ""
    default_model = mine if mine in working else (working[0] if working else "")
    chosen = _chosen(v, working, default_model, compute, works_on, connections,
                     seconds if twos and needs_model else [])
    form = {"conversation": cid, "task_version": version, "title": task.get("title") or "",
            # The saved workflow it came from ({id, name, inputs}), and the saved workflow
            # this version was saved as ({task_version, id, name}), when there is one.
            "from_workflow": v.get("from_workflow") or None,
            "saved_as": (v.get("plan_saved") if (v.get("plan_saved") or {}).get(
                "task_version") == version else None),
            "setup": chosen, "setup_line": _setup_line(chosen, connections, compute,
                                                       works_on, needs_model, manifests,
                                                       planner.modifiers_of(v)),
            # (Whether a step searches the web on a key: the run can spend money then.)
            "bills": bool(host_runs.search_bills(manifests)) if manifests else False,
            # Spread models for this plan, as its card's switch shows it.
            "spread": spread_switch(v, needs_model, chosen["model"]),
            "chips": planner.chips_of(v), "modifiers": planner.modifiers_of(v),
            "goal": task.get("goal") or "", "steps": steps, "needs_model": needs_model,
            "connections": connections, "second_connection": bool(twos and needs_model),
            "second_connections": seconds,
            "second_steps": [m2.name for m2, _o in twos], "compute": compute,
            "model": default_model,
            "works_on": works_on, "workflows": workflows, "project": project,
            "max_usd": host_runs.DEFAULT_USD, "max_usd_limit": host_runs.MAX_USD,
            "approval": approval, "blockers": blockers, "answering": answering,
            # The licence answers remembered for the project that this plan relies on
            # ([{"entry", "name", "project", "path", "label", "answer"}]), each with Forget.
            "licence_remembered": remembered,
            "install_blockers": installing, "runs": v.get("runs") or [],
            # In a crew: on the host, the teammates' steps that wait for an install on their
            # Haskap, with who else could run each; on a member's copy, which of their steps
            # need an install here (harness.crews.planning). Never a reason Start waits.
            **({} if earlier else crew_installs(v, plan)),
            "memory": memory_of_plan(v),
            # The Library items it is given ({..., "steps": the steps that take each,
            # "taken"}), as harness.record.library_inputs.brief keeps them.
            "library": library,
            # The accounts its steps need that are not connected (an entry's required
            # ones, and those a step's task needs), each with a Connect in place
            # (harness.entries.accounts); the optional ones not connected, for one quiet
            # line; and the accounts in use that bill the person outside the limit.
            "accounts_missing": needed, "accounts_optional": optional,
            "outside_limit": outside_limit(steps, needed),
            # The required sign-ins not done ({"entry", "name", ...its sign-in card}),
            # each with Sign in and its steps, and their places among the blockers.
            "signins": signins, "signin_blockers": signing,
            # What the person confirms for this run of a dual-use entry ([{"entry",
            # "name", "text"}]); Start sends {"confirmed": [entry ids]}.
            "confirm": confirms,
            # The person's keys for runs ({"name", "hosts", "ai", "masked"}: never a value),
            # each for the person to tick for this run; Start sends {"run_keys": [names]}.
            # "" or why none can be given to this plan's run (run_keys_refusal).
            "run_keys": run_keys_offered(), "run_keys_why": run_keys_refusal(v),
            # The files the run may not change: {"entries"} as the person gave them last for the
            # project, None for a run that changes no project of theirs; Start sends {"protected": [...]}.
            "protected": protected_offered(chosen, project) if code else None}
    return 200, _read_only(form, v) if earlier else form


# Returns: {"path", "name"} of the project a run of conversation view ``v``'s plan works on: the one the
#   conversation was started on, while it is there, else the one chosen now; None when there is neither.
def _project_of(state, v: dict) -> dict | None:
    from pathlib import Path

    on = v.get("project") if isinstance(v.get("project"), dict) else None
    return on if on and on.get("path") and Path(on["path"]).is_dir() else host_runs._project(state)


# Returns: The plan card's Spread models switch for conversation view ``v``: {"on", "model" (what the
#   run's model, ``model``, is called)}; None when no step calls a model or
#   the plan is a crew's (each member's steps run on their own Haskap, on their own models).
def spread_switch(v: dict, needs_model: bool, model: str) -> dict | None:
    from harness.haskap_agents import spread

    if not needs_model or any(s.get("owner") for s in v.get("plan") or [] if isinstance(s, dict)):
        return None
    return {"on": spread.is_on(v), "model": spread.name_of(model) if model else ""}


# Returns: The connections offered to the steps that call a model, ``models`` ([(the step's entry's
#   manifest, host_runs.connections_for it)]): each once, as connections_for gives it, "works" when
#   every one of those steps works on it, else "why" names the first that does not.
def shared_connections(models: list[tuple]) -> list[dict]:
    connections: list[dict] = []
    for _m, offered in models:
        for c in offered:
            if c["ref"] in {x["ref"] for x in connections}:
                continue
            row = {k: c[k] for k in ("ref", "route", "route_name", "model", "connection",
                                     "connection_name")} | {"works": True, "why": ""}
            for m2, offered2 in models:
                mine = next((x for x in offered2 if x["ref"] == c["ref"]), None)
                if mine is None or not mine["works"]:
                    row.update(works=False, why=tr(
                        "{name}: {why}", name=m2.name, why=(mine or {}).get("why")
                        or tr("it cannot use this connection")))
                    break
            connections.append(row)
    return connections


# Returns: The person's keys for runs as the Start offers them (harness.runtime.run_keys.listing:
#   never a value); [] when they cannot be read.
def run_keys_offered() -> list[dict]:
    try:
        from harness.runtime import run_keys

        return run_keys.listing()
    except Exception:  # noqa: BLE001 - keys that cannot be read are not offered
        return []


# Returns: Why no key for runs can be given to a run of conversation ``v``'s plan, or "": a step
#   placed on a machine or run by a teammate's Haskap would carry the working folder, and its
#   .env, off this computer; on macOS a step may run
#   in this Mac's Linux VM, which keys are not given to yet.
def run_keys_refusal(v: dict) -> str:
    import sys

    if sys.platform == "darwin":
        return tr("Keys for runs are not given to runs on macOS yet.")
    steps = [s for s in (v or {}).get("plan") or [] if isinstance(s, dict)]
    if any(s.get("owner") for s in steps):
        return tr("Keys for runs are not given to a plan with steps a teammate's Haskap runs.")
    if any(s.get("machine") not in (None, "", "local") for s in steps):
        return tr("Keys for runs are given only to runs on this computer, and a step of this "
                  "plan runs on a machine.")
    return ""


# Returns: Start form ``form`` of an earlier version of a plan (conversation view ``v`` as it stood
#   with it) as its card shows it, read only: the task and the alternatives it had, the workflow it
#   would have started with (Haskap's own when it made one), and nothing that must be done, or can
#   be, before a start.
def _read_only(form: dict, v: dict) -> dict:
    flows = form["workflows"]
    shown = next((w for w in flows if w["current"]), flows[-1])
    return {**form, "read_only": True, "task": v.get("task"), "plan": v.get("plan") or [],
            "alternatives": v.get("alternatives") or [], "workflows": [shown],
            "saved_as": None, "blockers": [], "answering": "", "install_blockers": {}, "accounts_missing": [],
            "accounts_optional": [], "signins": [], "signin_blockers": {}, "confirm": [],
            "run_keys": [], "run_keys_why": "", "protected": None}


# Returns: {"entries"}: the files, folders and patterns the person gave last as the ones a run on ``project`` may
#   not change, for a run set up (``setup``) to work on it; None for any other.
def protected_offered(setup: dict, project: dict | None) -> dict | None:
    from harness.runtime import ui_target

    if not project or setup.get("works_on") != "project":
        return None
    return {"entries": ui_target.protected(project["path"])}


# Returns: (``given``, a request's, as the files, folders and patterns a run may not change: each once, without the
#   space around it, ""), or ([], why not) for what is no list of texts one could be.
def protected_given(given) -> tuple[list[str], str]:
    if not isinstance(given, list) or not all(isinstance(x, str) and "\0" not in x for x in given):
        return [], tr("The request could not be read.")
    entries = list(dict.fromkeys(x for x in (y.strip() for y in given) if x))
    if far := next((x for x in entries if len(x.encode("utf-8", "surrogatepass")) > PATH_BYTES), ""):
        return [], tr("This is longer than the name of a file can be, so it protects none: {entry}…", entry=far[:60])
    return entries, ""


# Says which of body["entries"] match no file that the run of conversation ``cid`` would begin with: what its
#   project has committed, read with git confined to it.
# Returns: (200, {"unmatched": [entry]}), its "unmatched" None when the files cannot be read; (400 | 404, {"error"}).
def unmatched(state, cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner

    entries, bad = protected_given(body.get("entries") if isinstance(body, dict) else None)
    if bad:
        return 400, {"error": bad}
    try:
        v = planner.get(cid, did=False)
    except conversation.AgentError:
        v = None
    if not v:
        return 404, {"error": tr("There is no such conversation with Haskap.")}
    project = _project_of(state, v)
    return 200, {"unmatched": matching_none(project["path"] if project else "", entries)}


# Returns: Those of ``entries`` that match no file the project at ``path`` has committed ("": a project with none);
#   None when its files cannot be read.
def matching_none(path: str, entries: list[str]) -> list[str] | None:
    from harness.checks import gate
    from harness.runtime import git_ops, host_git

    if not entries or not path:
        return entries
    try:
        head = host_git.run_confined(path, "rev-parse", "--verify", "--quiet", "HEAD", persons=True,
                                     timeout=LOOK_SECONDS)
        # (A project with nothing committed yet has no file a run could begin with.)
        files = git_ops.files_at(path, head.stdout.strip(), confined=True, persons=True,
                                 timeout=LOOK_SECONDS) if head.returncode != 1 else []
    except Exception:  # noqa: BLE001 - files that cannot be read are said to be that
        return None
    return gate.matching_none(files, entries)


# Returns: The name entry ``old_id`` was listed under before it was replaced, or its id.
def _was_name(old_id: str) -> str:
    from harness.entries import registry

    try:
        return registry.load_one(old_id).manifest.name
    except ValueError:
        return old_id


# Returns: [{"entry", "name", "accounts": [account status (harness.entries.accounts.uses)]}]
#   for each installed entry of ``entry_ids`` (once each) with accounts not connected: the
#   ones it needs for its main work (``required``), else the optional ones.
def accounts_missing(entry_ids, required: bool = True) -> list[dict]:
    from harness.entries import accounts, registry, setup

    out = []
    for i in dict.fromkeys(x for x in entry_ids if x):
        e = registry.get(str(i))
        if e is None or not e.manifest.accounts or not setup._installed(e):
            continue
        missing = [a for a in accounts.uses(e.manifest)
                   if not a["connected"] and a["required"] == required]
        if missing:
            # (Its accounts' words in the person's language: harness.entries.accounts.shown.)
            out.append({"entry": e.id, "name": e.manifest.name,
                        "accounts": accounts.shown(missing)})
    return out


# Returns: The accounts a run of entry ``e``'s entry point ``point`` on ``task`` needs that
#   the person has not connected, as its adapter reads the task (its runner's
#   accounts_needed(task) -> [(account id, what for)]: GPT Researcher's "images: modelslab"):
#   [{"account"
#   (its status), "for", "words" (the blocker, in plain words)}]; [] when it needs none, its
#   adapter says nothing of it, or the task cannot be read (its run then says why).
def task_accounts_missing(e, point: str, task: str) -> list[dict]:
    from harness.entries import accounts, setup

    m = e.manifest
    if not m.accounts:
        return []
    try:
        fn = getattr(setup._adapter_module(e), "accounts_needed", None)
        wanted = list(fn(task)) if fn is not None else []
    except Exception:  # noqa: BLE001 - a task it cannot read: its run says why
        wanted = []
    status = {a["id"]: a for a in accounts.uses(m)}
    out = []
    for account_id, what in wanted:
        a = status.get(account_id)
        if a is None or a["connected"] or any(x["account"]["id"] == account_id for x in out):
            continue
        out.append({"account": a, "for": what,
                    "words": tr("Connect {account} first: {name} needs it for {what}.",
                                account=a["name"], name=m.name, what=what)})
    return out


# Returns: What a run of entry ``e`` on ``task`` in the person's ``project`` has of agents that the
#   project itself gives a coding agent of their own (its runner's own_agents(task, project) ->
#   [(agent, entry, what the project calls it)]: a project's Gas City pack): {"words": which is
#   which, for the plan's step ("" for none), "blockers": what cannot run yet, each said}.
def own_agents(e, task: str, project: dict | None) -> dict:
    from harness.entries import registry, setup
    from harness.ui import entries_routes

    if e.custom or not project or not project.get("path"):
        return {"words": "", "blockers": []}
    try:
        fn = getattr(setup._adapter_module(e), "own_agents", None)
        found = list(fn(task, project["path"])) if fn is not None else []
    except Exception:  # noqa: BLE001 - a project it cannot read: its run says why
        found = []
    shown, blockers = [], []
    for agent, entry, called in found:
        its = registry.get(entry) if entry else None
        if its is None:
            blockers.append(tr("{agent} in your project asks for the coding agent {called}, which "
                               "Haskap has no adapter for.", agent=agent, called=called))
            continue
        shown.append(f"{agent} ({its.manifest.name})")
        if not entries_routes.card(its)["installed"]:
            blockers.append(tr("Install {name} first: {agent} in your project works with it.",
                               name=its.manifest.name, agent=agent))
    return {"words": tr("Agents of your project with a coding agent of their own: {agents}.",
                        agents=", ".join(shown)) if shown else "", "blockers": blockers}


# Returns: The accounts a plan's run would use that bill the person's own account, outside
#   Haskap's spending limit: each connected billed account its steps' entries declare, and
#   each billed account a step needs (``needed``): [{"entry", "name", "account",
#   "account_name"}] once each, and "words" on the first ({"rows": [...], "words": "its
#   is billed to your account, outside your spending limit."}).
def outside_limit(steps: list[dict], needed: list[dict]) -> dict:
    from harness.entries import accounts, registry

    rows: list[dict] = []
    want = {(n["entry"], a["id"]) for n in needed for a in n["accounts"]}
    for eid in dict.fromkeys(s["entry"] for s in steps):
        e = registry.get(eid)
        if e is None:
            continue
        for a in accounts.uses(e.manifest):
            if a["billed"] and (a["connected"] or (eid, a["id"]) in want) \
                    and a["id"] not in {r["account"] for r in rows}:
                rows.append({"entry": eid, "name": e.manifest.name, "account": a["id"],
                             "account_name": a["name"]})
    if not rows:
        return {"rows": [], "words": ""}
    names = [r["account_name"] for r in rows]
    # (accounts.BILLED_WORDS, "billed to your account, outside your spending limit", in a
    # whole sentence.)
    words = tr_n(len(names), "{names} is billed to your account, outside your spending limit.",
                 "{names} are billed to your account, outside your spending limit.",
                 names=_and(names))
    return {"rows": rows, "words": words[:1].upper() + words[1:]}


# Returns: How a run of conversation view ``v``'s plan is set up, from Haskap's questions'
#   answers (harness.haskap_agents.planner.setup_of), each answer used only when the plan can
#   use it, else what the start form offers first: {"model", "compute", "works_on", "max_usd",
#   "memory", "from_answers" (the settings the answers chose)}.
def _chosen(v: dict, working: list[str], default_model: str, compute: list[dict],
            works_on: list[dict], connections: list[dict], seconds: list[str] = ()) -> dict:
    from harness.haskap_agents import planner

    s = planner.setup_of(v)
    used = []
    model = default_model
    if s.get("model") in working:
        model, used = s["model"], [*used, "model"]
    places = [c for c in compute if c["startable"]]
    where = places[0]["id"] if places else "local"
    want = s.get("machine")
    if want:
        hit = next((c for c in places if c["id"] == want or c["name"] == want
                    or (want == "local" and c["kind"] == "this_pc")), None)
        if hit is not None:
            where, used = hit["id"], [*used, "machine"]
    ok = [o for o in works_on if o["available"]]
    works = next((o["id"] for o in ok if o["id"] == "project"), ok[0]["id"] if ok else "")
    w = s.get("works_on") or ""
    if w == "empty" and not any(o["id"] == "empty" for o in ok):
        w = "nothing"          # a plan that writes no code has no project to make
    if any(o["id"] == w for o in ok):
        works, used = w, [*used, "works_on"]
    usd = host_runs.DEFAULT_USD
    if isinstance(s.get("max_usd"), int | float):
        usd, used = min(float(s["max_usd"]), host_runs.MAX_USD), [*used, "max_usd"]
    memory = s.get("memory") is not False
    if "memory" in s:
        used.append("memory")
    second = ""
    route = next((c["route"] for c in connections if c["ref"] == model), "")
    if s.get("second_model") in seconds and next(
            (c["route"] for c in connections if c["ref"] == s["second_model"]), "") != route:
        second, used = s["second_model"], [*used, "second_model"]
    return {"model": model, "second_model": second, "compute": where, "works_on": works,
            "max_usd": usd, "memory": memory, "from_answers": used}


# Returns: The one line the plan shows of how its run is set up (``chosen``), with "from your
#   answers" when Haskap's questions chose any of it.
def _setup_line(chosen: dict, connections: list[dict], compute: list[dict],
                works_on: list[dict], needs_model: bool, manifests=(),
                step_modifiers=()) -> str:
    c = next((x for x in connections if x["ref"] == chosen["model"]), None)
    # Each model on its connection's name ("ChatGPT plan"); an API key, which every provider
    # has, on its provider's name ("Anthropic"), as is one without a connection name.
    on = lambda x: (x["route_name"] if x.get("connection") == "api_key"
                    else x.get("connection_name") or x["route_name"])
    parts = [(tr("{model} on {connection}", model=c["model"], connection=on(c)) if c
              else chosen["model"]) if needs_model else tr("No model")]
    two = next((x for x in connections if x["ref"] == chosen.get("second_model")), None)
    if two is not None:
        parts[0] = tr("{first} and {second}", first=parts[0], second=tr(
            "{model} on {connection}", model=two["model"], connection=on(two)))
    where = next((x for x in compute if x["id"] == chosen["compute"]), None)
    parts.append(where["name"] if where else "This PC")
    works = next((o for o in works_on if o["id"] == chosen["works_on"]), None)
    if works is not None:
        parts.append({"project": tr("works on a copy of your project"),
                      "documents": tr("works on documents you attach"),
                      "empty": tr("works in a new empty project"),
                      "nothing": tr("works only on the task")}.get(works["id"], works["name"]))
    # (A step that searches the web when no plan can, on a key: said before it starts.)
    bills = host_runs.search_bills(manifests) if manifests else ""
    # Its dollar limit only when it can spend money (a model on an API key or OpenRouter, or a
    # search on a key); on plans and local models alone its limits are the plans' own usage.
    if host_runs.may_spend([chosen["model"], chosen.get("second_model") or "",
                            *host_runs.step_models(step_modifiers)], bool(bills)):
        parts.append(tr("up to ${amount}", amount=f"{chosen['max_usd']:.2f}"))
    if bills:
        parts.append(bills)
    return " · ".join(parts) + (" · " + tr("from your answers") if chosen["from_answers"]
                                else "")


# Returns: What the start form says of project memory for planner conversation view ``v``:
#   {"available" (the conversation uses it), "facts" (how many facts its steps name that are
#   still current), "stale" (how many they name that are out of date or gone now)}.
def memory_of_plan(v: dict) -> dict:
    project = (v.get("project") or {}).get("path") if isinstance(v.get("project"), dict) else ""
    named = [r for s in v.get("plan") or [] for r in s.get("memory") or []]
    if not project or v.get("memory") is False or not named:
        return {"available": False, "facts": 0, "stale": 0}
    from harness import memory

    have = {f.ref for f in memory.by_refs(project, named)}
    return {"available": True, "facts": len(set(named) & have),
            "stale": len(set(named) - have)}


# Returns: {step number: the text added to its task} of the project memory facts the steps of
#   planner conversation view ``v`` name, as they are now ({} when it does not use memory).
def memory_texts(v: dict) -> dict:
    project = (v.get("project") or {}).get("path") if isinstance(v.get("project"), dict) else ""
    if not project or v.get("memory") is False:
        return {}
    from harness import memory

    return {s["n"]: memory.step_text(memory.by_refs(project, s.get("memory")))
            for s in v.get("plan") or [] if s.get("memory")}


# Returns: Where a plan of entries ``manifests`` can run: [{"id", "kind" (this_pc |
#   machine), "name", "startable", "why", "note"}] in the order of an entry's
#   compute picker (harness.ui.entries_routes.compute_of): a place is startable when every
#   step's entry can start there now, else "why" names the first step that cannot.
def compute_of_plan(manifests) -> list[dict]:
    from harness.ui import entries_routes

    # (Asked once of an entry that several steps are.)
    distinct = list({id(m): m for m in manifests}.values())
    if not distinct:
        return [{"id": "local", "kind": "this_pc", "name": "This PC", "startable": True,
                 "why": "", "note": ""}]
    asked = [entries_routes.compute_of(m) for m in distinct]
    per = [(m, {c["id"]: c for c in places}) for m, places in zip(distinct, asked, strict=True)]
    out = []
    for c in asked[0]:
        startable, why = c["kind"] in ("this_pc", "machine"), ""
        for m, places in per:
            mine = places.get(c["id"])
            if mine is None or not mine.get("available"):
                startable = False
                why = why or tr("{name}: {why}", name=m.name, why=(mine or {}).get("why")
                                or tr("it cannot run there"))
        out.append({"id": c["id"], "kind": c["kind"], "name": c["name"],
                    "startable": startable and c["kind"] in ("this_pc", "machine"),
                    "why": why or c.get("why") or "", "note": c.get("note", "")})
    return out


# Starts the plan of planner conversation cid on the LangGraph host (POST .../start).
# Inputs: body {"task_version" (the plan version the person read: another is refused, so a
#   plan revised meanwhile never starts unseen), "workflow" ("plan", or "haskap": the one
#   Haskap made itself for this version), "model" ("route/model"; none when no step calls a
#   model), "works_on", "documents" (attachment ids), "max_usd", "confirmed" (the entries
#   whose confirmation the person ticked: every one the form asks, or it is refused),
#   "request_id" (the same request again starts nothing new)}.
# Returns: (202, {"run_id"}), or (400 | 404 | 409 | 422 | 500, {"error"}): nothing started then.
# Side effects: Writes the workflow and copies the documents into the window's folder for the
#   run (host_runs), starts `harness host run`, and records the run on the conversation.
def start(state, cid: str, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return 400, {"error": tr("The request could not be read.")}
    # One start at a time for a conversation: a second request (another request id, the voice
    # call's approval, a retry) waits, then finds the run the first one started.
    with _start_lock(cid):
        live = _live_run_of_plan(state, cid, body.get("task_version"),
                                 str(body.get("workflow") or "plan"))
        if live:
            return 202, {"run_id": live, "repeated": True}
        return _start(state, cid, body)


_START_LOCKS: dict[str, threading.Lock] = {}
_START_GUARD = threading.Lock()


# Returns: The lock that serialises the starts of conversation cid.
def _start_lock(cid: str) -> threading.Lock:
    with _START_GUARD:
        return _START_LOCKS.setdefault(cid, threading.Lock())


# Returns: The id of a run already started from plan version task_version of conversation cid
#   with workflow ``which`` that has not ended (a plan runs once at a time), or "".
def _live_run_of_plan(state, cid: str, task_version, which: str) -> str:
    from harness.haskap_agents import conversation, planner

    try:
        runs = (planner.get(cid, did=False) or {}).get("runs") or []
    except conversation.AgentError:    # no such conversation: _start says so
        return ""
    for r in reversed(runs):
        rid = str(r.get("run_id") or "")
        if not rid or r.get("task_version") != task_version:
            continue
        started = host_runs._read(host_runs._ui_dir(state, rid) / "started.json")
        if not isinstance(started, dict) or (started.get("plan") or {}).get("workflow") != which:
            continue
        code, view = host_runs.view(state, rid)
        st = view.get("state") if code == 200 else ""
        if st in ("starting", "running", "waiting", "paused"):
            return rid
        # A process that left no run folder yet: still being started for a minute.
        if st == "not_started" and time.time() - float(started.get("at") or 0) < 60:
            return rid
    return ""


def _start(state, cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import planner

    request_id = str(body.get("request_id") or "")[:128]
    if host_runs.repeated(request_id):
        return 202, {"run_id": host_runs.repeated(request_id), "repeated": True}
    status, form = plan_form(state, cid)
    if status != 200:
        return status, form
    if body.get("task_version") != form["task_version"]:
        return 409, {"error": tr("The plan changed since you read it. Read the new plan, then "
                                 "start again."), "kind": "stale"}
    if form["blockers"]:
        return 409, {"error": form["blockers"][0]}
    # A dual-use entry's confirmation: the person's own tick for this run, never assumed.
    ticked = body.get("confirmed") if isinstance(body.get("confirmed"), list) else []
    unconfirmed = [c for c in form["confirm"] if c["entry"] not in ticked]
    if unconfirmed:
        return 409, {"error": tr("Tick the confirmation for {name} first: {text}",
                                 name=unconfirmed[0]["name"], text=unconfirmed[0]["text"]),
                     "kind": "confirm"}
    # The keys for runs ticked for this run (names only): each saved, none for a plan whose
    # steps could carry them off this computer.
    keys = body.get("run_keys") if isinstance(body.get("run_keys"), list) else []
    keys = list(dict.fromkeys(str(k) for k in keys))
    if keys:
        saved = {k["name"] for k in form["run_keys"]}
        unknown = [k for k in keys if k not in saved]
        if unknown:
            return 400, {"error": tr("There is no key for runs named {name}.", name=unknown[0])}
        if form["run_keys_why"]:
            return 409, {"error": form["run_keys_why"], "kind": "run_keys"}
    # What Haskap's questions set up (form["setup"]) unless the request says otherwise.
    setup = form["setup"]
    body = {"model": setup["model"], "second_model": setup["second_model"],
            "compute": setup["compute"], "works_on": setup["works_on"],
            "max_usd": setup["max_usd"], "memory": setup["memory"],
            **{k: x for k, x in body.items() if x not in (None, "")}}
    model, pick = host_runs.NO_MODEL, None
    if form["needs_model"]:
        model = str(body.get("model") or "")
        pick = next((c for c in form["connections"] if c["ref"] == model), None)
        if pick is None:
            return 400, {"error": tr("Choose one of your connections.")}
        if not pick["works"]:
            return 400, {"error": tr("This plan does not work on {route}: {why}",
                                     route=pick["route_name"], why=pick["why"])}
    second = str(body.get("second_model") or "")
    if second:
        two = next((c for c in form["connections"] if c["ref"] == second), None)
        if not form.get("second_connection"):
            return 400, {"error": tr("No step of this plan takes a second connection.")}
        if two is None or second not in form["second_connections"]:
            return 400, {"error": tr("Choose one of your connections that {steps} works on as "
                                     "the second.", steps=", ".join(form["second_steps"]))}
        if pick is not None and two["route"] == pick["route"]:
            return 400, {"error": tr("Choose a second connection other than the first.")}
    compute = str(body.get("compute") or "local")
    where = next((c for c in form["compute"] if c["id"] == compute), None)
    if where is None or not where["startable"]:
        return 400, {"error": (where or {}).get("why") or tr("Choose where it runs.")}
    if keys and where["kind"] == "machine":
        return 409, {"error": tr("Keys for runs are given only to runs on this computer. "
                                 "Run it here, or untick the keys."), "kind": "run_keys"}
    works = str(body.get("works_on") or "")
    option = next((o for o in form["works_on"] if o["id"] == works), None)
    if option is None or not option["available"]:
        return 400, {"error": (option or {}).get("why") or tr("Choose what it works on.")}
    # The files it may not change: the ones sent, else (a start that does not ask for them, as a
    # voice call's) the ones the person gave last for the project.
    given = body.get("protected")
    mine = protected_offered({"works_on": works}, form["project"] if any(s["code"] for s in form["steps"]) else None)
    protected, bad = protected_given(given) if given is not None else ([], "")
    if bad:
        return 400, {"error": bad}
    docs = body.get("documents") or []
    if not isinstance(docs, list) or not all(isinstance(d, str) for d in docs):
        return 400, {"error": tr("The documents could not be read.")}
    if docs and works != "documents":
        return 400, {"error": tr("Documents are only given when it works on documents you "
                                 "attach.")}
    if works == "documents" and not docs:
        return 400, {"error": tr("Attach at least one document.")}
    if len(docs) > host_runs.MAX_DOCUMENTS:
        return 400, {"error": tr("Attach at most {n} documents.", n=host_runs.MAX_DOCUMENTS)}
    usd, why = host_runs._usd(body.get("max_usd"))
    if usd is None:
        return host_runs._both(400, why)
    which = str(body.get("workflow") or "plan")
    chosen = next((w for w in form["workflows"] if w["id"] == which), None)
    if chosen is None:
        return 400, {"error": tr("Choose the plan's steps, or Haskap's own workflow for it.")}
    if not chosen["current"]:
        return 409, {"error": chosen["text"], "kind": "stale"}
    from harness.haskap_agents import catalog_view
    from harness.host import asked
    from harness.host import workflow as hw

    v = planner.get(cid)
    run_id = host_runs.new_run_id()
    ui = host_runs._ui_dir(state, run_id)
    # "Don't use memory for this run": no step is given a fact, and nothing is kept from it.
    use_memory = body.get("memory") is not False and form["memory"]["available"]
    mem = memory_texts(v) if use_memory else {}
    record = {"memory": use_memory, "run_id": run_id, "entry": form["steps"][0]["entry"],
              "works_on": works,
              "model": model if form["needs_model"] else "", "second_model": second,
              "compute": compute, "max_usd": usd, "request_id": request_id,
              "plan": {"conversation": cid, "task_version": form["task_version"],
                       "workflow": which,
                       # Its run page's title (in the page's left gutter).
                       "title": str(((v or {}).get("task") or {}).get("title") or "")[:200]}}
    if form["confirm"]:
        # What the person confirmed for this run, in the words they were shown.
        record["confirmed"] = {c["entry"]: c["text"] for c in form["confirm"]}
    if keys:
        # The keys for runs given to it, by name (never a value).
        record["run_keys"] = keys
    repo = ""
    try:
        host_runs._write(ui / "started.json", {**record, "at": time.time(), "prepared": False})
        if works == "documents":
            host_runs.copy_documents(state, docs, ui / "documents")
            repo = str(ui / "documents")
        elif works == "project":
            repo = form["project"]["path"]
        elif works == "empty":
            # Never the conversation's own project: a new project of Haskap's, made now.
            from harness.runtime import greenfield

            repo = str(greenfield.fresh(objective=form["title"] or form["goal"],
                                        root=state.config.resolved_project_root))
        if which == "plan":
            wf = workflow_of_plan(v["task"], v["plan"], shared=bool(repo), memory=mem,
                                  code=bool(repo) and any(s["code"] for s in form["steps"]))
        else:
            wf = own_workflow(v)
        # The Library items: each given to every step whose entry takes its kind, copied
        # read-only into this window's folder for the run (the host copies each step's again
        # into its inputs: harness.host.graph). One no step takes is refused, said plainly.
        items = library_of(v)
        wf, refused = library_inputs.attach(wf, items)
        if refused:
            return 409, {"error": library_inputs.refusal(refused), "kind": "library"}
        library_inputs.copy_for_run(items, ui / "library")
        parsed = hw.parse(wf)
        problems = catalog_view.workflow_problems(parsed)
        if problems:
            return 422, {"error": tr("The workflow cannot run: {problems}",
                                     problems="; ".join(problems))}
        host_runs._write(ui / "workflow.json", wf)
    except hw.HostWorkflowError as exc:
        return 422, {"error": tr("The workflow cannot run: {problems}",
                                 problems="; ".join(exc.problems))}
    except ValueError as exc:
        return 422, {"error": str(exc)}
    except OSError as exc:
        return 500, {"error": tr("The run could not be prepared: {error}.",
                                 error=type(exc).__name__)}
    goal = (form["title"] or form["goal"]).splitlines()[0][:200]
    # The modifiers Haskap attached from the answers and the plan (harness.host.modifiers: a
    # step the plan places on a machine goes on that step's node of the workflow that runs),
    # with the run only.
    record["modifiers"] = planner.modifiers_of(
        v, wf, run_model=model if model != host_runs.NO_MODEL else "")
    # The project's own test command, for Haskap's checks of a change to it (a "tests must
    # pass" modifier's own command, when it names one, is the one the run uses:
    # harness.host.modifiers.apply_to_run).
    tests = host_runs.project_test_command(state, repo) if works == "project" else ""
    if tests:
        record["test_command"] = tests
    if mine and repo:
        # (host_runs.launch gives them to the run as its --protected.)
        record.update(host_runs.may_not_change(form["project"]["path"], ("plan", protected if given is not None else None)))
    # Whether it can spend money at all (host_runs.may_spend): its dollar limit is said only then.
    record["spends"] = host_runs.may_spend(
        [record["model"], second, *host_runs.step_models(record["modifiers"])],
        bool(form.get("bills")))
    code, out = host_runs.launch(state, run_id, record, model=model, usd=usd, goal=goal,
                                 repo=repo, second=second, modifiers=record["modifiers"],
                                 machine=compute if where["kind"] == "machine" else "",
                                 test_command=tests, asked=asked.of(wf),
                                 extra=(*((f"--run-keys={','.join(keys)}",) if keys else ()),
                                        # Haskap looks at what came of each step
                                        # (harness.haskap_agents.driving).
                                        "--live"))
    if code == 202:
        if mine and given is not None:
            _keep_protected(form["project"]["path"], protected)
        planner.record_run(cid, {"run_id": run_id, "at": time.time(),
                                 "folder": str(host_runs.root_of(state) / run_id),
                                 "task_version": form["task_version"],
                                 "workflow": chosen["name"],
                                 "connection": record["model"], "second_connection": second,
                                 "where": where["name"], "max_usd": usd,
                                 "spends": record["spends"],
                                 "works_on": works, "memory": use_memory,
                                 "library": library_given(wf, v)})
    return code, out


# Keeps ``entries`` as what the person gave last for project ``path``; one that cannot be kept is said on stderr,
#   and the run goes on with what it was given.
def _keep_protected(path: str, entries: list[str]) -> None:
    import sys

    from harness.runtime import ui_target

    try:
        ui_target.keep_protected(path, entries)
    except OSError as exc:
        print(f"keeping the files a run may not change for the next start failed: {type(exc).__name__}",
              file=sys.stderr)


# Returns: What each step of host workflow ``wf`` (as it runs) is given from the person's
#   Library: [{"node", "step" (the plan's step number, when the node is one of its steps),
#   "entry", "item", "name", "item_kind", "port"}], for the conversation's record and its
#   ledger.
def library_given(wf: dict, v: dict) -> list[dict]:
    from harness.haskap_agents import planner

    step_of = {planner._nid(s): s["n"] for s in v.get("plan") or []}
    return [{"node": n["id"], "step": step_of.get(n["id"]), "entry": str(n.get("entry") or ""),
             "item": str(x.get("item") or ""), "name": str(x.get("name") or ""),
             "item_kind": str(x.get("kind") or ""), "port": str(x.get("port") or "")}
            for n in wf.get("nodes") or [] if isinstance(n, dict)
            for x in n.get("library") or [] if isinstance(x, dict)]


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    m = _PLAN.match(path)
    if not m or m.group(2) != "plan":
        return False
    version = None
    if query.get("version"):
        raw = str(query["version"][0])
        if not re.fullmatch(r"[0-9]{1,6}", raw):
            handler._json(400, {"error": tr("The plan's version is a number.")})
            return True
        version = int(raw)
    handler._json(*plan_form(handler.state, m.group(1), version))
    return True


# Returns: (status, POST /api/agents/c/<id>/licence-forget {entry}): forgets the licence answer
#   about ``entry`` remembered for the project of conversation ``cid`` (and this conversation's
#   own answer when it was the one remembered): 200 {"ok": True, "licence_remembered"}; 404 for
#   no such conversation; 400 when there is nothing to forget.
def licence_forget(cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner

    entry = str((body or {}).get("entry") or "").strip() if isinstance(body, dict) else ""
    if not entry:
        return 400, {"error": tr("Name the entry whose remembered answer to forget.")}
    try:
        v = planner.forget_licence(cid, entry)
    except conversation.AgentError as exc:
        missing = "cannot be read" in str(exc) or "is not a" in str(exc)
        return (404, {"error": tr("There is no such conversation with Haskap.")}) if missing \
            else (400, {"error": str(exc)[:1].upper() + str(exc)[1:] + "."})
    return 200, {"ok": True, "licence_remembered": v.get("licence_remembered") or []}


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    m = _PLAN.match(path)
    if not m or m.group(2) == "plan":
        return False
    if m.group(2) == "licence-forget":
        handler._json(*licence_forget(m.group(1), body))
        return True
    if m.group(2) == "protected":
        handler._json(*unmatched(handler.state, m.group(1), body))
        return True
    handler._json(*start(handler.state, m.group(1), body))
    return True
