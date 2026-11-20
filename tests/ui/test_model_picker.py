# tests/ui/test_model_picker.py
# Purpose: The composer's model picker on the real page: one searchable list grouped by plan, no
#   tabs. A stand-in world with six connections at once (Claude Pro, ChatGPT Pro, Kimi Code ·
#   Allegretto, GLM Coding Max, GitHub Copilot Pro+, OpenRouter) and many models: focus in the
#   search on open, the search filtering across every plan (by model, plan or provider), Recent
#   (the last three chosen), sections that fold (the model in use's stays open), each model once
#   (the client's default marked on its own row, never a "Default (recommended)" row), no
#   numbering, a blocked model dimmed with a short tag and its reason in its title and Help, an
#   unknown tier title-cased, an unnamed ChatGPT plan's "Which ChatGPT plan?" link to its card's
#   plan choice, Effort as one segmented control, the keyboard (arrows, Enter,
#   typing into search, Escape), the chip ("Opus 5.5 · default": model and effort, never the plan; the plan's full name in its
#   tooltip) and the 390px fit. Also: choosing in a conversation moves it, the chip's kept name,
#   the last list "as of" its time, a list that cannot be read. Screenshots at 1440 and 390,
#   light and dark (HASKAP_TEST_SHOTS).
# Used by: pytest browser runs; no model or provider is contacted (Claude Code, every client's
#   list and Haskap's sessions are stand-ins).

from __future__ import annotations

import json
import os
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


# Six connections at once, each client's list a stand-in (Claude Code's initialize, the others'
# lists kept as just read), each plan as its client reports it, the Claude plan Pro, so Fable is
# blocked by availability's own rule (Pro pays for it with usage credits); Haskap's model Opus 5.5
# on Claude, and three models chosen before (Recent).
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
    real = accounts.routes

    def routes(*a, **k):
        out = real(*a, **k)
        for rid in out:
            # The six only: the world's other saved keys are left unconnected here.
            out[rid] = (accounts.Route(providers.adapter(rid), True, True, "ready") if rid in SIX
                        else accounts.Route(out[rid].adapter, False, True, "not_connected"))
        for rid in SIX:
            out.setdefault(rid, accounts.Route(providers.adapter(rid), True, True, "ready"))
        return out

    monkeypatch.setattr(accounts, "routes", routes)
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


# The picker's pop-up as shown.
MENU = """
const m = await until(() => { const x = document.querySelector('[data-part=composer-model-menu]');
  return x && x.dataset.ready === 'true' && x.querySelector('[data-part=composer-model-row]') && x; }, 20000);
await new Promise(r => setTimeout(r, 200));
const row = o => ({id: o.dataset.id, model: o.dataset.model, route: o.dataset.route,
  name: o.querySelector('.cmp-mm-name').textContent, line: (o.querySelector('.cmp-mm-desc') || {}).textContent || '',
  on: o.getAttribute('aria-selected') === 'true', off: o.getAttribute('aria-disabled') === 'true',
  def: !!o.querySelector('[data-part=composer-model-default]'),
  tag: (o.querySelector('[data-part=composer-model-tag]') || {}).textContent || '', title: o.title,
  active: o.dataset.active === 'true', text: o.innerText});
const secs = [...m.querySelectorAll('[data-part=composer-model-section]')].map(s => {
  const h = s.querySelector('[data-part=composer-model-section-head]');
  return {route: s.dataset.route, name: s.querySelector('[data-part=composer-model-plan]').textContent,
    open: h.getAttribute('aria-expanded') === 'true', count: h.querySelector('.cmp-mm-count').textContent,
    rows: [...s.querySelectorAll('[data-part=composer-model-row]')].map(row)}; });
const rec = m.querySelector('[data-part=composer-model-recent]');
const eff = m.querySelector('[data-part=composer-effort]');
const sc = m.querySelector('.cmp-mm-scroll'), se = m.querySelector('[data-part=composer-model-search]');
const r = m.getBoundingClientRect(), b = document.getElementById('box').getBoundingClientRect();
return {label: m.getAttribute('aria-label'), secs, recent: rec ? [...rec.querySelectorAll('[data-part=composer-model-row]')].map(row) : [],
  rows: [...m.querySelectorAll('[data-part=composer-model-section] [data-part=composer-model-row]')].map(row),
  effort: eff ? [...eff.querySelectorAll('[data-effort]')].map(x => x.dataset.effort) : null,
  effortOn: eff ? (eff.querySelector('[aria-pressed=true]') || {}).dataset.effort : null,
  help: (m.querySelector('[data-part=composer-model-help]') || {}).textContent || '',
  text: m.innerText, tabs: !!m.querySelector('.cmp-mm-route, .cmp-mm-routes, [role=tab]'),
  numbers: !!m.querySelector('.cmp-mm-n'), focus: document.activeElement === se,
  search: se.value, searchTop: se.getBoundingClientRect().top - r.top,
  scrolls: sc ? sc.scrollHeight > sc.clientHeight : false, sideScroll: sc ? sc.scrollWidth > sc.clientWidth + 1 : false,
  pageSide: document.documentElement.scrollWidth > innerWidth + 1,
  above: b.top - r.bottom, left: r.left, right: r.right, top: r.top, width: innerWidth,
  chip: document.querySelector('[data-part=composer-model]').textContent.replace('\\u25be', '').trim(),
  chipTitle: document.querySelector('[data-part=composer-model]').title}
"""


def _open(page):
    page.js("await until(() => document.querySelector('#box [data-part=composer-model]:not([hidden])'), 30000); return 1")
    page.click("#box [data-part=composer-model]")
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


def _start(page, w):
    signin.open_signed_in(page, w, "/")
    page.js("await until(() => document.getElementById('box').haskapComposer, 30000); return 1")


# Six connections in one list: focus in the search, Recent first (the last three chosen), one
# section per plan under its proper name, in order, plans first; no tabs and no numbers; each
# model once (Opus marked Default on its own row, no "Default (recommended)"); Fable dimmed with a
# short tag, its reason in its title and in Help, and not chosen when clicked; the long OpenRouter
# list folded; the list scrolls inside a capped height; the chip names the model and its effort,
# never the plan ("Opus 5.5 · default"), its tooltip the plan's full name;
# it fits at 390 with no sideways scroll. No Max plan is
# ever drawn with Fable blocked: Max and Ultra include it.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_six_connections_are_one_list_grouped_by_plan(six, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _start(page, six)
        page.js("await until(() => /Opus 5\\.5/.test(document.querySelector('#box [data-part=composer-model]').textContent), 20000); return 1")
        got = _open(page)
        assert got["label"] == "Select a model" and got["focus"], got
        assert [s["route"] for s in got["secs"]] == SIX and [s["name"] for s in got["secs"]] == NAMES, got["secs"]
        assert not got["tabs"] and not got["numbers"], got
        # Recent: the three chosen before, newest first; Opus, in use, is ticked in its section only.
        assert [(r["route"], r["name"], r["line"]) for r in got["recent"]] == [
            ("chatgpt", "GPT-6-Astra", "ChatGPT Pro (200)"), ("glm-coding", "GLM-5.3", "GLM Coding Max"),
            ("kimi-code", "Kimi K3", "Kimi Code · Allegretto")], got["recent"]
        claude = got["secs"][0]
        assert claude["open"] and [r["name"] for r in claude["rows"]] == [
            "Opus 5.5", "Fable 5.1", "Zephyr 9", "Sonnet 5.5", "Haiku 5.5"], claude
        opus = claude["rows"][0]
        assert opus["def"] and opus["on"] and opus["line"] == "Best for everyday, complex tasks", opus
        assert [r["name"] for r in got["rows"] if r["def"]] == ["Opus 5.5", "GPT-6.1-Sol"], got["rows"]
        assert "Default (recommended)" not in got["text"] and "Opus Opus" not in got["text"]
        fable = claude["rows"][1]
        assert fable["off"] and fable["tag"] == "Needs usage credits" and fable["title"] == CREDITS, fable
        assert CREDITS not in fable["text"], "the reason is in the title, never a paragraph in the row"
        assert "Fable 5.1" in got["help"] and CREDITS in page.js(
            "return document.querySelector('[data-part=composer-model-help] ul').textContent")
        openrouter = got["secs"][-1]
        assert not openrouter["open"] and openrouter["count"] == "40" and not openrouter["rows"], openrouter
        assert got["effort"] == [""] + EFFORTS and got["effortOn"] == "", got
        assert got["scrolls"] and not got["sideScroll"] and not got["pageSide"], got
        assert got["chip"] == "Opus 5.5 · default" and got["chipTitle"] == "Claude Pro · claude-opus-5-5", got
        assert got["left"] >= 0 and got["right"] <= got["width"] + 1 and got["top"] >= 0, got
        # A raw lowercase plan word is never shown.
        for raw in ("max_20x", "individual", "plus_monthly", " max ", "allegretto"):
            assert raw not in got["text"], raw
        assert not [s["name"] for s in got["secs"] if s["name"].startswith("Claude Max") and any(
            r["tag"] == "Needs usage credits" for r in s["rows"])], "Max includes Fable"
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"six-{width}-{scheme}.png")
        _media(page, "light")
        # Fable cannot be chosen: a click changes nothing and leaves the picker open.
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id='claude-fable-5-1[1m]']")
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        assert page.js("return !!document.querySelector('[data-part=composer-model-menu]')")
        assert ap.get("spec").primary["model"] == "anthropic/claude-opus-5-5"
        assert not page.errors, page.errors
    finally:
        page.close()


# Typing filters every model across every plan, by the model's name, its plan's name or its
# provider; Recent is left out while searching; the first match is the one Enter would pick.
def test_search_filters_across_plans(six, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        _open(page)
        page.type("glm")
        got = page.js(MENU)
        assert got["search"] == "glm" and not got["recent"], got
        assert [(s["route"], [r["id"] for r in s["rows"]]) for s in got["secs"]] == [
            ("glm-coding", ["glm-5.3", "glm-5.3-flash"]), ("openrouter", ["z-ai/glm-5.3"])], got["secs"]
        assert got["secs"][1]["count"] == "1 of 40" and got["secs"][1]["open"], got
        assert [r["active"] for r in got["rows"]] == [True, False, False], got["rows"]
        # By the plan's name: every model of Kimi Code · Allegretto.
        page.js("const s = document.querySelector('[data-part=composer-model-search]'); s.value = ''; s.dispatchEvent(new Event('input')); return 1")
        page.type("allegretto")
        got = page.js(MENU)
        assert [s["route"] for s in got["secs"]] == ["kimi-code"] and len(got["rows"]) == 3, got["secs"]
        # By provider and model, words in any order: Anthropic's Sonnet on every plan that lists it.
        page.js("const s = document.querySelector('[data-part=composer-model-search]'); s.value = ''; s.dispatchEvent(new Event('input')); return 1")
        page.type("sonnet anthropic")
        got = page.js(MENU)
        assert [(s["route"], [r["name"] for r in s["rows"]]) for s in got["secs"]] == [
            ("claude-code", ["Sonnet 5.5"]), ("copilot", ["Claude Sonnet 5.5"]),
            ("openrouter", ["Anthropic: Claude Sonnet 5.5"])], got["secs"]
        page.type("zzz")
        got = page.js(MENU.replace("&& x.querySelector('[data-part=composer-model-row]') ", ""))
        assert "No models match" in got["text"] and not got["rows"], got
        if SHOTS.name:
            page.js("const s = document.querySelector('[data-part=composer-model-search]'); s.value = 'sonnet'; s.dispatchEvent(new Event('input')); return 1")
            _shot(page, "six-search-1440-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# A section folds and opens from its header, kept so the next time; the model in use's section
# opens whatever was left; a long one starts folded and opens on a click.
def test_sections_fold_and_the_current_one_stays_open(six, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _start(page, six)
        _open(page)
        page.click("[data-part=composer-model-section][data-route=chatgpt] [data-part=composer-model-section-head]")
        page.click("[data-part=composer-model-section][data-route=claude-code] [data-part=composer-model-section-head]")
        got = page.js(MENU)
        by = {s["route"]: s for s in got["secs"]}
        assert not by["chatgpt"]["open"] and not by["chatgpt"]["rows"] and by["chatgpt"]["count"] == "8", by["chatgpt"]
        assert not by["claude-code"]["open"], "the current section folds when asked"
        page.click("[data-part=composer-model-section][data-route=openrouter] [data-part=composer-model-section-head]")
        got = page.js(MENU)
        assert len({s["route"]: s for s in got["secs"]}["openrouter"]["rows"]) == 40
        page.press("Escape")
        _closed(page)
        got = _open(page)
        by = {s["route"]: s for s in got["secs"]}
        assert by["claude-code"]["open"] and not by["chatgpt"]["open"] and by["openrouter"]["open"], got["secs"]
        assert not page.errors, page.errors
    finally:
        page.close()


# The keyboard: the arrows move over the models that can be chosen (Fable skipped), Enter picks,
# a character typed with a row focused lands in the search, Escape closes.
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
        # Opus, in use before, is now the newest of Recent; Sonnet is ticked in its section.
        assert [(r["route"], r["name"]) for r in got["recent"]] == [
            ("claude-code", "Opus 5.5"), ("chatgpt", "GPT-6-Astra"), ("glm-coding", "GLM-5.3")], got["recent"]
        # Focus on a row (a click on its section header), then typing goes into the search.
        page.js("document.querySelector('[data-part=composer-model-section][data-route=kimi-code] [data-part=composer-model-row]').focus(); return 1")
        _key(page, "k")
        _key(page, "3")
        got = page.js(MENU)
        assert got["search"] == "k3" and got["focus"], got
        assert {r["id"] for r in got["rows"]} == {"k3", "moonshotai/kimi-k3"}, got["rows"]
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
        got = _open(page)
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
        assert [s["name"] for s in got["secs"]] == ["Claude Ultra"], got["secs"]
        assert [r["id"] for r in got["rows"]] == ["opus", "zephyr", "sonnet", "haiku"], got["rows"]
        assert got["rows"][0]["def"] and got["rows"][0]["name"] == "Opus 5.5"
        zephyr = got["rows"][1]
        assert zephyr["model"] == "anthropic/claude-zephyr-9" and not zephyr["off"], got
        assert [r["id"] for r in got["rows"] if r["on"]] == ["haiku"], got
        assert got["chip"] == "Haiku 5.5" and got["chipTitle"] == "Claude Ultra · claude-haiku-5-5", got
        # Haiku takes no effort from Claude Code: no Effort control.
        assert got["effort"] is None, got
        for word in ("Haskap runs on", "Change models", "Agent profile", "backup", "Backup", "chain",
                     "Uses your", "billed per token", "From Claude Code"):
            assert word not in got["text"], (word, got["text"])
        assert 4 <= got["above"] <= 12 and got["left"] >= 0 and got["right"] <= got["width"] + 1, got
        for scheme in ("light", "dark"):
            _media(page, scheme)
            _shot(page, f"one-plan-{width}-{scheme}.png")
        _media(page, "light")
        page.click("[data-part=composer-model-section] [data-part=composer-model-row][data-id=zephyr]")
        page.js("await until(() => !document.querySelector('[data-part=composer-model-menu]')"
                " && /Zephyr 9/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert ap.get("spec").primary == {"route": "claude-code", "model": "anthropic/claude-zephyr-9"}
        again = _open(page)
        assert [r["id"] for r in again["rows"] if r["on"]] == ["zephyr"], again
        assert again["effort"] == ["", "low", "high"] and again["effortOn"] == "", again
        if width == 1440:
            for scheme in ("light", "dark"):
                _media(page, scheme)
                _shot(page, f"one-plan-effort-{width}-{scheme}.png")
            _media(page, "light")
        page.click("[data-part=composer-effort] [data-effort=high]")
        page.js("await until(() => /Zephyr 9 · high/.test(document.querySelector('#box [data-part=composer-model]').textContent), 15000); return 1")
        assert page.js(MENU)["effortOn"] == "high"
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
        assert got == {"text": "Opus 5.5 · default", "title": "Claude Ultra · claude-opus-5-5"}, got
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
        assert got["text"].startswith("As of ") and "couldn’t read it now" in got["text"], got
        # The client's own error is never shown as text.
        assert "offline" not in got["all"], got
        assert got["rows"] == ["opus", "zephyr", "sonnet", "haiku"]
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
        assert [r["id"] for r in again["rows"]] == ["opus", "zephyr", "sonnet", "haiku"], again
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

    real = json.loads(Path(REAL).read_text())
    monkeypatch.setattr(model_picker, "models", lambda route="", cid="", refresh=False, cached=False: real)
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
