# tests/ui/test_entry_service_ui.py
# Purpose: Checks in a real Chrome Hermes Agent's messaging gateway on its page's Setup
#   (page/entry_setup.js, harness.entries.services): with no bot connected there is no Start
#   (nothing on the page starts a run) and it says "Message Hermes from Telegram, Discord or
#   Slack. Connect one below to start." (each bot's Connect in its accounts below); once a bot is connected with who may
#   message it, Haskap starts it on its own (a stand-in gateway process: no model, no bot), its
#   line names the bots and who, and the corner notification says it started answering; Turn
#   off stops it and it stays off across a restart of Haskap, Turn on starts it again; a bot with
#   nobody allowed says "Choose who may message Hermes on …"; its spending limit pauses it and
#   says so in Setup and in the corner; a question it asks while you are away is said in the
#   corner and opens the run's question panel, never answered for you; its runs are listed in
#   the sidebar's Background group. Light and dark, 1280 and 390 wide, with screenshots.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.entries import accounts, services
from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_entry_setup_ui import POP, _installed

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Screenshots go to $HASKAP_TEST_SHOTS/memory-gateway when that is set (tests/support/shots.py).
SHOTS = shots_folder("memory-gateway")


# Takes a screenshot named name into SHOTS, when screenshots are wanted.
def _shot(page, name: str) -> None:
    if SHOTS.parts:
        page.shot(SHOTS / name)
CONN = {"ref": "openai/gpt-4.1-mini", "route": "openai", "route_name": "OpenAI",
        "model": "gpt-4.1-mini", "connection": "api_key", "connection_name": "API key",
        "works": True, "why": ""}
TOKEN = "stand-in-telegram-token-5555"


def _arg(argv, flag):
    return argv[argv.index(flag) + 1]


# A stand-in for `harness host`: a run of the gateway is a real sleeping process whose command
# line names the run (so Stop finds and ends it), with the run's folder as the host keeps it.
def _standin_host(state, root: Path, procs: list):
    def spawn(argv, **kw):
        act = argv[argv.index("host") + 1]
        rid = _arg(argv, "--run-id") if act == "run" else argv[argv.index("resume") + 1]
        d = root / rid / "host"
        d.mkdir(parents=True, exist_ok=True)
        if act == "run":
            wf = json.loads(Path(argv[argv.index("run") + 1]).read_text(encoding="utf-8"))
            (d / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
            (d / "run.json").write_text(json.dumps({
                "run_id": rid, "model": _arg(argv, "--model"),
                "max_usd": float(_arg(argv, "--max-usd")),
                "started": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}), encoding="utf-8")
            (d / "ledger.json").write_text(json.dumps({"usd": 0.0}), encoding="utf-8")
            (root / rid / "audit.jsonl").write_text(json.dumps({
                "ts": "2026-11-21T10:00:00Z", "event": "host_started", "resumed": False}) + "\n", encoding="utf-8")
        (d / "status.json").unlink(missing_ok=True)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host", rid],
                             start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
        (d / "live.json").write_text(json.dumps({"pid": p.pid, "since": time.time()}), encoding="utf-8")
        return p

    state.host_spawn = spawn


@pytest.fixture
def gateway(journey, tmp_path, monkeypatch):
    from harness.entries import schedules
    from harness.runtime import child_reaper

    _installed(monkeypatch, tmp_path)
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    procs: list = []
    _standin_host(state, state.host_runs_root, procs)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [dict(CONN)])
    from harness.ui import entries_routes

    monkeypatch.setattr(entries_routes, "compute_of", lambda m: [
        {"id": "local", "kind": "this_pc", "name": "This computer", "available": True}])
    monkeypatch.setattr(schedules, "_model_for", lambda st, i: CONN["ref"])
    host_runs._REQUESTS.clear()
    services._SEEN.clear()
    yield state, procs
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=10)


def _open(page):
    page.js("location.hash = '#catalog/hermes-agent'; return 1")
    page.js(POP + " await until(() => document.querySelector('[data-part=entry-service]'), 15000);"
            " return 1")


def _redraw(page):
    page.js("location.hash = '#settings/system'; await new Promise(r => setTimeout(r, 300)); return 1")
    _open(page)


def _service(page) -> dict:
    return page.js("""const s = document.querySelector('[data-part=entry-service]');
        return {state: s.dataset.state, line: s.querySelector('[data-part=entry-service-line]').textContent,
                text: s.innerText, turn: (s.querySelector('[data-part=entry-service-turn]') || {}).textContent || '',
                connect: [...s.querySelectorAll('[data-part=entry-service-connect]')].map(b => b.textContent)}""")


def _shoot(page, name):
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}');"
                " await new Promise(r => setTimeout(r, 200)); return 1")
        for w, h in ((1280, 900), (390, 844)):
            page.size(w, h)
            page.js("const s = document.querySelector('[data-part=entry-setup]'); if (s) s.scrollIntoView();"
                    " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
            assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1"), (name, theme, w)
            _shot(page, f"gateway-{name}-{theme}-{w}.png")
    page.js("document.documentElement.removeAttribute('data-theme'); return 1")
    page.size(1280, 900)


def _toast(page, words: str) -> str:
    return page.js("return (await until(() => [...document.querySelectorAll('[data-part=service-toast]')]"
                   f".find(t => t.innerText.includes({json.dumps(words)})), 20000)).innerText")


def test_the_gateway_runs_on_its_own_and_says_where_it_is(journey, gateway):
    state, procs = gateway
    page = _page(journey, journey["tmp"])
    try:
        # No bot: no Start (or any button that starts a run), and what to do.
        _open(page)
        got = _service(page)
        assert got["state"] == "needs_bot", got
        assert got["line"] == ("Message Hermes from Telegram, Discord, Slack or one of 23 more. "
                               "Connect one below to start.")
        # No Connect per platform in the box: each bot's Connect is its account's line below.
        assert got["connect"] == [], got
        assert page.js("return !!document.querySelector('[data-part=entry-account][data-account=telegram] [data-part=entry-account-connect]')")
        assert not got["turn"] and "Start" not in page.js(
            "return document.querySelector('[data-part=entry-setup]').innerText"), got
        assert not page.js("return !!document.querySelector('[data-part=entry-service-start],[data-part=entry-service-open]')")
        _shoot(page, "no-bot")
        # A bot with nobody allowed: it stays off and says to choose who.
        page.js(f"""document.querySelector('[data-part=entry-account][data-account=telegram] [data-part=entry-account-connect]').click();
            await until(() => document.querySelector('[data-part=entry-account-pop]'), 5000);
            const f = [...document.querySelectorAll('[data-part=entry-account-pop] [data-part=entry-account-field]')];
            f[0].value = '{TOKEN}';
            document.querySelector('[data-part=entry-account-save]').click();
            await until(() => /say who may message/.test(document.querySelector('[data-part=entry-account-pop]').innerText), 10000);
            document.querySelector('[data-part=entry-account-pop] [data-part=pop-close]').click(); return 1""")
        services.tick(state)
        assert not procs
        _redraw(page)
        got = _service(page)
        assert got["state"] == "needs_who" and got["line"] == "Choose who may message Hermes on Telegram.", got
        assert got["connect"] == ["Choose who on Telegram"], got
        _shoot(page, "nobody-allowed")
        # Who may message it: Haskap starts it on its own, and says so in the corner.
        page.js("""document.querySelector('[data-part=entry-service-connect]').click();
            await until(() => document.querySelector('[data-part=entry-account-pop]'), 5000);
            const f = document.querySelector('[data-part=entry-account-pop] [data-allows="1"]');
            f.value = '12345';
            document.querySelector('[data-part=entry-account-save]').click();
            await until(() => !document.querySelector('[data-part=entry-account-pop]'), 10000); return 1""")
        assert accounts.connected("telegram")
        assert TOKEN not in page.js("return document.documentElement.outerHTML")
        services.tick(state)
        services.tick(state)
        assert len(procs) == 1 and procs[0].poll() is None
        _redraw(page)
        got = _service(page)
        assert got["state"] == "answering" and got["line"] == "Hermes is answering on Telegram · for 12345", got
        assert got["turn"] == "Turn off" and "Spending limit" in got["text"], got
        assert "Who may talk to it: 12345" in page.js(
            "return document.querySelector('[data-part=entry-account][data-account=telegram]').innerText")
        assert "Hermes is answering on Telegram." in _toast(page, "is answering")
        # Its run is in the sidebar's Background group (not a run you started).
        page.js("await until(() => document.querySelector('[data-part=side-background]'), 15000); return 1")
        assert "Hermes Agent · gateway" in page.js("return document.getElementById('list').innerText")
        _shoot(page, "answering")
        # Turn off: stopped, and off across a restart of Haskap; Turn on: started again.
        page.js("""document.querySelector('[data-part=entry-service-turn]').click();
            await until(() => document.querySelector('[data-part=entry-service][data-state=off]'), 15000); return 1""")
        procs[0].wait(timeout=20)
        services._SEEN.clear()
        services.tick(state)
        assert len(procs) == 1
        got = _service(page)
        assert got["turn"] == "Turn on" and "It stays off until you turn it on" in got["line"], got
        _toast(page, "You turned Hermes off")
        _shoot(page, "off")
        page.js("""document.querySelector('[data-part=entry-service-turn]').click();
            await until(() => document.querySelector('[data-part=entry-service]:not([data-state=off])'), 15000); return 1""")
        assert len(procs) == 2 and procs[1].poll() is None
        assert not page.errors, page.errors
    finally:
        page.close()


def test_its_limit_pauses_it_and_a_question_reaches_you(journey, gateway):
    from harness.entries import ask_person
    from harness.runtime import approval_settings

    state, procs = gateway
    accounts.save("telegram", {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_ALLOWED_USERS": "12345"})
    services.tick(state)
    services.tick(state)
    (run,) = services._load("hermes-agent", "gateway")["runs"]
    folder = state.host_runs_root / run
    page = _page(journey, journey["tmp"])
    try:
        # Away, it asks something that always asks: said in the corner, on its Setup, and the
        # run's question panel has it; nothing answers it, whatever the approval mode.
        approval_settings.save("full_auto")
        q = folder / ask_person.FOLDER / ask_person.PENDING / "q-0001.json"
        q.parent.mkdir(parents=True)
        q.write_text(json.dumps({"id": "q-0001", "question": "May I post this summary to #team?",
                                 "choices": [{"label": "Yes", "detail": ""}, {"label": "No", "detail": ""}],
                                 "other": True, "entry_id": "hermes-agent", "step": "run",
                                 "asked_at": "2026-11-21T10:00:00Z", "max_s": 3600}), encoding="utf-8")
        services.tick(state)
        page.js("location.hash = '#settings/system'; return 1")
        said = _toast(page, "waiting for your answer")
        assert "May I post this summary" in said, said
        _open(page)
        assert _service(page)["state"] == "asking"
        page.js("""[...document.querySelectorAll('[data-part=service-toast]')].find(t => t.innerText.includes('waiting for your answer')).click();
            await until(() => location.hash.startsWith('#entryrun/') && !document.querySelector('[data-part=entry-workflow-sheet]')
              && document.querySelector('[data-part=np-survey]')?.innerText.includes('May I post this summary to #team?'), 20000); return 1""")
        assert q.is_file() and ask_person.take(folder, "q-0001") is None
        _shot(page, "gateway-question-panel-1280.png")
        # Its spending limit: the run pauses at it, Setup and the corner say so.
        (folder / "host" / "status.json").write_text(json.dumps({
            "status": "paused", "reason": "budget", "detail": "the run's allowance is spent"}), encoding="utf-8")
        (folder / "host" / "ledger.json").write_text(json.dumps({"usd": 5.0}), encoding="utf-8")
        os.killpg(procs[0].pid, 9)
        procs[0].wait(timeout=10)
        services.tick(state)
        _toast(page, "paused at its $5.00 spending limit")
        _open(page)
        got = _service(page)
        assert got["state"] == "limit" and got["line"].startswith("Paused: Hermes reached its $5.00 spending limit"), got
        assert "$5.00 spent so far" in got["text"], got
        assert len(procs) == 1
        _shoot(page, "limit")
        assert not page.errors, page.errors
    finally:
        approval_settings.save("ask")
        page.close()
