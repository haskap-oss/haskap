# tests/ui/test_model_picker.py
# Purpose: The composer's model picker on the real page: one searchable list, one section per
#   connected connection. A stand-in world with six connections at once (Claude Pro, ChatGPT Pro,
#   Kimi Code · Allegretto, GLM Coding Max, GitHub Copilot Pro+, OpenRouter) and many models:
#   focus in the search on open, the sections in order (plans, then "Pay per use" and the keys),
#   only the section holding the model in use open at first, the model in use ticked and first in
#   it, no Recent list, the person's folds kept, each model once (the client's default marked on
#   its own row), a blocked model dimmed with a short tag and its reason in its title and Help, a
#   Claude plan at its usage limit still listed with the reason and its reset time, OpenRouter's
#   whole list drawn small (Suggested, then a folded group per maker), search across every model
#   (flat, tagged with the connection, best first, capped with "Refine your search"), stars, an
#   unknown tier title-cased, an unnamed ChatGPT plan's "Which ChatGPT plan?" link, Effort as one
#   segmented control whose choice reads in every built-in theme, light and dark, the keyboard
#   (arrows, Enter, typing into search, Escape clearing then closing), the chip ("Opus 5.5 ·
#   default": model and effort, never the plan) and no sideways scroll at 1280 and 390 (a sheet
#   along the bottom on a phone when it does not fit). Also: choosing in a conversation moves it,
#   the chip's kept name, the last list "as of" its time, a list that cannot be read.
#   Screenshots with HASKAP_TEST_SHOTS.
# Used by: pytest browser runs; no model or provider is contacted (Claude Code, every client's
#   list and Haskap's sessions are stand-ins).

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest

from harness import providers
from harness.haskap_agents import hosting
from harness.providers import (
    accounts,
    availability,
    client_models,
    models_dev,
    plan_names,
)
from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from harness.subscription import claude_code, claude_runtime
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_theme_styles_ui import BUILTIN, _contrast

SHOTS = shots_folder("model-picker")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
# What the stand-in Claude Code answers initialize with: its default row stands for Opus 5.5,
# which it also lists as "Opus"; Zephyr is a model models.yaml never heard of.
MODELS = [
    {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)",
     "description": "Opus 5.5 · Best for everyday, complex tasks", "supportsEffort": True,
     "supportedEffortLevels": EFFORTS},
    {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus",
     "description": "Opus 5.5 · Best for everyday, complex tasks", "supportsEffort": True,
     "supportedEffortLevels": EFFORTS},
    {"value": "zephyr", "resolvedModel": "claude-zephyr-9", "displayName": "Zephyr",
     "description": "Zephyr 9 · A new model Haskap has no notes on", "supportsEffort": True,
     "supportedEffortLevels": ["low", "high"]},
    {"value": "sonnet", "resolvedModel": "claude-sonnet-5-5", "displayName": "Sonnet",
     "description": "Sonnet 5.5 · Efficient for routine tasks", "supportsEffort": True,
     "supportedEffortLevels": EFFORTS},
    {"value": "haiku", "resolvedModel": "claude-haiku-5-5", "displayName": "Haiku",
     "description": "Haiku 5.5 · Fastest for quick answers"},
]
FABLE = {"value": "claude-fable-5-1[1m]", "resolvedModel": "claude-fable-5-1", "displayName": "Fable",
         "description": "Fable 5.1 · Most capable for your hardest and longest-running tasks",
         "supportsEffort": True, "supportedEffortLevels": EFFORTS}
SNAPSHOT = {"fetched": "2026-11-18", "providers": {"anthropic": {"models": {"claude-zephyr-9": {
    "name": "Claude Zephyr 9", "tool_call": True, "input": ["text", "image"],
    "limit": {"context": 1000000, "output": 128000}, "cost": {"input": 4, "output": 20}}}}}}
# Fable on Claude Pro, which pays for it with usage credits (availability.of's own reason; Max and
# Ultra include it, claude_runtime.FABLE_INCLUDED).
CREDITS = ("Your Claude plan (Pro) pays for this model with usage credits, and Claude Code would "
           "spend them without asking, so Haskap does not use it there; Max and Ultra include it.")


# A row of a stand-in client's list.
def _row(route, mid, name, line="", default=False, efforts=(), default_effort=""):
    serves = providers.adapter(route).serves
    return {"id": mid, "model": f"{serves}/{mid}", "name": name, "description": line,
            "default": default, "efforts": list(efforts), "default_effort": default_effort}


CODEX = ["low", "medium", "high", "xhigh", "max", "ultra"]
LISTS = {
    "chatgpt": [_row("chatgpt", "gpt-6.1-sol", "GPT-6.1-Sol", "Latest workhorse model for coding and everyday work.",
                     True, CODEX, "low"),
                _row("chatgpt", "gpt-6-astra", "GPT-6-Astra", "Frontier intelligence for the most demanding work.",
                     False, CODEX, "low"),
                _row("chatgpt", "gpt-6-sol", "GPT-6-Sol", "Previous generation workhorse model.", False, CODEX, "low"),
                _row("chatgpt", "gpt-6-luna", "GPT-6-Luna", "Fast and affordable model for easier tasks.", False, CODEX, "low"),
                _row("chatgpt", "gpt-5.6-sol", "GPT-5.6-Sol", "Older generation workhorse model.", False, CODEX, "low"),
                _row("chatgpt", "gpt-5.6-terra", "GPT-5.6-Terra", "Older balanced model for straightforward work.",
                     False, CODEX, "low"),
                _row("chatgpt", "gpt-5.6-luna", "GPT-5.6-Luna", "Older fast and efficient model.", False, CODEX, "low"),
                _row("chatgpt", "gpt-5.5", "GPT-5.5", "Legacy coding model.", False, CODEX, "low")],
    "kimi-code": [_row("kimi-code", "kimi-for-coding", "Kimi for Coding", "Kimi's coding model"),
                  _row("kimi-code", "kimi-for-coding-highspeed", "Kimi for Coding HighSpeed", "Faster output"),
                  _row("kimi-code", "k3", "Kimi K3", "Long context, 1M on Pro and Allegretto")],
    "glm-coding": [_row("glm-coding", "glm-5.3", "GLM-5.3", "Z.ai's flagship coding model"),
                   _row("glm-coding", "glm-5.3-flash", "GLM-5.3 Flash", "Fast and light")],
    "copilot": [_row("copilot", m, n, v) for m, n, v in [
        ("claude-opus-5.5", "Claude Opus 5.5", "Anthropic"), ("claude-sonnet-5.5", "Claude Sonnet 5.5", "Anthropic"),
        ("claude-haiku-5.5", "Claude Haiku 5.5", "Anthropic"), ("gpt-6.1", "GPT-6.1", "OpenAI"),
        ("gpt-6.1-mini", "GPT-6.1 mini", "OpenAI"), ("gpt-6-codex", "GPT-6 Codex", "OpenAI"),
        ("gemini-3.5-pro", "Gemini 3.5 Pro", "Google"), ("gemini-3.5-flash", "Gemini 3.5 Flash", "Google"),
        ("grok-5-code", "Grok 5 Code", "xAI"), ("o9", "o9", "OpenAI")]],
    "openrouter": [_row("openrouter", f"{v}/{m}", n, d) for v, m, n, d in [
        ("anthropic", "claude-opus-5.5", "Anthropic: Claude Opus 5.5", "Anthropic's most capable everyday model"),
        ("anthropic", "claude-sonnet-5.5", "Anthropic: Claude Sonnet 5.5", "Balanced speed and intelligence"),
        ("anthropic", "claude-haiku-5.5", "Anthropic: Claude Haiku 5.5", "Fast and inexpensive"),
        ("openai", "gpt-6.1", "OpenAI: GPT-6.1", "OpenAI's flagship"),
        ("openai", "gpt-6.1-mini", "OpenAI: GPT-6.1 mini", "Small and fast"),
        ("google", "gemini-3.5-pro", "Google: Gemini 3.5 Pro", "Long-context multimodal"),
        ("google", "gemini-3.5-flash", "Google: Gemini 3.5 Flash", "Fast multimodal"),
        ("z-ai", "glm-5.3", "Z.ai: GLM 5.3", "Open-weight coding model"),
        ("moonshotai", "kimi-k3", "MoonshotAI: Kimi K3", "Long-context agentic model"),
        ("deepseek", "deepseek-v4", "DeepSeek: DeepSeek V4", "Open-weight reasoning model"),
        ("qwen", "qwen-4-coder", "Qwen: Qwen 4 Coder", "Open-weight coding model"),
        ("mistralai", "devstral-3", "Mistral: Devstral 3", "Agentic coding"),
        ("x-ai", "grok-5", "xAI: Grok 5", "Frontier reasoning"),
        ("meta-llama", "llama-5-maverick", "Meta: Llama 5 Maverick", "Open-weight generalist"),
    ] + [("vendor", f"model-{i}", f"Vendor: Model {i}", "A stand-in model") for i in range(1, 27)]],
}
# The plan each stand-in client reports (plan_names.facts): Claude Pro, where Fable is blocked.
FACTS = {"claude-code": {"tier": "pro", "plan_tier": "pro"}, "chatgpt": {"tier": "pro"},
         "kimi-code": {"tier": "Allegretto"}, "glm-coding": {"tier": "max"},
         "copilot": {"plan": "individual", "sku": "plus_monthly_subscriber_quota"}}
SIX = ["claude-code", "chatgpt", "kimi-code", "glm-coding", "copilot", "openrouter"]
NAMES = ["Claude Pro", "ChatGPT Pro (200)", "Kimi Code · Allegretto", "GLM Coding Max",
         "GitHub Copilot Pro+", "OpenRouter"]


# The world with the Claude plan connected and its Claude Code a stand-in that lists MODELS
# (counting how often it was asked); Haskap's model saved as Haiku on it.
@pytest.fixture
def plan(world, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(claude_code, "supported_models",
                        lambda timeout=90: asked.append(1) or {"models": [dict(m) for m in MODELS],
                                                                "subscription": "Claude Max"})
    monkeypatch.setattr(claude_code, "auth_status", lambda: {"loggedIn": True, "planTier": "max_20x"})
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    real = accounts.routes

    def routes(*a, **k):
        out = real(*a, **k)
        for rid in out:
            # The Claude plan only: the world's saved keys are left unconnected here.
            if rid != "claude-code":
                out[rid] = accounts.Route(out[rid].adapter, False, True, "not_connected")
        out["claude-code"] = accounts.Route(providers.adapter("claude-code"), True, True, "ready")
        return out

    monkeypatch.setattr(accounts, "routes", routes)
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}, [])
    return {**world, "asked": asked}


# The routes the six-connection world has: each of SIX ready (or as `state` says for one), every
# other connection not connected.
def _six_routes(monkeypatch, state=None):
    real = accounts.routes

    def routes(*a, **k):
        out = real(*a, **k)
        for rid in out:
            out[rid] = (accounts.Route(providers.adapter(rid), True, True, "ready") if rid in SIX
                        else accounts.Route(out[rid].adapter, False, True, "not_connected"))
        for rid in SIX:
            out.setdefault(rid, accounts.Route(providers.adapter(rid), True, True, "ready"))
        for rid, r in (state or {}).items():
            out[rid] = r()
        return out

    monkeypatch.setattr(accounts, "routes", routes)


# Six connections at once, each client's list a stand-in (Claude Code's initialize, the others'
# lists kept as just read), each plan as its client reports it, the Claude plan Pro, so Fable is
# blocked by availability's own rule (Pro pays for it with usage credits); Haskap's model Opus 5.5
# on Claude, and three models chosen before (no longer shown: there is no Recent list).
@pytest.fixture
def six(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(claude_code, "supported_models",
                        lambda timeout=90: {"models": [dict(m) for m in MODELS[:2] + [FABLE] + MODELS[2:]],
                                            "subscription": "Claude Pro"})
    monkeypatch.setattr(claude_code, "auth_status", lambda: {"loggedIn": True, "planTier": "pro"})
    monkeypatch.setattr(claude_runtime, "_claude_tier", lambda: "pro")
    monkeypatch.setattr(models_dev, "snapshot", lambda: SNAPSHOT)
    monkeypatch.setattr(plan_names, "facts", lambda rid: dict(FACTS.get(rid, {})))
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    _six_routes(monkeypatch)
    real_of = availability.of

    def of(selection, needs=("tool_calls",), *, profile="", rts=None):
        if selection.get("route") == "claude-code":
            return real_of(selection, needs, profile=profile, rts=rts)
        return availability._result(True)

    monkeypatch.setattr(availability, "of", of)
    for rid, rows in LISTS.items():
        client_models.note(rid, rows)
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}, [])
    for route, model, name in (("copilot", "copilot/o9", "o9"), ("kimi-code", "kimi-code/k3", "Kimi K3"),
                               ("glm-coding", "glm-coding/glm-5.3", "GLM-5.3"),
                               ("chatgpt", "openai/gpt-6-astra", "GPT-6-Astra"),
                               ("claude-code", "anthropic/claude-opus-5-5", "Opus 5.5")):
        client_models.keep_name(route, model, name)
    return world


# The six, with OpenRouter's list its whole published one (config/openrouter-prices.json: every
# model that answers in text, hundreds of them), as its key's own list would be.
@pytest.fixture
def full(six):
    rows = client_models.pinned_list("openrouter")["models"]
    assert len(rows) > 400
    client_models.note("openrouter", rows)
    return {**six, "openrouter": rows}


# The picker's pop-up as shown.
MENU = """
const m = await until(() => { const x = document.querySelector('[data-part=composer-model-menu]');
  return x && x.dataset.ready === 'true' && x.querySelector('[data-part=composer-model-section-head], [data-part=composer-model-row]') && x; }, 20000);
await new Promise(r => setTimeout(r, 200));
const row = o => ({id: o.dataset.id, model: o.dataset.model, route: o.dataset.route,
  name: o.querySelector('.cmp-mm-name').textContent, line: (o.querySelector('.cmp-mm-desc') || {}).textContent || '',
  conn: (o.querySelector('[data-part=composer-model-conn]') || {}).textContent || '',
  on: o.getAttribute('aria-selected') === 'true', off: o.getAttribute('aria-disabled') === 'true',
  def: !!o.querySelector('[data-part=composer-model-default]'),
  tag: (o.querySelector('[data-part=composer-model-tag]') || {}).textContent || '', title: o.title,
  star: o.parentElement.querySelector('[data-part=composer-model-star]').getAttribute('aria-pressed') === 'true',
  active: o.dataset.active === 'true', text: o.innerText});
const secs = [...m.querySelectorAll('[data-part=composer-model-section]')].map(s => {
  const h = s.querySelector('[data-part=composer-model-section-head]');
  return {route: s.dataset.route, name: s.querySelector('[data-part=composer-model-plan]').textContent,
    state: (h.querySelector('[data-part=composer-model-state]') || {}).textContent || '', title: h.title,
    open: h.getAttribute('aria-expanded') === 'true', count: h.querySelector('.cmp-mm-count').textContent,
    suggested: !!s.querySelector('[data-part=composer-model-suggested]'),
    makers: [...s.querySelectorAll('[data-part=composer-model-maker]')].map(g => {
      const gh = g.querySelector('[data-part=composer-model-maker-head]');
      return {maker: g.dataset.maker, open: gh.getAttribute('aria-expanded') === 'true',
        count: gh.querySelector('.cmp-mm-count').textContent, rows: g.querySelectorAll('[data-part=composer-model-row]').length}; }),
    rows: [...s.querySelectorAll('[data-part=composer-model-row]')].map(row)}; });
const res = m.querySelector('[data-part=composer-model-results]');
const eff = m.querySelector('[data-part=composer-effort]');
const sc = m.querySelector('.cmp-mm-scroll'), se = m.querySelector('[data-part=composer-model-search]');
const r = m.getBoundingClientRect(), b = document.getElementById('box').getBoundingClientRect();
return {label: m.getAttribute('aria-label'), secs, recent: !!m.querySelector('[data-part=composer-model-recent]') || /\\bRecent\\b/.test(m.innerText),
  rows: [...m.querySelectorAll('[data-part=composer-model-section] [data-part=composer-model-row]')].map(row),
  results: res ? [...res.querySelectorAll('[data-part=composer-model-row]')].map(row) : [],
  more: (m.querySelector('[data-part=composer-model-more]') || {}).textContent || '',
  dividers: [...m.querySelectorAll('[data-part=composer-model-divider]')].map(d => [d.textContent,
    (d.nextElementSibling || {dataset: {}}).dataset.route]),
  effort: eff ? [...eff.querySelectorAll('[data-effort]')].map(x => x.dataset.effort) : null,
  effortOn: eff ? (eff.querySelector('[aria-pressed=true]') || {}).dataset.effort : null,
  help: (m.querySelector('[data-part=composer-model-help]') || {}).textContent || '',
  text: m.innerText, tabs: !!m.querySelector('.cmp-mm-route, .cmp-mm-routes, [role=tab]'),
  numbers: !!m.querySelector('.cmp-mm-n'), focus: document.activeElement === se,
  search: se.value, searchTop: se.getBoundingClientRect().top - r.top,
  sheet: m.dataset.sheet === 'true',
  scrolls: sc ? sc.scrollHeight > sc.clientHeight : false, sideScroll: sc ? sc.scrollWidth > sc.clientWidth + 1 : false,
  pageSide: document.documentElement.scrollWidth > innerWidth + 1,
  above: b.top - r.bottom, left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: innerWidth, height: innerHeight,
  footBottom: eff ? eff.getBoundingClientRect().bottom : null, searchBox: se.getBoundingClientRect().top,
  chip: document.querySelector('[data-part=composer-model]').textContent.replace('\\u25be', '').trim(),
  chipTitle: document.querySelector('[data-part=composer-model]').title}
"""


def _open(page):
    page.js("await until(() => document.querySelector('#box [data-part=composer-model]:not([hidden])'), 30000); return 1")
    page.click("#box [data-part=composer-model]")
    # What is typed next goes to its search, which has the focus once it is open.
    page.js("await until(() => document.activeElement && document.activeElement.dataset.part === 'composer-model-search', 20000); return 1")
    return page.js(MENU)


def _closed(page):
    page.js("await until(() => !document.querySelector('[data-part=composer-model-menu]'), 15000); return 1")


def _media(page, scheme):
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# A key that types a character, delivered as the keyboard delivers it, to whatever has focus.
def _key(page, ch):
    page.call("Input.dispatchKeyEvent", type="keyDown", key=ch, text=ch)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=ch)


# The mouse moved over the middle of the element `selector` names.
def _hover(page, selector):
    at = page.js(f"const e = document.querySelector({json.dumps(selector)}); e.scrollIntoView({{block: 'nearest'}});"
                 " const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]")
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=at[0], y=at[1])


def _search(page, text):
    page.js("const s = document.querySelector('[data-part=composer-model-search]'); s.value = ''; s.dispatchEvent(new Event('input')); s.focus(); return 1")
    page.type(text)
    return page.js(MENU)


def _start(page, w):
    signin.open_signed_in(page, w, "/")
    page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")


def _head(route):
    return f"[data-part=composer-model-section][data-route='{route}'] [data-part=composer-model-section-head]"


# Six connections in one list: focus in the search, one section per plan under its proper name,
# in order, plans first and "Pay per use" before the key; no Recent, no tabs and no numbers; only
# Claude's section (holding the model in use) open, Opus ticked and first in it; each model once
# (Opus marked Default on its own row, no "Default (recommended)"); Fable dimmed with a short tag,
# its reason in its title and in Help, and not chosen when clicked; the chip names the model and
# its effort, never the plan ("Opus 5.5 · Default"), its tooltip the plan's full name; it fits at
# 390 with no sideways scroll. No Max plan is ever drawn with Fable blocked.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_six_connections_are_one_list_grouped_by_plan(six, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, six)
        page.js("await until(() => /Opus 5\\.5/.test(document.querySelector('#box [data-part=composer-model]').textContent), 20000); return 1")
        got = _open(page)
        assert got["label"] == "Select a model" and got["focus"], got
        assert [s["route"] for s in got["secs"]] == SIX and [s["name"] for s in got["secs"]] == NAMES, got["secs"]
        assert got["dividers"] == [["Pay per use", "openrouter"]], got["dividers"]
        assert not got["tabs"] and not got["numbers"] and not got["recent"], got
        # Only the section holding the model in use is open at first.
        assert [s["route"] for s in got["secs"] if s["open"]] == ["claude-code"], got["secs"]
        assert all(not s["rows"] for s in got["secs"][1:]), got["secs"]
        claude = got["secs"][0]
        assert [r["name"] for r in claude["rows"]] == [
            "Opus 5.5", "Fable 5.1", "Zephyr 9", "Sonnet 5.5", "Haiku 5.5"], claude
        opus = claude["rows"][0]
        assert opus["def"] and opus["on"] and opus["line"] == "Best for everyday, complex tasks", opus
        assert [s["count"] for s in got["secs"]] == ["5", "8", "3", "2", "10", "40"], got["secs"]
        assert "Default (recommended)" not in got["text"] and "Opus Opus" not in got["text"]
        fable = claude["rows"][1]
        assert fable["off"] and fable["tag"] == "Needs usage credits" and fable["title"] == CREDITS, fable
        assert CREDITS not in fable["text"], "the reason is in the title, never a paragraph in the row"
        assert "Fable 5.1" in got["help"] and CREDITS in page.js(
            "return document.querySelector('[data-part=composer-model-help] ul').textContent")
        assert got["effort"] == [""] + EFFORTS and got["effortOn"] == "", got
        assert not got["sideScroll"] and not got["pageSide"], got
        assert got["chip"] == "Opus 5.5 · Default" and got["chipTitle"] == "Claude Pro · claude-opus-5-5", got
        assert got["left"] >= 0 and got["right"] <= got["width"] + 1 and got["top"] >= 0, got
        assert got["bottom"] <= got["height"] + 1, got
        # A raw lowercase plan word is never shown.
        for raw in ("max_20x", "individual", "plus_monthly", " max ", "allegretto"):
            assert raw not in got["text"], raw
        assert not [s["name"] for s in got["secs"] if s["name"].startswith("Claude Max") and any(
            r["tag"] == "Needs usage credits" for r in s["rows"])], "Max includes Fable"
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"default-{width}-{scheme}.png")
        _media(page, "light")
        # Fable cannot be chosen: a click changes nothing and leaves the picker open.
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id='claude-fable-5-1[1m]']")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        assert page.js("return !!document.querySelector('[data-part=composer-model-menu]')")
        assert ap.get("spec").primary["model"] == "anthropic/claude-opus-5-5"
        assert not page.errors, page.errors
    finally:
        page.close()


# The owner's case: the Claude plan at its usage limit while the model in use is on ChatGPT. The
# Claude section is still there, first, folded, its header saying "at its limit · resets <day
# time>"; opened, its last list with every row dimmed, "At its limit", the full reason in each
# title. ChatGPT, holding the model in use, is the one section open, GPT-6-Astra ticked first.
def test_a_claude_plan_at_its_limit_still_shows_its_section(six, tmp_path, monkeypatch):
    client_models.listing("claude-code")
    ap.save("spec", {"route": "chatgpt", "model": "openai/gpt-6-astra"}, [])
    reset = time.time() + 26 * 3600
    st = accounts.limit_state({"at": time.time(), "reset_at": reset})
    limited = lambda: accounts.Route(providers.adapter("claude-code"), True, True, "limited",
                                     accounts.limit_reason(providers.adapter("claude-code"), st), limit=st)
    _six_routes(monkeypatch, {"claude-code": limited})
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        got = _open(page)
        claude, chatgpt = got["secs"][0], got["secs"][1]
        assert claude["route"] == "claude-code" and claude["name"] == "Claude Pro", got["secs"]
        assert re.fullmatch(r"at its limit · resets \d{1,2} [A-Z][a-z]{2} \d\d:\d\d", claude["state"]), claude
        assert "usage limit" in claude["title"] and not claude["open"] and claude["count"] == "5", claude
        assert [s["route"] for s in got["secs"] if s["open"]] == ["chatgpt"], got["secs"]
        assert chatgpt["rows"][0]["name"] == "GPT-6-Astra" and chatgpt["rows"][0]["on"], chatgpt["rows"]
        assert got["chip"].startswith("GPT-6-Astra"), got["chip"]
        page.click(_head("claude-code"))
        got = page.js(MENU)
        claude = got["secs"][0]
        assert claude["open"] and len(claude["rows"]) == 5, claude
        assert all(r["off"] for r in claude["rows"]), [(r["id"], r["tag"], r["title"]) for r in claude["rows"]]
        # (Fable keeps its own reason: Claude Pro pays for it with usage credits.)
        rest = [r for r in claude["rows"] if "fable" not in r["id"]]
        assert len(rest) == 4 and {r["tag"] for r in rest} == {"At its limit"}, [(r["id"], r["tag"]) for r in claude["rows"]]
        assert all("usage limit" in r["title"] for r in rest), [(r["id"], r["title"]) for r in rest]
        # (The reason is in the header; Help does not list every one of its models again.)
        assert "Opus 5.5 (Claude Pro)" not in got["help"], got["help"]
        _shot(page, "at-limit-claude-1440-light.png")
        _media(page, "dark")
        _shot(page, "at-limit-claude-1440-dark.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# OpenRouter's whole list (hundreds of models) stays small: opened, Suggested and one folded group
# per maker, fewer than 30 rows drawn; a maker group opens (its models, newest first) and closes;
# the person's folds are kept for the next time the picker opens.
def test_openrouter_s_whole_list_is_drawn_small(full, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _start(page, full)
        got = _open(page)
        orr = next(s for s in got["secs"] if s["route"] == "openrouter")
        assert not orr["open"] and int(orr["count"]) == len(full["openrouter"]) and not orr["rows"], orr
        page.click(_head("openrouter"))
        got = page.js(MENU)
        orr = next(s for s in got["secs"] if s["route"] == "openrouter")
        assert orr["open"] and orr["suggested"] and 1 <= len(orr["rows"]) <= 6, orr["rows"]
        assert page.js("return document.querySelectorAll('[data-part=composer-model-menu] [data-part=composer-model-row]').length") < 30
        makers = [g["maker"] for g in orr["makers"]]
        assert makers[:7] == ["Anthropic", "OpenAI", "Google", "Qwen", "Meta", "Mistral", "DeepSeek"], makers
        assert not any(g["open"] or g["rows"] for g in orr["makers"]), orr["makers"]
        assert sum(int(g["count"]) for g in orr["makers"]) == len(full["openrouter"]), orr["makers"]
        _shot(page, "openrouter-opened-1280-light.png")
        page.click("[data-part=composer-model-maker][data-maker=Anthropic] [data-part=composer-model-maker-head]")
        got = page.js(MENU)
        orr = next(s for s in got["secs"] if s["route"] == "openrouter")
        anth = next(g for g in orr["makers"] if g["maker"] == "Anthropic")
        assert anth["open"] and anth["rows"] == int(anth["count"]) > 5, anth
        names = page.js("return [...document.querySelectorAll('[data-part=composer-model-maker][data-maker=Anthropic] [data-part=composer-model-row]')].map(o => o.dataset.id)")
        # Newest first: Opus 5.5 before Opus 4.1.
        assert names.index("anthropic/claude-opus-5.5") < names.index("anthropic/claude-opus-4.1"), names
        assert not got["pageSide"] and not got["sideScroll"], got
        _shot(page, "openrouter-maker-group-1280-light.png")
        page.click("[data-part=composer-model-maker][data-maker=Anthropic] [data-part=composer-model-maker-head]")
        got = page.js(MENU)
        orr = next(s for s in got["secs"] if s["route"] == "openrouter")
        assert not next(g for g in orr["makers"] if g["maker"] == "Anthropic")["rows"], orr["makers"]
        # Kept for next time: OpenRouter open, its makers folded, Claude open as it holds the model.
        page.press("Escape")
        _closed(page)
        got = _open(page)
        assert [s["route"] for s in got["secs"] if s["open"]] == ["claude-code", "openrouter"], got["secs"]
        assert not page.errors, page.errors
    finally:
        page.close()


# Search covers every model on every connection, OpenRouter's whole list too: one flat list, each
# row tagged with its connection, best matches first; by a model's name and by its maker; more
# than 50 matches are cut at 50 with "Refine your search"; Escape clears it, then closes.
def test_search_finds_every_model_flat_and_tagged(full, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _start(page, full)
        _open(page)
        got = _search(page, "opus 5.5")
        assert not got["secs"] and got["results"], got
        top = [(r["route"], r["name"]) for r in got["results"][:2]]
        assert ("claude-code", "Opus 5.5") in top, got["results"][:5]
        assert {r["route"] for r in got["results"]} >= {"claude-code", "copilot", "openrouter"}, got["results"]
        orr = [r for r in got["results"] if r["route"] == "openrouter"]
        assert orr and all(r["conn"] == "· OpenRouter" for r in orr), orr
        assert got["results"][0]["active"], got["results"][0]
        # By a name only OpenRouter's whole list has, and by maker and name.
        got = _search(page, "deepseek v4 pro")
        assert got["results"][0]["id"] == "deepseek/deepseek-v4-pro" and got["results"][0]["conn"] == "· OpenRouter", got["results"][:3]
        got = _search(page, "mistral devstral")
        assert got["results"] and all(r["route"] == "openrouter" and "devstral" in r["id"] for r in got["results"]), got["results"]
        _shot(page, "search-results-1280-light.png")
        got = _search(page, "openai")
        assert len(got["results"]) == 50 and "Refine your search" in got["more"], (len(got["results"]), got["more"])
        assert not got["pageSide"] and not got["sideScroll"], got
        page.press("Escape")
        got = page.js(MENU)
        assert got["search"] == "" and got["secs"] and not got["results"], got
        page.press("Escape")
        _closed(page)
        got = _open(page)
        page.type("zzzq")
        got = page.js(MENU.replace("x.querySelector('[data-part=composer-model-section-head], [data-part=composer-model-row]')",
                                   "x.querySelector('[data-part=composer-model-empty]')"))
        assert "No models match" in got["text"] and not got["results"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# A section folds and opens from its header, kept so the next time; the model in use's section
# opens whatever was left.
def test_sections_fold_and_the_current_one_stays_open(six, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        _open(page)
        page.click(_head("chatgpt"))
        page.click(_head("claude-code"))
        got = page.js(MENU)
        by = {s["route"]: s for s in got["secs"]}
        assert by["chatgpt"]["open"] and len(by["chatgpt"]["rows"]) == 8, by["chatgpt"]
        assert not by["claude-code"]["open"] and not by["claude-code"]["rows"], "the current section folds when asked"
        page.press("Escape")
        _closed(page)
        got = _open(page)
        by = {s["route"]: s for s in got["secs"]}
        assert by["claude-code"]["open"] and by["chatgpt"]["open"] and not by["kimi-code"]["open"], got["secs"]
        assert not page.errors, page.errors
    finally:
        page.close()


# A star on each row, shown on hover or when the arrows are on it: starred, the model sits at the
# top of its section (kept by Haskap, so the next time too); unstarred, back in its place.
def test_a_star_pins_a_model_to_the_top_of_its_section(six, tmp_path):
    from harness.ui import model_picker

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        _open(page)
        page.click(_head("chatgpt"))
        last = "[data-part=composer-model-section][data-route=chatgpt] [data-part=composer-model-row][data-id='gpt-5.5']"
        star = last + " + [data-part=composer-model-star]"
        op = lambda: page.js(f"return getComputedStyle(document.querySelector({json.dumps(star)})).opacity")
        page.call("Input.dispatchMouseEvent", type="mouseMoved", x=1, y=1)
        assert op() == "0", "the star shows on hover only"
        _hover(page, last)
        assert op() == "1"
        page.click(star)
        page.js("await until(() => document.querySelector(\"[data-part=composer-model-section][data-route=chatgpt] [data-part=composer-model-row]\").dataset.id === 'gpt-5.5', 10000); return 1")
        got = page.js(MENU)
        gpt = next(s for s in got["secs"] if s["route"] == "chatgpt")
        assert [r["id"] for r in gpt["rows"]][:2] == ["gpt-5.5", "gpt-6.1-sol"] and gpt["rows"][0]["star"], gpt["rows"]
        page.js("await until(async () => (await api('/api/composer/models?cached=1')).pins.length === 1, 10000); return 1")
        assert model_picker.pins() == [{"route": "chatgpt", "model": "openai/gpt-5.5"}]
        _shot(page, "starred-1440-light.png")
        page.press("Escape")
        _closed(page)
        got = _open(page)
        gpt = next(s for s in got["secs"] if s["route"] == "chatgpt")
        assert gpt["rows"][0]["id"] == "gpt-5.5" and gpt["rows"][0]["star"], gpt["rows"]
        page.click("[data-part=composer-model-section][data-route=chatgpt] [data-part=composer-model-row][data-id='gpt-5.5'] + [data-part=composer-model-star]")
        page.js("await until(() => document.querySelector(\"[data-part=composer-model-section][data-route=chatgpt] [data-part=composer-model-row]\").dataset.id === 'gpt-6.1-sol', 10000); return 1")
        page.js("await until(async () => (await api('/api/composer/models?cached=1')).pins.length === 0, 10000); return 1")
        got = page.js(MENU)
        gpt = next(s for s in got["secs"] if s["route"] == "chatgpt")
        assert gpt["rows"][-1]["id"] == "gpt-5.5" and not gpt["rows"][-1]["star"], gpt["rows"]
        assert model_picker.pins() == []
        assert not page.errors, page.errors
    finally:
        page.close()


# The keyboard: the arrows move over the models that can be chosen (Fable skipped), Enter picks,
# a character typed with a row focused lands in the search, Escape clears it, then closes.
def test_the_keyboard_moves_picks_types_and_closes(six, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        got = _open(page)
        assert [r["name"] for r in got["rows"] if r["active"]] == ["Opus 5.5"], got["rows"]
        page.press("ArrowDown")
        got = page.js(MENU)
        assert [r["name"] for r in got["rows"] if r["active"]] == ["Zephyr 9"] and got["focus"], got
        page.press("ArrowDown")
        page.press("ArrowUp")
        page.press("ArrowDown")
        got = page.js(MENU)
        assert [r["name"] for r in got["rows"] if r["active"]] == ["Sonnet 5.5"], got["rows"]
        page.press("Enter")
        _closed(page)
        page.js("await until(() => /Sonnet 5\\.5/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert ap.get("spec").primary == {"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}
        got = _open(page)
        # Sonnet, now in use, is ticked and first in its section; no Recent list.
        claude = got["secs"][0]
        assert claude["rows"][0]["name"] == "Sonnet 5.5" and claude["rows"][0]["on"] and not got["recent"], claude["rows"]
        # Focus on a row, then typing goes into the search.
        page.js("document.querySelector('[data-part=composer-model-section][data-route=claude-code] [data-part=composer-model-row]').focus(); return 1")
        _key(page, "k")
        _key(page, "3")
        got = page.js(MENU)
        assert got["search"] == "k3" and got["focus"], got
        assert {r["id"] for r in got["results"]} == {"k3", "moonshotai/kimi-k3"}, got["results"]
        page.press("Escape")
        got = page.js(MENU)
        assert got["search"] == "" and page.js("return !!document.querySelector('[data-part=composer-model-menu]')")
        page.press("Escape")
        _closed(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# A tier string never seen is shown title-cased as it is, and every model on it can be chosen.
def test_an_unknown_tier_is_title_cased(six, tmp_path, monkeypatch):
    monkeypatch.setattr(plan_names, "facts", lambda rid: {**FACTS, "copilot": {
        "plan": "enterprise_gold_2027", "sku": "copilot_mystery_seat"}}.get(rid, {}))
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        _open(page)
        page.click(_head("copilot"))
        got = page.js(MENU)
        cop = next(s for s in got["secs"] if s["route"] == "copilot")
        assert cop["name"] == "GitHub Copilot Enterprise Gold 2027", cop
        assert cop["rows"] and not any(r["off"] for r in cop["rows"]), cop
        assert "enterprise_gold" not in got["text"]
        assert not page.errors, page.errors
    finally:
        page.close()


# A ChatGPT plan nobody has named (its sign-in names none): its section is "ChatGPT" with a small
# "Which ChatGPT plan?" link, the only one in the list; the link closes the picker and opens the
# ChatGPT card with its plan choice focused.
def test_an_unnamed_chatgpt_plan_links_to_the_card_s_plan_choice(six, tmp_path, monkeypatch):
    monkeypatch.setattr(plan_names, "facts", lambda rid: {**FACTS, "chatgpt": {"tier": ""}}.get(rid, {}))
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        got = _open(page)
        assert [s["name"] for s in got["secs"] if s["route"] == "chatgpt"] == ["ChatGPT"], got["secs"]
        links = page.js("""return [...document.querySelectorAll('[data-part=composer-model-plan-choice] a')].map(a =>
          ({route: a.closest('[data-part=composer-model-section]').dataset.route, text: a.textContent,
            href: a.getAttribute('href')}))""")
        assert links == [{"route": "chatgpt", "text": "Which ChatGPT plan?",
                          "href": "#settings/models/chatgpt"}], links
        _shot(page, "unnamed-chatgpt-1440-light.png")
        page.click("[data-part=composer-model-plan-choice] a")
        _closed(page)
        focused = page.js("await until(() => document.activeElement && document.activeElement.id === 'tier-choice-chatgpt', 30000);"
                          " return {hash: location.hash, options: [...document.activeElement.options].map(o => o.value),"
                          " words: [...document.activeElement.options].map(o => o.textContent)}")
        assert focused["hash"] == "#settings/models/chatgpt", focused
        # Every ChatGPT plan, in price order, by the words the server gives (plan_names).
        assert focused["options"] == ["", "free", "go", "plus", "prolite", "pro", "promax", "team",
                                      "enterprise"], focused
        assert focused["words"][1:] == ["Free", "Go ($8)", "Plus ($20)", "Pro $100", "Pro $200",
                                        "Pro $500", "Business", "Enterprise or Edu"], focused
        # Settings asks it first on the ChatGPT row, opened: which plan, and why; its tag says so.
        ask = page.js("""const box = document.getElementById('tier-ask-chatgpt');
          return {text: box ? box.innerText : '', inside: !!box && box.contains(document.activeElement),
                  open: document.querySelector('#route-chatgpt .set-fold-toggle').getAttribute('aria-expanded'),
                  tag: document.querySelector('#route-chatgpt [data-part=settings-tag]').innerText,
                  row: document.getElementById('route-h-chatgpt').innerText}""")
        assert "Which ChatGPT plan are you on?" in ask["text"] and ask["inside"] and ask["open"] == "true", ask
        assert ask["tag"] == "choose your plan" and "plan not reported" in ask["row"], ask
        # Choosing sends the choice (nothing to OpenAI); this stand-in's sign-in has no account to
        # keep it for, and the card says so beside it (test_quota_cards_ui keeps a choice).
        said = page.js("""const s = document.getElementById('tier-choice-chatgpt'); s.value = 'plus';
          s.dispatchEvent(new Event('change'));
          return (await until(() => document.getElementById('msg-chatgpt')?.innerText, 15000))""")
        assert "Connect it first" in said, said
        assert not page.errors, page.errors
    finally:
        page.close()


# One plan: no plan name in the chip; Effort is a segmented control with the client's levels and
# Default selected, only for a model that takes one; choosing sets Haskap's model.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_one_plan_and_effort(plan, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, plan)
        got = _open(page)
        assert [s["name"] for s in got["secs"]] == ["Claude Ultra"] and not got["dividers"], got["secs"]
        # The model in use first, then the client's own order.
        assert [r["id"] for r in got["rows"]] == ["haiku", "opus", "zephyr", "sonnet"], got["rows"]
        assert got["rows"][1]["def"] and got["rows"][1]["name"] == "Opus 5.5"
        zephyr = got["rows"][2]
        assert zephyr["model"] == "anthropic/claude-zephyr-9" and not zephyr["off"], got
        assert [r["id"] for r in got["rows"] if r["on"]] == ["haiku"], got
        # Until Claude Code's own list is read (here, by opening the picker: this world skips the
        # read a sign-in makes), the chip names the model from Haskap's pinned list ("Claude
        # Haiku 5.5"); it then takes the client's name. Read it once that read is in.
        got["chip"], got["chipTitle"] = page.js(
            "const c = await until(() => { const b = document.querySelector('#box [data-part=composer-model]');"
            " return b && b.textContent === 'Haiku 5.5' && b; }, 15000).catch(() => document.querySelector('#box [data-part=composer-model]'));"
            " return [c.textContent, c.title]")
        assert got["chip"] == "Haiku 5.5" and got["chipTitle"] == "Claude Ultra · claude-haiku-5-5", got
        # Haiku takes no effort from Claude Code: no Effort control.
        assert got["effort"] is None, got
        for word in ("Haskap runs on", "Change models", "Agent profile", "backup", "Backup", "chain",
                     "Uses your", "billed per token", "From Claude Code"):
            assert word not in got["text"], (word, got["text"])
        assert got["sheet"] or 4 <= got["above"] <= 12, got
        assert got["left"] >= 0 and got["right"] <= got["width"] + 1 and got["bottom"] <= got["height"] + 1, got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"one-plan-{width}-{scheme}.png")
        _media(page, "light")
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id=zephyr]")
        page.js("await until(() => !document.querySelector('[data-part=composer-model-menu]')"
                " && /Zephyr 9/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert ap.get("spec").primary == {"route": "claude-code", "model": "anthropic/claude-zephyr-9"}
        again = _open(page)
        assert [r["id"] for r in again["rows"] if r["on"]] == ["zephyr"] and again["rows"][0]["id"] == "zephyr", again
        assert again["effort"] == ["", "low", "high"] and again["effortOn"] == "", again
        if width == 1440:
            for scheme in ("light", "dark"):
                _media(page, scheme)
                _shot(page, f"one-plan-effort-{width}-{scheme}.png")
            _media(page, "light")
        page.click("[data-part=composer-effort] [data-effort=high]")
        page.js("await until(() => /Zephyr 9 · High/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert page.js(MENU)["effortOn"] == "high"
        # The list was read from Claude Code once (cached), however often the picker opened.
        assert len(plan["asked"]) == 1
        assert not page.errors, page.errors
    finally:
        page.close()


# Effort's chosen level stands apart from the bar it sits on in every built-in theme, light and
# dark (its own fill and ring in the theme's accent, as the Catalog's filter), and its words read.
EFFORT_PICK = """
  const rgba = s => { const a = s.match(/[\\d.]+/g).map(Number); const k = s.startsWith('color(') ? 255 : 1;
    return [a[0] * k, a[1] * k, a[2] * k, a[3] ?? 1]; };
  const blend = (el) => { let layers = []; for (let e = el; e; e = e.parentElement) layers.unshift(rgba(getComputedStyle(e).backgroundColor));
    const c = layers.reduce((b, f) => [0, 1, 2].map(i => f[i] * f[3] + b[i] * (1 - f[3])), [0, 0, 0]);
    return 'rgb(' + c.map(Math.round).join(', ') + ')'; };
  const on = await until(() => document.querySelector('[data-part=composer-effort] [aria-pressed=true]'), 15000);
  const off = document.querySelector('[data-part=composer-effort] [aria-pressed=false]');
  return {on: blend(on), off: blend(off), ring: getComputedStyle(on).boxShadow, ink: getComputedStyle(on).color};"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_effort_choice_reads_in_every_theme(six, tmp_path, scheme):
    page = Page(tmp_path / "chrome", width=1280, height=900)
    got = {}
    try:
        _media(page, scheme)
        _start(page, six)
        page.js("await until(() => window.HaskapAppearance, 30000); return 1")
        _open(page)
        page.click("[data-part=composer-effort] [data-effort=high]")
        page.js("await until(() => /· High/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        if not page.js("return !!document.querySelector('[data-part=composer-model-menu]')"):
            _open(page)
        for theme in BUILTIN:
            page.js(f"HaskapAppearance.choose({json.dumps(theme)}); await new Promise(r => setTimeout(r, 150)); return 1")
            got[theme] = page.js(EFFORT_PICK)
            if theme in ("graphite", "neon"):
                _shot(page, f"effort-{theme}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    for theme, g in got.items():
        assert _contrast(g["on"], g["off"]) >= 1.15 or "inset" in g["ring"], (theme, scheme, g)
        assert "inset" in g["ring"], (theme, scheme, g)
        assert _contrast(g["ink"], g["on"]) >= 4.5, (theme, scheme, g)


# No sideways scroll at 1280 or 390 with OpenRouter and a maker group open and with search
# results; on a phone where it does not fit above the composer, a sheet along the bottom, its
# search at its top and Effort at its bottom, both in the window, the list scrolling between.
@pytest.mark.parametrize("width,height,sheet", [(1280, 800, False), (390, 844, False), (390, 480, True)])
def test_no_sideways_scroll_and_the_phone_sheet(full, tmp_path, width, height, sheet):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, full)
        got = _open(page)
        # A sheet along the bottom only where the pop-up does not fit above the composer.
        assert got["sheet"] is sheet, got
        if sheet:
            assert got["left"] == 0 and got["right"] == width and abs(got["bottom"] - height) <= 1, got
            _shot(page, "phone-sheet-390-light.png")
            _media(page, "dark")
            _shot(page, "phone-sheet-390-dark.png")
            _media(page, "light")
        page.click(_head("openrouter"))
        page.click("[data-part=composer-model-maker][data-maker=OpenAI] [data-part=composer-model-maker-head]")
        got = page.js(MENU)
        assert not got["pageSide"] and not got["sideScroll"], got
        assert got["left"] >= 0 and got["right"] <= width + 1 and got["top"] >= 0 and got["bottom"] <= height + 1, got
        assert got["scrolls"] and got["searchBox"] >= got["top"] and got["footBottom"] <= got["bottom"] + 1, got
        if width == 390:
            wide = page.js("return [...document.querySelectorAll('[data-part=composer-model-menu] *')].filter(e => e.getClientRects().length"
                           " && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.className).slice(0, 5)")
            assert wide == [], wide
            _shot(page, f"phone-{'sheet' if sheet else 'popup'}-{height}-maker-light.png")
        got = _search(page, "gpt")
        assert not got["pageSide"] and not got["sideScroll"] and got["right"] <= width + 1, got
        if width == 390:
            _shot(page, f"phone-{'sheet' if sheet else 'popup'}-{height}-search-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# On a small phone the menu is a sheet from its first frame when its list is known already, and stays one: the
# fresh list that comes a moment later does not move it under a finger.
def test_a_menu_whose_list_is_known_is_a_sheet_at_once_and_stays_one(full, tmp_path):
    page = Page(tmp_path / "chrome", width=390, height=480)
    try:
        _start(page, full)
        first = page.js("""
await until(() => document.querySelector('#box [data-part=composer-model]:not([hidden])'), 30000);
await HaskapModelPicker.load('');
const real = window.fetch;
window.fetch = async (url, how) => {
  if (String(url).includes('/api/composer/models') && !String(url).includes('cached=1')) await new Promise(r => { window.letItCome = r; });
  return real(url, how); };
document.querySelector('#box [data-part=composer-model]').click();
await new Promise(requestAnimationFrame);
const m = document.querySelector('[data-part=composer-model-menu]');
window.sheets = [m.dataset.sheet];
new MutationObserver(() => sheets.push(m.dataset.sheet)).observe(m, {attributeFilter: ['data-sheet']});
return {sheet: m.dataset.sheet, rows: m.querySelectorAll('[data-part=composer-model-row]').length, held: !!window.letItCome};""")
        assert first["held"] and first["rows"] and first["sheet"] == "true", first
        got = page.js("const old = document.querySelector('[data-part=composer-model-row]'); letItCome();"
                      " await until(() => !old.isConnected, 20000); return sheets.concat("
                      "document.querySelector('[data-part=composer-model-menu]').dataset.sheet)")
        assert set(got) == {"true"}, got
        assert not page.errors, page.errors
    finally:
        page.close()


# In a conversation, choosing a model moves this conversation to it (and its effort), and
# Haskap's model for new ones with it.
def test_choosing_in_a_conversation_moves_it(plan, tmp_path, monkeypatch):
    planner_standin.install(monkeypatch)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, plan)
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Check for secrets', connection: '"
                      + planner_standin.CONNECTION + "'}); location.hash = '#planner/' + r.id;"
                      " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")
        got = _open(page)
        assert [r["id"] for r in got["rows"] if r["on"]] == ["haiku"], got
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id=sonnet]")
        page.js("await until(() => /Sonnet 5.5/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        page.click("#box [data-part=composer-model]")
        page.js(MENU)
        page.click("[data-part=composer-effort] [data-effort=low]")
        v = page.js("await until(() => /· Low/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000);"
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
return {text: c.textContent.replace('▾', '').trim(), title: c.title}
"""


def test_the_chip_shows_the_client_s_name_and_the_id_only_in_its_tooltip(plan, tmp_path, monkeypatch):
    from harness.ui import model_picker

    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}, [])
    client_models.listing("claude-code")
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, plan, "/")
        got = page.js(CHIP)
        assert got == {"text": "Opus 5.5 · Default", "title": "Claude Ultra · claude-opus-5-5"}, got
        # Choose Zephyr (its name is kept), then the client stops listing it.
        page.click("#box [data-part=composer-model]")
        page.js(MENU)
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id=zephyr]")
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
        assert got["text"] == "Zephyr 9" and got["title"].endswith("claude-zephyr-9"), got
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
        _start(page, plan)
        _open(page)
        got = page.js("""const n = await until(() => document.querySelector('[data-part=composer-model-source][data-stale=true]'), 15000);
          return {text: n.textContent, all: document.querySelector('[data-part=composer-model-menu]').innerText,
            rows: [...document.querySelectorAll('[data-part=composer-model-section] [data-part=composer-model-row]')].map(o => o.dataset.id)}""")
        assert got["text"].startswith("Last known list, as of ") and "Try again" in got["text"], got
        # The client's own error is never shown as text.
        assert "offline" not in got["all"], got
        assert got["rows"] == ["haiku", "opus", "zephyr", "sonnet"]
        _shot(page, "as-of-1440-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# The page cannot read the list at all (a server without this request, or one that does not
# answer): a plain line and Try again, never the raw error; Try again reads it once it answers.
# A choice the server does not take is said plainly too.
def test_a_list_that_cannot_be_read_is_said_plainly_with_try_again(plan, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, plan)
        page.js("window.__realApi = api; api = async (p, o) => /^\\/api\\/composer\\//.test(p)"
                " ? {error: 'no such endpoint'} : window.__realApi(p, o); return 1")
        page.click("#box [data-part=composer-model]")
        got = page.js("""const m = await until(() => document.querySelector('[data-part=composer-model-failed]')
              && document.querySelector('[data-part=composer-model-menu]'), 15000);
            return {text: m.innerText, retry: !!m.querySelector('[data-part=composer-model-retry]')}""")
        assert "Couldn’t read the models right now." in got["text"] and got["retry"], got
        assert "no such endpoint" not in got["text"] and "Reading the models" not in got["text"], got
        _shot(page, "failed-1440-light.png")
        page.js("api = window.__realApi; return 1")
        page.click("[data-part=composer-model-retry]")
        again = page.js(MENU)
        assert [r["id"] for r in again["rows"]] == ["haiku", "opus", "zephyr", "sonnet"], again
        # A choice the server does not answer properly: said plainly, the raw error never shown.
        page.js("window.__realApi = api; api = async (p, o) => /^\\/api\\/composer\\/model$/.test(p)"
                " ? {error: 'no such endpoint'} : window.__realApi(p, o); return 1")
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id=sonnet]")
        said = page.js("""const s = await until(() => { const x = document.querySelector('[data-part=composer-model-menu] .cmp-mm-said');
              return x && x.textContent && x; }, 15000); return document.querySelector('[data-part=composer-model-menu]').innerText""")
        assert "Couldn’t change the model right now. Try again." in said and "no such endpoint" not in said, said
        assert ap.get("spec").primary["model"] == "anthropic/claude-haiku-5-5"
        assert not page.errors, page.errors
    finally:
        page.close()


# The owner's own lists (REAL_PICKER names a JSON file of GET /api/composer/models, read from the
# person's Haskap data with HASKAP_REAL_DATA=1 by scripts that ask the clients' read-only lists
# only), drawn by this test server for screenshots: skipped unless named.
REAL = os.environ.get("REAL_PICKER", "")


@pytest.mark.skipif(not REAL, reason="REAL_PICKER names no reading of the owner's lists")
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_the_owner_s_real_plans(plan, tmp_path, monkeypatch, width, height):
    from harness.ui import model_picker

    real = json.loads(Path(REAL).read_text(encoding="utf-8"))
    monkeypatch.setattr(model_picker, "models", lambda *a, **k: real)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, plan)
        got = _open(page)
        assert [s["name"] for s in got["secs"]] == [p["name"] for p in real["plans"]], got["secs"]
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"real-{width}-{scheme}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
