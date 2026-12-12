# tests/ui/test_memory_ui.py
# Purpose: Checks in a real Chrome Settings > Memory's list of projects (page/memory.js): every
#   project Haskap knows as a row, a page at a time with Show more (a hundred projects and
#   more), searched and sorted, a project left out saying so. And Haskap's questions before a
#   plan ask whether the run uses project memory; "No" goes with Start run on the plan. The host
#   itself is not run (a stand-in records what it was given). The rest of the page:
#   tests/ui/test_memory_page_ui.py (which uses _setup and _hermes_home from here).
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_memory_page_ui.py.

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
    (project / "app.py").write_text("print('hi')\n", encoding="utf-8")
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


# A hundred projects and more: the list shows a page at a time with Show more, every project
# Haskap knows (not only the window's), searched by name or by what is remembered, and sorted.
def test_memory_lists_every_project_a_page_at_a_time(journey, tmp_path, monkeypatch):
    _setup(journey, tmp_path, monkeypatch)
    for n in range(40):
        p = tmp_path / f"proj-{n:02d}"
        p.mkdir()
        # Half with a note of their own, half left out: Haskap knows each of them.
        if n % 2:
            memory.settings.save(project=str(p.resolve()), left_out=True)
        else:
            memory.add_note(str(p.resolve()), f"note {n}")
    memory.add_note(str((tmp_path / "proj-07").resolve()), "the staging host is blue-7")
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/memory';"
                " await until(() => document.querySelectorAll('[data-part=memory-project]').length > 2, 20000); return 1")
        first = page.js("""return {rows: document.querySelectorAll('[data-part=memory-project]').length,
            pager: document.getElementById('memory-pager').innerText,
            more: !!document.getElementById('memory-more')}""")
        # The first 25 of 41 projects (the notes for every project have their own card).
        assert first["rows"] == 25 and first["pager"].startswith("25 of 41 projects") and first["more"], first
        page.js("""document.getElementById('memory-more').click();
            await until(() => document.querySelectorAll('[data-part=memory-project]').length === 41, 15000); return 1""")
        assert page.js("return document.getElementById('memory-pager').innerText").startswith("41 of 41")
        assert page.js("return document.activeElement.dataset.part") == "memory-project"
        # Sorted by name; then searched by a project's name, and by what is remembered.
        names = page.js("""const s = document.getElementById('memory-sort'); s.value = 'name'; s.dispatchEvent(new Event('change'));
            await until(() => document.querySelectorAll('[data-part=memory-project]')[0]?.innerText.startsWith('proj-00'), 15000);
            return [...document.querySelectorAll('[data-part=memory-project] .mm-pn')].slice(0, 3).map(e => e.innerText)""")
        assert names == ["proj-00", "proj-01", "proj-02"], names
        hits = page.js("""const q = document.getElementById('memory-search'); q.value = 'blue-7'; q.dispatchEvent(new Event('input'));
            await until(() => document.querySelectorAll('[data-part=memory-project]').length === 1, 15000);
            return [...document.querySelectorAll('[data-part=memory-project] .mm-pn')].map(e => e.innerText)""")
        assert hits == ["proj-07"], hits
        # The API pages the same way.
        api = page.js("return await api('/api/memory/projects?sort=name&offset=30&limit=25')")
        assert api["total"] == 41 and len(api["projects"]) == 11 and api["everywhere"]["name"] == "Everywhere"
        off = next(r for r in api["projects"] if r["name"] == "proj-31")
        assert off["on"] is False and off["left_out"] is True and off["files"] == []
        assert api["given"]["total"] == 21, api["given"]
        # A project left out says so in its row, with no switch of its own; one with a note
        # says how much is remembered.
        page.js("const q = document.getElementById('memory-search'); q.value = 'proj-30'; q.dispatchEvent(new Event('input'));"
                " await until(() => document.querySelector('[data-part=memory-project]')?.innerText.startsWith('proj-30'), 15000); return 1")
        row = page.js("return document.querySelector('[data-part=memory-project] [data-part=memory-project-remembered]').innerText")
        assert row == "1 note", row
        page.js("const q = document.getElementById('memory-search'); q.value = 'proj-31'; q.dispatchEvent(new Event('input'));"
                " await until(() => document.querySelector('[data-part=memory-project]')?.innerText.startsWith('proj-31'), 15000); return 1")
        row = page.js("return document.querySelector('[data-part=memory-project]').innerText")
        assert "Left out" in row and "nothing kept or given" in row, row
        assert not page.js("return document.querySelector('[data-part=memory-projects] [role=switch], [data-part=memory-projects] .set-seg')")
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
        return (asked, said, json.loads((ui / "started.json").read_text(encoding="utf-8")),
                json.loads((ui / "workflow.json").read_text(encoding="utf-8")))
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


SKILLS = ["apple-notes", "imessage", "github", "obsidian", "pdf", "maps", "spike", "arxiv",
          "humanizer", "p5js", "xurl", "dogfood"] + [f"tool-{n:02d}" for n in range(35)]


def _hermes_home(monkeypatch, tmp_path):
    from tests.ui.test_entry_setup_ui import _installed

    _installed(monkeypatch, tmp_path)
    from harness.entries import homes

    h = homes.home("hermes-agent")
    for n, slug in enumerate(SKILLS):
        d = h / "skills" / ("apple" if slug in ("apple-notes", "imessage") else "misc") / slug
        d.mkdir(parents=True)
        head = {"apple-notes": "# Apple Notes", "imessage": "# iMessage",
                "github": "# GitHub"}.get(slug, "")
        d.joinpath("SKILL.md").write_text(f"---\nname: {slug}\ndescription: Skill number {n}.\n"
                                          f"---\n{head}\n\nHow to use **{slug}**.\n", encoding="utf-8")
    (h / "memories" / "USER.md").write_text("Prefers short answers\n", encoding="utf-8")
    return h
