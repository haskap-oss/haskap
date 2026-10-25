# tests/ui/test_recommendations_ui.py
# Purpose: Checks the model recommendations on Agent profiles in Chrome: reasons and confidence per agent and position, Apply only this, kept choices, Refresh availability and connections that are turned off.
# Used by: pytest (scripts/run_tests.py collects it).
#
# What the person must see and be able to do, at desktop and phone sizes:
# - each agent's recommendation with a Confidence word that rests only on Haskap's own runs on
#   this computer (Not measured yet, Low, Medium; never "best"), and why each later backup is there;
# - "Apply only this" on one agent changes that profile and no other; a profile the person chose
#   stays listed as kept and is not changed;
# - "Refresh availability" says one line per connection and sends no model request (only the
#   model-list reads, here recorded by a stand-in for accounts.refresh_models);
# - a connection that is turned off is Unavailable and in no recommended chain; a paid API is
#   never a primary and is said to be used only when a run's spending is approved;
# - a custom agent is listed, ranked as the agent it works as.
# The connections are SIMULATED (tests/support/team_world.py routes); nothing is sent to any
# provider. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import dataclasses
import json
import re
import time

import pytest

from harness.catalog import capabilities, custom
from harness.providers import accounts, catalog_refresh, model_evidence
from harness.runtime import agent_profiles as ap
from harness.runtime import profile_defaults as pd
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("recommendations-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
SUBS = ("claude-code", "chatgpt", "kimi-code", "glm-coding")
LISTS = ("chatgpt", "kimi-code", "anthropic")
NOT_YET = "gpt-9-imaginary"
MINE = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
EXPERIMENTER = {"name": "Computational Experimenter", "template": "builder",
                "description": "Runs and records computational experiments.",
                "purpose": "Runs permitted computations and records the actual results."}


# The simulated connections: the four subscriptions and the Anthropic API ready, the OpenAI API
# connected with its switch turned off. Model-list reads are recorded, never sent, and answer as
# each connection does: the ChatGPT plan, Kimi Code and the Anthropic API list their catalogue
# models (the ChatGPT plan one more that Haskap lacks, NOT_YET); the Claude subscription and the
# GLM Coding Plan document no list.
# Returns: (routes, the list of connection ids whose model list was read).
def _world(monkeypatch):
    off = tw.route("openai")
    # As accounts.routes answers for a connection whose switch is off.
    off = accounts.Route(adapter=off.adapter, connected=True, permitted=False,
                         state="not_permitted", reason=accounts.OFF_REASON, switch=False)
    rts = tw.routes(monkeypatch, connected=(*SUBS, "anthropic"), openai=off)
    reads: list[str] = []

    # Records a model-list read; a connection with a list then offers it (nothing is sent).
    def refresh_models(route_id, *, cwd=None):
        reads.append(route_id)
        if route_id not in LISTS:
            return {"supported": False}
        ids = {ref.split("/", 1)[1] for ref in capabilities.models_on(route_id)}
        if route_id == "chatgpt":
            ids.add(NOT_YET)
        rts[route_id] = dataclasses.replace(rts[route_id], offered=frozenset(ids))
        return {"supported": True, "state": "accepted", "models": sorted(ids)}

    monkeypatch.setattr(accounts, "refresh_models", refresh_models)
    return rts, reads


# The journey UI with every profile cleared, the builder saved as the person's own choice,
# one custom agent working as a Builder and local run evidence for Claude Sonnet 5.5 on the
# Claude subscription (24 results per kind and class: Medium) and Claude Opus 5.5 (3: Low).
# Returns: the journey dict plus routes and reads.
@pytest.fixture
def world(journey, monkeypatch):
    for d in ap.PROFILES:
        ap.clear(d.id)
    rts, reads = _world(monkeypatch)
    ap.save("builder", MINE, [], rts=rts)
    agent = custom.create(EXPERIMENTER)
    rows = {}
    for kind in ("code", "deep", "split", "conversation", "light"):
        for cls in ("routine", "hard"):
            rows[f"claude-code|anthropic/claude-sonnet-5-5|{kind}|{cls}"] = {"completed": 24}
            rows[f"claude-code|anthropic/claude-opus-5-5|{kind}|{cls}"] = {"completed": 3}
    model_evidence._save({"version": 1, "runs": [], "rows": rows})
    return {**journey, "rts": rts, "reads": reads, "custom": agent.id}


# Returns the saved agent profiles from the profiles file, or {} when it does not exist.
def _stored() -> dict:
    p = ap._path()
    return json.loads(p.read_text())["profiles"] if p.exists() else {}


# Opens a signed-in Chrome page of size size on Agent profiles and the Recommended setup preview.
# Returns: the Page.
def _preview(ui, tmp_path, size):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, "/#agent-profiles")
    page.js("await until(() => document.querySelector('#defaults-apply:not([disabled])'), 30000); return 1")
    page.click("#defaults-apply")
    page.js("await until(() => document.querySelector('#defaults-preview[open] [data-part=defaults-row]')"
            " && document.querySelector('#defaults-preview [data-part=defaults-connection]'), 30000); return 1")
    # Each agent is a compact line until opened: every full card opened.
    page.js("for (const b of document.querySelectorAll('#defaults-preview [data-part=defaults-row-toggle]"
            "[aria-expanded=false]')) b.click(); return 1")
    return page


# Takes a screenshot named name, the preview scrolled to selector when given, when
# HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name, selector=None):
    if not SHOTS.name:
        return
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)}); if (e) e.scrollIntoView({{block: 'start'}});"
                " await new Promise(r => setTimeout(r, 300)); return 1")
    time.sleep(0.3)
    page.shot(SHOTS / name)


ROWS = """
  const d = document.getElementById('defaults-preview');
  const own = ['.def-lead', '[data-part=defaults-how]', '[data-part=defaults-connections]',
    '[data-part=defaults-confidence]', '[data-part=defaults-position-confidence]', '[data-part=defaults-custom]']
    .flatMap(s => [...d.querySelectorAll(s)]).map(e => e.textContent).join(' ');
  return {wide: d.scrollWidth - d.clientWidth, text: d.innerText, own,
    conns: [...d.querySelectorAll('[data-part=defaults-connection]')].map(li => ({route: li.dataset.route,
      state: li.dataset.state, text: li.innerText})),
    notConnected: (d.querySelector('[data-part=defaults-not-connected]') || {}).innerText || '',
    rows: [...d.querySelectorAll('[data-part=defaults-row]')].map(r => ({profile: r.dataset.profile,
      action: r.dataset.action, group: r.parentElement.dataset.part, text: r.innerText,
      conf: (r.querySelector('[data-part=defaults-confidence]') || {}).dataset?.conf || '',
      confText: (r.querySelector('[data-part=defaults-confidence]') || {}).innerText || '',
      custom: (r.querySelector('[data-part=defaults-custom]') || {}).innerText || '',
      one: !!r.querySelector('[data-part=defaults-apply-one]'),
      reasons: [...r.querySelectorAll('[data-part=defaults-position-reason]')].map(x => [x.firstChild.textContent, x.title, x.lastChild.textContent]),
      chips: [...r.querySelectorAll('[data-part=defaults-position-confidence]')].map(x => x.innerText)}))};
"""


# The preview says, per agent, a confidence word resting only on local runs (Medium where 24
# results back the primary, Not measured yet where none do; never "best"), why each later
# backup is there (each reason once, as the server gave it), lists the custom agent ranked as a
# Builder, keeps the person's builder, shows the turned-off OpenAI API Unavailable and in no
# chain, and puts the Anthropic API only after subscriptions, said as paid and approved per run.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_preview_says_reasons_confidence_and_what_is_unavailable(world, tmp_path, size):
    page = _preview(world, tmp_path, size)
    try:
        seen = page.js(ROWS)
        api = page.js("return await api('/api/profile-defaults')")
        _shot(page, f"preview-top-{size}.png")
        _shot(page, f"preview-kept-{size}.png", "[data-part=defaults-kept]")
        _shot(page, f"preview-custom-{size}.png", f"[data-profile={world['custom']}]")
        assert page.errors == [], page.errors
    finally:
        page.quit()
    assert seen["wide"] <= 0, seen["wide"]
    # The words this page adds never call a model the best (the cited reasons are the server's).
    assert seen["own"] and "best" not in seen["own"].lower(), seen["own"]
    agents = {a["profile"]: a for a in api["proposal"]["agents"]}
    rows = {r["profile"]: r for r in seen["rows"]}
    assert set(rows) == set(agents) and world["custom"] in rows
    # Confidence: from the primary's local evidence only.
    checked = set()
    for pid, a in agents.items():
        if not a["positions"]:
            continue
        label = a["positions"][0]["confidence"]["label"]
        assert rows[pid]["conf"] == label, (pid, label, rows[pid])
        word = {"none": "Not measured yet", "low": "Low", "medium": "Medium"}[label]
        assert rows[pid]["confText"].startswith(word), rows[pid]["confText"]
        checked.add(label)
        # Each later backup on an account of its own says so, the server's sentence as its
        # title and for screen readers; a paid or shared one says it in its note instead.
        own = [p["reason"] for i, p in enumerate(a["positions"]) if i >= 2 and p["reason"]
               and p["billing"] != "api" and p["shared_with"] is None]
        assert rows[pid]["reasons"] == [["Its own usage limit", r, ": " + r] for r in own], (pid, rows[pid])
        # A paid API never first; a turned-off connection nowhere.
        assert a["positions"][0]["billing"] == "subscription", pid
        assert all(p["route"] != "openai" for p in a["positions"]), pid
    assert "medium" in checked and "none" in checked, checked
    # A model family is named as models ("Reviewers begin on OpenAI models."), never as a bare
    # provider name that reads as its API connection.
    fams = [m for a in agents.values() for m in re.findall(
        r"(?:Reviewers begin on|family \() ?([^.()]*?)[.)]|Not on ([^,]*),", a["reason"])]
    named = [x or y for x, y in fams]
    assert named and all(n.endswith(" models") for n in named), named
    medium = next(pid for pid, a in agents.items() if a["positions"]
                  and a["positions"][0]["confidence"]["label"] == "medium")
    assert "24 of 24" in rows[medium]["confText"], rows[medium]["confText"]
    # The person's builder: kept, listed as theirs, with Apply only this.
    assert rows["builder"]["group"] == "defaults-kept" and rows["builder"]["action"] == "keep"
    assert rows["builder"]["one"]
    # The custom agent: listed, ranked as a Builder.
    assert rows[world["custom"]]["custom"] == "Ranked as Builder", rows[world["custom"]]
    assert "My agent" in rows[world["custom"]]["text"], rows[world["custom"]]
    # Connections: the OpenAI API Unavailable (turned off), the Anthropic API available as a paid
    # last backup only, the subscriptions available.
    conns = {c["route"]: c for c in seen["conns"]}
    assert conns["openai"]["state"] == "unavailable" and "Turned off" in conns["openai"]["text"]
    assert conns["anthropic"]["state"] == "available"
    assert seen["text"].count("The recommendation puts a paid API only last. A run uses a paid API only when its spending is approved.") == 1
    assert all(conns[r]["state"] == "available" for r in SUBS), conns
    assert "Not connected:" in seen["notConnected"] and "OpenAI" not in seen["notConnected"]


# Apply only this on one agent changes that profile and nothing else: the person's builder and
# every other profile stay as they were, a backup is kept, and the preview says what was done
# with the agent now matching.
@pytest.mark.parametrize("size", ["desktop"])
def test_apply_only_this_changes_one_profile(world, tmp_path, size):
    before = _stored()
    page = _preview(world, tmp_path, size)
    try:
        sel = "#defaults-preview [data-profile=documentation] [data-part=defaults-apply-one]"
        page.js(f"document.querySelector({json.dumps(sel)}).scrollIntoView({{block: 'center'}}); return 1")
        page.click(sel)
        page.js("await until(() => { const p = document.querySelector('#defaults-preview [data-part=defaults-done]');"
                " return p && !p.hidden; }, 30000); return 1")
        done = page.js("return document.querySelector('#defaults-preview [data-part=defaults-done]').innerText")
        action = page.js("return (document.querySelector('#defaults-preview [data-profile=documentation]') || {}).dataset?.action || ''")
        _shot(page, f"apply-one-{size}.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()
    assert done.startswith("Applied to Documentation only."), done
    assert action == "same", action
    after = _stored()
    assert set(after) == set(before) | {"documentation"}, (sorted(before), sorted(after))
    assert {k: v for k, v in after.items() if k != "documentation"} == before
    assert after["builder"]["primary"] == MINE
    assert len(pd.backups()) == 1


# Opening the page reads the model lists that are due, once. Refresh availability then reads
# them again and each connection's line follows what the refresh did for it: "Model list read: N
# models." for one with a list (N as the answer counts it, and the listed model Haskap lacks),
# "Runtime checked." for the two without one, whose shared fact is said once; "Answered from the
# check at HH:MM" when a second press comes within the interval. The turned-off one is never
# read. Only model lists are read: no model request, no switch or profile changes.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_refresh_availability_says_each_connection_and_sends_no_model_request(world, tmp_path, size,
                                                                              monkeypatch):
    before, perms = _stored(), accounts.permissions()
    monkeypatch.setattr(catalog_refresh, "MIN_INTERVAL_S", 0)
    lines = """const d = document.getElementById('defaults-preview');
      return {lines: Object.fromEntries([...d.querySelectorAll('[data-part=defaults-connection]')].map(li =>
          [li.dataset.route, (li.querySelector('[data-part=defaults-connection-line]') || {}).textContent || ''])),
        noList: [...d.querySelectorAll('[data-part=defaults-no-list]')].map(x => x.textContent),
        paid: [...d.querySelectorAll('[data-part=defaults-paid]')].map(x => x.textContent),
        text: d.innerText, answer: defState.refreshed,
        checked: d.querySelector('[data-part=defaults-checked]').textContent}"""
    press = ("document.getElementById('defaults-refresh').click(); await until(() => {"
             " const b = document.getElementById('defaults-refresh'); return b && !b.disabled"
             " && /^Checked now/.test(document.querySelector('#defaults-preview [data-part=defaults-checked]').textContent); }, 30000);"
             " return 1")
    page = _preview(world, tmp_path, size)
    try:
        page.js("await until(() => document.querySelector('#defaults-preview [data-part=defaults-checked]')"
                ".textContent.startsWith('Model lists checked'), 30000); return 1")
        assert sorted(world["reads"]) == sorted([*SUBS, "anthropic"]), "due ones read on open"
        world["reads"].clear()
        page.js(press)
        first = page.js(lines)
        focus = page.js("return document.activeElement && document.activeElement.id")
        _shot(page, f"refresh-{size}.png", "[data-part=defaults-connections-head]")
        reads = list(world["reads"])
        # Within the interval a second press answers from that check.
        monkeypatch.setattr(catalog_refresh, "MIN_INTERVAL_S", 600)
        page.js("defState.refreshed = null; return 1")
        page.js(press)
        second = page.js(lines)
        _shot(page, f"refresh-again-{size}.png", "[data-part=defaults-connections-head]")
        assert page.errors == [], page.errors
    finally:
        page.quit()
    assert sorted(reads) == sorted([*SUBS, "anthropic"]), reads
    assert first["answer"]["inference_requests"] == 0
    # The ChatGPT plan 1 list read, Kimi Code 2 (list and tier), the Anthropic API 1.
    assert sum(r["requests"] for r in first["answer"]["routes"].values()) == first["answer"]["requests"] == 4
    assert first["checked"] == "Checked now: 4 model-list reads, no model requests.", first["checked"]
    assert focus == "defaults-refresh"
    got = first["answer"]["routes"]
    for rid in LISTS:
        n = got[rid]["offered_count"]
        assert got[rid]["state"] == "refreshed" and n, (rid, got[rid])
        extra = f" 1 not supported by Haskap yet: {NOT_YET}." if rid == "chatgpt" else ""
        assert first["lines"][rid] == f"Model list read: {n} models.{extra}", (rid, first["lines"][rid])
    for rid in ("claude-code", "glm-coding"):
        assert got[rid]["state"] == "unsupported" and first["lines"][rid] == "Runtime checked.", rid
    assert first["noList"] == [("Claude subscription and GLM Coding Plan have no model list; Haskap "
                                "checks their models against the runtime it installs.")], first["noList"]
    assert first["paid"] == ["The recommendation puts a paid API only last. A run uses a paid API only when its spending is approved."]
    assert first["text"].count("no model list") == 1 and first["text"].count("paid API only last") == 1
    assert first["lines"]["openai"] == "Turned off: never in this setup or a run."
    assert got["openai"]["state"] == "skipped" and "openai" not in reads
    for rid in LISTS:
        n = second["answer"]["routes"][rid]["offered_count"]
        assert second["answer"]["routes"][rid]["state"] == "deduplicated", rid
        assert re.fullmatch(rf"Answered from the check at .+: {n} models\.( 1 not supported .+)?",
                            second["lines"][rid]), (rid, second["lines"][rid])
    for rid in ("claude-code", "glm-coding"):
        assert re.fullmatch(r"Runtime checked at .+\.", second["lines"][rid]), (rid, second["lines"][rid])
    assert len(second["noList"]) == 1, "still said once"
    assert second["checked"] == "Checked now: 0 model-list reads, no model requests.", second["checked"]
    assert _stored() == before and accounts.permissions() == perms


TICKET = ("# T-1: Fit the decay model.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo fit yet.\n\n"
          "## Expected files\n\n- src/fit.py\n- tests/test_fit.py\n\n"
          "## Definition of done\n\n1. The fit is recorded. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")
HAIKU = {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}


# Writes ticket T-1 and a ready conversation whose recommendation builds and reviews, with the
# task's requirements when given.
# Returns: the session id.
def _task(ui, requirements=None) -> str:
    from pathlib import Path

    from harness.decide import spec_session

    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    rec = {"stack": ["implement", "independent-review"]}
    if requirements:
        rec["requirements"] = requirements
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fit the model",
                             status="ready", recommendation=rec)
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


SUGGESTED = """return [...document.querySelectorAll('[data-part=suggest-line]')].filter(x => !x.hidden)
    .map(x => ({agent: x.dataset.agent, text: x.innerText}))"""


# On a task that needs scientific analysis, the Builder saved on Claude Haiku 5.5 gets one
# "Suggested for this task" line; "Use for this run" changes this run's Builder only (its
# profile stays Haiku) and the line goes. A task that says nothing about its work gets no line.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_run_suggestion_is_used_for_this_run_only(world, tmp_path, size):
    from tests.support.browser import Page

    ap.save("builder", HAIKU, [], rts=world["rts"])
    hard = _task(world, {"work": ["scientific_analysis"], "difficulty": "hard",
                         "long_context": False, "vision": False})
    plain = _task(world)
    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    tree = ("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
            "'ul.agent-tree[aria-busy=true]'), 90000); return 1")
    try:
        signin.open_signed_in(page, world, f"/#setup/{hard}")
        page.js(tree, timeout=120)
        page.js("await until(() => document.querySelector('[data-part=suggest-line]:not([hidden])'), 30000);"
                " return 1")
        lines = page.js(SUGGESTED)
        page.js("const e = document.querySelector('[data-part=suggest-line]:not([hidden])');"
                " e.scrollIntoView({block: 'center'}); await new Promise(r => setTimeout(r, 300)); return 1")
        if SHOTS.name:
            page.shot(SHOTS / f"run-suggestion-{size}.png")
        agent = lines[0]["agent"]
        page.click(f"[data-part=suggest-line][data-agent='{agent}'] [data-part=suggest-use]")
        page.js(f"await until(() => document.querySelector('#agent-{agent} [data-part=edited-tag]')"
                f" && !document.querySelector('ul.agent-tree[aria-busy=true]'), 30000); return 1")
        using = page.js(f"return document.querySelector('#agent-{agent} [data-part=agent-using]').innerText")
        after = page.js(SUGGESTED)
        wide = page.js("return document.documentElement.scrollWidth - document.documentElement.clientWidth")
        page.js(f"location.hash = '#setup/{plain}'; return 1")
        page.js(tree, timeout=120)
        time.sleep(1.0)
        quiet = page.js(SUGGESTED)
        assert page.errors == [], page.errors
    finally:
        page.quit()
    assert len(lines) == 1 and lines[0]["text"].startswith("Suggested for this task:"), lines
    assert "scientific analysis" in lines[0]["text"] and "Use for this run" in lines[0]["text"], lines
    assert "Haiku" not in using and "Claude Opus 5.5" in using, using
    assert after == [], after
    assert ap.get("builder").primary == HAIKU, "the profile is never saved from a run suggestion"
    assert quiet == [], quiet
    assert wide <= 0, wide
