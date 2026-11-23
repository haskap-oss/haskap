# harness/catalog/agent_trash.py
# Purpose: Deleting an agent from Agents and workflows, as a conversation is deleted: it moves
#   to Trash, Restore brings it back, and Delete permanently ends it. Every agent but Haskap
#   can be deleted: an agent of the person's (harness.catalog.custom) and a built-in guest
#   (harness.haskap_agents.groupchat.GUESTS).
#   - An agent of the person's: its record file moves from the custom store to
#     <config dir>/agent-trash/<id>.json, so nothing lists, runs or invites it while it is
#     there; its saved models (agent_profiles) are kept for Restore. Restore moves the file
#     back; Delete permanently removes it and its saved models (custom.delete's rules: a
#     workflow of the earlier Designer's store that uses it keeps it in Trash and says which).
#     A saved or imported workflow of the person's that has it do a step does not: it is
#     deleted, as Delete allows, after Trash's dialog names those workflows (harness.ui.
#     agents_page._with_users), and they show that step as missing.
#   - A built-in guest: a per-person "removed" record only (the guest's code and its catalog
#     entry stay as they are). Removed, it is left out of the @ list, the conversation's
#     roster and every invitation; Restore clears the record. It stays in Trash until then:
#     there is nothing of it to delete permanently.
#   Both are kept in <config dir>/agent-trash.json (0600, atomic): {"items": {id: {"id",
#   "kind": "custom" | "guest", "name", "trashed_at"}}}.
# Used by: harness.ui.agent_trash_routes (the routes), harness.ui.agents_page (cards and the @
#   list), harness.ui.agents_routes (the roster and invitations), harness.haskap_agents.planner
#   (Haskap's invite_guest).

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

FILE = "agent-trash.json"
DIR = "agent-trash"
LOCK = "agent-trash.lock"
# Haskap itself is never deleted: it is the agent the person talks to.
HASKAP = ("haskap", "spec")


class TrashRefused(ValueError):
    """An agent that cannot be moved to Trash, restored or deleted now; the message says why."""


# Returns: The record file's path (not created).
def _path() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / FILE


# Returns: The folder an agent of the person's waits in while in Trash (not created).
def trash_dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / DIR


# Returns: The saved records ({id: record}); {} when there is none or it cannot be read.
def _read() -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = doc.get("items") if isinstance(doc, dict) else None
    return {k: v for k, v in (items or {}).items()
            if isinstance(v, dict) and v.get("kind") in ("custom", "guest")}


def _write(items: dict) -> None:
    from harness.runtime import private_json

    private_json.write_json(_path(), {"items": items})


# Returns: The ids of the built-in guests this person removed (in Trash).
def removed_guests() -> set[str]:
    return {k for k, v in _read().items() if v["kind"] == "guest"}


# Returns: Whether guest ``gid`` was removed by this person.
def guest_removed(gid: str) -> bool:
    return gid in removed_guests()


# Returns: The guests that can still be invited, in their order (groupchat.GUESTS less the
#   removed ones).
def guests() -> list:
    from harness.haskap_agents import groupchat

    gone = removed_guests()
    return [g for g in groupchat.GUESTS.values() if g.id not in gone]


# Returns: Trash's agents, newest first: [{"id", "kind", "name", "trashed_at"}].
def items() -> list[dict]:
    rows = [{k: v.get(k) for k in ("id", "kind", "name", "trashed_at")}
            for v in _read().values()]
    return sorted(rows, key=lambda r: -(r.get("trashed_at") or 0))


# Moves agent ``aid`` to Trash. Returns: its record.
# Errors: TrashRefused for Haskap, an agent that is not one, or one already in Trash.
def trash(aid: str) -> dict:
    from harness.catalog import custom
    from harness.haskap_agents import groupchat
    from harness.runtime import private_json

    aid = str(aid or "")
    if aid in HASKAP:
        raise TrashRefused("Haskap cannot be deleted: it is the agent you talk to.")
    with private_json.locked(LOCK):
        have = _read()
        if aid in have:
            raise TrashRefused("It is in Trash already.")
        if aid in groupchat.GUESTS:
            rec = {"id": aid, "kind": "guest", "name": groupchat.GUESTS[aid].name,
                   "trashed_at": time.time()}
        else:
            a = custom.get(aid)
            if a is None:
                raise TrashRefused("There is no such agent.")
            trash_dir().mkdir(parents=True, exist_ok=True)
            with private_json.locked(custom.LOCK):
                os.replace(custom.store_dir() / f"{aid}.json", trash_dir() / f"{aid}.json")
            rec = {"id": aid, "kind": "custom", "name": a.name, "trashed_at": time.time()}
        have[aid] = rec
        _write(have)
    return rec


# Brings agent ``aid`` back from Trash. Returns: its record.
# Errors: TrashRefused when it is not in Trash, or an agent of the person's whose name another
#   agent took meanwhile (renamed first: its record is never changed here).
def restore(aid: str) -> dict:
    from harness.catalog import custom
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        have = _read()
        rec = have.get(str(aid or ""))
        if rec is None:
            raise TrashRefused("It is not in Trash.")
        if rec["kind"] == "custom":
            src = trash_dir() / f"{rec['id']}.json"
            taken = {a.name.lower() for a in custom.listing()["agents"].values()}
            if str(rec.get("name") or "").lower() in taken:
                raise TrashRefused(f"Another agent is named {rec['name']} now. Rename that "
                                   "one first, then restore this one.")
            with private_json.locked(custom.LOCK):
                os.replace(src, custom.store_dir() / src.name)
        del have[rec["id"]]
        _write(have)
    return rec


# Deletes agent ``aid`` of the person's from Trash for good, with its saved models.
#   Returns: its record.
# Errors: TrashRefused when it is not in Trash, for a built-in guest (only Restore: its code
#   stays), or when a workflow of the earlier Designer's store uses the agent (it stays in
#   Trash). A saved workflow of the person's does not stop it (see the top of this file).
def purge(aid: str) -> dict:
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from harness.runtime import private_json

    with private_json.locked(LOCK):
        have = _read()
        rec = have.get(str(aid or ""))
        if rec is None:
            raise TrashRefused("It is not in Trash.")
        if rec["kind"] != "custom":
            raise TrashRefused("A built-in agent stays in Trash until you restore it.")
        users = custom._workflow_users(rec["id"])
        if users:
            raise TrashRefused("A saved workflow uses it: " + ", ".join(users)
                               + ". Change that workflow first.")
        (trash_dir() / f"{rec['id']}.json").unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            ap.clear(rec["id"])
        del have[rec["id"]]
        _write(have)
    return rec
