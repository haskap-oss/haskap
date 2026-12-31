# tests/ui/test_project_context_ui.py
# Purpose: Checks the project context on the UI server: the project context routes (readiness,
#   knowledge, overrides, refusals), the sharing switch, the index woken after writes and never on
#   a read, the page script, and the project's sheet in Chrome at desktop and phone size.
# Used by: pytest (scripts/run_tests.py collects it).
# Every run and project is a synthetic record in the test's own tickets and host runs folders
# (harness.record.conversations, tests/support/host_records.py): each run was started from a
# conversation with Haskap's plan, its task the knowledge's goal; the real UI server runs on the
# stand-ins (the journey fixture). No model is asked anything. HASKAP_TEST_SHOTS names a
# directory for screenshots (project-context/).

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from harness.context import project_knowledge
from harness.haskap_agents import conversation
from harness.record import conversations as conv
from harness.record import events
from harness.ui import project_context_view as pcv
from tests.support import host_records as hr
from tests.support import phone_layout, signin
from tests.support.browser import CHROME, Page
from tests.support.planner_world import api
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
SHOTS = shots_folder("project-context")


# Points the UI's host runs folder at the test's own (the index reads it at each pass).
# Returns: the folder.
@pytest.fixture
def hosts(journey, monkeypatch) -> Path:
    folder = Path(journey["tmp"]) / "host-runs"
    monkeypatch.setattr(journey["state"], "host_runs_root", folder, raising=False)
    return folder


# Writes host run rid, finished, started from the plan of conversation with Haskap cid, whose
# task's goal is problem (its knowledge's goal); places the conversation in project pid when
# given.
# Returns: cid.
def _run(ui: dict, cid: str, rid: str, problem: str, pid: str = "") -> str:
    hr.write_run(Path(ui["state"].host_runs_root), rid, goal=problem, conversation=cid,
                 wf=hr.plan_workflow(goal=problem, title=problem[:40]),
                 status={"status": "ended", "outcome": "completed"},
                 evs=(events.HostEnded(kind="completed", detail="done", steps=3),))
    hr.planner(cid, runs=(rid,), request=problem)
    if pid:
        conv.set_project(Path(ui["state"].tickets_root), cid, pid, kind="planner")
    return cid


# The readiness line: ready, building with counts, or not available with its reason.
def test_readiness_words():
    assert pcv.readiness({"ready": True, "indexed": 3, "known": 3}) == {"state": "ready",
                                                                       "text": "Ready"}
    assert pcv.readiness({"ready": False, "building": True, "indexed": 340, "known": 1000}) == {
        "state": "building", "text": "Indexing 340 of 1,000 sources"}
    assert pcv.readiness({"problem": "disk full"})["text"] == "Not available: disk full"
    assert pcv.readiness(None)["state"] == "building"


# ------------------------------------------------------------------ the routes

# Waits until GET /api/project/<pid>/context lists an entry whose text holds words (the index is
# woken first, as a change wakes it).
# Returns: the answer.
def _context_with(ui: dict, pid: str, words: str, timeout: float = 60.0) -> dict:
    ui["state"].wake_context()
    deadline = time.monotonic() + timeout
    while True:
        status, out = api(ui, "GET", f"/api/project/{pid}/context")
        assert status == 200, out
        if words in json.dumps(out["knowledge"]) or time.monotonic() > deadline:
            return out
        time.sleep(0.3)


# Returns: the knowledge entry of answer out whose text holds words.
def _entry(out: dict, words: str) -> dict:
    return next(e for g in out["knowledge"]["groups"].values() for e in g["items"]
                if words in e["text"])


# The project's sheet: an unknown project is 404; a project's answer has its sharing switch (on
# by default), the index's readiness in words and the knowledge with its sources. Turning sharing
# off is kept and deletes nothing. An override is checked: an unknown action or a correction
# without text is refused (400), an item of another project is refused (404); Exclude is kept and
# shown, Restore clears it, and no run record changes.
def test_the_project_context_routes(journey, hosts):
    ui, root = journey, Path(journey["state"].tickets_root)
    status, out = api(ui, "GET", "/api/project/nope/context")
    assert status == 404, out
    pid, other = conv.create_project(root, "Exports")["id"], conv.create_project(root, "Q")["id"]
    src = _run(ui, "planner-00000000000000a1", "host-20261019-080000-0000a1",
               "Add a CSV export endpoint to the service.", pid)
    q = _run(ui, "planner-00000000000000a2", "host-20261019-080000-0000a2",
             "Rename the import button.", other)
    out = _context_with(ui, pid, "CSV export endpoint")
    assert out["ok"] and out["project"] == {"id": pid, "name": "Exports"}
    assert out["share_context"] is True
    assert out["readiness"]["state"] in ("ready", "building") and out["readiness"]["text"]
    goal = _entry(out, "CSV export endpoint")
    assert goal["source"]["conversation_id"] == src
    assert goal["source"]["link"] == f"#planner/{src}"
    assert q not in json.dumps(out)

    status, got = api(ui, "POST", f"/api/project/{pid}/context", {"share_context": False})
    assert status == 200 and got["ok"], got
    out = _context_with(ui, pid, "CSV export endpoint")
    assert out["share_context"] is False and _entry(out, "CSV export endpoint")
    assert conv.read_all(root)["projects"][pid]["share_context"] is False

    audit = hosts / "host-20261019-080000-0000a1" / "audit.jsonl"
    before = audit.read_text(encoding="utf-8")
    url = f"/api/project/{pid}/knowledge"
    assert api(ui, "POST", url, {"key": goal["key"], "action": "delete"})[0] == 400
    assert api(ui, "POST", url, {"key": goal["key"], "action": "correct", "text": " "})[0] == 400
    theirs = _entry(_context_with(ui, other, "import button"), "import button")
    assert api(ui, "POST", url, {"key": theirs["key"], "action": "exclude"})[0] == 404
    status, got = api(ui, "POST", url, {"key": goal["key"], "action": "exclude"})
    assert status == 200 and got["override"]["action"] == "exclude", got
    assert project_knowledge.read(root)["overrides"][goal["key"]]["project_id"] == pid
    shown = _entry(_context_with(ui, pid, "CSV export endpoint"), "CSV export endpoint")
    assert shown["override"], shown
    status, got = api(ui, "POST", url, {"key": goal["key"], "action": "restore"})
    assert status == 200 and got["override"] is None
    assert goal["key"] not in project_knowledge.read(root)["overrides"]
    assert audit.read_text(encoding="utf-8") == before


# The index is woken after a write that succeeded (a new project) and never by a read (the list,
# the conversations with Haskap, the project's sheet) or by a refused write. The server wakes it once the answer
# is sent (do_POST), so the wake is waited for; once it came, nothing else woke it.
def test_the_index_is_woken_by_writes_and_never_by_reads(journey, monkeypatch):
    import time

    ui, state = journey, journey["state"]
    root = Path(state.tickets_root)
    woken: list[int] = []
    monkeypatch.setattr(state.context_indexer, "wake", lambda: woken.append(1))
    pid = conv.create_project(root, "Reads")["id"]
    for path in ("/api/conversations", "/api/agents/conversations", f"/api/project/{pid}/context"):
        assert api(ui, "GET", path)[0] == 200, path
    assert woken == []
    assert api(ui, "POST", "/api/project/nope/rename", {"name": "x"})[0] == 422
    assert woken == []
    assert api(ui, "POST", "/api/projects", {"name": "Writes"})[0] == 200
    deadline = time.monotonic() + 10
    while not woken and time.monotonic() < deadline:
        time.sleep(0.02)
    # A late wake from a read or the refusal would show here too: each was answered before the
    # write was sent.
    time.sleep(0.3)
    assert woken == [1]


# The page script is valid JavaScript.
def test_the_page_script_parses():
    import shutil

    from harness.runtime import toolchains

    pinned = toolchains.node()
    node = shutil.which("node") or (pinned and str(pinned["bin"] / "node"))
    if not node:
        pytest.skip("no Node.js here")
    got = subprocess.run([str(node), "--check", str(ROOT / "harness/ui/page/projctx.js")],
                         capture_output=True, text=True, check=False)
    assert got.returncode == 0, got.stderr


# ------------------------------------------------------------------ in Chrome

# Takes a screenshot named name when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        time.sleep(0.4)
        page.shot(SHOTS / f"{name}.png")


# Opens the ⋯ menu of the project named name and chooses Project context.
def _open_project_context(page, name: str) -> None:
    page.click(f'[data-part=project][aria-label="Project {name}"] [data-part=project-menu]')
    page.click("#project-context")
    page.js("await until(() => document.querySelector('[data-part=context-readiness]'), 30000); return 1")


# Closes the open dialog with Escape, pressed inside it.
def _close(page) -> None:
    page.js("const d = await until(() => document.querySelector('.modal [role=dialog]'), 10000);"
            " const f = d.contains(document.activeElement) ? document.activeElement : d;"
            " f.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
            " await until(() => !document.querySelector('.modal'), 10000); return 1")


# The project's ⋯ menu opens Project context: the switch with its exact words and hint, the
# readiness line, and the knowledge with its actions; Exclude is shown with Restore. At phone size
# (390x844) the sheet fits.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_project_sheet_in_chrome(journey, hosts, tmp_path):
    ui, root = journey, Path(journey["state"].tickets_root)
    pid = conv.create_project(root, "Exports")["id"]
    _run(ui, "planner-00000000000000b1", "host-20261019-080000-0000b1",
         "Add a CSV export endpoint to the service.", pid)
    _run(ui, "planner-00000000000000b2", "host-20261019-080000-0000b2",
         "Speed up the export parser.", pid)
    # A conversation with Haskap in the project, so the sidebar lists the project.
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    cid = "planner-0123456789abcdef"
    (folder / f"{cid}.json").write_text(json.dumps({
        "id": cid, "kind": "planner", "version": 1, "request": "Write a client for the CSV export.",
        "messages": [], "runs": [], "created": 1.0, "updated": 1.0, "state": "open"}), encoding="utf-8")
    conv.set_project(root, cid, pid, kind="planner")
    _context_with(ui, pid, "CSV export endpoint")
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, ui, "/")
        _open_project_context(page, "Exports")
        sheet = page.js("""const b = document.querySelector('[data-part=project-context]');
          const cb = document.getElementById('share-context');
          return {checked: cb.checked, label: cb.parentElement.innerText.trim(),
            hint: document.getElementById('share-context-hint').innerText,
            ready: b.querySelector('[data-part=context-readiness]').innerText,
            items: b.querySelectorAll('[data-part=knowledge-item]').length}""")
        assert sheet["checked"] is True and sheet["label"] == "Share context between conversations"
        assert sheet["hint"] == ("Allow agents to use relevant information from other conversations"
                                 " in this project.")
        assert sheet["ready"].startswith("Index: ") and sheet["items"] >= 2, sheet
        _shot(page, "desktop-1-project-context")
        page.click("[data-part=knowledge-item] [data-part=knowledge-exclude]")
        page.js("await until(() => document.querySelector('[data-part=knowledge-restore]'), 10000); return 1")
        assert "Excluded by you" in page.js("return document.querySelector('[data-part=project-context]').innerText")
        page.click("#share-context")
        page.js(f"await until(async () => (await api('/api/project/{pid}/context')).share_context === false, 10000); return 1")
        _shot(page, "desktop-2-sharing-off")
        _close(page)
        assert not page.errors, page.errors

        page.size(*phone_layout.PHONE)
        phone_layout.settle(page)
        page.click("#menu")
        page.js("await until(() => document.body.classList.contains('nav-open'), 10000); return 1")
        _open_project_context(page, "Exports")
        phone_layout.assert_fits(page, "project context")
        _shot(page, "phone-1-project-context")
        assert not page.errors, page.errors
    finally:
        page.close()


# "Show more" goes on from where the list ends, each time: pressed again it gave the second part once more, and what came
# after that never.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_a_long_list_of_what_is_known_is_shown_to_its_end(journey, tmp_path):
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey, "/")
        assert page.js("""const own = api;
          api = async (p, o) => { if (!p.startsWith('/api/project/p1/context')) return own(p, o);
            const at = Number(new URL(p, location.href).searchParams.get('offset') || 0);
            const items = Array.from({length: Math.min(30, 100 - at)}, (_, i) => ({key: 'k' + (at + i), ref: '', text: 'Goal ' + (at + i),
              kind: 'goal', kind_label: 'Goal', status: '', status_label: '', current: true, source: {}}));
            return {ok: true, share_context: true, readiness: {}, knowledge: {groups: {goals: {label: 'Goals', total: 100, offset: at, items}}}}; };
          projCtxSheet({id: 'p1', name: 'Long'});
          const rows = () => [...document.querySelectorAll('[data-part=knowledge-item]')];
          const more = () => [...document.querySelectorAll('[data-part=knowledge-group] > button')][0];
          await until(() => rows().length, 10000);
          const said = [];
          for (let n = 0; more() && n < 6; n++) { said.push(more().textContent); const was = rows().length; more().click();
            await until(() => rows().length > was, 10000); await until(() => !more() || !more().disabled, 10000); }
          const texts = rows().map(x => (x.innerText.match(/Goal \\d+/) || [''])[0]);
          return [said, texts.length, new Set(texts).size]""") == [["Show more (70)", "Show more (40)", "Show more (10)"], 100, 100]
        assert not page.errors, page.errors
    finally:
        page.close()
