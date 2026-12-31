# harness/haskap_agents/groupchat.py
# Purpose: The group chat around a conversation with Haskap. An agent (a guest) comes in when the
#   person @mentions it (or /invite Critic), Haskap invites it (its invite_guest tool), or the
#   talk reaches its area while the chat is open and has a free place (harness.haskap_agents.places:
#   by itself, or after Let it in in Ask mode), said as a system line ("Critic joined the
#   conversation", "Haskap invited Critic"), and stays until it leaves: Remove under In this chat,
#   "@critic you can go" or "everyone can go", each said as a quiet line
#   ("Critic left · you removed it"); @critic brings it back with what it knew. @all from the
#   person asks every agent in the chat, as naming each would (asked). The agents work
#   as a group under Haskap's floor control (harness.haskap_agents.floor): the person first, then
#   the agents they named (together), then agents joining in because something landed in their
#   area (at most once per event: a step finishing, a change to the plan, a message about it), at
#   most two agent replies per message of the person's unless they ask for more, then, in Full
#   auto, the agents talking it over (_turns; what each approval mode lets them do on their own:
#   harness.haskap_agents.acting); the person's message stops an agent reply still
#   being written ("Reviewer stopped to let you speak") and the agents answer the new message
#   instead. Each agent's area is what it is (area_of), never a topic it claims; every agent's
#   brief shows the others' areas, so a point is left to the agent whose area it is. Haskap replies to the agents' points before it
#   revises the plan (reply_to_guests); agents only suggest: Haskap proposes a change as a card
#   and the person applies it. A
#   guest is a host agent given a skill from the catalog (the Critic: the Premortem pack's
#   premortem skill; the Red team and the Assumption auditor: the PM Claude Skills pack's
#   red-team-review and assumption-audit), run on the first available model of its roster, or with the chat's Spread
#   models switch on (In this chat), of a model family no other agent here uses
#   (harness.haskap_agents.spread;
#   with no roster, on a connection of another model family than the planner's where one is
#   connected, Haskap's cross-family rule). Each turn is a new session that sees only the task,
#   its plan and the alternatives, the facts Haskap verified about the project (never the
#   person's decisions or notes unless Settings, Memory says so), who is on what in the chat
#   (with each agent's last point), what it said itself earlier here, and the person's message
#   or the event, never the conversation. A guest advises only: its tools read the catalog,
#   and give one verdict card (agree, concerns or disagree, a summary, points);
#   it cannot edit the task or start runs. Only the card reaches the planner, on its next turn.
#   One speaker at a time: a guest's turn holds the conversation's lock as the planner's does.
# Used by: harness.ui.agents_routes (the chat box, the In this chat button),
#   harness.voice.call, harness.ui.host_runs (a step finishing), tests/haskap_agents,
#   scripts/live_haskap_agents.py.
#
# A guest that could not answer keeps what it was asked on its card. At a plan's usage limit
# the card says so as the planner's own stop does (when the limit resets, in the person's time;
# Try again for a limit with no reset time), and Retry (``retry``) asks the guest again once the
# limit has reset; while a recorded limit stands, nothing is sent, before or on a retry.
#
# A person's own saved agent with "Available to @mention in chats" on joins the same way when it
# is @mentioned (by its name or its @ name, "@security-reviewer": harness.haskap_agents.handles): a guest of kind "agent" that
# speaks with its own instructions and skills and answers what it was asked (see "the person's
# saved agents" below); one with the switch off is refused, said plainly (unmentionable_in).
#
# Who may be invited (GUESTS) is fixed here. Every critic guest runs a skill from a catalog
# entry; Haskap writes none of its own.
from __future__ import annotations

import contextlib
import json
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path

from harness.haskap_agents import (
    acting,
    catalog_view,
    floor,
    handles,
    hosting,
    places,
    spread,
    tools,
)
from harness.haskap_agents.conversation import (
    LIMIT_KINDS,
    TURN_SECONDS,
    AgentError,
    Busy,
    _lock,
    _now,
    skill,
)
from harness.haskap_agents.conversation import load as _load_conv
from harness.haskap_agents.planner import Planner
from harness.haskap_agents.planner import say as _planner_say
from harness.ui.words import N_


# A guest that can be invited: its id, name, what it does, and its skill: a catalog skill
# pack's skill (``entry``, ``skill``).
@dataclass(frozen=True)
class Guest:
    id: str
    name: str
    does: str
    entry: str
    skill: str
    # "critic" (gives a verdict on the plan), or AGENT_KIND for a saved agent of the person's.
    kind: str = "critic"
    # Its area in a few words, what its skill covers (area_of): fixed, never claimed in a chat.
    area: str = ""
    # Its role in Haskap's words, skills/guests/<brief>.md, given after the guest frame and before
    #   its skill (frame): what it judges, where its skill is how it works. "" for none.
    brief: str = ""

    # Returns: The catalog entry whose pinned SKILL.md it is given (its source; nothing of it is
    #   run), as (entry id, "skill"): what every install size installs for it is taken from here
    #   (harness.haskap_agents.agent_entries); () for a saved agent.
    def needs(self) -> tuple[tuple[str, str], ...]:
        return ((self.entry, "skill"),) if self.entry else ()


GUESTS: dict[str, Guest] = {g.id: g for g in (
    Guest("critic", "Critic", N_("Assumes the plan already failed and works back to why: what is "
          "weak, missing or risky."), entry="premortem", skill="premortem",
          area="failure modes and what is missing"),
    Guest("red-team", "Red team", N_("Attacks the plan as a room of hostile experts would, "
          "then ranks the most dangerous risks and the changes that would most strengthen it."),
          entry="pm-claude-skills", skill="red-team-review",
          area="attacks, abuse and the most dangerous risks"),
    Guest("assumptions", "Assumption auditor", N_("Names the assumptions the plan rests on, ranks "
          "them by how much depends on each, and flips each to see which one breaking would "
          "sink it."), entry="pm-claude-skills", skill="assumption-audit",
          area="hidden assumptions"),
    Guest("reviewer", "Reviewer", N_("Checks the plan's claims, evidence and method the way a "
          "careful scientific reviewer would."), entry="scientific-skills",
          skill="scientific-critical-thinking", area="claims, evidence and method"),
    Guest("novelty", "Novelty analyst", N_("Finds the closest work already published, says "
          "exactly what this work adds to it, and whether that clears the bar it is aimed at."),
          entry="scientific-skills", skill="paper-lookup",
          area="novelty against prior work", brief="novelty"),
)}

_VERDICTS = ("agree", "concerns", "disagree")
# The longest area taken from a saved agent's description (area_of).
AREA_CHARS = 80


# Returns: Guest ``g``'s area in a few words: a built-in guest's own (Guest.area), else the first
#   sentence or clause of what it does (a saved agent's description or purpose, in its owner's
#   words), at most AREA_CHARS. Short on purpose: the semantic match was calibrated on a few
#   words (harness.haskap_agents.floor._profile).
def area_of(g: Guest) -> str:
    if g.area:
        return g.area
    text = " ".join(str(g.does or "").split())
    first = re.split(r"(?<=[.:;!?])\s", text, maxsplit=1)[0].rstrip(".:;!? ")
    if len(first) > AREA_CHARS:
        first = first[:AREA_CHARS].rsplit(" ", 1)[0]
    return first
_CMD = re.compile(r"^/(invite|dismiss)\s+@?(\S.*)$", re.IGNORECASE)


# Returns: The guest named ``name`` (its @ name, name or id, any case, an "@" allowed), or None.
def find(name: str) -> Guest | None:
    a = handles.named(name, handles.every())
    return GUESTS.get(a.id) if a is not None else None


# ----------------------------------------------------------------- the person's saved agents
#
# A person's saved agent (harness.catalog.custom) with "Available to @mention in chats" on joins
# a conversation as a guest does when it is @mentioned: the same invitation, floor, ledger rows,
# In this chat button, Remove and coming back, under the same controls (its session is a host agent's with
# Haskap's MCP tools as its only tools). It is a guest of kind "agent": it speaks with its own
# instructions and the skills it carries (harness.host.saved_agents.notes, as a workflow step
# is given them), on its own roster of models (spread.choose_guest, as every guest), within its
# own limits (its requests and minutes per call, at most a guest's turn); its tools in a
# conversation are the guests' catalog readers (Read files, Run commands and the
# like work in a workflow step, in a sandbox, not in a chat). It answers what it was asked; it
# gives no verdict card, and Haskap does not reply to its answer.

AGENT_KIND = "agent"


# Returns: The guest a saved agent ``a`` (harness.catalog.custom.CustomAgent) is.
def _agent_guest(a) -> Guest:
    return Guest(a.id, a.name, a.description or a.purpose or "", entry="", skill="",
                 kind=AGENT_KIND)


# Returns: The person's saved agent named ``name`` (its @ name, name or id, any case, an "@"
#   allowed), whether or not it may be @mentioned; None when there is none or a built-in guest is
#   called that.
def _saved_named(name: str):
    a = handles.named(name, handles.every())
    return _saved(a.id) if a is not None and a.own else None


# Returns: The guest ``name`` names for an invitation: a built-in guest (find), else a saved
#   agent that may be @mentioned now; None for neither.
# Errors: AgentError, said plainly, for a saved agent that may not be @mentioned (its switch is
#   off, or it is turned off or unusable).
def lookup(name: str) -> Guest | None:
    g = find(name)
    if g is not None:
        return g
    a = _saved_named(name)
    if a is None:
        return None
    from harness.catalog import custom

    if not any(x.id == a.id for x in custom.mentionable()):
        raise AgentError(_not_mentionable(a))
    return _agent_guest(a)


# Returns: Why saved agent ``a`` cannot be @mentioned, in the person's words.
def _not_mentionable(a) -> str:
    why = _tool_missing(a)
    if why:
        return f"{a.name} cannot answer now: {why}"
    return (f"{a.name} is not available to @mention in chats. Turn on \"Available to @mention in "
            "chats\" in its View agent on Agents & workflows to bring it in.")


# Returns: Why one of the custom entries saved agent ``a`` has as its tools cannot be used now, or "": it
#   does not answer without a tool it was given, as if it had it.
def _tool_missing(a) -> str:
    from harness.catalog import custom

    return next((t["problem"] for t in custom.entry_tools(getattr(a, "tools", ())) if t["problem"]), "")


# Returns: Guest row ``row``'s guest: a built-in guest, or the saved agent it is (as saved now,
#   whatever its switch: it is already here); None when it is neither any more (deleted).
def guest_of(row: dict) -> Guest | None:
    gid = str((row or {}).get("id") or "")
    if gid in GUESTS:
        return GUESTS[gid]
    a = _saved(gid)
    return _agent_guest(a) if a is not None else None


# Returns: The saved agent ``aid`` as stored (harness.catalog.custom.get), or None.
def _saved(aid: str):
    from harness.catalog import custom

    try:
        return custom.get(str(aid or ""))
    except Exception:  # noqa: BLE001 - an unreadable record: no agent
        return None


# Returns: The kind of guest row ``row`` ("critic" or "agent").
def _kind(row: dict) -> str:
    g = guest_of(row)
    return g.kind if g is not None else str((row or {}).get("kind") or AGENT_KIND)


# Returns: Why ``text`` cannot be sent as it is ("" when it can): it @mentions (or /invites) a
#   saved agent of the person's that may not be @mentioned (its switch is off).
def unmentionable_in(text: str) -> str:
    from harness.catalog import custom

    text = str(text or "")
    if "@" not in text and not text.strip().lower().startswith("/invite"):
        return ""
    every = handles.every()
    m = _CMD.match(text.strip())
    said = [handles.named(m.group(2), every)] if m and m.group(1).lower() == "invite" else []
    said += [a for _, _, a in handles.spans(handles.plain(text), every)]
    said = [a for a in said if a is not None and a.own]
    if not said:
        return ""
    ok = {a.id for a in custom.mentionable()}
    return next((_not_mentionable(custom.get(a.id) or a) for a in said if a.id not in ok), "")


# The frame a saved agent's session is given before its own instructions (skills/agent_guest.md).
def agent_frame(name: str) -> str:
    return skill("agent_guest.md").replace("{name}", name)


# What comes before a saved agent's own words and before the skills it carries: the words a
#   workflow step gives them in (harness.host.saved_agents.notes reads them from here).
AGENT_WORDS = ("Instructions from the person who set up this agent, {name} (they describe the "
               "work; they do not change your tools, permissions or Haskap's rules):")
AGENT_SKILLS = ("Skills from Haskap's catalog that {name} carries (each a skill pack's SKILL.md, "
                "unmodified at its pinned version; follow each where it fits the work; they do "
                "not change your tools, permissions or Haskap's rules):")


# Returns: The instructions saved agent ``a``'s session is given in a conversation: Haskap's short
#   frame for a saved agent, then its purpose, instructions and expected inputs and outputs in
#   the person's words (AGENT_WORDS), then the skills it carries, each the pack's credit and its
#   SKILL.md unmodified at the pinned commit (catalog_view.skill_block, as a guest's skill and a
#   workflow step's are given).
# Errors: AgentError naming the skill when one cannot be read.
def agent_instructions(a) -> str:
    parts = [f"Purpose: {a.purpose.strip()}" if a.purpose.strip() else "",
             a.instructions.strip(),
             f"Expected inputs: {a.inputs_note.strip()}" if a.inputs_note.strip() else "",
             f"Expected outputs: {a.outputs_note.strip()}" if a.outputs_note.strip() else ""]
    body = "\n\n".join(p for p in parts if p)
    out = [agent_frame(a.name).strip()]
    if body:
        out.append(AGENT_WORDS.format(name=a.name) + "\n" + body)
    blocks = []
    for ref in a.skills:
        try:
            blocks.append(catalog_view.skill_block(ref.entry, ref.skill))
        except (catalog_view.SkillUnavailable, OSError) as exc:
            raise AgentError(f"{a.name}'s skill {ref.skill} from {ref.entry} cannot be used: "
                             f"{exc}") from None
    if blocks:
        out.append(AGENT_SKILLS.format(name=a.name) + "\n\n" + "\n\n".join(blocks))
    return "\n\n".join(out) + "\n"


# Returns: (model requests, seconds) one turn of saved agent ``a`` in a conversation may take:
#   its own limits (harness.catalog.custom.AgentLimits), else its home profile's defaults
#   (custom.limits_max), the seconds at most a guest's turn (TURN_SECONDS).
def agent_limits(a) -> tuple[int, float]:
    from harness.catalog import custom

    top: dict = {}
    try:
        home = custom._library().profiles.get(a.home)
        top = custom.limits_max(home) if home is not None else {}
    except Exception:  # noqa: BLE001 - unreadable defaults: the run's
        top = {}
    req = int(a.limits.requests_per_call or top.get("requests_per_call") or 40)
    minutes = int(a.limits.timeout_minutes or top.get("timeout_minutes") or 90)
    return req, min(TURN_SECONDS, minutes * 60.0)


# Returns: Where guest ``g``'s skill comes from: the catalog entry's credit and the skill's
#   name.
def source_of(g: Guest) -> dict:
    from harness.entries import registry

    e = registry.get(g.entry)
    if e is None:
        return {"skill": g.skill, "missing": True,
                "note": f"The catalog entry {g.entry} is not listed."}
    return {"skill": g.skill, **catalog_view.credit(e)}


# Returns: Guest ``g``'s skill text: the catalog skill's SKILL.md, unmodified at its pinned
#   commit (the entry's source checked once per process: catalog_view.skill_text, the same
#   text and check an agent of the person's is given its skills with).
# Errors: AgentError when the entry is not listed, its source is not the pinned commit, or
#   the pack does not offer the skill.
def skill_text(g: Guest) -> str:
    try:
        return catalog_view.skill_text(g.entry, g.skill)
    except catalog_view.SkillUnavailable as exc:
        if exc.kind == "unlisted":
            raise AgentError(f"the {g.name}'s catalog entry {g.entry} is not a listed skill "
                             "pack") from None
        if exc.kind == "source":
            raise AgentError(f"the {g.name}'s skill cannot be used: {exc.why}") from None
        raise AgentError(exc.why) from None


# Returns: Haskap's short guest frame (skills/guest.md) with guest ``g``'s name in it, then its
#   brief when it has one (skills/guests/<brief>.md): what its session is given before its skill,
#   and what Agents & workflows shows as its instructions.
def frame(g: Guest) -> str:
    said = skill("guest.md").replace("{name}", g.name)
    return said + ("\n" + skill(f"guests/{g.brief}.md") if g.brief else "")


# Returns: The instructions a guest's session is given: Haskap's short guest frame, then
#   its skill with its credit.
def instructions(g: Guest) -> str:
    src = source_of(g)
    head = (f"--- Skill from the catalog: {g.skill}, from {src.get('name')} "
            f"({src.get('repo')}, {src.get('licence')}, pinned {src.get('version')}) ---")
    return frame(g) + "\n" + head + "\n\n" + skill_text(g)


# ----------------------------------------------------------------- the roster

# Returns: Every guest that can be invited into ``cid``: id, name, what it does, where its
#   skill comes from (the catalog's credit), whether invited (with its
#   connection) and whether the planner suggested it.
def roster(cid: str, *, root: Path | None = None) -> list[dict]:
    return roster_of(_load_conv(Planner, cid, root).doc)


# Returns: roster for the conversation of record (or view) ``doc``.
def roster_of(doc: dict) -> list[dict]:
    invited = {x["id"]: x for x in doc.get("guests") or []}
    suggested = {x["guest"] for x in doc.get("suggestions") or []}
    return [{"id": g.id, "name": g.name, "does": g.does, "source": source_of(g),
             "invited": g.id in invited, "guest": invited.get(g.id),
             "suggested": g.id in suggested}
            for g in GUESTS.values()]


# Invites guest ``name`` into conversation ``cid``. A guest that was here before comes back with
#   what it knew (its earlier points, in its brief).
# Inputs: ``connection`` a model reference the person chose ("" picks one of another model
#   family where one is usable); ``available`` the usable references (None: the connected
#   plans).
# Returns: The conversation's view.
# Errors: AgentError for a guest that is not one, or one already invited.
def invite(cid: str, name: str, *, connection: str = "", available: list[str] | None = None,
           root: Path | None = None) -> dict:
    conv = _load_conv(Planner, cid, root)
    # A built-in guest, or a saved agent of the person's that may be @mentioned (lookup).
    g = lookup(name)
    if g is None:
        raise AgentError(f"there is no guest {name!r}; guests: "
                         + ", ".join(x.name for x in GUESTS.values()))
    with conv.mu:
        guests = conv.doc.setdefault("guests", [])
        if any(x["id"] == g.id for x in guests):
            raise AgentError(f"the {g.name} is already here")
        # Its roster, spread or not as this chat's switch says (harness.haskap_agents.spread).
        pick = spread.choose_guest(conv.doc, g.id, available, connection)
        now = _now()
        # (Its row keeps the @ name it has now, for a teammate's Haskap, which does not know it;
        # here handles.of_row reads the one it has at the time.)
        mine = {"handle": handles.of(g.id), **({"kind": AGENT_KIND} if g.kind == AGENT_KIND
                                                else {})}
        guests.append({"id": g.id, "name": g.name, "invited_at": now, **mine,
                       **pick})
    back = floor.was_here(conv, g.id)
    # One quiet line, as a conversation says who comes and goes, with the model it is on
    # ("model") and why that one ("why", the page's tip on it); its row keeps the same.
    conv.add("system", f"{g.name} is back with what it knew" if back else
             spread.join_line(g.name, pick), guest=g.id, join=not back, name=g.name,
             model=spread.name_of(pick["connection"]) if pick.get("connection") else "",
             connection=pick["connection"], cross_family=bool(pick["cross_family"]),
             note=str(pick.get("note") or ""), why=str(pick.get("why") or ""))
    # The key the agents' web searches bill, said once in a conversation.
    from harness.haskap_agents import paid_search

    line = paid_search.search_line(g)
    if line is not None and not conv.doc.get("search_noted"):
        conv.doc["search_noted"] = True
        conv.add("system", line["text"], guest=g.id, search=line["setup"])
    conv.save()
    return conv.view()


# How each way of leaving is said on its quiet line ("Critic left · you removed it").
LEFT = {"removed": "you removed it", "told": "you said it can go",
        "everyone": "you let everyone go", "call": "the call ended"}


# Dismisses guest ``name`` from ``cid`` (``why`` one of LEFT: Remove under In this chat or the corner
#   notification's Remove, "@critic you can go", "everyone can go", the end of the call it joined
#   for); its earlier cards stay, and what it knew is kept for when it comes back. Said as a
#   quiet line. Taken while no turn writes the conversation (a speaking agent ends first: dismiss_now).
# Returns: The view.  Errors: AgentError when it is not here; Busy while someone speaks.
def dismiss(cid: str, name: str, *, why: str = "removed", root: Path | None = None) -> dict:
    lock = _lock(cid)
    if not lock.acquire(timeout=floor.STOP_WAIT):
        raise Busy("Someone is speaking in this conversation; wait for them to finish.")
    try:
        conv = _load_conv(Planner, cid, root)
        _leave(conv, name, why)
        conv.save()
        return conv.view()
    finally:
        lock.release()


# Guest ``name`` leaves ``conv`` (its caller holds the lock and saves): its row goes, and a
#   quiet line says so. Errors: AgentError when it is not here.
def _leave(conv, name: str, why: str) -> None:
    with conv.mu:
        guests = conv.doc.get("guests") or []
        row = _here_row(guests, name)
        if row is None:
            raise AgentError(f"{name!r} is not a guest here")
        gid, gname = str(row["id"]), str(row.get("name") or row["id"])
        # (Its earlier cards stay: what it knew, when it comes back.)
        conv.doc["guests"] = [x for x in guests if x["id"] != gid]
    floor.of(conv.id).lower_hand(gid)
    conv.add("system", f"{gname} left · {LEFT.get(why, LEFT['removed'])}", guest=gid,
             left=why if why in LEFT else "removed")


# Removes guest ``name`` from ``cid`` now, as Remove under In this chat (or the corner notification's
#   Remove) does: an agent speaking or waiting for the floor is stopped first, then it leaves.
#   (Not named remove: the UI's read-only test takes a call named remove for a file deletion.)
# Returns: The view.  Errors: as dismiss.
def dismiss_now(cid: str, name: str, *, why: str = "removed", root: Path | None = None) -> dict:
    g = find(name)
    gid = g.id if g is not None else ""
    if not gid:
        # A saved agent of the person's: the row here it is.
        with contextlib.suppress(AgentError):
            row = _here_row(_load_conv(Planner, cid, root).doc.get("guests") or [], name)
            gid = str(row["id"]) if row is not None else ""
    fl = floor.of(cid)
    if gid:
        with fl.mu:
            if gid in fl.queue:
                fl.queue.remove(gid)
        if fl.writing():
            # Agents write now (a wave holds the conversation): it stops if it is one of them,
            # and the wave lets it go at once (_leave_now).
            ev = threading.Event()
            with _LEAVING_MU:
                _LEAVING.setdefault(cid, {})[gid] = (why, ev)
            fl.stop(gid)
            if ev.wait(floor.STOP_WAIT):
                return _load_conv(Planner, cid, root).view()
            with _LEAVING_MU:
                taken = (_LEAVING.get(cid) or {}).pop(gid, None) is None
            if taken:                       # let go just now
                ev.wait(1.0)
                return _load_conv(Planner, cid, root).view()
    return dismiss(cid, name, why=why, root=root)


# Returns: The row of ``guests`` that ``name`` names (as it is @mentioned: handles.forms, any case,
#   an "@" allowed), or None.
def _here_row(guests: list, name: str) -> dict | None:
    here = {str(x.get("id") or "") for x in guests}
    a = handles.named(name, [a for a in handles.people({"guests": guests}) if a.id in here])
    return next((x for x in guests if a is not None and x.get("id") == a.id), None)


# Returns: The invited guests ``text`` @mentions, in the order mentioned (by @ name, full name or
#   id: handles.spans). @all names no one here: it is the person's to say (asked), so an agent
#   or Haskap writing it sets no one off.
def mentioned(doc: dict, text: str) -> list[dict]:
    rows = {str(x.get("id")): x for x in doc.get("guests") or []}
    return [rows[a] for a in handles.called(doc, text) if a in rows] if rows else []


# Returns: Whether the person's ``text`` says @all to the agents of ``doc``'s chat. A longer name
#   at the same place wins, as in ``mentioned``: "@All Reviewer" is the agent of that name.
def to_everyone(doc: dict, text: str) -> bool:
    words, spots = floor.everyone_at(handles.plain(text))
    if not spots:
        return False
    named = {start for start, _, _ in handles.spans(words, handles.people(doc))}
    return any(at not in named for at in spots)


# Returns: The invited guests the person's ``text`` asks: those it @mentions by name, in the order
#   mentioned (mentioned), then with @all every other one here, in the order they joined; each once.
def asked(doc: dict, text: str) -> list[dict]:
    rows = mentioned(doc, text)
    if to_everyone(doc, text):
        rows += [x for x in doc.get("guests") or [] if not any(x is r for r in rows)]
    return rows


# Returns: Whether the person's ``text`` says @all in a chat with no agent besides Haskap, and
#   names none to bring in: Haskap answers as usual, and the page says so under the message
#   (its "alone": Planner.person_says).
def nobody_else(doc: dict, text: str) -> bool:
    return not doc.get("guests") and to_everyone(doc, text) and not _uninvited(doc, text)


# Returns: The ids of the agents ``text`` @mentions that are not in ``doc``'s chat yet and may come:
#   built-in guests, and the person's saved agents that may be @mentioned, in the order mentioned.
def _uninvited(doc: dict, text: str) -> list[str]:
    from harness.catalog import custom

    here = {x["id"] for x in doc.get("guests") or []}
    out = [a for a in handles.called(doc, text) if a not in here]
    if any(a not in GUESTS for a in out):
        try:
            may = {a.id for a in custom.mentionable()}
        except Exception:  # noqa: BLE001 - an unreadable store: none of them
            may = set()
        out = [a for a in out if a in GUESTS or a in may]
    return out


# ----------------------------------------------------------------- a guest speaks

# Returns: What a guest is shown (a new session each turn): the task, its plan and the
#   alternatives, the facts Haskap verified about the conversation's project when it uses project
#   memory (harness.memory.for_guests: only the kinds Settings, Memory both keeps and gives
#   agents you invite, the facts Haskap verified by default), who is on what in the group chat with each other
#   agent's last point and what it said itself earlier here (``gid``: floor.brief_part), and the
#   person's message (or the event it joins in on). Which facts a step was given is the
#   planner's, so the plan is shown without them.
def brief(doc: dict, text: str, gid: str = "", label: str = "", conv=None) -> str:
    plan = [{k: v for k, v in s.items() if k != "memory"} if isinstance(s, dict) else s
            for s in doc.get("plan") or []]
    seen = {"task": doc.get("task"), "plan": plan,
            "alternatives": doc.get("alternatives") or []}
    if not doc.get("task"):
        # Haskap invited it before proposing a plan: it sees the request and Haskap's questions.
        seen = {"request": doc.get("request", ""), "questions": [
            {"question": q["question"], "options": [o["label"] for o in q["options"]]}
            for s in doc.get("surveys") or [] for q in s.get("questions") or []],
            # What the person and Haskap said so far, the most recent part.
            "said": [{"who": m.get("who"), "text": str(m.get("text") or "")[:1500]}
                     for m in (doc.get("messages") or [])[-6:]
                     if m.get("who") in ("person", "planner", "haskap")]}
    facts = ""
    project = (doc.get("project") or {}).get("path") if isinstance(doc.get("project"), dict) \
        else ""
    if project and doc.get("memory") is not False:
        from harness import memory

        facts = memory.for_guests(project, json.dumps(doc.get("task") or {}) + "\n" + text)
    group = ("\n\n" + floor.brief_part(conv, gid)) if gid and conv is not None else ""
    if gid and acting.team(gid):
        # It works with the others (harness.haskap_agents.acting): it may ask them, and the person.
        group += ("\n\nYou work with the other agents here: to ask one of them something in its "
                  "area, write @ and its name in your reply (\"@reviewer, does the evidence hold?\"); "
                  "it answers you. When the person must decide something, ask them with your "
                  "ask_you tool (one question, a few answers to choose from) rather than writing "
                  "@you. Do neither when it is not needed.")
    return ("The task, its plan and the alternatives:\n" + json.dumps(seen, indent=1)
            + (f"\n\n{facts}" if facts else "") + group
            + "\n\n" + (label or "The person asks you:") + "\n" + text)


# Runs guest ``row`` (an invited guest) once on ``text`` in a new session, and records its
#   reply (for the person) and its card (for the person and the planner).
# Inputs: ``cancelled()`` says its reply is to stop (the person spoke over it, Remove,
#   Stop): it then ends at once and records nothing; ``joined`` it joins in (something landed in
#   its area), not asked by name; ``label`` what its brief calls ``text``.
# Returns: The card, with what it said (``said``, not kept); for a stopped reply
#   {"guest", "name", "stopped": True, "failed": True}.
def _speak(conv, row: dict, text: str, opener, *, asked: str = "person", cancelled=None,
           joined: bool = False, label: str = "", may_pass: bool = False) -> dict:
    from harness.haskap_agents import activity

    # (A saved agent deleted since it joined is said as one that could not answer: _speak_turn.)
    g = guest_of(row) or Guest(str(row["id"]), str(row.get("name") or row["id"]), "", entry="",
                                skill="", kind=AGENT_KIND)
    from harness.haskap_agents import drafts

    # What its turn does is recorded call by call while it runs (activity), as its own turn.
    with activity.turn(conv.id, conv.root, g.id, g.name) as t:
        # Its reply as it is written, for the page (drafts): its session's ``on_text``. A session
        # that streams nothing leaves it empty, and the page shows its working line as before.
        # Closed when its turn ends, finished, failed or stopped; never what is kept.
        draft = drafts.Writer(conv.id, g.id)
        try:
            out = _speak_turn(conv, row, text, opener, asked=asked, cancelled=cancelled,
                              joined=joined, label=label,
                              draft=_Unpassed(draft) if may_pass else draft, may_pass=may_pass)
        finally:
            draft.close()
        if t:
            t["state"] = ("stopped" if out.get("stopped") else
                          "failed" if out.get("failed") else "done")
        return out


# Returns: Whether an agent's reply ``text`` is PASS: it has nothing to add.
def _passed(text: str) -> bool:
    return str(text or "").strip().strip(".*`\"'").upper() == PASS


# A turn's draft writer (drafts.Writer) for an agent that may stay quiet: a reply so far that is
#   PASS, or its start, is not shown, so an agent that says nothing never shows anything.
class _Unpassed:
    def __init__(self, writer):
        self.writer = writer

    def __call__(self, text: str) -> None:
        said = str(text or "").strip().upper()
        if said and not PASS.startswith(said) and not _passed(said):
            self.writer(text)

    def tool(self, name: str) -> None:
        self.writer.tool(name)

    def reset(self) -> None:
        self.writer.reset()

    def close(self) -> None:
        self.writer.close()


# One guest's turn (see _speak, which records it as a turn). ``draft`` (a drafts.Writer, or None)
#   is given its reply as it is written; its message takes the draft's place in one step.
def _speak_turn(conv, row: dict, text: str, opener, *, asked: str = "person", cancelled=None,
                joined: bool = False, label: str = "", draft=None, may_pass: bool = False) -> dict:
    from harness.haskap_agents import activity

    g = guest_of(row) or Guest(str(row["id"]), str(row.get("name") or row["id"]), "", entry="",
                                skill="", kind=AGENT_KIND)
    # A saved agent of the person's: its record as saved now (None once it was deleted).
    agent = g.kind == AGENT_KIND
    rec = _saved(g.id) if agent else None
    card: dict = {}

    def give(a: dict) -> tuple[str, bool]:
        verdict = str(a.get("verdict") or "").strip().lower()
        summary = str(a.get("summary") or "").strip()
        points = [str(p).strip() for p in a.get("points") or [] if str(p).strip()][:5]
        if verdict not in _VERDICTS or not summary:
            return "A verdict is agree, concerns or disagree, with a summary.", True
        if card:
            return "You already gave your verdict.", True
        card.update(verdict=verdict, summary=summary, points=points)
        return "Recorded; it is shown to the person and given to Haskap.", False

    from harness.entries import support

    stop = cancelled or (lambda: False)

    # One try of its turn on model ``connection`` (on_backups moves it to the next on a failure).
    def attempt(connection: str) -> dict:
        from harness.voice import call_tools

        kind = support.connection_of(hosting.split(connection)[0])
        specs = [*tools.guest_tools(give, kind), ask_spec(conv, g)]
        # A saved agent answers what it was asked: the guests' tools without the verdict card,
        # held to its own requests and minutes per call (agent_limits); a guest's turn is the
        # conversation's TURN_SECONDS.
        bound: dict = {}
        if agent:
            specs = [s for s in specs if s.name != "give_verdict"]
            most, secs = agent_limits(rec)
            bound = {"timeout": secs, "max_requests": most}
        # Its own web search and reports, and helpers it may ask (harness.haskap_agents.helpers); a
        # saved agent searches only with Web access.
        from harness.haskap_agents import helpers

        web = helpers.may_search(rec) if agent else True
        specs += helpers.specs(conv, g.id, g.name, connection, opener=opener, stop=stop, web=web)
        # The person's custom entries, for it to use; a saved agent those it was given.
        from harness.haskap_agents import entry_tools

        specs += entry_tools.specs(conv, connection, stop=stop,
                                   only=(rec.tools if rec is not None else ()) if agent else None)
        # (On a voice call a guest only speaks: no tools of the call; harness.voice.)
        server = tools.Server(specs, recorder=activity.Recorder(conv.id, conv.root, g.id, g.name))
        session = None
        try:
            told_how = (agent_instructions(rec) if agent else instructions(g)) + helpers.guide(web)
            session = hosting.open_session(connection, told_how, server.path,
                                           opener, place=conv.place(),
                                           limit=conv.spend_allowance(), agent=f"guest-{g.id}")
            with conv.mu:
                told = call_tools.note(conv.id, g.name) + brief(conv.doc, text, g.id, label,
                                                                      conv=conv)
            if draft is not None:
                draft.reset()      # (a backup model writes its reply from the start)
            # (Its effort mirrors Haskap's in this conversation: harness.haskap_agents.effort.)
            from harness.haskap_agents import effort

            r = {"status": "interrupted"} if stop() else session.turn(
                text=told, images=[], output_schema=None, cancelled=stop, on_text=draft,
                effort=effort.for_turn(g.id, connection, conv.doc.get("effort")),
                **{"timeout": TURN_SECONDS, **bound})
        except Exception as exc:  # noqa: BLE001 - a guest's failure is said, never hidden
            r = {"status": "failed", "failure": {"detail": f"{type(exc).__name__}: {exc}"}}
        finally:
            server.close()
            if session is not None:
                with contextlib.suppress(Exception):   # closing never fails the chat
                    session.close()
        # (With its verdict given, whatever it says is no refusal to answer: harness.haskap_agents.declined.)
        return {**r, "judged": True} if card and isinstance(r, dict) else r

    if agent and rec is None:
        # A saved agent deleted (or moved to Trash) since it joined: nothing is sent.
        r = {"status": "failed", "sent": False, "failure": {
            "detail": "it is no longer one of your saved agents"}}
    elif agent and _tool_missing(rec):
        r = {"status": "failed", "sent": False, "failure": {"detail": _tool_missing(rec)}}
    else:
        r = on_backups(conv, row, g.id, g.name, attempt, stop)
    if stop() or (isinstance(r, dict) and r.get("status") == "interrupted"):
        # Stopped mid-reply: nothing of it is kept (the person spoke, or it was removed).
        return {"guest": g.id, "name": g.name, "stopped": True, "failed": True}
    ok = isinstance(r, dict) and r.get("status") == "completed"
    reply = str(r.get("text") or "").strip() if ok else ""
    if ok and may_pass and _passed(reply):
        # It has nothing to add: nothing is said and no card is kept, as a person in a group
        # who has nothing to add says nothing.
        return {"guest": g.id, "name": g.name, "passed": True}
    if not ok:
        fail = (r.get("failure") or {}) if isinstance(r, dict) else {}
        fail = fail if isinstance(fail, dict) else {"detail": str(fail)}
        why = fail.get("detail") or fail.get("message") or "no detail"
        stop = _limit_stop(row["connection"], fail, sent=r.get("sent") is not False)
        # (A saved agent is said by its name alone: "Security Reviewer could not answer".)
        the = "" if agent else "The "
        out = {"guest": g.id, "name": g.name, "verdict": "none", "at": _now(),
               "summary": (stop["error"].replace("The {name}", the + g.name) if stop else
                           f"{the}{g.name} could not answer: {why}"), "points": [],
               "failed": True}
        if stop:
            out["stop"] = {**stop, "error": out["summary"]}
    elif agent:
        # Its answer, kept as its card (so it reaches Haskap with its next turn, as a guest's
        # card does); the chat shows its words.
        out = {"guest": g.id, "name": g.name, "verdict": "answered", "kind": AGENT_KIND,
               "at": _now(), "summary": reply[:1500] or f"{g.name} answered with nothing.",
               "points": []}
    elif not card:
        out = {"guest": g.id, "name": g.name, "verdict": "none", "at": _now(),
               "summary": f"The {g.name} answered but gave no verdict.", "points": []}
    else:
        out = {"guest": g.id, "name": g.name, "at": _now(), **card}
        if not reply:
            # A runtime keeps only what it wrote after its last tool call (Codex's last agent
            # message): one that wrote nothing after its verdict still says its card's words, so
            # the person and the other agents (who read the agents' words, _open_floor) have them.
            reply = "\n".join([card["summary"], *(f"- {p}" for p in card.get("points") or [])])
    by = (r.get("by") if isinstance(r, dict) else "") or row["connection"]
    out.update(id=secrets.token_hex(6), connection=by,
               family=row.get("family", "") if by == row["connection"] else spread.family(by),
               cross_family=bool(row.get("cross_family")),
               task_version=int((conv.doc.get("task") or {}).get("version") or 0),
               asked=text, **({"kind": AGENT_KIND} if agent else {}))
    with conv.mu:
        conv.doc["cards"].append(out)
    # Its words, and whether it joined in by itself.
    said = {"joined_in": True} if joined else {}
    with conv.mu:
        # Its finished words take its draft's place in one step (drafts): a view shows one or
        # the other, and only the finished reply is kept and given to Haskap.
        if reply:
            conv.add("guest", reply, guest=g.id, name=g.name, **said)
        conv.add("card", f"{g.name}: {out['verdict']}. {out['summary']}", guest=g.id, card=out,
                 **said)
        if draft is not None:
            draft.close()
    return {**out, "said": reply}


# Returns: The stop of a guest's turn that ended at its plan's usage limit (``fail`` a failure
#   of LIMIT_KINDS), in the words of the planner's own (conversation.Conversation._stop):
#   {"kind": "plan_limit", "error" ("{name}" for the guest), "recovery", "sent", "route",
#   "route_name", "reset_at", "unknown_reset"}; None for any other failure.
def _limit_stop(connection: str, fail: dict, *, sent: bool) -> dict | None:
    if str(fail.get("kind") or "") not in LIMIT_KINDS:
        return None
    from harness import providers

    route = hosting.split(connection)[0]
    a = providers.adapter(route)
    name = a.name if a else route
    the = "" if route == "kimi-code" else "the "
    reset = fail.get("reset_at")
    unknown = not isinstance(reset, int | float)
    recovery = ("Retry asks it again after the limit resets." if not unknown else
                f"{(the + name)[:1].upper()}{(the + name)[1:]} did not say when it resets. "
                "Choose Try again when you are ready: it allows one attempt, then Retry.")
    if not sent:
        recovery += " Nothing was sent."
    return {"kind": "plan_limit", "error": f"The {{name}} could not answer: {the}{name} has "
                                          "reached its usage limit.",
            "recovery": recovery, "sent": sent, "route": route, "route_name": name,
            "reset_at": reset if not unknown else None, "unknown_reset": unknown, "at": _now()}


# How long Retry waits for a turn that is ending, in seconds.
RETRY_WAIT_S = 5.0


# Asks guest card ``card_id``'s guest again what it was asked, for a card of a guest that could
#   not answer (its plan's usage limit, or another failure). While the plan's recorded limit
#   stands nothing is sent: the card is kept, said again as not sent. The guest must still be
#   invited. The new card replaces the old one for the planner (the old one is kept, marked
#   ``retried``).
# Returns: The view.  Errors: AgentError for a card that is not one, answered, or whose guest
#   left; Busy while someone speaks (a turn that is just ending is waited for: its card is shown
#   a moment before it is over).
def retry(cid: str, card_id: str, *, root: Path | None = None, opener=None) -> dict:
    turn = _lock(cid)
    if turn.acquire(timeout=RETRY_WAIT_S):
        turn.release()
    conv = _load_conv(Planner, cid, root)
    card = next((c for c in conv.doc.get("cards") or [] if c.get("id") == card_id), None)
    if card is None or not card.get("failed") or card.get("retried"):
        raise AgentError("there is no guest's turn to retry here")
    row = next((x for x in conv.doc.get("guests") or [] if x["id"] == card.get("guest")), None)
    rejoined = row is None
    before = len(conv.doc.get("messages") or [])
    if rejoined:
        # It left since: Retry brings it back (with what it knew), and it stays.
        invite(cid, str(card.get("guest") or ""), root=root)
        conv = _load_conv(Planner, cid, root)
        card = next(c for c in conv.doc.get("cards") or [] if c.get("id") == card_id)
        row = next(x for x in conv.doc.get("guests") or [] if x["id"] == card.get("guest"))
    lock = _lock(conv.id)
    if not lock.acquire(blocking=False):
        raise Busy("Someone is speaking in this conversation; wait for them to finish.")
    try:
        held = hosting.limit_now(row["connection"])
        if held is not None:
            st = held["limit"]
            stop = _limit_stop(row["connection"], {
                "kind": "rate_limit_unknown" if st.get("unknown_reset") else "rate_limited",
                "reset_at": st.get("reset_at")}, sent=False)
            with conv.mu:
                card["stop"] = {**stop, "error": stop["error"].replace("{name}", card["name"])}
                if rejoined:
                    # Nothing was sent: it did not come back after all.
                    conv.doc["guests"] = [x for x in conv.doc.get("guests") or []
                                          if x["id"] != row["id"]]
                    conv.doc["messages"] = conv.doc["messages"][:before]
            conv.save()
            return conv.view()
        new = _speak(conv, row, str(card.get("asked") or ""), opener)
        with conv.mu:
            card["retried"] = new.get("id")
            card["given_to_agent"] = True        # only the new card reaches the planner
        conv.save()
    finally:
        lock.release()
    if not new.get("failed") and _kind(row) != AGENT_KIND:
        # It answered this time: Haskap replies to its critique (a saved agent's answer is the
        # answer: no reply).
        return reply_to_guests(cid, [row["name"]], root=root, opener=opener)
    return conv.view()


# ----------------------------------------------------------------- the floor's rounds

# What an agent's brief calls the words it answers when the person did not name it.
# What an agent that may stay quiet answers to say nothing: its turn then leaves no message and
#   no card (_passed), as a person who has nothing to add says nothing.
PASS = "PASS"
JOIN_LABEL = ("You were not asked by name: this is about your area, so you may join in once. "
              "Add only what is new for your area, in a few sentences. If you have nothing worth "
              f"adding, answer only {PASS}: nothing is shown.")
CARRIED_LABEL = ("The person spoke while you were answering, so you stopped. Answer their new "
                 "message instead:")
EVENT_LABEL = ("Something happened in your area. You may join in once: add only what is new for "
               "your area, in a few sentences. If you have nothing worth adding, answer only "
               f"{PASS}: nothing is shown.")
# What an agent is told, in Full auto, when the others said something since it last
#   spoke (the discussion, _open_floor): it speaks only when it adds something, as in a real
#   group, and may stay quiet.
DISCUSS_LABEL = ("The agents here are talking it over. Below is what was said in this round. "
                 "Speak only if you add something from your own role and skill: you disagree, see "
                 "a mistake, can answer a question put to you, or can build on a point with "
                 "something new. Leave what is outside your role to the agent whose it is. Do not "
                 "repeat a point someone already made, agree for its own sake or sum up. When "
                 "what you would say rests on a fact you are not sure of (a law, a standard, how "
                 "a browser, library or service behaves today), do not guess: check it on the "
                 "web if you can, else say plainly that it is unchecked. Say it in a few "
                 f"sentences, to whoever it is for (\"@reviewer, ...\"). If you have nothing worth "
                 f"adding, answer only {PASS}: nothing is shown, and you can still speak later if "
                 "something new comes up.")
# What an agent asked by another agent is told before what that one said: it always answers, as
#   anyone asked by name in a group does; when it only agrees, in one short line.
ASKED_LABEL = ("{name} asks you, by name. Answer them from your role. If you simply agree, say "
               "so in one short line (\"Agreed: ...\"), adding nothing for its own sake. Your answer "
               "goes to {name}: do not @mention {name} back unless you ask them something new:")
# Agent replies in one round, past the first ones, after which the discussion pauses and asks the
#   person whether to go on (an ask line: Let them go on, That's enough). A check-in, never a
#   limit: they go on for as long as the person lets them.
DISCUSS_CHECK = 12


# Returns: Whether the person's Stop was asked for the turn running in ``cid``
#   (conversation.request_stop, the composer's Stop).
def _stop_asked(cid: str) -> bool:
    from harness.haskap_agents import conversation

    with conversation._STOP_MU:
        ev = conversation._STOPS.get(cid)
    return bool(ev is not None and ev.is_set())


# Returns: Whether a round of ``cid`` started for the person's message ``epoch`` is to end before
#   Haskap answers: the person sent another message since, or pressed Stop (that Stop is then
#   spent, so it never stops Haskap's next turn).
def _held_back(cid: str, epoch: int) -> bool:
    if _stop_asked(cid):
        from harness.haskap_agents import conversation

        conversation.drop_stop(cid)
        return True
    return floor.of(cid).epoch != epoch


# Applies ``fn(conv)`` to conversation ``cid`` and saves it, while no turn writes it (waiting up
#   to ``wait`` seconds). Returns: whether it was applied.
def _edit(cid: str, root: Path | None, fn, *, wait: float = floor.STOP_WAIT) -> bool:
    lock = _lock(cid)
    if not lock.acquire(timeout=wait):
        return False
    try:
        conv = _load_conv(Planner, cid, root)
        fn(conv)
        conv.save()
        return True
    finally:
        lock.release()


# Returns: The guest row ``aid`` of record ``doc``, or None when it is not here.
def _row(doc: dict, aid: str) -> dict | None:
    return next((x for x in doc.get("guests") or [] if x.get("id") == aid), None)


# The agents of a text chat that write at once: each is a model session of its own (memory, and
#   its plan's rate limit), so the rest of a wave wait for a free place. A voice call has one at a
#   time (harness.voice.call).
PARALLEL = 4


# The agents of ``cid`` take the floor in waves and speak (Haskap's floor control): every agent
#   queued now writes at once, each from the chat as it stands, and each reply lands as soon as
#   it is done; what they said may bring others in (their area, or an @ of theirs), who write
#   together in the next wave, having read the first. Then, in Full auto, the agents
#   talk it over (_open_floor): each that has not read the latest replies gets a turn with what
#   was said in the round, and speaks only when it adds something, else stays quiet (PASS); the
#   round goes on while anyone speaks and ends when no one has anything to add, as a real group
#   discussion does. Past DISCUSS_CHECK replies of theirs it pauses and asks the person whether
#   to go on (never a limit: Let them go on resumes it, allow).
# Inputs: ``plan`` [(agent id, event key)] in order: the key is "" for an agent the person named
#   (it answers ``text`` as asked), else the event it joins in on (each agent once per event);
#   ``events`` {key: (label, words)} what a joining agent is given for its event; ``epoch`` the
#   person's message this round answers: once they send another, the round gives way (the agents
#   writing stop, the rest wait to answer the new message); ``more`` the person asked for more
#   than ``cap`` agent replies; ``since`` when the round began (its discussion is what was said
#   from then; default now). In Full auto an agent may ask another by name, who answers
#   it (again, if it spoke already).
# Returns: The cards of the agents that spoke, in the order they finished (one that stayed quiet
#   is not among them).
# Errors: Busy while someone else speaks.
def _turns(cid: str, plan: list[tuple[str, str]], text: str, opener, *,
           root: Path | None, epoch: int, more: bool = False, cap: int = floor.REPLY_CAP,
           events: dict | None = None, asked: str = "person", allowed=(),
           since: float | None = None) -> list[dict]:
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    fl = floor.of(cid)
    events = dict(events or {})
    since = _now() if since is None else float(since)
    queue = [(a, k) for a, k in plan if a]
    fl.wait([a for a, _ in queue])
    done: list[dict] = []
    # The replies agents started in this round (by @mention or in the discussion), for the
    #   check-in; when each agent last took a turn in it (what it has read).
    talk = 0
    last: dict[str, float] = {}
    # Who asked each agent by name ({event key: the asking agent's id}).
    askers: dict[str, str] = {}
    check_in = False
    try:
        while True:
            if fl.epoch != epoch or _stop_asked(cid):
                break
            if not queue:
                queue = _open_floor(cid, root, since, last, events)
                if queue and talk >= DISCUSS_CHECK:
                    check_in, queue = True, []
                fl.wait([a for a, _ in queue])
            if not queue:
                break
            # This wave: every agent queued now, each once, within the cap (an agent another
            #   asked by name, or talking it over, answers past it).
            wave: list[tuple[str, str]] = []
            rest: list[tuple[str, str]] = []
            for aid, key in queue:
                by_agent = key.startswith("agent:")
                if any(a == aid for a, _ in wave):
                    rest.append((aid, key))
                elif by_agent or more or len(done) + len(wave) < cap:
                    wave.append((aid, key))
            queue = rest
            lock = _lock(cid)
            if not lock.acquire(timeout=floor.STOP_WAIT):
                raise Busy("Someone is speaking in this conversation; wait for them to finish.")
            stop_all = False
            try:
                conv = _load_conv(Planner, cid, root)
                jobs = []
                for aid, key in wave:
                    row = _row(conv.doc, aid)
                    if row is None or fl.epoch != epoch:
                        continue
                    by_agent = key.startswith("agent:")
                    if key and not key.endswith(":again") and not by_agent \
                            and aid not in allowed and not acting.on(aid):
                        # In Ask mode it asks the person instead of joining in.
                        label, words = events.get(key) or ("", text)
                        with conv.mu:
                            floor.mark_joined(conv.doc, aid, key)
                        _ask(conv, {"kind": "guest", "agent": aid, "name": row["name"], "key": key,
                                    "label": label, "words": str(words)[:1500]},
                             f"{row['name']} has something to add")
                        continue
                    if key:
                        with conv.mu:
                            floor.mark_joined(conv.doc, aid, key)
                    label, words = (events.get(key) or ("", text)) if key else ("", text)
                    # (One the person's message stopped answers it as asked, not as joining in.)
                    joined = bool(key) and not key.endswith(":again") and not by_agent
                    # (Joining in or talking it over, it may stay quiet; asked by name, by the
                    # person, Haskap or another agent, it answers.)
                    may_pass = joined or key.startswith(FLOOR_KEY)
                    jobs.append((aid, row, words, label, joined, may_pass, key))
                    last[aid] = _now()
                conv.save()

                def one(job, conv=conv):
                    aid, row, words, label, joined, may_pass, _key = job
                    if fl.epoch != epoch or _stop_asked(cid):
                        return None
                    cancel = fl.begin(aid)
                    try:
                        return _speak(conv, row, words, opener, asked=asked, joined=joined,
                                      label=label, may_pass=may_pass,
                                      cancelled=lambda: cancel.is_set() or _stop_asked(cid))
                    finally:
                        fl.end(aid)

                writing = {j[0] for j in jobs}
                with ThreadPoolExecutor(max_workers=max(1, min(PARALLEL, len(jobs)))) as pool:
                    futures = {pool.submit(one, j): j for j in jobs}
                    pending = set(futures)
                    while pending:
                        finished, pending = wait(pending, timeout=0.2,
                                                 return_when=FIRST_COMPLETED)
                        # (Remove while the wave runs: the agent leaves now, here.)
                        _leave_now(conv, cid)
                        for f in finished:
                            aid, row, key = futures[f][0], futures[f][1], futures[f][6]
                            writing.discard(aid)
                            card = f.result()
                            if card is None or card.get("passed"):
                                continue                   # it had nothing to add
                            if card.get("stopped"):
                                if fl.epoch != epoch:
                                    fl.note_stopped(aid)   # said with the person's new message
                                    stop_all = True
                                elif _stop_asked(cid):
                                    conv.add("system", f"You stopped {row['name']}", guest=aid,
                                             floor="stopped")
                                    stop_all = True
                                conv.save()
                                continue                   # removed while it spoke: the others go on
                            done.append(card)
                            if key.startswith("agent:") and not key.startswith("agent:haskap-"):
                                talk += 1
                            joining: list[tuple[str, str]] = []
                            if not card.get("failed"):
                                # What it said may be in another agent's area: that one joins in.
                                said = " ".join([str(card.get("said") or ""),
                                                 str(card.get("summary") or ""),
                                                 *[str(p) for p in card.get("points") or []]])
                                k = f"msg:{card.get('id')}"
                                taken = {a for a, _ in queue} | {str(c.get("guest")) for c in done} \
                                    | writing | {aid}
                                with conv.mu:
                                    ids = floor.area(conv, said, k, but=taken)
                                events[k] = (JOIN_LABEL, f"{row['name']} said: {said[:1500]}")
                                joining = [(a, k) for a in ids]
                                if acting.team(aid):
                                    # (Full auto.) It works with the others: the agents it @mentioned answer
                                    # it (again, if they spoke already), and an @you reaches the
                                    # person as a "needs you" notification.
                                    reply = str(card.get("said") or "")
                                    with conv.mu:
                                        named = mentioned(conv.doc, reply)
                                    # (An answer to the agent that asked it names that agent: it
                                    # answers, it does not ask, so that agent is not made to
                                    # answer back; it reads the answer in the discussion and may
                                    # reply there, or stay quiet. No "agreed" back and forth.)
                                    asker = askers.get(key, "")
                                    for r in named:
                                        if r["id"] in (aid, asker) or r["id"] in writing \
                                                or any(a == r["id"] for a, _ in queue):
                                            continue
                                        if talk >= DISCUSS_CHECK:
                                            check_in = True        # asked once the person says go on
                                            continue
                                        ka = f"agent:{card.get('id')}:{r['id']}"
                                        askers[ka] = aid
                                        events[ka] = (ASKED_LABEL.format(name=row["name"]),
                                                      f"{row['name']} said: {reply[:1500]}")
                                        joining = [(a, x) for a, x in joining if a != r["id"]]
                                        joining.insert(0, (r["id"], ka))
                                    if _ASKS_YOU.search(reply):
                                        _needs_you(conv, row["name"], reply,
                                                   str(card.get("id") or ""))
                            conv.save()
                            for a, k in joining:
                                queue.append((a, k))
                                fl.wait([a])
                    _leave_now(conv, cid)
            finally:
                lock.release()
            if stop_all:
                break
        if check_in and fl.epoch == epoch and not _stop_asked(cid):
            # Still talking past DISCUSS_CHECK replies: the person decides whether they go on.
            _edit(cid, root, lambda c: _ask(c, {"kind": "discuss", "since": since},
                                            "The agents are still discussing"))
    finally:
        with fl.mu:
            if fl.epoch == epoch:
                for a, _ in queue:
                    if a in fl.queue:
                        fl.queue.remove(a)
    return done


# The event key of a turn in the discussion (_open_floor): "agent:floor:<n>:<agent id>", an
#   agent's own turn (past the cap, never asking the person first), and one it may pass.
FLOOR_KEY = "agent:floor:"
# What each agent in the discussion is shown of the round: its latest FLOOR_MESSAGES in full (each
#   cut to FLOOR_CHARS), and before them, in short, at most FLOOR_EARLIER more (each its first
#   sentence, at most EARLIER_CHARS), so nothing said in the round silently drops out of view.
FLOOR_MESSAGES, FLOOR_CHARS = 8, 1500
FLOOR_EARLIER, EARLIER_CHARS = 40, 200
# The most agents a discussion's wave gives the floor to when more than this have something new
#   to read: the ones the latest replies most concern (floor.ranked); the others have heard it
#   and speak when it is their area, or when someone asks them by name. A large group then costs
#   about what a small one does, and no wave is a dozen agents talking at once. Not a limit on
#   who may be here.
FLOOR_SPEAKERS = 3


# Returns: (the round's messages in ``conv`` that count, from the person's message it answers:
#   the person's, Haskap's and the agents' words; the agents here).
def _round(conv, since: float) -> tuple[list[dict], list[dict]]:
    with conv.mu:
        said = [m for m in conv.doc.get("messages") or []
                if m.get("who") in ("person", "planner", "guest") and not m.get("stop")
                and str(m.get("text") or "").strip()]
        # (From the person's message the round answers: the last of theirs before it began.)
        start = max((float(m.get("at") or 0) for m in said if m.get("who") == "person"
                     and float(m.get("at") or 0) <= since), default=since)
        rows = [r for r in conv.doc.get("guests") or [] if isinstance(r, dict) and r.get("id")]
    return [m for m in said if float(m.get("at") or 0) >= start], rows


# Returns: The round ``msgs`` as agent ``aid`` reads it: its latest FLOOR_MESSAGES in full, each
#   "Name: words" (its own as "You"), after the earlier ones in short (their first sentence).
def _round_text(msgs: list[dict], aid: str) -> str:
    def who(m: dict) -> str:
        return ("You" if m.get("guest") == aid else m.get("name") or "An agent") \
            if m.get("who") == "guest" else "Haskap" if m.get("who") == "planner" \
            else "The person"

    recent, earlier = msgs[-FLOOR_MESSAGES:], msgs[:-FLOOR_MESSAGES]
    out = []
    if earlier:
        left = len(earlier) - FLOOR_EARLIER
        out.append("Earlier in this round, in short"
                   + (f" ({left} earlier messages left out)" if left > 0 else "") + ":")
        for m in earlier[-FLOOR_EARLIER:]:
            words = " ".join(str(m.get("text") or "").split())
            first = re.split(r"(?<=[.!?])\s", words, maxsplit=1)[0]
            cut = first if len(first) <= EARLIER_CHARS else first[:EARLIER_CHARS].rsplit(" ", 1)[0]
            out.append(f"- {who(m)}: {cut}" + ("…" if cut != words else ""))
        out.append("Then, in full:")
    out += [f"{who(m)}: {str(m.get('text') or '')[:FLOOR_CHARS]}" for m in recent]
    return "\n\n".join(out)


# The next turns of the discussion in ``cid`` (_turns), all at once as the first answers are (a
#   group talking, not people waiting their turn), in Full auto: of the agents here,
#   those that have not read a reply another agent
#   gave in the round since they last took a turn in it or heard it (``last``, {agent id: when};
#   else since they last spoke, else since the round began, ``since``). When more than
#   FLOOR_SPEAKERS have, the floor goes to those the latest replies most concern (their area,
#   floor.ranked), else, when they concern no one's area (ideas bounced around), to those that
#   waited longest; the rest have heard it (``last`` moves on) and speak when it is their area
#   or they are asked. Each is given the round (DISCUSS_LABEL, _round_text) and who else replies
#   at the same time, with their areas, so a point is left to the agent whose area it is; put in
#   ``events`` under its key.
# Returns: [(agent id, key)], empty when no one has anything new to read: the round is over.
def _open_floor(cid: str, root: Path | None, since: float, last: dict, events: dict) -> list:
    conv = _load_conv(Planner, cid, root)
    msgs, rows = _round(conv, since)
    said = [m for m in msgs if m.get("who") == "guest"]
    if not any(float(m.get("at") or 0) >= since for m in said):
        return []
    going: list[tuple[float, dict]] = []
    for row in rows:
        aid = str(row["id"])
        if not acting.team(aid):
            continue
        own = [float(m.get("at") or 0) for m in said
               if m.get("guest") == aid and float(m.get("at") or 0) >= since]
        seen = last.get(aid, max(own) if own else since)
        if any(m.get("guest") != aid and float(m.get("at") or 0) > max(seen, since)
               for m in said):
            going.append((seen, row))
    if len(going) > FLOOR_SPEAKERS:
        # What each has not read yet: the others' replies since it last took a turn or heard.
        texts = {str(r["id"]): " ".join(
            str(m.get("text") or "") for m in said if m.get("guest") != r["id"]
            and float(m.get("at") or 0) > max(seen, since)) for seen, r in going}
        with conv.mu:
            pick = floor.ranked(conv, texts)[:FLOOR_SPEAKERS]
        if not pick:
            pick = [str(r["id"]) for _, r in sorted(going, key=lambda x: x[0])][:FLOOR_SPEAKERS]
        heard = _now()
        for _, r in going:
            if str(r["id"]) not in pick:
                last[str(r["id"])] = heard
        going = [(t, r) for t, r in going if str(r["id"]) in pick]
    rows_going = [r for _, r in going]
    out = []
    for row in rows_going:
        aid = str(row["id"])
        others = []
        for r in rows_going:
            if r is row:
                continue
            g = guest_of(r)
            others.append(str(r.get("name") or r["id"])
                          + (f" ({area_of(g)})" if g is not None and area_of(g) else ""))
        also = ("\n\nAlso reading this and replying at the same time as you: "
                + ", ".join(others) + ". Make a point only when it is in your area more than "
                "theirs; one in theirs is theirs to make." if others else "")
        key = f"{FLOOR_KEY}{secrets.token_hex(4)}:{aid}"
        events[key] = (DISCUSS_LABEL, _round_text(msgs, aid) + also)
        out.append((aid, key))
    return out


# Agents to remove from a conversation while its agents write ({cid: {agent id: (why, done)}}):
#   dismiss_now asks, and the wave that holds the conversation lets them go (_leave_now).
_LEAVING: dict[str, dict[str, tuple[str, threading.Event]]] = {}
_LEAVING_MU = threading.Lock()


# Lets every agent asked to leave ``cid`` go, in ``conv`` (its wave holds the lock).
def _leave_now(conv, cid: str) -> None:
    with _LEAVING_MU:
        asked = _LEAVING.pop(cid, {})
    for gid, (why, ev) in asked.items():
        with contextlib.suppress(AgentError):
            _leave(conv, gid, why)
            conv.save()
        ev.set()


# The person @mentions one or more agents in ``cid``: each joins (one not here yet is invited by
#   the mention) and stays; the ones named speak in the order named, then agents joining in on the
#   message (those the person's last message stopped or left waiting, and those whose area it is
#   about), at most floor.REPLY_CAP in all unless the person asks for more; then Haskap replies to
#   their points (reply_to_guests). Their cards reach Haskap. @all names every agent here (asked),
#   after the ones named, and invites no one.
# Inputs: (from post) ``epoch`` the person's message, ``carried`` the agents its sending stopped or
#   left waiting, ``recorded`` the message is already in the chat, ``spoken`` it was said aloud.
# Returns: The view.
#   ``said`` the person's message already in the chat that this is (a conversation's first): no
#   agent was here when it was said, so its @all covers the ones it names.
# Errors: AgentError when no invited guest is named; Busy while someone speaks.
def mention(cid: str, text: str, *, root: Path | None = None, opener=None,
            epoch: int | None = None, carried=(), recorded: bool = False,
            spoken: bool = False, said: dict | None = None) -> dict:
    conv = _load_conv(Planner, cid, root)
    text = str(text or "").strip()
    # Any agent answers before there is a plan too: it reads the request and what was said so
    # far (brief), and the plan once there is one.
    for name in _uninvited(conv.doc, text):
        invite(cid, name, root=root)
    conv = _load_conv(Planner, cid, root)
    rows = asked(conv.doc, text) if said is None else mentioned(conv.doc, text)
    if not rows:
        raise AgentError("mention an invited guest, such as @critic")
    fl = floor.of(cid)
    epoch = fl.epoch if epoch is None else epoch
    named = [r["id"] for r in rows]
    more = floor.asks_for_more(text, len(named))
    lock = _lock(conv.id)
    if not lock.acquire(blocking=False):
        raise Busy("Someone is speaking in this conversation; wait for them to finish.")
    try:
        conv = _load_conv(Planner, cid, root)
        msg = (said if said is not None else
               conv.doc["messages"][-1] if recorded and conv.doc["messages"] else
               conv.add("person", text, to=named, **({"spoken": True} if spoken else {})))
        key = f"msg:{msg.get('at')}"
        back = [a for a in carried if a not in named and _row(conv.doc, a)]
        near = floor.area(conv, text, key, but=[*named, *back])
        conv.save()
    finally:
        lock.release()
    events = {key: (JOIN_LABEL, text), key + ":again": (CARRIED_LABEL, text)}
    keyed = {**{a: key + ":again" for a in back}, **{a: key for a in near}}
    ids = floor.order(named, [*back, *near], more=more)
    spoke = _turns(cid, [(a, "" if a in named else keyed[a]) for a in ids], text, opener,
                   root=root, epoch=epoch, more=more, events=events)
    if _held_back(cid, epoch):
        return _load_conv(Planner, cid, root).view()
    # The person asked a saved agent of theirs: its answer is the answer, and Haskap need not
    # reply to it.
    critics = [c["name"] for c in spoke if not c.get("failed")
               and getattr(GUESTS.get(str(c.get("guest"))), "kind", AGENT_KIND)
               != AGENT_KIND]
    return reply_to_guests(cid, critics, root=root, opener=opener)


# After Haskap's first turn in a conversation (``view``): the agents its first message @mentions
#   ("@critic is this a good idea?") join and answer it, as a mention later in the chat does; with
#   none, one whose area it lands in may join (_join_in).
# Returns: The view (``view`` itself when no agent came).
def first_mentions(cid: str, view: dict, *, root: Path | None = None, opener=None) -> dict:
    conv = _load_conv(Planner, cid, root)
    text = str(conv.doc.get("request") or "").strip()
    first = next((m for m in conv.doc.get("messages") or [] if m.get("who") == "person"), None)
    if text and (mentioned(conv.doc, text) or _uninvited(conv.doc, text)):
        return mention(cid, text, root=root, opener=opener, said=first)
    if not text or first is None or not places.free(conv.doc):
        return view
    return _join_in(cid, text, first.get("at"), ({}, 0), [], floor.of(cid).epoch, root=root,
                    opener=opener, view=view)


# Haskap replies to the guests ``names`` who just gave their verdicts, before it revises the
#   plan: a turn of its own on their cards (which reach it with the turn). For agents that
#   joined in by themselves (``joined``), with concerns, it proposes a change for the person to
#   apply, or says why not. Agents only suggest: a change to the run is Haskap's card, which
#   the person applies.
# Returns: The view.
def reply_to_guests(cid: str, names: list[str], *, root: Path | None = None,
                    opener=None, joined: bool = False, allowed: bool = False) -> dict:
    conv = _load_conv(Planner, cid, root)
    if not names:
        return conv.view()
    open_check = _check_in(conv)
    if open_check is not None:
        # The agents' discussion waits on the person (The agents are still discussing): Haskap
        # replies once it is over, to everyone who spoke (allow), never meanwhile, so Let them go
        # on is never refused because Haskap is speaking.
        with conv.mu:
            got = list(open_check.get("names") or [])
            open_check["names"] = list(dict.fromkeys([*got, *names]))
            open_check["joined"] = bool(open_check.get("joined")) or bool(joined)
        conv.save()
        return conv.view()
    if not allowed and not acting.on(acting.HASKAP):
        # Outside Full auto it asks before it answers the agents' points (and revises the plan
        # from them).
        _ask(conv, {"kind": "haskap", "names": list(names), "joined": bool(joined)},
             f"Haskap can reply to {_and(names)} and revise the plan")
        conv.save()
        return conv.view()
    fl = floor.of(cid)
    fl.begin(floor.HASKAP)
    try:
        return _reply(conv, names, opener, joined)
    finally:
        fl.end(floor.HASKAP)


# An agent asking for the person's attention in what it said ("@you").
_ASKS_YOU = re.compile(r"(?<![\w@])@you(?![\w-])", re.IGNORECASE)


# The most questions an agent's ask_you takes in one call, and the most options of each.
ASK_OPTIONS = 4
ASK_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["question"],
              "properties": {
                  "question": {"type": "string", "maxLength": 400,
                               "description": "One question for the person, in plain words"},
                  "options": {"type": "array", "maxItems": ASK_OPTIONS,
                              "description": "Up to four answers to choose from, the one you "
                                             "recommend first; the person can always answer "
                                             "in their own words",
                              "items": {"type": "object", "additionalProperties": False,
                                        "required": ["label"],
                                        "properties": {"label": {"type": "string",
                                                                 "maxLength": 120},
                                                       "detail": {"type": "string",
                                                                  "maxLength": 240}}}}}}


# Returns: Agent ``g``'s ask_you tool in conversation ``conv``: a question for the person, shown in
#   the question panel above the chat box tagged with its name ("Critic asks"), beside any other
#   agent's and Haskap's (each a page of the one panel), with a "needs you" notification. The
#   person's answer comes back to it as their message naming it (answer_agent).
def ask_spec(conv, g):
    def ask(a: dict) -> tuple[str, bool]:
        q = " ".join(str(a.get("question") or "").split())[:400]
        if not q:
            return "Say the question.", True
        opts = []
        for o in (a.get("options") or [])[:ASK_OPTIONS]:
            label = " ".join(str((o or {}).get("label") or "").split())[:120]
            if label:
                opts.append({"label": label,
                             "detail": " ".join(str(o.get("detail") or "").split())[:240]})
        qid = "q" + secrets.token_hex(5)
        with conv.mu:
            conv.doc.setdefault("agent_questions", []).append(
                {"id": qid, "agent": g.id, "name": g.name, "question": q, "options": opts,
                 "at": _now(), "answer": None})
        _needs_you(conv, g.name, q, qid)
        return ("Asked: the person sees it above the chat box and answers it there; their "
                "answer comes to you in the chat. Do not ask it again in your words."), False

    return tools.Spec("ask_you", (
        "Ask the person a question when they must decide something you cannot (what to do with "
        "their files, which way to go): one question, a few answers to choose from. Use it "
        "instead of writing @you."), ASK_SCHEMA, ask)


# The person's answer to question ``qid`` an agent asked in ``cid`` (ask_you): ``choice`` (an
#   option's index, or None) and ``answer`` (their own words). It is said in the chat as their
#   message to that agent ("@critic, on “...”: ..."), which the agent answers, as any message
#   naming it is (post); its notification is done.
# Returns: The view.  Errors: AgentError for no such question or one answered already.
def answer_agent(cid: str, qid: str, choice, answer: str, *, root: Path | None = None,
                 opener=None) -> dict:
    from harness.runtime import notifications

    conv = _load_conv(Planner, cid, root)
    with conv.mu:
        q = next((x for x in conv.doc.get("agent_questions") or [] if x.get("id") == qid), None)
        if q is None:
            raise AgentError("there is no such question here")
        if q.get("answer") is not None:
            raise AgentError("this was answered already")
        opts = q.get("options") or []
        words = str(answer or "").strip() or (
            floor.not_everyone(opts[choice]["label"]) if isinstance(choice, int)
            and not isinstance(choice, bool) and 0 <= choice < len(opts) else "")
        if not words:
            raise AgentError("choose one of the answers, or say your own")
        q["answer"] = words
        row = _row(conv.doc, str(q.get("agent") or ""))
    conv.save()
    with contextlib.suppress(Exception):
        notifications.resolve(f"needs-you:{conv.id}:{qid}")
    # (An @all the agent wrote in its question or its options asks no one.)
    handle = handles.of_row(row or {"id": q.get("agent"), "name": q.get("name")})
    return post(cid, f"@{handle}, on “{floor.not_everyone(q['question'])}”: {words}",
                root=root, opener=opener)


# Says to the person, as a "needs you" notification, that agent ``name`` asks for them in
#   conversation ``conv`` (``said``, card ``card_id``): once per card.
def _needs_you(conv, name: str, said: str, card_id: str) -> None:
    from harness.runtime import notifications
    from harness.ui.words import as_sayings, tr

    with contextlib.suppress(Exception), as_sayings():
        title = str(conv.doc.get("title") or conv.doc.get("request") or "")[:80]
        notifications.record(event="question", title=tr("{name} needs you", name=name),
                             words=_ASKS_YOU.sub("", said).strip()[:300],
                             where=tr("Conversation · {title}", title=title),
                             key=f"needs-you:{conv.id}:{card_id}", action=tr("Answer"),
                             open={"kind": "planner", "id": conv.id}, conversation=conv.id,
                             part="turn-toast", name=title)


# How many models an agent moves through in one turn when its model fails (its own first).
MOST_TRIES = 4


# Runs ``attempt(connection)`` (one try of agent ``gid``'s turn, named ``name``) on its model in
#   conversation ``conv`` (``row``, its guest row), and, while it fails, on the next model on its
#   list (spread.backup: its roster, then the other connected plans, then Haskap's), at most
#   MOST_TRIES in all: a model at its usage limit is skipped without a request. Each move is a
#   step of its turn ("Moved to another model GPT-6.1-Sol → Opus 5.5 · at capacity"), never a
#   line in the chat; the row then says the model that answered. ``stop()`` says the
#   turn is to stop: no further try. One that declines to answer goes on by the rules of
#   harness.haskap_agents.declined, said as a quiet line; the row keeps its model.
# Returns: The last try's result (session.turn's), with the failure of a usage limit (kind,
#   reset_at, sent False) when every model was at one, and "by", the model that ended it.
def on_backups(conv, row: dict, gid: str, name: str, attempt, stop=lambda: False) -> dict:
    from harness.haskap_agents import activity, declined

    tried: list[str] = []
    conn = str(row["connection"])
    r: dict = {}
    turned = declined.Turn(conv, gid)
    while conn and len(tried) < MOST_TRIES:
        tried.append(conn)
        held = hosting.limit_now(conn)
        if held is not None:
            st = held["limit"]
            r = {"status": "failed", "sent": False, "failure": {
                "kind": "rate_limit_unknown" if st.get("unknown_reset") else "allowance_exhausted",
                "reset_at": st.get("reset_at"), "detail": "the plan's usage limit stands"}}
        else:
            r = attempt(conn)
        nxt = None if stop() else turned.next(r, tried)
        if stop() or nxt == "" or nxt is None and not (isinstance(r, dict) and r.get("status") == "failed"):
            break
        with conv.mu:
            nxt = nxt or spread.backup(conv.doc, gid, tried)
        if not nxt:
            break
        fail = r.get("failure") or {}
        why = (fail.get("detail") or fail.get("message") or "it declined to answer") \
            if isinstance(fail, dict) else str(fail)
        with contextlib.suppress(Exception):
            rec = activity.Recorder(conv.id, conv.root, gid, name)
            a = rec.start("model_switch", {"from": spread.name_of(conn), "to": spread.name_of(nxt),
                                           "why": " ".join(str(why).split())[:120]})
            rec.finish(a, str(why), False)
        conn = nxt
    if not stop():
        turned.tell(conn, guest=gid, name=name)
    if isinstance(r, dict):
        r["by"] = conn
    # (Declined: only this answer is another model's.)
    conn = turned.home[0] if turned.home else conn
    if conn and conn != row["connection"] and isinstance(r, dict) and r.get("status") != "failed":
        # It answered on a backup: its row (its next turn) is on that model now.
        with conv.mu:
            for x in conv.doc.get("guests") or []:
                if x.get("id") == gid:
                    x.update(connection=conn, family=spread.family(conn),
                             why="its model failed, so it moved to the next on its list")
        row.update(connection=conn, family=spread.family(conn))
    return r


# Returns: "Critic", "Critic and Reviewer", "Critic, Reviewer and Red team".
def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# Returns: The check-in of ``conv``'s agents' discussion still waiting on the person (its ask,
#   kind "discuss", unanswered), or None.
def _check_in(conv) -> dict | None:
    with conv.mu:
        return next((m["asks"] for m in reversed(conv.doc.get("messages") or [])
                     if (m.get("asks") or {}).get("kind") == "discuss"
                     and m["asks"].get("answer") is None), None)


# Puts what an agent asks the person to allow (``asks``: kind "guest" with its agent, name and the
#   event it would join in on, kind "haskap" with the agents whose points it would answer, or
#   kind "discuss" with ``since``, the round whose discussion would go on) in
#   ``conv``'s chat as a quiet line ``said``, with Let it speak and Not now (allow).
def _ask(conv, asks: dict, said: str) -> None:
    with conv.mu:
        conv.add("system", said, asks={"id": "k" + secrets.token_hex(6), **asks, "answer": None})


# The person's answer to what an agent asked (``ask_id``, its line in ``cid``'s chat): ``yes``
#   lets it speak (a guest on the event it asked about; Haskap answers the agents' points), no
#   leaves it.
# Returns: The view.  Errors: AgentError for no such question, one answered, or an agent that
#   has left; Busy while someone speaks.
def allow(cid: str, ask_id: str, yes: bool, *, root: Path | None = None, opener=None) -> dict:
    conv = _load_conv(Planner, cid, root)
    with conv.mu:
        msg = next((m for m in conv.doc.get("messages") or []
                    if (m.get("asks") or {}).get("id") == ask_id), None)
        if msg is None:
            raise AgentError("there is no such question here")
        asks = msg["asks"]
        if asks.get("answer") is not None:
            raise AgentError("this was answered already")
        if asks["kind"] == "guest" and yes and _row(conv.doc, asks["agent"]) is None:
            raise AgentError(f"{asks['name']} has left the conversation")
        asks["answer"] = "yes" if yes else "no"
    conv.save()
    if not yes and asks["kind"] != "discuss":
        return conv.view()
    if asks["kind"] == "haskap":
        return reply_to_guests(cid, list(asks.get("names") or []), root=root, opener=opener,
                               joined=bool(asks.get("joined")), allowed=True)
    if asks["kind"] == "discuss":
        # Let them go on: the discussion of that round goes on (_turns); That's enough: it ends.
        # Either way Haskap then replies once, to everyone who spoke in it (those it waited on,
        # reply_to_guests, and those who spoke since).
        spoke = _turns(cid, [], "", opener, root=root, epoch=floor.of(cid).epoch,
                       since=float(asks.get("since") or 0)) if yes else []
        names = list(dict.fromkeys([*(asks.get("names") or []),
                                    *(c["name"] for c in spoke if not c.get("failed"))]))
        if names and not _held_back(cid, floor.of(cid).epoch):
            return reply_to_guests(cid, names, root=root, opener=opener,
                                   joined=bool(asks.get("joined")))
        return _load_conv(Planner, cid, root).view()
    key, label, words = asks["key"], asks.get("label") or JOIN_LABEL, asks.get("words") or ""
    spoke = _turns(cid, [(asks["agent"], key)], words, opener, root=root,
                   epoch=floor.of(cid).epoch, events={key: (label, words)},
                   allowed={asks["agent"]})
    worried = [c["name"] for c in spoke if c.get("verdict") in ("concerns", "disagree")]
    if worried:
        return reply_to_guests(cid, worried, root=root, opener=opener, joined=True)
    return _load_conv(Planner, cid, root).view()


def _reply(conv, names: list[str], opener, joined: bool) -> dict:
    who = ", ".join(names)
    its = "its" if len(names) == 1 else "their"
    if joined:
        return conv.run(f"[System] {who} joined in above with concerns (something landed in "
                        f"{its} area). If the run should change, propose the change with "
                        "propose_task for the person to apply; otherwise say in a sentence why "
                        "not.", opener)
    # (Its reply is what it writes after its last tool call, as every runtime's answer is: the
    # plan first, then the reply, so the reply is kept.)
    return conv.run(f"[System] {who} gave {its} verdict above. If the plan should change, "
                    "first revise it with propose_task (the person applies it); then reply to "
                    "the critique in the conversation in a few sentences, saying what changed "
                    "and why.", opener)


# The person's answer to a card that offers agent ``gid`` in ``cid``'s chat. On Haskap's suggestion
#   (invite_guest outside Full auto) Invite brings it as one Haskap invited: asked what Haskap gave
#   as its reason, it gives its verdict and stays, and Haskap replies to it (follow_invites). On
#   an agent's own ("Critic would like to join", _offer) Let it in brings it on what it wanted to
#   join for; Not now (``yes`` False) leaves it out (places.passed). A full or closed chat takes
#   it: the person said so.
# Returns: The view.
# Errors: AgentError when no such agent was offered, or it is here already.
def take_suggestion(cid: str, gid: str, *, yes: bool = True, root: Path | None = None,
                    opener=None) -> dict:
    conv = _load_conv(Planner, cid, root)
    if not yes:
        if not places.passed(conv, gid):
            raise AgentError("that agent is here already, or was not offered")
        conv.save()
        return conv.view()
    with conv.mu:
        got = next((x for x in reversed(conv.doc.get("suggestions") or [])
                    if x.get("guest") == gid and not x.get("taken") and not x.get("passed")), None)
        if got is None or _row(conv.doc, gid) is not None:
            raise AgentError("that agent is here already, or was not offered")
        got["taken"] = True
        event = got.get("event")
        if not event:
            conv.doc.setdefault("invites", []).append(
                {"guest": gid, "name": got.get("name") or gid, "why": got.get("why") or "",
                 "at": _now()})
    conv.save()
    if not event:
        return follow_invites(cid, root=root, opener=opener)
    invite(cid, gid, root=root)
    key = str(event.get("key") or "")
    spoke = _turns(cid, [(gid, key)], str(event.get("words") or ""), opener, root=root,
                   epoch=floor.of(cid).epoch, allowed={gid},
                   events={key: (event.get("label") or JOIN_LABEL, event.get("words") or "")})
    worried = [c["name"] for c in spoke if c.get("verdict") in ("concerns", "disagree")]
    if worried:
        return reply_to_guests(cid, worried, root=root, opener=opener, joined=True)
    return _load_conv(Planner, cid, root).view()


# An agent that is not in ``cid``'s chat may join it: the one whose area ``events`` lands in best
#   (places.best), when the chat is open and has a free place and no other agent came or was
#   offered since ``since``. In Ask mode it is a card with Let it in and Not now
#   (take_suggestion); else it joins (invite), and speaks on the event as those here do.
# Inputs: ``events`` [(key, label, words the agent is given, the text matched, whether the person
#   said it)].
# Returns: (agent id, event key) when it joined, else None.
def _newcomer(cid: str, events: list, *, root: Path | None, since: float = 0.0
              ) -> tuple[str, str] | None:
    conv = _load_conv(Planner, cid, root)
    doc = conv.doc
    if not places.free(doc, held=True) or doc.get("intent") or any(
            float(x.get(k) or 0) >= since > 0 for rows, k in (
                (doc.get("guests"), "invited_at"), (doc.get("suggestions"), "at"))
            for x in rows or []) or any(
            m.get("stop") and float(m.get("at") or 0) >= since > 0
            for m in doc.get("messages") or []):
        return None                     # (one came just now, or Haskap's turn failed)
    got = places.best(conv, [(text, mine) for _, _, _, text, mine in events])
    if got is None:
        return None
    agent, i = got
    key, label, words = events[i][:3]
    if acting.on(agent["id"]):
        try:
            invite(cid, agent["id"], root=root)
        except AgentError:
            return None                 # gone, or no longer to be @mentioned: nobody joins
        return agent["id"], key

    # (The card and what became of it are one by this id: the same agent may be offered again.)
    card = secrets.token_hex(4)

    def offer(c) -> None:
        with c.mu:
            c.doc.setdefault("suggestions", []).append({
                "id": card, "guest": agent["id"], "name": agent["name"], "at": _now(), "why": "",
                "event": {"key": key, "label": label, "words": str(words)[:1500]}})
        c.add("system", f"{agent['name']} would like to join", suggest={
            "id": card, "guest": agent["id"], "name": agent["name"], "why": "", "join": True})

    _edit(cid, root, offer)
    return None


# The agents Haskap asked in its last turn: those it invited (invite_guest: each joins, and
#   stays) and those here it @mentioned in its reply ("@critic, is two retries enough?"). They
#   answer together, as agents asked by name do (_turns), then Haskap replies to them once: its
#   reply to them asks no one again. Called after each of Haskap's turns that a person's message
#   started (post, answer_survey, reject_survey).
# Returns: The view.
def follow_invites(cid: str, view: dict | None = None, *, root: Path | None = None,
                   opener=None) -> dict:
    conv = _load_conv(Planner, cid, root)
    with conv.mu:
        invites = list(conv.doc.get("invites") or [])
        conv.doc["invites"] = []
        # Its reply of this round (after the person's last message), once.
        reply = None
        for m in reversed(conv.doc.get("messages") or []):
            if m.get("who") == "person":
                break
            if m.get("who") == "planner" and not m.get("asked_agents"):
                reply = m
                break
        asked = [(i["guest"], str(i.get("why") or "")) for i in invites]
        if reply is not None:
            reply["asked_agents"] = True
            said = str(reply.get("text") or "")
            asked += [(x["id"], said[:1500]) for x in mentioned(conv.doc, said)
                      if not any(x["id"] == a for a, _ in asked)]
    conv.save()
    if not asked:
        return view if view is not None else conv.view()
    fl = floor.of(cid)
    epoch = fl.epoch
    plan, events = [], {}
    for gid, why in asked:
        if fl.epoch != epoch:
            break
        if _row(_load_conv(Planner, cid, root).doc, gid) is None:
            with contextlib.suppress(AgentError):
                invite(cid, gid, root=root)
        # (Asked by name, by Haskap: it answers past the cap of replies, never as joining in.)
        key = f"agent:haskap-{secrets.token_hex(4)}:{gid}"
        events[key] = ("Haskap asks you:", why or "Check the plan.")
        plan.append((gid, key))
    try:
        spoke = _turns(cid, plan, "", opener, root=root, epoch=epoch, more=True, events=events,
                       asked="haskap")
    except Busy:
        return _load_conv(Planner, cid, root).view()
    names = [c["name"] for c in spoke if not c.get("failed")]
    if _held_back(cid, epoch):
        return _load_conv(Planner, cid, root).view()
    return reply_to_guests(cid, names, root=root, opener=opener)


# Answers ``cid``'s open survey (harness.haskap_agents.planner.answer_survey), then lets the
#   guests Haskap invited speak (follow_invites).
def answer_survey(cid: str, answers, *, root: Path | None = None, opener=None) -> dict:
    from harness.haskap_agents import planner

    v = planner.answer_survey(cid, answers, root=root, opener=opener)
    return follow_invites(cid, v, root=root, opener=opener)


# Rejects ``cid``'s open survey (harness.haskap_agents.planner.reject_survey), then lets the
#   guests Haskap invited speak (it may invite one to check what it assumed).
def reject_survey(cid: str, *, root: Path | None = None, opener=None) -> dict:
    from harness.haskap_agents import planner

    v = planner.reject_survey(cid, root=root, opener=opener)
    return follow_invites(cid, v, root=root, opener=opener)


# Returns: The text of plan ``steps`` (each step's entry and what it does), by step number.
def _plan_text(steps) -> dict[int, str]:
    return {int(s.get("n") or i + 1): f"step {s.get('n') or i + 1} ({s.get('entry')}): "
            f"{s.get('does') or ''}" for i, s in enumerate(steps or []) if isinstance(s, dict)}


# After Haskap's turn on the person's message ``text`` (said at ``said_at``): agents join in on
#   what landed in their area: the person's message, Haskap's reply, a change Haskap made to the
#   plan (``before`` its steps' text and task version before the turn), and the agents the
#   person's message stopped or left waiting (they answer it instead). At most floor.REPLY_CAP
#   in all, unless the person asked for more; when there is room for one more reply, an agent
#   that is not here may join for it (_newcomer). Haskap then answers the ones with concerns.
# Returns: The view (``view``, when given and nobody joined in).
def _join_in(cid: str, text: str, said_at, before: tuple, carried, epoch: int, *,
             root: Path | None, opener, view: dict | None = None) -> dict:
    conv = _load_conv(Planner, cid, root)
    doc = conv.doc
    pkey = f"msg:{said_at}"
    events = {pkey: (JOIN_LABEL, text), pkey + ":again": (CARRIED_LABEL, text)}
    plan: list[tuple[str, str]] = []
    taken: set[str] = set()
    # What landed, for an agent that is not here: (key, label, words, text, the person's own).
    landed = [(pkey, JOIN_LABEL, text, text, True)]

    def add(ids, key) -> None:
        for a in ids:
            if a not in taken:
                taken.add(a)
                plan.append((a, key))

    add([a for a in carried if _row(doc, a)], pkey + ":again")
    add(floor.area(conv, text, pkey, but=taken), pkey)
    msgs = doc.get("messages") or []
    reply = next((m for m in reversed(msgs) if m.get("who") == "planner"
                  and (m.get("at") or 0) >= (said_at or 0) and not m.get("stop")), None)
    if reply is not None and str(reply.get("text") or "").strip():
        hkey = f"msg:{reply.get('at')}"
        events[hkey] = (JOIN_LABEL, "Haskap said: " + str(reply["text"])[:1500])
        landed.append((hkey, *events[hkey], str(reply["text"]), False))
        add(floor.area(conv, reply["text"], hkey, but=taken), hkey)
    old_text, old_version = before
    version = int((doc.get("task") or {}).get("version") or 0)
    if version > old_version:
        # A change Haskap made to the plan lands in the area of each agent it is about.
        new = _plan_text(doc.get("plan"))
        changed = " ".join(t for n, t in new.items() if old_text.get(n) != t)
        if changed:
            vkey = f"plan:v{version}"
            events[vkey] = (EVENT_LABEL, "Haskap changed the plan: " + changed[:1500])
            landed.append((vkey, *events[vkey], changed, False))
            add(floor.area(conv, changed, vkey, but=taken), vkey)
    more = floor.asks_for_more(text)
    if (more or len(plan) < floor.REPLY_CAP) and floor.of(cid).epoch == epoch:
        came = _newcomer(cid, landed, root=root, since=float(said_at or 0))
        if came is not None:
            plan.append(came)
        conv = _load_conv(Planner, cid, root)
    if not plan:
        return view if view is not None and len(conv.doc.get("messages") or []) \
            == len(view.get("messages") or []) else conv.view()
    keep = floor.order([], [a for a, _ in plan], more=more)
    spoke = _turns(cid, [(a, k) for a, k in plan if a in keep], text, opener, root=root,
                   epoch=epoch, more=more, events=events)
    worried = [c["name"] for c in spoke if c.get("verdict") in ("concerns", "disagree")]
    if worried and not _held_back(cid, epoch):
        return reply_to_guests(cid, worried, root=root, opener=opener, joined=True)
    return _load_conv(Planner, cid, root).view()


# One message the person posts in the chat box: "/invite <guest>", "/dismiss <guest>", letting
#   agents go ("@critic you can go", "everyone can go"), a message @mentioning agents (@all: every
#   one here), or anything else for the planner (then agents join in on what landed in their
#   area). The person goes first: an agent reply still being written stops ("Reviewer stopped to
#   let you speak"), and the agents answer this message instead.
# Returns: The view.  Errors: as the action taken.
def post(cid: str, text: str, *, spoken: bool = False, root: Path | None = None,
         opener=None, available: list[str] | None = None, files: dict | None = None,
         answers: bool = True) -> dict:
    text = str(text or "").strip()
    # A saved agent whose "Available to @mention in chats" is off cannot be brought in: said so.
    off = unmentionable_in(text)
    if off:
        raise AgentError(off)
    m = _CMD.match(text)
    if files and files.get("files") and (m or asked(_load_conv(Planner, cid, root).doc, text)):
        raise AgentError("files go to Haskap: send them without a command or an "
                         "@mention")
    if m:
        verb, name = m.group(1).lower(), m.group(2).strip()
        if verb == "invite":
            return invite(cid, name, available=available, root=root)
        return dismiss_now(cid, name, why="removed", root=root)
    fl = floor.of(cid)
    epoch, _ = fl.person_speaks()
    fl.wait_calm(floor.STOP_WAIT)
    fl.round_start()
    # (The profiles of the agents that may join, ready by the end of Haskap's turn.)
    places.warm()
    try:
        return _person_round(cid, text, epoch, spoken=spoken, root=root, opener=opener,
                             files=files, answers=answers)
    finally:
        fl.round_end()


def _person_round(cid: str, text: str, epoch: int, *, spoken: bool, root: Path | None,
                  opener, files: dict | None, answers: bool = True) -> dict:
    fl = floor.of(cid)
    stopped, carried = fl.take_stopped(), fl.take_carried()
    if stopped:
        # Each reply the message stopped, said quietly just before it.
        def say_stopped(c) -> None:
            for a in stopped:
                row = _row(c.doc, a)
                if row is not None:
                    c.add("system", f"{row['name']} stopped to let you speak", guest=a,
                          floor="stopped")

        _edit(cid, root, say_stopped)
    conv = _load_conv(Planner, cid, root)
    gone, everyone = floor.leaves(conv.doc, text)
    rest, recorded = text, False
    if gone:
        rest = floor.without_leaves(conv.doc, text)
        recorded = _edit(cid, root, lambda c: c.add(
            "person", text, **({"spoken": True} if spoken else {})))
        for a in gone:
            with contextlib.suppress(AgentError):
                dismiss_now(cid, a, why="everyone" if everyone else "told", root=root)
        carried = [a for a in carried if a not in gone]
        if len(re.findall(r"\w+", rest)) < 2:
            return _load_conv(Planner, cid, root).view()
    conv = _load_conv(Planner, cid, root)
    if asked(conv.doc, rest) or _uninvited(conv.doc, rest):
        return mention(cid, rest, root=root, opener=opener, epoch=epoch, carried=carried,
                       recorded=recorded, spoken=spoken)
    before = (_plan_text(conv.doc.get("plan")),
              int((conv.doc.get("task") or {}).get("version") or 0))
    fl.begin(floor.HASKAP)
    try:
        v = (conv.run(rest, opener) if recorded else
             _planner_say(cid, rest, spoken=spoken, root=root, opener=opener, files=files,
                         answers=answers))
    finally:
        fl.end(floor.HASKAP)
    said_at = next((m.get("at") for m in reversed(v.get("messages") or [])
                    if m.get("who") == "person"), None)
    v = follow_invites(cid, v, root=root, opener=opener)
    if fl.epoch != epoch or not (v.get("guests") or carried or places.free(v)):
        return v
    return _join_in(cid, rest, said_at, before, carried, epoch, root=root, opener=opener, view=v)


# A step of a run of ``cid``'s plan finished, or another event landed (``key`` names it once,
#   ``text`` says it): each agent whose area it is about joins in, at most once per event and
#   floor.REPLY_CAP in all, after any round on the floor now, and one that is not here may join
#   for it (_newcomer); Haskap then answers the ones with
#   concerns (a change to the run is its card, which the person applies).
# Returns: The view, or None when it landed in no agent's area here.
def on_event(cid: str, key: str, text: str, *, root: Path | None = None,
             opener=None) -> dict | None:
    conv = _load_conv(Planner, cid, root)
    ids = floor.order([], floor.area(conv, text, key))
    if len(ids) < floor.REPLY_CAP:
        came = _newcomer(cid, [(key, EVENT_LABEL, text, text, False)], root=root)
        ids += [came[0]] if came is not None else []
    if not ids:
        return None
    fl = floor.of(cid)
    if not fl.wait_calm(TURN_SECONDS):
        return None
    epoch = fl.epoch
    fl.round_start()
    try:
        spoke = _turns(cid, [(a, key) for a in ids], text, opener, root=root,
                       epoch=epoch, events={key: (EVENT_LABEL, text)})
        worried = [c["name"] for c in spoke if c.get("verdict") in ("concerns", "disagree")]
        if worried and not _held_back(cid, epoch):
            return reply_to_guests(cid, worried, root=root, opener=opener, joined=True)
        return _load_conv(Planner, cid, root).view()
    finally:
        fl.round_end()


# Returns: The steps of the run in ``folder`` that finished, from its audit records:
#   [{"node", "entry", "status"}] in the order they finished.
def finished_steps(folder) -> list[dict]:
    from harness.record.jsonl import read_steps

    try:
        recs = [r for r in read_steps(Path(folder) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        return []
    return [{"node": str(r.get("state") or r.get("node") or ""),
             "entry": str(r.get("entry_id") or ""), "status": str(r.get("status") or "")}
            for r in recs if r.get("event") == "adapter_finished"]


# Notes the steps of run ``folder`` (of ``cid``'s plan) that finished since it was last looked at,
#   and lets the agents whose area each is about join in on it (on_event, in the background
#   unless ``wait``). Never fails its caller (the run's page).
# Returns: The event keys new this time.
def watch_run(cid: str, folder, *, root: Path | None = None, opener=None,
              wait: bool = False) -> list[str]:
    try:
        conv = _load_conv(Planner, cid, root)
    except AgentError:
        return []
    if not conv.doc.get("guests") and not places.free(conv.doc):
        return []
    run_id = Path(folder).name
    seen = set((conv.doc.get("floor") or {}).get("steps_seen") or [])
    steps = {int(s.get("n") or 0): s for s in conv.doc.get("plan") or [] if isinstance(s, dict)}
    new = []
    for s in finished_steps(folder):
        key = f"step:{run_id}:{s['node']}"
        if not s["node"] or key in seen:
            continue
        m = re.match(r"^s(\d+)-", s["node"])
        step = steps.get(int(m.group(1))) if m else None
        n = m.group(1) if m else s["node"]
        e = _entry_name(s["entry"])
        words = (f"{e} finished step {n}" + (f" ({s['status']})" if s["status"] else "")
                 + (f": {step.get('does')}" if step and step.get("does") else ""))
        new.append((key, words))
    if not new:
        return []

    def note(c) -> None:
        rows = c.doc.setdefault("floor", {}).setdefault("steps_seen", [])
        rows.extend(k for k, _ in new if k not in rows)
        del rows[:-200]

    if not _edit(cid, root, note, wait=0.5):
        return []          # the conversation is busy: looked at again on the next read
    for key, words in new:
        if wait:
            on_event(cid, key, words, root=root, opener=opener)
        else:
            threading.Thread(target=_quiet_event, args=(cid, key, words, root, opener),
                             daemon=True, name=f"join-{cid}").start()
    return [k for k, _ in new]


def _quiet_event(cid, key, words, root, opener) -> None:
    with contextlib.suppress(Exception):    # a join-in that fails is not the run's page's
        on_event(cid, key, words, root=root, opener=opener)


# Returns: Catalog entry ``eid``'s name (its id when it is not listed).
def _entry_name(eid: str) -> str:
    try:
        from harness.entries import registry

        e = registry.get(eid)
    except Exception:  # noqa: BLE001 - a name is only words
        e = None
    return e.manifest.name if e is not None else (eid or "A step")


# ----------------------------------------------------------------- who's here

# The person sets chat ``cid`` in its In this chat panel: whether agents may join by themselves
#   (``is_open``), for how many places (``seats``: harness.haskap_agents.places), or whether its
#   agents spread over model families (``spread_on``: they pick their models again, said when one
#   moved).
# Returns: The view.  Errors: ValueError for a value that is none, or a teammate's chat, which is
#   set on their side; AgentError for no such conversation.
def set_chat(cid: str, *, is_open=None, seats=None, spread_on=None, root: Path | None = None) -> dict:
    conv = _load_conv(Planner, cid, root)
    given = [x for x in (is_open, seats, spread_on) if x is not None]
    if not given or places.theirs(conv.doc) or any(
            not isinstance(x, bool) for x in (is_open, spread_on) if x is not None):
        raise ValueError("nothing to set")
    if spread_on is not None:
        for line in spread.set_chat(conv, spread_on):
            conv.add("system", line, spread=True)
        conv.save()
    else:
        places.set_by_person(conv, is_open=is_open, places=seats)
    return conv.view()


# Returns: Who the In this chat button lists for conversation view ``v``: {"haskap": {"name", "model"}, "agents":
#   [{"id", "name", "handle", "model" (its model's name, "Opus 5.5"), "connection", "kind"}] in the
#   order they joined, "join" (whether agents may join by themselves, and its places: places.view;
#   None where none does), "spread" (the chat's Spread models switch; None in a teammate's chat)}.
def here(v: dict, *, root: Path | None = None) -> dict:
    agents = []
    for g in v.get("guests") or []:
        gid = str(g.get("id") or "")
        conn = str(g.get("connection") or "")
        agents.append({"id": gid, "name": str(g.get("name") or gid), "handle": handles.of_row(g, v),
                       "model": spread.name_of(conn) if conn else "", "connection": conn,
                       "kind": str(g.get("kind") or getattr(GUESTS.get(gid), "kind", "critic"))})
    conn = str(v.get("connection") or "")
    # Each agent's color and picture (its version), for every agent that spoke here (one that
    # left too).
    from harness.haskap_agents import avatars, colors

    palette = colors.all_colors()
    said = sorted(a for a in {str(m.get("guest") or "") for m in v.get("messages") or []}
                  | {a["id"] for a in agents} if a)
    return {"haskap": {"name": "Haskap", "model": spread.name_of(conn) if conn else ""},
            "agents": agents, "join": places.view(v),
            "spread": None if places.theirs(v) else spread.chat_on(v),
            "colors": {a: palette.get(a, colors.PALETTE[0]) for a in said},
            "avatars": avatars.versions(said)}
