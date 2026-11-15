# tests/ui/test_approval_modes.py
# Purpose: Checks the approval modes (Settings > Approval): the saved mode and its history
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

from harness.github.record import read_publication
from harness.record.jsonl import read_jsonl
from harness.runtime import approval_settings as aps
from tests.github.test_candidate_identity_publish import _run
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
    time.sleep(0.01)
    t1 = time.time()
    assert aps.save("full_auto")["ok"]
    assert aps.current()["mode"] == "full_auto"
    assert aps.mode_at(t0 - 1) == "ask"
    assert aps.mode_at(t1) == "auto_checks"
    assert aps.mode_at(time.time() + 1) == "full_auto"
    v = aps.view()
    assert [m["id"] for m in v["modes"]] == ["ask", "auto_checks", "full_auto"]
    assert v["default"] == "ask" and "R3" in v["always_ask"]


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
        assert "R3" in d["why"]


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

# Checks that under "approve when checks pass" a run whose checks all passed, in a project with
# no GitHub origin, is approved through the Approve button's own path when its page is read:
# its publication record says approved_locally, its audit log has one approval_mode_applied, and
# reading the page again decides nothing twice.
def test_auto_checks_approves_a_passing_run_once_and_records_it(ui):
    w = ui["world"]
    assert call(ui, "POST", "/api/approval-mode", {"mode": "auto_checks"})[0] == 200
    run_dir = _run(w, "run-m1", origin=_practice(w))
    status, lv = call(ui, "GET", "/api/run/run-m1/live")
    assert status == 200, lv
    a = lv["approval_mode"]
    assert (a["state"], a["mode"], a["checks_passed"]) == ("approved", "auto_checks", True), a
    pubs = read_publication("run-m1")
    assert [r["event"] for r in pubs] == ["approved_locally"]
    assert pubs[0]["request_id"] == "approval-mode-run-m1"
    [rec] = _applied(run_dir)
    assert (rec["mode"], rec["decision"], rec["risk_tier"], rec["checks_passed"]) == (
        "auto_checks", "approved", "R0", True)
    assert rec["candidate_commit"] == w["tip"]
    # Read again (and the record read back by a fresh process): still one decision.
    from harness.ui import approval_mode

    approval_mode._SETTLED.clear()
    status, lv = call(ui, "GET", "/api/run/run-m1/live")
    assert lv["approval_mode"]["state"] == "approved"
    assert len(_applied(run_dir)) == 1 and len(read_publication("run-m1")) == 1


# Checks that Ask every time (the default) approves nothing and writes nothing to the run's
# records: the run waits for the person as before modes existed.
def test_ask_every_time_waits_and_writes_nothing(ui):
    w = ui["world"]
    run_dir = _run(w, "run-m2", origin=_practice(w))
    status, lv = call(ui, "GET", "/api/run/run-m2/live")
    assert status == 200 and lv["approval_mode"]["state"] == "asked"
    assert lv["approval_mode"]["mode"] == "ask"
    assert read_publication("run-m2") == [] and _applied(run_dir) == []


# Checks that full auto still never publishes: a project with a GitHub origin is left for the
# person, the decision recorded as asked with why, and nothing is authorized or pushed.
def test_full_auto_never_publishes_to_github(ui):
    w = ui["world"]
    assert call(ui, "POST", "/api/approval-mode", {"mode": "full_auto"})[0] == 200
    run_dir = _run(w, "run-m3")
    lv = call(ui, "GET", "/api/run/run-m3/live")[1]
    a = lv["approval_mode"]
    assert a["state"] == "asked" and "GitHub" in a["why"], a
    assert read_publication("run-m3") == []
    assert git(w["bare"], "branch", "--list", "haskap/*") == ""
    [rec] = _applied(run_dir)
    assert (rec["mode"], rec["decision"]) == ("full_auto", "asked")


# Checks that a run whose risk tier is R3 (a real-world action) asks under full auto, recorded.
def test_a_real_world_action_always_asks(ui, monkeypatch):
    from harness.ui import approval_mode

    w = ui["world"]
    monkeypatch.setattr(approval_mode, "risk_of", lambda raw: ("R3", ["trader"]))
    assert call(ui, "POST", "/api/approval-mode", {"mode": "full_auto"})[0] == 200
    run_dir = _run(w, "run-m4", origin=_practice(w))
    a = call(ui, "GET", "/api/run/run-m4/live")[1]["approval_mode"]
    assert a["state"] == "asked" and a["risk_tier"] == "R3" and "R3" in a["why"]
    assert read_publication("run-m4") == []
    [rec] = _applied(run_dir)
    assert (rec["decision"], rec["risk_tier"]) == ("asked", "R3")


# Checks that when a check did not pass, auto-approve asks (saying which), while full auto
# approves it and records that not every check passed.
def test_a_failed_check_asks_under_auto_and_is_recorded_under_full_auto(ui, monkeypatch):
    from harness.ui import approval_mode

    w = ui["world"]
    monkeypatch.setattr(approval_mode, "checks_of",
                        lambda c, raw: (False, "acceptance criteria not verified: AC-1"))
    assert call(ui, "POST", "/api/approval-mode", {"mode": "auto_checks"})[0] == 200
    run_dir = _run(w, "run-m5", origin=_practice(w))
    a = call(ui, "GET", "/api/run/run-m5/live")[1]["approval_mode"]
    assert a["state"] == "asked" and "AC-1" in a["why"] and not a["checks_passed"]
    assert read_publication("run-m5") == []
    assert [r["decision"] for r in _applied(run_dir)] == ["asked"]

    assert call(ui, "POST", "/api/approval-mode", {"mode": "full_auto"})[0] == 200
    run_dir = _run(w, "run-m6", origin=_practice(w))
    a = call(ui, "GET", "/api/run/run-m6/live")[1]["approval_mode"]
    assert a["state"] == "approved" and not a["checks_passed"]
    [rec] = _applied(run_dir)
    assert (rec["decision"], rec["checks_passed"]) == ("approved", False)
    assert [r["event"] for r in read_publication("run-m6")] == ["approved_locally"]


# Checks that a mode chosen after a run finished does not decide it: the run keeps the mode in
# force when its checks finished (here Ask every time), and nothing is approved.
def test_a_mode_chosen_later_does_not_reach_back(ui):
    w = ui["world"]
    run_dir = _run(w, "run-m7", origin=_practice(w))
    time.sleep(0.05)
    assert call(ui, "POST", "/api/approval-mode", {"mode": "full_auto"})[0] == 200
    a = call(ui, "GET", "/api/run/run-m7/live")[1]["approval_mode"]
    assert a["state"] == "asked" and a["mode"] == "ask"
    assert read_publication("run-m7") == [] and _applied(run_dir) == []


# Checks that the mode applies when a run this window started ends, without its page being
# opened: the run-control scan's finish (UIState._finish_held) settles it in the background.
def test_the_mode_applies_when_a_run_ends_without_its_page_open(ui):
    w = ui["world"]
    state = ui["state"]
    assert call(ui, "POST", "/api/approval-mode", {"mode": "auto_checks"})[0] == 200
    run_dir = _run(w, "run-m8", origin=_practice(w))
    assert state.control.take("run-m8")
    state._finish_held("run-m8", {"kind": "run"}, None, "")
    deadline = time.time() + 30
    while time.time() < deadline and not _applied(run_dir):
        time.sleep(0.1)
    [rec] = _applied(run_dir)
    assert rec["decision"] == "approved"
    assert [r["event"] for r in read_publication("run-m8")] == ["approved_locally"]
