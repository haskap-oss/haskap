# harness/local_llm/settings.py
# Purpose: The person's choices about local models: whether they opted in ("Yes, I want to use local models"), which way the Local model connection works ("haskap": Haskap runs it for you; "own": your own server), the runtime Haskap installs, and the model picked.
# Used by: harness.local_llm.route, .install, .server, harness.providers.local_models,
#   tests/local_llm/.
#
# Kept in <config_dir>/local_llm.json (0600, written atomically under a lock): {"version": 1,
# "opted_in": bool, "way": "haskap" | "own", "runtime": id, "model": id}. Nothing is opted in, no
# runtime chosen and no model picked until the person does so in Settings; a missing or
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
    out = {"opted_in": raw.get("opted_in") is True}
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


# Returns: Whether the person opted in to local models.
def opted_in() -> bool:
    return load().get("opted_in") is True


# Returns: Which way the Local model connection works: "haskap" when the person opted in and
#   chose it (the default once opted in), else "own".
def way() -> str:
    doc = load()
    if not doc.get("opted_in"):
        return "own"
    return doc.get("way") or "haskap"
