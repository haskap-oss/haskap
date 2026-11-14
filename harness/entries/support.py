# harness/entries/support.py
# Purpose: Whether a catalog entry is supported on a given connection and compute, and
#   why not when it is not. An entry is supported in the catalog only when every cell of
#   its matrix is supported: the same rule for every entry, shown, never hidden.
# Used by: harness.entries.run (refuses an unsupported combination before anything
#   starts), harness.cli (`harness entries`), harness.ui (the library listing).
#
# What Haskap can deliver grows milestone by milestone: AVAILABLE lists the routes,
# compute and sandbox needs that work today. A manifest may already declare what its
# adapter will use once the rest lands (``rehost``, remote compute, a display); such a
# cell names the missing piece rather than pretending it works.

from __future__ import annotations

from harness.entries.manifest import CONNECTIONS, EntryManifest

COMPUTE = ("local", "remote")

# What works today. A later milestone adds to these, never the manifests.
AVAILABLE_ROUTES = frozenset({"proxy"})
AVAILABLE_COMPUTE = frozenset({"local"})
AVAILABLE_NEEDS: frozenset[str] = frozenset()
# The connection kinds Haskap has today (a local model is not one yet).
AVAILABLE_CONNECTIONS = frozenset({"api_key", "openrouter", "claude_sub", "chatgpt_sub",
                                   "kimi_sub", "glm_sub"})

# The connection kind of each provider route (harness.providers): its own plan, or an API
# key.
_ROUTE_CONNECTION = {"openrouter": "openrouter", "claude-code": "claude_sub",
                     "chatgpt": "chatgpt_sub", "kimi-code": "kimi_sub",
                     "glm-coding": "glm_sub"}


# Returns: The connection kind of provider route ``route`` (an API key's unless it is
#   OpenRouter or a plan).
def connection_of(route: str) -> str:
    return _ROUTE_CONNECTION.get(route, "api_key")


# What each missing piece is, in the person's words.
_MISSING = {
    "rehost": "needs re-hosting through Claude Code or Codex, which is not built yet",
    "native": "needs the plan's own sign-in inside its sandbox, which is not built yet",
    "remote": "running a whole entry on a saved machine is not built yet",
    "display": "needs a virtual display, which is not built yet",
    "container": "needs a container sandbox, which is not built yet",
    "gpu": "needs a GPU passed into its sandbox, which is not built yet",
}

_CONNECTION_NAMES = {
    "api_key": "an API key", "openrouter": "OpenRouter", "local": "a local model",
    "claude_sub": "a Claude plan", "chatgpt_sub": "a ChatGPT plan",
    "kimi_sub": "a Kimi Code plan", "glm_sub": "a GLM Coding Plan",
}


# Returns: Why ``m`` cannot run on ``connection`` and ``compute``, or "" when it can.
# Errors: ValueError for a connection or compute Haskap does not have.
def refusal(m: EntryManifest, connection: str, compute: str = "local") -> str:
    if connection not in CONNECTIONS:
        raise ValueError(f"unknown connection {connection!r}")
    if compute not in COMPUTE:
        raise ValueError(f"unknown compute {compute!r}")
    if connection not in AVAILABLE_CONNECTIONS:
        return f"{_CONNECTION_NAMES[connection]} is not a connection Haskap has yet"
    route = m.models.connections[connection]
    if route == "unsupported":
        return f"{m.name} does not work on {_CONNECTION_NAMES[connection]}"
    if route not in AVAILABLE_ROUTES:
        return f"{m.name} on {_CONNECTION_NAMES[connection]} {_MISSING[route]}"
    if compute == "remote":
        if not m.compute.remote:
            return f"{m.name}'s adapter does not run it on a saved machine"
        if "remote" not in AVAILABLE_COMPUTE:
            return f"{m.name}: {_MISSING['remote']}"
    elif not m.compute.local:
        return f"{m.name} does not run on this computer"
    # Whether the chosen computer has a GPU is a fact of that computer, decided when a run
    # is placed (harness.compute), not of the entry.
    for need in m.sandbox.needs:
        if need not in AVAILABLE_NEEDS:
            return f"{m.name} {_MISSING[need]}"
    return ""


# Returns: The whole matrix: {connection: {compute: reason or ""}}.
def matrix(m: EntryManifest) -> dict[str, dict[str, str]]:
    return {c: {k: refusal(m, c, k) for k in COMPUTE} for c in CONNECTIONS}


# Returns: Whether ``m`` is supported in every cell (a catalog entry, not a preview).
def fully_supported(m: EntryManifest) -> bool:
    return all(not why for row in matrix(m).values() for why in row.values())
