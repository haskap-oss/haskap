# tests/journeys/test_subscription_journey.py
# Purpose: Runs a ChatGPT plan from Settings to a finished run through the real UI:
#   connecting, a run on the plan, a plan limit with automatic resume, signing out, and
#   the trial team without API keys.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The UI server, the sandboxed run, its supervisor's plan broker, the pinned
# Codex runtime, the MCP bridge and the role's confined tools are the product.
# The only stand-ins: OpenAI's sign-in server and Responses API
# (tests/support/plan_standin.py), the scripted model for roles on API keys,
# and GitHub. Nothing here reaches OpenAI or says anything about OpenAI's real
# service.

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.browser import CHROME
from tests.support.claude_fixture import toolchains_root
from tests.support.plan_standin import needs_codex
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              needs_codex()]

SHOTS = shots_folder("subscription-journey")


# Function-scoped fixture: the stand-in UI with the ChatGPT plan stand-ins and the
# pinned toolchains; indirect parameters may name keys to withhold. Each child's stderr
# is kept in child-logs for diagnosis.
# Returns: The UI dict plus "tmp", "world" (the PlanWorld) and "switches".
# Side effects: Stops the server, the continuation scheduler and the children, and
#   closes the stand-ins afterwards.
@pytest.fixture
def plan_journey(tmp_path, monkeypatch, request):
    from harness.github import client as gh_client
    from tests.support import standin
    from tests.support.plan_standin import PlanWorld

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK", "HASKAP_JOURNEY_SPEC_HOLD",
                 "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL", "HASKAP_JOURNEY_PUBLISH_FAIL",
                 "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE", "HASKAP_JOURNEY_GOOD_KEY",
                 "HASKAP_PROVIDER_ENDPOINTS", "HASKAP_SCRIPTED_TOKENS",
                 "HASKAP_LOCAL_ONLY", "LITELLM_MODE", "LITELLM_LOCAL_MODEL_COST_MAP",
                 "HASKAP_OPENAI_AUTH_BASE", "HASKAP_OPENAI_API_BASE", "HASKAP_TOOLCHAINS",
                 "HASKAP_JOURNEY_CHANGE", "HASKAP_JOURNEY_SELECT_ANYWAY"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    # Keys this journey has nowhere: not exported, not in a file, not saved.
    monkeypatch.setenv("HASKAP_JOURNEY_WITHHOLD_KEYS",
                       " ".join(getattr(request, "param", {}).get("withhold", ())))
    # The installed runtime, found before the stand-ins move the data home.
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("journey", tmp_path.name)
    world = PlanWorld(switches)
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    started = standin.start_ui(tmp_path, switches)
    # What each child said on stderr, kept for diagnosis (the UI discards it).
    logs = tmp_path / "child-logs"
    logs.mkdir()
    spawn = started["state"].spawn

    # Starts a child as the UI does, with its stderr in a numbered log file.
    # Returns: The started process.
    def logged(argv, **kw):
        if kw.get("stderr") is not None:
            # Handed to the child, which keeps it for its life.
            kw["stderr"] = open(logs / f"{len(list(logs.iterdir()))}.log", "w")  # noqa: SIM115
        return spawn(argv, **kw)

    started["state"].spawn = logged
    yield {**started, "tmp": tmp_path, "world": world, "switches": switches}
    started["httpd"].shutdown()
    started["httpd"].server_close()
    if started["state"].continuations is not None:
        started["state"].continuations.stop()
    for child in list(started["state"].started.values()):
        try:
            child.process.wait(timeout=60)
        except Exception:  # noqa: BLE001 - kill what will not end
            child.process.kill()
            child.process.wait(timeout=10)
    world.close()
    shutil.rmtree(switches, ignore_errors=True)


# Returns: A signed-in Chrome page for the journey's UI, with popups allowed.
def _page(journey, tmp_path):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome", extra_args=("--disable-popup-blocking",))
    _signed_in(page, journey)
    return page


# Saves a screenshot when a screenshot folder is configured.
def _shot(page, name):
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(SHOTS / name)


# Connects the ChatGPT plan on Settings, Model providers (Continue with ChatGPT,
# approved on the stand-in in a new tab).
# Returns: (the ChatGPT card's text before, its text after connecting).
def _connect_plan(page):
    # The repository chosen, its sheets closed and the start page drawn again.
    page.js("await until(() => document.getElementById('target-name') && document.getElementById('target-name').textContent.includes('acme/widgets')"
            " && !document.querySelector('.modal')"
            " && (document.getElementById('home-project') || document.querySelector('[data-part=first-run-step]')), 30000);"
            " document.getElementById('nav-settings').click();"
            " await until(() => document.getElementById('plan-connect'), 15000); return 1")
    before = page.js("return document.getElementById('route-chatgpt').innerText")
    page.js("document.getElementById('plan-connect').click();"
            " await until(() => (document.getElementById('route-chatgpt')?.innerText || '').includes('owner@example.test'), 30000);"
            " await until(() => document.getElementById('plan-disconnect'), 15000); return 1")
    # Back to Haskap's tab, as a person does: the sign-in tab left it in the background, where
    # the page stops polling until it is shown again.
    page.call("Page.bringToFront")
    # Shown again, the page reads what changed meanwhile and draws the cards again; done before
    # the next click, as it is long before a person's.
    page.js("await until(() => !document.hidden); await new Promise(r => setTimeout(r, 1500));"
            " await until(() => document.getElementById('plan-disconnect'), 15000); return 1")
    return before, page.js("return document.getElementById('route-chatgpt').innerText")


# Saves a plan team's profiles through the API: builder, research and Documentation on
# the ChatGPT plan (with the OpenAI API as one backup when backup), every other role on
# Anthropic's API.
# Errors: AssertionError when a profile is refused.
def _plan_profiles(journey, *, backup: bool):
    from tests.planning.test_team_tree_ui import _api, _sel

    terra = _sel("chatgpt", "openai/gpt-5.6-terra")
    api = [_sel("openai", "openai/gpt-5.6-terra")] if backup else []
    claude = _sel("anthropic", "anthropic/claude-sonnet-5")
    for pid, (primary, backups) in {
            "research": (terra, api), "builder": (terra, api), "documentation": (terra, api),
            "reviewer-security": (claude, []),
            "reviewer-architecture": (claude, []), "coordinator": (claude, []),
            "dependency-check": (claude, []), "escalation": (claude, [])}.items():
        status, out = _api(journey, "PUT", f"/api/agent-profiles/{pid}", {"primary": primary, "backups": backups})
        assert status == 200, (pid, out)


# Describes the pagination task in the conversation, answers the planner's question, and
# opens the setup page with one builder.
def _describe_and_set_up(page):
    page.js("const i = document.getElementById('input');"
            " i.value = 'Pagination drops the last partial page in total_pages.';"
            " document.getElementById('send').click();"
            " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000);"
            " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000);"
            " i.value = 'No pages; raise ValueError.'; document.getElementById('send').click();"
            " (await until(() => document.getElementById('plan-details'), 90000)).click();"
            " await until(() => document.querySelector('[data-part=team-list]:not([aria-busy=true])')); return 1")
    # One builder, on the model its saved profile holds.
    page.js("await until(() => document.querySelector('#stack-editor .stack-row')"
            " && document.querySelector('[data-part=team-list]:not([aria-busy=true])') && !document.getElementById('agent-builder-b')); return 1")


# The change event marks the team as being checked at once (the tree dimmed,
# "Checking…"); settled is the server's answer drawn: neither mark left.
SETTLED = (" await until(() => !document.querySelector('[data-part=team-list][aria-busy=true]')"
           " && !document.querySelector('[data-part=team-status][data-state=checking]')"
           " && (document.querySelector('[data-part=team-list]:not([aria-busy=true])')"
           " || document.querySelector('[data-part=team-problem]')), 30000);")


# Sets the run-level routing choices on the setup page (exhaustion behaviour, the
# allowance, or a default allowance as the approval) and waits for the server's answer.
# Returns: What the routing summary says: its text, agents on a plan with a paid backup
#   (sub) and on API keys (api), the paid routes, problems, and whether the team is
#   confirmed and approved.
def _routing(page, *, allowance=None, exhaustion=None, approve=True):
    js = ""
    if exhaustion:
        js += (f" {{ const s = await until(() => document.getElementById('on-exhaustion'));"
               f" s.value = {json.dumps(exhaustion)}; s.dispatchEvent(new Event('change')); }} {SETTLED}")
    if allowance is not None:
        js += (" { const f = await until(() => document.getElementById('wf-allowance'));"
               f" f.value = {json.dumps(allowance)}; f.dispatchEvent(new Event('change')); }} {SETTLED}")
    if approve and allowance is None:
        # The limit is the approval; setting one is approving it.
        js += (" { const f = await until(() => document.getElementById('wf-allowance'));"
               " if (!f.value) { f.value = '5'; f.dispatchEvent(new Event('change')); } } " + SETTLED)
    page.js(js + " return 1")
    # The one paid-route list: each route once, with the agents that start on
    # it (api) and those that reach it only as a backup (sub).
    return page.js("""const list = id => [...document.querySelectorAll('#' + id + ' [data-route]')].map(li => li.innerText);
        const who = backup => [...document.querySelectorAll('#routing-possible [data-route]')].flatMap(li => {
          const m = /^(.*) \\((.*)\\)$/.exec(li.innerText) || ['', li.innerText, ''];
          return m[2].split('; ').filter(n => n && n.endsWith(', backup') === backup)
            .map(n => n.replace(/, backup$/, '') + ': ' + m[1] + (backup ? ' (paid API backup)' : '')); });
        return {text: document.getElementById('routing').innerText, sub: who(true), api: who(false),
          possible: list('routing-possible'),
          problems: [...document.querySelectorAll('[data-part=team-problem]')].map(p => p.innerText),
          confirmed: !!document.querySelector('[data-part=team-list]:not([aria-busy=true])'), approved: !!(document.getElementById('wf-allowance') || {}).value}""")


# Returns: (names of plan agents with an API backup, names of agents on API keys) from
#   the routing summary.
def _on_plan(team):
    names = lambda rows: [r.split(":")[0] for r in rows]
    return names(team["sub"]), names(team["api"])


# Returns: The run directory of run_id.
def _run_dir(journey, run_id):
    return next(p for p in (journey["tmp"] / "runs").iterdir() if p.name == run_id)


# Returns: The rows of run_dir/audit.jsonl.
def _audit(run_dir):
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]


# Connecting the plan shows the account once with its plan; the setup page names plan
# agents and API agents apart under one spending limit; the run's builder and research
# call the plan with no charge and reach approval, and the account's tokens are in no
# run file.
def test_a_plan_is_connected_and_a_run_uses_it_with_api_keys_only_where_allowed(plan_journey, tmp_path):
    world = plan_journey["world"]
    page = _page(plan_journey, tmp_path)
    try:
        before, after = _connect_plan(page)
        _shot(page, "1-connected-account.png")
        _plan_profiles(plan_journey, backup=True)
        _describe_and_set_up(page)
        # The builder and research on the plan, each with the OpenAI API as its
        # one approved backup; the other roles already on API keys: said before
        # Start, apart, with the one allowance and its approval.
        first = _routing(page, approve=False)
        waits = page.js("return {disabled: document.getElementById('start').disabled,"
                        " why: document.getElementById('start-blocked').innerText}")
        first = _routing(page, allowance="3")
        _shot(page, "3-routing-summary.png")
        page.js("document.getElementById('start').click();"
                " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 300000); return 1", timeout=360)
        chip = page.js("return document.querySelector('[data-part=run-billing]').innerText")
        page.js("document.getElementById('billing-details').click();"
                " await until(() => document.querySelector('[role=dialog]')); return 1")
        details = page.js("return document.querySelector('[role=dialog]').innerText")
        _shot(page, "4-run-on-plan.png")
        # Settings says only whether the model is Available: eligible under the
        # connection, never "ready" because a run happened to use it.
        page.js("document.getElementById('nav-settings').click();"
                " await until(() => document.getElementById('model-chatgpt-gpt-5-6-terra'), 20000); return 1")
        verified = page.js("return document.getElementById('model-chatgpt-gpt-5-6-terra').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert verified.startswith("GPT-5.6 Terra") and "Available" in verified and "Ready for" not in verified, verified
    assert "Not connected" in before and "Continue with ChatGPT" in before
    # The plan said once, in the Usage block, as OpenAI reported it.
    assert "Signed in" in after and "Plan: Plus" in after and after.count("Plan:") == 1
    assert "Manage usage" in after and "Disconnect" in after
    assert not any(w in after for w in ("Check model", "Not checked", "Verified")), "eligibility is not a claim that a call was tried"
    # No operating mode to choose: Start waits for the approval, which says why.
    assert waits["disabled"] and "spending limit" in waits["why"], waits
    assert first["confirmed"] and first["approved"], first
    plan, api = _on_plan(first)
    assert "Builder" in plan and "Research" in plan, first
    assert "Security reviewer" in api and "Architecture reviewer" in api, first
    assert not any("Builder" in n for n in api), "the builder is not on a paid route until its plan is used up"
    sub = " ".join(first["sub"])
    assert "GPT-5.6 Terra" in sub and "paid API" in sub, sub
    # One API spending limit for the whole run, set once; no per-agent approvals.
    assert "API spending limit" in first["text"] and "One limit for every paid call" in first["text"]
    assert "I approve up to" not in first["text"]
    assert "it continues, in this order" not in first["text"], "no paragraph restates an agent's chain"
    # The run follows its agents' own chains: the header names the connections the
    # records show were used, never a global order.
    assert "ChatGPT plan" in chip
    assert "Subscription usage" in details
    assert "Subscription first, then API" not in details

    run_dir = _run_dir(plan_journey, run_id)
    audit = _audit(run_dir)
    plan_calls = [e for e in audit if e["event"] == "plan_call"]
    assert {e["role"] for e in plan_calls} >= {"builder", "rnd_compare"}
    assert all(e["outcome"] == "ok" and e["thread_id"] for e in plan_calls), plan_calls
    # A plan call holds no dollars: no dispatch, no charge for those roles.
    dispatched = {e["role"] for e in audit if e["event"] == "call_dispatched"}
    assert not dispatched & {"builder", "rnd_compare"}, dispatched
    assert "synthesizer" in dispatched or "security_reviewer" in dispatched
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval"
    # The builder's change was made by Haskap's confined terminal, called
    # through the runtime, and the answer came back in the role's schema.
    reqs = world.api.responses()
    assert any("fixed" in json.dumps(r["body"].get("input")) for r in reqs)
    assert world.unscripted == []
    # The account's token is in no file the run wrote.
    from harness.subscription import store
    rec = store.load("openai")
    for f in run_dir.rglob("*"):
        if f.is_file():
            data = f.read_bytes()
            assert rec["access_token"].encode() not in data and rec["refresh_token"].encode() not in data, f
    print("plan journey run:", run_dir, file=sys.stderr)


# A plan limit pauses the run with its work saved and an automatic resume at the reset;
# the scheduler starts it once at the reset, and the resumed builder continues its
# thread without redoing the fix, then pauses at the small allowance.
def test_a_plan_limit_pauses_with_work_saved_and_resumes_by_itself_at_the_reset(plan_journey, tmp_path):
    from tests.support.plan_standin import reset_in

    world = plan_journey["world"]
    sw = plan_journey["switches"]
    (sw / "plan-limit").write_text("builder")
    reset = reset_in(3600)
    (sw / "plan-reset").write_text(str(reset))
    page = _page(plan_journey, tmp_path)
    try:
        _connect_plan(page)
        # No API backup for the plan roles: at the limit the whole chain is used up.
        _plan_profiles(plan_journey, backup=False)
        _describe_and_set_up(page)
        # Wait for the reset: at the limit the run saves its work and pauses,
        # spending nothing, and resumes by itself at the reset the plan gave.
        # The allowance is small, so the API roles cannot run afterwards.
        _routing(page, allowance="0.01", exhaustion="save_and_resume")
        page.js("document.getElementById('start').click();"
                " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
        run_id = page.js("return location.hash.split('/')[1]")
        page.js("await until(() => document.getElementById('continuation'), 300000); return 1", timeout=360)
        panel = page.js("return document.getElementById('continuation').innerText")
        _shot(page, "5-paused-run.png")
        # Two tabs: the page and the scheduler. The scheduler acts at the reset.
        state = plan_journey["state"]
        (sw / "plan-limit").unlink()
        (sw / "plan-reset").unlink()
        sched = state.continuations
        sched.stop()          # driven by hand below, with its clock moved
        assert sched.tick() == [], "nothing before the reset time"
        sched.clock = lambda: reset + 120
        # The reset has passed, as far as the scheduler's clock goes: the limit Haskap recorded
        # is over too (the start check reads the record against the real clock, which does not move).
        from harness.subscription import store

        store.update("openai", limit=None)
        # The reset is an hour away: by then the paused run's own process has ended (a scan
        # while it is still ending decides nothing for it; tests/security/test_run_ownership.py).
        end = time.monotonic() + 60
        while state._original_running(run_id) and time.monotonic() < end:
            time.sleep(0.1)
        assert not state._original_running(run_id), "the paused run's process did not end"
        started = sched.tick()
        again = sched.tick()
        assert started == [run_id] and again == [], (started, again)
        page.js("await until(() => document.getElementById('continuation') && document.getElementById('continuation').innerText.includes('Resum'), 30000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert "usage limit" in panel and "Work saved." in panel
    assert "Resumes automatically at" in panel, panel
    assert "the plan thread, which continues where it stopped" in panel
    run_dir = _run_dir(plan_journey, run_id)
    audit = _audit(run_dir)
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "paused_limit"
    moves = [(e["billed_from"], e["billed_to"]) for e in audit if e["event"] == "billing_transition"]
    # Waiting is chosen: no switch to API keys, a pause on the plan's limit.
    assert moves[0] == ("plan", "paused") and not any(to == "api_fallback" for _, to in moves), moves
    cp = json.loads(next((run_dir / "checkpoints").glob("*.json")).read_text())
    assert cp["kind"] == "plan_limit" and cp["reset_at"] == reset and cp["on_limit"] == "resume_automatically"
    # The resumed run: one, applied once, continuing the builder's thread.
    from harness.record import checkpoints
    deadline = time.time() + 120
    while time.time() < deadline and len(checkpoints.records(run_dir)) < 2:
        time.sleep(0.2)
    recs = checkpoints.records(run_dir)
    assert [r["state"] for r in recs] == ["approved", "applied"], recs
    assert recs[0]["by"] == "automatic" and recs[0]["how"] == "plan"
    resumed = plan_journey["tmp"] / "runs" / recs[1]["new_run_id"]
    deadline = time.time() + 300
    while time.time() < deadline:
        if (resumed / "audit.jsonl").exists() and any(
                e["event"] == "ticket_outcome" for e in _audit(resumed)):
            break
        time.sleep(0.2)
    later = _audit(resumed)
    # The builder continued its own thread, on the worktree the pause saved,
    # and its change is the candidate. The reviewers run on API keys, and the
    # $0.01 allowance cannot admit them: the plan and the dollars are counted
    # apart, so the run now pauses at its spending threshold.
    [build] = [e for e in later if e["event"] == "build"]
    assert build["files"] == ["src/paginate.py", "test_paginate.py"] and build["tests_passed"]
    [outcome2] = [e for e in later if e["event"] == "ticket_outcome"]
    assert outcome2["status"] == "paused_budget", outcome2
    [stop] = [e for e in later if e["event"] == "budget_exceeded"]
    assert "reviewer" in stop["detail"] and stop["stage"] == "review"
    builder = [e for e in later if e["event"] == "plan_call" and e["role"] == "builder"]
    first_thread = next(e for e in audit if e["event"] == "plan_call"
                        and e["role"] == "builder")["thread_id"]
    assert builder and builder[0]["resumed"] and builder[0]["thread_id"] == first_thread, builder
    # The fix was made once: the resumed thread was not asked to redo it.
    after = [r for r in world.api.responses()
             if "has now resumed" in json.dumps(r["body"].get("input"))]
    calls = [it for it in after[0]["body"]["input"]
             if it.get("type") == "function_call" and it.get("name") == "terminal"]
    assert len(calls) == 1, calls


# Disconnect ends the sign-in and keeps the registration, signing in again reuses it,
# and another ChatGPT account registers anew.
def test_signing_out_keeps_the_registration_and_another_account_registers_anew(plan_journey, tmp_path):
    import secrets

    auth = plan_journey["world"].auth
    page = _page(plan_journey, tmp_path)
    try:
        _connect_plan(page)
        first_client = auth.client_id
        card = page.js("""document.getElementById('plan-disconnect').click();
            (await until(() => document.getElementById('plan-disconnect-yes'))).click();
            await until(() => document.getElementById('plan-connect-other'), 15000);
            const now = document.getElementById('route-chatgpt');
            return {text: now.innerText, msg: now.querySelector('.pmsg').textContent}""")
        assert "OpenAI confirmed the sign-in has ended" in card["msg"]
        assert "Sign in again" in card["text"] and "signs in owner@example.test again" in card["text"]
        assert len(auth.revoked) == 1
        registrations = sum(1 for r in auth.requests if r["path"] == "/api/accounts/authorize")
        page.js("document.getElementById('plan-connect').click();"
                " await until(() => document.getElementById('plan-disconnect'), 30000); return 1")
        assert auth.client_id == first_client and len(auth.registered) == 1
        assert sum(1 for r in auth.requests if r["path"] == "/api/accounts/authorize") == registrations + 1
        _shot(page, "signed-in-again.png")
        # Another ChatGPT account: a new registration on this computer.
        page.js("document.getElementById('plan-disconnect').click();"
                " (await until(() => document.getElementById('plan-disconnect-yes'))).click();"
                " await until(() => document.getElementById('plan-connect-other'), 15000); return 1")
        auth.subject, auth.email = "user-standin-2", "other@example.test"
        auth.client_id = "oaiapp_" + secrets.token_hex(6)
        text = page.js("document.getElementById('plan-connect-other').click();"
                       " await until(() => (document.getElementById('route-chatgpt')?.innerText || '').includes('other@example.test'), 30000);"
                       " await until(() => document.getElementById('plan-disconnect'), 15000);"
                       " return document.getElementById('route-chatgpt').innerText")
        assert "other@example.test" in text and set(auth.registered) == {first_client, auth.client_id}
    finally:
        page.close()


# Sets up the coding trial's team through the page: builder and research on the plan,
# reviewers and coordinator on Anthropic's API, a $3 allowance and no API backup for
# plan roles, pausing on exhaustion.
# Returns: The _routing summary.
def _trial_team(page, journey):
    _plan_profiles(journey, backup=False)
    _describe_and_set_up(page)
    return _routing(page, allowance="3", exhaustion="pause")


# Clicks Start and waits for the run page.
# Returns: The run id.
def _start(page) -> str:
    page.js("document.getElementById('start').click();"
            " await until(() => location.hash.startsWith('#run/'), 30000); return 1")
    return page.js("return location.hash.split('/')[1]")


# With no OpenAI API key exported or saved, the trial team whose builder and research
# run on the plan starts, reaches review, passes every post-run check and integrity, and
# records each plan tool call against the builder's conversation.
@pytest.mark.parametrize("plan_journey", [{"withhold": ["OPENAI_API_KEY"]}], indirect=True)
def test_the_trial_team_runs_with_no_openai_key_anywhere(plan_journey, tmp_path):
    from harness.runtime import provider_keys

    assert "OPENAI_API_KEY" not in os.environ
    assert provider_keys.saved_key("OPENAI_API_KEY") is None
    page = _page(plan_journey, tmp_path)
    try:
        _connect_plan(page)
        team = _trial_team(page, plan_journey)
        run_id = _start(page)
        page.js("await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 300000); return 1", timeout=360)
        assert not page.errors, page.errors
    finally:
        page.close()
    plan, api = _on_plan(team)
    assert plan == [] and "Coordinator" in api, team      # no plan agent has an API backup here
    assert "Security reviewer" in api and "Architecture reviewer" in api, team
    assert not any("Builder" in n or "Research" in n for n in api), "the plan roles are not on a paid route"
    run_dir = _run_dir(plan_journey, run_id)
    audit = _audit(run_dir)
    assert not [e for e in audit if e["event"] == "run_failed"]
    assert {e["role"] for e in audit if e["event"] == "plan_call"} >= {"builder", "rnd_compare"}
    dispatched = [e for e in audit if e["event"] == "call_dispatched"]
    assert dispatched and all(e["model"].startswith("anthropic/") for e in dispatched), dispatched
    saved = json.loads((run_dir / "workflow.json").read_text())["parameters"]["agents"]
    assert {e["route"] for a in ("builder-a", "research") for e in saved[a]["chain"]} == {"chatgpt"}
    assert not (run_dir / "billing.jsonl").exists() or not (run_dir / "billing.jsonl").read_text().strip()
    # Post-run validation: every check holds, the run is integrity-passed and
    # its process exits 0: the plan roles through the plan runtime, the API
    # roles through the egress proxy.
    failed = [v["invariant"] for e in audit if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], failed
    from harness.decide import integrity

    assert integrity.state(run_dir)["state"] == "passed"
    assert plan_journey["state"].started[run_id].process.wait(timeout=120) == 0
    [routes] = [e for e in audit if e["event"] == "billing_routes"]
    assert routes["policy"] == "chains"
    assert {r["kind"] for r in routes["chain_routes"] if r["agent"] in ("builder-a", "research")} == {"plan"}
    # Every role whose chain is the plan is on it: the builder and research,
    # and the conditional roles if they run.
    on_plan = {r for r, _m in routes["plan_roles"]}
    assert {"builder", "rnd_compare"} <= on_plan, routes["plan_roles"]
    assert all(m.startswith("openai/") for _r, m in routes["plan_roles"]), routes["plan_roles"]
    # Each of the builder's plan tool calls has a guard record naming this
    # run, the builder and its conversation, the one its span records.
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    [build] = [s for s in spans if s["role"] == "builder" and not s.get("tool_name")]
    assert build["attributes"]["harness.billing"] == "plan"
    calls = [s for s in spans if s.get("parent_span_id") == build["span_id"]
             and s.get("tool_name") not in (None, "message")]
    hooks = [json.loads(x) for x in (run_dir / "hooks.jsonl").read_text().splitlines()]
    mine = [h for h in hooks if h["conversation_id"] == build["conversation_id"]]
    assert calls and len(mine) == len(calls), (len(mine), len(calls))
    assert {(h["run_id"], h["role"]) for h in mine} == {(run_id, "builder")}
    [record] = [e for e in audit if e["event"] == "plan_call" and e["role"] == "builder"]
    assert record["call_id"] == build["attributes"]["harness.plan.call_id"]
    assert record["conversation_id"] == build["conversation_id"]


# When the Anthropic key the API roles need is removed after setup, Start refuses naming
# Anthropic, no run starts, and no plan request is made.
@pytest.mark.parametrize("plan_journey", [{"withhold": ["OPENAI_API_KEY"]}], indirect=True)
def test_the_trial_team_without_its_anthropic_key_is_refused_before_any_inference(plan_journey, tmp_path):
    from harness.runtime import provider_keys

    page = _page(plan_journey, tmp_path)
    try:
        _connect_plan(page)
        _trial_team(page, plan_journey)
        # The key the API roles need goes, after setup and before Start.
        provider_keys.delete("anthropic")
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ["HASKAP_JOURNEY_WITHHOLD_KEYS"] = "OPENAI_API_KEY ANTHROPIC_API_KEY"
        plan_requests = len(plan_journey["world"].api.requests)
        refused = page.js("document.getElementById('start').click();"
                          " const p = await until(() => document.querySelector('#actionbar [data-part=error-box]'), 30000);"
                          " return [p.innerText, location.hash]")
    finally:
        page.close()
    text, where = refused
    assert where.startswith("#setup/"), "nothing started"
    assert "Anthropic" in text, text
    runs = plan_journey["tmp"] / "runs"
    started = [d.name for d in runs.iterdir() if (d / "audit.jsonl").exists()
               and any(e["event"] == "run_start" for e in _audit(d))] if runs.exists() else []
    assert started == [], "no run was started (the conversation's own turns are spec runs)"
    assert len(plan_journey["world"].api.requests) == plan_requests, "no plan request after Start"
