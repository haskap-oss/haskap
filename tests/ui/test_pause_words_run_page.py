# tests/ui/test_pause_words_run_page.py
# Purpose: Checks that the run page says a dropped ChatGPT connection as a dropped
#   connection, and shows no API limit for a resumed subscription-only run.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A stream that disconnected before completion pauses the run as connection_ambiguous
# (no limit was recorded); the header says the connection dropped, while a recorded
# limit is still said as one.
# A subscription-only run's resume approval adds nothing and carries the run's internal
# envelope, which is not an approved API limit; a run that can spend on API keys keeps
# its approved limit.
# The records are synthetic.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.record import events
from harness.subscription import classify, policy
from harness.ui import reader


# Writes `events` as the run's audit.jsonl, creating the run folder.
def _audit(run_dir: Path, events: list[dict]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


# Returns a billing_transition record pausing a subscription-only run for `reason`.
def _paused(reason: str) -> dict:
    return {"event": "billing_transition", "billed_from": "plan", "billed_to": "paused",
            "reason": reason, "role": "browser_acceptance", "model": "gpt-6-sol",
            "policy": "subscription_only"}


# The run's definition: its browser acceptance agent's chain on the ChatGPT plan.
TEAM = {"version": 4, "id": "coding/pipeline", "parameters": {
    "stack": ["browser-validation"], "on_chain_exhausted": "pause",
    "agents": {"browser-acceptance": {"profile": "browser-acceptance", "parent": None,
                                      "chain": [{"route": "chatgpt", "model": "openai/gpt-6-sol"}]}}}}


# The billing view says a connection drop or an outage without "limit", a usage limit as
# "Paused at a subscription limit", and refused credentials as credentials.
def test_a_connection_drop_is_not_said_as_a_subscription_limit(tmp_path):
    words = {}
    for reason in (classify.AMBIGUOUS, classify.OUTAGE, classify.EXHAUSTED, classify.RATE_UNKNOWN,
                   "credentials_refused"):
        run = tmp_path / reason
        _audit(run, [{"event": "plan_call", "role": "browser_acceptance", "model": "gpt-6-sol"},
                     _paused(reason)])
        (run / "workflow.json").write_text(json.dumps(TEAM))
        bill = reader.billing_view(run)
        assert bill is not None and bill["state"] == "paused", bill
        words[reason] = bill["now"]
    assert "limit" not in words[classify.AMBIGUOUS] and "connection" in words[classify.AMBIGUOUS]
    assert "limit" not in words[classify.OUTAGE]
    assert words[classify.EXHAUSTED] == words[classify.RATE_UNKNOWN] == "Paused at a subscription limit"
    assert "credentials" in words["credentials_refused"]


# Returns reader._spend's spend summary for a run resumed from run-origin with the raw
# audit records `raw`.
def _spend(raw: list[dict], tmp_path: Path) -> dict:
    view = reader.RunView(run_id="run-resumed", resumed_from="run-origin")
    return reader._spend(view, {}, [], [], False, tmp_path, raw)


# The billing_routes record a subscription-only run writes at its start (harness.cli
# record_beginning): policy "chains", every chain entry on a plan, nothing approved.
ROUTES = events.BillingRoutes(
    policy=policy.CHAINS, chain_routes=[{"agent": "browser-acceptance", "model": "gpt-6-sol",
                                         "route": "chatgpt", "kind": "plan"}],
    allowance_approved_usd=0.0).to_record("run-resumed")
APPLIED = {"event": "budget_authorisation_applied", "approval_id": "a1", "origin_run_id": "run-origin",
           "checkpoint_id": "1", "amount_usd": 0.0, "envelope_usd": 40.0, "working_usd": 36.0}


# A subscription-only run has no approved API limit, before or after a resume's approval
# that added nothing.
def test_a_resumed_subscription_only_run_has_no_api_limit(tmp_path):
    assert _spend([ROUTES, APPLIED], tmp_path)["approved_usd"] is None
    # Before the resume, too: nothing approved.
    assert _spend([ROUTES], tmp_path)["approved_usd"] is None


# A run that can spend on API keys (a fallback, an approved allowance, an API route, or
# no billing_routes record) keeps the approval's envelope as its limit.
@pytest.mark.parametrize("change", [
    {"fallback_usd": 5.0},
    {"allowance_approved_usd": 10.0},
    {"chain_routes": [{"model": "kimi-k3", "route": "kimi", "kind": "api"}]},
    None,   # a run with no billing_routes record
])
def test_a_run_that_can_spend_on_api_keys_keeps_its_approved_limit(tmp_path, change):
    raw = [APPLIED] if change is None else [{**ROUTES, **change}, APPLIED]
    assert _spend(raw, tmp_path)["approved_usd"] == 40.0


# An approval that added money is an approved limit even for a subscription-only run.
def test_an_approval_that_added_money_is_a_limit(tmp_path):
    raw = [ROUTES, {**APPLIED, "amount_usd": 5.0, "envelope_usd": 45.0}]
    assert _spend(raw, tmp_path)["approved_usd"] == 45.0


# The run page's own pause panel for a pause with no agent chain to recover
# along (index.html pausePanel), rendered in Chrome from the page's own
# source with the few page helpers it calls stubbed.
_STUBS = """
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls;
  if (text != null) e.textContent = text; return e; };
const planWho = () => ({co: 'OpenAI', plan: 'ChatGPT plan', sign: 'ChatGPT sign-in'});
const atTime = t => 'at ' + t, roleName = r => r, modelName = m => m, money = x => '$' + x;
const requestId = () => 'k';
const contRefused = new Map();
"""


# Renders the run page's pausePanel (with dropSentence, searchSwitch and contRefusal, taken from
# harness/ui/index.html) in Chrome for a pause of `kind`, with the page helpers it calls
# stubbed.
# Returns: {text, label, facts, buttons}: the panel's text, aria-label, fact names and
# button ids.
# Errors: skips the test when Chrome is missing.
def _panel(kind: str, profile: Path) -> dict:
    import re as _re

    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    src = (Path(reader.__file__).parent / "index.html").read_text()
    fn = "".join(_re.search(r"\nfunction " + name + r"\(.*?\n\}\n", src, _re.DOTALL).group(0)
                 for name in ("dropSentence", "searchSwitch", "contRefusal", "pausePanel"))
    lv = {"run_id": "run-x", "continuation": {
        "next": "your_choice", "reset_at": None, "role": "browser_acceptance", "model": "gpt-6-sol",
        "failure": {"kind": kind, "label": classify.LABELS.get(kind, ""), "confirmed": False},
        "intent": {"mode": "manual", "set_by": "setup"}, "saved": {}, "policy": "subscription_only"}}
    page = Page(profile)
    try:
        return page.js(_STUBS + fn + f"""
          const sec = pausePanel({json.dumps(lv)}); document.body.append(sec);
          return {{text: sec.innerText, label: sec.getAttribute('aria-label'),
                  facts: [...sec.querySelectorAll('dt')].map(d => d.textContent),
                  buttons: [...sec.querySelectorAll('button')].map(b => b.id)}};""")
    finally:
        page.quit()


# The pause panel says a dropped connection is not a usage limit and offers resume but
# no wait for a reset; an unknown-reset limit names the reset and offers the wait mode.
@pytest.mark.browser
def test_the_pause_panel_says_a_dropped_connection_and_offers_no_wait_for_a_reset(tmp_path):
    drop = _panel(classify.AMBIGUOUS, tmp_path / "a")
    assert "dropped before the answer finished" in drop["text"], drop
    assert "not a usage limit" in drop["text"] and "limit resets" not in drop["text"], drop
    assert "Limit resets" not in drop["facts"] and "cont-mode" not in drop["buttons"], drop
    assert "cont-resume" in drop["buttons"] and "limit" not in drop["label"]
    limit = _panel(classify.RATE_UNKNOWN, tmp_path / "b")
    assert "OpenAI did not say when the limit resets" in limit["text"], limit
    assert "Limit resets" in limit["facts"] and "cont-mode" in limit["buttons"], limit
