# tests/ui/test_entry_run_ui.py
# Purpose: Checks in a real Chrome starting a run from Haskap's plan card and its run's page
#   (page/plan.js, page/entry_run.js): Start run opening the run's page, its status line and tabs
#   (Chat with Haskap's updates, Workflow's live graph, Deliverables by entry opened in a pop-up,
#   Activity with its totals), the run waiting for the person with its question, a request for
#   changes needing a note, Approve ending it; and the Results tab drawing a .glb
#   result in the sealed 3D viewer frame (WebGL on SwiftShader). Nothing scrolls sideways on a
#   phone. The host itself is not run here (tests/ui/test_entry_start.py checks what is started;
#   a host-written run folder stands in for it).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_start import _arg, _Proc, _waiting
from tests.ui.test_model3d_viewer import glb_run

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

from tests.support.shots import shots_folder

SHOTS = shots_folder("run-page")


def _shot(page, name: str, width: int = 1280) -> None:
    if SHOTS.name:
        page.screenshot(SHOTS / name, width)


# WebGL without a GPU.
GL = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader")


# Returns: A signed-in page on the journey's UI (Chrome with extra_args).
def _page(journey, tmp_path, extra_args=()):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome", extra_args=extra_args)
    _signed_in(page, journey)
    return page


# A stand-in for `harness host`: a run writes the folder the host leaves waiting for the
# person; a resume with a decision writes it ended. Returns: the argvs it was given.
def _fake_host(state, root: Path) -> list[list[str]]:
    seen: list[list[str]] = []

    def spawn(argv, **kw):
        seen.append(list(argv))
        act = argv[argv.index("host") + 1]
        if act == "run":
            _waiting(root, _arg(argv, "--run-id"))
        elif act == "resume":
            d = root / argv[argv.index("resume") + 1]
            (d / "host" / "status.json").write_text(json.dumps({
                "status": "ended", "outcome": "completed",
                "detail": "the workflow reached its end"}))
            with open(d / "audit.jsonl", "a") as fh:
                fh.write(json.dumps({"ts": "2026-11-14T10:01:00Z", "event": "host_step",
                                     "node": "approve", "node_type": "person",
                                     "outcome": "accept", "detail": "the person chose approve"})
                         + "\n")
                fh.write(json.dumps({"ts": "2026-11-14T10:01:01Z", "event": "host_ended",
                                     "kind": "completed",
                                     "detail": "the workflow reached its end"}) + "\n")
        return _Proc(argv)

    state.host_spawn = spawn
    return seen


# Start run on Haskap's plan card (runs start only from Haskap's plan) opens the run's page: its
# status line (in a card) and its tabs (as the Catalog's). Chat has Haskap's updates (its entry started and finished, Haskap's
# checks, the decision it waits for); Workflow its live graph; Deliverables its report by entry,
# opened in a centred pop-up as the Catalog's and downloadable from its viewer; Activity every signal with its totals. The decision
# waits above the tabs; asking for changes needs a note; Approve ends it as Finished, and its row
# in the sidebar says so. The sidebar's Catalog is not marked on a run's page.
def test_start_a_plan_and_decide_on_its_run(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    standin = planner_standin.install(monkeypatch)
    standin.queue.append([("call", "propose_task", {
        "title": "Look for leaked secrets", "goal": "No secret in the project",
        "kill_criteria": ["a secret is found"], "plan": [
            {"entry": "gitleaks", "entry_point": "scan", "does": "look for secrets"}]}),
        ("text", "Here is the plan.")])
    page = _page(journey, tmp_path)
    try:
        page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
                connection: '""" + planner_standin.CONNECTION + """'});
            location.hash = '#planner/' + r.id;
            await until(() => document.querySelector('#plan-card #plan-start') && !document.getElementById('plan-start').disabled, 30000);
            document.getElementById('plan-start').click();
            await until(() => location.hash.startsWith('#entryrun/'), 15000);
            await until(() => document.querySelector('[data-part=entry-run-decide]'), 20000);
            await until(() => document.querySelectorAll('[data-part=entry-run-chat] .er-msg').length >= 2, 20000);
            return 1""", timeout=120)
        assert seen[0][seen[0].index("host") + 1] == "run"
        got = page.js("""const p = document.querySelector('[data-part=entry-run]');
            return {state: p.querySelector('[data-part=entry-run-state]').innerText,
              status: p.querySelector('[data-part=entry-run-status]').innerText,
              tabs: [...p.querySelectorAll('[data-part=entry-run-tabs] [role=tab]')].map(t => [t.innerText, t.getAttribute('aria-selected')]),
              chat: p.querySelector('[data-part=entry-run-chat]').innerText,
              composer: !!p.querySelector('[data-part=entry-run-composer] .box textarea'),
              inChat: !!p.querySelector('[data-part=entry-run-chat] [data-part=entry-run-state]'),
              above: [...p.children].slice(0, [...p.children].indexOf(p.querySelector('[data-part=entry-run-tabs]')))
                .filter(x => x.offsetHeight).map(x => x.dataset.part),
              heading: (h => h && {tag: h.tagName, text: h.innerText})(p.querySelector('[data-part=entry-run-title]')),
              // The heading in the column, clear of the title in the gutter, the status card and the chat.
              clear: (() => { const r = e => e.getBoundingClientRect(), h = r(p.querySelector('[data-part=entry-run-title]')),
                  t = r(document.getElementById('title')), s = r(p.querySelector('[data-part=entry-run-status]')),
                  c = r(p.querySelector('[data-part=entry-run-chat]'));
                const meet = (a, b) => a.width && b.width && a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
                return !meet(h, t) && h.bottom <= s.top && h.bottom <= c.top; })(),
              crumbs: p.querySelector('[data-part=entry-run-crumbs]').innerText,
              title: document.getElementById('title').textContent,
              text: p.innerText,
              nav: document.getElementById('nav-catalog').getAttribute('aria-current'),
              look: {status: getComputedStyle(p.querySelector('[data-part=entry-run-status]')).borderTopStyle,
                tabsRound: getComputedStyle(p.querySelector('[data-part=entry-run-tabs]')).borderTopLeftRadius,
                chosenBg: getComputedStyle(p.querySelector('[data-part=entry-run-tabs] [aria-selected=true]')).backgroundColor
                  !== getComputedStyle(p.querySelector('[data-part=entry-run-tabs]')).backgroundColor}}""")
        # Above the tabs, as the mockup has them: the way back to the plan's conversation, the
        # run's title (the plan's task's) and one status line, no more.
        assert got["above"] == ["entry-run-crumbs", "entry-run-title", "entry-run-status"], got["above"]
        assert got["heading"] == {"tag": "H2", "text": "Look for leaked secrets"} and got["clear"], got
        assert " ".join(got["crumbs"].split()) == "Conversation / Run" and got["title"] == "Look for leaked secrets"
        assert "Back to the catalog" not in got["text"] and "posts its updates here" not in got["text"]
        # Where it is, in the chat as Haskap's last message: the question, why, the buttons.
        assert got["inChat"] and "Keep it?" in got["state"] and "Ask every time" in got["state"]
        assert "Waiting for your decision" in got["status"] and "gitleaks" in got["status"]
        assert got["tabs"] == [["Chat", "true"], ["Workflow", "false"], ["Deliverables", "false"],
                               ["Activity", "false"]], got["tabs"]
        # As the mockup draws them: the status line in a card, the tabs as the Catalog's.
        assert got["look"] == {"status": "solid", "tabsRound": "14px", "chosenBg": True}, got["look"]
        assert "gitleaks started in its sandbox" in got["chat"], got["chat"]
        # (Updates that follow one another are one message.)
        assert "gitleaks started in its sandbox. gitleaks finished. Haskap's checks passed." in got["chat"], got["chat"]
        assert got["composer"]
        # A note from the chat box goes to the step that runs next, as a note card; an @mention
        # asks Haskap to put that agent in, with Approve and Not now.
        say = """const box = document.querySelector('[data-part=entry-run-composer] textarea');
            box.value = TEXT; box.dispatchEvent(new Event('input', {bubbles: true}));
            box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            await until(() => UNTIL, 20000); return 1"""
        page.js(say.replace("TEXT", repr("Look at the tests folder too."))
                .replace("UNTIL", "document.querySelector('[data-part=entry-run-note-card]')"))
        page.js(say.replace("TEXT", repr("@critic is the report sound?"))
                .replace("UNTIL", "document.querySelector('[data-part=entry-run-proposal] [data-decision=approve]')"))
        talk = page.js("""const c = document.querySelector('[data-part=entry-run-chat]');
            return {note: c.querySelector('[data-part=entry-run-note-card]').innerText,
              prop: c.querySelector('[data-part=entry-run-proposal]').innerText,
              box: document.querySelector('[data-part=entry-run-composer] textarea').value}""")
        assert "Note for" in talk["note"] and "Look at the tests folder too." in talk["note"], talk
        assert "Put Critic after gitleaks" in talk["prop"] and "Not now" in talk["prop"], talk
        assert talk["box"] == ""
        _shot(page, "chat.png")
        page.js("document.querySelector('[data-part=entry-run-proposal] [data-decision=approve]').click();"
                " await until(() => document.querySelector('[data-part=entry-run-proposal]').dataset.status === 'approved', 20000); return 1")
        assert "Approved: it goes in after gitleaks." in page.js(
            "return document.querySelector('[data-part=entry-run-proposal]').innerText")
        rid = page.js("return location.hash.split('/')[1]")
        wf = json.loads((state.host_runs_root / rid / "host" / "workflow.json").read_text())
        assert any(n.get("label") == "Critic" for n in wf["nodes"]), wf["nodes"]
        # Deliverables: grouped by entry, the report Haskap shows, opened in a pop-up; Download.
        page.js("document.getElementById('er-tab-deliverables').click();"
                " await until(() => document.querySelector('[data-part=entry-run-deliverable-view] [data-part=entry-run-deliverable-open]'), 20000);"
                " return 1")
        dv = page.js("""const p = document.querySelector('[data-part=entry-run-deliverables]');
            return {list: p.querySelector('.er-dv-list').innerText, totals: p.querySelector('[data-part=entry-run-deliverables-totals]').innerText,
              download: !!p.querySelector('[data-part=entry-run-deliverable-view] [data-part=result-download]'),
              menu: p.querySelectorAll('[data-part=entry-run-deliverables-show]').length}""")
        assert "gitleaks" in dv["list"] and "report" in dv["list"], dv
        # (Its findings, declared and not made by this stand-in run, are still to come.)
        assert dv["totals"].startswith("1 of 2 deliverables so far") and dv["download"] and dv["menu"] == 1
        page.js("document.querySelector('[data-part=entry-run-deliverable-open]').click();"
                " await until(() => /All good\\./.test((document.querySelector('[data-part=entry-run-deliverable-popup] [data-part=result]') || {}).innerText || ''), 20000); return 1")
        pop = page.js("""const w = document.querySelector('[data-part=entry-run-deliverable-popup]'), r = w.querySelector('.sheet').getBoundingClientRect();
            const card = w.querySelector('[data-part=result]');
            return {text: w.innerText, centred: Math.abs((r.left + r.right) / 2 - innerWidth / 2) < 4,
              head: [...w.querySelector('.er-pop-head').children].map(x => x.innerText),
              by: w.querySelector('[data-part=pop-by]').innerText,
              box: getComputedStyle(card).borderTopStyle,
              foot: [...w.querySelectorAll('.foot2 button')].filter(b => b.getClientRects().length).map(b => b.innerText)}""")
        assert "All good." in pop["text"] and pop["centred"], pop
        # The Catalog's pop-up: the name and Close in one row, what it is under it, the report itself
        # with no box round it and no bar of buttons at the foot (Download is in the viewer beside).
        assert pop["head"] == ["report", "Close"] and "gitleaks" in pop["by"], pop
        assert pop["box"] == "none" and pop["foot"] == [], pop
        _shot(page, "deliverable-popup.png")
        page.js("document.querySelector('[data-part=entry-run-deliverable-popup] [data-part=pop-close]').click(); return 1")
        _shot(page, "deliverables.png")
        # Activity: every signal, newest first, with its totals and one Show menu.
        page.js("document.getElementById('er-tab-activity').click();"
                " await until(() => document.querySelector('[data-part=entry-run-activity-feed] li'), 20000); return 1")
        act = page.js("""const p = document.querySelector('[data-part=entry-run-activity]');
            return {feed: [...p.querySelectorAll('[data-part=entry-run-activity-feed] li')].map(l => l.dataset.kind),
              totals: p.querySelector('[data-part=entry-run-activity-totals]').innerText,
              events: [...p.querySelectorAll('[data-part=entry-run-events] li')].map(l => l.textContent)}""")
        assert "check" in act["feed"] and "Haskap checks" in act["totals"], act
        assert any("Haskap's checks passed" in e for e in act["events"])
        _shot(page, "activity.png")
        # Workflow: the live graph.
        page.js("document.getElementById('er-tab-workflow').click();"
                " await until(() => /gitleaks/.test((document.querySelector('[data-part=entry-run-graph] svg') || {}).textContent || ''), 20000);"
                " await new Promise(r => setTimeout(r, 800)); return 1")
        graph = page.js("return document.querySelector('[data-part=entry-run-graph]').parentElement.innerText")
        assert "Sign in" not in graph and "could not" not in graph, graph
        _shot(page, "workflow.png")
        # A run belongs to its conversation: the sidebar's Catalog is not marked on its page.
        assert got["nav"] is None, got["nav"]
        page.js("document.querySelector('[data-part=entry-run-decide] [data-decision=revise]').click(); return 1")
        assert "Say what to change" in page.js("return document.querySelector('[data-part=entry-run-said]').innerText")
        assert len(seen) == 1
        page.size(390, 844)
        page.js("document.getElementById('er-tab-chat').click(); return 1")
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        # On a phone too, the title ends before the status card, which ends before the chat.
        assert page.js("""const r = s => document.querySelector(s).getBoundingClientRect();
            return r('[data-part=entry-run-title]').bottom <= r('[data-part=entry-run-status]').top
              && r('[data-part=entry-run-status]').bottom <= r('[data-part=entry-run-chat]').top""")
        _shot(page, "chat-phone.png", 390)
        page.size(1280, 900)
        page.js("document.querySelector('[data-part=entry-run-decide] [data-decision=approve]').click();"
                " await until(() => /Finished/.test(document.querySelector('[data-part=entry-run-state-words]').innerText), 20000); return 1")
        assert _arg(seen[-1], "--decision") == "approve"
        # Its row in the sidebar: its task's title, then where the run is now (not "Started" for
        # ever), as the mockup has it ("A small metroidvania · running"); never its id.
        row = page.js("""const id = location.hash.split('/')[1];
            const r = await until(() => { const x = document.querySelector('.side [data-part=side-row][data-kind=entryrun][data-id="' + id + '"]');
              return x && /finished/.test(x.innerText) && x; }, 30000);
            return {label: r.querySelector('.l').innerText, meta: r.querySelector('.m').innerText, dot: r.dataset.state}""")
        assert " ".join(row["label"].split()) == "Look for leaked secrets · finished" and row["dot"] == "ok", row
        assert row["meta"].startswith("Started ") and "host-" not in row["label"] + row["meta"], row
        assert not page.errors, page.errors
    finally:
        page.close()


# The Results tab draws a .glb result in the sealed 3D viewer frame from bytes the page sent it.
def test_a_glb_result_is_drawn_in_the_sealed_viewer(journey, tmp_path):
    glb_run(journey["state"].runs_root)
    page = _page(journey, tmp_path, GL)
    try:
        # The Results panel as a run's page draws it (page/results.js, the host run page's).
        page.js("const p = document.createElement('div'); document.getElementById('thread').append(p); resultsPanel({run_id: 'run-g1'}, p);"
                " await until(() => document.querySelector('[data-part=result-model3d][data-drawn]'), 60000); return 1")
        got = page.js("""const f = document.querySelector('[data-part=result-model3d]');
            return {drawn: f.dataset.drawn, sandbox: f.getAttribute('sandbox'), src: f.getAttribute('src'),
              said: document.querySelector('[data-part=result-model3d-said]').innerText,
              download: !!f.parentElement.querySelector('[data-part=result-download]')}""")
        assert got["drawn"] == "true", got
        assert got["sandbox"] == "allow-scripts" and got["src"] == "/model3d-frame/index.html"
        assert "1 part, 1 triangle." in got["said"] and got["download"]
        assert not page.errors, page.errors
    finally:
        page.close()


# A running run whose entry asked the person a question (harness.entries.ask_person): its page
# shows a question card with the choices as buttons and a box for words of one's own; a choice
# with a note is the person's answer, recorded for the run, and the page fits a phone.
def test_a_running_runs_question_card(journey, tmp_path):
    import subprocess
    import sys

    from harness.entries import ask_person

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _waiting(state.host_runs_root, "host-20261115-100000-cccccc",
                 entry="academic-research-skills")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}))
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               d.name], start_new_session=True)
    (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}))
    q = ask_person.ask(d, "Which research question do you want to pursue?",
                       [{"label": "Question A", "detail": "narrower, one country"},
                        "Question B"], entry_id="academic-research-skills")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=entry-run-question]'), 20000); return 1")
        got = page.js("""const c = document.querySelector('[data-part=entry-run-question]');
            return {text: c.innerText, choices: [...c.querySelectorAll('[data-choice]')].map(b => b.innerText),
                    lead: document.querySelector('[data-part=entry-run-state]').innerText}""")
        assert "Question: Which research question do you want to pursue?" in got["text"]
        assert got["choices"][0].startswith("Question A") and "narrower" in got["choices"][0]
        assert "The run is held until you answer" in got["lead"]
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("const c = document.querySelector('[data-part=entry-run-question]');"
                " const box = c.querySelector('[data-part=entry-run-answer]'); box.value = 'with recent data';"
                " box.dispatchEvent(new Event('input'));"
                " c.querySelector('[data-choice=\"0\"]').click();"
                " await until(() => /Sent/.test(document.querySelector('[data-part=entry-run-said]').innerText), 20000); return 1")
        got = ask_person.take(d, q["id"])
        assert got["answer"] == "Question A\n\nwith recent data" and got["choice"] == 0
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()


# A running run whose browser (harness.runtime.browser_relay) was stopped before a login: its
# page lists the pages the browser visited, with what was refused, and asks for the approval;
# Approve records the person's answer for the run (harness.entries.browser_approval), which no
# approval mode gives.
def test_a_running_runs_browser_pages_and_its_approval(journey, tmp_path):
    import subprocess
    import sys

    from harness.entries import browser_approval
    from harness.runtime import browser_relay

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _waiting(state.host_runs_root, "host-20261115-100000-bbbbbb", entry="browser-use")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}))
    # Its driver: a stand-in for `harness host` driving this run (a run is running only while the
    # process its record names is the one driving it).
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               d.name], start_new_session=True)
    (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}))
    rec = browser_relay.Record(d / browser_relay.RECORD, entry_id="browser-use", launch="L1")
    rec.add({"kind": "page", "status": "opened", "url": "https://shop.example/", "request": "r1",
             "n": 1, "limit": 20})
    rec.add({"kind": "page", "status": "answered", "url": "https://shop.example/",
             "request": "r1", "http_status": 200})
    rec.add({"kind": "page", "status": "refused", "url": "http://10.0.0.1/",
             "why": "10.0.0.1, a private address"})
    browser_approval.ask(d, {"id": "b1-abc", "action": "login", "url": "https://shop.example/",
                             "what": "Sign in"}, "browser-use")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=entry-run-browser-approval]'), 20000);"
                " await until(() => document.querySelector('[data-part=entry-run-browser]'), 20000); return 1")
        got = page.js("""return {ask: document.querySelector('[data-part=entry-run-browser-approval]').innerText,
            pages: [...document.querySelectorAll('[data-part=entry-run-browser] li')].map(l => l.innerText),
            head: document.querySelector('[data-part=entry-run-browser] h4').innerText}""")
        assert "about to make a login on https://shop.example/" in got["ask"]
        assert "Pages its browser visited (1 of the 20 left to the run)" in got["head"]
        assert any("Visited https://shop.example/ (200)" in p for p in got["pages"]), got
        assert any("Refused http://10.0.0.1/" in p and "private address" in p
                   for p in got["pages"]), got
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("document.querySelector('[data-part=entry-run-browser-approval] [data-decision=approve]').click();"
                " await until(() => /Approved/.test(document.querySelector('[data-part=entry-run-said]').innerText), 20000); return 1")
        assert browser_approval.take(d, "b1-abc")["decision"] == "approve"
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()


# A run that stopped because something was not connected offers Connect in place on its page:
# a connection that makes images (refused by the proxy) and its entry's own account (named by
# its failure), each opening its own Connect pop-up; nothing scrolls sideways on a phone.
def test_a_run_that_needed_a_connection_offers_connect_in_place(journey, tmp_path,
                                                                monkeypatch):
    from harness.runtime import images
    from harness.ui import run_connect

    monkeypatch.setattr(run_connect, "_connected", lambda pid: False)
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _waiting(state.host_runs_root, "host-20261120-100000-cccccc", entry="podcastfy")
    (d / "host" / "status.json").write_text(json.dumps({
        "status": "ended", "outcome": "failed",
        "detail": "Podcastfy failed: its ElevenLabs voices need your ElevenLabs account"}))
    (d / "proxy.jsonl").write_text(json.dumps({"status": 403, "reason": images.CONNECT}) + "\n")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=entry-run-connect]'), 20000);"
                " return 1")
        rows = page.js("return [...document.querySelectorAll('[data-part=entry-run-connect-row]')]"
                       ".map(r => [r.dataset.kind, r.dataset.route || r.dataset.account, r.innerText])")
        assert [(k, w) for k, w, _t in rows] == [("provider", "openai"),
                                                 ("provider", "openrouter"),
                                                 ("account", "elevenlabs")], rows
        assert "needs your ElevenLabs, which isn’t connected" in rows[2][2]
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("document.querySelector('[data-account=elevenlabs] [data-part=entry-run-connect-button]').click();"
                " await until(() => document.querySelector('[data-part=entry-account-pop]'), 10000); return 1")
        assert "Connect ElevenLabs" in page.js(
            "return document.querySelector('[data-part=entry-account-pop]').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
