# harness/haskap_agents/handles.py
# Purpose: What each agent is called with an @: its @ name (its "handle"). An agent's is its name
#   in lower case with dashes ("Security Reviewer" is @security-reviewer; letters of every
#   language are kept: "Relecteur sécurité" is @relecteur-sécurité), until the person gives it
#   another in its View agent. An @ name is one word of letters and digits of any language, dashes
#   and underscores, compared without regard to case, and is one agent's alone: of two agents
#   whose names give the same one, the later is called @name-2. The full name with an @
#   ("@Security Reviewer") and an agent's id work beside it. @all, @haskap and @you are no
#   agent's. This is the one place that reads @ names out of text (spans), so the group chat, the
#   floor, voice calls and crews agree on who is meant.
# Used by: harness.haskap_agents.groupchat, floor, catalog_view, harness.voice.call,
#   harness.crews.chat, harness.catalog.custom (import, duplicate), harness.catalog.agent_trash
#   (restore), harness.ui.agents_page, harness.ui.agents_routes; page/myagents.js awHandle and
#   page/composer.js read them the same way; tests/haskap_agents/test_handles.py.
# Kept: a built-in guest's with the person's settings (agent_profiles.agent_handles), a saved
#   agent's in its record (harness.catalog.custom, "handle"), only when the person changed it.

from __future__ import annotations

import functools
import re
import unicodedata
from dataclasses import dataclass

# "@all" asks everyone, "@haskap" is Haskap and "@you" the person: no agent's.
RESERVED = frozenset({"all", "haskap", "you"})
# The longest @ name (as an agent's name may be: harness.catalog.custom.LENGTHS).
MAX = 60
# What an agent whose name has no letter or digit is called.
NAMELESS = "agent"


# An @ name that cannot be used, said in plain words.
class HandleRefused(ValueError):
    pass


# One agent as @ names see it: its id, name and @ name, and whether it is the person's own.
@dataclass(frozen=True)
class Named:
    id: str
    name: str
    handle: str
    own: bool = False


# ----------------------------------------------------------------- the words

# Returns: The marks of every script (the vowel signs of Hindi, for one), as a character class's
#   inside: Python's \w leaves them out, the page's \p{M} does not.
@functools.cache
def _marks() -> str:
    runs: list[list[int]] = []
    for i in range(0x300, 0x1EF00):
        if unicodedata.category(chr(i))[0] == "M":
            if runs and runs[-1][1] == i - 1:
                runs[-1][1] = i
            else:
                runs.append([i, i])
    return "".join(chr(a) if a == b else f"{chr(a)}-{chr(b)}" for a, b in runs)


# Returns: One @ name's characters, as a character class's inside.
def chars() -> str:
    return r"\w" + _marks() + r"\-"


# Returns: The pattern ``source`` with {at} (an @ that begins a name: no word before it) and
#   {name} (one @ name) filled in, compiled once, any case.
@functools.cache
def pattern(source: str) -> re.Pattern:
    c = chars()
    return re.compile(source.replace("{at}", f"(?<![{c[:-2]}@])@").replace("{name}", f"[{c}]+"),
                      re.IGNORECASE)


# Returns: ``text`` in lower case with every character where it was (one whose lower case is
#   longer stays as it is), so positions in it are positions in ``text``.
def _low(text: str) -> str:
    low = text.lower()
    return low if len(low) == len(text) else "".join(
        c.lower() if len(c.lower()) == 1 else c for c in text)


# Returns: ``text`` as @ names are compared: composed letters (NFC), lower case, no "@" before it.
def norm(text: str) -> str:
    return _low(unicodedata.normalize("NFC", str(text or "")).strip().lstrip("@"))


# Returns: The @ name an agent named ``name`` has of its own: the name in lower case with every
#   run of anything but letters, their marks and digits a dash ("Security Reviewer" is
#   "security-reviewer"; page/myagents.js awHandle says the same). A name that is @all's, Haskap's
#   or yours gets "-agent" after it, one with no letter or digit is NAMELESS.
def default(name: str) -> str:
    h = "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else "-"
                for c in norm(name))
    h = re.sub(r"-+", "-", h).strip("-")[:MAX].strip("-") or NAMELESS
    return f"{h}-agent" if h in RESERVED else h


# Returns: ``want`` when it is not in ``taken``, else "want-2", "want-3" and so on (MAX at most).
def free(want: str, taken) -> str:
    n, got = 2, want
    while got in taken:
        end = f"-{n}"
        got, n = want[:MAX - len(end)].rstrip("-") + end, n + 1
    return got


# ----------------------------------------------------------------- who has which

# Returns: The @ name built-in guest ``g`` (groupchat.Guest) has of its own: its name when that is
#   one word (@critic), else its id (@red-team).
def guest_default(g) -> str:
    return (g.name if len(g.name.split()) == 1 else g.id).lower()


# Returns: Every agent but Haskap with its @ name: the built-in guests (one in Trash too: its name
#   is not given away), then the person's saved agents in the order they were made (one whose
#   @mentions are off too). The names the person chose come first, then each other agent's own,
#   made free. The list is made again only when an agent or a name changed.
def every() -> tuple[Named, ...]:
    from harness.catalog import custom
    from harness.haskap_agents import groupchat
    from harness.runtime import agent_profiles as ap

    try:
        chosen = ap.agent_handles()
    except Exception:  # noqa: BLE001 - an unreadable settings file: the names' own
        chosen = {}
    try:
        stamp = custom.stamp()
    except Exception:  # noqa: BLE001 - an unreadable store: the built-in guests only
        stamp = None
    guests = tuple((g.id, g.name, guest_default(g)) for g in groupchat.GUESTS.values())
    return _every(str(custom.store_dir()), stamp, guests, tuple(sorted(chosen.items())))


# every() for one state of the store and the settings.
@functools.lru_cache(maxsize=8)
def _every(_store: str, stamp, guests: tuple, chosen: tuple) -> tuple[Named, ...]:
    from harness.catalog import custom

    picked = dict(chosen)
    rows = [(i, n, d, picked.get(i, ""), False) for i, n, d in guests]
    try:
        mine = custom._records().values() if stamp else ()
    except Exception:  # noqa: BLE001 - an unreadable store: the built-in guests only
        mine = ()
    rows += [(a.id, a.name, default(a.name), a.handle, True) for a in mine]
    # (A built-in guest's id and its name's own always name it: no other agent gets them.)
    taken = set(RESERVED) | {x for i, _, d in guests for x in (i, d)}
    got: dict[str, str] = {}
    for i, _, d, set_to, own in rows:
        h = norm(set_to)
        if h and (h not in taken or (not own and h in (i, d))):
            got[i] = h
            taken.add(h)
    for i, _, d, _, own in rows:
        if i not in got:
            got[i] = free(d, taken) if own else d
            taken.add(got[i])
    return tuple(Named(i, n, got[i], own) for i, n, _, _, own in rows)


# Returns: Agent ``aid``'s @ name (without the @), "" for one that is no agent here.
def of(aid: str) -> str:
    return next((a.handle for a in every() if a.id == aid), "")


# Returns: Whether the person gave agent ``aid`` its @ name (else it is its name's own).
def is_set(aid: str) -> bool:
    from harness.catalog import custom
    from harness.haskap_agents import groupchat
    from harness.runtime import agent_profiles as ap

    a = None if aid in groupchat.GUESTS else custom.get(aid)
    return bool(a.handle if a is not None else ap.agent_handles().get(aid))


# Returns: What a guest's row in the conversation of record ``doc`` is called with an @: its agent's
#   @ name now, else the one kept with the row (it was deleted), else its name's own. A teammate's
#   chat is on their Haskap: the row's name, kept up to theirs, comes first.
def of_row(row: dict, doc: dict | None = None) -> str:
    kept, now = norm(row.get("handle") or ""), of(str(row.get("id") or ""))
    return ((kept or now) if _theirs(doc) else (now or kept)) \
        or default(str(row.get("name") or row.get("id") or ""))


# Returns: Whether record ``doc`` is a mirror of a chat on a teammate's Haskap (harness.crews).
def _theirs(doc: dict | None) -> bool:
    return ((doc or {}).get("crew") or {}).get("role") == "member"


# Returns: Why agent ``aid`` cannot be called ``handle`` ("" when it can), in the person's
#   language.
def problem(aid: str, handle: str) -> str:
    from harness.ui.words import tr

    h = norm(handle)
    if not h:
        return ""                       # (its name's own)
    if not re.fullmatch(f"[{chars()}]+", h) or not any(c.isalnum() for c in h):
        return tr("An @ name is one word of letters, digits, dashes and underscores.")
    if len(h) > MAX:
        return tr("An @ name has at most {n} characters.", n=MAX)
    if h in RESERVED:
        return tr("@{name} is not an agent’s: @all asks everyone, @haskap is Haskap and @you is "
                  "you. Choose another.", name=h)
    for a in every():
        if a.id != aid and h in {default(a.name), *forms(a)}:
            return tr("{agent} is already called @{name}. Choose another.", agent=a.name, name=h)
    return ""


# Gives agent ``aid`` the @ name ``handle`` ("" goes back to its name's own).
# Returns: The @ name it has now.
# Errors: HandleRefused, said plainly; KeyError for one that is no agent (Haskap too); OSError.
def save(aid: str, handle: str) -> str:
    from harness.catalog import custom
    from harness.haskap_agents import groupchat
    from harness.runtime import agent_profiles as ap

    me = next((a for a in every() if a.id == aid), None)
    if me is None:
        raise KeyError(aid)
    h = norm(handle)
    if h:
        why = problem(aid, h)
        if why:
            raise HandleRefused(why)
    if me.own:
        custom.set_handle(aid, "" if h == default(me.name) else h)
    else:
        ap.set_agent_handle(aid, "" if h == guest_default(groupchat.GUESTS[aid]) else h)
    return of(aid)


# Returns: The @ name a new agent ``aid`` (a copy, an import, one back from Trash) takes from
#   ``want``, the one its source had been given: that one when it is free, else one like it
#   ("bob-2"); "" (its name's own) for none, or for one that is no @ name.
def fit(aid: str, want: str) -> str:
    h = norm(want)[:MAX]
    if not re.fullmatch(f"[{chars()}]+", h) or not any(c.isalnum() for c in h) or h in RESERVED:
        return ""
    taken: set[str] = set()
    while problem(aid, got := free(h, taken)):
        taken.add(got)
    return got


# ----------------------------------------------------------------- reading them in text

# Returns: The forms agent ``a`` answers to with an @ before them, best first: its @ name, its
#   full name (unless that is @all's, Haskap's or yours), its id, and its name written as one word.
def forms(a: Named) -> tuple[str, ...]:
    name = norm(" ".join(a.name.split()))
    if re.sub(r"\W+", "", name) in RESERVED:
        name = ""
    return tuple(dict.fromkeys(f for f in (a.handle, name, a.id.lower(), name.replace(" ", ""))
                               if f))


# Returns: Where ``text`` (in composed letters: NFC) calls one of ``people`` with an @:
#   [(start, end, Named)], in order. The longest form at each @ wins ("@Reviewer 2" is "Reviewer
#   2", not "Reviewer"); of two as long, an @ name before a full name, then the first of
#   ``people``. A name ends where no letter, digit, dash or underscore follows ("@reviewer-2" is
#   not "reviewer").
def spans(text: str, people) -> list[tuple[int, int, Named]]:
    if "@" not in text:
        return []
    low = _low(text)
    known = [(f, rank, a) for a in people for rank, f in enumerate(forms(a))]
    after = pattern(r"[" + chars() + "]")
    out = []
    for m in pattern("{at}").finditer(text):
        at, best = m.end(), None
        for f, rank, a in known:
            if low.startswith(f, at) and not after.match(low, at + len(f)) \
                    and (best is None or (len(f), -rank) > (len(best[0]), -best[1])):
                best = (f, rank, a)
        if best is not None:
            out.append((m.start(), at + len(best[0]), best[2]))
    return out


# Returns: The pattern that finds ``form`` called with an @ in text, with the same edges.
@functools.lru_cache(maxsize=512)
def at(form: str) -> re.Pattern:
    return re.compile(pattern("{at}").pattern + re.escape(form) + "(?![" + chars() + "])",
                      re.IGNORECASE)


# Returns: ``text`` as spans reads it: composed letters (NFC).
def plain(text) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


# Returns: The one of ``people`` that ``name`` names (forms, an @ name before a full name; any case,
#   an "@" allowed), or None.
def named(name: str, people) -> Named | None:
    n = norm(" ".join(str(name or "").split()))
    hits = [(forms(a).index(n), i, a) for i, a in enumerate(people) if n and n in forms(a)]
    return min(hits, key=lambda h: h[:2])[2] if hits else None


# Returns: Every agent the chat of record ``doc`` can name, for spans: those of every(), with the
#   ones here that are no agent of this Haskap (a deleted one) after them; in a teammate's chat
#   the ones here alone, by their names there.
def people(doc: dict) -> tuple[Named, ...]:
    all_of = () if _theirs(doc) else every()
    known = {a.id for a in all_of}
    return all_of + tuple(
        Named(str(x["id"]), str(x.get("name") or x["id"]), of_row(x, doc))
        for x in doc.get("guests") or []
        if isinstance(x, dict) and x.get("id") and str(x["id"]) not in known)


# Returns: The ids of the agents ``text`` calls with an @ in the chat of record ``doc``, each once,
#   in the order called.
def called(doc: dict, text: str) -> list[str]:
    said = plain(text)
    return list(dict.fromkeys(a.id for _, _, a in spans(said, people(doc)))) if "@" in said else []
