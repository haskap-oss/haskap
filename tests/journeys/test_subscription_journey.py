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
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import earlier_planner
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


# Opens ChatGPT's Connect pop-up from its line in Connect another (a connection not connected is
# a line there whose Connect opens the pop-up with its sign-in: cf143f62) and waits for the
# element `ready` (an id) in it.
# Returns: the pop-up's ChatGPT part's text.
def _open_connect(page, ready="plan-connect"):
    return page.js("(await until(() => document.getElementById('connect-chatgpt'), 15000)).click();"
                   f" await until(() => document.querySelector('.modal #route-chatgpt #{ready}'), 15000);"
                   " return document.getElementById('route-chatgpt').innerText")


# Connects the ChatGPT plan on Settings, Models (Connect, then Continue with ChatGPT in its
# pop-up, approved on the stand-in in a new tab); once connected it is a row in Connected.
# Returns: (the ChatGPT pop-up's text before, its row's text after connecting).
def _connect_plan(page):
    # The repository chosen, its sheets closed and the start page drawn again.
    page.js("await until(() => document.getElementById('target-name') && document.getElementById('target-name').textContent.includes('acme/widgets')"
            " && !document.querySelector('.modal')"
            " && (document.getElementById('home-project') || document.querySelector('[data-part=first-run-step]')), 30000);"
            " document.getElementById('nav-settings').click(); return 1")
    before = _open_connect(page)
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
            f" {earlier_planner.start_js('Pagination drops the last partial page in total_pages.')}"
            " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000);"
            f" {earlier_planner.IDLE}"
            f" {earlier_planner.say_js('No pages; raise ValueError.')}"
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


# Disconnect ends the sign-in and keeps the registration, signing in again reuses it,
# and another ChatGPT account registers anew.
def test_signing_out_keeps_the_registration_and_another_account_registers_anew(plan_journey, tmp_path):
    import secrets

    auth = plan_journey["world"].auth
    page = _page(plan_journey, tmp_path)
    try:
        _connect_plan(page)
        first_client = auth.client_id
        # Disconnected, ChatGPT is a line in Connect another again, saying what happened; its
        # pop-up offers the same account again, or another.
        msg = page.js("""document.getElementById('plan-disconnect').click();
            (await until(() => document.getElementById('plan-disconnect-yes'))).click();
            return (await until(() => document.querySelector('#connect-row-chatgpt #msg-chatgpt'), 15000)).textContent""")
        assert "OpenAI confirmed the sign-in has ended" in msg
        text = _open_connect(page, "plan-connect-other")
        assert "Sign in again" in text and "signs in owner@example.test again" in text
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
                " await until(() => document.getElementById('connect-row-chatgpt'), 15000); return 1")
        _open_connect(page, "plan-connect-other")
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

