# tests/ui/test_workflow_ui.py
# Purpose: Checks the workflow through the UI: the team and budget before a run, and the
#   saved definition and its step states after.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_usability_pass.py (CONFIG).
#
# The backend resolves and validates the workflow; the page only asks for it and shows
# what it gets. Browser tests drive headless Chrome over the DevTools protocol.

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import spec_session
from harness.github import auth
from harness.record import events as ev
from harness.ui import reader
from harness.workflow import definition as wf
from tests.support import audit_fixture as af
from tests.support.browser import CHROME
from tests.support.github_world import TOKEN, get, post
from tests.ui.test_ui_in_browser import page

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"      # what the ui fixture serves


# Returns the setup's team parameters for `stack` (the default stack when None) from
# /api/setup, with the API allowance approved as at Start and `update` applied.
def _params(ui, stack=None, **update):
    r = get(ui, "/api/setup" + (f"?stack={','.join(stack)}" if stack else ""))
    return {**r["parameters"], "allowance_approved": True, **update}


# With nothing chosen, the setup is the default stack, resolved by the server into the
# current definition version in the configured mode.
def test_the_default_team_comes_from_the_backend(ui, providers_connected):
    from harness.workflow import stack

    params = _params(ui)
    assert "template" not in params and params["stack"] == stack.DEFAULT
    _status, r = post(ui, "/api/workflow/check", {"parameters": params})
    d = r["definition"]
    assert d["id"] == "coding/pipeline" and d["version"] == wf.CURRENT
    assert d["mode"] == ui["config"].mode
    assert d["stack"]["components"] == stack.DEFAULT


# A changed stack and round limit are resolved by the server into one builder, with the
# digest of the definition it returns.
def test_changed_parameters_are_resolved_by_the_server(ui, providers_connected):
    params = _params(ui, ["prepare", "implement", "independent-review"], max_rounds=1)
    status, r = post(ui, "/api/workflow/check", {"parameters": params})
    assert status == 200 and r["ok"], r
    assert [s["id"] for s in r["definition"]["slots"]].count("builder-b") == 0
    assert r["sha256"] == wf.sha256(r["definition"])


# Malformed or unknown parameters get a refusal listing each problem with its path and
# message, not a server error.
def test_a_bad_parameter_is_named_not_crashed_on(ui, providers_connected):
    for params in (None, [], _params(ui, max_rounds=1.5), _params(ui, unused=1)):
        status, r = post(ui, "/api/workflow/check", {"parameters": params})
        assert status == 200 and r["ok"] is False and r["problems"], (params, r)
        assert all("path" in p and "message" in p for p in r["problems"])


# A reviewer whose every model shares the builder's model family is reported by the
# check as a reviewer_independence problem on that reviewer's chain, before Start.
def test_a_team_the_reviewer_routing_cannot_cover_is_said_by_the_check(ui, providers_connected):
    from harness.runtime import agent_profiles as ap

    ap.save("reviewer-security", {"route": "anthropic", "model": "anthropic/claude-sonnet-4-6"}, [])
    _status, r = post(ui, "/api/workflow/check", {"parameters": _params(ui)})
    assert r["ok"] is False
    found = [p for p in r["problems"] if p["code"] == "reviewer_independence"]
    assert found and all(p["path"].endswith(".chain") and "shares a model family" in p["message"]
                         for p in found), r["problems"]


# The run started with a resolved team gets exactly that definition as its
# --workflow-json argument.
def test_a_run_started_with_a_team_carries_the_resolved_definition(ui, providers_connected):
    argv: list[str] = []

    # Stand-in for the spawned run process, always running.
    class _P:
        pid = 1

        # Returns None: still running.
        def poll(self):
            return None

    state = ui["state"]
    state.spawn = lambda a, **kw: argv.extend(a) or _P()
    resolved = post(ui, "/api/workflow/check", {"parameters": _params(ui, max_rounds=1)})[1]["definition"]
    state.start_run(objective="x", workflow=resolved)
    sent = json.loads(argv[argv.index("--workflow-json") + 1])
    assert sent == resolved


# A definition altered so it cannot run is refused with the field's path, and no process
# is started.
def test_a_definition_that_cannot_run_is_refused_before_anything_starts(ui, providers_connected):
    started = []
    ui["state"].spawn = lambda a, **kw: started.append(a)
    bad = post(ui, "/api/workflow/check", {"parameters": _params(ui)})[1]["definition"]
    bad["slots"][3]["authority"] = "advisory"
    status, r = post(ui, "/api/run", {"objective": "x", "workflow": bad})
    assert status == 400 and "slots[3].authority" in r["error"] and not started


# --- The run's saved definition and its step states ----------------------------

# Writes run "run-w" under tmp_path with the default definition saved, a run_start
# recording its digest, and `events`.
# Returns: the run folder.
def _saved_run(tmp_path, cfg, events):
    run = tmp_path / "runs" / "run-w"
    d = wf.default_definition(cfg, CONFIG)
    af.write(run, af.run_start(objective="fix totals", workflow_sha256=wf.sha256(d)), *events)
    wf.save(run, d)
    return run


# Each workflow step's state and detail are derived from the run's recorded events, up
# to the approval that is waiting.
def test_step_states_come_from_the_recorded_events(tmp_path, ui):
    cfg = ui["config"]
    run = _saved_run(tmp_path, cfg, [
        ev.TicketValidated(ticket_id="T-1"),
        ev.Approaches(ticket_id="T-1", approaches=[], offered=["A1", "A2"]),
        af.round_start(1),
        af.build(tests_passed=True),
        af.build(tests_passed=False, branch="b2", candidate_id="c2", builder_id="b2"),
        ev.Consensus(ticket_id="T-1", round=1, branch="b1", candidate_id="c1", policy="all",
                     approved=True, blocking=[], incomplete_passes=[], inconsistent_passes=[],
                     blocks=[], expected=2, missing=[]),
        ev.Synthesis(ticket_id="T-1", round=1, action="select", branches=["b1"], rationale=""),
        ev.StageSkipped(stage="dependency_check", role="dependency_check",
                        condition="no manifest changed"),
        ev.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                failures=["human_approval"], findings=[]),
        af.outcome("awaiting_approval"),
    ])
    v = reader.workflow_view(run)
    states = {s["id"]: (s["state"], s["detail"]) for s in v["steps"]}
    assert v["recorded"] and v["matches_record"] and v["sha256"] == wf.sha256(wf.load_saved(run))
    assert states["ticket"][0] == "done" and states["compare"] == ("done", "2 approaches")
    assert states["checks"] == ("done", "round 1: 1 of 2 passed tests")
    assert states["deps"][0] == "skipped" and states["gate"] == ("done", "passed; your approval outstanding")
    assert states["approve"] == ("waiting", "needs your approval")


# A run that ended at a rejected ticket shows the ticket step failed and later steps not
# reached.
def test_an_ended_run_marks_what_it_never_reached(tmp_path, ui):
    run = _saved_run(tmp_path, ui["config"], [
        ev.TicketRejected(ticket_id="T-1", detail="no such file", problems=[]),
        af.outcome("ticket_invalid", rounds_used=0)])
    states = {s["id"]: s["state"] for s in reader.workflow_view(run)["steps"]}
    assert states["ticket"] == "failed" and states["gate"] == "not reached"


# A saved definition edited after the run started does not match the run's record.
def test_a_definition_changed_after_the_run_started_is_flagged(tmp_path, ui):
    run = _saved_run(tmp_path, ui["config"], [])
    d = wf.load_saved(run)
    d["parameters"]["run_usd"] = 1
    (run / wf.FILE_NAME).write_text(json.dumps(d))
    assert reader.workflow_view(run)["matches_record"] is False


# A run whose run_start has no workflow_sha256 at all is reported as having saved no
# workflow definition.
def test_a_run_that_saved_no_workflow_says_so(tmp_path):
    run = tmp_path / "runs" / "run-old"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps(
        {"event": "run_start", "run_id": "run-old", "objective": "old"}) + "\n")
    v = reader.workflow_view(run)
    assert v["recorded"] is False and "saved no workflow definition" in v["note"]


# A run that recorded no digest is said to be refused before it started; one that
# recorded a digest but has no saved file is reported missing, naming the digest.
def test_a_new_run_without_its_definition_says_which_case_it_is(tmp_path):
    refused = tmp_path / "runs" / "run-refused"
    af.write(refused, af.run_start(objective="x"))          # recorded "", saved nothing
    assert "refused before it started" in reader.workflow_view(refused)["note"]
    lost = tmp_path / "runs" / "run-lost"
    af.write(lost, af.run_start(objective="x", workflow_sha256="a" * 64))
    v = reader.workflow_view(lost)
    assert v["recorded"] is False and v["missing"] and "aaaaaaaaaaaa" in v["note"]


# --- In a real browser -------------------------------------------------------

# Decorator: marks a test as a browser test, skipped where there is no headless Chrome.
def browser(test):
    return pytest.mark.browser(pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")(test))


# The run page leads with its status and the Review and Activity tabs, shows no digest,
# Run tab, progress table or composer, offers Project details, Task settings and
# Troubleshooting in its run menu, and puts the workflow digest in the troubleshooting report.
@browser
def test_the_run_page_leads_with_status_and_shows_the_workflow_once(ui, tmp_path):
    from tests.support import audit_fixture as af

    run = ui["world"]["run_dir"]
    wf.save(run, wf.default_definition(ui["config"], CONFIG))
    # Validated with this definition: it is part of the evidence a result is
    # bound to, and a run whose evidence changed afterwards offers nothing.
    log = run / "audit.jsonl"
    log.write_text("".join(ln + "\n" for ln in log.read_text().splitlines()
                           if json.loads(ln).get("event") != "postrun_result"))
    af.validated(run)
    dom, errors = page(ui, "run/run-1", tmp_path=tmp_path)
    assert not errors, errors
    for text in ("Ready for review", "acme/widgets · main", "API spend so far",
                 ">Review<", ">Activity<", "Final checks", ">Task<"):
        assert text in dom, text
    # The Review tab is the one way to the result: no second button to it.
    assert 'id="review-result"' not in dom and ">Review<" in dom
    assert "<h2>Progress</h2>" not in dom and 'id="tab-run"' not in dom, \
        "two places, Activity and Review; no Run tab or progress table"
    assert "sha256" not in dom, "digests are in Diagnostics, not on the page"
    assert re.search(r'id="composer"[^>]*hidden', dom), "a run view has no composer"
    assert 'id="mode"' not in dom.split('id="composer"')[0], "no mode selector outside the composer"
    menu = _drive(ui, tmp_path / "drive", "run/run-1", """
        (await until(() => document.getElementById('run-diagnostics'))).click();
        return [...(await until(() => document.querySelector('[role=menu]'))).querySelectorAll('button')]
          .map(b => b.textContent);""")
    assert menu == ["Project details", "Task settings", "Troubleshooting"], menu
    # The workflow's digest is in the troubleshooting report, not on the page.
    report = get(ui, "/api/run/run-1/report")
    assert report["workflow"]["sha256"] == wf.sha256(wf.default_definition(ui["config"], CONFIG))
    assert report["workflow"]["matches_record"] is False, \
        "this run's run_start recorded no digest, so the file is not vouched for"


TICKET = ("# T-1: total_pages drops the final partial page.\n\n"
          "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
          "## Problem\n\nsrc/paginate.py:total_pages floors where it must round up.\n\n"
          "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
          "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Writes the ticket TICKET and a ready Task Planner conversation pointing at it.
# Returns: the conversation's session id.
def _ready_session(ui) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals",
                             status="ready", ticket_path=str(tickets / "0001-T-1.md"))
    spec_session.save(s, tickets)
    return s.session_id


# A ready conversation offers its one Proposed plan card (page/plan.js), with Adjust plan and
# Plan details in it, and is listed as a ready task; no second action below the conversation.
@browser
def test_a_ready_conversation_offers_its_proposed_plan_and_nothing_else(ui, tmp_path):
    dom, errors = page(ui, "session/" + _ready_session(ui), tmp_path=tmp_path)
    assert not errors, errors
    assert dom.count('id="plan-card"') == 1 and dom.count("Proposed plan") == 1, "one card"
    assert re.search(r'data-part="side-row" data-state="ok"', dom), "listed as a ready task"
    assert 'id="next-action"' not in dom and "Review task and team" not in dom, "one place to start"
    assert dom.count('id="plan-adjust"') == 1 and dom.count('id="plan-details"') == 1
    assert 'id="change-task"' not in dom, "Adjust plan is the card's, said once"


# What each role runs on in these tests: the person's own saved profiles (the
# page and the Task Planner never fill one). The builder is Anthropic's and both
# reviewers OpenAI's, so each reviewer has a model outside the builder's family.
PROFILE_MODELS = {
    "research": ("anthropic", "anthropic/claude-sonnet-5"),
    "builder": ("anthropic", "anthropic/claude-sonnet-5"),
    "reviewer-security": ("openai", "openai/gpt-5.6-terra"),
    "reviewer-architecture": ("openai", "openai/gpt-5.6-sol"),
    "coordinator": ("anthropic", "anthropic/claude-sonnet-4-6"),
    "dependency-check": ("anthropic", "anthropic/claude-sonnet-4-6"),
    "escalation": ("anthropic", "anthropic/claude-sonnet-4-6"),
    "test-engineer": ("anthropic", "anthropic/claude-sonnet-4-6"),
    # The Documentation role, on the builders' side.
    "documentation": ("anthropic", "anthropic/claude-sonnet-4-6"),
}


# Saves dummy Anthropic and OpenAI API keys in this test's configuration and a profile
# per role in PROFILE_MODELS, so a team resolves and can start.
# Both are API connections, so a run needs the allowance approved (APPROVE in a driven
# page).
@pytest.fixture
def providers_connected():
    from harness.runtime import agent_profiles as ap
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", "sk-ant-test-setup-key-000000000000")
    provider_keys.save("openai", "sk-test-setup-key-0000000000000000")
    for pid, (route, model) in PROFILE_MODELS.items():
        ap.save(pid, {"route": route, "model": model}, [])


# The allowance approval a team with an API route needs before Start.
APPROVE = ("{ const lim = await until(() => document.getElementById('wf-allowance'));"
           " lim.value = '5'; lim.dispatchEvent(new Event('change')); }"
           " await until(() => !document.getElementById('start').disabled && document.querySelector('[data-part=team-list]:not([aria-busy=true])'));")


# The setup page shows the task, the team and one set of run settings with a single API
# spending limit, no forecast or separate approval, and keeps the full task and the
# ticket's digest one click away.
@browser
def test_setup_renders_the_task_and_one_set_of_run_settings(ui, tmp_path, providers_connected):
    dom, errors = page(ui, "setup/" + _ready_session(ui), tmp_path=tmp_path)
    assert not errors, errors
    for text in ("src/paginate.py:total_pages floors where it must round up.", "Read the full task",
                 "Tests run with", "Recommended setup", "Team", "Workflows",
                 "Security reviewer", "Architecture reviewer", "Team settings",
                 # One API spending limit: the paid routes once and the limit.
                 "Paid API routes", "API spending limit for this run (USD)",
                 "Rounds", "When the limit is reached", "Start run"):
        assert text in dom, text
    # No forecast and no separate approval box.
    for gone in ("I approve up to", "Estimate details", "API usage", 'id="estimate"',
                 "may spend", "Diagnostics", "held back for calls", "What this assumes",
                 "Billing and continuation", "API keys only", "first, then API keys", "Continue on the API allowance",
                 "Routes and billing", "Already on a paid API route", "it continues, in this order"):
        assert gone not in dom, gone
    deadline = wf.default_definition(ui["config"], CONFIG)["budget"]["deadline_seconds"]
    assert f"Time limit: {deadline // 3600} hours." in dom
    assert 'id="wf-mode"' not in dom and 'id="mode"' not in dom, "no spending plans to choose"
    assert "Planner" not in dom, "a role no run started here uses has no row"
    assert re.search(r'id="composer"[^>]*hidden', dom), "setup is not a conversation"
    # The whole task is a click away; the ticket's file and digest are in Diagnostics.
    sid = _ready_session(ui)
    shown = _drive(ui, tmp_path / "drive", "setup/" + sid, """
        const read = await until(() => [...document.querySelectorAll('button')]
          .find(b => b.textContent === 'Read the full task'));
        read.click();
        const task = (await until(() => document.querySelector('.modal'))).textContent;
        document.querySelector('.modal').remove();
        await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'), 30000);
        (await until(() => document.getElementById('setup-more'))).click();
        (await until(() => document.getElementById('menu-troubleshooting'))).click();
        const t2 = await until(() => document.querySelector('.modal'));
        await until(() => t2.querySelector('[data-part=report-headline]'));
        t2.querySelector('#dx-more-extra > summary').click();
        await until(() => t2.querySelector('#dx-more-extra pre.record'));
        return [task, t2.textContent];""")
    task, troubleshooting = shown
    assert "total_pages([1,2,3], 2) == 2." in task and "src/paginate.py" in task
    assert sid in troubleshooting and "sha256" in troubleshooting
    assert '"steps"' in troubleshooting, "the team as it would run, on request, inside the one entry"


# Opens the real page at `fragment` in headless Chrome and runs each step through the
# DevTools protocol, keeping the page open between steps.
# Inputs: a string step is an async function body evaluated in the page (with an until()
# helper); a callable step runs here.
# Returns: the value of the last string step.
# Errors: AssertionError when Chrome opens no debugging port or a step throws.
# Side effects: starts Chrome with a signed-in profile under tmp_path; stops it
# afterwards.
def _drive(ui, tmp_path, fragment: str, *steps):
    import subprocess
    import time
    import urllib.request

    # A declared dev dependency (pyproject.toml): missing, the environment is
    # broken, and the test fails rather than skipping.
    from websockets.sync import client as sync

    from tests.support import signin, testroot

    signin.signed_in_profile(tmp_path / "chrome", ui)
    proc = subprocess.Popen(
        [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
         f"--user-data-dir={tmp_path / 'chrome'}", "--remote-debugging-port=0", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, start_new_session=True)
    testroot.track(proc, "chrome", group=True)
    try:
        port = None
        for line in proc.stderr:
            if "DevTools listening on ws://" in line:
                port = int(line.split("ws://127.0.0.1:")[1].split("/")[0])
                break
        assert port, "Chrome did not open its debugging port"
        target = None
        for _ in range(50):
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
            target = next((t for t in tabs if t["type"] == "page"), None)
            if target:
                break
            time.sleep(0.1)
        with sync.connect(target["webSocketDebuggerUrl"], max_size=None) as ws:
            ids = iter(range(1, 1000))

            # Sends one DevTools command and waits for the reply with its id.
            # Returns: the reply message.
            def call(method, **params):
                n = next(ids)
                ws.send(json.dumps({"id": n, "method": method, "params": params}))
                while True:
                    msg = json.loads(ws.recv(timeout=60))
                    if msg.get("id") == n:
                        return msg

            call("Page.navigate", url=ui["base"] + "/#" + fragment)
            value = None
            for step in steps:
                if callable(step):
                    step()
                    continue
                r = call("Runtime.evaluate", awaitPromise=True, returnByValue=True, expression=(
                    "(async () => { const until = async (f, ms = 15000) => { const t = Date.now();"
                    " while (Date.now() - t < ms) { const v = f(); if (v) return v;"
                    " await new Promise(r => setTimeout(r, 50)); } throw new Error('timed out'); };"
                    + step + " })()"))
                assert "exceptionDetails" not in r["result"], r["result"]
                value = r["result"]["result"].get("value")
            return value
    finally:
        testroot.stop_process(proc, 2.0, group=True)


# Start clicked in the page while the check may still be in flight: the shown team, the
# definition sent and the run's compiled settings agree on one builder.
@browser
def test_one_builder_through_the_real_panel_starts_a_one_builder_run(ui, tmp_path, providers_connected):
    argv: list[str] = []

    # Stand-in for the spawned run process, always running.
    class _P:
        pid = 1

        # Returns None: still running.
        def poll(self):
            return None

    ui["state"].spawn = lambda a, **kw: argv.extend(a) or _P()
    shown = _drive(ui, tmp_path, "setup/" + _ready_session(ui), """
        // The usual plan: research, one implementation (Haskap's independent reviews have no row).
        await until(() => document.querySelectorAll('#stack-editor .stack-row').length === 2);
        """ + APPROVE + """
        document.getElementById('start').click();
        await until(() => location.hash.startsWith('#run/'));
        return true;""")
    assert shown
    sent = json.loads(argv[argv.index("--workflow-json") + 1])
    assert sent["parameters"]["builders"] == 1 and "builder-b" not in sent["parameters"]["models"]
    assert "builder-b" not in sent["parameters"]["agents"]
    assert [x["id"] for x in sent["slots"]].count("builder-b") == 0
    compiled = wf.compile_config(sent, ui["config"], ui["state"].config_path)
    assert len(compiled.builders) == 1, "the run's settings have the one builder shown"


# The team list shows only the agents the server resolved: one Builder and no second
# builder.
@browser
def test_the_panel_shows_only_the_team_the_server_resolved(ui, tmp_path, providers_connected):
    rows = _drive(ui, tmp_path, "setup/" + _ready_session(ui), """
        await until(() => document.querySelectorAll('#stack-editor .stack-row').length === 2);
        await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])')
          && !document.getElementById('agent-builder-b'));
        return [...document.querySelectorAll('[data-part=team-list] [data-part=agent-name]')].map(x => x.textContent);""")
    assert rows.count("Builder") == 1 and not any(r.startswith("Builder ") for r in rows), rows


# Approval is recorded by publishing, so the approve step reads "waiting" before
# `harness publish` and, after, approved with the Git state it reached (a draft pull request).
def test_once_published_the_approval_step_reads_as_done(ui, monkeypatch):
    import json

    from harness import cli
    from harness.github import auth
    from harness.github import client as gh_client
    from tests.support import audit_fixture as af
    from tests.support.github_world import TOKEN, publish_cmd

    run = ui["world"]["run_dir"]
    wf.save(run, wf.default_definition(ui["config"], CONFIG))
    # A run that had this definition when its post-run validation ran: the
    # definition is part of the evidence a result is bound to.
    log = run / "audit.jsonl"
    log.write_text("".join(ln + "\n" for ln in log.read_text().splitlines()
                           if json.loads(ln).get("event") != "postrun_result"))
    af.validated(run)
    steps = {s["id"]: s["state"] for s in reader.workflow_view(run)["steps"]}
    assert steps["approve"] == "waiting"
    auth.save_token(TOKEN)
    monkeypatch.setattr(gh_client, "urllib_transport", ui["fake"])
    monkeypatch.setattr(cli, "_config_for", lambda args: ui["config"])
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 0
    approve = next(s for s in reader.workflow_view(run)["steps"] if s["id"] == "approve")
    assert (approve["state"], approve["detail"]) == ("done", "approved; draft pull request #1 opened")


# An agent's model changed on the page with Start clicked at once is the model the run
# is given, while the saved profile stays unchanged.
@browser
def test_a_model_changed_just_before_start_is_the_model_sent(ui, tmp_path, providers_connected):
    argv: list[str] = []

    # Stand-in for the spawned run process, always running.
    class _P:
        pid = 1

        # Returns None: still running.
        def poll(self):
            return None

    ui["state"].spawn = lambda a, **kw: argv.extend(a) or _P()
    sid = _ready_session(ui)
    want = "anthropic/claude-opus-5"
    _drive(ui, tmp_path, "setup/" + sid, f"""
        await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'));
        (await until(() => document.getElementById('edit-coordinator'))).click();
        (await until(() => document.getElementById('pick-coordinator-0'))).click();
        (await until(() => document.querySelector('#pick-coordinator-0-list [role=option][data-key="anthropic::{want}"]'))).click();
        await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'));
        {APPROVE}
        document.getElementById('start').click();
        await until(() => location.hash.startsWith('#run/'));
        return true;""")
    sent = json.loads(argv[argv.index("--workflow-json") + 1])
    assert sent["parameters"]["models"]["coordinator"] == want
    assert sent["parameters"]["agents"]["coordinator"]["chain"][0] == {"route": "anthropic", "model": want}
    assert next(x for x in sent["slots"] if x["id"] == "coordinator")["model"] == want
    from harness.runtime import agent_profiles as ap
    assert ap.get("coordinator").primary["model"] == "anthropic/claude-sonnet-4-6", "the profile is as saved"


# At headless Chrome's default 800px width, the side list is hidden behind the menu
# button, which opens it.
@browser
def test_on_a_narrow_screen_the_list_is_a_drawer_behind_the_menu(ui, tmp_path):
    state = _drive(ui, tmp_path, "run/run-1", """
        await until(() => document.querySelector('[data-part=run-summary]'));
        const side = document.getElementById('side'), menu = document.getElementById('menu');
        const before = getComputedStyle(side).display, shown = getComputedStyle(menu).display;
        menu.click();
        return [innerWidth, before, shown, getComputedStyle(side).display,
                menu.getAttribute('aria-expanded')];""")
    width, before, menu, after, expanded = state
    assert width <= 860, width
    assert before == "none" and menu != "none", "the list is hidden and the menu shown"
    assert (after, expanded) == ("flex", "true"), "the menu opens it"



# --- Approval across refreshes: acknowledgements bound to their subject -------

_APPROVE = "document.getElementById('approve')"
_READ = "document.getElementById('ack-read')"
_CHANGED = "document.querySelector('[data-part=ack-changes]:not([hidden])')"
# A poll whose answer changed (what a harmless update is), not a newly opened page.
_REDRAW = "lastLiveKey = 'an earlier answer'; await renderRun(view.id);"


# A redraw from a changed poll answer keeps the read acknowledgement ticked, Approve
# enabled once the server's sentence and branch check are drawn again, the scroll
# position and the focus.
@browser
def test_a_harmless_redraw_keeps_the_acknowledgement_and_the_place(ui, tmp_path):
    auth.save_token(TOKEN)
    out = _drive(ui, tmp_path, "run/run-1/approve", f"""
        await until(() => {_READ});
        {_READ}.click(); {_READ}.focus();
        const chat = document.getElementById('chat'); chat.scrollTop = 200;
        const at = chat.scrollTop, drawn = {_READ};
        {_REDRAW}
        // The page drawn again: a new approval box, not the one ticked above.
        await until(() => {_READ} && {_READ} !== drawn && {_APPROVE}
          && document.querySelector('[data-part=approve-sentence][data-source=server]')
          && document.getElementById('apv-branch-msg').dataset.checked === 'true');
        return [{_READ}.checked, {_APPROVE}.disabled, !!{_CHANGED},
                Math.abs(chat.scrollTop - at) < 2, document.activeElement.id];""")
    assert out == [True, False, False, True, "ack-read"], out


# When the candidate is read back with another commit, the read acknowledgement is
# cleared, Approve is disabled, and the notice names the new commit.
@browser
def test_a_changed_commit_clears_the_acknowledgement_and_says_why(ui, tmp_path):
    auth.save_token(TOKEN)
    out = _drive(ui, tmp_path, "run/run-1/approve", f"""
        await until(() => {_READ});
        {_READ}.click();
        const r = diffCache.get(view.id);
        diffCache.set(view.id, {{...r, tip: 'f'.repeat(40)}});
        {_REDRAW}
        await until(() => {_CHANGED});
        return [{_READ}.checked, {_APPROVE}.disabled, {_CHANGED}.textContent];""")
    checked, disabled, why = out
    # Unticked, said in the notice of what changed, naming the commit it moved to.
    assert not checked and disabled
    assert "the commit" in why and "ffffffffffff" in why


# After the base branch moves, the read acknowledgement stands but Approve waits for the
# separate, unticked moved-base decision, and the move is said.
@browser
def test_a_base_that_moves_after_reading_requires_the_separate_decision(ui, tmp_path):
    from tests.security.test_boundaries import _move_main

    auth.save_token(TOKEN)
    heads = []
    first = f"""
        await until(() => {_READ});
        {_READ}.click();
        return {_APPROVE}.disabled;"""
    moved = f"""
        selectTab('approve');
        await until(() => document.getElementById('ack-stale'));
        return [{_READ}.checked, {_APPROVE}.disabled, !!{_CHANGED},
                document.getElementById('ack-stale').checked];"""
    out = _drive(ui, tmp_path, "run/run-1/approve", first,
                 lambda: heads.append(_move_main(ui["world"], n=1)), moved)
    read, disabled, told, stale = out
    assert read, "reading the same commit still stands"
    assert disabled, "the moved base needs its own decision"
    assert told and stale is False, "the move is said, and the separate decision is offered, unticked"


# A second move of the base clears the moved-base decision and disables Approve, naming
# the head the base moved to.
@browser
def test_a_base_that_moves_again_clears_publish_anyway(ui, tmp_path):
    from tests.security.test_boundaries import _move_main

    auth.save_token(TOKEN)
    _move_main(ui["world"], n=1)
    stale_box = "document.getElementById('ack-stale')"
    moved: list[str] = []
    out = _drive(ui, tmp_path, "run/run-1/approve", f"""
        await until(() => {stale_box});
        {_READ}.click(); {stale_box}.click();
        return {_APPROVE}.disabled;""",
        lambda: moved.append(_move_main(ui["world"], n=1)), f"""
        changesRefresh();
        await until(() => {_CHANGED});
        return [{_READ}.checked, {stale_box}.checked, {_APPROVE}.disabled, {_CHANGED}.textContent];""")
    read, stale, disabled, why = out
    assert read and not stale and disabled, out
    # Said, naming the head the base moved to (only the second move clears it).
    assert moved and moved[0][:12] in why, why


# --- The mode is part of the resolution Start waits for -------------------------

# Replaces the server's spawn with a stand-in that records the argv.
# Returns: the argv list it fills.
def _capture(ui) -> list[str]:
    argv: list[str] = []

    # Stand-in for the spawned run process, always running.
    class _P:
        pid = 1

        # Returns None: still running.
        def poll(self):
            return None

    ui["state"].spawn = lambda a, **kw: argv.extend(a) or _P()
    return argv


# Returns the definition sent as --workflow-json and the --mode value (None when absent)
# from a captured argv.
def _sent(argv):
    d = json.loads(argv[argv.index("--workflow-json") + 1])
    mode = argv[argv.index("--mode") + 1] if "--mode" in argv else None
    return d, mode


# Two stack edits in a row with the first team's answer slowed: the late answer is
# dropped, and Start sends the stack chosen last.
@browser
def test_the_panel_ends_on_the_stack_chosen_last_when_answers_arrive_out_of_order(
        ui, tmp_path, providers_connected):
    argv = _capture(ui)
    out = _drive(ui, tmp_path, "setup/" + _ready_session(ui), """
        const realFetch = window.fetch;
        // Answers the page has asked for and not yet read; ``late`` settles
        // once the slowed one has been read.
        let pending = 0, landed; const late = new Promise(ok => { landed = ok; });
        window.fetch = (url, opts) => {
          // The latency is the behaviour: this answer arrives after the next one.
          const slow = String(url).includes('/api/setup') && String(url).includes('test-design') ? 1200 : 0;
          pending++;
          return realFetch(url, opts).then(r => new Promise(ok => setTimeout(() => {
            const json = r.json.bind(r);
            r.json = () => json().finally(() => { pending--; if (slow) setTimeout(landed, 0); });
            ok(r); }, slow)), e => { pending--; throw e; });
        };
        await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])'));
        // Write the tests first turned on (its team's answer slowed), then off again.
        const first = () => document.querySelector('#stack-implement input[data-option=tests_first]:not(:disabled)');
        (await until(first)).click();
        (await until(first)).click();
        // The late answer has landed, and whatever the page asked next because of it has answered.
        await late;
        await until(() => !pending && document.querySelector('[data-part=team-list]:not([aria-busy=true])'));
        const checked = [...document.querySelectorAll('#stack-editor .stack-row')].map(r => r.dataset.component).join(',');
        """ + APPROVE + """
        document.getElementById('start').click();
        await until(() => location.hash.startsWith('#run/'));
        return checked;""")
    assert out == "prepare,implement", out
    d, _mode = _sent(argv)
    assert d["version"] == 4 and "template" not in d["parameters"]
    assert d["stack"]["components"] == ["prepare", "implement", "independent-review"]
    assert "test-engineer" not in d["parameters"]["agents"]
    assert d["parameters"]["builders"] == 1


# The definition the UI resolves validates against the configuration the started run
# will load (from cli_argv), with no, an empty or a set test command, since the settings
# digest covers the test command.
@pytest.mark.parametrize("command", [None, "", "python -m pytest -q tests"])
def test_what_the_panel_resolves_validates_where_the_run_loads_it(ui, command, providers_connected):
    state = ui["state"]
    state.target_override, state.test_command_override = Path(ui["config"].repo_path), command
    _status, r = post(ui, "/api/workflow/check", {"parameters": _params(ui)})
    assert r["ok"], r
    argv = state.cli_argv("run")
    run_config = load_config(
        CONFIG, repo_path=argv[argv.index("--repo") + 1],
        test_command=argv[argv.index("--test-command") + 1] if "--test-command" in argv else None,
        mode=r["definition"]["mode"])
    assert wf.validate(r["definition"], run_config, CONFIG) == r["definition"]


# A run interrupted or failed during review shows review and the rounds interrupted,
# nothing running, and the gate not reached.
@pytest.mark.parametrize("ending", ["interrupted", "failed"])
def test_a_run_that_ended_mid_step_leaves_nothing_running(tmp_path, ui, ending):
    last = (ev.RunInterrupted() if ending == "interrupted"
            else ev.RunFailed(stage=None, outcome="error", detail="boom"))
    run = _saved_run(tmp_path, ui["config"], [
        ev.TicketValidated(ticket_id="T-1"),
        af.round_start(1), af.build(tests_passed=True), last, af.run_end()])
    steps = {s["id"]: (s["state"], s["detail"]) for s in reader.workflow_view(run)["steps"]}
    assert "running" not in {state for state, _ in steps.values()}, steps
    assert steps["review"][0] == "interrupted" and f"({ending})" in steps["review"][1]
    assert steps["rounds"][0] == "interrupted", "the loop did not finish either"
    assert steps["gate"][0] == "not reached"



# Rounds that reached the round limit before escalation read as done, not interrupted.
def test_rounds_that_reached_their_limit_are_done_not_interrupted(tmp_path, ui):
    cfg = ui["config"]
    rounds = wf.default_definition(cfg, CONFIG)["parameters"]["max_rounds"]
    events = [ev.TicketValidated(ticket_id="T-1")]
    for r in range(1, rounds + 1):
        events += [af.round_start(r),
                   ev.Synthesis(ticket_id="T-1", round=r, action="revise", branches=[],
                                rationale="")]
    run = _saved_run(tmp_path, cfg, [*events, af.outcome("escalated_round_cap", rounds_used=rounds),
                                     af.run_end()])
    steps = {s["id"]: s["state"] for s in reader.workflow_view(run)["steps"]}
    assert steps["rounds"] == "done", steps
