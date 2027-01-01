# harness/crews/crew.py
# Purpose: One crew's record and the checks on every change to it: who is in it, who leads it,
#   its rules (harness.crews.rules), its conversation on this Haskap, and what each Haskap has
#   seen of it. The Haskap of the person who started the crew hosts it (its "host"): its
#   conversation is the one Haskap plans and talks in. Every other member's Haskap keeps a
#   mirror of it, changed only by events from the host, in order (``seq``); a gap is filled by
#   asking for the whole of it again (a snapshot). The lead is the person who sets the rules,
#   pauses everything and hands over the lead; it starts as the host's person and can be
#   handed to any member (the host stays where the conversation is).
# Used by: harness.crews.node, harness.ui.crews_routes, tests/crews.
#
# A crew's record (<settings>/crews/crews/<id>.json, harness.crews.store):
#   {"version": 1, "id": "crew-<16 hex>", "name", "created", "role": "host" | "member",
#    "host": <Crew ID of the Haskap that holds the conversation>, "lead": <Crew ID>,
#    "members": [{"id", "name", "joined"}] (the host first),
#    "rules": {...}, "conversation": <this Haskap's conversation id>, "seq": <the last event
#    made (host) or applied (member)>, "state": "open" | "left" | "ended",
#    "sent": {<member id>: <the last seq they acknowledged>} (host),
#    "fingerprints": [<sha256 of each conversation message as last sent>] (host),
#    "conv_fingerprint": <sha256 of the plan fields as last sent> (host),
#    "via": <Crew ID of the person who brought you in, when not the host> (member),
#    "outbox": [{"mid", "text", "at"}] your messages the host has not taken yet (member),
#    "pause": {"all": bool, "people": [<Crew ID>...]} who paused,
#    "votes": {"version", "needed", "yes"} the yes the plan's version needs (NO_VOTES: none),
#    "work_mode": your Crew work mode in this crew (ask | auto_checks | full_auto; member),
#    "active_at": the last activity (a message, a plan change, a step, a rule, the members:
#     harness.crews.node.counts; on the host as it emits, on a member as it applies),
#    "idle_warned_at": when everyone was told the crew ends tomorrow (host),
#    "mode_set_at": when you last chose your Crew work here (member),
#    "mode_lowered_at": when your Crew work went back to Ask for inactivity (member)}
# Pure functions on records; the caller holds the crew's lock and writes it.

from __future__ import annotations

import re
import secrets
import time
import unicodedata
from collections.abc import Callable

from harness.crews import store
from harness.platform import native

# What goes to a crew's members and what is taken of it (harness/platform/shared/native/src/crews/mirror.rs).
_native = native.part("crew_mirror")

# The longest crew name.
MAX_NAME = 60
# The most people in one crew (the lead included).
MAX_MEMBERS = _native.MAX_MEMBERS
# What a member's mirror holds of the lead's conversation, besides its messages. Nothing local to the lead's computer
#   (its connection, files, project folder, spending) is sent.
CONV_FIELDS = tuple(_native.field_names())
# The most messages a snapshot carries (the latest).
SNAPSHOT_MESSAGES = _native.SNAPSHOT_MESSAGES
# The most characters of each that are sent (as_sent).
MESSAGE_CHARS = _native.MESSAGE_CHARS
_CREW_ID = re.compile(r"^crew-[0-9a-f]{16}$")
# The yes a plan version needs before it starts (harness.crews.runs.update_votes): its version,
#   the people whose yes it needs and those who said it. Version 0: no plan waits.
NO_VOTES = {"version": 0, "needed": [], "yes": []}


# Returns: ``name`` tidied (at most MAX_NAME characters).
# Errors: store.CrewsError when nothing is left.
def clean_name(name) -> str:
    text = store.plain_text(name)[:MAX_NAME].strip()
    if not text:
        raise store.CrewsError("Give the crew a name.")
    return text


# Returns: A new crew led by you (``me``: your Crew ID and name), with your defaults' rules.
def new(me: dict, name: str, rules: dict, conversation: str) -> dict:
    return {"version": 1, "id": f"crew-{secrets.token_hex(8)}", "name": clean_name(name),
            "created": time.time(), "role": "host", "host": me["id"], "lead": me["id"],
            "members": [{"id": me["id"], "name": me["name"], "joined": time.time()}],
            "rules": dict(rules), "conversation": conversation, "seq": 0, "state": "open",
            "sent": {}, "fingerprints": [], "conv_fingerprint": "",
            "pause": {"all": False, "people": []}}


# Returns: The member ``pid`` of crew ``doc``, or None.
def member(doc: dict, pid: str) -> dict | None:
    return next((m for m in doc.get("members") or [] if m.get("id") == pid), None)


# Returns: The ids of the crew's members other than ``me``.
def others(doc: dict, me: str) -> list[str]:
    return [m["id"] for m in doc.get("members") or [] if m.get("id") != me]


# Returns: Whether ``pid`` may do ``what`` in crew ``doc`` by its rules: "add_people" or
#   "pause_all" (the lead always may).
def may(doc: dict, pid: str, what: str) -> bool:
    if pid == doc.get("lead"):
        return True
    if member(doc, pid) is None:
        return False
    return (doc.get("rules") or {}).get(what) == "anyone"


# Adds ``person`` ({"id", "name"}) to crew ``doc``.
# Errors: store.CrewsError when the crew is full or not open.
def add_member(doc: dict, person: dict) -> dict:
    if doc.get("state") != "open":
        raise store.CrewsError("This crew has ended.")
    found = member(doc, person["id"])
    if found is not None:
        return found
    if len(doc.get("members") or []) >= MAX_MEMBERS:
        raise store.CrewsError("A crew has at most {n} people.", n=MAX_MEMBERS)
    row = {"id": person["id"], "name": unique_name(doc, person["name"]), "joined": time.time()}
    doc.setdefault("members", []).append(row)
    return row


# Returns: ``name`` as it is shown in crew ``doc``: itself, or with the next free number when
#   someone in it has that name already ("Sam 2"), so a name and an @mention name one person.
#   Names that look the same count as the same, whatever their case or how their accented
#   letters are stored ("José" typed as one letter or as e and an accent).
def unique_name(doc: dict, name: str) -> str:
    def key(text) -> str:
        return unicodedata.normalize("NFKC", str(text or "")).casefold()

    name = unicodedata.normalize("NFC", name)
    taken = {key(m.get("name")) for m in doc.get("members") or []}
    if key(name) not in taken:
        return name
    n = 2
    while key(f"{name} {n}") in taken:
        n += 1
    return f"{name} {n}"


# Removes member ``pid`` (never the host; the lead hands over the lead first).
# Returns: Whether they were in it.
def remove_member(doc: dict, pid: str) -> bool:
    if pid == doc.get("host"):
        raise store.CrewsError("The crew's conversation is on this person's Haskap: end the "
                               "crew instead.")
    if pid == doc.get("lead"):
        raise store.CrewsError("The lead hands over the lead before leaving.")
    before = len(doc.get("members") or [])
    doc["members"] = [m for m in doc.get("members") or [] if m.get("id") != pid]
    (doc.get("sent") or {}).pop(pid, None)
    return len(doc["members"]) != before


# ------------------------------------------------------------------ what is sent

# Returns: Event ``ev`` as it goes to a teammate's Haskap: without the secrets it holds, whoever said them and when, and only
#   then (half a secret is not known) with each message's text cut at MESSAGE_CHARS.
# Inputs: clean: harness.record.redaction.cleaning(), made once for all events that go together.
def as_sent(ev: dict, clean: Callable) -> dict:
    out = clean(ev)
    for m in [out.get("msg"), *(out.get("messages") or [])]:
        if isinstance(m, dict) and isinstance(m.get("text"), str) and len(m["text"]) > MESSAGE_CHARS:
            m["text"] = m["text"][:MESSAGE_CHARS] + " …"
    return out


# Returns: (events, fingerprints, conv fingerprint): what changed in the lead's conversation
#   ``conv`` since crew ``doc`` last sent it: a "msg" event for each message that is new or
#   changed (as a member's mirror gets it: a person's message names who said it, the ones of the
#   host's person, ``host``, too), and a "conv" event when its plan fields changed. Numbers no
#   events (the caller).
def changes(doc: dict, conv: dict, host: dict) -> tuple[list[dict], list[str], str]:
    return _native.changes(doc, conv, host)


# Returns: The conversation fields a mirror holds (CONV_FIELDS) from the lead's record ``conv``.
def conv_fields(conv: dict) -> dict:
    return _native.conv_fields(conv)


# Returns: The crew as its members' Haskaps hold it: {"id", "name", "host", "lead", "members",
#   "rules", "pause", "votes"}.
def public(doc: dict) -> dict:
    return _native.public(doc, NO_VOTES)


# Returns: A snapshot event of the lead's crew ``doc`` and conversation ``conv``.
def snapshot(doc: dict, conv: dict, host: dict) -> dict:
    return _native.snapshot(doc, public(doc), conv, host)


# ------------------------------------------------------------------ fitting a message

# The most bytes of events one crew.events message carries: under the frame's limit
# (wire.MAX_FRAME), with room for the rest of the message.
BATCH_BYTES = 1_500_000


# Returns: How many bytes ``value`` takes as JSON on the wire.
def size_of(value) -> int:
    return _native.size_of(value)


# Returns: Event ``ev`` made to fit ``budget`` bytes (``ev`` itself when it does): a snapshot
#   or a "conv" event gives up fields, the least needed first, until they take at most half of
#   it, and a snapshot then keeps as many of its latest messages as fit (the others counted in
#   "skipped"); a "msg" event keeps only what a mirror reads, then leaves out an agent's
#   definition and cuts its text. What was given up is named in "trimmed". The smallest form of
#   each fits.
def fit(ev: dict, budget: int = BATCH_BYTES) -> dict:
    return _native.fit(ev, budget)


# Returns: ``events`` (each fitted) in batches of at most ``budget`` bytes each, in order.
def batches(events: list[dict], budget: int = BATCH_BYTES) -> list[list[dict]]:
    return _native.batches(events, budget)


# ------------------------------------------------------------------ what is received

# Returns: The crew part of a message (``crew.invite``, a snapshot) checked: {"id", "name",
#   "host", "lead", "members", "rules", "pause", "votes"}.
# Errors: wire.BadMessage.
def read_public(raw) -> dict:
    return _native.read_public(raw)


# Returns: A mirrored message checked: only the fields Haskap's page reads, as their types.
# Errors: wire.BadMessage.
def read_message(raw) -> dict:
    return _native.read_message(raw, time.time())


# Returns: A crew line's saying ({"t", "v"}) checked: its English at most 600 characters; at
#   most 12 values, each a word or number (at most 400 characters), a saying, or a list of at
#   most 12 sayings; nested at most 3 deep.
# Errors: wire.BadMessage for one that is not.
def read_saying(raw) -> dict:
    return _native.read_saying(raw)


# Returns: The conversation fields of a "conv" event or snapshot, only CONV_FIELDS, each of its
#   type (they are shown, never run; a list of objects keeps only its objects).
# Errors: wire.BadMessage.
def read_fields(raw) -> dict:
    return _native.read_fields(raw)
