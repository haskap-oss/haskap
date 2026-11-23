# tests/entries/test_routes_every_entry.py
# Purpose: tests/entries/test_routes_by_kind.py checks every connection Haskap offers offline,
#   but for one entry of each kind. This holds every catalog entry that calls a model to the
#   same, on every connection it offers (an Anthropic key, an OpenAI key, the Kimi Platform, OpenRouter, the
#   Claude plan, the ChatGPT plan, the Kimi Code plan, the GLM Coding plan, a local model),
#   skipping only the cells its manifest lists under ``exceptions:``. Each cell is checked by
#   test_routes_by_kind.check_cell: the support matrix says yes; the entry's adapter prepares
#   its run with its client at the proxy holding a grant token and no provider key; and a
#   request in the client's own protocol, on a grant minted as a run mints it, goes through the
#   real proxy to the route's stand-in and comes back. An entry that calls no model (a scanner,
#   a renderer) is held to the one check that it is given no model grant: its adapter prepares
#   a run with no token, and nothing it is given names the proxy or a provider key.
# Used by: pytest (scripts/run_tests.py collects it). Skipped for an entry not installed here.
#   Run it: python -m pytest tests/entries/test_routes_every_entry.py

from __future__ import annotations

import json
from functools import cache

import pytest

from harness.entries import packs, registry, support
from harness.entries import run as entry_run
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_routes_by_kind import (  # noqa: F401 - stand_in is a fixture, got by name
    KEYS,
    ROUTES,
    _context,
    _installed,
    check_cell,
    stand_in,
)

ENTRIES = registry.entries()


@cache
def _is_installed(entry_id: str) -> bool:
    return _installed(entry_id)


# Whether entry ``m`` calls a model (a skill pack runs on a host agent, so it does).
def _calls_model(m) -> bool:
    return m.kind == "skill-pack" or getattr(m.models, "protocol", "") != "none"


CALLS_MODEL = [i for i, e in ENTRIES.items() if _calls_model(e.manifest)]
NO_MODEL = [i for i, e in ENTRIES.items() if not _calls_model(e.manifest)]
CELLS = [(i, r) for i in CALLS_MODEL for r in ROUTES]
# Every connection kind Haskap offers has a route here, but the GitHub Copilot plan's (its own
# client is not a catalog entry):
assert {c for c, _, _ in ROUTES.values()} == set(CONNECTIONS) - {"copilot_sub"}


# Returns: The entry whose installation a cell of ``entry_id`` on ``route`` needs (a skill
#   pack's is its chosen host's).
@cache
def _runner_of(entry_id: str, route: str):
    entry = ENTRIES[entry_id]
    if entry.manifest.kind == "skill-pack":
        connection, _provider, model = ROUTES[route]
        return packs.choose_host(entry, connection, model)
    return entry


# Whether ``host`` (the entry that makes the requests) can use the API key of ``provider``: a
# client that speaks only Responses (Codex) has no way to Anthropic's Messages-only key, and
# one that speaks only Messages (Claude Code) none to OpenAI's. On an API key such an entry
# runs on the key it can use, so the other key is not a cell of it (an orchestrator's agent is
# chosen by the key, so it takes both).
def _can_use_key(host, provider: str) -> bool:
    m = host.manifest
    if m.agents:
        return True
    if m.models.protocol == "openai-responses":
        return provider != "anthropic"
    if m.models.protocol == "anthropic-messages":
        return provider != "openai"
    return True


@pytest.mark.parametrize("entry_id,route", CELLS)
def test_every_entry_works_on_every_connection_offline(request, tmp_path, monkeypatch,
                                                       entry_id, route):
    entry = ENTRIES[entry_id]
    connection = ROUTES[route][0]
    if entry.manifest.exception(connection, "local") is not None:
        pytest.skip(f"{entry_id} lists {connection} as an exception")
    try:
        runner = _runner_of(entry_id, route)
    except ValueError:
        # A pack's host this computer cannot run (support.here_refusal), never an adapter's gap.
        why = support.here_refusal(entry.manifest, connection, "local")
        if not why:
            raise
        pytest.skip(why)
    if ROUTES[route][0] == "api_key" and not _can_use_key(runner, ROUTES[route][1]):
        pytest.skip(f"{runner.id} speaks a protocol this key's provider does not")
    if not _is_installed(entry_id) or not _is_installed(runner.id):
        pytest.skip(f"{entry_id} is not installed here")
    # The stand-ins start only for a cell that runs (a skipped cell costs nothing).
    sessions = request.getfixturevalue("stand_in")
    check_cell(sessions, tmp_path, monkeypatch, entry_id, route)


# An entry that calls no model is given no model grant: it is prepared with no token, and what
# its adapter gives it names neither the proxy nor a provider key, on any connection.
@pytest.mark.parametrize("entry_id", NO_MODEL)
def test_an_entry_that_calls_no_model_gets_no_model_grant(tmp_path, entry_id):
    if not _is_installed(entry_id):
        pytest.skip(f"{entry_id} is not installed here")
    entry = ENTRIES[entry_id]
    assert entry.manifest.models.protocol == "none"
    for connection, model in (("api_key", "anthropic/claude-haiku-4-5"),
                              ("claude_sub", "claude-code/claude-haiku-5-5")):
        (tmp_path / connection).mkdir()
        _, ctx = _context(entry_id, connection, model, tmp_path / connection, "")
        assert ctx.proxy_token == ""
        plan = entry_run.load_runner(entry).prepare(ctx)
        written = json.dumps(plan.env) + json.dumps([str(a) for a in plan.argv])
        assert not any(k in written for k in KEYS.values()), entry_id
        assert "Bearer" not in written and "_BASE_URL" not in written, entry_id
