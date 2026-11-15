# harness/haskap_agents/groupchat.py
# Purpose: The group chat around a Task Planner conversation. The person invites guests
#   (/invite Critic), @mentions them for an opinion, and dismisses them (/dismiss Critic);
#   the planner may suggest one (its suggest_guest tool), but only the person invites. A
#   guest is a host agent given a skill from the catalog (the Critic: the Premortem pack's
#   premortem skill; the Red team and the Assumption auditor: the Plan Critique pack's
#   red-team-review and assumption-audit), run on a connection of another model family than the planner's where
#   one is connected (Haskap's cross-family rule). Each mention is a cold start: a new
#   session that sees only the task, its plan and the alternatives, the facts Haskap
#   verified about the project (never the person's decisions or notes unless Settings,
#   Memory says so), and the person's message, never the conversation. A guest advises only: its tools read the catalog and
#   give one verdict card (agree, concerns or disagree, a summary, points); it cannot edit
#   the task or start runs. Only the card reaches the planner, on its next turn. One
#   speaker at a time: a guest's turn holds the conversation's lock as the planner's does.
# Used by: the UI (planned), tests/haskap_agents, scripts/live_haskap_agents.py.
#
# A guest that could not answer keeps what it was asked on its card. At a plan's usage limit
# the card says so as the planner's own stop does (when the limit resets, in the person's time;
# Try again for a limit with no reset time), and Retry (``retry``) asks the guest again once the
# limit has reset; while a recorded limit stands, nothing is sent, before or on a retry.
#
# Who may be invited (GUESTS) is fixed here. A guest whose skill no catalog entry offers yet
# is a placeholder, marked so everywhere it is shown, with Haskap's own short skill file.

from __future__ import annotations

import contextlib
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from harness.haskap_agents import catalog_view, hosting, tools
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
# pack's skill (``entry``, ``skill``), or a placeholder file of Haskap's.
@dataclass(frozen=True)
class Guest:
    id: str
    name: str
    does: str
    entry: str = ""
    skill: str = ""
    placeholder: str = ""

    @property
    def is_placeholder(self) -> bool:
        return bool(self.placeholder)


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
    Guest("explainer", "Explainer", "Explains the task and each step of its plan in plain "
          "words (a placeholder until the catalog offers an explainer).",
          placeholder="placeholder_explainer.md"),
)}

_VERDICTS = ("agree", "concerns", "disagree")
_CMD = re.compile(r"^/(invite|dismiss)\s+@?(\S.*)$", re.IGNORECASE)


# Returns: The guest named ``name`` (its id or name, any case, an "@" allowed), or None.
def find(name: str) -> Guest | None:
    n = str(name or "").strip().lstrip("@").lower()
    return next((g for g in GUESTS.values() if n in (g.id, g.name.lower())), None)


# Returns: Where guest ``g``'s skill comes from: the catalog entry's credit and the skill's
#   name, or a placeholder note.
def source_of(g: Guest) -> dict:
    if g.is_placeholder:
        return {"placeholder": True, "skill": g.placeholder,
                "note": "Written by Haskap as a placeholder; no catalog entry offers this yet."}
    from harness.entries import registry

    e = registry.get(g.entry)
    if e is None:
        return {"placeholder": False, "skill": g.skill, "missing": True,
                "note": f"The catalog entry {g.entry} is not listed."}
    return {"placeholder": False, "skill": g.skill, **catalog_view.credit(e)}


_CHECKED: set[str] = set()


# Returns: Guest ``g``'s skill text: the catalog skill's SKILL.md, unmodified at its pinned
#   commit (the entry's source checked once per process), or the placeholder file.
# Errors: AgentError when the entry is not listed, its source is not the pinned commit, or
#   the pack does not offer the skill.
def skill_text(g: Guest) -> str:
    if g.is_placeholder:
        return skill(g.placeholder)
    from harness.entries import registry

    e = registry.get(g.entry)
    if e is None or e.manifest.pack is None or e.source_dir is None:
        raise AgentError(f"the {g.name}'s catalog entry {g.entry} is not a listed skill pack")
    if g.entry not in _CHECKED:
        why = e.source_refusal()
        if why:
            raise AgentError(f"the {g.name}'s skill cannot be used: {why}")
        _CHECKED.add(g.entry)
    s = next((s for s in e.manifest.pack.skills if s.name == g.skill), None)
    if s is None:
        raise AgentError(f"{e.manifest.name} does not offer the skill {g.skill}")
    return (e.source_dir / s.path / "SKILL.md").read_text(encoding="utf-8")


# Returns: The instructions a guest's session is given: Haskap's short guest frame, then
#   its skill with its credit.
def instructions(g: Guest) -> str:
    src = source_of(g)
    head = (f"--- Placeholder skill written by Haskap ({g.placeholder}) ---"
            if g.is_placeholder else
            f"--- Skill from the catalog: {g.skill}, from {src.get('name')} "
            f"({src.get('repo')}, {src.get('licence')}, pinned {src.get('version')}) ---")
    return skill("guest.md").replace("{name}", g.name) + "\n" + head + "\n\n" + skill_text(g)


# ----------------------------------------------------------------- the roster

# Returns: Every guest that can be invited into ``cid``: id, name, what it does, where its
#   skill comes from (placeholder or the catalog's credit), whether invited (with its
#   connection) and whether the planner suggested it.
def roster(cid: str, *, root: Path | None = None) -> list[dict]:
    doc = _load_conv(Planner, cid, root).doc
    invited = {x["id"]: x for x in doc.get("guests") or []}
    suggested = {x["guest"] for x in doc.get("suggestions") or []}
    return [{"id": g.id, "name": g.name, "does": g.does, "placeholder": g.is_placeholder,
             "source": source_of(g), "invited": g.id in invited,
             "guest": invited.get(g.id), "suggested": g.id in suggested}
            for g in GUESTS.values()]


# Invites guest ``name`` into Task Planner conversation ``cid``.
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
        pick = hosting.choose_guest(conv.doc["connection"], available, connection)
        guests.append({"id": g.id, "name": g.name, "placeholder": g.is_placeholder,
                       "invited_at": _now(), **pick})
    where = pick["connection"] + (", another model family than the planner's"
                                  if pick["cross_family"] else ", the planner's own family")
    conv.add("haskap", f"The {g.name} joined ({where})."
             + (f" {pick['note']}" if pick["note"] else "")
             + (" Its skill is a placeholder, not from the catalog." if g.is_placeholder
                else ""))
    conv.save()
    return conv.view()


# Dismisses guest ``name`` from ``cid``; its earlier cards stay.
# Returns: The view.  Errors: AgentError when it is not here.
def dismiss(cid: str, name: str, *, root: Path | None = None) -> dict:
    conv = _load_conv(Planner, cid, root)
    g = find(name)
    with conv.mu:
        guests = conv.doc.get("guests") or []
        if g is None or not any(x["id"] == g.id for x in guests):
            raise AgentError(f"{name!r} is not a guest here")
        conv.doc["guests"] = [x for x in guests if x["id"] != g.id]
    conv.add("haskap", f"The {g.name} left.")
    conv.save()
    return conv.view()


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

# Returns: What a guest is shown (cold start): the task, its plan and the alternatives,
#   the facts Haskap verified about the conversation's project when it uses project memory
#   (harness.memory.for_guests: facts only, never the person's decisions or notes, unless
#   Settings, Memory gives guests those too), and the person's message. Which facts a step
#   was given is the planner's, so the plan is shown without them.
def brief(doc: dict, text: str) -> str:
    plan = [{k: v for k, v in s.items() if k != "memory"} if isinstance(s, dict) else s
            for s in doc.get("plan") or []]
    seen = {"task": doc.get("task"), "plan": plan,
            "alternatives": doc.get("alternatives") or []}
    facts = ""
    project = (doc.get("project") or {}).get("path") if isinstance(doc.get("project"), dict) \
        else ""
    if project and doc.get("memory") is not False:
        from harness import memory

        facts = memory.for_guests(project, json.dumps(doc.get("task") or {}) + "\n" + text)
    return ("The task, its plan and the alternatives:\n" + json.dumps(seen, indent=1)
            + (f"\n\n{facts}" if facts else "")
            + "\n\nThe person asks you:\n" + text)


# Runs guest ``row`` (an invited guest) once on ``text`` in a new session, and records its
#   reply (for the person) and its card (for the person and the planner).
# Returns: The card.
def _speak(conv, row: dict, text: str, opener) -> dict:
    g = GUESTS[row["id"]]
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
        return "Recorded; it is shown to the person and given to the Task Planner.", False

    from harness.entries import support

    held = hosting.limit_now(row["connection"])
    if held is not None:
        # The guest's plan is at a usage limit Haskap recorded: nothing is sent.
        st = held["limit"]
        r = {"status": "failed", "sent": False, "failure": {
            "kind": "rate_limit_unknown" if st.get("unknown_reset") else "allowance_exhausted",
            "reset_at": st.get("reset_at"), "detail": "the plan's usage limit stands"}}
    else:
        kind = support.connection_of(hosting.split(row["connection"])[0])
        server = tools.Server(tools.guest_tools(give, kind))
        session = None
        try:
            session = hosting.open_session(row["connection"], instructions(g), server.path,
                                           opener, place=conv.place(),
                                           limit=conv.spend_allowance(), agent=f"guest-{g.id}")
            r = session.turn(text=brief(conv.doc, text), images=[], output_schema=None,
                             timeout=TURN_SECONDS)
        except Exception as exc:  # noqa: BLE001 - a guest's failure is said, never hidden
            r = {"status": "failed", "failure": {"detail": f"{type(exc).__name__}: {exc}"}}
        finally:
            server.close()
            if session is not None:
                with contextlib.suppress(Exception):   # closing never fails the chat
                    session.close()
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
               cross_family=bool(row.get("cross_family")), placeholder=g.is_placeholder,
               task_version=int((conv.doc.get("task") or {}).get("version") or 0),
               asked=text)
    with conv.mu:
        conv.doc["cards"].append(out)
    if reply:
        conv.add("guest", reply, guest=g.id, name=g.name)
    conv.add("card", f"{g.name}: {out['verdict']}. {out['summary']}", guest=g.id, card=out)
    return out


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
    if row is None:
        raise AgentError(f"the {card.get('name')} has left; invite it again to ask it")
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
            conv.save()
            return conv.view()
        new = _speak(conv, row, str(card.get("asked") or ""), opener)
        with conv.mu:
            card["retried"] = new.get("id")
            card["given_to_agent"] = True        # only the new card reaches the planner
        conv.save()
    finally:
        lock.release()
    return conv.view()


# The person @mentions one or more invited guests in ``cid``: each speaks in turn (cold
#   start), and their cards are recorded for the planner's next turn.
# Returns: The view.
# Errors: AgentError when no task is proposed yet, or a mentioned guest is not invited;
#   Busy while someone speaks.
def mention(cid: str, text: str, *, root: Path | None = None, opener=None) -> dict:
    conv = _load_conv(Planner, cid, root)
    text = str(text or "").strip()
    missing = _uninvited(conv.doc, text)
    if missing:
        raise AgentError(f"invite the {missing[0]} first (/invite {missing[0]})")
    rows = mentioned(conv.doc, text)
    if not rows:
        raise AgentError("mention an invited guest, such as @Critic")
    if not conv.doc.get("task"):
        raise AgentError("guests read the task and its plan; there is none yet")
    lock = _lock(conv.id)
    if not lock.acquire(blocking=False):
        raise Busy("Someone is speaking in this conversation; wait for them to finish.")
    try:
        conv.add("person", text, to=[r["id"] for r in rows])
        for row in rows:
            _speak(conv, row, text, opener)
            conv.save()
    finally:
        lock.release()
    return conv.view()


# One message the person posts in the chat box: "/invite <guest>", "/dismiss <guest>", a
#   message @mentioning guests, or anything else for the planner.
# Returns: The view.  Errors: as the action taken.
def post(cid: str, text: str, *, spoken: bool = False, root: Path | None = None,
         opener=None, available: list[str] | None = None, files: dict | None = None) -> dict:
    text = str(text or "").strip()
    m = _CMD.match(text)
    if files and files.get("files") and (m or mentioned(_load_conv(Planner, cid, root).doc, text)):
        raise AgentError("files go to the Task Planner: send them without a command or an "
                         "@mention")
    if m:
        verb, name = m.group(1).lower(), m.group(2).strip()
        if verb == "invite":
            return invite(cid, name, available=available, root=root)
        return dismiss(cid, name, root=root)
    conv = _load_conv(Planner, cid, root)
    if mentioned(conv.doc, text) or _uninvited(conv.doc, text):
        return mention(cid, text, root=root, opener=opener)
    return _planner_say(cid, text, spoken=spoken, root=root, opener=opener, files=files)
