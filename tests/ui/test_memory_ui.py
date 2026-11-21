# tests/ui/test_memory_ui.py
# Purpose: Checks in a real Chrome Settings > Memory (page/memory.js): every project Haskap knows
#   as a row (Everywhere first) with its memory files, a page at a time with Show more, searched
#   and sorted; a file opens in a pop-up rendered as Markdown, each fact with where it came from,
#   its code version and whether it is out of date (a file it refers to changed); a fact can be
#   edited, said to still hold and deleted; Remember something adds a note to a project or
#   everywhere; memory can be turned off for a project; Forget everything asks first; the words
#   are plain (no "gate"), and the page fits a phone. And Haskap's questions before a plan ask
#   whether the run uses project memory; "No" goes with Start run on the plan. The host itself
#   is not run (a stand-in records what it was given).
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


# The words that open the facts a step is given (harness.memory.step_text).
KNOWS = "What Haskap knows about this project"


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
                f" await until(() => document.querySelector('[data-part=memory-project][data-project=\"{path}\"]'), 20000);"
                " return 1")
        got = page.js(f"""const row = document.querySelector('[data-part=memory-project][data-project="{path}"]');
            return {{files: [...row.querySelectorAll('[data-part=memory-file]')].map(b => b.dataset.file),
                    first: document.querySelector('[data-part=memory-project]').dataset.project,
                    nav: [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.innerText),
                    all: document.querySelector('[data-part=settings]').innerText}}""")
        assert "Memory" in got["nav"]
        # Everywhere first, then the project with its two files.
        assert got["first"] == "*" and got["files"] == ["facts.md", "decisions.md"], got
        assert "gate" not in got["all"].lower()
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        # facts.md opens in a pop-up, rendered as Markdown: a heading per kind, a list item per fact
        # with where it came from, the one whose file changed marked out of date.
        doc = page.js(f"""document.querySelector('[data-project="{path}"] [data-file="facts.md"]').click();
            const d = await until(() => document.querySelector('[data-part=memory-file-pop] [data-part=memory-doc] h3'), 15000);
            const pop = d.closest('[data-part=memory-file-pop]');
            return {{title: pop.querySelector('h3').innerText, heads: [...pop.querySelectorAll('.mem-doc h3, .mem-doc h4')].map(h => h.innerText),
                    items: [...pop.querySelectorAll('.mem-doc li')].map(li => li.innerText),
                    code: [...pop.querySelectorAll('.mem-doc code')].map(c => c.innerText),
                    dialog: pop.getAttribute('role'), modal: pop.getAttribute('aria-modal')}}""")
        assert doc["title"] == "project / facts.md" and doc["dialog"] == "dialog" and doc["modal"] == "true", doc
        assert doc["heads"] == ["Checked facts", "Test command that passed", "How the project builds"], doc
        assert any("pytest -q" in i and "verified by Haskap in run host-20261114-1" in i for i in doc["items"]), doc
        assert any("Makefile" in i and "out of date" in i for i in doc["items"]), doc
        assert "cccccccccc" in doc["code"], doc
        # Edit facts: each fact with Edit, Still true and Delete.
        page.js("""document.querySelector('[data-part=memory-edit-facts]').click();
            await until(() => document.querySelectorAll('[data-part=memory-file-pop] [data-part=memory-fact]').length === 2); return 1""")
        page.js(f"""document.querySelector('[data-fact={t.ref}] [data-part=memory-edit]').click();
            await until(() => document.querySelector('[data-fact={t.ref}] [data-part=memory-edit-text]'));
            document.querySelector('[data-fact={t.ref}] [data-part=memory-edit-text]').value = 'The tests pass with: pytest -q -x';
            document.querySelector('[data-fact={t.ref}] [data-part=memory-edit-save]').click();
            await until(() => document.querySelector('[data-part=memory-file-pop] .mem-doc')?.innerText.includes('-x'), 15000);
            return 1""")
        assert memory.store().get(t.id).text == "The tests pass with: pytest -q -x"
        assert memory.store().get(t.id).edited
        page.js(f"""document.querySelector('[data-part=memory-edit-facts]').click();
            await until(() => document.querySelector('[data-fact={s.ref}] [data-part=memory-confirm]'));
            document.querySelector('[data-fact={s.ref}] [data-part=memory-confirm]').click();
            await until(() => {{ const d = document.querySelector('[data-part=memory-file-pop] .mem-doc h3');
              return d && !d.closest('.mem-doc').innerText.includes('out of date'); }}, 15000);
            return 1""")
        assert memory.store().get(s.id).stale is None
        # Escape closes it and gives focus back.
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=memory-file-pop]')); return 1")
        # decisions.md: Delete (the confirmation accepted) empties it.
        page.js(f"""document.querySelector('[data-project="{path}"] [data-file="decisions.md"]').click();
            await until(() => document.querySelector('[data-part=memory-edit-facts]'), 15000);
            document.querySelector('[data-part=memory-edit-facts]').click();
            window.confirm = () => true;
            await until(() => document.querySelector('[data-fact={d.ref}] [data-part=memory-delete]'));
            document.querySelector('[data-fact={d.ref}] [data-part=memory-delete]').click();
            await until(() => document.querySelector('[data-part=memory-file-pop]')?.innerText.includes('Nothing in decisions.md'), 15000);
            document.querySelector('[data-part=memory-file-pop] [data-part=pop-close]').click();
            await until(() => !document.querySelector('[data-part=memory-file-pop]')); return 1""")
        assert memory.store().get(d.id) is None
        # Remember something: a note for this project, then one for every project.
        for target, text in ((path, "we deploy with make ship"), ("*", "keep replies short")):
            page.js(f"""document.getElementById('memory-remember').click();
                const sel = await until(() => document.getElementById('memory-remember-for'));
                await until(() => [...sel.options].some(o => o.value === {json.dumps(target)}));
                sel.value = {json.dumps(target)};
                document.getElementById('memory-remember-text').value = {json.dumps(text)};
                document.getElementById('memory-remember-go').click();
                await until(() => !document.querySelector('[data-part=memory-remember-pop]')
                  && document.querySelector('[data-project="{target}"] [data-file="notes.md"]'), 15000); return 1""")
        notes = [f for f in memory.store().facts(path) if f.kind == "remembered"]
        assert notes and notes[0].source["type"] == "person"
        assert [f.text for f in memory.store().facts(memory.EVERYWHERE)] == ["keep replies short"]
        # What is remembered everywhere is given with the project's own facts.
        assert "keep replies short" in [f.text for f in memory.current(path)]
        # The project's pop-up: its files, its switch; off for the project.
        page.js(f"""document.querySelector('[data-part=memory-project][data-project="{path}"] td').click();
            const sw = await until(() => document.getElementById('memory-project-switch'), 15000);
            await until(() => document.querySelectorAll('[data-part=memory-project-pop] [data-part=memory-files] li').length === 2);
            sw.click(); await until(() => sw.getAttribute('aria-checked') === 'false' && !sw.disabled, 15000); return 1""")
        assert not memory.settings.is_on(path)
        assert "keep replies short" not in [f.text for f in memory.current(path)]
        page.press("Escape")
        # Forget everything, asked in the page first.
        page.js("""document.getElementById('memory-forget-all').click();
            (await until(() => document.getElementById('memory-forget-yes'))).click();
            await until(() => !document.getElementById('memory-forget-ask'), 15000); return 1""")
        assert memory.store().overview() == []
        assert not page.errors, page.errors
    finally:
        page.close()


# A hundred projects and more: the list shows a page at a time with Show more, every project
# Haskap knows (not only the window's), searched by name or by what is remembered, and sorted.
def test_memory_lists_every_project_a_page_at_a_time(journey, tmp_path, monkeypatch):
    _setup(journey, tmp_path, monkeypatch)
    for n in range(40):
        p = tmp_path / f"proj-{n:02d}"
        p.mkdir()
        memory.settings.save(project=str(p.resolve()), on=n % 2 == 0)
    memory.add_note(str((tmp_path / "proj-07").resolve()), "the staging host is blue-7")
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/memory';"
                " await until(() => document.querySelectorAll('[data-part=memory-project]').length > 2, 20000); return 1")
        first = page.js("""return {rows: document.querySelectorAll('[data-part=memory-project]').length,
            pager: document.getElementById('memory-pager').innerText,
            more: !!document.getElementById('memory-more')}""")
        # Everywhere and the first 25 of 41 projects.
        assert first["rows"] == 26 and first["pager"].startswith("25 of 41 projects") and first["more"], first
        page.js("""document.getElementById('memory-more').click();
            await until(() => document.querySelectorAll('[data-part=memory-project]').length === 42, 15000); return 1""")
        assert page.js("return document.getElementById('memory-pager').innerText").startswith("41 of 41")
        assert page.js("return document.activeElement.dataset.part") == "memory-project"
        # Sorted by name; then searched by a project's name, and by what is remembered.
        names = page.js("""const s = document.getElementById('memory-sort'); s.value = 'name'; s.dispatchEvent(new Event('change'));
            await until(() => document.querySelectorAll('[data-part=memory-project]')[1]?.innerText.startsWith('proj-00'), 15000);
            return [...document.querySelectorAll('[data-part=memory-project] .set-t')].slice(1, 4).map(e => e.innerText)""")
        assert names == ["proj-00", "proj-01", "proj-02"], names
        hits = page.js("""const q = document.getElementById('memory-search'); q.value = 'blue-7'; q.dispatchEvent(new Event('input'));
            await until(() => document.querySelectorAll('[data-part=memory-project]').length === 1, 15000);
            return [...document.querySelectorAll('[data-part=memory-project] .set-t')].map(e => e.innerText)""")
        assert hits == ["proj-07"], hits
        # The API pages the same way.
        api = page.js("return await api('/api/memory/projects?sort=name&offset=30&limit=25')")
        assert api["total"] == 41 and len(api["projects"]) == 11 and api["everywhere"]["name"] == "Everywhere"
        off = next(r for r in api["projects"] if r["name"] == "proj-31")
        assert off["on"] is False and off["files"] == []
        # A folder Haskap does not know is refused.
        refused = page.js("return await api('/api/memory?project=' + encodeURIComponent('/etc')).catch(e => String(e))")
        assert "no such project" in str(refused).lower() or "404" in str(refused), refused
        assert not page.errors, page.errors
    finally:
        page.close()


# Haskap's questions ask whether the run uses project memory; "No" goes with Start run, and the
# run starts without memory and its steps without the remembered facts the plan named.
def test_the_questions_turn_memory_off_for_the_run(journey, tmp_path, monkeypatch):
    from harness.entries import install
    from harness.runtime import child_reaper
    from tests.support import planner_standin

    _path, t, _s, d = _setup(journey, tmp_path, monkeypatch)
    state = journey["state"]
    _fake_host(state, state.host_runs_root)
    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(child_reaper, "watch", lambda proc: None)
    host_runs._REQUESTS.clear()
    standin = planner_standin.install(monkeypatch)
    for _ in range(2):
        standin.queue += [
            [("call", "ask_questions", {"questions": [
                {"question": "Use what Haskap remembers of this project (2 facts)?", "sets": "memory",
                 "options": [{"label": "Yes", "value": "on"}, {"label": "No, not for this run", "value": "off"}]}]}),
             ("text", "One question first.")],
            [("call", "propose_task", {"title": "Look for leaked secrets", "goal": "No secret in the project",
                                       "kill_criteria": ["a secret is found"], "plan": [
                {"entry": "gitleaks", "entry_point": "scan", "does": "look for secrets",
                 "memory": [t.ref, d.ref]}]}), ("text", "Here is the plan.")]]
    page = _page(journey, tmp_path)

    # Answers the question with option n, starts the run. Returns: (what was asked, what the
    # person said, its started.json, its workflow.json).
    def run(n: int):
        asked = page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
                connection: '""" + planner_standin.CONNECTION + """'});
            location.hash = '#planner/' + r.id;
            const p = await until(() => document.getElementById('np-survey'), 30000);
            return p.innerText""", timeout=120)
        page.js("""document.querySelector('#np-survey .np-survey-opt[data-n="N"]').click();
            await until(() => document.querySelector('#plan-card #plan-start') && !document.getElementById('plan-start').disabled, 30000);
            return 1""".replace("N", str(n)), timeout=120)
        said = page.js("return [...document.querySelectorAll('.np-msg[data-who=person]')].map(m => m.innerText)")
        page.js("""document.getElementById('plan-start').click();
            await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 15000); return 1""")
        run_id = page.js("return [...document.querySelectorAll('#plan-card [data-part=plan-started]')].pop().dataset.run")
        ui = state.host_runs_root / ".ui" / run_id
        return (asked, said, json.loads((ui / "started.json").read_text()),
                json.loads((ui / "workflow.json").read_text()))
    try:
        asked, said, started, wf = run(2)
        assert "Use what Haskap remembers of this project (2 facts)?" in asked, asked
        assert any("No, not for this run" in m for m in said), said
        assert started["memory"] is False
        assert KNOWS not in wf["nodes"][0]["task"] and "notes" not in wf["nodes"][0]
        # Yes: the step is given the facts the plan named.
        _asked, said, started, wf = run(1)
        assert any(m.strip().endswith("Yes") for m in said), said
        assert started["memory"] is True and KNOWS in wf["nodes"][0]["task"], wf["nodes"][0]
        assert "pytest -q" in wf["nodes"][0]["task"] and "no new deps" in wf["nodes"][0]["task"]
        assert not page.errors, page.errors
    finally:
        page.close()
