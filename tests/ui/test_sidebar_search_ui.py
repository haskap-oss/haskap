# tests/ui/test_sidebar_search_ui.py
# Purpose: Checks in Chrome the sidebar's one search of projects and conversations: two labelled
#   sections, exact before prefix before weaker matches, a project result that shows the project
#   (expanded and marked, no conversation opened), a conversation result that opens that conversation,
#   results that follow renames, moves, Trash and a deleted project, the keyboard and the clear
#   button, the phone, and 500 conversations listed and searched without reading any history.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over tests/support/github_world.py's world (signed in, GitHub stood in).
# Conversations are synthetic session files; every change goes through the real routes, and the
# store (harness.decide.conversations) is read to check what was kept. No model is asked anything.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import json

import pytest

from harness.decide import conversations as conv
from harness.decide import spec_session
from tests.support import phone_layout, signin
from tests.support.browser import CHROME, Page
from tests.support.github_world import post
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("sidebar-search")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# Saves a synthetic conversation titled by its objective, the person's message last (nothing waits);
# waiting=True leaves the Task Planner's question last.
# Returns: its session id.
def _conversation(root, objective, *, waiting=False):
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective)
    spec_session.append(s, "human", objective, request_id="r-" + s.session_id)
    spec_session.append(s, "spec", "Which file should change?")
    if not waiting:
        spec_session.append(s, "human", "src/app.py", request_id="r2-" + s.session_id)
    spec_session.save(s, root)
    return s.session_id


# Opens a signed-in Chrome page at size, the sidebar drawn and shown.
# Returns: the Page.
def _open(ui, tmp_path, size):
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    signin.open_signed_in(page, ui, "/")
    page.js("await until(() => document.querySelector('#list a.conv'), 30000); return 1")
    _side(page, size)
    return page


# Shows the phone's sidebar when the page closed it.
def _side(page, size):
    if size == "phone" and not page.js("return document.body.classList.contains('nav-open')"):
        page.js("document.getElementById('menu').click(); await until(() => document.body.classList.contains('nav-open'));"
                " await new Promise(r => setTimeout(r, 350)); return 1")


# Saves a viewport screenshot named name at size when screenshots are wanted.
def _shot(page, name, size):
    if SHOTS.parts:
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / f"{name}-{size}.png")


# Puts text in the search box as typing does and waits for the list to redraw.
def _search(page, text):
    page.js(f"""const i = document.getElementById('side-search'); i.focus(); i.value = {json.dumps(text)};
      i.dispatchEvent(new Event('input')); await new Promise(r => setTimeout(r, 100)); return 1""")


# Returns: the results as drawn: the total line, each section's heading and count, the projects
#   (id, name) and the conversations (id, title, second line), and which result is chosen.
RESULTS = """const q = s => [...document.querySelectorAll(s)];
  return {total: (document.querySelector('[data-part=search-count]') || {}).innerText || '',
    heads: q('#list .search-hd').map(h => h.innerText.replace(/\\s+/g, ' ').trim()),
    projects: q('#list [data-part=search-project]').map(b => [b.dataset.id, b.querySelector('.proj-name').textContent]),
    convs: q('#list a.conv[data-part=side-row]').map(a => [a.dataset.id, a.querySelector('.l').innerText.trim(), a.querySelector('.m').innerText]),
    sel: (document.querySelector('#list .sr-sel') || {dataset: {}}).dataset.id || '',
    active: document.getElementById('side-search').getAttribute('aria-activedescendant') || ''}"""


# Waits until the results satisfy the JavaScript condition cond (over r, RESULTS), polled while the
# page reads the list again every two seconds. Returns: RESULTS.
def _until(page, cond):
    return page.js(f"""const read = () => {{ {RESULTS} }};
      await until(() => {{ const r = read(); return {cond}; }}, 30000); return read()""")


# A key press with its key code (Escape and the like) on whatever has focus.
def _key(page, key, code, vk):
    for kind in ("rawKeyDown", "keyUp"):
        page.call("Input.dispatchKeyEvent", type=kind, key=key, code=code, windowsVirtualKeyCode=vk)


# One query finds projects by name and conversations by title, in two labelled sections, exact
# before prefix before a word before a part of a word before all words; ties keep the list's order;
# case and white space do not matter; nothing in Trash. A project result shows its project expanded
# and marked and opens nothing; a conversation result opens that conversation and leaves its project
# as it was. The results follow a project rename, a conversation rename, a move, Trash and Restore
# and a deleted project, and each record is listed once.
def test_one_search_finds_projects_and_conversations(ui, tmp_path):
    root = ui["state"].tickets_root
    research = conv.create_project(root, "Research")
    experiments = conv.create_project(root, "Research Experiments")
    notes = conv.create_project(root, "Old research notes")
    parsers = conv.create_project(root, "Parsers")
    exact = _conversation(root, "Research")
    prefix = _conversation(root, "Research plan for parsers")
    word_a = _conversation(root, "Plot the research results")
    word_b = _conversation(root, "Deep research on dates")
    part = _conversation(root, "Preresearch idea")
    other = _conversation(root, "Fix the paginator")
    gone = _conversation(root, "Research we threw away")
    for cid, pid in ((exact, parsers), (prefix, parsers), (other, experiments), (gone, parsers)):
        conv.set_project(root, cid, pid["id"])
    conv.set_collapsed(root, experiments["id"], True)
    assert post(ui, f"/api/session/{gone}/trash", {})[1]["trashed"]
    page = _open(ui, tmp_path, "desktop")
    try:
        _search(page, "research")
        r = page.js(RESULTS)
        assert r["heads"] == ["Projects 3", "Conversations 6"] and r["total"] == "9 matches", r
        assert [n for _, n in r["projects"]] == ["Research", "Research Experiments", "Old research notes"], r
        # Equal matches keep the list's order: the most recent first. A conversation in a project
        # the search names comes after those whose title matches.
        assert [c[0] for c in r["convs"]] == [exact, prefix, word_b, word_a, part, other], r["convs"]
        assert r["convs"][0][2].startswith("Parsers · "), r["convs"][0]
        assert gone not in [c[0] for c in r["convs"]]
        assert page.js("return !document.querySelector('#jobs .jobs')"), "only the results while searching"
        _shot(page, "1-both-sections", "desktop")
        for q in ("RESEARCH", "  rEsEaRcH  "):
            _search(page, q)
            assert page.js(RESULTS)["projects"] == r["projects"] and page.js(RESULTS)["convs"] == r["convs"], q
        _search(page, "  research   experiments ")
        r = page.js(RESULTS)
        assert r["projects"] == [[experiments["id"], "Research Experiments"]] and r["heads"] == ["Projects 1", "Conversations 1"], r
        assert [c[0] for c in r["convs"]] == [other], r
        _search(page, "parsers plan")
        r = page.js(RESULTS)
        assert r["projects"] == [] and [c[0] for c in r["convs"]] == [prefix] and r["heads"] == ["Conversations 1"], r
        _search(page, "paginat")
        assert [c[0] for c in page.js(RESULTS)["convs"]] == [other]
        _search(page, "zebra")
        r = page.js(RESULTS)
        assert r["total"] == "No matching projects, conversations or runs." and r["heads"] == [] and not r["convs"], r
        _shot(page, "2-no-match", "desktop")

        # A project result: the project, expanded (kept), marked and focused; nothing opened.
        _search(page, "experiments")
        page.click(f"[data-part=search-project][data-id='{experiments['id']}']")
        shown = page.js(f"""const sec = await until(() => document.querySelector('#list [data-part=project][data-project="{experiments['id']}"]'));
          return {{hit: sec.classList.contains('proj-hit'), open: sec.querySelector('[data-part=project-toggle]').getAttribute('aria-expanded'),
            rows: [...sec.querySelectorAll('a.conv')].map(a => a.dataset.id), focus: document.activeElement.dataset.part,
            query: document.getElementById('side-search').value, hash: location.hash, view: view.kind}}""")
        assert shown == {"hit": True, "open": "true", "rows": [other], "focus": "project-toggle", "query": "",
                         "hash": "", "view": "none"}, shown
        _shot(page, "3-project-shown", "desktop")
        page.js("await until(() => !document.querySelector('#list .proj-hit'), 10000); return 1")
        assert next(p for p in conv.read_all(root)["projects"].values() if p["id"] == experiments["id"])["collapsed"] is False

        # A conversation result opens that conversation; its project stays.
        _search(page, "deep research")
        page.click(f"#list a.conv[data-id='{word_b}']")
        page.js(f"await until(() => view.id === '{word_b}' && location.hash === '#session/{word_b}'); return 1")
        assert conv.get(root, word_b)["project_id"] == ""

        # The results follow the records: a project renamed, a conversation renamed and moved.
        _search(page, "research")
        assert post(ui, f"/api/project/{notes['id']}/rename", {"name": "Archive"})[0] == 200
        assert post(ui, f"/api/conversation/{word_a}/rename", {"title": "Plot the outcomes"})[0] == 200
        assert post(ui, f"/api/conversation/{part}/move", {"project_id": research["id"]})[0] == 200
        r = _until(page, f"r.projects.length === 2 && !r.convs.some(c => c[0] === '{word_a}')"
                         f" && r.convs.some(c => c[0] === '{part}' && c[2].startsWith('Research · '))")
        assert [n for _, n in r["projects"]] == ["Research", "Research Experiments"], r
        _search(page, "archive")
        assert page.js(RESULTS)["projects"] == [[notes["id"], "Archive"]]
        _search(page, "outcomes")
        assert [c[0] for c in page.js(RESULTS)["convs"]] == [word_a]

        # Trash and Restore; a deleted project.
        _search(page, "research")
        assert post(ui, f"/api/session/{exact}/trash", {})[1]["trashed"]
        _until(page, f"!r.convs.some(c => c[0] === '{exact}')")
        assert post(ui, f"/api/session/{exact}/restore", {})[1]["restored"]
        _until(page, f"r.convs.length && r.convs[0][0] === '{exact}'")
        assert post(ui, f"/api/project/{research['id']}/delete", {})[0] == 200
        r = _until(page, "!r.projects.some(p => p[1] === 'Research')"
                         f" && r.convs.some(c => c[0] === '{part}' && !c[2].startsWith('Research · '))")
        assert conv.get(root, part)["project_id"] == "" and conv.get(root, exact)["project_id"] == parsers["id"]
        # Each record once.
        ids = [p[0] for p in r["projects"]] + [c[0] for c in r["convs"]]
        assert len(ids) == len(set(ids)), ids
        assert not page.errors, page.errors
    finally:
        page.close()

# A project's name finds its conversations too, after those whose title matches. A run is found by
# what its row says, its number and its state ("Run 1", "ready for review"), in a section of its
# own: each row names its conversation, then the run and its state, and opens the run. A
# conversation's result says where its newest run stands, not only the conversation's own state.
def test_search_finds_conversations_by_project_and_runs_by_number_and_state(ui, tmp_path):
    from tests.ui.test_waiting_sidebar_ui import _run

    root = ui["state"].tickets_root
    billing = conv.create_project(root, "Billing")
    fix = _conversation(root, "Fix the rounding")
    conv.set_project(root, fix, billing["id"])
    export = _conversation(root, "Billing export")
    _run(ui, "run-search-1", fix, "awaiting_approval")
    page = _open(ui, tmp_path, "desktop")
    try:
        # The run's state as its row in the list says it.
        state = page.js("const r = await until(() => document.querySelector('#list a.conv[data-id=run-search-1]'), 30000);"
                        " return r.querySelector('.m').innerText.split(' · ')[0]")
        assert state and not state.startswith("Run"), state
        _search(page, "billing")
        r = page.js(RESULTS)
        assert r["projects"] == [[billing["id"], "Billing"]] and [c[0] for c in r["convs"]] == [export, fix], r
        assert r["convs"][1][2].startswith(f"Billing · Run 1 · {state}"), r["convs"][1]
        for q in (state.lower(), "run 1"):
            _search(page, q)
            r = page.js(RESULTS)
            runs = [c for c in r["convs"] if c[0] == "run-search-1"]
            assert runs and runs[0][1] == "Fix the rounding" and f"Run 1 · {state}" in runs[0][2], (q, r)
            assert any(h.startswith("Runs ") for h in r["heads"]), (q, r)
        _shot(page, "3-runs-by-number", "desktop")
        page.click("#list a.conv[data-id=run-search-1]")
        page.js("await until(() => view.kind === 'run' && view.id === 'run-search-1'); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()



# The keyboard: Down and Up choose a result (said to screen readers through the search box), Enter
# opens the chosen one, Escape ends the search, and the clear button empties it. At phone size the
# results fit, a project result keeps the list open on its project, and a conversation result opens.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_search_by_keyboard_and_on_a_phone(ui, tmp_path, size):
    root = ui["state"].tickets_root
    proj = conv.create_project(root, "Research Experiments with a rather long project name")
    a = _conversation(root, "Research the reading speed of very long conversation titles in a narrow list")
    b = _conversation(root, "Research the parser")
    conv.set_project(root, a, proj["id"])
    page = _open(ui, tmp_path, size)
    try:
        box = page.js("const i = document.getElementById('side-search'); return {ph: i.placeholder, label: i.getAttribute('aria-label'),"
                      " fits: i.scrollWidth <= i.clientWidth + 1}")
        assert box == {"ph": "Search", "label": "Search projects and conversations", "fits": True}, box
        page.js("document.getElementById('side-search').focus(); return 1")
        page.type("research")
        r = _until(page, "r.projects.length === 1 && r.convs.length === 2")
        assert page.js("return !document.getElementById('side-search-clear').hidden")
        page.press("ArrowDown")
        r = page.js(RESULTS)
        assert r["sel"] == proj["id"] and r["active"], r
        page.press("ArrowDown")
        page.press("ArrowDown")
        page.press("ArrowUp")
        r = page.js(RESULTS)
        assert r["sel"] == r["convs"][0][0], r
        _shot(page, "4-keyboard", size)
        if size == "phone":
            phone_layout.settle(page)
            got = phone_layout.problems(page)
            assert got["page"] <= 1 and not got["past"] and not got["wide"], got
            wide = page.js("return [...document.querySelectorAll('#list .search-proj, #list a.conv')].filter(e => e.getBoundingClientRect().right > innerWidth).length")
            assert wide == 0
        chosen = r["sel"]
        page.press("Enter")
        page.js(f"await until(() => view.id === '{chosen}' && location.hash === '#session/{chosen}'); return 1")
        _side(page, size)

        # Escape ends the search; so does the clear button.
        _search(page, "parser")
        assert [c[0] for c in page.js(RESULTS)["convs"]] == [b]
        page.js("document.getElementById('side-search').focus(); return 1")
        _key(page, "Escape", "Escape", 27)
        state = page.js("return {q: document.getElementById('side-search').value, results: !!document.querySelector('[data-part=search-count]'),"
                        " projects: !!document.querySelector('#list [data-part=project]'), open: document.body.classList.contains('nav-open')}")
        assert state["q"] == "" and not state["results"] and state["projects"], state
        assert state["open"] or size == "desktop", "Escape ends the search, not the phone's list"
        _search(page, "parser")
        page.click("#side-search-clear")
        assert page.js("return document.getElementById('side-search').value === '' && !document.querySelector('[data-part=search-count]')"
                       " && document.activeElement.id === 'side-search'")

        # Enter on a project result shows the project.
        _search(page, "experiments")
        page.js("document.getElementById('side-search').focus(); return 1")
        page.press("Enter")
        page.js(f"await until(() => document.querySelector('#list [data-part=project][data-project=\"{proj['id']}\"].proj-hit')); return 1")
        assert page.js("return document.body.classList.contains('nav-open')") or size == "desktop"
        _shot(page, "5-project-shown", size)
        assert not page.errors, page.errors
    finally:
        page.close()


# 500 conversations (30 of them waiting for an answer): the list, Needs your attention and a search are
# drawn from the light lists alone, with no conversation's history asked for, and quickly; the
# search's results are exact before prefix.
def test_five_hundred_conversations_without_histories(ui, tmp_path):
    root = ui["state"].tickets_root
    proj = conv.create_project(root, "Bulk")
    ids = [_conversation(root, f"Item {n:03d} of the bulk list", waiting=n % 17 == 0) for n in range(500)]
    for cid in ids[:40]:
        conv.set_project(root, cid, proj["id"])
    page = _open(ui, tmp_path, "desktop")
    try:
        # The 30 and the world's run that waits for approval: the first five, and Show all for the 31.
        page.js("await until(() => document.querySelectorAll('#jobs [data-part=waiting] a.conv').length === 5"
                " && (document.querySelector('[data-part=needs-more]') || {}).innerText === 'Show all 31', 60000); return 1")
        took = page.js("""const t0 = performance.now(); paintSidebar(false); const draw = performance.now() - t0;
          const i = document.getElementById('side-search'); i.value = 'item 377 of the bulk list';
          const t1 = performance.now(); i.dispatchEvent(new Event('input')); const search = performance.now() - t1;
          return {draw, search, rows: document.querySelectorAll('#list a.conv').length}""")
        assert took["draw"] < 1500 and took["search"] < 1500, took
        r = page.js(RESULTS)
        assert r["convs"][0][1] == "Item 377 of the bulk list" and len(r["convs"]) == 1, r["convs"][:3]
        # Those that start with the query first, then those with each of its words.
        _search(page, "item 37")
        got = [c[1][5:8] for c in page.js(RESULTS)["convs"]]
        assert sorted(got[:10]) == [f"{n}" for n in range(370, 380)] and sorted(got[10:]) == ["037", "137", "237", "337", "437"], got
        asked = page.js("return performance.getEntriesByType('resource').map(e => new URL(e.name).pathname)"
                        ".filter(p => p.startsWith('/api/session/'))")
        assert asked == [], asked[:5]
        _search(page, "")
        _shot(page, "6-five-hundred", "desktop")
        assert not page.errors, page.errors
    finally:
        page.close()
