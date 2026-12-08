# tests/ui/test_search_view.py
# Purpose: Checks web search as the pages show it, from the one shared search record: the
#   Model providers cards and the setup proposals.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The record is harness.providers.search.routes; the view is harness.ui.search_view. The
# connections are simulated (tests/support/team_world.py): nothing reads a credential or
# reaches a provider. Checked here: each card's search line from the record, the setup
# proposals' search lines, and a text guard against the blanket "billed to Kimi Platform"
# statement.

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

from harness.runtime import profile_defaults as pd
from harness.ui import search_view
from tests.support import team_world as tw

ROOT = Path(__file__).resolve().parents[2]


# Returns a ready route for `adapter_id` that the person turned off (Use this
# connection).
def _off(adapter_id: str):
    return dataclasses.replace(tw.route(adapter_id), switch=False)


# Scratch config and state folders with simulated routes: the Claude subscription, Kimi
# Code, Kimi Platform and OpenAI connected, the GLM Coding Plan turned off, the rest not
# connected.
# Returns: the routes, the team config and the monkeypatch.
@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    # Claude subscription and Kimi Code ready, the GLM Coding Plan turned off,
    # the ChatGPT plan not connected, the Kimi Platform and OpenAI keys held.
    rts = tw.routes(monkeypatch, connected=("claude-code", "kimi-code", "kimi", "openai"),
                    **{"glm-coding": _off("glm-coding")})
    return {"rts": rts, "cfg": tw.config(), "monkeypatch": monkeypatch}


# Each provider card's web search line follows the record: unconfirmed, turned off, once
# connected, paid only when selected, or none.
def test_provider_cards_say_search_from_the_record(world):
    rts = world["rts"]
    # Offered, but not yet shown to work for this sign-in.
    assert search_view.card("claude-code", rts)["line"] == (
        "Web search: included in your Claude subscription usage. "
        "Not yet confirmed for this sign-in.")
    assert search_view.card("glm-coding", rts)["line"] == (
        "Web search: not used while this connection is turned off.")
    assert search_view.card("chatgpt", rts)["line"].startswith("Web search, once connected: included")
    for c, price in (("kimi", "$2 per 1,000 searches"),
                     ("openai", "$10 per 1,000 searches, plus tokens")):
        line = search_view.card(c, rts)["line"]
        assert price in line and "billed to this key" in line and "Paid web search is on" in line
    for c, why in (("gemini", "Google's terms"), ("qwen", "documents no limit"),
                   ("copilot", "can't be limited or checked")):
        line = search_view.card(c, rts)["line"]
        assert line.startswith("No web search: ") and why in line


# The blanket "billed to Kimi Platform" statement and related claims never to make.
BLANKET = (re.compile(r"billed to (your |the )?Kimi Platform", re.IGNORECASE),
           re.compile(r"web search is (left out|off)[^.\"']*billed to", re.IGNORECASE),
           re.compile(r"only (the )?Kimi( Platform)? API can search", re.IGNORECASE),
           re.compile(r"web search needs a Kimi Platform key", re.IGNORECASE))
# Where the page and the setup proposals word web search billing.
SURFACES = ("harness/ui/index.html", "harness/ui/page/search.js", "harness/ui/search_view.py",
            "harness/runtime/recommend.py", "harness/runtime/profile_defaults.py",
            "harness/catalog/enforcement.py",
            # And the research code and the docs.
            "harness/providers/search/search.py", "harness/providers/search/routes.py",
            "docs/guides/research.md", "docs/models/providers.md",
            "docs/guides/agents.md")


# No page, setup, research or documentation file in SURFACES contains a BLANKET
# statement.
def test_no_blanket_kimi_platform_search_statement_is_left():
    left = [(path, pat.pattern, m.group(0)) for path in SURFACES
            for pat in BLANKET
            if (m := pat.search((ROOT / path).read_text(encoding="utf-8")))]
    assert not left, left


# Setup proposals never use a BLANKET statement; with a searching subscription paid
# search left out is not a gap, without one the gap is said without "billed to", and
# with API allowed the paid line names the run's spending cap.
def test_setup_proposals_never_say_search_is_billed_to_kimi(world):
    out = pd.for_profiles(world["rts"], allow_api=False)
    words = json.dumps(out)
    for pat in BLANKET:
        assert not pat.search(words), pat.pattern
    # A subscription can search here: paid search left out is not a gap.
    [aux] = out["aux"]
    assert aux["included"] is False and "Claude subscription search" in aux["line"]
    assert not any("Kimi Platform" in g for g in out["gaps"]), out["gaps"]
    # No subscription that can search: then it is a gap, said without "billed to".
    bare = tw.routes(world["monkeypatch"], connected=("kimi", "openai", "anthropic"))
    out = pd.for_profiles(bare, allow_api=False)
    gap = [g for g in out["gaps"] if g.startswith("Web search")]
    assert len(gap) == 1 and "no subscription here can search" in gap[0]
    assert "billed to" not in gap[0]
    full = pd.for_profiles(world["rts"], allow_api=True)
    assert "counts against that run's API spending cap" in full["aux"][0]["line"]
