# tests/ui/test_planner_everywhere_ui.py
# Purpose: Checks in a real Chrome what Haskap's conversation now offers: it is listed
#   in the sidebar with the run of its plan; Haskap's questions ask where it runs (this
#   computer, or a machine every step can run on) and a second connection for a step whose
#   entry takes two, its plan says them, and Start passes both to `harness host run`; a guest
#   brought in by @mention that could not answer at its plan's limit says when the limit resets
#   and asks again on Retry once it has; and the run page's Resume offers where the steps still
#   to run go.
# Used by: pytest (scripts/run_tests.py collects it).
# The planner's client is the stand-in of tests/support/planner_standin.py; `harness host` is
#   never started (host_spawn records each argv); nothing reaches a provider.

from __future__ import annotations

import json

import pytest

from tests.support import planner_standin, signin
from tests.support.browser import CHROME
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

CLAUDE = planner_standin.CONNECTION
CHATGPT = "chatgpt/gpt-6-luna"
TWO = [{"ref": CLAUDE, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
        "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""},
       {"ref": CHATGPT, "route": "chatgpt", "route_name": "ChatGPT", "model": "gpt-6-luna",
        "connection": "chatgpt_sub", "connection_name": "ChatGPT plan", "works": True, "why": ""}]
TASK = {"title": "Review the change", "goal": "A second opinion on the change",
        "done_when": ["one verdict"], "kill_criteria": ["no change to review"],
        "assumptions": ["the change is on the branch"],
        "plan": [{"entry": "ralph-orchestrator", "entry_point": "review", "does": "review it"}]}


# The world for a plan of Ralph Orchestrator: the stand-in planner proposes it; two connections,
# a machine Lab box; `harness host` recorded, not started. Returns: (state, started argvs,
# the stand-in).
def _plan_world(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.entries import install
    from harness.runtime import child_reaper
    from harness.ui import entries_routes, host_runs

    standin = planner_standin.install(monkeypatch)
    standin.queue.append([("call", "propose_task", TASK), ("text", "Here is a plan.")])
    state = world["state"]
    state.host_runs_root = tmp_path / "host-runs"
    started: list[list[str]] = []

    class _Proc:
        pid = 999999

        def poll(self):
            return 0

    state.host_spawn = lambda argv, **kw: (started.append(list(argv)), _Proc())[1]
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(c) for c in TWO])
    monkeypatch.setattr(entries_routes, "compute_of", lambda m: [
        {"id": "local", "kind": "this_pc", "name": "This PC", "available": True, "why": ""},
        {"id": "m1", "kind": "machine", "name": "Lab box", "available": True, "why": ""}])
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "widgets"})
    host_runs._REQUESTS.clear()
    return state, started, standin


def test_a_plan_runs_on_a_saved_machine_with_a_second_connection_and_is_listed(world, tmp_path,  # noqa: F811
                                                                              monkeypatch):
    from tests.support.browser import Page

    _state, started, standin = _plan_world(world, monkeypatch, tmp_path)
    # Haskap asks first where it runs and the second connection; then it proposes the plan.
    standin.queue.insert(0, [("call", "ask_questions", {"questions": [
        {"question": "Where should it run?", "sets": "machine", "options": [
            {"label": "Lab box", "value": "m1"}, {"label": "This PC", "value": "local"}]},
        {"question": "A second reviewer's connection?", "sets": "second_model", "options": [
            {"label": "GPT-6 Luna on your ChatGPT plan", "value": CHATGPT},
            {"label": "None", "value": "none"}]},
        {"question": "What should it work on?", "sets": "works_on", "options": [
            {"label": "A copy of your project", "value": "project"},
            {"label": "Nothing", "value": "empty"}]}]}), ("text", "Questions first.")])
    from tests.support.standin import FULL, TOKEN

    world["state"].github_connect(TOKEN)
    assert world["state"].github_select(FULL).get("ok")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("""const i = await until(() => document.getElementById('input'), 30000);
            await until(() => document.getElementById('planner-catalog'), 30000);
            i.value = 'Review my change'; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => !document.getElementById('send').disabled, 30000);
            document.getElementById('send').click();
            await until(() => document.getElementById('np-survey'), 60000);
            for (let k = 0; k < 3; k++) {
              (await until(() => document.querySelector('#np-survey .np-survey-opt[data-n="1"]'), 15000)).click();
              await new Promise(r => setTimeout(r, 150)); }
            await until(() => location.hash.startsWith('#planner/planner-')
              && document.querySelector('#plan-card[data-flow=host] #plan-start'), 60000); return 1""", timeout=120)
        card = page.js("""await until(() => document.querySelector('#plan-card [data-part=plan-setup]'), 30000);
            const c = document.getElementById('plan-card');
            return {setup: c.querySelector('[data-part=plan-setup]').innerText,
                    forms: c.querySelectorAll('select, input[type=radio], fieldset').length, text: c.innerText}""")
        page.js("await until(() => { const c = document.getElementById('plan-card');"
                " return c && c.innerText.includes('Start run') && !document.getElementById('plan-start').disabled; }, 30000);"
                " document.getElementById('plan-start').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 30000)"
                ".catch(e => { throw new Error('not started: ' + (document.querySelector('[data-part=plan-start-said]') || {}).textContent"
                " + ' | ' + document.getElementById('plan-blocked').textContent); }); return 1")
        page.js("await loadSidebar(); return 1")
        side = page.js("""return [...document.querySelectorAll('#side [data-part=side-row]')]
            .map(r => [r.dataset.kind, r.querySelector('.l').textContent])""")
        page.size(390, 844)
        phone = page.js("return [document.documentElement.scrollWidth, innerWidth]")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Both models are on plans, which spend no money: no dollar limit (host_runs.may_spend).
    assert card["setup"] == ("claude-haiku-5-5 on Claude plan and gpt-6-luna on ChatGPT plan · "
                             "Lab box · works on a copy of your project · from your answers"), card
    assert card["forms"] == 0 and "Where it runs" not in card["text"]
    [argv] = started
    assert argv[argv.index("--machine") + 1] == "m1"
    assert argv[argv.index("--second-model") + 1] == CHATGPT
    assert ["planner", "Review the change"] in side, side
    # (A run lives in its conversation: no row of its own.)
    assert not any(k == "entryrun" for k, _ in side), side
    assert phone[0] <= phone[1] + 1, phone


def test_a_guest_at_its_limit_says_when_and_retries(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.haskap_agents import hosting
    from tests.support.browser import Page

    _state, _started, standin = _plan_world(world, monkeypatch, tmp_path)
    from tests.support.standin import FULL, TOKEN

    world["state"].github_connect(TOKEN)
    assert world["state"].github_select(FULL).get("ok")
    reset = 1_900_000_000.0
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE, CHATGPT])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/")
        page.js("""const i = await until(() => document.getElementById('input'), 30000);
            await until(() => document.getElementById('planner-catalog'), 30000);
            i.value = 'Review my change'; i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => !document.getElementById('send').disabled, 30000);
            document.getElementById('send').click();
            await until(() => document.querySelector('#plan-card #plan-start'), 60000); return 1""",
                timeout=120)
        # The guest's plan is at its limit: its card says when it resets; nothing is sent.
        limited = {"route": "chatgpt", "route_name": "ChatGPT plan",
                   "limit": {"limited": True, "reset_at": reset, "unknown_reset": False}}
        # Every model at its limit: an agent at one moves to the next on its list
        # (groupchat.on_backups), so here none is left to move to.
        monkeypatch.setattr(hosting, "limit_now", lambda ref: limited)
        before = len(standin.opened)
        page.js("""const i = document.getElementById('input'); await until(() => !document.getElementById('send').disabled, 15000);
            i.value = '@Critic what could go wrong?'; i.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=np-guest-retry]'), 30000); return 1""")
        card = page.js("return document.querySelector('[data-part=np-guest-failed]').innerText")
        sent_while_limited = len(standin.opened) - before
        # It has reset: Retry asks it again.
        monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
        standin.queue.append([("call", "give_verdict", {"verdict": "concerns", "summary": "Thin tests."}),
                              ("text", "Done.")])
        page.js("""document.querySelector('[data-part=np-guest-retry-button]').click();
            await until(() => [...document.querySelectorAll('.np-msg[data-who=guest]')].some(m => /Done/.test(m.innerText)), 30000);
            await new Promise(r => setTimeout(r, 500)); return 1""")
        after = page.js("""return {retry: !!document.querySelector('[data-part=np-guest-retry-button]'),
            notices: [...document.querySelectorAll('[data-part=np-notice]')].map(n => n.innerText)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "could not answer" in card and "Resets " in card and "Nothing was sent" in card, card
    assert sent_while_limited == 0
    # Answered on Retry: it stayed in the chat and answered; no retry is left to press.
    assert not after["retry"], after
    # Its one quiet line, with its model (Spread on by default since df902b87); no line about
    # the limit.
    assert len(after["notices"]) == 1 and after["notices"][0].startswith("Critic joined · "), after


def test_the_run_page_resumes_on_a_saved_machine(world, tmp_path, monkeypatch):  # noqa: F811
    from tests.support.browser import Page

    state, started, _standin = _plan_world(world, monkeypatch, tmp_path)
    rid = "host-20261114-000000-abcdef"
    d = state.host_runs_root / rid / "host"
    d.mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"run_id": rid, "model": CLAUDE, "max_usd": 1.0}), encoding="utf-8")
    (d / "workflow.json").write_text(json.dumps({
        "format": "haskap-host/1", "name": "x", "start": "run",
        "nodes": [{"id": "run", "type": "entry", "entry": "gitleaks", "entry_point": "scan"}],
        "edges": []}), encoding="utf-8")
    (d / "status.json").write_text(json.dumps({"status": "paused", "reason": "person"}), encoding="utf-8")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, f"/#entryrun/{rid}")
        options = page.js("""const s = await until(() => document.querySelector('[data-part=entry-run-compute]'), 30000);
            return [...s.options].map(o => [o.value, o.textContent, o.disabled])""")
        page.js("""const s = document.querySelector('[data-part=entry-run-compute]'); s.value = 'm1';
            document.querySelector('[data-control=resume]').click();
            await until(() => document.querySelector('[data-part=run-said]') && document.querySelector('[data-part=run-said]').textContent !== '…', 15000); return 1""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert [o[0] for o in options] == ["local", "m1"] and options[1][1] == "Lab box", options
    argv = started[-1]
    assert argv[argv.index("resume") + 1] == rid and argv[argv.index("--machine") + 1] == "m1"
