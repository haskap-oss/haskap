# tests/ui/test_entry_run_ui.py
# Purpose: Checks in a real Chrome starting a run from Haskap's plan card and the run's parts
#   (page/plan.js, page/conversation_run.js, page/entry_run.js): Start run keeping the
#   conversation, with the run's state in the Workspace button and Haskap's card for the decision it
#   waits for; its panel beside the chat (Workflow as the live graph, a deliverable opened in a pop-up,
#   Activity); a request for changes needing a note, Approve ending it; a run
#   started from an entry's page on a page of its own (notes to a step, an agent put in); a
#   browser's login to approve; Connect in place; and the Results viewer drawing a .glb result
#   in the sealed 3D viewer frame (WebGL on SwiftShader). Nothing scrolls sideways on a phone.
#   The host itself is not run here (tests/ui/test_entry_start.py checks what is started; a
#   host-written run folder stands in for it).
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
                "detail": "the workflow reached its end"}), encoding="utf-8")
            with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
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


# Start run on Haskap's plan card (runs start only from Haskap's plan) keeps the conversation: its
# state in the Workspace button, Haskap's card at the end with the decision it waits for (why, from the
# approval mode); Deliverables beside the chat has its report by entry, opened in a centred pop-up
# as the Catalog's and downloadable from its viewer; Activity every signal with its totals;
# Workflow its live graph. Asking for changes needs a note; Approve ends it as Finished, in the
# button and on the conversation's row in the sidebar. The sidebar's Catalog is not marked.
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
        cid = page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
                connection: '""" + planner_standin.CONNECTION + """'});
            location.hash = '#planner/' + r.id;
            await until(() => document.querySelector('#plan-card #plan-start') && !document.getElementById('plan-start').disabled, 30000);
            document.getElementById('plan-start').click();
            await until(() => document.querySelector('[data-part=run-state-card] [data-part=entry-run-decide]'), 20000);
            await until(() => /running now/.test((document.querySelector('[data-part=plan-start-said]') || {}).innerText || ''), 20000);
            return r.id""", timeout=120)
        assert seen[0][seen[0].index("host") + 1] == "run"
        got = page.js("""const c = document.querySelector('[data-part=run-state-card]');
            return {state: c.querySelector('[data-part=entry-run-state]').innerText,
              button: document.querySelector('[data-part=ws-open]').innerText.replace(/\\s+/g, ' ').trim(), hash: location.hash,
              nav: document.getElementById('nav-catalog').getAttribute('aria-current'),
              start: document.getElementById('plan-start').disabled,
              startSaid: document.querySelector('[data-part=plan-start-said]').innerText}""")
        assert got["hash"] == "#planner/" + cid, got
        assert "is done. Everything passed." in got["state"] and "Approve" in got["state"], got
        assert got["button"] == "Workspace · Needs you", got
        # (This version of the plan is running: Start run is not offered twice.)
        assert got["start"] and "running now" in got["startSaid"], got
        # A run belongs to its conversation: the sidebar's Catalog is not marked on its page.
        assert got["nav"] is None, got["nav"]
        # Deliverables: what it made, the report Haskap shows, opened in a pop-up; Download; what is to come.
        page.js("wsPanel || document.querySelector('[data-part=ws-open]').click(); document.querySelector('[data-part=ws-tab][data-tab=deliverables]').click();"
                " await until(() => document.querySelector('[data-part=run-file-open]'), 20000);"
                " return 1")
        dv = page.js("""const p = document.querySelector('[data-part=ws-deliverables]');
            return {list: p.querySelector('[data-part=run-group]').innerText, shown: await until(() => { const t = (p.querySelector('[data-part=run-file-shown]') || {}).innerText || ''; return /All good/.test(t) && t; }, 10000),
              rows: p.querySelectorAll('[data-part=run-file]').length, download: !!p.querySelector('[data-part=run-file] [data-part=result-download]')}""")
        # The report itself is on the page, under its step, with no press.
        assert "gitleaks" in dv["list"] and "Report" in dv["list"] and "All good." in dv["shown"], dv
        assert dv["rows"] == 1 and dv["download"], dv
        page.js("document.querySelector('[data-part=run-file-open]').click();"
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
        # with no box round it and no bar of buttons at the foot (Download is in its row).
        assert pop["head"] == ["Report", "Close"] and "gitleaks" in pop["by"], pop
        assert pop["box"] == "none" and pop["foot"] == [], pop
        _shot(page, "deliverable-popup.png")
        page.js("document.querySelector('[data-part=entry-run-deliverable-popup] [data-part=pop-close]').click(); return 1")
        _shot(page, "deliverables.png")
        # Activity: a line for each step, opened: every signal of it, and what happened to it.
        page.js("wsPanel || document.querySelector('[data-part=ws-open]').click(); document.querySelector('[data-part=ws-tab][data-tab=activity]').click();"
                " await until(() => document.querySelector('[data-part=activity-list] li'), 20000);"
                " for (let b; (b = document.querySelector('[data-part=activity-open][aria-expanded=false]'));) b.click(); return 1")
        act = page.js("""const p = document.querySelector('[data-part=ws-activity]');
            return {feed: [...p.querySelectorAll('[data-part=activity-list] li')].map(l => l.dataset.kind),
              events: [...p.querySelectorAll('[data-part=activity-list] li[data-event]')].map(l => l.textContent)}""")
        assert "step" in act["feed"] and "run" in act["feed"], act
        assert any("Haskap's checks passed" in e for e in act["events"])
        _shot(page, "activity.png")
        # Workflow as a graph: the live one.
        page.js("wsPanel || document.querySelector('[data-part=ws-open]').click(); document.querySelector('[data-part=ws-tab][data-tab=workflow]').click(); document.querySelector('[data-part=run-view] [data-view=graph]').click();"
                " await until(() => /gitleaks/.test((document.querySelector('[data-part=entry-run-graph] .g-canvas svg') || {}).textContent || ''), 20000);"
                " await new Promise(r => setTimeout(r, 800)); return 1")
        graph = page.js("return document.querySelector('[data-part=entry-run-graph]').parentElement.innerText")
        assert "Sign in" not in graph and "could not" not in graph, graph
        _shot(page, "workflow.png")
        page.js("document.querySelector('[data-part=ws-close]').click();"
                " document.querySelector('[data-part=run-state-card] [data-decision=revise]').click(); return 1")
        assert "Say what to change" in page.js("return document.querySelector('[data-part=run-said]').innerText")
        assert len(seen) == 1
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        _shot(page, "chat-phone.png", 390)
        page.size(1280, 900)
        page.js("document.querySelector('[data-part=run-state-card] [data-decision=approve]').click();"
                " await until(() => document.querySelector('[data-part=ws-open]').dataset.state === 'completed', 20000); return 1")
        assert _arg(seen[-1], "--decision") == "approve"
        # Its conversation's row in the sidebar: where the run is now (not "Started" for ever);
        # never its id, and no row of its own.
        row = page.js("""const r = await until(() => { const x = document.querySelector('.side #list [data-part=side-row][data-kind=planner][data-id="CID"]');
              return x && /Finished/.test(x.innerText) && x; }, 30000);
            return {label: r.querySelector('.l').innerText, meta: r.querySelector('.m').innerText, dot: r.dataset.state,
              runs: document.querySelectorAll('.side [data-part=side-row][data-kind=entryrun]').length}""".replace("CID", cid))
        assert " ".join(row["label"].split()) == "Look for leaked secrets" and row["dot"] == "ok", row
        assert row["meta"].startswith("Finished · ") and "host-" not in row["label"] + row["meta"], row
        assert row["runs"] == 0, row
        assert not page.errors, page.errors
    finally:
        page.close()


# A run started from an entry's page has no conversation: its page is the same parts (its title,
# the Workspace button, its quiet notes, Haskap's card). A note from its chat box goes to the step that runs
# next, as a note card; an @mention asks Haskap to put that agent in, a card with Apply and Not
# now; applied, the run's workflow has it.
def test_a_catalog_runs_page_takes_notes_and_an_agent(journey, tmp_path):
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _waiting(state.host_runs_root, "host-20261121-130000-cccccc")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=run-state-card] [data-part=entry-run-decide]'), 20000); return 1")
        got = page.js("""const p = document.querySelector('[data-part=entry-run]');
            return {title: p.querySelector('[data-part=entry-run-title]').innerText, hash: location.hash,
              button: document.querySelector('[data-part=ws-open]').innerText.replace(/\\s+/g, ' ').trim(),
              notes: [...p.querySelectorAll('[data-part=run-note]')].map(n => n.innerText),
              composer: !!p.querySelector('[data-part=entry-run-composer] .box textarea')}""")
        assert got["hash"] == f"#entryrun/{d.name}" and got["title"] == "gitleaks", got
        assert got["button"] == "Workspace · Needs you" and got["composer"], got
        assert "✓ gitleaks finished · 1 s" in got["notes"], got
        say = """const box = document.querySelector('[data-part=entry-run-composer] textarea');
            box.value = TEXT; box.dispatchEvent(new Event('input', {bubbles: true}));
            box.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
            await until(() => UNTIL, 20000); return 1"""
        page.js(say.replace("TEXT", repr("Look at the tests folder too."))
                .replace("UNTIL", "document.querySelector('[data-part=entry-run-note-card]')"))
        page.js(say.replace("TEXT", repr("@critic is the report sound?"))
                .replace("UNTIL", "document.querySelector('[data-part=run-proposal] [data-decision=approve]')"))
        talk = page.js("""const c = document.querySelector('[data-part=entry-run-chat]');
            return {note: c.querySelector('[data-part=entry-run-note-card]').innerText,
              prop: c.querySelector('[data-part=run-proposal]').innerText,
              box: document.querySelector('[data-part=entry-run-composer] textarea').value}""")
        assert "Note for" in talk["note"] and "Look at the tests folder too." in talk["note"], talk
        assert "Add Critic after gitleaks" in talk["prop"] and "Not now" in talk["prop"], talk
        assert talk["box"] == ""
        _shot(page, "catalog-run-chat.png")
        page.js("document.querySelector('[data-part=run-proposal] [data-decision=approve]').click();"
                " await until(() => document.querySelector('[data-part=run-proposal]').dataset.status === 'approved', 20000); return 1")
        assert "Applied." in page.js("return document.querySelector('[data-part=run-proposal]').innerText")
        wf = json.loads((d / "host" / "workflow.json").read_text(encoding="utf-8"))
        assert any(n.get("label") == "Critic" for n in wf["nodes"]), wf["nodes"]
        assert not page.errors, page.errors
    finally:
        page.close()


# The Results tab draws a .glb result in the sealed 3D viewer frame from bytes the page sent it.
def test_a_glb_result_is_drawn_in_the_sealed_viewer(journey, tmp_path):
    glb_run(journey["state"].runs_root)
    page = _page(journey, tmp_path, GL)
    try:
        # The Results panel as a run's page draws it (page/results.js, the host run page's).
        page.js("const p = document.createElement('div'); document.getElementById('thread').append(p); const got = await api('/api/run/run-g1/results'); for (const x of got.results) p.append(resultCard('run-g1', x));"
                " await until(() => document.querySelector('[data-part=result-model3d][data-drawn]'), 60000); return 1")
        got = page.js("""const f = document.querySelector('[data-part=result-model3d]');
            return {drawn: f.dataset.drawn, sandbox: f.getAttribute('sandbox'), src: f.getAttribute('src'),
              said: document.querySelector('[data-part=result-model3d-said]').innerText,
              download: !!f.closest('.res-hold').parentElement.querySelector('[data-part=result-download]')}""")
        assert got["drawn"] == "true", got
        assert got["sandbox"] == "allow-scripts" and got["src"] == "/model3d-frame/index.html"
        assert "1 part, 1 triangle." in got["said"] and got["download"]
        assert not page.errors, page.errors
    finally:
        page.close()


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
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    # Its driver: a stand-in for `harness host` driving this run (a run is running only while the
    # process its record names is the one driving it).
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               d.name], start_new_session=True)
    (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}), encoding="utf-8")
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
                " wsPanel || document.querySelector('[data-part=ws-open]').click(); document.querySelector('[data-part=ws-tab][data-tab=activity]').click();"
                " (await until(() => document.querySelector('[data-part=activity-filters] [data-filter=searches]'), 20000)).click();"
                " await until(() => document.querySelector('[data-part=entry-run-browser]'), 20000); return 1")
        got = page.js("""return {ask: document.querySelector('[data-part=run-state-card] [data-part=entry-run-state]').innerText,
            pages: [...document.querySelectorAll('[data-part=entry-run-browser] li')].map(l => l.innerText),
            head: document.querySelector('[data-part=entry-run-browser] h3').innerText}""")
        assert got["ask"].startswith("browser-use wants to sign in to shop.example."), got["ask"]
        assert "Allow" in got["ask"] and "Decline" in got["ask"] and "Watch its screen" in got["ask"]
        assert "Pages its browser visited (1 of the 20 left to the run)" in got["head"]
        assert any("Visited https://shop.example/ (200)" in p for p in got["pages"]), got
        assert any("Refused http://10.0.0.1/" in p and "private address" in p
                   for p in got["pages"]), got
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("document.querySelector('[data-part=entry-run-browser-approval] [data-decision=approve]').click();"
                " await until(() => /Approved/.test(document.querySelector('[data-part=run-said]').innerText), 20000); return 1")
        assert browser_approval.take(d, "b1-abc")["decision"] == "approve"
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()


# A running run whose entry exposes a port to this computer (ZAP's proxy for the person's own
# browser: harness.entries.inbound serve_exposed's file beside its step's scratch)
# shows that address in its Workflow, with Copy, beside Open for its live preview (a server in its
# jail), while each is said; once its jail is gone, neither is shown. Nothing scrolls sideways
# on a phone.
def test_a_running_runs_exposed_address_and_live_preview_are_in_its_progress(journey, tmp_path):
    import subprocess
    import sys
    import time

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _waiting(state.host_runs_root, "host-20261127-100000-eeeeee", entry="zaproxy")
    (d / "host" / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    driver = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "host",
                               d.name], start_new_session=True)
    (d / "host" / "live.json").write_text(json.dumps({"pid": driver.pid}), encoding="utf-8")
    where = d / "host" / "nodes" / "run-1" / "scratch" / "haskap-preview"
    where.mkdir(parents=True)
    # (Its bridge's socket: there while its jail is; only its being there is read.)
    (where / "bridge.sock").write_text("", encoding="utf-8")
    (where / "ports.json").write_text(json.dumps({"ports": [8080], "at": time.time() + 3600}), encoding="utf-8")
    said = {"host": "127.0.0.1", "port": 18123, "inside": 8090, "what": "OWASP ZAP's proxy",
            "at": time.time() + 3600}
    (where.parents[1] / "scratch.exposed.json").write_text(json.dumps(said), encoding="utf-8")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=ws-open][data-state]'), 20000);"
                " document.querySelector('[data-part=ws-open]').click();"
                " await until(() => document.querySelector('[data-part=run-status] [data-part=run-exposed]'), 20000); return 1")
        got = page.js("""const s = document.querySelector('[data-part=run-status]');
            const x = s.querySelector('[data-part=run-exposed]');
            return {row: x.innerText, address: x.dataset.address, code: x.querySelector('code').innerText,
              copy: [...x.querySelectorAll('button')].map(b => b.innerText),
              open: [...s.querySelectorAll('[data-control=preview]')].map(b => [b.innerText, b.dataset.port])}""")
        assert got["address"] == got["code"] == "127.0.0.1:18123", got
        assert got["row"].startswith("OWASP ZAP's proxy is at") and "this computer only" in got["row"]
        assert got["copy"] == ["Copy address"], got
        assert got["open"] == [["Open live preview (port 8080)", "8080"]], got
        _shot(page, "run-exposed-address.png")
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        # Its jail gone (its bridge's list and its address no longer said): neither is offered.
        (where / "ports.json").write_text(json.dumps({"ports": [8080], "at": 1}), encoding="utf-8")
        (where.parents[1] / "scratch.exposed.json").write_text(json.dumps({**said, "at": 1}), encoding="utf-8")
        page.js("await until(() => !document.querySelector('[data-part=run-status] [data-part=run-live]'), 20000); return 1")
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
    d = _waiting(state.host_runs_root, "host-20261120-100000-cccccc", entry="ppt-master")
    (d / "host" / "status.json").write_text(json.dumps({
        "status": "ended", "outcome": "failed",
        "detail": "ppt-master failed: its ElevenLabs voices need your ElevenLabs account"}), encoding="utf-8")
    (d / "proxy.jsonl").write_text(json.dumps({"status": 403, "reason": images.CONNECT}) + "\n", encoding="utf-8")
    page = _page(journey, tmp_path)
    try:
        page.js(f"location.hash = '#entryrun/{d.name}';"
                " await until(() => document.querySelector('[data-part=entry-run-connect]'), 20000);"
                " return 1")
        rows = page.js("return [...document.querySelectorAll('[data-part=entry-run-connect-row]')]"
                       ".map(r => [r.dataset.kind, r.dataset.route || r.dataset.account, r.innerText])")
        assert [(k, w) for k, w, _t in rows] == [("account", "elevenlabs"),
                                                 ("provider", "openai"),
                                                 ("provider", "openrouter")], rows
        lead = page.js("return document.querySelector('[data-part=entry-run-connect]').innerText")
        assert lead == "ppt-master needs your ElevenLabs account.", lead
        assert rows[0][2] == "Connect ElevenLabs" and "It also asked for OpenAI" in rows[1][2], rows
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
