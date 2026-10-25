# tests/storage/test_hand_edited_settings_files.py
# Purpose: Checks that settings files edited by hand (a saved_at or version that is not a
#   number, bytes that are not text) are read with defaults instead of raising.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.runtime import agent_profiles as ap
from harness.runtime import (
    context_strategy,
    request_settings,
    saved_teams,
    search_settings,
    token_settings,
)

BAD = "yesterday"


# Writes doc as JSON to path, creating its folder.
def _put(path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


# The web search settings (read by the dispatch gate through saved()) with a text saved_at:
# both readers return the saved values and saved_at 0.
def test_search_settings_with_a_text_saved_at_are_read(monkeypatch):
    monkeypatch.delenv(search_settings.ENV, raising=False)
    _put(search_settings._path(), {"enabled": False, "saved_at": BAD})
    for s in (search_settings.saved(), search_settings.current()):
        assert s.enabled is False and s.saved_at == 0.0


# Request, token and context settings with a list or text saved_at are read, from the file
# and from a run's hand-off variable.
def test_request_token_and_context_settings_with_a_bad_saved_at_are_read(monkeypatch):
    for mod in (request_settings, token_settings, context_strategy):
        monkeypatch.delenv(mod.ENV, raising=False)
    field = next(iter(request_settings.FIELDS))
    lo = request_settings.FIELDS[field][0]
    _put(request_settings._path(), {field: lo, "saved_at": [1],
                                    "tokens": {"task_limit": 1_000_000, "saved_at": BAD}})
    _put(context_strategy._path(), {"profiles": {}, "saved_at": BAD})
    assert request_settings.current().saved_at == 0.0
    assert getattr(request_settings.current(), field) == lo
    assert token_settings.current().task_limit == 1_000_000
    assert token_settings.current().saved_at == 0.0
    assert context_strategy.current().saved_at == 0.0
    monkeypatch.setenv(token_settings.ENV, json.dumps({"task_limit": 1_000_000,
                                                       "saved_at": [BAD]}))
    assert token_settings.current().saved_at == 0.0


# A saved agent chain with a text saved_at is still the profile's saved chain.
def test_an_agent_chain_with_a_text_saved_at_is_read():
    pid = ap.PROFILES[0].id
    _put(ap._path(), {"version": 1, "profiles": {pid: {
        "primary": {"route": "anthropic", "model": "anthropic/claude-opus-5"},
        "backups": [], "saved_at": BAD}}})
    cfg = ap.get(pid)
    assert cfg is not None and cfg.saved_at == 0.0
    assert pid in ap.saved()


# A profiles file that is not text is kept as damaged before it is replaced (no
# UnicodeDecodeError).
def test_an_undecodable_profiles_file_is_kept_as_damaged():
    p = ap._path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\xff\xfe\xfa not text")
    kept = ap._keep_damaged()
    assert kept is not None and kept.read_bytes() == b"\xff\xfe\xfa not text"


# Saved teams with a text version or saved_at are listed, newest numeric saved_at first.
def test_saved_teams_with_text_numbers_are_listed():
    d = saved_teams.teams_dir()
    _put(d / "a.json", {"name": "A", "version": "two", "saved_at": BAD, "parameters": {}})
    _put(d / "b.json", {"name": "B", "version": 3, "saved_at": 100.0, "parameters": {}})
    teams = saved_teams.list_teams()
    assert [t["id"] for t in teams] == ["b", "a"]
    assert teams[1]["version"] == 0
