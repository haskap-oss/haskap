# harness/haskap_agents/groupchat.py
# Purpose: The group chat around a conversation with Haskap. An agent (a guest) comes in when the
#   person @mentions it (or /invite Critic) or Haskap invites it (its invite_guest tool), said as a
#   system line ("Critic joined the conversation", "Haskap invited Critic"), and stays until it
#   leaves: × on its chip, "@critic you can go" or "everyone can go", each said as a quiet line
#   ("Critic left · you removed it"); @critic brings it back with what it knew. The agents work
#   as a group under Haskap's floor control (harness.haskap_agents.floor): one speaker at a time,
#   the person first, then the agents they named, then agents joining in because something
#   landed in their area (at most once per event: a step finishing, a change in its topic, a
#   message about its topic), at most two agent replies per message of the person's unless they
#   ask for more; the person's message stops an agent reply still being written ("Reviewer
#   stopped to let you speak") and the agents answer the new message instead. Before working an
#   agent claims a topic (its claim_topic tool); every agent's brief shows the claims, so another
#   picks something else or adds to that point. Haskap replies to the agents' points before it
#   revises the plan (reply_to_guests); agents only suggest: Haskap proposes a change as a card
#   and the person applies it. An agent with nothing in its area for twenty minutes is offered
#   for removal in the page's corner notification only (``idle_answer``), never in the chat. A
#   guest is a host agent given a skill from the catalog (the Critic: the Premortem pack's
#   premortem skill; the Red team and the Assumption auditor: the Plan Critique pack's
#   red-team-review and assumption-audit; the Explainer: the Explain Simply pack's
#   explain-simply), run on the first available model of its roster, or with its own Spread
#   models pill on (its View agent on Agents and workflows), of a model family no other agent
#   here uses (harness.haskap_agents.spread;
#   with no roster, on a connection of another model family than the planner's where one is
#   connected, Haskap's cross-family rule). Each turn is a new session that sees only the task,
#   its plan and the alternatives, the facts Haskap verified about the project (never the
#   person's decisions or notes unless Settings, Memory says so), who is on what in the chat
#   (with each agent's last point), what it said itself earlier here, and the person's message
#   or the event, never the conversation. A guest advises only: its tools read the catalog,
#   claim its topic and give one verdict card (agree, concerns or disagree, a summary, points);
#   it cannot edit the task or start runs. Only the card reaches the planner, on its next turn.
#   One speaker at a time: a guest's turn holds the conversation's lock as the planner's does.
# Used by: harness.ui.agents_routes (the chat box, the chips strip, the idle notification),
#   harness.voice.call, harness.ui.host_runs (a step finishing), tests/haskap_agents,
#   scripts/live_haskap_agents.py.
#
# A guest that could not answer keeps what it was asked on its card. At a plan's usage limit
# the card says so as the planner's own stop does (when the limit resets, in the person's time;
# Try again for a limit with no reset time), and Retry (``retry``) asks the guest again once the
# limit has reset; while a recorded limit stands, nothing is sent, before or on a retry.
#
# Who may be invited (GUESTS) is fixed here. Every critic guest runs a skill from a catalog
# entry; Haskap writes none of its own (the Explainer: the Explain Simply pack's explain-simply).
# The Researcher is the one guest of another kind (kind "researcher", harness.haskap_agents
# .researcher): it answers questions from the web through two catalog entries (Vane, GPT
# Researcher), its know-how Haskap's own skill file (skills/researcher.md); it may be asked
# before there is a plan, stays after it answers (a follow-up keeps its thread) until it is
# dismissed, and its answer is a Sources card, not a verdict.

from __future__ import annotations

import contextlib
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.haskap_agents import catalog_view, floor, hosting, spread, tools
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

# The most guests a conversation may have at once.
MAX_GUESTS = 4


# A guest that can be invited: its id, name, what it does, and its skill: a catalog skill
# pack's skill (``entry``, ``skill``).
@dataclass(frozen=True)
class Guest:
    id: str
    name: str
    does: str
    entry: str
    skill: str
    # "critic" (gives a verdict on the plan) or "researcher" (answers from the web).
    kind: str = "critic"
    # A skill file of Haskap's own (skills/), for a guest whose know-how is not a catalog
    #   pack's skill ("" for the critics); and the further catalog entries it runs.
    own_skill: str = ""
    also: tuple[str, ...] = ()


GUESTS: dict[str, Guest] = {g.id: g for g in (
    Guest("critic", "Critic", "Assumes the plan already failed and works back to why: what is "
          "weak, missing or risky.", entry="premortem", skill="premortem"),
    Guest("red-team", "Red team", "Attacks the plan as a room of hostile experts would, then "
          "ranks the most dangerous risks and the changes that would most strengthen it.",
          entry="plan-critique", skill="red-team-review"),
    Guest("assumptions", "Assumption auditor", "Names the assumptions the plan rests on, ranks "
          "them by how much depends on each, and flips each to see which one breaking would "
          "sink it.", entry="plan-critique", skill="assumption-audit"),
    Guest("reviewer", "Reviewer", "Checks the plan's claims, evidence and method the way a "
          "careful scientific reviewer would.", entry="scientific-skills",
          skill="scientific-critical-thinking"),
    Guest("explainer", "Explainer", "Explains the task and its plan in plain words: the gist "
          "in one sentence, a plain version with an everyday comparison, why it matters to "
          "you, and what the simple version leaves out.", entry="explain-simply",
          skill="explain-simply"),
    Guest("researcher", "Researcher", "Answers questions from the web like Perplexity: a short "
          "answer with numbered citations and its sources; on request it researches in depth "
          "and writes a cited report.", entry="vane", skill="", kind="researcher",
          own_skill="researcher.md", also=("gpt-researcher",)),
)}

_VERDICTS = ("agree", "concerns", "disagree")
_CMD = re.compile(r"^/(invite|dismiss)\s+@?(\S.*)$", re.IGNORECASE)


# Returns: The guest named ``name`` (its id or name, any case, an "@" allowed), or None.
def find(name: str) -> Guest | None:
    n = str(name or "").strip().lstrip("@").lower()
    return next((g for g in GUESTS.values() if n in (g.id, g.name.lower())), None)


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
    if g.own_skill:
        return skill(g.own_skill)
    try:
        return catalog_view.skill_text(g.entry, g.skill)
    except catalog_view.SkillUnavailable as exc:
        if exc.kind == "unlisted":
            raise AgentError(f"the {g.name}'s catalog entry {g.entry} is not a listed skill "
                             "pack") from None
        if exc.kind == "source":
            raise AgentError(f"the {g.name}'s skill cannot be used: {exc.why}") from None
        raise AgentError(exc.why) from None


# Returns: Haskap's short guest frame (skills/guest.md) with guest ``g``'s name in it: what its
#   session is given before its skill, and what Agents and workflows shows as its instructions.
def frame(g: Guest) -> str:
    if g.kind == "researcher":
        return skill(g.own_skill)
    return skill("guest.md").replace("{name}", g.name)


# Returns: The instructions a guest's session is given: Haskap's short guest frame, then
#   its skill with its credit.
def instructions(g: Guest) -> str:
    if g.kind == "researcher":
        # Its own skill, then the catalog entries it runs, with their credit.
        from harness.entries import registry

        credit = []
        for eid in (g.entry, *g.also):
            e = registry.get(eid)
            if e is not None:
                c = catalog_view.credit(e)
                credit.append(f"{c.get('name')} ({c.get('repo')}, {c.get('licence')}, "
                              f"pinned {c.get('version')})")
        return frame(g) + ("\n--- The catalog entries you run: " + "; ".join(credit) + " ---\n"
                           if credit else "")
    src = source_of(g)
    head = (f"--- Skill from the catalog: {g.skill}, from {src.get('name')} "
            f"({src.get('repo')}, {src.get('licence')}, pinned {src.get('version')}) ---")
    return frame(g) + "\n" + head + "\n\n" + skill_text(g)


# ----------------------------------------------------------------- the roster

# Returns: Every guest that can be invited into ``cid``: id, name, what it does, where its
#   skill comes from (the catalog's credit), whether invited (with its
#   connection) and whether the planner suggested it.
def roster(cid: str, *, root: Path | None = None) -> list[dict]:
    doc = _load_conv(Planner, cid, root).doc
    invited = {x["id"]: x for x in doc.get("guests") or []}
    suggested = {x["guest"] for x in doc.get("suggestions") or []}
    return [{"id": g.id, "name": g.name, "does": g.does, "source": source_of(g),
             "invited": g.id in invited, "guest": invited.get(g.id),
             "suggested": g.id in suggested}
            for g in GUESTS.values()]


# Invites guest ``name`` into conversation ``cid``. A guest that was here before comes back with
#   what it knew (its topic, when no one else took it, and its earlier points, in its brief).
# Inputs: ``connection`` a model reference the person chose ("" picks one of another model
#   family where one is usable); ``available`` the usable references (None: the connected
#   plans).
# Returns: The conversation's view.
# Errors: AgentError for a guest that is not one, one already invited, or too many guests.
def invite(cid: str, name: str, *, connection: str = "", available: list[str] | None = None,
           root: Path | None = None) -> dict:
    conv = _load_conv(Planner, cid, root)
    g = find(name)
    if g is None:
        raise AgentError(f"there is no guest {name!r}; guests: "
                         + ", ".join(x.name for x in GUESTS.values()))
    with conv.mu:
        guests = conv.doc.setdefault("guests", [])
        if any(x["id"] == g.id for x in guests):
            raise AgentError(f"the {g.name} is already here")
        if len(guests) >= MAX_GUESTS:
            raise AgentError(f"a conversation can have at most {MAX_GUESTS} guests")
        # Its roster, with Spread models as set on Agents and workflows (harness.haskap_agents.spread).
        pick = spread.choose_guest(conv.doc, g.id, available, connection)
        now = _now()
        guests.append({"id": g.id, "name": g.name, "invited_at": now, "active_at": now, **pick})
    back = floor.knew(conv, g.id)[1]
    # A system line, as a conversation says who comes and goes; where it runs is on its row
    # (and in the line when Spread chose it); a quiet line when it stays on its first model.
    conv.add("system", f"{g.name} is back with what it knew" if back else
             spread.join_line(g.name, pick), guest=g.id,
             connection=pick["connection"], cross_family=bool(pick["cross_family"]),
             note=str(pick.get("note") or ""), why=str(pick.get("why") or ""))
    stays = spread.stays_line(g.name, pick)
    if stays:
        conv.add("system", stays, guest=g.id, spread=True)
    conv.save()
    if back:
        # Its topic from before (on its row in the ledger) is its again, if no one took it.
        floor.recall(conv, g.id, g.name)
    return conv.view()


# How each way of leaving is said on its quiet line ("Critic left · you removed it").
LEFT = {"removed": "you removed it", "told": "you said it can go",
        "everyone": "you let everyone go", "call": "the call ended"}


# Dismisses guest ``name`` from ``cid`` (``why`` one of LEFT: × on its chip or the corner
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
        g = find(name)
        with conv.mu:
            guests = conv.doc.get("guests") or []
            if g is None or not any(x["id"] == g.id for x in guests):
                raise AgentError(f"{name!r} is not a guest here")
            # (Its row in the ledger keeps its topic: what it knew, when it comes back.)
            conv.doc["guests"] = [x for x in guests if x["id"] != g.id]
        floor.of(cid).lower_hand(g.id)
        conv.add("system", f"{g.name} left · {LEFT.get(why, LEFT['removed'])}", guest=g.id,
                 left=why if why in LEFT else "removed")
        conv.save()
        return conv.view()
    finally:
        lock.release()


# Removes guest ``name`` from ``cid`` now, as × on its chip (or the corner notification's
#   Remove) does: an agent speaking or waiting for the floor is stopped first, then it leaves.
#   (Not named remove: the UI's read-only test takes a call named remove for a file deletion.)
# Returns: The view.  Errors: as dismiss.
def dismiss_now(cid: str, name: str, *, why: str = "removed", root: Path | None = None) -> dict:
    g = find(name)
    fl = floor.of(cid)
    if g is not None:
        with fl.mu:
            if g.id in fl.queue:
                fl.queue.remove(g.id)
            speaking = fl.speaker == g.id
            if speaking:
                fl.cancel.set()
        end = time.monotonic() + floor.STOP_WAIT
        while speaking and fl.speaker == g.id and time.monotonic() < end:
            time.sleep(0.05)
    return dismiss(cid, name, why=why, root=root)


# Returns: The invited guests ``text`` @mentions, in the order mentioned.
def mentioned(doc: dict, text: str) -> list[dict]:
    found = []
    for x in doc.get("guests") or []:
        names = {x["name"], x["id"]}
        hits = [m.start() for n in names for m in re.finditer(
            r"(?<![\w@])@" + re.escape(n) + r"\b", text, re.IGNORECASE)]
        if hits:
            found.append((min(hits), x))
    return [x for _, x in sorted(found, key=lambda t: t[0])]


# Returns: The names ``text`` @mentions that are guests but not invited.
def _uninvited(doc: dict, text: str) -> list[str]:
    here = {x["id"] for x in doc.get("guests") or []}
    out = []
    for m in re.finditer(r"(?<![\w@])@([A-Za-z][\w-]*)", text):
        g = find(m.group(1))
        if g is not None and g.id not in here:
            out.append(g.name)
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
            for s in doc.get("surveys") or [] for q in s.get("questions") or []]}
    facts = ""
    project = (doc.get("project") or {}).get("path") if isinstance(doc.get("project"), dict) \
        else ""
    if project and doc.get("memory") is not False:
        from harness import memory

        facts = memory.for_guests(project, json.dumps(doc.get("task") or {}) + "\n" + text)
    group = ("\n\n" + floor.brief_part(conv, gid)) if gid and conv is not None else ""
    return ("The task, its plan and the alternatives:\n" + json.dumps(seen, indent=1)
            + (f"\n\n{facts}" if facts else "") + group
            + "\n\n" + (label or "The person asks you:") + "\n" + text)


# Runs guest ``row`` (an invited guest) once on ``text`` in a new session, and records its
#   reply (for the person) and its card (for the person and the planner). Its claim_topic tool
#   keeps its topic in the conversation's claims (floor.claim: another agent's topic is refused).
# Inputs: ``cancelled()`` says its reply is to stop (the person spoke over it, × on its chip,
#   Stop): it then ends at once and records nothing; ``joined`` it joins in (something landed in
#   its area), not asked by name; ``label`` what its brief calls ``text``.
# Returns: The card, with what it said (``said``, not kept); for a stopped reply
#   {"guest", "name", "stopped": True, "failed": True}.
def _speak(conv, row: dict, text: str, opener, *, asked: str = "person", cancelled=None,
           joined: bool = False, label: str = "") -> dict:
    from harness.haskap_agents import activity

    g = GUESTS[row["id"]]
    # What its turn does is recorded call by call while it runs (activity), as its own turn.
    with activity.turn(conv.id, conv.root, g.id, g.name) as t:
        out = _speak_turn(conv, row, text, opener, asked=asked, cancelled=cancelled,
                          joined=joined, label=label)
        if t:
            t["state"] = ("stopped" if out.get("stopped") else
                          "failed" if out.get("failed") else "done")
        return out


# One guest's turn (see _speak, which records it as a turn).
def _speak_turn(conv, row: dict, text: str, opener, *, asked: str = "person", cancelled=None,
                joined: bool = False, label: str = "") -> dict:
    from harness.haskap_agents import activity

    g = GUESTS[row["id"]]
    with conv.mu:
        floor.touch(conv.doc, g.id)
    if g.kind == "researcher":
        from harness.haskap_agents import researcher

        return researcher.speak(conv, row, text, opener, asked=asked)
    card: dict = {}

    def take(a: dict) -> tuple[str, bool]:
        with conv.mu:
            return floor.claim(conv, g.id, g.name, a.get("topic"))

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

    held = hosting.limit_now(row["connection"])
    stop = cancelled or (lambda: False)
    if held is not None:
        # The guest's plan is at a usage limit Haskap recorded: nothing is sent.
        st = held["limit"]
        r = {"status": "failed", "sent": False, "failure": {
            "kind": "rate_limit_unknown" if st.get("unknown_reset") else "allowance_exhausted",
            "reset_at": st.get("reset_at"), "detail": "the plan's usage limit stands"}}
    else:
        from harness.voice import call_tools

        kind = support.connection_of(hosting.split(row["connection"])[0])
        # (On a voice call a guest only speaks: no tools of the call; harness.voice.)
        server = tools.Server(tools.guest_tools(give, kind, claim=take),
                              recorder=activity.Recorder(conv.id, conv.root, g.id, g.name))
        session = None
        try:
            session = hosting.open_session(row["connection"], instructions(g), server.path,
                                           opener, place=conv.place(),
                                           limit=conv.spend_allowance(), agent=f"guest-{g.id}")
            with conv.mu:
                told = call_tools.note(conv.id, g.name) + brief(conv.doc, text, g.id, label,
                                                                      conv=conv)
            r = {"status": "interrupted"} if stop() else session.turn(
                text=told, images=[], output_schema=None, timeout=TURN_SECONDS,
                cancelled=stop)
        except Exception as exc:  # noqa: BLE001 - a guest's failure is said, never hidden
            r = {"status": "failed", "failure": {"detail": f"{type(exc).__name__}: {exc}"}}
        finally:
            server.close()
            if session is not None:
                with contextlib.suppress(Exception):   # closing never fails the chat
                    session.close()
    if stop() or (isinstance(r, dict) and r.get("status") == "interrupted"):
        # Stopped mid-reply: nothing of it is kept (the person spoke, or it was removed).
        return {"guest": g.id, "name": g.name, "stopped": True, "failed": True}
    ok = isinstance(r, dict) and r.get("status") == "completed"
    reply = str(r.get("text") or "").strip() if ok else ""
    if not ok:
        fail = (r.get("failure") or {}) if isinstance(r, dict) else {}
        fail = fail if isinstance(fail, dict) else {"detail": str(fail)}
        why = fail.get("detail") or fail.get("message") or "no detail"
        stop = _limit_stop(row["connection"], fail, sent=r.get("sent") is not False)
        out = {"guest": g.id, "name": g.name, "verdict": "none", "at": _now(),
               "summary": (stop["error"].replace("{name}", g.name) if stop else
                           f"The {g.name} could not answer: {why}"), "points": [],
               "failed": True}
        if stop:
            out["stop"] = {**stop, "error": out["summary"]}
    elif not card:
        out = {"guest": g.id, "name": g.name, "verdict": "none", "at": _now(),
               "summary": f"The {g.name} answered but gave no verdict.", "points": []}
    else:
        out = {"guest": g.id, "name": g.name, "at": _now(), **card}
    out.update(id=secrets.token_hex(6), connection=row["connection"],
               family=row.get("family", ""),
               cross_family=bool(row.get("cross_family")),
               task_version=int((conv.doc.get("task") or {}).get("version") or 0),
               asked=text)
    with conv.mu:
        conv.doc["cards"].append(out)
    # Its words, with the topic it has (shown above them) and whether it joined in by itself.
    said = {"topic": floor.topic_of(conv, g.id), **({"joined_in": True} if joined else {})}
    if reply:
        conv.add("guest", reply, guest=g.id, name=g.name, **said)
    conv.add("card", f"{g.name}: {out['verdict']}. {out['summary']}", guest=g.id, card=out,
             **said)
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


# Asks guest card ``card_id``'s guest again what it was asked, for a card of a guest that could
#   not answer (its plan's usage limit, or another failure). While the plan's recorded limit
#   stands nothing is sent: the card is kept, said again as not sent. The guest must still be
#   invited. The new card replaces the old one for the planner (the old one is kept, marked
#   ``retried``).
# Returns: The view.  Errors: AgentError for a card that is not one, answered, or whose guest
#   left; Busy while someone speaks.
def retry(cid: str, card_id: str, *, root: Path | None = None, opener=None) -> dict:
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
    if not new.get("failed"):
        # It answered this time: Haskap replies to its critique.
        return reply_to_guests(cid, [row["name"]], root=root, opener=opener)
    return conv.view()


# ----------------------------------------------------------------- the floor's rounds

# What an agent's brief calls the words it answers when the person did not name it.
JOIN_LABEL = ("You were not asked by name: this is about your topic, so you may join in once. "
              "Add only what is new for your topic, in a few sentences, or say in one line that "
              "you have nothing to add:")
CARRIED_LABEL = ("The person spoke while you were answering, so you stopped. Answer their new "
                 "message instead:")
EVENT_LABEL = ("Something happened in your area. You may join in once: add only what is new for "
               "your topic, in a few sentences, or say in one line that you have nothing to add:")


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


# One agent after another takes the floor of ``cid`` and speaks (Haskap's floor control).
# Inputs: ``plan`` [(agent id, event key)] in order: the key is "" for an agent the person named
#   (it answers ``text`` as asked), else the event it joins in on (each agent once per event);
#   ``events`` {key: (label, words)} what a joining agent is given for its event; ``epoch`` the
#   person's message this round answers: once they send another, the round gives way (the agent
#   speaking stops, the rest wait to answer the new message); ``more`` the person asked for more
#   than ``cap`` agent replies. What an agent says may land in another's area: that one joins in
#   too, within the cap.
# Returns: The cards of the agents that spoke, in order (each with ``said``).
def _turns(cid: str, plan: list[tuple[str, str]], text: str, opener, *,
           root: Path | None, epoch: int, more: bool = False, cap: int = floor.REPLY_CAP,
           events: dict | None = None, asked: str = "person") -> list[dict]:
    fl = floor.of(cid)
    events = dict(events or {})
    queue = [(a, k) for a, k in plan if a]
    fl.wait([a for a, _ in queue])
    done: list[dict] = []
    try:
        while queue:
            aid, key = queue.pop(0)
            if fl.epoch != epoch or _stop_asked(cid) or (not more and len(done) >= cap):
                break
            lock = _lock(cid)
            if not lock.acquire(timeout=floor.STOP_WAIT):
                raise Busy("Someone is speaking in this conversation; wait for them to finish.")
            card, joining = None, []
            try:
                conv = _load_conv(Planner, cid, root)
                row = _row(conv.doc, aid)
                if row is None or fl.epoch != epoch:
                    continue
                cancel = fl.begin(aid)
                if key:
                    with conv.mu:
                        floor.mark_joined(conv.doc, aid, key)
                label, words = (events.get(key) or ("", text)) if key else ("", text)
                # (One the person's message stopped answers it as asked, not as joining in.)
                card = _speak(conv, row, words, opener, asked=asked,
                              joined=bool(key) and not key.endswith(":again"),
                              label=label,
                              cancelled=lambda c=cancel: c.is_set() or _stop_asked(cid))
                if card.get("stopped") and fl.epoch == epoch and _stop_asked(cid):
                    conv.add("system", f"You stopped {row['name']}", guest=aid, floor="stopped")
                if not card.get("stopped") and not card.get("failed"):
                    # What it said may be about another agent's topic: that one joins in.
                    said = " ".join([str(card.get("said") or ""), str(card.get("summary") or ""),
                                     *[str(p) for p in card.get("points") or []]])
                    k = f"msg:{card.get('id')}"
                    taken = {a for a, _ in queue} | {str(c.get("guest")) for c in done} | {aid}
                    joining = floor.area(conv, said, k, but=taken)
                    with conv.mu:
                        for a in joining:
                            floor.touch(conv.doc, a)
                    events[k] = (JOIN_LABEL, f"{row['name']} said: {said[:1500]}")
                    joining = [(a, k) for a in joining]
                conv.save()
            finally:
                fl.end(aid)
                lock.release()
            if card is None:
                continue
            if card.get("stopped"):
                if fl.epoch != epoch:
                    fl.note_stopped(aid)        # said with the person's new message
                    break
                if _stop_asked(cid):
                    break
                continue                         # removed while it spoke: the others go on
            done.append(card)
            for a, k in joining:
                queue.append((a, k))
                fl.wait([a])
    finally:
        with fl.mu:
            if fl.epoch == epoch:
                for a, _ in queue:
                    if a in fl.queue:
                        fl.queue.remove(a)
    return done


# The person @mentions one or more agents in ``cid``: each joins (one not here yet is invited by
#   the mention) and stays; the ones named speak in the order named, then agents joining in on the
#   message (those the person's last message stopped or left waiting, and those whose topic it is
#   about), at most floor.REPLY_CAP in all unless the person asks for more; then Haskap replies to
#   their points (reply_to_guests). Their cards reach Haskap.
# Inputs: (from post) ``epoch`` the person's message, ``carried`` the agents its sending stopped or
#   left waiting, ``recorded`` the message is already in the chat, ``spoken`` it was said aloud.
# Returns: The view.
# Errors: AgentError when no task is proposed yet; Busy while someone speaks.
def mention(cid: str, text: str, *, root: Path | None = None, opener=None,
            epoch: int | None = None, carried=(), recorded: bool = False,
            spoken: bool = False) -> dict:
    conv = _load_conv(Planner, cid, root)
    text = str(text or "").strip()
    # The Researcher answers questions before there is a plan too; the critics read the plan.
    only_research = all(getattr(find(n), "kind", "") == "researcher"
                        for n in _uninvited(conv.doc, text)) and all(
        GUESTS[x["id"]].kind == "researcher" for x in mentioned(conv.doc, text))
    if not conv.doc.get("task") and not only_research:
        raise AgentError("guests read the task and its plan; there is none yet")
    for name in _uninvited(conv.doc, text):
        invite(cid, name, root=root)
    conv = _load_conv(Planner, cid, root)
    rows = mentioned(conv.doc, text)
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
        msg = (conv.doc["messages"][-1] if recorded and conv.doc["messages"] else
               conv.add("person", text, to=named, **({"spoken": True} if spoken else {})))
        key = f"msg:{msg.get('at')}"
        back = [a for a in carried if a not in named and _row(conv.doc, a)]
        near = floor.area(conv, text, key, but=[*named, *back])
        with conv.mu:
            for a in [*named, *back, *near]:
                floor.touch(conv.doc, a)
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
    # The person asked the Researcher: its Sources card is the answer, and Haskap need not
    # reply to it.
    critics = [c["name"] for c in spoke if not c.get("failed")
               and getattr(GUESTS.get(str(c.get("guest"))), "kind", "") != "researcher"]
    return reply_to_guests(cid, critics, root=root, opener=opener)


# Haskap replies to the guests ``names`` who just gave their verdicts, before it revises the
#   plan: a turn of its own on their cards (which reach it with the turn). For agents that
#   joined in by themselves (``joined``), with concerns, it proposes a change for the person to
#   apply, or says why not. For the Researcher (which answered a question Haskap asked it,
#   ask_researcher), Haskap tells the person the answer from its card, and on a call shows the
#   card on the stage. Agents only suggest: a change to the run is Haskap's card, which the
#   person applies.
# Returns: The view.
def reply_to_guests(cid: str, names: list[str], *, root: Path | None = None,
                    opener=None, joined: bool = False) -> dict:
    conv = _load_conv(Planner, cid, root)
    if not names:
        return conv.view()
    fl = floor.of(cid)
    fl.begin(floor.HASKAP)
    try:
        return _reply(conv, names, opener, joined)
    finally:
        fl.end(floor.HASKAP)


def _reply(conv, names: list[str], opener, joined: bool) -> dict:
    research = [n for n in names if getattr(find(n), "kind", "") == "researcher"]
    if research:
        from harness.haskap_agents import researcher

        card = researcher.answer_of(conv.doc) or {}
        with conv.mu:
            card["given_to_agent"] = True          # given here, not again with the next turn
        said = ("is researching it in depth (its report comes into the chat when its run ends)."
                if card.get("status") == "researching" else
                f"answered: {str(card.get('answer') or card.get('why') or '')[:1500]}")
        return conv.run("[System] The Researcher " + said + " Its Sources card (id "
                        f"{card.get('id', '')}) is in the chat with its citations. Tell the "
                        "person the answer in a sentence or two, saying it comes from the "
                        "Researcher's sources; add nothing they do not support. On a voice "
                        "call, show it with share_on_stage what=sources.", opener)
    who = ", ".join(names)
    its = "its" if len(names) == 1 else "their"
    if joined:
        return conv.run(f"[System] {who} joined in above with concerns (something landed in "
                        f"{its} area). If the run should change, propose the change with "
                        "propose_task for the person to apply; otherwise say in a sentence why "
                        "not.", opener)
    return conv.run(f"[System] {who} gave {its} verdict above. Reply to the critique in the "
                    "conversation first, in a few sentences; then, if the plan should change, "
                    "revise it with propose_task: the person applies it.", opener)


# The guests Haskap invited in its last turn (its invite_guest): each joins, speaks once on the
#   task and plan, and stays; then Haskap replies to their critique. Called after each of
#   Haskap's turns that a person's message started (post, answer_survey, reject_survey).
# Returns: The view.
def follow_invites(cid: str, view: dict | None = None, *, root: Path | None = None,
                   opener=None) -> dict:
    conv = _load_conv(Planner, cid, root)
    with conv.mu:
        invites = list(conv.doc.get("invites") or [])
        conv.doc["invites"] = []
    if not invites:
        return view if view is not None else conv.view()
    conv.save()
    fl = floor.of(cid)
    epoch = fl.epoch
    names = []
    for i in invites:
        g = GUESTS.get(i["guest"])
        if g is None or fl.epoch != epoch:
            continue
        with contextlib.suppress(AgentError):
            invite(cid, g.id, root=root)
        conv = _load_conv(Planner, cid, root)
        row = _row(conv.doc, g.id)
        if row is None:
            continue
        lock = _lock(conv.id)
        if not lock.acquire(blocking=False):
            break
        try:
            cancel = fl.begin(g.id)
            card = _speak(conv, row, i.get("why") or "Check the plan.", opener,
                          asked="haskap" if g.kind == "researcher" else "person",
                          cancelled=lambda c=cancel: c.is_set() or _stop_asked(cid))
            conv.save()
        finally:
            fl.end(g.id)
            lock.release()
        if card.get("stopped"):
            if fl.epoch != epoch:
                fl.note_stopped(g.id)
            break
        if not card.get("failed") or g.kind == "researcher":
            names.append(g.name)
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
#   in all, unless the person asked for more; Haskap then answers the ones with concerns.
# Returns: The view.
def _join_in(cid: str, text: str, said_at, before: tuple, carried, epoch: int, *,
             root: Path | None, opener) -> dict:
    conv = _load_conv(Planner, cid, root)
    doc = conv.doc
    pkey = f"msg:{said_at}"
    events = {pkey: (JOIN_LABEL, text), pkey + ":again": (CARRIED_LABEL, text)}
    plan: list[tuple[str, str]] = []
    taken: set[str] = set()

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
        add(floor.area(conv, reply["text"], hkey, but=taken), hkey)
    old_text, old_version = before
    version = int((doc.get("task") or {}).get("version") or 0)
    if version > old_version:
        # A change Haskap made to the plan lands in the area of each agent whose topic it is
        # about (a change in its claimed topic).
        new = _plan_text(doc.get("plan"))
        changed = " ".join(t for n, t in new.items() if old_text.get(n) != t)
        if changed:
            vkey = f"plan:v{version}"
            events[vkey] = (EVENT_LABEL, "Haskap changed the plan: " + changed[:1500])
            add(floor.area(conv, changed, vkey, but=taken), vkey)
    if not plan:
        return conv.view()
    _edit(cid, root, lambda c: [floor.touch(c.doc, a) for a, _ in plan])
    more = floor.asks_for_more(text)
    keep = floor.order([], [a for a, _ in plan], more=more)
    spoke = _turns(cid, [(a, k) for a, k in plan if a in keep], text, opener, root=root,
                   epoch=epoch, more=more, events=events)
    worried = [c["name"] for c in spoke if c.get("verdict") in ("concerns", "disagree")]
    if worried and not _held_back(cid, epoch):
        return reply_to_guests(cid, worried, root=root, opener=opener, joined=True)
    return _load_conv(Planner, cid, root).view()


# One message the person posts in the chat box: "/invite <guest>", "/dismiss <guest>", letting
#   agents go ("@critic you can go", "everyone can go"), a message @mentioning agents, or anything
#   else for the planner (then agents join in on what landed in their area). The person goes
#   first: an agent reply still being written stops ("Reviewer stopped to let you speak"), and
#   the agents answer this message instead.
# Returns: The view.  Errors: as the action taken.
def post(cid: str, text: str, *, spoken: bool = False, root: Path | None = None,
         opener=None, available: list[str] | None = None, files: dict | None = None) -> dict:
    text = str(text or "").strip()
    m = _CMD.match(text)
    if files and files.get("files") and (m or mentioned(_load_conv(Planner, cid, root).doc, text)):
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
    try:
        return _person_round(cid, text, epoch, spoken=spoken, root=root, opener=opener,
                             files=files)
    finally:
        fl.round_end()


def _person_round(cid: str, text: str, epoch: int, *, spoken: bool, root: Path | None,
                  opener, files: dict | None) -> dict:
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
        rest = floor.without_leaves(text)
        recorded = _edit(cid, root, lambda c: c.add(
            "person", text, **({"spoken": True} if spoken else {})))
        for a in gone:
            with contextlib.suppress(AgentError):
                dismiss_now(cid, a, why="everyone" if everyone else "told", root=root)
        carried = [a for a in carried if a not in gone]
        if len(re.findall(r"\w+", rest)) < 2:
            return _load_conv(Planner, cid, root).view()
    conv = _load_conv(Planner, cid, root)
    if mentioned(conv.doc, rest) or _uninvited(conv.doc, rest):
        return mention(cid, rest, root=root, opener=opener, epoch=epoch, carried=carried,
                       recorded=recorded, spoken=spoken)
    before = (_plan_text(conv.doc.get("plan")),
              int((conv.doc.get("task") or {}).get("version") or 0))
    fl.begin(floor.HASKAP)
    try:
        v = (conv.run(rest, opener) if recorded else
             _planner_say(cid, rest, spoken=spoken, root=root, opener=opener, files=files))
    finally:
        fl.end(floor.HASKAP)
    said_at = next((m.get("at") for m in reversed(v.get("messages") or [])
                    if m.get("who") == "person"), None)
    v = follow_invites(cid, v, root=root, opener=opener)
    if fl.epoch != epoch or not (v.get("guests") or carried):
        return v
    return _join_in(cid, rest, said_at, before, carried, epoch, root=root, opener=opener)


# A step of a run of ``cid``'s plan finished, or another event landed (``key`` names it once,
#   ``text`` says it): each agent whose topic it is about joins in, at most once per event and
#   floor.REPLY_CAP in all, after any round on the floor now; Haskap then answers the ones with
#   concerns (a change to the run is its card, which the person applies).
# Returns: The view, or None when it landed in no agent's area.
def on_event(cid: str, key: str, text: str, *, root: Path | None = None,
             opener=None) -> dict | None:
    conv = _load_conv(Planner, cid, root)
    ids = floor.area(conv, text, key)
    if not ids:
        return None
    _edit(cid, root, lambda c: [floor.touch(c.doc, a) for a in ids])
    fl = floor.of(cid)
    if not fl.wait_calm(TURN_SECONDS):
        return None
    epoch = fl.epoch
    fl.round_start()
    try:
        spoke = _turns(cid, [(a, key) for a in floor.order([], ids)], text, opener, root=root,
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
    from harness.record.jsonl import read_jsonl

    try:
        recs = [r for r in read_jsonl(Path(folder) / "audit.jsonl") if isinstance(r, dict)]
    except (OSError, ValueError):
        return []
    return [{"node": str(r.get("state") or r.get("node") or ""),
             "entry": str(r.get("entry_id") or ""), "status": str(r.get("status") or "")}
            for r in recs if r.get("event") == "adapter_finished"]


# Notes the steps of run ``folder`` (of ``cid``'s plan) that finished since it was last looked at,
#   and lets the agents whose topic each is about join in on it (on_event, in the background
#   unless ``wait``). Never fails its caller (the run's page).
# Returns: The event keys new this time.
def watch_run(cid: str, folder, *, root: Path | None = None, opener=None,
              wait: bool = False) -> list[str]:
    try:
        conv = _load_conv(Planner, cid, root)
    except AgentError:
        return []
    if not conv.doc.get("guests"):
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


# ----------------------------------------------------------------- who's here, idle agents

# Returns: The chips strip of conversation view ``v``: {"haskap": {"name", "model"}, "agents":
#   [{"id", "name", "model" (its model's name, "Opus 5.5"), "connection", "topic", "kind"}] in
#   the order they joined, "on_what" ("Who's on what: Critic → failure modes", "" when no one has
#   a topic), "idle" (the agents to ask about in the corner notification: floor.idle)}.
def here(v: dict, *, root: Path | None = None) -> dict:
    from types import SimpleNamespace

    from harness.haskap_agents import conversation

    conv = SimpleNamespace(doc=v, id=str(v.get("id") or ""), root=conversation.store(root))
    topics = {c["id"]: c["topic"] for c in floor.claims(conv)}
    agents = []
    for g in v.get("guests") or []:
        gid = str(g.get("id") or "")
        conn = str(g.get("connection") or "")
        agents.append({"id": gid, "name": str(g.get("name") or gid),
                       "model": spread.name_of(conn) if conn else "", "connection": conn,
                       "topic": topics.get(gid, ""),
                       "kind": getattr(GUESTS.get(gid), "kind", "critic")})
    conn = str(v.get("connection") or "")
    return {"haskap": {"name": "Haskap", "model": spread.name_of(conn) if conn else ""},
            "agents": agents, "on_what": floor.on_what(conv), "idle": floor.idle(v)}


# The person's answer to the corner notification about idle agent ``gid`` of ``cid``: "shown" (it
#   was shown: not again until the agent is active again), "keep", or "remove" (it leaves, said as
#   a quiet line "Critic left · you removed it"). Nothing else goes into the chat, and nothing
#   into Haskap's context.
# Returns: The view.  Errors: AgentError for another answer or an agent not here.
def idle_answer(cid: str, gid: str, op: str, *, root: Path | None = None) -> dict:
    g = find(gid)
    if g is None:
        raise AgentError(f"{gid!r} is not a guest here")
    if op == "remove":
        return dismiss_now(cid, g.id, why="removed", root=root)
    if op not in ("shown", "keep"):
        raise AgentError("answer shown, keep or remove")
    found = []
    _edit(cid, root, lambda c: found.append(floor.idle_shown(c.doc, g.id)), wait=2.0)
    conv = _load_conv(Planner, cid, root)
    if not found and _row(conv.doc, g.id) is None:
        raise AgentError(f"{g.name} is not here")
    return conv.view()
