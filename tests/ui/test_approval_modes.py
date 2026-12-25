# tests/ui/test_approval_modes.py
# Purpose: Checks the approval modes (chosen from the composer's chip): the saved mode and its history
#   (harness.runtime.approval_settings), the decision for each mode, risk tier and check result,
#   and that the real UI server enforces it when a finished run's page is read
#   (harness.ui.approval_mode): approving exactly through the Approve button's path when the
#   mode allows, recording the decision in the run's audit log once, asking for a project with a
#   GitHub origin, a risk tier R3 run, a failed check under auto-approve and a mode chosen after
#   the run finished, and writing nothing under Ask every time.
# Used by: pytest (scripts/run_tests.py collects it).
# The runs are real candidates against real git (tests/support/github_world.py), served by the
# real UI server, signed in as the owner.

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request

import pytest

from harness.record.jsonl import read_jsonl
from harness.runtime import approval_settings as aps
from tests.support import github_world, signin
from tests.support.github_world import git, world  # noqa: F401 - the world fixture

# The real UI server over the world's runs, signed in (tests/support/github_world.py).
ui = github_world.ui


# Sends a request as the signed-in page does (session header, JSON). Returns (status, body).
def call(u, method, path, body=None, *, session=True, origin=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(u["base"] + path, data=data, method=method)
    if session:
        req.add_header(signin.HEADER, u["session"])
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


# Returns: a clone of the world's repository with no remote (no GitHub origin).
def _practice(w):
    practice = w["tmp"] / "practice"
    if not practice.exists():
        subprocess.run(["git", "clone", "-q", str(w["clone"]), str(practice)], check=True,
                       capture_output=True)
        git(practice, "remote", "remove", "origin")
    return practice


# Returns: the run's approval_mode_applied records.
def _applied(run_dir):
    return [r for r in read_jsonl(run_dir / "audit.jsonl")
            if r.get("event") == "approval_mode_applied"]


# ------------------------------------------------------------------ the setting

# Checks that the mode is "ask" until one is saved, that an unknown mode is refused with
# nothing written, that a saved mode is kept with its history, and that a run is decided by
# the mode in force when it finished.
def test_the_mode_defaults_to_ask_is_saved_and_has_a_history(monkeypatch):
    assert aps.current()["mode"] == "ask" and not aps.current()["saved"]
    assert aps.mode_at(time.time()) == "ask"
    out = aps.save("yolo")
    assert not out["ok"] and not aps.current()["saved"]
    t0 = time.time()
    assert aps.save("auto_checks")["ok"]
    # (Windows' clock moves in steps of about 16 ms: t1 falls strictly between the two saves.)
    time.sleep(0.05)
    t1 = time.time()
    time.sleep(0.05)
    assert aps.save("full_auto")["ok"]
    assert aps.current()["mode"] == "full_auto"
    assert aps.mode_at(t0 - 1) == "ask"
    assert aps.mode_at(t1) == "auto_checks"
    assert aps.mode_at(time.time() + 1) == "full_auto"
    v = aps.view()
    assert [m["id"] for m in v["modes"]] == ["ask", "auto_checks", "full_auto"]
    assert v["default"] == "ask" and "Very high risk" in v["always_ask"]
    # Each mode says in one line what it does to the agents in chats, and once what it covers.
    assert all(m["chats"].startswith("In chats, agents ") and m["chats"].count(".") == 1 for m in v["modes"])
    assert v["scope"] == "The mode applies to all your chats and runs."


# Checks every mode against passed and failed checks and each risk tier: Ask never approves,
# auto-approve only when every check passed, full auto regardless, and R3 always asks.
@pytest.mark.parametrize("mode,passed,risk,approve", [
    ("ask", True, "R0", False), ("ask", False, "R0", False),
    ("auto_checks", True, "R0", True), ("auto_checks", False, "R0", False),
    ("auto_checks", True, "R2", True),
    ("full_auto", True, "R0", True), ("full_auto", False, "R1", True),
    ("auto_checks", True, "R3", False), ("full_auto", True, "R3", False),
    ("full_auto", False, "R3", False)])
def test_each_mode_decides_and_real_world_actions_always_ask(mode, passed, risk, approve):
    d = aps.decide(mode, checks_passed=passed, risk=risk)
    assert d["approve"] is approve and d["why"]
    if risk == "R3":
        assert "Very high risk" in d["why"] and "R3" not in d["why"]


# Checks the Settings API: read without a session is locked, a cross-site write and an unknown
# mode are refused, a mode is saved and read back.
def test_the_settings_api_is_the_owners_and_same_site_only(ui):
    status, _ = call(ui, "GET", "/api/approval-mode", session=False)
    assert status == 401
    status, body = call(ui, "GET", "/api/approval-mode")
    assert status == 200 and body["mode"] == "ask"
    status, _ = call(ui, "POST", "/api/approval-mode", {"mode": "full_auto"}, session=False)
    assert status == 401
    status, _ = call(ui, "POST", "/api/approval-mode", {"mode": "full_auto"},
                     origin="https://evil.example")
    assert status == 403
    status, body = call(ui, "POST", "/api/approval-mode", {"mode": "sometimes"})
    assert status == 400 and not body["ok"]
    assert aps.current()["mode"] == "ask"
    status, body = call(ui, "POST", "/api/approval-mode", {"mode": "auto_checks"})
    assert status == 200 and body["settings"]["mode"] == "auto_checks"
    assert call(ui, "GET", "/api/approval-mode")[1]["mode"] == "auto_checks"


# ------------------------------------------------------------------ enforcement


