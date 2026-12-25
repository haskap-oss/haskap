# harness/crews/capabilities.py
# Purpose: What this Haskap tells the people it added it can run, in its hello: the catalog
#   entries installed here (their ids; a custom one by its version, said_as) and the connections it can use now (their names, such
#   as "claude-code" or "codex": never a key, a sign-in or an account). Haskap plans a crew's
#   steps with it (a step goes to someone whose Haskap has its entry), and moves a step to a
#   teammate who can run it when its owner runs out of usage.
# Used by: harness.crews.node (start_current: the UI server's node), tests/crews.
#
# Read at most once a minute (installing an entry or connecting a plan shows within a minute):
# listing every entry's install state takes a moment.

#
# A custom entry's id is a name its person chose, so the same id on two Haskaps may be two
# programs. Between Haskaps one is named by what it is: the hash of the whole version its person
# approved. A teammate runs a step of it when their Haskap has that very version, approved there.

from __future__ import annotations

import threading
import time

# What a custom entry's version starts with, said to another Haskap.
VERSION = "custom."

# How long one reading is used.
FRESH_SECONDS = 60.0
_MU = threading.Lock()
_KEPT: dict = {"at": 0.0, "value": None}


# Returns: {"can": [installed entry ids, sorted], "connections": [connection names, sorted]}.
def mine() -> dict:
    with _MU:
        if _KEPT["value"] is not None and time.monotonic() - _KEPT["at"] < FRESH_SECONDS:
            return dict(_KEPT["value"])
    value = {"can": installed_entries(), "connections": connections()}
    with _MU:
        _KEPT.update(at=time.monotonic(), value=value)
    return dict(value)


# Forgets the last reading (an entry was installed, a connection changed).
def forget() -> None:
    with _MU:
        _KEPT.update(at=0.0, value=None)


# Returns: The ids of the catalog entries installed here, sorted ([] when they cannot be read).
def installed_entries() -> list[str]:
    try:
        from harness.entries import install_queue, registry

        found = {e.manifest.id for e in registry.entries().values()
                 if install_queue.state_of(e)["installed"]}
    except Exception:  # noqa: BLE001 - a catalog that cannot be read offers nothing
        return []
    try:
        from harness.custom_entries import registry as custom_registry

        found |= {VERSION + e.digest for e in custom_registry.entries(usable=True).values()
                  if install_queue.state_of(e)["installed"]}
    except Exception:  # noqa: BLE001,S110 - custom entries that cannot be read are not offered
        pass
    return sorted(found)


# Returns: How entry ``eid`` of this Haskap is named to another one: its id, a custom entry's
#   version instead (its id when it is not here: no one has it then).
def said_as(eid: str) -> str:
    from harness.custom_entries import registry as custom_registry

    eid = str(eid or "")
    if not custom_registry.is_custom(eid):
        return eid
    e = custom_registry.get(eid)
    return VERSION + e.digest if e is not None else eid


# Returns: This Haskap's id of the entry another one named ``said`` ("" for a custom entry whose
#   version is not here, or not usable).
def here(said: str) -> str:
    said = str(said or "")
    if not said.startswith(VERSION):
        return said
    from harness.custom_entries import registry as custom_registry

    digest = said.removeprefix(VERSION)
    return next((e.id for e in custom_registry.entries(usable=True).values()
                 if e.digest == digest), "")


# Returns: Whether ``said`` names a custom entry by its version.
def is_version(said: str) -> bool:
    return str(said or "").startswith(VERSION)


# Returns: The connections Haskap can use now, by name (each connected, on and available
#   plan's route: harness.haskap_agents.hosting.connected_refs), sorted.
def connections() -> list[str]:
    try:
        from harness.haskap_agents import hosting

        return sorted({ref.split("/", 1)[0] for ref in hosting.connected_refs()})
    except Exception:  # noqa: BLE001 - connections that cannot be read: none known
        return []
