# harness/crews/capabilities.py
# Purpose: What this Haskap tells the people it added it can run, in its hello: the catalog
#   entries installed here (their ids) and the connections it can use now (their names, such
#   as "claude-code" or "codex": never a key, a sign-in or an account). Haskap plans a crew's
#   steps with it (a step goes to someone whose Haskap has its entry), and moves a step to a
#   teammate who can run it when its owner runs out of usage.
# Used by: harness.crews.node (start_current: the UI server's node), tests/crews.
#
# Read at most once a minute (installing an entry or connecting a plan shows within a minute):
# listing every entry's install state takes a moment.

from __future__ import annotations

import threading
import time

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

        return sorted(e.manifest.id for e in registry.entries().values()
                      if install_queue.state_of(e)["installed"])
    except Exception:  # noqa: BLE001 - a catalog that cannot be read offers nothing
        return []


# Returns: The connections Haskap can use now, by name (each connected, on and available
#   plan's route: harness.haskap_agents.hosting.connected_refs), sorted.
def connections() -> list[str]:
    try:
        from harness.haskap_agents import hosting

        return sorted({ref.split("/", 1)[0] for ref in hosting.connected_refs()})
    except Exception:  # noqa: BLE001 - connections that cannot be read: none known
        return []
