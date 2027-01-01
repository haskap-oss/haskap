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

import contextlib
import hashlib
import json
import re
import secrets
import time
import unicodedata
from collections.abc import Callable

from harness.crews import rules as crew_rules
from harness.crews import store, wire
from harness.runtime.data_copy import deepcopy

# The longest crew name.
MAX_NAME = 60
# The most people in one crew (the lead included).
MAX_MEMBERS = 12
# What a member's mirror holds of the lead's conversation, besides its messages: what its
#   plan card, its "In this chat" strip and its run panel read. Nothing local to the lead's
#   computer (its connection, files, project folder, spending) is sent.
CONV_FIELDS = ("task", "plan", "plan_at", "plan_history", "alternatives", "workflow",
               "workflow_from", "workflow_task_version", "workflow_notes", "guests", "cards",
               "questions", "surveys", "state", "request", "runs", "setup")
# The most messages a snapshot carries (the latest), and the most characters of each.
SNAPSHOT_MESSAGES = 400
MESSAGE_CHARS = 20_000
_CREW_ID = re.compile(r"^crew-[0-9a-f]{16}$")
# A person's saved agent's id (harness.catalog.custom), as a guest of a conversation.
_SAVED_AGENT = re.compile(r"^ca-[0-9a-f]{10}$")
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

# Returns: The sha256 of ``value`` as JSON (sorted keys).
def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8", "backslashreplace")).hexdigest()


# Returns: ``msg`` as a member's mirror gets it: a person's message names who said it (the
#   host's person's own messages carry their id).
def outgoing_message(msg: dict, host: dict) -> dict:
    out = {k: v for k, v in msg.items() if k not in ("files", "turn_images", "images")}
    if out.get("who") == "person" and not out.get("from"):
        out["from"], out["name"] = host["id"], host["name"]
    if out.get("who") == "guest" and _SAVED_AGENT.match(str(out.get("guest") or "")):
        # One of the host's own saved agents: shown to the others as theirs ("Ray's Reviewer").
        out["agent_name"] = f"{host['name']}'s {out.get('name') or 'Agent'}"[:80]
    return out


# Returns: Event ``ev`` as it goes to a teammate's Haskap: without the secrets it holds, whoever said them and when, and only
#   then (half a secret is not known) with each message's text cut at MESSAGE_CHARS.
# Inputs: clean: harness.record.redaction.cleaning(), made once for all events that go together.
def as_sent(ev: dict, clean: Callable) -> dict:
    out = clean(ev)
    for m in [out.get("msg"), *(out.get("messages") or [])]:
        if isinstance(m, dict) and isinstance(m.get("text"), str) and len(m["text"]) > MESSAGE_CHARS:
            m["text"] = m["text"][:MESSAGE_CHARS] + " …"
    return out


# Returns: The conversation fields a mirror holds (CONV_FIELDS) from the lead's record ``conv``.
def conv_fields(conv: dict) -> dict:
    from harness.haskap_agents import handles

    out = {k: deepcopy(conv[k]) for k in CONV_FIELDS if k in conv}
    for row in out.get("guests") or []:
        if isinstance(row, dict):
            # The @ name it has now (the person may have changed it since it joined).
            row["handle"] = handles.of_row(row)
        if isinstance(row, dict) and _SAVED_AGENT.match(str(row.get("id") or "")):
            # What Save a copy imports on a member's Haskap (harness.catalog.custom's export:
            # no id, history, model chain or authorization; the import checks it again).
            row["agent_def"] = _export(row["id"])
    return out


def _export(aid: str) -> dict | None:
    try:
        from harness.catalog import custom

        return custom.export_agent(aid)
    except Exception:  # noqa: BLE001 - an agent that cannot be exported is not offered
        return None


# Returns: (events, fingerprints, conv fingerprint): what changed in the lead's conversation
#   ``conv`` since crew ``doc`` last sent it: a "msg" event for each message that is new or
#   changed, and a "conv" event when its plan fields changed. Numbers no events (the caller).
def changes(doc: dict, conv: dict, host: dict) -> tuple[list[dict], list[str], str]:
    msgs = conv.get("messages") or []
    old = list(doc.get("fingerprints") or [])
    events, prints = [], []
    for i, m in enumerate(msgs):
        out = outgoing_message(m, host)
        fp = fingerprint(out)
        prints.append(fp)
        if i >= len(old) or old[i] != fp:
            events.append({"k": "msg", "i": i, "msg": out})
    fields = conv_fields(conv)
    cfp = fingerprint(fields)
    if cfp != doc.get("conv_fingerprint"):
        events.append({"k": "conv", "fields": fields})
    return events, prints, cfp


# Returns: The crew as its members' Haskaps hold it: {"id", "name", "host", "lead", "members",
#   "rules", "pause", "votes"}.
def public(doc: dict) -> dict:
    return {"id": doc["id"], "name": doc["name"], "host": doc["host"], "lead": doc["lead"],
            "members": [{"id": m["id"], "name": m["name"]} for m in doc.get("members") or []],
            "rules": dict(doc.get("rules") or {}),
            "pause": deepcopy(doc.get("pause") or {"all": False, "people": []}),
            "votes": deepcopy(doc.get("votes") or NO_VOTES)}


# Returns: A snapshot event of the lead's crew ``doc`` and conversation ``conv``.
def snapshot(doc: dict, conv: dict, host: dict) -> dict:
    msgs = (conv.get("messages") or [])[-SNAPSHOT_MESSAGES:]
    skipped = max(0, len(conv.get("messages") or []) - SNAPSHOT_MESSAGES)
    out = {"k": "snapshot", "crew": public(doc), "skipped": skipped,
           "messages": [outgoing_message(m, host) for m in msgs],
           "fields": conv_fields(conv), "run": deepcopy(doc.get("run"))}
    if doc.get("state") == "ended":
        out["ended"] = True
    return out


# ------------------------------------------------------------------ fitting a message

# The most bytes of events one crew.events message carries: under the frame's limit
# (wire.MAX_FRAME), with room for the rest of the message.
BATCH_BYTES = 1_500_000
# What a conversation's fields give up first when a snapshot or a "conv" event is too large for
# one message: the least needed first (the plan, its task and its workflow last).
SHED_FIELDS = ("plan_history", "runs", "workflow_notes", "surveys", "questions", "cards",
               "alternatives", "setup", "guests", "workflow")
# The fields of a message a member's mirror reads (read_message), kept when one is too large.
_MESSAGE_KEYS = ("who", "text", "at", "from", "name", "guest", "stop", "floor", "turn", "card",
                 "mid", "agent_name", "kind", "spoken", "opening", "crew_notice", "agent_def",
                 "say")


# Returns: How many bytes ``value`` takes as JSON on the wire.
def size_of(value) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False,
                          default=str).encode("utf-8", "backslashreplace"))


# Returns: Event ``ev`` made to fit ``budget`` bytes (``ev`` itself when it does): a snapshot
#   or a "conv" event gives up fields (SHED_FIELDS, then the run) until they take at most half
#   of it, and a snapshot then keeps as many of its latest messages as fit (the others counted
#   in "skipped"); a "msg" event keeps only what a mirror reads, then leaves out an agent's
#   definition and cuts its text. What was given up is named in "trimmed". The smallest form
#   of each fits.
def fit(ev: dict, budget: int = BATCH_BYTES) -> dict:
    if size_of(ev) <= budget:
        return ev
    out = deepcopy(ev)
    trimmed = list(out.get("trimmed") or [])
    k = out.get("k")
    if k in ("snapshot", "conv"):
        msgs = list(out.get("messages") or []) if k == "snapshot" else []
        if k == "snapshot":
            out["messages"] = []
        fields = out.get("fields") if isinstance(out.get("fields"), dict) else {}
        half = budget // 2 if k == "snapshot" else budget
        for key in SHED_FIELDS:
            if size_of(out) <= half:
                break
            if key in fields:
                fields.pop(key)
                trimmed.append(key)
        if k == "snapshot" and size_of(out) > half and out.get("run") is not None:
            out["run"] = None
            trimmed.append("run")
        if size_of(out) > half:
            # (Still too large: the plan's own fields, cut to what a card needs least.)
            for key in [x for x in fields if x not in ("task", "plan", "state", "request")]:
                fields.pop(key)
                trimmed.append(key)
        if size_of(out) > half:
            fields.pop("plan", None)
            trimmed.append("plan")
        if k == "snapshot":
            room = budget - size_of(out) - 64
            kept: list = []
            for m in reversed(msgs):
                n = size_of(m) + 1
                if n > room:
                    break
                kept.append(m)
                room -= n
            kept.reverse()
            if len(kept) < len(msgs):
                out["skipped"] = int(out.get("skipped") or 0) + len(msgs) - len(kept)
                trimmed.append("messages")
            out["messages"] = kept
    elif k == "msg" and isinstance(out.get("msg"), dict):
        m = {key: out["msg"][key] for key in _MESSAGE_KEYS if key in out["msg"]}
        out["msg"] = m
        if size_of(out) > budget:
            m.pop("agent_def", None)
            trimmed.append("agent_def")
        if size_of(out) > budget and isinstance(m.get("text"), str):
            m["text"] = m["text"][:4000] + " …"
            trimmed.append("text")
    if trimmed:
        out["trimmed"] = sorted(set(trimmed))
    return out


# Returns: ``events`` (each fitted) in batches of at most ``budget`` bytes each, in order.
def batches(events: list[dict], budget: int = BATCH_BYTES) -> list[list[dict]]:
    out: list[list[dict]] = []
    cur: list[dict] = []
    used = 0
    for ev in events:
        ev = fit(ev, budget)
        n = size_of(ev) + 1
        if cur and used + n > budget:
            out.append(cur)
            cur, used = [], 0
        cur.append(ev)
        used += n
    if cur:
        out.append(cur)
    return out


# ------------------------------------------------------------------ what is received

# Returns: The crew part of a message (``crew.invite``, a snapshot) checked: {"id", "name",
#   "host", "lead", "members", "rules", "pause", "votes"}.
# Errors: wire.BadMessage.
def read_public(raw) -> dict:
    if not isinstance(raw, dict):
        raise wire.BadMessage("crew must be an object")
    cid = wire.token(raw, "id", _CREW_ID.pattern)
    name = clean_name(wire.text(raw, "name", 200))
    host = wire.token(raw, "host", store.ID.pattern)
    lead = wire.token(raw, "lead", store.ID.pattern)
    members = []
    for m in wire.items(raw, "members", MAX_MEMBERS):
        if not isinstance(m, dict):
            raise wire.BadMessage("a member must be an object")
        pid = wire.token(m, "id", store.ID.pattern)
        try:
            nm = store.clean_name(wire.text(m, "name", 200, ""))
        except store.CrewsError:
            nm = pid[:8]
        if pid not in {x["id"] for x in members}:
            members.append({"id": pid, "name": nm})
    if lead not in {m["id"] for m in members} or host not in {m["id"] for m in members}:
        raise wire.BadMessage("the host and the lead must be members")
    rules, _problems = crew_rules.checked(raw.get("rules"))
    pause = raw.get("pause") if isinstance(raw.get("pause"), dict) else {}
    people = [p for p in pause.get("people") or [] if isinstance(p, str)
              and store.ID.match(p)][:MAX_MEMBERS]
    votes = raw.get("votes") if isinstance(raw.get("votes"), dict) else {}
    ids = {m["id"] for m in members}

    def who(key):
        return [p for p in votes.get(key) or [] if isinstance(p, str) and p in ids][:MAX_MEMBERS]

    version = votes.get("version")
    return {"id": cid, "name": name, "host": host, "lead": lead, "members": members,
            "rules": rules,
            "pause": {"all": pause.get("all") is True, "people": people},
            "votes": {"version": version if isinstance(version, int)
                      and not isinstance(version, bool) and 0 <= version < 10**6 else 0,
                      "needed": who("needed"), "yes": who("yes")}}


# Returns: A mirrored message checked: only the fields Haskap's page reads, as their types.
# Errors: wire.BadMessage.
def read_message(raw) -> dict:
    if not isinstance(raw, dict):
        raise wire.BadMessage("a message must be an object")
    who = wire.token(raw, "who", r"[a-z_]{1,20}")
    # (A time from another computer's clock: kept within a day of this one's.)
    at = wire.number(raw, "at", 0.0)
    out = {"who": who, "text": wire.text(raw, "text", MESSAGE_CHARS + 10, ""),
           "at": min(max(at, 0.0), time.time() + 86400.0)}
    for key in ("from",):
        if key in raw:
            out[key] = wire.token(raw, key, store.ID.pattern)
    for key, most in (("name", 200), ("guest", 80), ("stop", 40), ("floor", 40),
                      ("turn", 80), ("card", 80), ("mid", 40), ("agent_name", 80),
                      ("kind", 40)):
        if isinstance(raw.get(key), str):
            out[key] = wire.text(raw, key, most)
    for key in ("spoken", "opening", "crew_notice"):
        if raw.get(key) is True:
            out[key] = True
    if isinstance(raw.get("agent_def"), dict):
        out["agent_def"] = _agent_def(raw["agent_def"])
    # A crew line as its English and values (harness.ui.words.saying), so it is shown in this
    #   person's language; one that is not well formed is left out (the line's text stays).
    if raw.get("say") is not None:
        with contextlib.suppress(wire.BadMessage):
            out["say"] = read_saying(raw["say"])
    return out


# Returns: A crew line's saying ({"t", "v"}) checked: its English at most 600 characters; at
#   most 12 values, each a word or number (at most 400 characters), a saying, or a list of at
#   most 12 sayings; nested at most 3 deep.
# Errors: wire.BadMessage for one that is not.
def read_saying(raw, depth: int = 0) -> dict:
    if depth > 3 or not isinstance(raw, dict) or not isinstance(raw.get("t"), str) \
            or len(raw["t"]) > 600:
        raise wire.BadMessage("a saying must be {t, v}")
    values = raw.get("v") if raw.get("v") is not None else {}
    if not isinstance(values, dict) or len(values) > 12:
        raise wire.BadMessage("a saying's values must be an object")
    out: dict = {}
    for k, v in values.items():
        if not isinstance(k, str) or not re.fullmatch(r"\w{1,30}", k):
            raise wire.BadMessage("a saying's value has no name")
        if isinstance(v, bool) or v is None:
            raise wire.BadMessage("a saying's value must be words, a number or a saying")
        if isinstance(v, (int, float)):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v[:400]
        elif isinstance(v, dict):
            out[k] = read_saying(v, depth + 1)
        elif isinstance(v, list) and len(v) <= 12:
            out[k] = [read_saying(x, depth + 1) for x in v]
        else:
            raise wire.BadMessage("a saying's value must be words, a number or a saying")
    return {"t": raw["t"], "v": out}


# Returns: A teammate's agent definition (what "Save a copy" imports) checked for size and
#   shape only; the import checks it again as any import.
def _agent_def(raw: dict) -> dict:
    text = json.dumps(raw)
    if len(text) > 200_000:
        raise wire.BadMessage("an agent definition is at most 200 kB")
    return json.loads(text)


# The type each conversation field must have on a member's mirror (a field of another type is
#   left out, so the page and the code reading it never meet one); "rows": a list of objects.
_FIELD_TYPES = {"task": dict, "plan": "rows", "plan_at": (int, float),
                "plan_history": "rows", "alternatives": list, "workflow": dict,
                "guests": "rows", "cards": "rows", "questions": list, "surveys": "rows",
                "state": str, "request": str, "runs": "rows", "setup": dict}


# Returns: The conversation fields of a "conv" event or snapshot, only CONV_FIELDS, each
#   a JSON value no larger than the frame allows (they are shown, never run), of its type
#   (_FIELD_TYPES; a list of objects keeps only its objects).
def read_fields(raw) -> dict:
    if not isinstance(raw, dict):
        raise wire.BadMessage("fields must be an object")
    out = {}
    for k in CONV_FIELDS:
        if k not in raw:
            continue
        want, value = _FIELD_TYPES.get(k), raw[k]
        if want == "rows":
            if not isinstance(value, list):
                continue
            value = [x for x in value if isinstance(x, dict)]
        elif want is not None and (not isinstance(value, want) or isinstance(value, bool)):
            continue
        out[k] = value
    return out
