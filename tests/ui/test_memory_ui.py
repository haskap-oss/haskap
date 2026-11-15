# tests/ui/test_memory_ui.py
# Purpose: Checks in a real Chrome Settings > Memory (page/memory.js): the project's facts are
#   listed with where each came from, its code version and whether it is out of date (a file it
#   refers to changed); a fact can be edited, said to still hold and deleted; a note can be
#   added; memory can be turned off for the project; the words are plain (no "gate"), and the
#   page fits a phone. And an entry's start form offers "Don't use memory for this run" when the
#   project has facts, and sends it with Start. The host itself is not run (a stand-in records
#   what it was given).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json

import pytest

from harness import memory
from harness.memory.store import Fact
from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_entry_run_ui import _fake_host, _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _setup(journey, tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("print('hi')\n")
    path = str(project.resolve())
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": path, "name": "project"})
    journey["state"].host_runs_root = tmp_path / "host-runs"
    db = memory.store()
    run = {"type": "run", "run_id": "host-20261114-1"}
    t = db.put(Fact(project=path, kind="test_command", key="tc",
                    text="The tests pass with: pytest -q", source=run, code_version="c" * 40,
                    files=[{"path": "app.py", "sha256": _sha("print('hi')\n")}]))
    s = db.put(Fact(project=path, kind="build", key="build", text="Build files: Makefile",
                    source=run, code_version="c" * 40,
                    files=[{"path": "Makefile", "sha256": _sha("old\n")}]))
    d = db.put(Fact(project=path, kind="decision", key="d1", source=run,
                    text="You rejected run host-20261114-1's result: \"no new deps\"."))
    return path, t, s, d


def test_settings_memory_lists_edits_confirms_and_deletes_facts(journey, tmp_path, monkeypatch):
    path, t, s, d = _setup(journey, tmp_path, monkeypatch)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/memory';"
                " await until(() => document.querySelectorAll('[data-part=memory-fact]').length === 3, 20000);"
                " return 1")
        got = page.js("""const rows = [...document.querySelectorAll('[data-part=memory-fact]')];
            return {rows: rows.map(r => ({ref: r.dataset.fact, stale: r.dataset.stale, text: r.innerText})),
                    nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
                    all: document.querySelector('[data-part=settings]').innerText}""")
        assert "Memory" in got["nav"]
        rows = {r["ref"]: r for r in got["rows"]}
        assert rows[t.ref]["stale"] == "0" and "Verified by Haskap in run host-20261114-1" in rows[t.ref]["text"]
        assert "code version cccccccccc" in rows[t.ref]["text"] and "app.py" in rows[t.ref]["text"]
        # Its Makefile is gone: out of date, with Still true offered.
        assert rows[s.ref]["stale"] == "1" and "Out of date" in rows[s.ref]["text"]
        assert "Still true" in rows[s.ref]["text"] and "Makefile" in rows[s.ref]["text"]
        assert "Your decisions" in rows[d.ref]["text"]
        assert "gate" not in got["all"].lower()
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        # Edit.
        page.js(f"""document.querySelector('[data-fact={t.ref}] [data-part=memory-edit]').click();
            await until(() => document.querySelector('[data-fact={t.ref}] [data-part=memory-edit-text]'));
            document.querySelector('[data-fact={t.ref}] [data-part=memory-edit-text]').value = 'The tests pass with: pytest -q -x';
            document.querySelector('[data-fact={t.ref}] [data-part=memory-edit-save]').click();
            await until(() => (document.querySelector('[data-fact={t.ref}]') || {{}}).innerText?.includes('-x'), 15000);
            return 1""")
        assert memory.store().get(t.id).text == "The tests pass with: pytest -q -x"
        assert memory.store().get(t.id).edited
        # Still true.
        page.js(f"""document.querySelector('[data-fact={s.ref}] [data-part=memory-confirm]').click();
            await until(() => (document.querySelector('[data-fact={s.ref}]') || {{}}).dataset?.stale === '0', 15000);
            return 1""")
        assert memory.store().get(s.id).stale is None
        # Delete (the confirmation accepted).
        page.js(f"""window.confirm = () => true;
            document.querySelector('[data-fact={d.ref}] [data-part=memory-delete]').click();
            await until(() => !document.querySelector('[data-fact={d.ref}]'), 15000); return 1""")
        assert memory.store().get(d.id) is None
        # Add a note.
        page.js("""document.querySelector('[data-part=memory-add-text]').value = 'we deploy with make ship';
            document.querySelector('[data-part=memory-add-go]').click();
            await until(() => document.querySelector('[data-part=memory-facts]').innerText.includes('make ship'), 15000);
            return 1""")
        notes = [f for f in memory.store().facts(path) if f.kind == "remembered"]
        assert notes and notes[0].source["type"] == "person"
        # Off for the project.
        page.js("""const old = document.querySelector('[data-part=memory-project-on]'); old.click();
            await until(() => { const now = document.querySelector('[data-part=memory-project-on]');
              return now && now !== old && !now.checked; }, 15000);
            return 1""")
        assert not memory.settings.is_on(path)
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_start_form_offers_dont_use_memory_and_sends_it(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper

    _setup(journey, tmp_path, monkeypatch)
    state = journey["state"]
    _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    host_runs._REQUESTS.clear()
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#catalog/gitleaks';"
                " await until(() => document.querySelector('[data-part=entry-start] [data-part=entry-start-go]'), 20000);"
                " return 1")
        box = page.js("""const b = document.querySelector('[data-part=entry-start-memory]');
            return b ? b.innerText : ''""")
        assert "Don’t use memory for this run" in box and "2 facts" in box, box
        page.js("""window.__starts = [];
            const real = window.fetch;
            window.fetch = (url, init) => { if (String(url).includes('/start') && init && init.body) window.__starts.push(JSON.parse(init.body)); return real(url, init); };
            const s = document.querySelector('[data-part=entry-start]');
            s.querySelector('[data-part=entry-start-works] input[value=project]').click();
            s.querySelector('[data-part=entry-start-memory-off]').click();
            return 1""")
        page.click("[data-part=entry-start] [data-part=entry-start-go]")
        page.js("await until(() => location.hash.startsWith('#entryrun/'), 15000); return 1")
        starts = page.js("return window.__starts || []")
        assert len(starts) == 1 and starts[0]["memory"] is False, starts
        run_id = page.js("return location.hash.split('/')[1]")
        started = json.loads((state.host_runs_root / ".ui" / run_id / "started.json").read_text())
        assert started["memory"] is False and started["memory_notes"] is False
        wf = json.loads((state.host_runs_root / ".ui" / run_id / "workflow.json").read_text())
        assert "notes" not in wf["nodes"][0]
        assert not page.errors, page.errors
    finally:
        page.close()
