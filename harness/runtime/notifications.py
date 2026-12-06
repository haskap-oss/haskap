# harness/runtime/notifications.py
# Purpose: The owner's notifications, kept by Haskap so they survive a reload, show what happened
#   while no page was open, and read the same in every tab and on every device: the list (the
#   last KEEP, newest first), what each read of Haskap's sources last saw (so a change is said
#   once, also across a restart), and the Settings > Notifications choices.
# Used by: harness.ui.notifications_routes (the API and the watcher that records events from
#   runs, conversations, pull requests and services), harness.entries.vendor_signin_session
#   (a sign-in that ended signed in).
#
# Kept in <config dir>/notifications.json (0600, written atomically under notifications.lock):
#     {"version": 1, "rev": <int, bumped on every change>, "items": [item, ...] (oldest first),
#      "seen": {<source>: <what it last read>}}
# An item: {"id", "at" (time), "kind" ("needs" | "done"), "event" ("approval" | "question" |
#   "failed" | "done"), "title", "words", "where", "action" (its button's words, needs only;
#   each kept with its saying when worded so, "<field>_say", and shown in the language in force
#   when read), "name" (the conversation or entry it is about, as named),
#   "open" ({"kind", "id"}: the page it opens), "conversation", "run", "key" (what it is about,
#   so one open item per thing), "part" (the card's data-part), "bad", "read", "done" (a needs
#   item that no longer needs the person)}.
# Settings are in <config dir>/notification-settings.json. A missing or unreadable file reads as
# empty (defaults) and says so. Nothing here sends anything anywhere: no outside push service.

from __future__ import annotations

import json
import re
import secrets
import time

from harness.runtime import private_json
from harness.ui.words import tr

NAME = "notifications.json"
SETTINGS_NAME = "notification-settings.json"
LOCK = "notifications.lock"
# How many items the list keeps; what still needs the person is kept before what is done.
KEEP = 50
# Each event's kind: what needs the person stays until it is done; what is done goes.
EVENTS = {"approval": "needs", "question": "needs", "failed": "needs", "done": "done"}
MAX_TEXT = 300
# The sounds a notification may play: harness/ui/assets/sounds/<tone>.mp3, played by the page
# (page/notifications.js NOTIF_TONES).
TONES = ("soft-ping", "double-chime", "rising-sparkle", "wooden-tick", "friendly-bloop",
         "glass-triad")
# The sounds drawn in code before the recordings: one saved earlier reads as the default, quietly
# (the person chose a sound that no longer exists; nothing is wrong with what was saved).
OLD_TONES = ("chime", "bell", "marimba", "pop", "rise", "soft")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DEFAULT_SETTINGS = {"system": False,
                    "kinds": {"approval": True, "question": True, "failed": True, "done": False},
                    "sound": False, "tone": "soft-ping",
                    "quiet": {"on": False, "from": "22:00", "to": "08:00"},
                    "tray": False}


def _path(name: str):
    return private_json.config_dir() / name


def _load(name: str) -> dict:
    try:
        doc = json.loads(_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns: the list file as read (items that are not objects dropped), never raising.
def _doc() -> dict:
    doc = _load(NAME)
    items = [i for i in doc.get("items") or [] if isinstance(i, dict) and isinstance(i.get("id"), str)]
    seen = doc.get("seen") if isinstance(doc.get("seen"), dict) else {}
    rev = private_json.whole(doc.get("rev"), 0, 2**53) or 0
    return {"version": 1, "rev": rev, "items": items, "seen": seen}


def _write(doc: dict) -> None:
    private_json.write_json(_path(NAME), doc)


def _open(i: dict) -> bool:
    return i.get("kind") == "needs" and not i.get("done")


# Keeps at most KEEP items: the oldest that are done go first, then the oldest of the rest.
def _prune(items: list[dict]) -> list[dict]:
    while len(items) > KEEP:
        k = next((n for n, i in enumerate(items) if not _open(i)), 0)
        del items[k]
    return items


def _text(v, limit: int = MAX_TEXT) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:limit]


# Returns: Field ``k`` of item ``i`` as the person is shown it now: its saying (kept when it was
#   recorded, harness.ui.words.as_sayings) in the language in force, else the text kept.
def _shown(i: dict, k: str, limit: int = MAX_TEXT) -> str:
    say = i.get(f"{k}_say")
    if isinstance(say, dict):
        from harness.ui.words import saying_text

        got = saying_text(say)
        if got:
            return _text(got, limit)
    return _text(i.get(k), limit)


def _public(i: dict) -> dict:
    return {"id": i["id"], "at": private_json.number(i.get("at")),
            "kind": i.get("kind") if i.get("kind") in ("needs", "done") else "done",
            "event": i.get("event") if i.get("event") in EVENTS else "done",
            "title": _shown(i, "title"), "words": _shown(i, "words"),
            "where": _shown(i, "where"), "action": _shown(i, "action", 40),
            "name": _text(i.get("name"), 200),
            "open": i.get("open") if isinstance(i.get("open"), dict) else None,
            "conversation": _text(i.get("conversation"), 80), "run": _text(i.get("run"), 80),
            "part": _text(i.get("part"), 40), "bad": bool(i.get("bad")),
            "read": bool(i.get("read")), "done": bool(i.get("done"))}


# Returns: The list as the page shows it: {"items" (newest first), "needs" (what needs the
#   person and is not done), "unread", "rev", "keep"}.
def view() -> dict:
    doc = _doc()
    items = [_public(i) for i in reversed(doc["items"])]
    return {"items": items, "needs": sum(1 for i in items if _open(i)),
            "unread": sum(1 for i in items if not i["read"]), "rev": doc["rev"], "keep": KEEP}


# Makes an item (not saved). Errors: ValueError for an event Haskap does not know.
def _item(event: str, title: str, words: str, where: str, *, key: str, open: dict | None,
          conversation: str, run: str, action: str, part: str, bad: bool, read: bool,
          at: float | None, name: str = "") -> dict:
    if event not in EVENTS:
        raise ValueError(f"unknown event {event!r}")
    kind = EVENTS[event]
    item = {"id": "n-" + secrets.token_hex(8), "at": time.time() if at is None else float(at),
            "kind": kind, "event": event, "title": _text(title), "words": _text(words),
            "where": _text(where), "action": _text(action, 40) if kind == "needs" else "",
            "open": dict(open) if isinstance(open, dict) else None,
            "conversation": _text(conversation, 80), "run": _text(run, 80), "key": _text(key, 200),
            "part": _text(part, 40), "bad": bool(bad or event == "failed"), "read": bool(read),
            "done": False, "name": _text(name, 200)}
    # (A text worded with its saying is kept with it, so the list says it in whatever language
    # is in force when it is read: harness.ui.words.as_sayings.)
    for k, v in (("title", title), ("words", words), ("where", where), ("action", action)):
        if isinstance(getattr(v, "say", None), dict) and item[k]:
            item[f"{k}_say"] = v.say
    return item


# Adds the items in ``adds`` and marks done the open items whose key is in ``resolves`` (the
#   caller's lock held); an add whose key has an open item already is skipped.
# Returns: The items added.
def _apply(doc: dict, adds: list[dict], resolves: set[str]) -> list[dict]:
    added = []
    for i in doc["items"]:
        if resolves and i.get("key") in resolves and _open(i):
            i["done"] = True
    for a in adds:
        if a["key"] and a["kind"] == "needs" and any(
                i.get("key") == a["key"] and _open(i) for i in doc["items"]):
            continue
        doc["items"].append(a)
        added.append(a)
    _prune(doc["items"])
    return added


# Records one event. key: what it is about (one open needs item per key; "" for none); open:
#   the page it opens ({"kind", "id"}); read: already seen (the person was looking at it).
# Returns: The item, or None when an open item with the same key is there already.
# Errors: ValueError for an unknown event. Side effects: holds the lock and rewrites the list.
def record(event: str, title: str, words: str = "", where: str = "", *, key: str = "",
           open: dict | None = None, conversation: str = "", run: str = "", action: str = "",
           part: str = "", bad: bool = False, read: bool = False,
           at: float | None = None, name: str = "") -> dict | None:
    item = _item(event, title, words, where, key=key, open=open, conversation=conversation,
                 run=run, action=action, part=part, bad=bad, read=read, at=at, name=name)
    with private_json.locked(LOCK):
        doc = _doc()
        added = _apply(doc, [item], set())
        if not added:
            return None
        doc["rev"] += 1
        _write(doc)
    return _public(item)


# Hands the watcher what it saw last and takes back what it sees now with the events it found,
# in one locked step, so two readers never say the same change twice.
#   decide(seen) -> (new_seen, adds: [kwargs for record], resolves: set of keys)
# Returns: The items added (as the page shows them).
def observe(decide) -> list[dict]:
    with private_json.locked(LOCK):
        doc = _doc()
        new_seen, adds, resolves = decide(json.loads(json.dumps(doc["seen"])))
        items = []
        for a in adds:
            a = dict(a)
            items.append(_item(a.pop("event"), a.pop("title", ""), a.pop("words", ""),
                               a.pop("where", ""), key=a.get("key", ""), open=a.get("open"),
                               conversation=a.get("conversation", ""), run=a.get("run", ""),
                               action=a.get("action", ""), part=a.get("part", ""),
                               bad=a.get("bad", False), read=a.get("read", False), at=None,
                               name=a.get("name", "")))
        was_items = json.dumps(doc["items"], sort_keys=True)
        was_seen = json.dumps(doc["seen"], sort_keys=True)
        added = _apply(doc, items, set(resolves or ()))
        doc["seen"] = new_seen
        moved = json.dumps(doc["items"], sort_keys=True) != was_items
        if moved:
            doc["rev"] += 1
        if moved or json.dumps(doc["seen"], sort_keys=True) != was_seen:
            _write(doc)
    return [_public(i) for i in added]


# Changes the items with ids ``ids`` (all when ids is None) by ``fn(item)``, which returns
# True when it changed one. Returns: How many it found; the list is rewritten when one changed.
def _each(ids, fn) -> int:
    with private_json.locked(LOCK):
        doc = _doc()
        found = changed = 0
        for i in doc["items"]:
            if ids is None or i["id"] in ids:
                found += 1
                changed += bool(fn(i))
        if changed:
            doc["rev"] += 1
            _write(doc)
    return found


def _set(i: dict, **kv) -> bool:
    if all(i.get(k) == v for k, v in kv.items()):
        return False
    i.update(kv)
    return True


# Marks the items with these ids read (every item when ids is None).
# Returns: How many of them there were.
def mark_read(ids: list[str] | None) -> int:
    return _each(None if ids is None else set(ids), lambda i: _set(i, read=True))


# The person acted on item ``iid`` (its button, or opening it): read, and a failure seen is done
#   (an approval or a question is done when it is answered: the watcher says so).
# Returns: Whether it was there.
def act(iid: str) -> bool:
    return bool(_each({iid}, lambda i: _set(i, read=True, done=True) if i.get("event") == "failed"
                      else _set(i, read=True)))


# Removes item ``iid`` from the list. Returns: Whether it was there.
def dismiss(iid: str) -> bool:
    with private_json.locked(LOCK):
        doc = _doc()
        keep = [i for i in doc["items"] if i["id"] != iid]
        if len(keep) == len(doc["items"]):
            return False
        doc["items"] = keep
        doc["rev"] += 1
        _write(doc)
    return True


# Clears the list but what still needs the person. Returns: How many it removed.
def clear() -> int:
    with private_json.locked(LOCK):
        doc = _doc()
        keep = [i for i in doc["items"] if _open(i)]
        gone = len(doc["items"]) - len(keep)
        if gone:
            doc["items"] = keep
            doc["rev"] += 1
            _write(doc)
    return gone


# ------------------------------------------------------------------ settings

# Returns: The settings in force: DEFAULT_SETTINGS's keys, with "problems" (saved values that
#   could not be used, each said with the default used instead).
def settings() -> dict:
    doc = _load(SETTINGS_NAME)
    out = json.loads(json.dumps(DEFAULT_SETTINGS))
    problems = []
    for k in ("system", "sound", "tray"):
        if k in doc:
            if isinstance(doc[k], bool):
                out[k] = doc[k]
            else:
                problems.append(tr("the saved {name} switch could not be read, so it is off",
                                   name=k))
    if "tone" in doc:
        if doc["tone"] in TONES:
            out["tone"] = doc["tone"]
        elif doc["tone"] not in OLD_TONES:
            problems.append(tr("the saved sound could not be read, so Soft ping is used"))
    kinds = doc.get("kinds") if isinstance(doc.get("kinds"), dict) else {}
    for k in out["kinds"]:
        if k in kinds:
            if isinstance(kinds[k], bool):
                out["kinds"][k] = kinds[k]
            else:
                problems.append(tr("the saved choice for {name} could not be read, so its "
                                   "default is used", name=k))
    quiet = doc.get("quiet") if isinstance(doc.get("quiet"), dict) else {}
    if "on" in quiet:
        if isinstance(quiet["on"], bool):
            out["quiet"]["on"] = quiet["on"]
        else:
            problems.append(tr("the saved quiet hours switch could not be read, so it is off"))
    for k in ("from", "to"):
        if k in quiet:
            if isinstance(quiet[k], str) and _TIME.match(quiet[k]):
                out["quiet"][k] = quiet[k]
            else:
                problems.append(tr("the saved quiet hours time could not be read, so {time} is "
                                   "used", time=out["quiet"][k]))
    out["problems"] = problems
    return out


# Saves the settings given in ``changes`` (any part of DEFAULT_SETTINGS's shape).
# Returns: {"ok": True, "settings": settings()}; {"ok": False, "error"} for a value it does not
#   take, with nothing written. Side effects: holds the lock; rewrites the settings file.
def save_settings(changes) -> dict:
    if not isinstance(changes, dict) or not changes:
        return {"ok": False, "error": tr("Nothing to save.")}
    unknown = set(changes) - set(DEFAULT_SETTINGS)
    if unknown:
        return {"ok": False, "error": tr("Haskap has no notification setting called {names}.",
                                         names=", ".join(sorted(unknown)))}
    for k in ("system", "sound", "tray"):
        if k in changes and not isinstance(changes[k], bool):
            return {"ok": False, "error": tr("A switch is either on or off.")}
    if "tone" in changes and changes["tone"] not in TONES:
        return {"ok": False, "error": tr("Haskap has no notification sound called that.")}
    kinds = changes.get("kinds", {})
    if not isinstance(kinds, dict) or set(kinds) - set(DEFAULT_SETTINGS["kinds"]) \
            or not all(isinstance(v, bool) for v in kinds.values()):
        return {"ok": False, "error": tr("Each kind of event either sends a notification "
                                         "or not.")}
    quiet = changes.get("quiet", {})
    if not isinstance(quiet, dict) or set(quiet) - {"on", "from", "to"}:
        return {"ok": False, "error": tr("Quiet hours have a switch and two times.")}
    if "on" in quiet and not isinstance(quiet["on"], bool):
        return {"ok": False, "error": tr("Quiet hours are either on or off.")}
    for k in ("from", "to"):
        if k in quiet and not (isinstance(quiet[k], str) and _TIME.match(quiet[k])):
            return {"ok": False, "error": tr("Give a time as hours and minutes, such as "
                                             "22:00.")}
    with private_json.locked(LOCK):
        now = settings()
        now.pop("problems", None)
        for k in ("system", "sound", "tray", "tone"):
            if k in changes:
                now[k] = changes[k]
        now["kinds"].update(kinds)
        now["quiet"].update(quiet)
        private_json.write_json(_path(SETTINGS_NAME), {"version": 1, **now, "saved_at": time.time()})
    return {"ok": True, "settings": settings()}


__all__ = ("DEFAULT_SETTINGS", "EVENTS", "KEEP", "TONES", "act", "clear", "dismiss", "mark_read",
           "observe", "record", "save_settings", "settings", "view")
