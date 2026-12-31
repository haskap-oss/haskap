# harness/haskap_agents/saving.py
# Purpose: The one way to save something in a chat: the planner's tool with which Haskap says what the
#   person's "save this" would be (propose_save), what else it could be, and saving it from the one card
#   the chat shows.
# Used by: harness.haskap_agents.planner (its tools, its turns), harness.custom_entries.shown (the card),
#   harness.ui.custom_entries_routes (Save), tests/custom_entries/test_save_card.py.
#
# One question decides what it is: without the model, is there still something that runs?
#   * Instructions for a model are a saved agent; one that leads other agents by the person's
#     instructions is one too, whichever client it is (harness.catalog.custom).
#   * Steps to repeat in a fixed order are a saved workflow (harness.haskap_agents.workflow_recipes).
#   * A program is a custom entry (harness.custom_entries.making).
#   * Instructions with a program are an agent that has the program as its tool: the agent is saved, the
#     program is made a custom entry, and once the person added it the agent has it. Nobody else is
#     offered it unless the person says so on the card.
# The person never has to choose, but may: the card lets them change what it is, and says why it cannot
# be one of them. It keeps nothing of its own but what was gathered: each kind is saved where it always is.
#
# It is quiet: Haskap offers it only when the person's own words ask (checked here, as remember's are),
# or by itself once, when they kept a run's result that is a program nothing in the catalog covers
# (making.offer). What the person said Not now to is not offered again.
#
# A new custom entry (New entry in the Catalog, or a program that is only an idea yet, which an agent
# writes) is offered the same way; its card says what it is made of and who makes it, and has Start
# (kind "make"). Until then nothing starts and nothing of the folder or repository it names is read.
#
# Custom entries are one of Haskap's Experiments (harness.custom_entries.registry.on). While those are off
# this saves agents and workflows alone: the tool knows no other kind, nothing is offered after a run, and a
# program that was offered before is not shown (it is there again once they are on).

from __future__ import annotations

import contextlib
import secrets
import time
from pathlib import Path

from harness.custom_entries import making, planning, registry, store
from harness.custom_entries.refusals import CustomRefused
from harness.haskap_agents import standing, tools
from harness.runtime.data_copy import deepcopy
from harness.ui.words import in_english, said_error_text, tr

NAME = "propose_save"
KINDS = ("agent", "workflow", "entry")
# The longest name of something saved here: what every kind takes.
NAME_MAX = 48
# How long a chat goes on saying that something was saved, with nothing more to offer there.
SAID_S = 3600
_STR = {"type": "string"}
SCHEMA = tools._obj({
    "as": {"type": "string", "enum": list(KINDS)},
    "asked": {**_STR, "description": "Their exact words"},
    "name": _STR,
    "about": {**_STR, "description": "What it does, or what to change"},
    "agent": {"type": "object", "description": "propose_agent's fields"},
    "workflow": {"type": "object", "description": "propose_reusable_workflow's "
                                                  "(else the plan)"},
    "from": {"type": "string", "enum": ["run", "folder", "repo", "idea", "entry"]},
    "at": {**_STR, "description": "Its run id (default: the last), full path, GitHub "
                                  "address or entry id"}},
    ["as", "asked", "name"])
SAID = "Offer to save something, or to make or change a custom entry, when they ask (guide saving)."
# The tool while the Experiments are off: of agents and workflows alone.
SAID_OFF = "Offer to save something as their agent or workflow, when they ask (guide saving)."
# What the planner is told when it offers a program then.
OFF = ("Keeping a program in the Catalog is one of Haskap's Experiments, and they are off. Tell the person so "
       "in one sentence, with where they turn them on: Settings, System, Experiments.")


# ------------------------------------------------------------------ the planner's tool

# Returns: The kinds something can be saved as now.
def kinds() -> tuple[str, ...]:
    return KINDS if registry.on() else tuple(k for k in KINDS if k != "entry")


# Returns: SCHEMA for the kinds there are now.
def _schema() -> dict:
    if registry.on():
        return SCHEMA
    props = {k: v for k, v in SCHEMA["properties"].items() if k not in ("from", "at")}
    return {**SCHEMA, "properties": {**props, "as": {"type": "string", "enum": list(kinds())}}}


# Returns: What the planner offers to save (``a``), checked, as the chat keeps it: {"as", "name",
#   "about", "from" (making.gather's, or None), "agent" (Planner.agent_of's record, or None),
#   "workflow" (workflow_recipes.made's record, or None)}.
# Errors: CustomRefused; ValueError, in the planner's words.
def _asked(conv, a: dict) -> dict:
    if standing.person_source(conv, str(a.get("asked") or "")) is None:
        raise ValueError("The person did not say that. Offer this only when they ask to save, "
                         "keep, make or change something, and give their exact words in asked.")
    kind = str(a.get("as") or "")
    if kind not in KINDS:
        raise ValueError(f"as is {' or '.join(kinds())}.")
    if not registry.on() and (kind == "entry" or a.get("from")):
        raise ValueError(OFF)
    name = making.confined_line(str(a.get("name") or ""))[:NAME_MAX].strip()
    about = str(a.get("about") or "").strip()
    if len(about) > making.MAX_ABOUT:
        raise ValueError(f"about has {len(about)} characters: at most {making.MAX_ABOUT}.")
    src = planning.source(conv, a) if a.get("from") else None
    if src is not None and src["kind"] == "entry":
        return _of_entry(src, about)
    if len(name) < 2:
        raise ValueError("Give it a name.")
    out = {"as": kind, "name": name, "about": about, "from": src, "agent": None, "workflow": None}
    if isinstance(a.get("agent"), dict) and a["agent"]:
        given = {"purpose": about, "description": about[:160], **a["agent"], "name": name}
        out["agent"], why = conv.agent_of(given)
        if why:
            raise ValueError("Its agent: " + why)
    if isinstance(a.get("workflow"), dict) and a["workflow"]:
        from harness.haskap_agents import workflow_recipes

        out["workflow"], why = workflow_recipes.made(
            conv, {"description": about[:160] or name, **a["workflow"], "name": name})
        if why:
            raise ValueError("Its workflow: " + why)
    if kind == "entry":
        if src is None:
            raise ValueError("A custom entry is a program that runs without a model: say where it "
                             "is (from, at), or from: idea when it is still to be written. "
                             "Instructions for an agent, also one that leads others, are saved as an "
                             "agent.")
        if src["kind"] == "idea" and not about:
            raise ValueError("Say in about everything the program should do: it is all that the "
                             "agent who writes it is told.")
        refused = store.name_refusal(name, "")
        if refused is not None:
            raise refused
    _none_shown_already(conv, kind, name, out)
    if kind == "agent" and out["agent"] is None:
        raise ValueError("Give its instructions in agent.")
    if kind == "workflow" and out["workflow"] is None and not conv.doc.get("plan"):
        raise ValueError("This chat has no plan: give its steps in workflow.")
    return out


# Raises ValueError when the chat already shows, with a Save of its own, what is offered as ``kind``
#   (propose_agent's card, propose_reusable_workflow's piece), so that there are never two.
def _none_shown_already(conv, kind: str, name: str, out: dict) -> None:
    for of, key, card in (("agent", "agent", "Save agent"), ("workflow", "recipe", "Save workflow")):
        held = conv.doc.get(key)
        if kind != of or not isinstance(held, dict) or held.get("saved"):
            continue
        its = str(held.get("name") or (held.get("fields") or {}).get("name") or "")
        if out[of] is None or its.casefold() == name.casefold():
            raise ValueError(f"The {of} you proposed is shown already, with {card}: say that.")


# Returns: What is asked of custom entry ``src`` that is there: a change (``about``), or, for one that
#   only one agent uses, that plans and the other agents may use it too.
def _of_entry(src: dict, about: str) -> dict:
    alone = store.only_for(src["slug"])
    if not about and not alone:
        raise ValueError("Say in about what should change.")
    v = store.view(src["slug"])
    return {"as": "entry", "name": v.authored.name if v.authored else src["slug"], "about": about,
            "from": src, "agent": None, "workflow": None, **({} if about else {"share": alone})}


# Returns: The planner's tool that offers to save something: it saves and starts nothing, in every
#   approval mode; the person does, from the card in the chat.
def specs(conv) -> list[tools.Spec]:
    def propose(a: dict) -> tuple[str, bool]:
        try:
            got = _asked(conv, a)
        except CustomRefused as exc:
            with in_english():
                return f"Not offered: {said_error_text(exc)}", True
        except ValueError as exc:
            return f"Not offered: {exc}", True
        with conv.mu:
            conv.doc["save"] = {"id": "asked:" + secrets.token_hex(8), "at": time.time(), **got,
                                "saved": None}
        if _makes(conv.doc, got):
            return ("Offered: the person sees one card in this chat with its name, what it does, what "
                    "it is made of and which agent makes it, and only they start it, with Start. "
                    "Nothing is made or read before that. Tell them so in one sentence, and plan "
                    "nothing for it."), False
        return ("Offered: the person sees one card in this chat that says what it will be saved as, "
                "where they can change that and its name, and only they save it. Tell them so in "
                "one sentence, and plan nothing for it."), False

    return [tools.Spec(NAME, SAID if registry.on() else SAID_OFF, _schema(), propose)]


# Returns: Once, on Haskap's first turn after the person saved something from the card, what they saved
#   it as; "" otherwise. Marks it told.
def note(conv) -> str:
    with conv.mu:
        saved = (conv.doc.get("save") or {}).get("saved")
        if not isinstance(saved, dict) or saved.get("told") \
                or saved["as"] == "entry" and not registry.on():
            return ""
        saved["told"] = True
    what = {"agent": "as their agent", "workflow": "as their workflow (list_saved_workflows)",
            "entry": ""}[saved["as"]]
    if not what:
        return (f"[System] The person pressed the card's button: an agent is making {saved['name']} a "
                "custom entry now. The card says so already, and how it goes.\n\n")
    return (f"[System] The person chose Save on the card: {saved['name']} is saved {what}. The card "
            "says so already.\n\n")


# ------------------------------------------------------------------ what the card shows

# Returns: What conversation view ``v`` offers to save now (what _asked gives, with "id", and "need"
#   for one Haskap offers by itself), or None: nothing, or the person saved it or said Not now to it.
def wants(state, v: dict) -> dict | None:
    held = v.get("save") if isinstance(v.get("save"), dict) else None
    if not registry.on():
        return held if held is not None and not (held["as"] == "entry" or held["from"] or _done(held)
                                                 or store.declined(held["id"])) else None
    if held is not None and not store.declined(held["id"]) and not _done(held):
        return held
    found = making.offer(state, v)
    if found is None or held is not None and held.get("from") == found["from"]:
        return None                     # (The same result, saved or declined under another name.)
    return {"id": found["key"], "as": "entry", "name": found["name"], "about": "",
            "from": found["from"], "agent": None, "workflow": None, "need": found["need"],
            "saved": None}


# Returns: Whether offer ``held`` is saved with nothing more to come of it here (a program goes on as
#   an entry that is made, checked and added).
def _done(held: dict) -> bool:
    saved = held.get("saved")
    return isinstance(saved, dict) and not (held.get("from") and saved["as"] != "workflow")


# Returns: What was saved last from this chat's card, as the card says it for a while, or None.
def just_saved(v: dict) -> dict | None:
    held = v.get("save") if isinstance(v.get("save"), dict) else {}
    saved = held.get("saved")
    if not _done(held) or time.time() - float(saved.get("at") or 0) > SAID_S:
        return None
    return {"kind": "saved", **{k: saved[k] for k in ("as", "id", "name")}}


# Returns: Why ``w`` (wants') cannot be saved as each of the kinds there are, in one sentence of the person's
#   language; "" for one it can. ``v``: the conversation's view.
def possible(v: dict, w: dict) -> dict[str, str]:
    out = {"agent": "" if w["agent"] else
            tr("It cannot be an agent: there are no instructions here for one to follow."),
            "workflow": "" if w["workflow"] or v.get("plan") and v.get("task") else
            tr("It cannot be a workflow: there are no steps here to repeat."),
            "entry": "" if w["from"] else
            tr("It cannot be a custom entry: nothing here runs without a model.")}
    return {k: out[k] for k in kinds()}


# Returns: Whether ``w`` (wants', in conversation ``v``: its view or record) is a new custom entry to
#   make, not something of the chat to save: one of New entry, or whose program is still to be written.
def _makes(v: dict, w: dict) -> bool:
    return w["as"] == "entry" and not (w["agent"] or w["workflow"] or "need" in w) and (
        v.get("intent") == "entry" or (w["from"] or {}).get("kind") == "idea")


# Returns: The card of ``w`` (wants') in conversation view ``v``: {"kind": "save", or "make" for a new
#   entry (_makes), "offer", "as", "name", "need", "from", "place" (planning.place), "about", "kinds"
#   (possible's), "agent" ({"instructions", "tools",
#   "skills"}), "steps" ([words]), "maker" (who would make its program an entry: _maker's)}.
def card(state, v: dict, w: dict) -> dict:
    a, wf = w["agent"], w["workflow"]
    steps = (wf["steps"] if wf else v.get("plan")) or []
    return {"kind": "make" if _makes(v, w) else "save", "offer": w["id"], "as": w["as"],
            "name": w["name"], "need": w.get("need") or "", "from": w["from"],
            "place": planning.place(w["from"]), "about": w["about"],
            "kinds": possible(v, w),
            "agent": {"instructions": a["fields"]["instructions"],
                      "tools": [str(t.get("label") or "") for t in a["tools"]],
                      "skills": [str(s.get("name") or s.get("skill") or "") for s in a["skills"]]}
            if a else None,
            "steps": [str(s.get("title") or s.get("does") or s.get("name") or "") for s in steps],
            "maker": _maker(state, str(v.get("connection") or "")) if w["from"] else None}


# Returns: Who makes a program an entry when Save is chosen on the model ``connection``: {"agent",
#   "model", "usd" (its spending limit, 0 when the model spends none)}, or None when nobody here can.
def _maker(state, connection: str) -> dict | None:
    from harness.ui import host_runs

    usual = making.usual(connection)
    who = next((x for x in making.agents() if x["id"] == usual["agent"] and x["installed"]), None)
    if who is None or not usual["model"]:
        return None
    return {"agent": who["name"], "model": usual["model"].partition("/")[2],
            "usd": making.usual_usd(state) if host_runs.may_spend([usual["model"]]) else 0}


# ------------------------------------------------------------------ Save

# Saves what conversation ``cid`` offers, where its kind is always saved.
# Inputs: body {"offer" (the card's), "as" (KINDS), "name", "everyone" (an agent's program: plans and
#   other agents may use it too), "request_id"}.
# Returns: (200, {"ok"} and, when a run started, "run_id"), or (status, {"error"}) with nothing saved.
def save(state, cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner

    conv = conversation.load(planner.Planner, cid)
    v = conv.view()
    w = wants(state, v)
    if w is None or w["id"] != str(body.get("offer") or ""):
        return 409, {"error": tr("There is nothing to save here any more.")}
    if w.get("share"):
        store.only(w["from"]["slug"], "")
        store.decline(w["id"])
        return 200, {"ok": True}
    kind = str(body.get("as") or w["as"])
    if kind not in kinds():
        return 400, {"error": tr("Choose what to save it as.")}
    why = possible(v, w)[kind]
    if why:
        return 409, {"error": why}
    name = making.confined_line(str(body.get("name") or w["name"]))[:NAME_MAX].strip()
    if len(name) < 2:
        return 400, {"error": tr("Give it a name.")}
    status, out = {"agent": _agent, "workflow": _workflow, "entry": _entry}[kind](
        state, conv, v, w, name, body)
    if status not in (200, 202):
        return status, out
    if not (out.get("repeated") and w.get("saved")):      # (Pressed twice: it is kept already.)
        _keep(conv, w, kind, name, out, body.get("everyone") is True)
    return 200, {"ok": True, "run_id": out.get("run_id") or ""}


# Keeps in the chat that ``w`` was saved as ``kind``, called ``name`` (``out``: what saving answered).
def _keep(conv, w: dict, kind: str, name: str, out: dict, everyone: bool = False) -> None:
    with conv.mu:
        conv.doc["save"] = {**deepcopy(w), "as": kind, "name": name, "everyone": everyone,
                            "at": w.get("at") or time.time(),
                            "saved": {"as": kind, "id": out.get("id") or "",
                                      "name": out.get("name") or name, "at": time.time()}}
    conv.save()


# Starts making what conversation ``cid`` offers with another agent, model, limit or words than the card's
#   (the page's ceMake; ``body``: making.start's), of exactly the program the offer names.
# Returns: making.start's, or (409, {"error"}) when that offer is not there any more.
def make(state, cid: str, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, planner

    conv = conversation.load(planner.Planner, cid)
    w = wants(state, conv.view())
    if w is None or w["id"] != str(body.get("offer") or "") or not w["from"]:
        return 409, {"error": tr("There is nothing to save here any more.")}
    status, out = making.start(state, {**body, "from": w["from"], "conversation": cid})
    if status == 202 and not w.get("saved") and w["from"]["kind"] != "entry":
        _keep(conv, w, "entry", making.confined_line(str(body.get("name") or w["name"])), out)
    return status, out


# Saves it as an agent of the person's; its program, when it has one, is first made an entry.
def _agent(state, conv, v: dict, w: dict, name: str, body: dict) -> tuple[int, dict]:
    from harness.catalog import custom

    fields = {**w["agent"]["fields"], "name": name}
    problems = custom.check_new(fields)
    if problems:
        return 409, {"error": " ".join(p["message"] for p in problems)}
    out: dict = {}
    if w["from"]:
        status, out = _entry(state, conv, v, w, _program_name(w["from"], name), body)
        if status != 202:
            return status, out
    try:
        agent = custom.create(fields)
    except custom.AgentRefused as exc:
        return 409, {"error": " ".join(p["message"] for p in exc.problems)}
    return 200, {**out, "id": agent.id, "name": agent.name}


# Saves its steps, or the chat's plan as its card shows it, as a workflow of the person's.
def _workflow(state, conv, v: dict, w: dict, name: str, _body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import workflow_recipes
    from harness.haskap_agents.conversation import AgentError
    from harness.ui import saved_workflow_routes

    if w["workflow"] is None:
        status, out = saved_workflow_routes.save_plan(state, conv.id, {
            "task_version": (v.get("task") or {}).get("version"), "name": name})
        return status, out.get("saved") or out
    try:
        rec = workflow_recipes.keep(conv.id, {**w["workflow"], "name": name})
    except AgentError as exc:
        return 409, {"error": str(exc)}
    return 200, {"id": rec["id"], "name": rec["name"]}


# Starts the run that makes its program a custom entry, or writes it first (making.start).
def _entry(state, conv, v: dict, w: dict, name: str, body: dict) -> tuple[int, dict]:
    return making.start(state, {
        "from": w["from"], "name": name, "about": w["about"], "conversation": conv.id,
        "model": making.usual(str(v.get("connection") or ""))["model"], "offer": w["id"],
        "request_id": body.get("request_id") or ""})


# Returns: A name for the program ``src`` of the agent ``agent``: its folder's or repository's, when
#   no entry has it.
def _program_name(src: dict, agent: str) -> str:
    said = Path(str(src.get("path") or src.get("url") or "")).stem.replace("-", " ").replace("_", " ")
    name = making.confined_line(said)[:NAME_MAX].strip()
    name = name[:1].upper() + name[1:]
    return name if len(name) > 1 and store.name_refusal(name, "") is None \
        else f"{agent[:NAME_MAX - 5].strip()} tool"


# After the person added custom entry ``slug``, made for offer ``offer`` of conversation ``cid``: the
#   agent that was saved with it has it as its tool, alone unless the person said others may use it.
# Returns: Why the agent could not be given it, or "".
def added(cid: str, offer: str, slug: str) -> str:
    from harness.catalog import custom
    from harness.custom_entries import manifest
    from harness.haskap_agents import conversation, planner

    held: dict = {}
    with contextlib.suppress(conversation.AgentError):
        held = conversation.load(planner.Planner, cid).doc.get("save") or {} if cid else {}
    saved = held.get("saved") or {}
    if held.get("id") != offer or saved.get("as") != "agent":
        return ""
    agent = custom.get(str(saved.get("id") or ""))
    if agent is None:
        return ""                       # (Deleted meanwhile: it is an entry like any other.)
    entry = manifest.PREFIX + slug
    try:
        if entry not in agent.tools:
            custom.update(agent.id, {"tools": [*agent.tools, entry]})
    except custom.AgentRefused as exc:
        return " ".join(p["message"] for p in exc.problems)
    if not held.get("everyone"):
        store.only(slug, agent.id)
    return ""


__all__ = ("KINDS", "NAME", "added", "card", "just_saved", "make", "note", "possible", "save", "specs", "wants")
