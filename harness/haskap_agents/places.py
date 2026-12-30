# harness/haskap_agents/places.py
# Purpose: Open to join: agents that are not in a chat may join it when the talk reaches their
#   area, also late. Each chat has a number of places for agents other than Haskap and an
#   open/closed switch (the In this chat panel). While it is open and a place is free, one agent
#   whose area an event lands in (the person's message, Haskap's reply, a change to the plan, a
#   finished step) may join: a built-in guest, or a saved agent of the person's that is available
#   to @mention. The approval mode decides how, as it does for the agents here
#   (harness.haskap_agents.acting): Ask shows a card, "Critic would like to join", with Let it in
#   and Not now; in Checks pass and Full auto it joins, said as the usual quiet line. Haskap's own
#   invitations (invite_guest) need a free place too. What the person does always works: an
#   @mention, /invite, Let it in and a voice call's invitations bring an agent into a full or
#   closed chat (the count is then 5 of 4).
# Used by: harness.haskap_agents.groupchat, harness.haskap_agents.planner (create, invite_guest,
#   specs), harness.ui.agents_routes; tests/haskap_agents/test_places.py.
# Who may join is chosen with no model turn: the area matching the floor uses (floor.py: the
#   search model on this computer, else keywords), with a higher bar (MESSAGE_THRESHOLD,
#   WORK_THRESHOLD, KEYWORDS), and only the best match, one new agent per message or event. The
#   agents' profile vectors are made once, off the request path (warm), so a person with many
#   saved agents waits for none of it.
# Kept in the conversation's record: "places" (set when it starts, from Settings), "open_to_join"
#   (absent: open), "places_by_person" (the person set either here: Haskap then leaves both),
#   "join_passed" ({agent id: {"n": how often they said Not now, "plan": the plan's version then}}).
#   In Settings (agent_profiles.chat_places): "start", the places new chats start with, and
#   "most", the most Haskap sets a chat to in Full auto.

from __future__ import annotations

import contextlib
import functools
import threading

from harness.haskap_agents import floor, tools

START, MOST = 4, 8
# The fewest and the most places a chat can have.
FEWEST, CEILING = 1, 50
# How close (cosine, floor.py's measure) an area must be to join: what the person said, and what
#   Haskap or a step of the run said, which is longer and touches more areas. floor.AREA_THRESHOLD
#   (0.32) only decides which agents already here may speak; coming in uninvited must clearly fit.
#   Measured with the pinned model on 85 messages (nine languages) against the built-in guests and
#   60 saved agents: what a person says that is in no agent's area stays under 0.45 but for one in
#   thirty, and clear matches are at 0.45 to 0.63; Haskap's own replies and the plan's steps reach
#   0.50 where no agent is needed, and a step in an agent's area 0.58 or more.
MESSAGE_THRESHOLD, WORK_THRESHOLD = 0.45, 0.52
# With no search model here: how many different words of its name and area must be in the text.
KEYWORDS, WORK_KEYWORDS = 2, 3
# More profiles than this to embed, and they are left to the background.
INLINE = 8
# Not now said this often in a chat, and the agent is not offered there again.
PASSES = 2


# ----------------------------------------------------------------- the settings

# Returns: ``n`` as a number of places, ``otherwise`` when it is not one.
def _whole(n, otherwise: int) -> int:
    ok = isinstance(n, int) and not isinstance(n, bool) and FEWEST <= n <= CEILING
    return n if ok else otherwise


# Returns: Settings' two numbers: {"start", "most", "fewest", "ceiling"}.
def settings() -> dict:
    from harness.runtime import agent_profiles as ap

    try:
        got = ap.chat_places()
    except Exception:  # noqa: BLE001 - an unreadable settings file: the defaults
        got = {}
    return {"start": _whole(got.get("start"), START), "most": _whole(got.get("most"), MOST),
            "fewest": FEWEST, "ceiling": CEILING}


# Saves the numbers given (None: left as it is). Chats already started keep their places.
# Returns: settings().  Errors: ValueError for one that is no number of places; OSError.
def save_settings(start=None, most=None) -> dict:
    from harness.runtime import agent_profiles as ap

    new = {k: v for k, v in (("start", start), ("most", most)) if v is not None}
    if not new or any(_whole(v, -1) != v for v in new.values()):
        raise ValueError(f"a chat has {FEWEST} to {CEILING} places")
    ap.set_chat_places(new)
    return settings()


# ----------------------------------------------------------------- one chat's

# Returns: How many places the chat of record ``doc`` has for agents other than Haskap.
def of(doc: dict) -> int:
    return _whole(doc.get("places"), START)


# Returns: Whether agents may join the chat of record ``doc`` by themselves.
def is_open(doc: dict) -> bool:
    return doc.get("open_to_join") is not False


# Returns: Whether another agent may join the chat of record ``doc`` by itself now: it is open, a
#   place is free, and it is this Haskap's to decide (a teammate's chat is decided on their side).
#   ``held``: cards of agents that would like to join and still wait for the person count as taken.
def free(doc: dict, *, held: bool = False) -> bool:
    here = {str(g.get("id")) for g in doc.get("guests") or []}
    if held:
        here |= {str(s.get("guest")) for s in doc.get("suggestions") or []
                 if s.get("event") and not s.get("taken") and not s.get("passed")}
    return is_open(doc) and len(here) < of(doc) \
        and not theirs(doc)


# Returns: Whether record ``doc`` is a copy of a chat on a teammate's Haskap: they decide there.
def theirs(doc: dict) -> bool:
    return (doc.get("crew") or {}).get("role") == "member"


# Returns: Why Haskap cannot bring an agent into the chat of record ``doc`` ("" when it can), as it
#   is told.
def refusal(doc: dict) -> str:
    if free(doc):
        return ""
    if not is_open(doc):
        return "This chat is closed to other agents."
    return f"Every place in this chat is taken ({len(doc.get('guests') or [])} of {of(doc)})."


# Returns: What the In this chat panel shows of it: {"open", "places", "fewest", "ceiling"}; None
#   where no agent joins by itself: in a teammate's chat, and while an agent, a workflow or an entry is made.
def view(doc: dict) -> dict | None:
    if theirs(doc) or doc.get("intent"):
        return None
    return {"open": is_open(doc), "places": of(doc), "fewest": FEWEST, "ceiling": CEILING}


# The person opens or closes chat ``conv`` or changes its places; Haskap then leaves both as they
#   are. Errors: ValueError for a number that is none.
def set_by_person(conv, *, is_open: bool | None = None, places: int | None = None) -> None:
    if places is not None and _whole(places, -1) != places:
        raise ValueError(f"a chat has {FEWEST} to {CEILING} places")
    with conv.mu:
        if is_open is not None:
            conv.doc["open_to_join"] = bool(is_open)
        if places is not None:
            conv.doc["places"] = places
        conv.doc["places_by_person"] = True
    conv.save()


SCHEMA = tools._obj({"open": {"type": "boolean"}, "places": {"type": "integer"}}, [])


# Returns: Haskap's tool that opens or closes the chat and changes its places, in Full auto only
#   and never once the person has set either here.
def specs(conv) -> list[tools.Spec]:
    def set_places(a: dict) -> tuple[str, bool]:
        from harness.haskap_agents import acting

        want, n = a.get("open"), a.get("places")
        if acting.mode() != "full_auto":
            return "Only in Full auto; now the person decides in In this chat.", True
        most = settings()["most"]
        with conv.mu:
            if conv.doc.get("places_by_person"):
                return "The person set this chat's places themselves: leave them.", True
            if n is not None and (_whole(n, 0) != n or n > most):
                return f"Give {FEWEST} to {most} places (the most the person allows).", True
            lines = []
            if n is not None and n != of(conv.doc):
                conv.doc["places"] = n
                lines.append((f"Haskap set this chat’s places for agents to {n}",
                              {"said": "places", "places": n}))
            if isinstance(want, bool) and want != is_open(conv.doc):
                conv.doc["open_to_join"] = want
                lines.append((f"Haskap {'opened' if want else 'closed'} this chat to other agents",
                              {"said": "opened" if want else "closed"}))
        for text, about in lines:
            conv.add("system", text, join_change=about)
        return (f"Now {'open' if is_open(conv.doc) else 'closed'}, {of(conv.doc)} places." if lines
                else "It is so already."), False

    return [tools.Spec("set_places", (
        "Full auto only: open or close this chat to agents, or set its places."), SCHEMA, set_places)]


# ----------------------------------------------------------------- who may join

# Returns: Every agent that may join a chat by itself: [{"id", "name", "topic"}] (floor.areas'
#   shape), the built-in guests not in Trash, then the person's saved agents that may be @mentioned,
#   in the order they were made; one with no area (no description) is left out.
def pool() -> list[dict]:
    from harness.catalog import agent_trash, custom
    from harness.haskap_agents import groupchat

    out = [{"id": g.id, "name": g.name, "topic": groupchat.area_of(g)}
           for g in agent_trash.guests()]
    with contextlib.suppress(Exception):    # an unreadable store: the built-in guests only
        out += _saved_pool(str(custom.store_dir()), custom.stamp())
    return [c for c in out if c["topic"]]


# The saved agents' part of pool(), read again only when one of them changed.
@functools.lru_cache(maxsize=4)
def _saved_pool(_store: str, _stamp) -> tuple[dict, ...]:
    from harness.catalog import custom
    from harness.haskap_agents import groupchat

    return tuple({"id": a.id, "name": a.name,
                  "topic": groupchat.area_of(groupchat._agent_guest(a))}
                 for a in custom.mentionable())


_WARMING = threading.Lock()


# Makes the profile vectors ``cands`` (None: every agent that may join) still lack, in the
#   background, one at a time: a chat's turn takes seconds, and they are ready when it ends.
def warm(cands: list[dict] | None = None) -> None:
    if not _WARMING.acquire(blocking=False):
        return

    def run() -> None:
        try:
            floor.warm(pool() if cands is None else cands)
        except Exception:  # noqa: BLE001, S110 - the match then goes by keywords
            pass
        finally:
            _WARMING.release()

    threading.Thread(target=run, daemon=True, name="join-profiles").start()


# Returns: How many different words of agent ``c``'s name and area are in ``text``.
def _keywords(c: dict, stems: set[str]) -> int:
    return len(floor._stems(f"{c['name']} {c['topic']}") & stems)


# Returns: Whether agent ``aid`` may be offered to the chat of record ``doc`` for the matter it is on:
#   not when it was here and left (let go: only the person brings it back), when it waits on a card,
#   or when the person said Not now to it on this plan, or PASSES times.
def _may(conv, aid: str) -> bool:
    doc = conv.doc
    if any(s.get("guest") == aid and not s.get("taken") and not s.get("passed")
           for s in doc.get("suggestions") or []):
        return False
    said = (doc.get("join_passed") or {}).get(aid)
    if said and (int(said.get("n") or 0) >= PASSES or said.get("plan") == _plan(doc)):
        return False
    return not floor.was_here(conv, aid)


def _plan(doc: dict) -> int:
    return int((doc.get("task") or {}).get("version") or 0)


# Returns: The agent outside chat ``conv`` that clearly fits one of ``texts`` best, and which:
#   ({"id", "name", "topic"}, the text's index), or None.
# Inputs: ``texts`` [(what was said, whether the person said it)]; ``embed`` as floor.area's (the
#   search model on this computer; None: keywords).
def best(conv, texts: list[tuple[str, bool]], *, embed="model") -> tuple[dict, int] | None:
    here = {str(g.get("id")) for g in conv.doc.get("guests") or []}
    cands = [c for c in pool() if c["id"] not in here and _may(conv, c["id"])]
    texts = [(i, str(t or ""), mine) for i, (t, mine) in enumerate(texts) if str(t or "").strip()]
    if not cands or not texts:
        return None
    lacking = floor.unembedded(cands, embed)
    late: set[str] = set()
    if lacking is not None and len(lacking) > INLINE:
        # Too many to wait for: made in the background, matched by keywords until then.
        warm(cands)
        late = set(lacking)
    got: list[tuple[float, int, int, dict]] = []
    for i, text, mine in texts:
        ready = [c for c in cands if c["id"] not in late]
        scores = floor.scores(text, ready, embed) if ready else {}
        by_words = cands if scores is None else [c for c in cands if c["id"] in late]
        least = MESSAGE_THRESHOLD if mine else WORK_THRESHOLD
        for n, c in enumerate(ready if scores else ()):
            if scores.get(c["id"], 0.0) >= least:
                got.append((scores[c["id"]], -i, -n, c))
        if by_words:
            stems, need = floor._stems(text), KEYWORDS if mine else WORK_KEYWORDS
            for n, c in enumerate(by_words):
                k = _keywords(c, stems)
                if k >= need:
                    got.append((min(0.45 + k / 100, 0.6), -i, -n, c))
    if not got:
        return None
    _, i, _, c = max(got, key=lambda x: x[:3])
    return c, -i


# The person said Not now to agent ``aid``'s card in chat ``conv``: it is not offered again on this
#   plan, nor in this chat at all after PASSES of them. Returns: Whether a card of its waited.
def passed(conv, aid: str) -> bool:
    with conv.mu:
        waiting = [s for s in conv.doc.get("suggestions") or []
                   if s.get("guest") == aid and not s.get("taken") and not s.get("passed")]
        if not waiting:
            return False
        for s in waiting:
            s["passed"] = True
        row = conv.doc.setdefault("join_passed", {}).setdefault(aid, {"n": 0})
        row.update(n=int(row.get("n") or 0) + 1, plan=_plan(conv.doc))
    return True

