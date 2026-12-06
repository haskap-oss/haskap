# tests/journeys/test_subscription_journey.py
# Purpose: Connects a ChatGPT plan from Settings through the real UI, signs out, signs in
#   again with the same registration, and registers another account anew.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The UI server is the product. The only stand-ins: OpenAI's sign-in server
# (tests/support/plan_standin.py) and GitHub. Nothing here reaches OpenAI or says anything
# about OpenAI's real service.

from __future__ import annotations

import os
import shutil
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


