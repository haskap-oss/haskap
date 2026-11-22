# harness/local_llm/settings.py
# Purpose: The person's choices about local models: which way the Local model connection works ("haskap": Haskap runs it for you; "own": your own server), the runtime Haskap installs, and the model picked. There is no separate opt-in: opening Connect on the Local model card shows the choices, and nothing is installed until the person picks it.
# Used by: harness.local_llm.route, .install, .server, harness.providers.local_models,
#   tests/local_llm/.
#
# Kept in <config_dir>/local_llm.json (0600, written atomically under a lock): {"version": 1,
# "way": "haskap" | "own", "runtime": id, "model": id} (an older file's "opted_in" is ignored).
# No runtime is chosen and no model picked until the person does so in Settings; a missing or
# unreadable file is that. A sandboxed process never reads it (the settings folder is hidden
# from every sandbox): what it needs reaches it through harness.providers.local_models.handoff.

from __future__ import annotations

import json

from harness.runtime import private_json

FILE = "local_llm.json"
WAYS = ("haskap", "own")
LOCK = "local_llm.lock"


# Returns: Where the choices are kept.
def path():
    return private_json.config_dir() / FILE


# Returns: The saved choices ({} when none or unreadable), each key only when it is sound.
def load() -> dict:
    try:
        raw = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    if raw.get("way") in WAYS:
        out["way"] = raw["way"]
    for key in ("runtime", "model"):
        if isinstance(raw.get(key), str) and raw[key]:
            out[key] = raw[key]
    return out


# Saves changes to the choices (a key given None is removed).
# Returns: The choices as saved.
def save(**changes) -> dict:
    with private_json.locked(LOCK):
        doc = load()
        for k, v in changes.items():
            if v is None:
                doc.pop(k, None)
            else:
                doc[k] = v
        private_json.write_json(path(), {"version": 1, **doc})
    return load()


# Returns: Which way the Local model connection works: the one the person chose; when they have
#   not chosen, "own" if a server of their own is saved (so it keeps working), else "haskap".
def way() -> str:
    doc = load()
    if doc.get("way"):
        return doc["way"]
    from harness.providers import local_models

    return "own" if local_models._path().is_file() else "haskap"
