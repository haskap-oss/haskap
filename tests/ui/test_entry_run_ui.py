# tests/ui/test_entry_run_ui.py
# Purpose: Checks in a real Chrome starting a catalog entry from its page and its run's page
#   (page/catalog.js, page/entry_run.js): the start form, Start opening the run's page, the run
#   waiting for the person with its question, its result in its viewer and its events in words,
#   a request for changes needing a note, Approve ending it; and the Results tab drawing a .glb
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


# Start on gitleaks' page opens its run's page, which waits for the person: its question, its
# result, its events; asking for changes needs a note; Approve ends it as Finished.
def test_start_an_entry_and_decide_on_its_run(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    seen = _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "project"})
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/gitleaks';"
                " await until(() => document.querySelector('[data-part=entry-start-go]'), 20000); return 1")
        form = page.js("""const s = document.querySelector('[data-part=entry-start]');
            return {works: [...s.querySelectorAll('[data-part=entry-start-works] input')].map(i => [i.value, i.checked]),
              model: !!s.querySelector('[data-part=entry-start-model]'), task: s.querySelector('[data-part=entry-start-task]').closest('label').hidden,
              docs: s.querySelector('[data-part=entry-start-documents]').hidden, text: s.innerText,
              disabled: s.querySelector('[data-part=entry-start-go]').disabled,
              hint: (document.querySelector('[data-part=compute-picker]').innerText)}""")
        assert form["works"] == [["project", True], ["nothing", False]]
        assert not form["model"] and form["task"] and form["docs"] and not form["disabled"]
        assert "calls no model" in form["text"] and "Designer" not in form["hint"]
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("document.querySelector('[data-part=entry-start-go]').click();"
                " await until(() => location.hash.startsWith('#entryrun/'), 15000);"
                " await until(() => document.querySelector('[data-part=entry-run-decide]'), 20000);"
                " await until(() => document.querySelector('[data-part=result][data-viewer=markdown] .md, [data-part=result][data-viewer=markdown] h1'), 20000);"
                " return 1")
        assert seen[0][seen[0].index("host") + 1] == "run"
        got = page.js("""const p = document.querySelector('[data-part=entry-run]');
            return {state: p.querySelector('[data-part=entry-run-state]').innerText,
              events: [...p.querySelectorAll('[data-part=entry-run-events] li')].map(l => l.innerText),
              result: p.querySelector('[data-part=entry-run-results]').innerText,
              nav: document.getElementById('nav-catalog').getAttribute('aria-current')}""")
        assert "Waiting for your decision" in got["state"] and "Keep it?" in got["state"]
        assert "Ask every time" in got["state"]
        assert any("Haskap's checks passed" in e for e in got["events"])
        assert "All good." in got["result"] and got["nav"] == "page"
        page.js("document.querySelector('[data-decision=revise]').click(); return 1")
        assert "Say what to change" in page.js("return document.querySelector('[data-part=entry-run-said]').innerText")
        assert len(seen) == 1
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("document.querySelector('[data-decision=approve]').click();"
                " await until(() => /Finished/.test(document.querySelector('[data-part=entry-run-state] h3').innerText), 20000); return 1")
        assert _arg(seen[-1], "--decision") == "approve"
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
