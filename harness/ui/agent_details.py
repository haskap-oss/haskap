# harness/ui/agent_details.py
# Purpose: An agent's View details on Agents and workflows (page/myagents.js awViewDetails), and
#   the same for the agent Haskap proposed in a conversation: what it does, its tools, the skills
#   it carries grouped by the pack they come from (each with one line on what it does), what it
#   sees (its context), its limits, what it can touch, its instructions (for an agent of the
#   person's, editable on the page: saved as a new version through PUT /api/custom/agents/<id>,
#   harness.catalog.custom.update, the save Edit with Haskap uses) and where it is used. Every
#   sentence says what the code does for that kind of agent, and only that:
#   - Haskap: harness.haskap_agents.conversation (its session kept open between turns, the
#     ledger at the start of every turn, the kept summary and the recent messages for a new
#     session), planner (its tools), recall (search_memory), workspace (its own folder).
#   - A built-in guest: harness.haskap_agents.groupchat (a new session each turn, its brief),
#     floor (who is on what, its own last points); the Researcher: researcher (its own brief).
#   - An agent of the person's: as an @mentioned guest, groupchat (agent_instructions,
#     agent_limits); in a workflow step, harness.host.saved_agents (its words and skills as the
#     turn's notes, its limits) and its capabilities (harness.catalog.enforcement.
#     CAPABILITIES_SELECTABLE, the host agent's tools narrowed to them). Used in lists the saved
#     workflows with a step it does (harness.record.saved_workflows.users_of).
# Used by: harness.ui.agents_routes (GET /api/agents/<id>/details, GET
#   /api/agents/c/<cid>/agent-details), tests/ui/test_agent_details.py,
#   tests/ui/test_agents_page_ui.py.
#
# A details answer: {"id", "name", "kind" ("haskap", "guest", "researcher", "own" or
# "proposed"), "does", "tools": [label], "tools_note", "skills": [{"pack", "entry", "count",
# "skills": [{"name", "line"}]}], "skills_note", "context": [{"label", "text"}], "limits",
# "can_touch": [sentence], "instructions" (Markdown), "editable" (an agent of the person's),
# "version", "used_in": {"workflows": [name], "conversations": n or None}}. Nothing here makes a
# model request or changes anything.

from __future__ import annotations

import json
import re

from harness.haskap_agents.conversation import (
    HANDOFF_MESSAGES,
    IDLE_SECONDS,
    TURN_SECONDS,
)
from harness.ui.words import tr

# A turn's longest time, in minutes, as the words say it.
TURN_MINUTES = int(TURN_SECONDS // 60)


# Returns: Agent ``aid``'s details (Haskap, a built-in guest the person has not deleted, or an
#   agent of the person's), or None when it is none of them.
def details(aid: str) -> dict | None:
    from harness.catalog import agent_trash, custom
    from harness.haskap_agents import groupchat

    aid = str(aid or "")
    if aid in ("haskap", "spec"):
        return _haskap()
    if aid in groupchat.GUESTS and aid not in agent_trash.removed_guests():
        return _guest(groupchat.GUESTS[aid])
    a = custom.get(aid)
    if a is None:
        return None
    fields = {k: v for k, v in a.record().items() if k in custom.EDITABLE}
    out = _own(fields, home=a.home, kind="own")
    out.update(id=a.id, version=a.version, editable=True,
               used_in={"workflows": _workflows_using(a.id),
                        "conversations": _conversations_with(a.id)})
    return out


# Returns: The details of the agent Haskap proposed (a conversation's "agent": {version, fields,
#   edit_of, ...}), from its proposed fields (an edit of an agent of the person's keeps that
#   agent's limits); None when nothing was proposed.
def of_proposal(prop: dict) -> dict | None:
    from harness.catalog import custom

    fields = dict((prop or {}).get("fields") or {})
    if not fields.get("name"):
        return None
    was = custom.get(str(prop.get("edit_of") or "")) if prop.get("edit_of") else None
    if was is not None:
        fields.setdefault("limits", was.limits.model_dump())
        fields.setdefault("template", was.template)
    home = custom.home_of(str(fields.get("template") or ""), fields.get("capabilities") or ())
    out = _own(fields, home=home, kind="proposed")
    out.update(id="", version=int(prop.get("version") or 0), editable=False,
               used_in={"workflows": [], "conversations": None})
    return out


# ----------------------------------------------------------------- Haskap

def _haskap() -> dict:
    from harness.haskap_agents.conversation import skill

    idle = IDLE_SECONDS // 60
    return {
        "id": "haskap", "name": "Haskap", "kind": "haskap", "version": 0, "editable": False,
        "does": tr("Talks with you about what you want, then makes the plan and the workflow "
                   "that runs it, from the catalog's open-source projects."),
        "tools": [tr("Read the catalog"), tr("Search skills"), tr("Check machines"),
                  tr("Ask you questions"), tr("Propose a plan"), tr("Propose a workflow"),
                  tr("Propose an agent"), tr("Invite guests"), tr("Ask the Researcher"),
                  tr("Keep your standing requests"), tr("Search memory"),
                  tr("Show deliverables and propose run changes"), tr("Read attached files"),
                  tr("Its own workspace"), tr("Find files in your Library"),
                  tr("Remember (with project memory)")],
        "tools_note": tr("Haskap's own tools are its only tools."),
        "skills": [],
        "skills_note": tr("It carries no skills of its own: it searches every catalog skill "
                          "pack with its search tool when it plans."),
        "context": [
            {"label": tr("Each turn it sees"),
             "text": tr("its instructions, then the conversation's record (the task, decisions, "
                        "standing requests, the plan, runs, deliverables, the pull request, open "
                        "questions and who is in the chat), then the message. Its session stays "
                        "open between turns, so it keeps its own thread.")},
            {"label": tr("Files"),
             "text": tr("the files attached to the conversation and the Library items given to "
                        "it, as read-only copies; its own workspace folder for the "
                        "conversation, for notes and results.")},
            {"label": tr("Memory"),
             "text": tr("with project memory on, the project's memory (Settings, Memory) and "
                        "what you ask it to remember. It can search what was said in this "
                        "conversation, or in every conversation you had with Haskap.")},
            {"label": tr("Long conversations"),
             "text": tr("older messages fold into a kept summary. A new session (after a "
                        "restart, or {idle} minutes idle) is given the record, the summary, then "
                        "the most recent {n} messages word for word.", idle=idle,
                        n=HANDOFF_MESSAGES)}],
        "limits": tr("Up to {minutes} minutes a turn. On a plan, the plan's own usage limits; on "
                     "an API key, the conversation's model requests (Settings, Execution) and "
                     "its spending limit.", minutes=TURN_MINUTES),
        "can_touch": [
            tr("Reads the catalog and the files given to the conversation, read-only."),
            tr("Writes and runs commands only in its own workspace folder: confined, with no "
               "network, after Haskap's risky-command check."),
            tr("None of its tools reach your accounts, keys or sign-ins.")],
        "instructions": skill("task_planner.md"),
        "used_in": {"workflows": [], "conversations": _conversation_count()}}


# ----------------------------------------------------------------- a built-in guest

def _guest(g) -> dict:
    from harness.haskap_agents import groupchat

    if g.kind == "researcher":
        return _researcher(g)
    try:
        said = groupchat.instructions(g)
    except Exception:  # noqa: BLE001 - its skill's source is not here: its frame, and why
        src = groupchat.source_of(g)
        # (The frame is the agent's own text, in English; the sentence after it is the person's.)
        said = groupchat.frame(g) + "\n\n" + tr(
            "Its skill, {skill} from {source}, is given to it unmodified from the catalog. Its "
            "source is not on this computer yet, so its text cannot be shown here.",
            skill=g.skill, source=src.get("name") or g.entry)
    return {
        "id": g.id, "name": g.name, "kind": "guest", "version": 0, "editable": False,
        "does": g.does,
        "tools": [tr("Read the catalog"), tr("Claim a topic"), tr("Give its verdict")],
        "tools_note": tr("Haskap's tools are its only tools."),
        "skills": _packs([{"entry": g.entry, "skill": g.skill}]),
        "skills_note": tr("Its skill is given to it whole, as written, at the start of each "
                          "turn."),
        "context": _guest_context(),
        "limits": _guest_limits(),
        "can_touch": [
            tr("Only Haskap's tools: reading the catalog, claiming its topic and giving its "
               "verdict."),
            tr("No files, commands or web."),
            tr("None of its tools reach your accounts, keys or sign-ins.")],
        "instructions": said,
        "used_in": {"workflows": [], "conversations": _conversations_with(g.id)}}


# Returns: What a critic guest (and a saved agent @mentioned in a conversation) sees, in rows.
def _guest_context(*, own: bool = False) -> list[dict]:
    sees = tr("a new session with its instructions and the skills it carries, the task with its "
              "plan and alternatives (before there is a plan, the request and Haskap's "
              "questions), who is on what in the chat with each agent's last point, what it said "
              "earlier here, and the message it answers. It never sees the rest of the "
              "conversation.") if own else \
        tr("a new session with its instructions and skill, the task with its plan and "
           "alternatives (before there is a plan, the request and Haskap's questions), who is on "
           "what in the chat with each agent's last point, what it said earlier here, and the "
           "message it answers. It never sees the rest of the conversation.")
    return [
        {"label": tr("Each turn it sees"), "text": sees},
        {"label": tr("Files"), "text": tr("none: it has no file tools in a conversation.")},
        {"label": tr("Memory"),
         "text": tr("within one conversation, its topic and its last three points, given back "
                    "if it leaves and is brought in again; nothing between conversations. When "
                    "the conversation uses project memory, the project facts Settings, Memory "
                    "gives to agents you invite.")},
        {"label": tr("Long conversations"),
         "text": tr("no change for it: it never reads the conversation, only what is listed "
                    "above.")}]


def _guest_limits() -> str:
    return tr("Up to {minutes} minutes a turn. On a plan, the plan's own usage limits; on an API "
              "key, the conversation's spending limit.", minutes=TURN_MINUTES)


def _researcher(g) -> dict:
    from harness.haskap_agents import groupchat

    return {
        "id": g.id, "name": g.name, "kind": "researcher", "version": 0, "editable": False,
        "does": g.does,
        "tools": [tr("Quick answer (GPT Researcher)"), tr("Deep research (GPT Researcher)"),
                  tr("Web search"), tr("Read a page"), tr("Give its answer")],
        "tools_note": tr("Haskap's tools are its only tools."),
        "skills": [{"pack": "Haskap", "entry": "", "count": 1, "skills": [
            {"name": "researcher",
             "line": tr("Haskap's own skill for answering from the web with numbered "
                        "citations.")}]}],
        "skills_note": tr("Its know-how is Haskap's own skill file; it runs GPT Researcher as a "
                          "catalog entry."),
        "context": [
            {"label": tr("Each turn it sees"),
             "text": tr("a new session with its instructions, what the conversation is about "
                        "(its request and the task's title), its last five answers here with "
                        "their sources, and the question. It never sees the rest of the "
                        "conversation.")},
            {"label": tr("Files"), "text": tr("none of yours.")},
            {"label": tr("Memory"),
             "text": tr("within one conversation, its earlier answers, so a follow-up keeps its "
                        "thread; nothing between conversations.")},
            {"label": tr("Long conversations"),
             "text": tr("no change for it: it never reads the conversation.")}],
        "limits": _guest_limits(),
        "can_touch": [
            tr("Searches the web and reads pages through Haskap's recorded search and fetch."),
            tr("Runs GPT Researcher as a catalog entry, with the controls every run has."),
            tr("No files of yours. None of its tools reach your accounts, keys or sign-ins.")],
        "instructions": groupchat.instructions(g),
        "used_in": {"workflows": [], "conversations": _conversations_with(g.id)}}


# ----------------------------------------------------------------- an agent of the person's

# Returns: The details of an agent of the person's from its ``fields`` (harness.catalog.custom's
#   EDITABLE fields), its home profile ``home`` (its limits' defaults).
def _own(fields: dict, *, home: str, kind: str) -> dict:
    from harness.catalog import custom
    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

    chosen = [c for c in fields.get("capabilities") or () if c in caps]
    lim = fields.get("limits") if isinstance(fields.get("limits"), dict) else {}
    top: dict = {}
    try:
        base = custom._library().profiles.get(home)
        top = custom.limits_max(base) if base is not None else {}
    except Exception:  # noqa: BLE001 - unreadable defaults: the run's
        top = {}
    req = int(lim.get("requests_per_call") or top.get("requests_per_call") or 40)
    minutes = int(lim.get("timeout_minutes") or top.get("timeout_minutes") or 90)
    own_lim = bool(lim.get("requests_per_call") or lim.get("timeout_minutes"))
    limits = tr("Up to {requests} model requests and {minutes} minutes each time it is used (its "
                "own limits).", requests=req, minutes=minutes) if own_lim else \
        tr("Up to {requests} model requests and {minutes} minutes each time it is used (the "
           "defaults).", requests=req, minutes=minutes)
    if minutes > TURN_MINUTES:
        limits += " " + tr("In a conversation, at most {minutes} minutes a turn.",
                           minutes=TURN_MINUTES)
    step = [tr("{tool}: {what}", tool=caps[c].label, what=_lower_first(caps[c].summary))
            for c in chosen]
    touch = [tr("In a conversation: only Haskap's tools, reading the catalog and claiming its "
                "topic; no files, commands or web there.")]
    if step:
        touch.append(tr("In a workflow step, in its own sandbox: {what}", what=" ".join(
            s if s.endswith(".") else s + "." for s in step)))
    else:
        touch.append(tr("In a workflow step: no tools of its own."))
    if "web_access" in chosen:
        touch.append(tr("The web only through Haskap's own search and fetch tools."))
    if "run_commands" in chosen:
        touch.append(tr("Its commands run without your keys or sign-ins in their environment."))
    touch.append(tr("Its tools are given none of your accounts, keys or sign-ins."))
    return {
        "name": str(fields.get("name") or ""), "kind": kind,
        "does": str(fields.get("purpose") or fields.get("description") or ""),
        "tools": [caps[c].label for c in chosen],
        "tools_note": tr("In a conversation it uses only Haskap's catalog readers and claims a "
                         "topic; these tools work when a workflow uses it for a step."),
        "skills": _packs(fields.get("skills") or []),
        "skills_note": tr("Each skill is given to it whole, as written, every time it is used."),
        "context": _own_context(chosen),
        "limits": limits,
        "can_touch": touch,
        "instructions": str(fields.get("instructions") or ""),
    }


# Returns: What an agent of the person's with capabilities ``chosen`` sees, in rows: in a
#   conversation as an @mentioned guest (groupchat.brief), and in a workflow step.
def _own_context(chosen: list[str]) -> list[dict]:
    rows = _guest_context(own=True)
    first, memory, longer = rows[0], rows[2], rows[3]
    files = tr("none in a conversation: it has no file tools there.")
    if "read_files" in chosen:
        files += " " + (tr("In a workflow step, its own copy of the work, which it can change.")
                        if "edit_files" in chosen else
                        tr("In a workflow step, its own copy of the work, read-only."))
    step = tr("its purpose, instructions and skills are added to the step's own instructions, "
              "with what the project's other conversations found when the project shares "
              "context.") if "project_context" in chosen else \
        tr("its purpose, instructions and skills are added to the step's own instructions.")
    return [{"label": tr("In a conversation, each turn it sees"), "text": first["text"]},
            {"label": tr("In a workflow step"), "text": step},
            {"label": tr("Files"), "text": files}, memory, longer]


def _lower_first(s: str) -> str:
    s = str(s or "").strip()
    return s[:1].lower() + s[1:] if s else s


# ----------------------------------------------------------------- skills

# Returns: Skill refs ``refs`` ([{"entry", "skill"}]) grouped by their pack in order: [{"pack"
#   (its name), "entry", "count", "skills": [{"name", "line" (its first sentence from the
#   catalog's skills file, data/tool_search/skills.json)}]}].
def _packs(refs) -> list[dict]:
    from harness.haskap_agents import catalog_view

    lines = _skill_lines()
    out: dict[str, dict] = {}
    for r in refs:
        r = dict(r) if not isinstance(r, dict) else r
        entry, name = str(r.get("entry") or ""), str(r.get("skill") or "")
        if not entry or not name:
            continue
        if entry not in out:
            try:
                pack = catalog_view.skill_facts(entry, name).get("pack") or entry
            except Exception:  # noqa: BLE001 - a pack's name is only words
                pack = entry
            out[entry] = {"pack": pack, "entry": entry, "count": 0, "skills": []}
        out[entry]["skills"].append({"name": name, "line": lines.get((entry, name), "")})
        out[entry]["count"] += 1
    return list(out.values())


# Returns: {(entry, skill): its first sentence} from the catalog's skills file ({} when it cannot
#   be read).
def _skill_lines() -> dict:
    try:
        from harness.tool_search import library

        doc = library.read_skills()
    except Exception:  # noqa: BLE001 - no lines: the names alone
        return {}
    out = {}
    for eid, e in (doc.get("entries") or {}).items():
        for s in (e or {}).get("skills") or []:
            text = " ".join(str(s.get("description") or "").split())
            first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
            out[(eid, str(s.get("name") or ""))] = first[:180]
    return out


# ----------------------------------------------------------------- where it is used

# Returns: The names of the saved workflows that use agent ``aid``: those of the person's saved
#   and imported workflows with a step it does (harness.record.saved_workflows.users_of), then
#   those of the earlier Designer's store that still name it (harness.workflow.custom_workflows
#   .users_of), each once; a store that cannot be read gives none.
def _workflows_using(aid: str) -> list[str]:
    from harness.record import saved_workflows
    from harness.workflow import custom_workflows as cw

    out: list[str] = []
    for users in (saved_workflows.users_of, cw.users_of):
        try:
            out += list(users(aid))
        except Exception:  # noqa: BLE001,S112 - the list is a convenience
            continue
    return list(dict.fromkeys(out))


# Returns: The conversation records with Haskap, each as read from the store (unreadable ones
#   left out).
def _records() -> list[dict]:
    from harness.haskap_agents import conversation

    folder = conversation.store()
    out = []
    for f in folder.glob("planner-*.json") if folder.is_dir() else ():
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            out.append(doc)
    return out


# Returns: How many conversations with Haskap agent ``aid`` has been in (joined, now or before);
#   None when they cannot be read.
def _conversations_with(aid: str) -> int | None:
    try:
        return sum(1 for d in _records()
                   if any(isinstance(g, dict) and g.get("id") == aid for g in d.get("guests") or [])
                   or any(isinstance(m, dict) and m.get("guest") == aid
                          for m in d.get("messages") or []))
    except Exception:  # noqa: BLE001 - not known
        return None


# Returns: How many conversations with Haskap there are; None when they cannot be read.
def _conversation_count() -> int | None:
    try:
        return len(_records())
    except Exception:  # noqa: BLE001 - not known
        return None
