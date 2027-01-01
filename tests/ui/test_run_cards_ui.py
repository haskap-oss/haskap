# tests/ui/test_run_cards_ui.py
# Purpose: Checks in a real Chrome that every scenario a run can be in shows as its one card in
#   the run's chat, each with one clear first button (page/run_cards.js, harness.ui.run_finish):
#   the approval mode asking before a step (Go on, Ask for changes); a browser at a login (Allow,
#   Decline, Watch its screen showing what it sees); the spending limit (Raise to $7 and go on,
#   the amount from the run's estimate; Another amount; Stop here); an account to connect (Connect
#   it in place, the run then going on by itself); a plan at its usage limit (Go
#   on at its reset time, which then says it goes on by itself; Finish it on another connection
#   now); a step that failed (the plain reason; Fix it and try again, which asks Haskap for a
#   changed plan; Try again as it is; Show me what it printed
#   opening Activity; Stop here leaving it as it is), and one that had no session to go on with in a
#   folder that may have been moved (Yes, it is that project); stopped by you and cut off when Haskap
#   stopped (Resume, Run step 2 again); Reject (one sentence); a step a check sent back and fixed
#   (two quiet notes) and Ask for changes (a "Round 2" divider). Desktop and phone width, light
#   and dark.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# Each run is a folder written as the host leaves it (tests/ui/test_entry_start.py _waiting);
# `harness host` is a stand-in that only records what it was asked (tests/ui/test_entry_run_ui.py
# _fake_host); nothing reaches a provider, GitHub or a model.

from __future__ import annotations

import json
import time

import pytest

from harness.entries import project_names
from harness.host import cli
from harness.runtime import confine
from harness.ui import host_runs, run_finish
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _fake_host, _page
from tests.ui.test_entry_start import _waiting

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("run-cards")
# A one-pixel PNG: what a run's browser showed while it waited.
PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                      "1f15c4890000000d49444154789c63f8cfc0f01f0005000201a7c8f0"
                      "e20000000049454e44ae426082")

CARD = """const c = document.querySelector('[data-part=run-state-card] [data-part=entry-run-state]');
  return {scenario: c ? c.dataset.scenario : '', text: c ? c.innerText : '',
    buttons: c ? [...c.querySelectorAll('button')].filter(b => b.offsetParent).map(b => b.innerText) : [],
    primary: c ? [...c.querySelectorAll('button.primary')].filter(b => b.offsetParent).map(b => b.innerText) : [],
    notes: [...document.querySelectorAll('[data-part=run-note]')].map(n => n.innerText),
    dividers: [...document.querySelectorAll('[data-part=run-divider]')].map(n => n.innerText),
    over: c ? c.scrollWidth - c.clientWidth : 0, wide: document.documentElement.scrollWidth, win: innerWidth}"""


def _shot(page, name, width=1280):
    if SHOTS.name:
        page.screenshot(SHOTS / name, width)


# Opens run rid's page and waits for its card's scenario. Returns the card (CARD).
def _card(page, rid, scenario):
    page.js(f"location.hash = '#entryrun/{rid}';"
            " await until(() => { const c = document.querySelector('[data-part=run-state-card] [data-part=entry-run-state]');"
            f" return c && c.dataset.scenario === '{scenario}' && document.querySelector('[data-part=entry-run][data-run=\"{rid}\"]'); }}, 30000);"
            " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
    return page.js(CARD)


# Each light and dark, desktop and phone: nothing scrolls sideways; a screenshot of each.
def _looks(page, name):
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); await new Promise(r => setTimeout(r, 150)); return 1")
        _shot(page, f"{name}-{theme}.png")
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 200)); return 1")
        got = page.js(CARD)
        assert got["wide"] <= got["win"] + 1 and got["over"] <= 1, (name, theme, got)
        _shot(page, f"{name}-{theme}-phone.png", 390)
        page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


def _status(d, doc):
    (d / "host" / "status.json").write_text(json.dumps(doc), encoding="utf-8")


def _audit(d, *rows):
    with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


# The approval mode before a step: a workflow whose person step comes before another step.
def _before_a_step(root):
    d = _waiting(root, "host-20261121-090000-aaaaa1")
    wf = json.loads((d / "host" / "workflow.json").read_text(encoding="utf-8"))
    run = next(n for n in wf["nodes"] if n["id"] == "run")
    wf["nodes"] += [{**run, "id": "run2", "label": "tests"},
                    {"id": "ask", "type": "person", "question": "Go on?", "of": ["run"]}]
    wf["edges"] = [{"from": "run", "to": "ask", "when": ["completed"]},
                   {"from": "ask", "to": "run2", "when": ["accept"]},
                   # (Ask for changes goes back to the step before it, as Haskap's own do.)
                   {"from": "ask", "to": "run", "when": ["revise"], "max": 2},
                   {"from": "run2", "to": "check", "when": ["completed"]},
                   *[e for e in wf["edges"] if e["from"] in ("check", "approve")]]
    (d / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    _status(d, {"status": "waiting", "reason": "person", "node": "ask", "question": "Go on?",
                "approval_mode": {"mode": "ask", "mode_name": "Ask"}})
    return d


def test_the_scenario_cards_and_their_first_buttons(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import hosting

    state = journey["state"]
    root = state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, root)
    # The approval mode asks before "tests".
    step = _before_a_step(root)
    # The spending limit: $5.00 spent of $5.00; the run's estimate says its step costs $1.50.
    budget = _waiting(root, "host-20261121-090000-aaaaa2")
    _status(budget, {"status": "paused", "reason": "budget", "node": "run",
                     "detail": "it spent $5.00 of $5.00"})
    (budget / "host" / "run.json").write_text(json.dumps({"run_id": budget.name, "model": "a/b",
                                                          "max_usd": 5}), encoding="utf-8")
    (budget / "host" / "ledger.json").write_text(json.dumps({"usd": 5.0}), encoding="utf-8")
    ui = host_runs._ui_dir(state, budget.name)
    ui.mkdir(parents=True, exist_ok=True)
    (ui / "estimate.json").write_text(json.dumps({"steps": [{"node": "run", "usd": {
        "low": 0.8, "median": 1.2, "high": 1.5}}], "total": {"requests": {"low": 1, "median": 1,
                                                                           "high": 2}}}), encoding="utf-8")
    # A plan at its usage limit until an hour from now; ChatGPT Plus is free.
    limited = _waiting(root, "host-20261121-090000-aaaaa3")
    _status(limited, {"status": "running"})
    (limited / "host" / "run.json").write_text(json.dumps({"run_id": limited.name, "max_usd": 2,
                                                           "model": "claude/claude-opus-5-5"}), encoding="utf-8")
    reset = time.time() + 3600
    monkeypatch.setattr(run_finish, "_limit", lambda r: {"limited": True, "reset_at": reset}
                        if r == "claude" else {"limited": False})
    monkeypatch.setattr(run_finish, "_route_name",
                        lambda r: {"claude": "Claude Max", "chatgpt": "ChatGPT Plus"}.get(r, r))
    monkeypatch.setattr(hosting, "offered_refs", lambda: ["claude/claude-opus-5-5", "chatgpt/gpt-6"])
    # A step that failed.
    failed = _waiting(root, "host-20261121-090000-aaaaa4")
    _status(failed, {"status": "ended", "outcome": "external_blocker",
                     "detail": "the workflow ended at blocked"})
    _audit(failed, {"ts": "2026-11-14T10:00:04Z", "event": "host_step", "node": "run",
                    "node_type": "entry", "outcome": "failed",
                    "detail": "the scan needs libxml2's headers, which the plan did not include"})
    # A step that was to go on with a session, in a folder that was elsewhere at the run before.
    monkeypatch.setattr(cli, "runs_root", lambda given="": root)
    monkeypatch.setattr(project_names, "_homes", lambda: tmp_path / "homes")
    was, now = tmp_path / "was" / "app", tmp_path / "now" / "app"
    now.mkdir(parents=True)
    moved = _waiting(root, "host-20261121-090000-aaaaa8")
    for d, repo in ((_waiting(root, "host-20261121-080000-aaaaa9"), was), (moved, now)):
        (d / "host" / "run.json").write_text(json.dumps({
            "run_id": d.name, "model": "a/b", "repo": str(repo), "started": d.name, "project": project_names.of(repo),
            project_names.RECORDED: project_names.FORM}), encoding="utf-8")
    _status(moved, {"status": "ended", "outcome": "external_blocker", "detail": "the workflow ended at blocked"})
    _audit(moved, {"ts": "2026-11-14T10:00:04Z", "event": "host_step", "node": "run", "node_type": "entry",
                   "outcome": "failed", "moved_from": str(was),
                   "detail": "pi cannot run this: there is no earlier session of pi to go on with. "
                   f"Haskap has earlier runs: {project_names.command(str(was), str(now))}"})
    # The same, where another folder is at the project's own place now.
    fresh = tmp_path / "fresh" / "app"
    fresh.mkdir(parents=True)
    replaced = _waiting(root, "host-20261121-090000-aaaab1")
    for d, more in ((_waiting(root, "host-20261121-080000-aaaab0"), {"repo_ident": f"{project_names.BORN}1:2"}), (replaced, {})):
        (d / "host" / "run.json").write_text(json.dumps({
            "run_id": d.name, "model": "a/b", "repo": str(fresh), "started": d.name, "project": project_names.of(fresh),
            project_names.RECORDED: project_names.FORM, **more}), encoding="utf-8")
    _status(replaced, {"status": "ended", "outcome": "external_blocker", "detail": "the workflow ended at blocked"})
    _audit(replaced, {"ts": "2026-11-14T10:00:04Z", "event": "host_step", "node": "run", "node_type": "entry",
                      "outcome": "failed", "moved_from": str(fresh),
                      "detail": "pi cannot run this: there is no earlier session of pi to go on with. Haskap has earlier runs"})
    # Two that did not fail for it, in folders that stand where other projects were.
    asked = []
    for n in (1, 2):
        at = tmp_path / f"asked{n}" / "app"
        for k in range(2):
            if at.exists():
                at.rmdir()
                time.sleep(0.01)
            at.mkdir(parents=True)
            d = _waiting(root, f"host-20261121-0{k}0000-aaaac{n}")
            (d / "host" / "run.json").write_text(json.dumps({
                "run_id": d.name, "model": "a/b", "repo": str(at), "started": d.name, "project": project_names.begins(at),
                "repo_ident": project_names.ident(at), project_names.RECORDED: project_names.FORM}), encoding="utf-8")
        _status(d, {"status": "paused", "reason": "owner", "node": "approve"})
        asked.append((d, at))
    # Stopped by you; cut off when Haskap stopped.
    stopped = _waiting(root, "host-20261121-090000-aaaaa5")
    _status(stopped, {"status": "paused", "reason": "owner", "node": "approve"})
    host_runs._write(host_runs._ui_dir(state, stopped.name) / "stopped.json",
                     {"at": time.time() + 600, "pid": 1})
    cut = _waiting(root, "host-20261121-090000-aaaaa6")
    _status(cut, {"status": "running"})
    # Rejected.
    rejected = _waiting(root, "host-20261121-090000-aaaaa7")
    _status(rejected, {"status": "ended", "outcome": "external_blocker",
                       "detail": "You rejected it"})
    _audit(rejected, {"ts": "2026-11-14T10:01:00Z", "event": "host_step", "node": "approve",
                      "node_type": "person", "outcome": "reject", "detail": "the person chose reject"})
    page = _page(journey, tmp_path)
    try:
        got = _card(page, step.name, "step")
        assert got["text"].startswith("Go on to “tests”? Your approval mode asks before each step."), got
        assert got["buttons"] == ["Go on", "Ask for changes"] and got["primary"] == ["Go on"], got
        _looks(page, "step")
        page.js("document.querySelector('[data-part=rc-ask-changes]').click(); return 1")
        assert page.js("return !!document.querySelector('[data-part=entry-run-note]').offsetParent")
        page.js("document.querySelector('[data-decision=approve]').click();"
                " await until(() => !document.querySelector('[data-part=run-said] .ui-in'), 10000); return 1")
        assert seen[-1][seen[-1].index("--decision") + 1] == "approve"

        got = _card(page, budget.name, "budget")
        assert got["text"].startswith("Paused at $5.00, its limit. About $1.50 more should finish it."), got
        assert got["buttons"][:3] == ["Raise to $7 and go on", "Another amount", "Stop here"], got
        assert got["primary"] == ["Raise to $7 and go on"], got
        page.js("document.querySelector('[data-part=rc-another]').click(); return 1")
        assert page.js("return document.querySelector('[data-part=entry-run-usd]').value") == "7"
        _looks(page, "budget")
        page.js("document.querySelector('[data-part=rc-raise]').click();"
                " await until(() => !document.querySelector('[data-part=run-said] .ui-in'), 10000); return 1")
        assert seen[-1][seen[-1].index("--max-usd") + 1] == "7"

        got = _card(page, limited.name, "plan-limit")
        words = page.js(f"return {json.dumps(run_finish.plan_limit_of(limited, {'state': 'interrupted', 'model': 'claude/claude-opus-5-5', 'flow': []})['reset_words'])}")
        assert got["text"].startswith(f"Claude Max is at its limit until {words}. The step it was on is saved."), got
        assert got["buttons"] == [f"Go on at {words}", "Finish it on ChatGPT Plus now"], got
        assert got["primary"] == [f"Go on at {words}"], got
        _looks(page, "plan-limit")
        page.js("document.querySelector('[data-part=rc-go-on-at]').click(); return 1")
        got = _card(page, limited.name, "scheduled")
        assert got["text"].startswith(f"It goes on at {words} by itself."), got
        sch = json.loads((host_runs._ui_dir(state, limited.name) / "scheduled.json").read_text(encoding="utf-8"))
        assert sch["at"] == pytest.approx(reset) and sch["do"] == "resume", sch

        got = _card(page, failed.name, "failure")
        assert got["text"].startswith("Gitleaks failed. The scan needs libxml2's headers, which the plan did not include. Nothing was kept."), got
        assert "Nothing was kept." in got["text"], got
        assert got["buttons"][:4] == ["Fix it and try again", "Try again as it is",
                                      "Show me what it printed", "Stop here"], got
        assert got["primary"] == ["Fix it and try again"], got
        _looks(page, "failure")
        page.js("document.querySelector('[data-part=rc-show-printed]').click();"
                " await until(() => document.querySelector('[data-part=ws-side] [data-part=ws-activity]:not([hidden])'), 10000);"
                " document.querySelector('[data-part=ws-close]').click(); return 1")
        page.js("document.querySelector('[data-part=rc-stop-here]').click(); return 1")
        got = _card(page, failed.name, "left")
        assert got["text"].startswith("Left as it is. What it made is in Deliverables."), got

        got = _card(page, moved.name, "failure")
        assert "no earlier session of pi to go on with. Nothing was kept." in got["text"], got
        assert (f"earlier runs on a project in {was}. Nothing is there now, or its drive is not connected. Haskap cannot tell whether this is the same "
                "folder: it may be a copy, or another one with the same name. Is it that project? If you say yes, it gets that project’s conversations.") in got["text"], got
        # (Not what is pressed without reading: neither first nor highlighted.)
        assert got["buttons"][0] == "Fix it and try again" and "Yes, it is that project" in got["buttons"][1:], got
        assert got["primary"] == ["Fix it and try again"], got
        _looks(page, "moved")
        page.js("document.querySelector('[data-part=rc-moved]').click(); return 1")
        for _ in range(100):
            if project_names.named(now) == project_names.of(was):
                break
            time.sleep(0.1)
        assert project_names.named(now) == project_names.of(was)
        assert "No, it is another project" not in got["buttons"], got

        got = _card(page, replaced.name, "failure")
        assert f"earlier runs on a project in {fresh}, but the folder there now is another one." in got["text"], got
        assert got["buttons"][0] == "Fix it and try again" and got["primary"] == ["Fix it and try again"], got
        assert {"Yes, it is that project", "No, it is another project"} <= set(got["buttons"]), got
        _looks(page, "replaced")
        page.js("document.querySelector('[data-part=rc-apart]').click();"
                " await until(() => !document.querySelector('[data-part=rc-apart]'), 10000); return 1")
        got = _card(page, replaced.name, "failure")
        assert "Yes, it is that project" not in got["buttons"] and "earlier runs on a project" not in got["text"], got
        assert project_names.named(fresh) != project_names.of(fresh)

        # (On the page of a run that goes on or is done, until it is answered, and nothing starts when it is.)
        before = sorted(p.name for p in root.iterdir())
        for (d, at), part, same in zip(asked, ("rc-moved", "rc-apart"), (True, False), strict=True):
            old, new = (json.loads((root / d.name.replace("-010000-", f"-0{k}0000-") / "host/run.json").read_text())["project"] for k in (0, 1))
            for _ in range(2):
                page.js("location.hash = '#'; await new Promise(r => setTimeout(r, 200)); return 1")
                got = _card(page, d.name, "paused")
                assert (f"Haskap worked on a project in {at} before, and the folder there now is another one. Is it that project? "
                        "If you say yes, it gets that project’s conversations.") in got["text"], got
                assert got["buttons"][-2:] == ["Yes, it is that project", "No, it is another project"] and got["primary"] == ["Resume"], got
            _looks(page, f"asked-{part}")
            page.js(f"document.querySelector('[data-part={part}]').click();"
                    " await until(() => !document.querySelector('[data-part=rc-replaced] [data-part=rc-moved]'), 10000); return 1")
            assert project_names.named(at) == (old if same else new) and old != new
            assert sorted(p.name for p in root.iterdir()) == before
            got = _card(page, d.name, "paused")
            assert ("What was said there in between, as in this run, is set aside. “No, it is another project” brings it back." in got["text"]) == same, got
            assert got["buttons"][-1:] == (["No, it is another project"] if same else ["Resume"]), got
            if same:
                _looks(page, "asked-set-aside")
                page.js("document.querySelector('[data-part=rc-apart]').click();"
                        " await until(() => !document.querySelector('[data-part=rc-replaced]'), 10000); return 1")
                assert project_names.named(at) == new

        got = _card(page, stopped.name, "stopped")
        assert got["text"].startswith("Stopped, with its whole sandbox."), got
        assert "will start again if you resume" in got["text"], got
        assert got["primary"] == ["Resume"], got
        _looks(page, "stopped")
        got = _card(page, cut.name, "interrupted")
        assert got["text"].startswith("The run was cut off at step"), got
        assert "I still know everything we discussed" in got["text"], got
        assert len(got["primary"]) == 1 and got["primary"][0].startswith("Run step "), got
        _looks(page, "interrupted")

        got = _card(page, rejected.name, "finish-rejected")
        assert got["text"].startswith("Rejected. Nothing was kept: no branch, no pull request. "
                                      "The run’s record stays in Activity."), got
        assert got["buttons"] == [], got
        _looks(page, "rejected")
        assert not page.errors, page.errors
    finally:
        page.close()


# A browser stopped at a login: Allow, Decline and Watch its screen, which shows what it sees.
def test_a_browser_at_a_login_and_its_screen(journey, tmp_path):
    import subprocess
    import sys

    from harness.entries import browser_approval

    state = journey["state"]
    root = state.host_runs_root = tmp_path / "host-runs"
    _fake_host(state, root)
    d = _waiting(root, "host-20261121-090000-bbbbb1", entry="browser-use")
    _status(d, {"status": "running"})
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               d.name], start_new_session=True)
    (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}), encoding="utf-8")
    browser_approval.ask(d, {"id": "b1-abc", "action": "login", "url": "https://github.com/login",
                             "what": "Sign in"}, "browser-use")
    (d / run_finish.SCREENS).mkdir()
    (d / run_finish.SCREENS / "b1-abc.png").write_bytes(PIXEL)
    page = _page(journey, tmp_path)
    try:
        got = _card(page, d.name, "browser")
        assert got["text"].startswith("browser-use wants to sign in to github.com. Only your answer "
                                      "lets it go on; no approval mode answers this one."), got
        assert got["buttons"] == ["Allow", "Decline", "Watch its screen"], got
        assert got["primary"] == ["Allow"], got
        _looks(page, "browser")
        page.js("document.querySelector('[data-part=rc-watch-screen]').click();"
                " await until(() => { const i = document.querySelector('[data-part=rc-screen] img'); return i && !i.hidden && i.naturalWidth === 1; }, 15000); return 1")
        _shot(page, "browser-screen.png")
        page.js("document.querySelector('[data-part=rc-screen] .x, [data-part=rc-screen] [data-part=pop-close]')"
                " ? document.querySelector('[data-part=rc-screen] .x, [data-part=rc-screen] [data-part=pop-close]').click()"
                " : document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'})); return 1")
        page.js("document.querySelector('[data-part=run-state-card] [data-decision=approve]').click();"
                " await until(() => /Approved/.test(document.querySelector('[data-part=run-said]').innerText), 20000); return 1")
        assert browser_approval.take(d, "b1-abc")["decision"] == "approve"
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()


# A step a check sent back and fixed is two quiet notes; Ask for changes is a "Round 2" divider.
def test_a_retry_that_fixed_it_and_a_second_round(journey, tmp_path):
    state = journey["state"]
    root = state.host_runs_root = tmp_path / "host-runs"
    _fake_host(state, root)
    d = _waiting(root, "host-20261121-090000-ccccc1")
    wf = json.loads((d / "host" / "workflow.json").read_text(encoding="utf-8"))
    wf["nodes"].append({"id": "review", "type": "agent", "agent": "claude-code", "label": "Reviewer",
                        "task": "Review it."})
    wf["edges"] = [{"from": "run", "to": "review", "when": ["completed"]},
                   {"from": "review", "to": "check", "when": ["accept"]},
                   {"from": "review", "to": "run", "when": ["revise"], "max": 2},
                   *[e for e in wf["edges"] if e["from"] != "run"]]
    (d / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    _audit(d,
           {"ts": "2026-11-14T10:00:04Z", "event": "host_step", "node": "run", "node_type": "entry",
            "outcome": "completed", "next": "review"},
           {"ts": "2026-11-14T10:00:05Z", "event": "host_step", "node": "review",
            "node_type": "agent", "outcome": "revise", "next": "run",
            "detail": "1 of 6 tests failed: test_count_empty"},
           {"ts": "2026-11-14T10:00:06Z", "event": "host_step", "node": "run", "node_type": "entry",
            "outcome": "completed", "next": "review"},
           {"ts": "2026-11-14T10:00:07Z", "event": "host_step", "node": "review",
            "node_type": "agent", "outcome": "accept", "next": "check"},
           {"ts": "2026-11-14T10:00:08Z", "event": "host_step", "node": "approve",
            "node_type": "person", "outcome": "revise", "detail": "scan the tests folder too"})
    page = _page(journey, tmp_path)
    try:
        got = _card(page, d.name, "finish-done")
        assert "✗ 1 of 6 tests failed: test_count_empty · sent back to gitleaks (try 1 of 2)" in got["notes"], got
        assert "✓ gitleaks fixed it" in got["notes"], got
        assert got["dividers"] == ["Run started", "Round 2"], got
        _shot(page, "retry-and-round-2.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# A run that needs an account connected: Connect it in place; once it is connected the run goes
# on by itself (it resumes), with no other press.
def test_connect_in_place_then_it_goes_on_by_itself(journey, tmp_path, monkeypatch):
    from harness.entries import accounts
    from harness.ui import run_connect

    monkeypatch.setattr(run_connect, "_connected", lambda pid: True)
    state = journey["state"]
    root = state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, root)
    d = _waiting(root, "host-20261121-090000-ddddd1", entry="ppt-master")
    _status(d, {"status": "paused", "reason": "owner", "node": "run",
                "detail": "ppt-master failed: its ElevenLabs voices need your ElevenLabs account"})
    page = _page(journey, tmp_path)
    try:
        got = _card(page, d.name, "connect")
        assert got["text"].startswith("ppt-master needs your ElevenLabs account."), got
        assert "Once it’s connected, the run goes on by itself." in got["text"], got
        assert got["primary"] == ["Connect ElevenLabs"], got
        _looks(page, "connect")
        page.js("document.querySelector('[data-part=entry-run-connect-button]').click();"
                " await until(() => document.querySelector('[data-part=entry-account-pop]'), 10000); return 1")
        assert not any(a[a.index("host") + 1] == "resume" for a in seen)
        # Connected (in its pop-up): the run resumes by itself.
        real = accounts.status
        monkeypatch.setattr(accounts, "status",
                            lambda ids: [{**r, "connected": True} for r in real(ids)])
        page.js("await new Promise(r => setTimeout(r, 6000)); return 1", timeout=40)
        assert any(a[a.index("host") + 1] == "resume" for a in seen), seen
        assert not page.errors, page.errors
    finally:
        page.close()
