# tests/research_vision/test_search_policy.py
# Purpose: Checks the web search settings (harness.runtime.search_settings): every agent
#   searches with no per-agent choice saved, switching models never changes web search, and the
#   settings refuse what they cannot hold.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_search_permission.py
#   imports it.
#
# Stand-ins only: no request leaves this machine and nothing here starts a search.

from __future__ import annotations

import json

import pytest

from harness.providers.search import routes
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings as ss
from tests.support import team_world as tw
from tests.support.team_world import (
    ANTHROPIC_API,
    CLAUDE,
    CLAUDE_SUB,
    GPT,
    OPENAI_API,
    sel,
)


# Function-scoped fixture: scratch XDG directories and stand-in routes.
# Returns: The routes, the configuration and the scratch directory.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(ss.ENV, raising=False)
    rts = tw.routes(monkeypatch)
    return {"rts": rts, "cfg": tw.config(), "tmp": tmp_path}


# ------------------------------------------------------------------ precedence


# ------------------------------------------------------------------ Auto

EXAMPLES = [
    (("Look up the current documentation for the requests library's Session.mount and "
     "summarise how adapters are chosen."), True),
    ("Research recent developments in WebGPU support across the major browsers.", True),
    (("Refactor the parser module: extract the tokenizer into its own file and rename the "
     "helper functions."), False),
    ("Review the local changes in src/auth.py for bugs and missing tests.", False),
    (("Is our pinned pydantic 2.7 compatible with FastAPI 0.120? Check current compatibility "
     "and upgrade if needed."), True),
    ("Generate documentation for the CLI commands in this repository.", False),
    (("Update the README installation guide and verify the upstream install instructions and "
     "links are still correct."), True),
    ("Compute the mean and variance of the numbers in data.csv supplied with the task.", False),
    # Choosing among outside libraries, with current sources cited: discovery.
    ("Compare CSV libraries and pick one. The choice cites current sources.", True),
    ("total_pages floors where it must round up: use ceiling division and add a test.", False),
]


# ------------------------------------------------------------------ settings and migration

# Every agent's Web search is On, with no search limit (the owner's decision, 2026-11-20): the
# declared Auto and Off defaults are not applied, and a per-agent choice cannot be saved.
def test_every_agent_searches_and_no_per_agent_choice_is_saved(world):
    s = ss.current()
    assert s.fallback == "" and s.paid_enabled is False and "enabled" not in s.view()
    assert s.limit_per_run is None is routes.MAX_SEARCHES_PER_RUN
    assert {s.mode_of(p.id) for p in ap.PROFILES} == {"on"}
    for mode in ("auto", "off", "on"):
        assert not ss.save_profile("reviewer-security", mode)["ok"]
    from harness.runtime import private_json

    assert not (private_json.config_dir() / ss.NAME).exists()


# Changing or clearing a profile's models keeps its web search setting.
def test_switching_models_never_changes_web_search(world):
    rts = world["rts"]
    tw.save("research", sel(CLAUDE_SUB, CLAUDE), rts=rts)
    ss.save_profile("research", "on")
    tw.save("research", sel(OPENAI_API, GPT), sel(ANTHROPIC_API, CLAUDE), rts=rts)
    assert ss.current().mode_of("research") == "on"
    ap.clear("research")
    assert ss.current().mode_of("research") == "on"


# Settings refuse a fallback search they cannot hold and keep valid values. The retired
# searches-per-run limit and Strict search limits are ignored; a legacy enabled value is
# preserved but ignored without a settings problem.
def test_settings_refuse_what_they_cannot_hold(world):
    bad = ss.save({"fallback": "kimi"}, rts=world["rts"])
    assert not bad["ok"] and "never a fallback" in bad["errors"]["fallback"]
    assert not ss.save({"fallback": "openai"}, rts=world["rts"])["ok"]
    assert ss.save({"limit_per_run": 0})["ok"] and ss.current().limit_per_run is None
    from harness.runtime import private_json

    path = private_json.config_dir() / ss.NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": "yes"}))
    assert ss.save({"strict": True})["ok"] and ss.current().strict is False
    assert ss.current().limit_per_run is None
    assert ss.current().problems == ()
    saved = json.loads(path.read_text())
    assert saved["enabled"] == "yes" and ss.current().problems == ()
    assert ss.save({"enabled": False, "limit_per_run": 5, "paid_enabled": True})["ok"]
    s = ss.current()
    assert (s.limit_per_run, s.paid_enabled) == (None, True)


# ------------------------------------------------------------------ the run's record


# ------------------------------------------------------------------ required search


