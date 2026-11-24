# tests/ui/test_library_inputs_ui.py
# Purpose: Checks handing Library items to a conversation in a real Chrome, at desktop and phone
#   sizes, light and dark (page/library_picker.js, page/composer.js's attach menu, page/plan.js,
#   page/library.js): Attach opens a menu with Upload files and From Library; the picker lists
#   the Library with each item's kind and size, its search, kind and date filters narrow it, and
#   the items chosen ride on the draft as chips that travel with the message (said in the
#   conversation); a plan started with a Library item says which step takes it and names it in
#   that step's Takes on the graph, and its run is given it; Use in a conversation on the Library
#   page opens a new conversation with the item on its draft; an item no step takes is said
#   plainly on the plan, Start waits, and Remove clears it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's (tests/support/planner_standin.py); `harness host` is
# never started (host_spawn records each argv); nothing reaches a provider. HASKAP_TEST_SHOTS
# names a directory for screenshots.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.haskap_agents.test_haskap_agents import TASK
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("library-inputs")
PDF = b"%PDF-1.4\n% the weekly report\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
# A plan whose one step is a scanner of the working copy: it reads no file it is given (a
# coding agent, a host agent and their skill packs take any Library file).
SCAN_ONLY = {**TASK, "title": "Check for secrets", "goal": "No secrets in the code",
             "plan": [{"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets"}],
             "alternatives": []}
TRANSLATE = {**TASK, "title": "Translate the report", "goal": "The report in French",
             "plan": [{"entry": "pdf-math-translate", "entry_point": "translate",
                       "does": "translate the report into French"},
                      {"entry": "gitleaks", "entry_point": "scan", "does": "check for secrets",
                       "uses": [1]}],
             "alternatives": []}


# Saves a screenshot of the viewport as it is, named name, when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _media(page, scheme: str) -> None:
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                       "value": scheme}])


# The stand-in installation: GitHub and a repository chosen, Haskap's turns the stand-in's,
# every entry installed, one connection every step works on, a project, `harness host` recorded
# instead of started, and a Library of three run outputs (a PDF report, an image, and a
# spreadsheet from long ago). Returns: the world with "standin", "started", "ids" ({name: id}).
@pytest.fixture
def lw(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.entries import install
    from harness.record import artifacts
    from harness.runtime import child_reaper
    from harness.ui import host_runs, library_view, server

    monkeypatch.setattr(server.UIState, "github_status", lambda self: {
        "connected": True, "login": "octo", "source": "token", "can_disconnect": True})
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: True)
    from harness.runtime import agent_profiles as ap
    from tests.support import team_world as tw

    # Haskap's model chosen, on a connected plan (the new chat's Send waits for it).
    tw.routes(monkeypatch, connected=("claude-code",))
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}, [])
    standin = planner_standin.install(monkeypatch)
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
    ref = planner_standin.CONNECTION
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": ref, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(host_runs, "_project", lambda st: {"path": str(project), "name": "widgets"})
    host_runs._REQUESTS.clear()
    run_dir = state.runs_root / "run-weekly"
    (run_dir / "rec").mkdir(parents=True, exist_ok=True)
    for name, data, at in (("weekly-report.pdf", PDF, ""), ("chart.png", PNG, ""),
                           ("budget.xlsx", b"PK\x03\x04 a spreadsheet", "2025-01-02T10:00:00+00:00")):
        (run_dir / "rec" / name).write_bytes(data)
        artifacts.record(run_dir, name=name, kind="files", step="build", store=f"rec/{name}",
                         at=at)
    ids = {i["name"]: i["id"] for i in library_view.answer(state)["items"]}
    assert set(ids) == {"weekly-report.pdf", "chart.png", "budget.xlsx"}, ids
    return {**world, "standin": standin, "started": started, "ids": ids}


# Starts a conversation with Haskap through the API, its first message carrying Library items
# ``names``; Haskap proposes ``task``. Returns: its id.
def _planned(page, lw, task, names) -> str:
    lw["standin"].queue.append([("call", "propose_task", task), ("text", "Here is a plan.")])
    ids = json.dumps([lw["ids"][n] for n in names])
    return page.js(f"""const r = await post('/api/agents/planner', {{request: 'Do it with my file',
          connection: '{planner_standin.CONNECTION}', request_id: 'rq-' + Date.now(), library: {ids}}});
        if (!r.id) throw new Error(JSON.stringify(r));
        await until(async () => {{ const v = await api('/api/agents/c/' + r.id); return v.task && !v.speaking; }}, 60000);
        return r.id""", timeout=90)


CARD = ("await until(() => document.querySelector('#plan-card[data-flow=host] #plan-start')"
        " && document.querySelector('#plan-card [data-part=plan-workflow-graph] svg'), 60000);"
        " await new Promise(r => setTimeout(r, 600)); return 1")
PICKER = """const d = document.getElementById('library-picker');
  return {open: !!(d && d.open), items: [...d.querySelectorAll('[data-part=library-picker-item]')].map(x => x.innerText.replace(/\\s+/g, ' ').trim()),
          kinds: [...d.querySelectorAll('[data-part=library-picker-kind] option')].map(o => o.textContent),
          dates: [...d.querySelectorAll('[data-part=library-picker-date] option')].map(o => o.textContent),
          add: d.querySelector('[data-part=library-picker-add]').disabled, count: d.querySelector('.lp-count').textContent,
          box: d.getBoundingClientRect().toJSON(), iw: innerWidth, sw: document.documentElement.scrollWidth}"""
# Sets a picker filter (search, kind or date: its data-part's end) to value. Returns: the picker.
FILTER = """const f = document.getElementById('library-picker').querySelector('[data-part=library-picker-%s]');
  f.value = %s; f.dispatchEvent(new Event(f.tagName === 'INPUT' ? 'input' : 'change'));
  await new Promise(r => setTimeout(r, 100)); """ + PICKER


# Attach opens its menu; From Library opens the picker with each item's kind and size; its
# search, kind and date filters narrow it; two items chosen ride on the draft as chips, removable,
# and travel with the message: the conversation holds them and says so. At phone width nothing
# is wider than the screen; light and dark.
def test_from_library_opens_the_picker_filters_work_and_items_attach_as_chips(lw, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, lw, "/")
        # (Attach is in the page before its script has wired it.)
        page.js("await until(() => document.readyState === 'complete' && document.getElementById('attach')"
                " && !document.getElementById('attach').disabled, 30000); return 1")
        menu = page.js("document.getElementById('attach').click();"
                       " await until(() => document.querySelector('[data-part=attach-menu]'), 10000);"
                       " return {opts: [...document.querySelectorAll('[data-part=attach-menu] [role=menuitem]')].map(b => b.innerText),"
                       " expanded: document.getElementById('attach').getAttribute('aria-expanded'),"
                       " focus: document.activeElement.dataset.part}")
        assert menu == {"opts": ["Upload files", "From Library"], "expanded": "true",
                        "focus": "attach-upload"}, menu
        _shot(page, "attach-menu-desktop.png")
        # Escape closes it, back on Attach.
        gone = page.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                       " await new Promise(r => setTimeout(r, 400));"
                       " return [!!document.querySelector('[data-part=attach-menu]:not([data-ui-menu=closing])'), document.activeElement.id]")
        assert gone == [False, "attach"], gone
        page.js("document.getElementById('attach').click();"
                " (await until(() => document.querySelector('[data-part=attach-library]'), 10000)).click();"
                " await until(() => document.querySelectorAll('#library-picker [data-part=library-picker-item]').length === 3, 30000);"
                " return 1")
        p = page.js(PICKER)
        assert p["open"] and p["add"] and p["count"] == "Choose one or more", p
        assert p["kinds"] == ["All kinds", "Image", "PDF", "Spreadsheet"], p["kinds"]
        assert p["dates"] == ["Any time", "Today", "Past week", "Past month", "Past year"], p
        assert any(i.startswith(f"weekly-report.pdf PDF · {len(PDF)} B · ") for i in p["items"]), p["items"]
        assert any(i.startswith("budget.xlsx Spreadsheet · ") for i in p["items"]), p["items"]
        _shot(page, "picker-desktop-light.png")
        assert [i.split(" ")[0] for i in page.js(FILTER % ("kind", "'PDF'"))["items"]] == ["weekly-report.pdf"]
        assert len(page.js(FILTER % ("kind", "''"))["items"]) == 3
        week = page.js(FILTER % ("date", "'week'"))["items"]
        assert sorted(i.split(" ")[0] for i in week) == ["chart.png", "weekly-report.pdf"], week
        page.js(FILTER % ("date", "'any'"))
        found = page.js(FILTER % ("search", "'budget'"))["items"]
        assert [i.split(" ")[0] for i in found] == ["budget.xlsx"], found
        none = page.js(FILTER % ("search", "'nothing like it'"))
        assert none["items"] == [] and "Nothing matches" in page.js(
            "return document.querySelector('[data-part=library-picker-empty]').innerText")
        page.js(FILTER % ("search", "''"))
        picked = page.js("""const d = document.getElementById('library-picker');
            for (const name of ['weekly-report.pdf', 'chart.png']) {
              const lab = [...d.querySelectorAll('[data-part=library-picker-item]')].find(x => x.innerText.startsWith(name));
              lab.querySelector('input').click(); }
            const said = [d.querySelector('.lp-count').textContent, d.querySelector('[data-part=library-picker-add]').textContent];
            d.querySelector('[data-part=library-picker-add]').click();
            await until(() => document.querySelectorAll('#files [data-part=library-chip]').length === 2, 10000);
            return {said, chips: [...document.querySelectorAll('#files [data-part=library-chip]')].map(c => c.innerText.replace(/\\s+/g, ' ').trim()),
                    open: !!(document.getElementById('library-picker') || {}).open, files: !document.getElementById('files').hidden}""")
        assert picked["said"] == ["2 chosen", "Add 2"] and not picked["open"] and picked["files"], picked
        assert picked["chips"][0].startswith(f"weekly-report.pdf PDF · {len(PDF)} B · from your Library"), picked
        assert picked["chips"][1].startswith("chart.png Image · "), picked
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in ((1440, 900), (390, 844)):
                page.size(w, h)
                wide = page.js("return [document.documentElement.scrollWidth, innerWidth,"
                               " Math.max(...[...document.querySelectorAll('#files [data-part=library-chip]')].map(c => c.getBoundingClientRect().right))]")
                assert wide[0] <= wide[1] + 1 and wide[2] <= wide[1], (w, wide)
                _shot(page, f"chips-{w}-{scheme}.png")
                page.js("document.getElementById('attach').click();"
                        " (await until(() => document.querySelector('[data-part=attach-library]'), 10000)).click();"
                        " await until(() => document.querySelectorAll('#library-picker [data-part=library-picker-item]').length === 3, 30000); return 1")
                pk = page.js(PICKER)
                assert pk["box"]["left"] >= 0 and pk["box"]["right"] <= pk["iw"] and pk["sw"] <= pk["iw"] + 1, (w, pk)
                # Items already on the draft are shown chosen.
                assert sum("already added" in i for i in pk["items"]) == 2, pk["items"]
                _shot(page, f"picker-{w}-{scheme}.png")
                page.js("document.querySelector('#library-picker .lp-foot .ghost').click(); return 1")
        _media(page, "light")
        page.size(1440, 900)
        # Remove takes one off; the other is sent with the message.
        left = page.js("""[...document.querySelectorAll('#files [data-part=library-chip]')].find(c => c.innerText.startsWith('chart.png'))
              .querySelector('button').click();
            return [...document.querySelectorAll('#files [data-part=library-chip]')].map(c => c.querySelector('.fname').textContent)""")
        assert left == ["weekly-report.pdf"], left
        lw["standin"].queue.append([("call", "propose_task", TRANSLATE), ("text", "Here is a plan.")])
        sent = page.js("""const i = document.getElementById('input'); i.value = 'Translate my report into French';
            i.dispatchEvent(new Event('input', {bubbles: true}));
            await until(() => !document.getElementById('send').disabled && document.getElementById('send').dataset.mode === 'send', 30000);
            document.getElementById('send').click();
            await until(() => location.hash.startsWith('#planner/planner-'), 60000);
            const id = location.hash.split('/')[1];
            await until(async () => { const v = await api('/api/agents/c/' + id); return v.task && !v.speaking; }, 60000);
            await until(() => [...document.querySelectorAll('[data-part=np-notice]')].some(n => /from your Library/.test(n.innerText)), 30000);
            const v = await api('/api/agents/c/' + id);
            return {library: (v.library || []).map(x => x.name),
                    notices: [...document.querySelectorAll('[data-part=np-notice]')].map(n => n.innerText).filter(t => /Library/.test(t)),
                    chips: document.querySelectorAll('#files [data-part=library-chip]').length}""", timeout=150)
        assert sent["library"] == ["weekly-report.pdf"] and sent["chips"] == 0, sent
        assert sent["notices"] == ["Added from your Library: weekly-report.pdf"], sent
        _shot(page, "sent-with-library-item.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()


# A plan started with a Library item: the plan says which step takes it, that step's Takes on
# the graph names it, and Start gives the run a read-only copy on that step.
def test_a_plan_started_with_a_library_item_shows_it_in_the_graphs_takes(lw, tmp_path):
    from harness.ui import host_runs

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, lw, "/")
        page.js("await until(() => document.getElementById('attach'), 30000); return 1")
        cid = _planned(page, lw, TRANSLATE, ["weekly-report.pdf"])
        page.js(f"location.hash = '#planner/{cid}'; return 1")
        page.js(CARD, timeout=90)
        lib = page.js("return document.querySelector('#plan-card [data-part=plan-library]').innerText.replace(/\\s+/g, ' ').trim()")
        assert lib.startswith("weekly-report.pdf (PDF) Given to step 1 as a read-only copy"), lib
        # The step's card on the graph: its entry's group opens into its steps; the first names
        # the item in its Takes.
        takes = page.js("""const host = document.querySelector('#plan-card [data-part=plan-workflow-graph]');
            const grp = await until(() => host.querySelector('.g-node[data-kind=group][data-node^="grp:s1-"]'), 15000);
            grp.dispatchEvent(new MouseEvent('click', {bubbles: true}));
            await until(() => host.querySelector('.g-node[data-node^="s1-pdf-math-translate/"]'), 15000);
            await new Promise(r => setTimeout(r, 500));
            const cands = [...host.querySelectorAll('.g-node[data-node^="s1-pdf-math-translate/"]')];
            for (const n of cands) {
              n.dispatchEvent(new MouseEvent('click', {bubbles: true}));
              await new Promise(r => setTimeout(r, 150));
              const t = host.querySelector('[data-part=graph-details]:not([hidden]) [data-part=graph-takes]');
              if (t) return {takes: t.textContent, node: n.dataset.node};
            }
            return {takes: '', nodes: cands.map(n => n.dataset.node)}""")
        assert takes["takes"] == "weekly-report.pdf from your Library", takes
        _shot(page, "plan-graph-takes.png")
        # Start: the run lives in the conversation (its strip), and is given the item.
        page.js("document.getElementById('plan-start').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 30000); return 1")
        assert len(lw["started"]) == 1
        argv = lw["started"][0]
        rid = argv[argv.index("--run-id") + 1]
        wf = json.loads((host_runs._ui_dir(lw["state"], rid) / "workflow.json").read_text())
        first = next(n for n in wf["nodes"] if n.get("entry") == "pdf-math-translate")
        assert [x["name"] for x in first["library"]] == ["weekly-report.pdf"], first
        assert (host_runs._ui_dir(lw["state"], rid) / "library" / lw["ids"]["weekly-report.pdf"]
                / "weekly-report.pdf").is_file()
        assert page.errors == [], page.errors
    finally:
        page.quit()


# Use in a conversation, on a Library item: a new conversation opens with the item on its draft.
def test_use_in_a_conversation_from_the_library(lw, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, lw, "/#library")
        page.js("await until(() => document.querySelectorAll('[data-part=library-items] [data-part=library-use]').length === 3, 30000); return 1")
        _shot(page, "library-use-buttons.png")
        got = page.js("""const card = document.querySelector('.lib-card[data-item="ITEM"]');
            const b = card.querySelector('[data-part=library-use]'); const said = b.textContent; b.click();
            await until(() => document.querySelector('#files [data-part=library-chip]') && !document.getElementById('composer').hidden
              && document.activeElement.id === 'input', 15000);
            return {said, hash: location.hash, title: document.getElementById('title').textContent,
                    chips: [...document.querySelectorAll('#files [data-part=library-chip]')].map(c => c.querySelector('.fname').textContent),
                    focus: document.activeElement.id}""".replace("ITEM", lw["ids"]["chart.png"]))
        assert got["said"] == "Use in a conversation" and got["chips"] == ["chart.png"], got
        assert got["hash"] in ("", "#") and got["focus"] == "input", got
        _shot(page, "use-in-a-conversation.png")
        # The list view has it too.
        page.js("location.hash = '#library'; await until(() => document.querySelector('[data-view=list]'), 15000);"
                " document.querySelector('[data-view=list]').click();"
                " await until(() => document.querySelectorAll('table.lib-list [data-part=library-use]').length === 3, 15000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.quit()


# An item no step takes: the plan says so plainly, Start waits; Remove clears it and Start is
# ready. At phone width and in dark too.
def test_an_unaccepted_kind_is_refused_plainly_before_the_run(lw, tmp_path):
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, lw, "/")
        page.js("await until(() => document.getElementById('attach'), 30000); return 1")
        cid = _planned(page, lw, SCAN_ONLY, ["budget.xlsx"])
        page.js(f"location.hash = '#planner/{cid}'; return 1")
        page.js(CARD, timeout=90)
        seen = page.js("""return {blocked: document.getElementById('plan-blocked').hidden ? '' : document.getElementById('plan-blocked').innerText,
            start: document.getElementById('plan-start').disabled,
            item: document.querySelector('[data-part=plan-library-refused]').innerText}""")
        assert seen["blocked"] == ("Nothing in this plan takes a spreadsheet (budget.xlsx). Ask Haskap "
                                   "to change the plan, or remove it."), seen
        assert seen["start"] is True and seen["item"] == "No step takes a spreadsheet", seen
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in ((1440, 900), (390, 844)):
                page.size(w, h)
                assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1, (w, scheme)
                page.js("document.querySelector('[data-part=plan-library]').scrollIntoView({block: 'center'}); return 1")
                _shot(page, f"refused-{w}-{scheme}.png")
        _media(page, "light")
        page.size(1440, 900)
        after = page.js("""document.querySelector('[data-part=plan-library-remove]').click();
            await until(() => !document.querySelector('#plan-card [data-part=plan-library]') && document.getElementById('plan-start'), 30000);
            await new Promise(r => setTimeout(r, 300));
            return {blocked: document.getElementById('plan-blocked').hidden, start: document.getElementById('plan-start').disabled,
                    notice: [...document.querySelectorAll('[data-part=np-notice]')].map(n => n.innerText).filter(t => /Removed/.test(t))}""")
        assert after["blocked"] is True and after["start"] is False, after
        page.js("await until(() => [...document.querySelectorAll('[data-part=np-notice]')].some(n => /Removed from this conversation: budget.xlsx/.test(n.innerText)), 30000); return 1")
        assert page.errors == [], page.errors
    finally:
        page.quit()
