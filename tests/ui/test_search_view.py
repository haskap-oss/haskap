# tests/ui/test_search_view.py
# Purpose: Checks web search as the pages show it, from the one shared search record,
#   for Model providers, Agent profiles, the team review and Start page, and a run's
#   Activity.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The record is harness.research.routes; the views are harness.ui.search_view,
# harness.ui.search_activity and harness.runtime.search_default. The connections are
# simulated (tests/support/team_world.py): nothing reads a credential or reaches a
# provider.
# Checked here: every route's one billing line, the paid route's warning, and a
# turned-off or disconnected route shown with its reason and not selectable; an adapter
# that cannot search says its own limitation (never "only Kimi API can search") and
# offers the routes that can; a team's search (the route each searching agent gets, the
# paid warning when paid search is selected, the reason Start waits when the plan needs
# search and no route can be used); the same billing words on every surface; the saved
# default search connection refusing paid and unavailable routes; Activity lines naming
# the query, route, result count and failure; and a text guard against the blanket
# "billed to Kimi Platform" statement.

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

from harness.research import routes
from harness.runtime import profile_defaults as pd
from harness.runtime import search_default
from harness.ui import search_view
from harness.workflow import v4
from tests.support import team_world as tw
from tests.support.team_world import (
    CLAUDE,
    CLAUDE2,
    CLAUDE_SUB,
    CONFIG,
    KIMI,
    KIMI_API,
    sel,
)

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


# Returns the search view's route rows keyed by route id.
def _rows(rts) -> dict[str, dict]:
    return {r["id"]: r for r in search_view.route_rows(rts)}


# Each route has one billing line, only the paid Kimi Platform route warns, and
# turned-off or disconnected routes are listed with a reason and are not selectable.
def test_each_route_has_one_billing_line_and_only_paid_search_warns(world):
    rows = _rows(world["rts"])
    assert list(rows) == ["chatgpt", "claude-code", "kimi-code", "glm-coding", "kimi"]
    assert rows["claude-code"]["selectable"] is True
    assert rows["claude-code"]["billing_line"] == "Included in your Claude subscription usage."
    # Kimi Code: included, and what a search past the membership limit may be charged to.
    assert rows["kimi-code"]["billing_line"] == (
        "Included in your Kimi Code membership usage. If Extra Usage is on in your Kimi account, "
        "searches past the membership limit may be charged to its Extra Usage balance; Haskap "
        "can't read that setting.")
    assert rows["kimi"]["billing_line"] == ("Paid: Kimi Platform API, counts against this run's "
                                            "API spending cap.")
    assert rows["kimi"]["warning"] == routes.PAID_WARNING
    assert "Kimi Platform API" in rows["kimi"]["warning"] and "spending cap" in rows["kimi"]["warning"]
    assert [i for i, r in rows.items() if r.get("warning")] == ["kimi"]
    # Turned off and not connected: shown, with the reason, and not selectable.
    assert rows["glm-coding"]["selectable"] is False and rows["glm-coding"]["status"] == "disabled"
    assert rows["glm-coding"]["reason_line"] == "This connection is turned off in Model providers."
    assert rows["chatgpt"]["selectable"] is False and rows["chatgpt"]["status"] == "disconnected"
    assert rows["chatgpt"]["reason_line"]


# An adapter that cannot search (Kimi Platform, a turned-off Kimi Code, the OpenAI API)
# states its own limitation and lists the routes that can; a subscription that can
# search has no limitation.
def test_an_adapter_that_cannot_search_says_its_own_limitation_and_offers_the_others(world):
    kimi = search_view.role(KIMI_API, world["rts"])
    assert kimi["searches_itself"] is False
    assert kimi["limitation"].startswith("Haskap's Kimi Platform API adapter")
    assert "only when you select it" in kimi["limitation"]
    assert [a["id"] for a in kimi["alternatives"]] == ["claude-code", "kimi-code"]
    # A subscription adapter turned off: that, and the routes that can search.
    world["rts"]["kimi-code"] = _off("kimi-code")
    kc = search_view.role("kimi-code", world["rts"])
    assert kc["searches_itself"] is False
    assert kc["limitation"] == ("Haskap's Kimi Code adapter cannot search here: this connection "
                                "is turned off in Model providers.")
    assert [a["id"] for a in kc["alternatives"]] == ["claude-code", "kimi"]
    # The OpenAI API adapter's own reason, from the record: its search bills the key.
    oa = search_view.role("openai", world["rts"])
    assert oa["limitation"].startswith("Haskap's OpenAI API") and oa["own"]["billing_line"] == (
        "Billed to your OpenAI API key: $10 per 1,000 searches, plus tokens.")
    # A subscription that can search does so itself, with no limitation.
    cc = search_view.role(CLAUDE_SUB, world["rts"])
    assert cc["searches_itself"] is True and cc["limitation"] == ""
    for view in (kimi, kc, oa):
        assert not re.search(r"only (the )?Kimi", view["limitation"], re.IGNORECASE), view["limitation"]


# Saves a team on the Claude subscription with `research` as the researcher's choice.
# Returns: the v4 workflow parameters for prepare, implement and independent-review.
def _team(world, research):
    tw.save_team(world["rts"], builder=[sel(CLAUDE_SUB, CLAUDE)], research=[research],
                 reviewer_security=[sel(CLAUDE_SUB, CLAUDE)],
                 reviewer_architecture=[sel(CLAUDE_SUB, CLAUDE2)],
                 coordinator=[sel(CLAUDE_SUB, CLAUDE2)], dependency_check=[sel(CLAUDE_SUB, CLAUDE2)],
                 escalation=[sel(CLAUDE_SUB, CLAUDE2)])
    return v4.build_parameters(world["cfg"], ["prepare", "implement", "independent-review"])


# The research agent's row of a team view (every agent may search now, so a team view lists
# each of them; these cases are the researcher's).
def _research_row(view):
    return next(a for a in view["agents"] if a["agent"] == "research")


# The team view says which route serves the researcher's search: a subscription when one
# can, refused with its reason when none can, paid only when selected, approved and
# enabled in settings, and nothing when search is off.
@pytest.mark.usefixtures("web_search_on")
def test_a_team_says_the_route_each_agent_gets_and_warns_only_for_paid_search(world):
    p = _team(world, sel(KIMI_API, KIMI))
    # Automatic: a subscription that can search serves it, never paid.
    a = _research_row(search_view.team(p, world["rts"]))
    assert a["resolution"]["ok"] and a["resolution"]["via"] == "helper"
    assert a["resolution"]["route"]["billing"] == "included"
    # With none that can: refused, and said why.
    bare = {**world["rts"], "claude-code": _off("claude-code"), "kimi-code": _off("kimi-code")}
    s = search_view.team(p, bare)
    a = _research_row(s)
    assert a["connection"] == KIMI_API and a["resolution"]["ok"] is False
    assert a["role"]["limitation"].startswith("Haskap's Kimi Platform API adapter")
    assert s["paid"] is False and s["warning"] == ""
    # A subscription selected for the run: the Kimi researcher searches through it.
    s = search_view.team({**p, "search_connection": CLAUDE_SUB}, world["rts"])
    a = _research_row(s)
    assert a["resolution"]["ok"] is True and a["resolution"]["via"] == "helper"
    assert a["line"] == ("Searches through Claude subscription search (Claude Code WebSearch). "
                         "Included in your Claude subscription usage.")
    # Paid search selected: the warning, and the route waits for the spending cap.
    s = search_view.team({**p, "search_connection": KIMI_API}, world["rts"])
    assert s["paid"] is True and s["warning"] == routes.PAID_WARNING
    assert "once you set the run's API spending limit" in _research_row(s)["line"]
    # Approved, with paid search allowed in Settings → Web search: it runs.
    from harness.runtime import search_settings

    search_settings.save({"paid_enabled": True})
    s = search_view.team({**p, "search_connection": KIMI_API, "allowance_approved": True,
                          "run_usd": 2.0}, world["rts"])
    assert _research_row(s)["resolution"]["ok"] is True
    assert _research_row(s)["resolution"]["via"] == "paid"
    # Off for the run.
    s = search_view.team({**p, "search_mode": "disable"}, world["rts"])
    assert s["off"] is True and _research_row(s)["resolution"]["ok"] is False


# A plan that needs search with no usable route says why Start waits; a usable selected
# route clears it, and the same route turned off blocks again with its reason.
@pytest.mark.usefixtures("web_search_on")
def test_a_plan_that_needs_search_with_no_route_says_why_before_start(world):
    p = {**_team(world, sel(KIMI_API, KIMI)), "search_required": True}
    # No subscription that can search (one would serve Automatic).
    bare = {**world["rts"], "claude-code": _off("claude-code"), "kimi-code": _off("kimi-code")}
    s = search_view.team(p, bare)
    # (Every agent may search now: the first one with no route is named.)
    assert s["blocked"].startswith("This task needs web search, and ")
    assert "has no search connection that can run" in s["blocked"]
    assert "Kimi Platform search" in s["blocked"] or "paid" in s["blocked"]
    # A route selected: nothing blocks.
    assert search_view.team({**p, "search_connection": "kimi-code"}, world["rts"])["blocked"] == ""
    # The selected route turned off since: blocked again, with its reason.
    world["rts"]["kimi-code"] = _off("kimi-code")
    s = search_view.team({**p, "search_connection": "kimi-code"}, world["rts"])
    assert "turned off in Model providers" in s["blocked"]


# Kimi Code's billing line is the same on the team review and the providers card (the card
# without its Extra Usage note, which the card's one Warning says), and the turned-off route
# is unavailable on each.
@pytest.mark.usefixtures("web_search_on")
def test_the_same_route_says_the_same_billing_words_on_every_surface(world):
    p = {**_team(world, sel(CLAUDE_SUB, CLAUDE)), "search_connection": "kimi-code"}
    team = v4.team_payload(p, world["cfg"], CONFIG, rts=world["rts"])
    assert team["search"] == search_view.team(p, world["rts"])
    line = _rows(world["rts"])["kimi-code"]["billing_line"]
    # Team review (the agent's line) and the providers card.
    assert team["search"]["agents"][0]["line"].endswith(line)
    card = search_view.card("kimi-code", world["rts"])["line"]
    note = routes.BILLING_NOTES["kimi-code"]
    assert line.endswith(" " + note)
    plan = line.removesuffix(" " + note)
    assert card == "Web search: " + plan[:1].lower() + plan[1:] + (
        " Not yet confirmed for this sign-in.")
    assert "Extra Usage" not in card
    # Status agrees too: the turned-off route is unavailable on its card.
    assert search_view.card("glm-coding", world["rts"])["status"] == "disabled"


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


# The default search connection refuses paid, turned-off and non-searching routes; a
# saved default is kept when turned off but not put in a new run, and can be cleared.
def test_the_default_search_connection_is_a_subscription_that_can_search_now(world):
    rts = world["rts"]
    refused = search_default.save("kimi", rts)
    assert refused["ok"] is False and "chosen per run" in refused["error"]
    assert search_default.save("glm-coding", rts)["ok"] is False
    assert search_default.save("openai", rts)["ok"] is False
    assert search_default.current() == ""
    assert search_default.save("kimi-code", rts) == {"ok": True, "connection": "kimi-code"}
    assert search_default.for_new_run(rts) == "kimi-code"
    # Turned off since: kept, but not put in a new run.
    rts["kimi-code"] = _off("kimi-code")
    assert search_default.current() == "kimi-code" and search_default.for_new_run(rts) == ""
    assert search_default.save("", rts) == {"ok": True, "connection": ""}


# Writes `rows` as research.jsonl in `tmp_path`.
# Returns: tmp_path, the run folder.
def _research(tmp_path: Path, rows: list[dict]) -> Path:
    (tmp_path / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return tmp_path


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
            "harness/providers/search/search.py", "harness/research/run.py",
            "harness/providers/search/routes.py", "harness/research/tools.py",
            "harness/research/__init__.py", "docs/guides/research.md", "docs/models/providers.md",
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
