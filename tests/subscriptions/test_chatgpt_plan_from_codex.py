# tests/subscriptions/test_chatgpt_plan_from_codex.py
# Purpose: The ChatGPT plan is recorded from what Codex reports with its usage windows
#   (``rateLimits.planType``), so a Sign in with ChatGPT record whose ID token named no plan
#   still shows it ("not reported" was the bug).
# Used by: pytest.

from __future__ import annotations

from types import SimpleNamespace

from harness.subscription import broker as broker_mod


# A Session with only what ``_remember`` reads, and the store updates it makes.
def _session(monkeypatch):
    updates: list[dict] = []
    monkeypatch.setattr(broker_mod.store, "update", lambda p, **f: updates.append({p: f}))
    monkeypatch.setattr(broker_mod, "_note_windows", lambda route, result: None)
    s = broker_mod.Session.__new__(broker_mod.Session)
    s.provider = "openai"
    s.model = "openai/gpt-6.1-sol"
    s._used = lambda route: None
    s._remember_refusal = lambda route, failure: None
    return s, updates


# Checks that a plan Codex names with its windows is kept as the ChatGPT plan.
def test_codex_s_plan_type_is_kept_as_the_chatgpt_plan(monkeypatch):
    s, updates = _session(monkeypatch)
    s._remember(SimpleNamespace(status="completed", rate_limits={"planType": "pro"}), None)
    assert {"openai": {"plan": "pro"}} in updates


# Checks that nothing is written when Codex names no plan (or "unknown").
def test_no_plan_is_written_when_codex_names_none(monkeypatch):
    s, updates = _session(monkeypatch)
    s._remember(SimpleNamespace(status="completed", rate_limits={"planType": None}), None)
    s._remember(SimpleNamespace(status="completed", rate_limits={"planType": "unknown"}), None)
    s._remember(SimpleNamespace(status="completed", rate_limits={}), None)
    assert not any("plan" in u.get("openai", {}) for u in updates)
