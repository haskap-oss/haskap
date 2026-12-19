# tests/subscriptions/test_claude_check_connects.py
# Purpose: Checks that Check sign-in (signin/status with connect) ends a Disconnect once
#   Claude Code reports a sign-in, and that the card's background re-read does not.
# Used by: pytest (scripts/run_tests.py collects it).
# Anthropic's rules keep the Claude sign-in in Claude Code itself (a terminal, or on the Mac
# the official CLI's shared sign-in), so Check sign-in is how a disconnected route is
# connected again. Claude Code's auth status is a stand-in function here; no binary runs.

from __future__ import annotations

from harness.providers import accounts
from harness.subscription import claude_code as cc
from harness.subscription import claude_signin as si

SIGNED_IN = {"loggedIn": True, "authMethod": cc.SUBSCRIPTION_METHOD, "email": "o@example.org",
             "subscriptionType": "pro"}


def _disconnected(monkeypatch, answer: dict) -> None:
    monkeypatch.setattr(cc, "auth_status", lambda: dict(answer))
    si._save_account(None)
    accounts.mark_disconnected("claude-code")
    assert "claude-code" in accounts.disconnected()


def test_background_reread_keeps_a_disconnect(monkeypatch):
    _disconnected(monkeypatch, SIGNED_IN)
    si.status()
    assert si.account()["state"] == "connected"
    assert "claude-code" in accounts.disconnected()
    assert accounts.gate_state("claude-code") == "disconnected"


def test_check_sign_in_connects_again(monkeypatch):
    _disconnected(monkeypatch, SIGNED_IN)
    si.status(connect=True)
    assert "claude-code" not in accounts.disconnected()
    assert accounts.gate_state("claude-code") != "disconnected"


def test_check_sign_in_while_signed_out_keeps_the_disconnect(monkeypatch):
    _disconnected(monkeypatch, {"loggedIn": False})
    si.status(connect=True)
    assert "claude-code" in accounts.disconnected()


def test_the_page_asks_with_connect_only_from_check_sign_in():
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "harness/ui/index.html").read_text(encoding="utf-8")
    term = page[page.index("function claudeTerminal("):page.index("function claudeRecheck(")]
    recheck = page[page.index("function claudeRecheck("):page.index("async function connectClaude(")]
    assert "{connect: true}" in term and "check.click()" in term
    assert "connect" not in recheck.split("signin/status")[1].split(")")[0]
