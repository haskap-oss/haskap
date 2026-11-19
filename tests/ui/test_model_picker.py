# tests/ui/test_model_picker.py
# Purpose: The composer's model picker on the real page, like Claude Code's "Select a model" menu:
#   the heading, one row per model the connection's own client lists (a stand-in Claude Code's
#   initialize answer, a model models.yaml never heard of among them, shown as available), its
#   name and the client's own description, the client's recommended default first, the one in
#   use ticked; Effort at the bottom only for a model the client takes one for; choosing a model
#   sets this conversation's model and Haskap's model for new ones; when the client cannot be
#   asked, the last list "as of" its time; and no card of Haskap's models (no "Haskap runs on",
#   no Change models, no profiles, backups or chains). Screenshots at 1440 and 390, light and dark.
# Used by: pytest browser runs; no model or provider is contacted (Claude Code and Haskap's
#   sessions are stand-ins).

from __future__ import annotations

import pytest

from harness import providers
from harness.providers import accounts, client_models, models_dev
from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from harness.subscription import claude_code
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("model-picker")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# What the stand-in Claude Code answers initialize with.
MODELS = [
    {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)",
     "description": "Opus 5.5 · Best for everyday, complex tasks", "supportsEffort": True,
     "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
    {"value": "zephyr", "resolvedModel": "claude-zephyr-9", "displayName": "Zephyr",
     "description": "Zephyr 9 · A new model Haskap has no notes on", "supportsEffort": True,
     "supportedEffortLevels": ["low", "high"]},
    {"value": "sonnet", "resolvedModel": "claude-sonnet-5-5", "displayName": "Sonnet",
     "description": "Sonnet 5.5 · Efficient for routine tasks", "supportsEffort": True,
     "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
    {"value": "haiku", "resolvedModel": "claude-haiku-5-5", "displayName": "Haiku",
     "description": "Haiku 5.5 · Fastest for quick answers"},
]
SNAPSHOT = {"fetched": "2026-11-18", "providers": {"anthropic": {"models": {"claude-zephyr-9": {
    "name": "Claude Zephyr 9", "tool_call": True, "input": ["text", "image"],
    "limit": {"context": 1000000, "output": 128000}, "cost": {"input": 4, "output": 20}}}}}}


# The world with the Claude plan connected and its Claude Code a stand-in that lists MODELS
# (counting how often it was asked); Haskap's model saved as Haiku on it.
@pytest.fixture
def plan(world, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(claude_code, "supported_models",
                        lambda timeout=90: asked.append(1) or {"models": [dict(m) for m in MODELS],
                                                                "subscription": "Claude Max"})
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    real = accounts.routes

    def routes(*a, **k):
        out = real(*a, **k)
        out["claude-code"] = accounts.Route(providers.adapter("claude-code"), True, True, "ready")
        return out

    monkeypatch.setattr(accounts, "routes", routes)
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}, [])
    return {**world, "asked": asked}


# The picker's pop-up as shown: heading, where the list came from, rows, Effort, and words that
# must not be there.
MENU = """
const m = await until(() => { const x = document.querySelector('[data-part=composer-model-menu]');
  return x && x.dataset.ready === 'true' && x.querySelector('[data-part=composer-model-row]') && x; }, 20000);
await new Promise(r => setTimeout(r, 150));
const rows = [...m.querySelectorAll('[data-part=composer-model-row]')].map(o => ({
  id: o.dataset.id, model: o.dataset.model, name: o.querySelector('.cmp-mm-name').textContent,
  line: (o.querySelector('small') || {}).textContent || '', on: o.getAttribute('aria-selected') === 'true',
  off: o.dataset.unavailable === 'true'}));
const eff = m.querySelector('[data-part=composer-effort]');
const r = m.getBoundingClientRect(), b = document.getElementById('box').getBoundingClientRect();
return {head: m.querySelector('.cmp-mm-head').textContent, label: m.getAttribute('aria-label'),
  source: m.querySelector('[data-part=composer-model-source]').textContent,
  stale: m.querySelector('[data-part=composer-model-source]').dataset.stale === 'true',
  rows, effort: eff ? [...eff.querySelectorAll('[data-effort]')].map(x => x.dataset.effort) : null,
  text: m.innerText, change: !!document.getElementById('composer-change-models'),
  billing: !!m.querySelector('#planner-line, .cmp-mm-extra'),
  last: ([...m.children].filter(x => x.textContent.trim()).pop() || {}).className || '',
  above: b.top - r.bottom, left: r.left, right: r.right, width: innerWidth,
  picker: document.querySelector('[data-part=composer-model]').textContent.trim()}
"""


def _open(page):
    page.js("await until(() => document.querySelector('#box [data-part=composer-model]:not([hidden])'), 30000); return 1")
    page.click("#box [data-part=composer-model]")
    return page.js(MENU)


def _media(page, scheme):
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# The picker lists what the client listed, default first, with the client's own lines, Zephyr
# (which models.yaml never heard of) available, the one in use ticked; nothing of Haskap's models
# card and no paragraph under the list (billing, the catalog line); Effort only for a model the
# client takes one for, and last; choosing sets Haskap's model.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_the_picker_lists_what_the_client_lists(plan, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, plan, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")
        got = _open(page)
        assert got["head"] == "Select a model" and got["label"] == "Select a model", got
        assert [r["id"] for r in got["rows"]] == ["default", "zephyr", "sonnet", "haiku"], got
        assert got["rows"][0]["name"] == "Default (recommended)"
        assert got["rows"][0]["line"] == "Opus 5.5 · Best for everyday, complex tasks"
        zephyr = got["rows"][1]
        assert zephyr["model"] == "anthropic/claude-zephyr-9" and not zephyr["off"], got
        assert [r["id"] for r in got["rows"] if r["on"]] == ["haiku"], got
        # Haiku takes no effort from Claude Code: no Effort control.
        assert got["effort"] is None, got
        assert got["source"].startswith("From Claude Code") and not got["stale"]
        for word in ("Haskap runs on", "Change models", "Agent profile", "backup", "Backup", "chain"):
            assert word not in got["text"], (word, got["text"])
        assert not got["change"]
        # No paragraph under the list: not what the model is billed to, not the catalog line.
        for word in ("Uses your", "billed per token", "It plans with", "Haskap’s controls"):
            assert word not in got["text"], (word, got["text"])
        assert not got["billing"], got
        assert 4 <= got["above"] <= 12 and got["left"] >= 0 and got["right"] <= got["width"] + 1, got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"picker-{width}-{scheme}.png")
        _media(page, "light")
        # Choose Zephyr: Haskap's model for new conversations is now Zephyr; the picker says it.
        page.click("[data-part=composer-model-row][data-id=zephyr]")
        page.js("await until(() => !document.querySelector('[data-part=composer-model-menu]')"
                " && /Zephyr 9/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert ap.get("spec").primary == {"route": "claude-code", "model": "anthropic/claude-zephyr-9"}
        again = _open(page)
        assert [r["id"] for r in again["rows"] if r["on"]] == ["zephyr"], again
        # Zephyr takes low and high: Effort is at the bottom, with the client's default first.
        assert again["effort"] == ["", "low", "high"], again
        # Effort is the last thing in the pop-up: nothing under it.
        assert again["last"] == "cmp-mm-effort" and not again["billing"], again
        if width == 1440:
            for scheme in ("light", "dark"):
                _media(page, scheme)
                _shot(page, f"picker-effort-{width}-{scheme}.png")
            _media(page, "light")
        page.click("[data-part=composer-effort] [data-effort=high]")
        page.js("await until(() => /Zephyr 9 · high/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        # The list was read from Claude Code once (cached), however often the picker opened.
        assert len(plan["asked"]) == 1
        assert not page.errors, page.errors
    finally:
        page.close()


# In a conversation, choosing a model moves this conversation to it (and its effort), and
# Haskap's model for new ones with it.
def test_choosing_in_a_conversation_moves_it(plan, tmp_path, monkeypatch):
    planner_standin.install(monkeypatch)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, plan, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Check for secrets', connection: '"
                      + planner_standin.CONNECTION + "'}); location.hash = '#planner/' + r.id;"
                      " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")
        got = _open(page)
        assert [r["id"] for r in got["rows"] if r["on"]] == ["haiku"], got
        page.click("[data-part=composer-model-row][data-id=sonnet]")
        page.js("await until(() => /Sonnet 5.5/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        page.click("#box [data-part=composer-model]")
        page.js(MENU)
        page.click("[data-part=composer-effort] [data-effort=low]")
        v = page.js("await until(() => /· low/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000);"
                    " return await api('/api/agents/c/" + cid + "')")
        assert v["connection"] == "claude-code/claude-sonnet-5-5" and v["effort"] == "low", v
        assert ap.get("spec").primary == {"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}
        assert not page.errors, page.errors
    finally:
        page.close()


# The chip names the model as the client's list does ("Opus 5.5"), the raw id only in its
# tooltip; a kept model the client no longer lists is named by the name kept when it was
# chosen, never by its id.
CHIP = """
const c = await until(() => { const x = document.querySelector('#box [data-part=composer-model]:not([hidden])');
  return x && !/^Model\\b/.test(x.textContent.trim()) && x; }, 30000);
return {text: c.textContent.replace('\u25be', '').trim(), title: c.title}
"""


def test_the_chip_shows_the_client_s_name_and_the_id_only_in_its_tooltip(plan, tmp_path, monkeypatch):
    from harness.ui import model_picker

    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}, [])
    client_models.listing("claude-code")
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, plan, "/")
        got = page.js(CHIP)
        assert got == {"text": "Opus 5.5", "title": "claude-opus-5-5"}, got
        # Choose Zephyr (its name is kept), then the client stops listing it.
        page.click("#box [data-part=composer-model]")
        page.js(MENU)
        page.click("[data-part=composer-model-row][data-id=zephyr]")
        page.js("await until(() => /Zephyr 9/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert ap.get("spec").primary["model"] == "anthropic/claude-zephyr-9"
        monkeypatch.setattr(claude_code, "supported_models",
                            lambda timeout=90: {"models": [dict(m) for m in MODELS if m["value"] != "zephyr"],
                                                "subscription": "Claude Max"})
        assert "zephyr" not in [r["id"] for r in client_models.listing("claude-code", refresh=True)["models"]]
        cur = model_picker.models(cached=True)["current"]
        assert cur["model"] == "anthropic/claude-zephyr-9" and cur["name"] == "Zephyr 9", cur
        signin.open_signed_in(page, plan, "/")
        got = page.js(CHIP)
        assert got == {"text": "Zephyr 9", "title": "claude-zephyr-9"}, got
        assert "claude-" not in got["text"]
        assert not page.errors, page.errors
    finally:
        page.close()


# When Claude Code cannot be asked, the picker shows the last list it gave, "as of" its time.
def test_the_last_list_as_of_its_time(plan, tmp_path, monkeypatch):
    client_models.listing("claude-code")
    monkeypatch.setattr(client_models, "TTL_S", 0)

    def gone(timeout=90):
        raise claude_code.Unavailable("Claude Code is offline")

    monkeypatch.setattr(claude_code, "supported_models", gone)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, plan, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")
        got = _open(page)
        assert got["stale"] and ", as of " in got["source"] and "read the models right now" in got["source"], got
        # The client's own error is never shown as text.
        assert "offline" not in got["text"], got
        assert [r["id"] for r in got["rows"]] == ["default", "zephyr", "sonnet", "haiku"]
        _shot(page, "picker-as-of-1440-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# The page cannot read the list at all (a server without this request, or one that does not
# answer): a plain line and Try again, never the raw error; Try again reads it once it answers.
# A choice the server does not take is said plainly too.
def test_a_list_that_cannot_be_read_is_said_plainly_with_try_again(plan, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, plan, "/")
        page.js("await until(() => document.getElementById('box').haskapComposer, 30000);"
                " window.__realApi = api; api = async (p, o) => /^\\/api\\/composer\\//.test(p)"
                " ? {error: 'no such endpoint'} : window.__realApi(p, o); return 1")
        page.click("#box [data-part=composer-model]")
        got = page.js("""const m = await until(() => document.querySelector('[data-part=composer-model-failed]')
              && document.querySelector('[data-part=composer-model-menu]'), 15000);
            return {text: m.innerText, retry: !!m.querySelector('[data-part=composer-model-retry]')}""")
        assert "Couldn’t read the models right now." in got["text"] and got["retry"], got
        assert "no such endpoint" not in got["text"] and "Reading the models" not in got["text"], got
        _shot(page, "picker-failed-1440-light.png")
        page.js("api = window.__realApi; return 1")
        page.click("[data-part=composer-model-retry]")
        again = page.js(MENU)
        assert [r["id"] for r in again["rows"]] == ["default", "zephyr", "sonnet", "haiku"], again
        # A choice the server does not answer properly: said plainly, the raw error never shown.
        page.js("window.__realApi = api; api = async (p, o) => /^\\/api\\/composer\\/model$/.test(p)"
                " ? {error: 'no such endpoint'} : window.__realApi(p, o); return 1")
        page.click("[data-part=composer-model-row][data-id=sonnet]")
        said = page.js("""const s = await until(() => { const x = document.querySelector('[data-part=composer-model-menu] .cmp-mm-said');
              return x && x.textContent && x; }, 15000); return document.querySelector('[data-part=composer-model-menu]').innerText""")
        assert "Couldn’t change the model right now. Try again." in said and "no such endpoint" not in said, said
        assert ap.get("spec").primary["model"] == "anthropic/claude-haiku-5-5"
        assert not page.errors, page.errors
    finally:
        page.close()
