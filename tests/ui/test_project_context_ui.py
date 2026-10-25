# tests/ui/test_project_context_ui.py
# Purpose: Checks the project context on the UI server: each Task Planner reply's "Used context from
#   N project conversations." view (only what was supplied, each source's state now, the excerpt of a
#   permanently deleted source hidden), the project context routes (readiness, knowledge, overrides,
#   refusals), the sharing switches, the index woken after writes and never on a read, the
#   conversation placed in its project before its first turn, the page script, and the sheets in
#   Chrome at desktop and phone size.
# Used by: pytest (scripts/run_tests.py collects it).
# Every conversation, run and project is a synthetic record in the test's own tickets and runs
# folders (harness.decide.spec_session, harness.decide.conversations, tests/support/audit_fixture.py);
# the real UI server runs on the stand-ins (the journey fixture). No model is asked anything.
# HASKAP_TEST_SHOTS names a directory for screenshots (project-context/).

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import conversation_trash as ct
from harness.decide import conversations as conv
from harness.decide import project_knowledge, spec_session
from harness.ui import conversation_list, server
from harness.ui import project_context_view as pcv
from tests.support import phone_layout, signin
from tests.support.browser import CHROME, Page
from tests.support.planner_world import api
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
SHOTS = shots_folder("project-context")
INTERFACE_TEXT = "GET /export returns RFC 4180 CSV with a header row."
NODE_CANDIDATES = (
    Path("/var/tmp/haskap-rounds/r29-moved/i27/checkout/haskap-data/toolchains/node-v24.21.0-linux-x64/bin/node"),)


# A UIState on the trial mode with the test's own runs and tickets folders.
@pytest.fixture
def state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    return server.UIState(config, CONFIG, tmp_path / "tickets")


# Returns: one supplied item as the turn record keeps it (spec_session.Turn.context "supplied").
def _item(cid: str, ref: str, text: str, *, kind="requirement", kind_label="requirement",
          status="user_confirmed", status_label="confirmed by you", current=True, via="prompt",
          title="CSV export", conversation_kind="session") -> dict:
    return {"ref": ref, "key": f"s:{cid}:{ref}", "conversation_id": cid,
            "conversation_kind": conversation_kind, "title": title, "kind": kind,
            "kind_label": kind_label, "status": status, "status_label": status_label,
            "current": current, "text": text, "ts": "2026-09-12T10:00:00Z", "run_id": "",
            "candidate_id": "", "message_id": "", "artifact": "",
            "why": {"terms": ["export", "csv"], "reason": f"{kind_label}, {status_label}"},
            "via": via}


# Returns: a turn's context record (spec_session.Turn.context) supplying items of project pid.
def _ctx(pid: str, *items: dict, dropped: int = 0) -> dict:
    return {"pack_id": "ctx-0123456789ab", "project_id": pid, "project_name": "P",
            "state": "supplied", "why": "", "index": {"ready": True, "indexed": 4, "known": 4},
            "budget_chars": 12800, "retrieved": len(items) + dropped,
            "dropped_for_budget": dropped, "supplied": list(items),
            "cited": [items[0]["ref"]] if items else [], "tool_calls": []}


# Saves conversation sid of the person's opening and the Task Planner's answers; turns is a list
# of (who, text, context).
def _session(root: Path, sid: str, objective: str, turns=(), repo: str = "") -> str:
    s = spec_session.Session(session_id=sid, objective=objective, repo_path=repo)
    spec_session.append(s, "human", objective)
    for who, text, ctx in turns:
        spec_session.append(s, who, text)
        s.turns[-1].context = ctx
    spec_session.save(s, root)
    return sid


# ------------------------------------------------------------------ the reply view

# A reply's view lists only the items its turns supplied, grouped by source conversation, counts
# the sources ("1 project conversation", "2 project conversations"), joins the validation turn the
# model answered with the reply after it, says why each item was chosen, and never lists what was
# retrieved but left out for the budget. The page gets the view and never the raw record, and
# reading it writes nothing.
def test_a_reply_lists_only_what_was_supplied_by_source_conversation(state):
    root = state.tickets_root
    p = conv.create_project(root, "Exports")
    for cid in ("spec-src-a", "spec-src-b", "spec-new"):
        conv.set_project(root, cid, p["id"])
    one = _item("spec-src-a", "K1a2b3c", "GET /export returns RFC 4180 CSV with a header row.")
    two = _item("spec-src-b", "K77c1d0", "parse_time_s 0.182, lower is better",
                kind="measured_result", kind_label="measured result",
                status="haskap_measured", status_label="measured by Haskap",
                title="Speed up parser", via="tool")
    _session(root, "spec-new", "Write a client for the export.", [
        ("system", "That ticket did not pass validation:\n- x", _ctx(p["id"], one, dropped=5)),
        ("spec", "Ticket ready.", _ctx(p["id"], two)),
        ("human", "Thanks", None),
        ("spec", "Anything else?", _ctx(p["id"], one))])
    # A page read writes nothing: no file of the tickets folder changes and no index is made.
    files = lambda: {str(f): (f.stat().st_mtime_ns, f.stat().st_size)
                     for f in root.rglob("*") if f.is_file()}
    before = files()
    view = state.session_view(spec_session.load(root, "spec-new"))
    assert files() == before and not (root / "context").exists()
    assert not any("context" in t for t in view["turns"]), "the raw record reaches the page"
    replies = [t for t in view["turns"] if t["who"] == "spec"]
    first, second = replies[0]["context_view"], replies[1]["context_view"]
    assert first["label"] == "Used context from 2 project conversations." and first["count"] == 2
    assert second["label"] == "Used context from 1 project conversation."
    by = {s["conversation_id"]: s for s in first["sources"]}
    assert set(by) == {"spec-src-a", "spec-src-b"}
    a = by["spec-src-a"]
    assert a["link"] == "#session/spec-src-a" and a["now"] == "current"
    assert [i["text"] for i in a["items"]] == ["GET /export returns RFC 4180 CSV with a header row."]
    assert a["items"][0]["kind_label"] == "requirement"
    assert a["items"][0]["status_label"] == "confirmed by you"
    assert a["items"][0]["why"] == "Shares the words export, csv."
    assert by["spec-src-b"]["items"][0]["via"] == "tool"
    # Five were found and not sent: counted on the record, never listed as used.
    assert sum(len(s["items"]) for s in first["sources"]) == 2
    assert "context_view" not in next(t for t in view["turns"] if t["who"] == "system")
    assert "context_view" not in next(t for t in view["turns"] if t["who"] == "human")


# Each source says what it is now, from the store at the time of reading: in Trash, moved to
# another project, no longer shared (the project's switch off), outdated (every item used from it
# was replaced) or deleted permanently, whose excerpt and link are no longer shown.
def test_each_source_says_its_state_now_and_a_deleted_one_shows_no_excerpt(state):
    root = state.tickets_root
    p, q = conv.create_project(root, "Exports"), conv.create_project(root, "Other")
    for cid in ("spec-trash", "spec-moved", "spec-old", "spec-gone", "spec-here"):
        conv.set_project(root, cid, p["id"])
    secret_text = "Use method A for parsing."
    items = [_item("spec-trash", "K000001", "Trashed source text."),
             _item("spec-moved", "K000002", "Moved source text."),
             _item("spec-old", "K000003", secret_text, current=False),
             _item("spec-gone", "K000004", "Deleted source text.")]
    _session(root, "spec-here", "Write the parser.", [("spec", "Done.", _ctx(p["id"], *items))])
    conv.update(root, "spec-trash", trashed_at="2026-10-19T08:00:00Z")
    conv.set_project(root, "spec-moved", q["id"])
    ct.record(root, "deleted", "spec-gone", at=ct.now_utc(), by="you")
    conv.forget(root, "spec-gone")

    def now() -> dict:
        v = state.session_view(spec_session.load(root, "spec-here"))
        return {s["conversation_id"]: s for s in v["turns"][-1]["context_view"]["sources"]}

    by = now()
    assert by["spec-trash"]["now"] == "in Trash"
    assert by["spec-moved"]["now"] == "moved to another project"
    assert by["spec-old"]["now"] == "outdated" and by["spec-old"]["items"][0]["current"] is False
    gone = by["spec-gone"]
    assert gone["now"] == "deleted" and gone["link"] == "" and gone["title"] == "A deleted conversation"
    assert gone["items"][0]["text"] == "" and "Deleted source text." not in json.dumps(by)
    # The record on disk keeps what was sent (the conversation's own file).
    assert "Deleted source text." in spec_session.path_for(root, "spec-here").read_text()
    conv.set_sharing(root, p["id"], False)
    assert now()["spec-old"]["now"] == "no longer shared"


# A conversation whose turns carry no context record gets no view; a damaged record (not a
# dict, items without a conversation) gives none either, and the view never fails the page.
def test_no_record_or_a_damaged_one_gives_no_view(state):
    root = state.tickets_root
    _session(root, "spec-plain", "Hello", [("spec", "Hi.", None)])
    v = state.session_view(spec_session.load(root, "spec-plain"))
    assert all("context_view" not in t and "context" not in t for t in v["turns"])
    turns = [{"who": "spec", "text": "x", "context": "not a record"},
             {"who": "spec", "text": "y", "context": {"supplied": [{"text": "no source"}, 7]}}]
    assert pcv.context_views(turns, root) == [{"who": "spec", "text": "x"},
                                                  {"who": "spec", "text": "y"}]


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
# shown, Restore clears it, and no conversation file changes.
def test_the_project_context_routes(journey):
    ui, root = journey, Path(journey["state"].tickets_root)
    status, out = api(ui, "GET", "/api/project/nope/context")
    assert status == 404, out
    pid, other = conv.create_project(root, "Exports")["id"], conv.create_project(root, "Q")["id"]
    _session(root, "spec-ui-src", "Add a CSV export endpoint to the service.",
             [("spec", "Noted.", None)])
    _session(root, "spec-ui-q", "Rename the import button.", [("spec", "Noted.", None)])
    conv.set_project(root, "spec-ui-src", pid)
    conv.set_project(root, "spec-ui-q", other)
    out = _context_with(ui, pid, "CSV export endpoint")
    assert out["ok"] and out["project"] == {"id": pid, "name": "Exports"}
    assert out["share_context"] is True
    assert out["readiness"]["state"] in ("ready", "building") and out["readiness"]["text"]
    goal = _entry(out, "CSV export endpoint")
    assert goal["source"]["conversation_id"] == "spec-ui-src"
    assert goal["source"]["link"] == "#session/spec-ui-src"
    assert "spec-ui-q" not in json.dumps(out)

    status, got = api(ui, "POST", f"/api/project/{pid}/context", {"share_context": False})
    assert status == 200 and got["ok"], got
    out = _context_with(ui, pid, "CSV export endpoint")
    assert out["share_context"] is False and _entry(out, "CSV export endpoint")
    assert conv.read_all(root)["projects"][pid]["share_context"] is False

    before = spec_session.path_for(root, "spec-ui-src").read_text()
    url = f"/api/project/{pid}/knowledge"
    assert api(ui, "POST", url, {"key": goal["key"], "action": "delete"})[0] == 400
    assert api(ui, "POST", url, {"key": goal["key"], "action": "correct", "text": " "})[0] == 400
    q = _entry(_context_with(ui, other, "import button"), "import button")
    assert api(ui, "POST", url, {"key": q["key"], "action": "exclude"})[0] == 404
    status, got = api(ui, "POST", url, {"key": goal["key"], "action": "exclude"})
    assert status == 200 and got["override"]["action"] == "exclude", got
    assert project_knowledge.read(root)["overrides"][goal["key"]]["project_id"] == pid
    shown = _entry(_context_with(ui, pid, "CSV export endpoint"), "CSV export endpoint")
    assert shown["override"], shown
    status, got = api(ui, "POST", url, {"key": goal["key"], "action": "restore"})
    assert status == 200 and got["override"] is None
    assert goal["key"] not in project_knowledge.read(root)["overrides"]
    assert spec_session.path_for(root, "spec-ui-src").read_text() == before


# The index is woken after a write that succeeded (a new project) and never by a read (the list,
# a conversation, the project's sheet) or by a refused write.
def test_the_index_is_woken_by_writes_and_never_by_reads(journey, monkeypatch):
    ui, state = journey, journey["state"]
    root = Path(state.tickets_root)
    woken: list[int] = []
    monkeypatch.setattr(state.context_indexer, "wake", lambda: woken.append(1))
    pid = conv.create_project(root, "Reads")["id"]
    _session(root, "spec-ui-read", "Hello", [("spec", "Hi.", None)])
    for path in ("/api/conversations", "/api/session/spec-ui-read", f"/api/project/{pid}/context"):
        assert api(ui, "GET", path)[0] == 200, path
    assert woken == []
    assert api(ui, "POST", "/api/project/nope/rename", {"name": "x"})[0] == 422
    assert woken == []
    assert api(ui, "POST", "/api/projects", {"name": "Writes"})[0] == 200
    assert woken == [1]


# A conversation started from a project ("New conversation here") is in that project when its
# first turn starts, not after it.
def test_a_conversation_started_in_a_project_is_there_before_its_first_turn(journey, monkeypatch,
                                                                            tmp_path):
    from tests.ui.test_projects import _checkout

    ui, state = journey, journey["state"]
    root = Path(state.tickets_root)
    state.target_override = _checkout(tmp_path / "w" / "here", "https://github.com/octo/here.git")
    pid = conv.create_project(root, "Here")["id"]
    at_start: list[str] = []
    monkeypatch.setattr(state, "_start_turn",
                        lambda sid, **kw: at_start.append(conv.get(root, sid)["project_id"]))
    status, out = api(ui, "POST", "/api/session", {"objective": "Add a word counter.",
                                                   "project_id": pid, "request_id": "req-here-1"})
    assert status == 202, out
    assert at_start == [pid]
    assert conv.get(root, out["session_id"])["project_source"] == "manual"


# A conversation that belongs in a project by its repository is placed there before its Task
# Planner turn runs (the turn's context is that project's), and a person's own choice is kept.
def test_a_turn_runs_after_its_conversation_is_placed_in_its_project(state, tmp_path, monkeypatch):
    from tests.ui.test_projects import _checkout

    root = Path(state.tickets_root)
    repo = _checkout(tmp_path / "w" / "exports", "https://github.com/octo/exports.git")
    pid = conv.create_project(root, "Exports")["id"]
    _session(root, "spec-ui-first", "Add the export.", [("spec", "Noted.", None)], repo=str(repo))
    # Listed (grouped automatically by its repository), then moved by the person into their own
    # project, which takes the repository (harness.decide.conversations).
    conversation_list.listing(state)
    conv.set_project(root, "spec-ui-first", pid)
    assert conv.read_all(root)["projects"][pid]["repo"] == "octo/exports"
    _session(root, "spec-ui-mine", "Add docs for the export.", repo=str(repo))
    conv.set_project(root, "spec-ui-mine", "")
    _session(root, "spec-ui-next", "Add a client for the export.", repo=str(repo))
    seen: dict[str, str] = {}

    # The turn's child, stood in: records where its conversation is when it starts.
    def child(sid, **kw):
        seen[sid] = conv.get(root, sid)["project_id"]
        return 0, ""

    monkeypatch.setattr(state, "run_spec_turn", child)
    monkeypatch.setattr(state, "planner_blocker", lambda s: None)
    state._take_turn("spec-ui-next")
    state._take_turn("spec-ui-mine")
    assert seen == {"spec-ui-next": pid, "spec-ui-mine": ""}


# The page script is valid JavaScript.
def test_the_page_script_parses():
    node = next((p for p in NODE_CANDIDATES if p.exists()), None)
    if node is None:
        from harness.runtime import toolchains

        node = getattr(toolchains, "node", lambda: None)()
    if node is None:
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


# A reply that used two project conversations shows the quiet line "Used context from 2 project
# conversations." under it, which opens the sources: each conversation's title (a link), what each
# item is and how sure, its excerpt and why it was chosen. The conversation's ⋯ menu has "Use
# project context" (on), which turns it off. The project's ⋯ menu opens Project context: the
# switch with its exact words and hint, the readiness line, and the knowledge with its actions;
# Exclude is shown with Restore. At phone size (390x844) the line, the sources and the sheet fit.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_reply_line_the_sources_and_the_project_sheet_in_chrome(journey, tmp_path):
    ui, root = journey, Path(journey["state"].tickets_root)
    pid = conv.create_project(root, "Exports")["id"]
    _session(root, "spec-br-src", "Add a CSV export endpoint to the service.",
             [("spec", "Noted.", None)])
    _session(root, "spec-br-meas", "Speed up the export parser.", [("spec", "Measured.", None)])
    one = _item("spec-br-src", "K1a2b3c", INTERFACE_TEXT, title="Add a CSV export endpoint")
    two = _item("spec-br-meas", "K77c1d0", "candidate measurement: export_parse_seconds 0.182",
                kind="measured_result", kind_label="measured result", status="haskap_measured",
                status_label="measured by Haskap", title="Speed up the export parser", via="tool")
    _session(root, "spec-br-here", "Write a client for the CSV export.",
             [("spec", "I will use the export interface you confirmed.", _ctx(pid, one, two))])
    for cid in ("spec-br-src", "spec-br-meas", "spec-br-here"):
        conv.set_project(root, cid, pid)
    _context_with(ui, pid, "CSV export endpoint")
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, ui, "/#session/spec-br-here")
        label = page.js("return (await until(() => document.querySelector('[data-part=context-used]'), 30000)).innerText")
        assert label == "Used context from 2 project conversations."
        _shot(page, "desktop-1-reply-line")
        page.click("[data-part=context-used]")
        got = page.js("""const b = await until(() => document.querySelector('[data-part=context-sources]'), 10000);
          return {title: b.closest('[role=dialog]').querySelector('h3').innerText,
            sources: [...b.querySelectorAll('[data-part=context-source]')].map(s => ({
              link: s.querySelector('a') ? s.querySelector('a').getAttribute('href') : '',
              text: s.innerText}))}""")
        assert got["title"] == "Context used for this reply"
        assert [s["link"] for s in got["sources"]] == ["#session/spec-br-src", "#session/spec-br-meas"]
        assert "requirement, confirmed by you" in got["sources"][0]["text"]
        assert INTERFACE_TEXT in got["sources"][0]["text"]
        assert "Why: Shares the words export, csv." in got["sources"][0]["text"]
        assert "measured result, measured by Haskap" in got["sources"][1]["text"]
        assert "Found by a project search" in got["sources"][1]["text"]
        _shot(page, "desktop-2-sources")
        _close(page)

        page.click("#conv-details")
        item = page.js("""const b = await until(() => document.getElementById('menu-use-context'), 10000);
          return {role: b.getAttribute('role'), checked: b.getAttribute('aria-checked'), text: b.innerText}""")
        assert item == {"role": "menuitemcheckbox", "checked": "true", "text": "Use project context"}, item
        _shot(page, "desktop-3-conversation-menu")
        page.click("#menu-use-context")
        page.js("await until(() => document.querySelector('[data-part=project-toast]'), 10000); return 1")
        assert conv.get(root, "spec-br-here")["use_context"] is False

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
        _shot(page, "desktop-4-project-context")
        page.click("[data-part=knowledge-item] [data-part=knowledge-exclude]")
        page.js("await until(() => document.querySelector('[data-part=knowledge-restore]'), 10000); return 1")
        assert "Excluded by you" in page.js("return document.querySelector('[data-part=project-context]').innerText")
        page.click("#share-context")
        page.js(f"await until(async () => (await api('/api/project/{pid}/context')).share_context === false, 10000); return 1")
        _shot(page, "desktop-5-sharing-off")
        _close(page)
        assert not page.errors, page.errors

        page.size(*phone_layout.PHONE)
        phone_layout.settle(page)
        page.js("location.hash = '#session/spec-br-here'; await until(() => document.querySelector('[data-part=context-used]'), 30000); return 1")
        phone_layout.assert_fits(page, "reply with its context line")
        _shot(page, "phone-1-reply-line")
        page.click("[data-part=context-used]")
        page.js("await until(() => document.querySelector('[data-part=context-sources]'), 10000); return 1")
        phone_layout.assert_fits(page, "the sources")
        _shot(page, "phone-2-sources")
        _close(page)
        page.click("#menu")
        page.js("await until(() => document.body.classList.contains('nav-open'), 10000); return 1")
        _open_project_context(page, "Exports")
        phone_layout.assert_fits(page, "project context")
        _shot(page, "phone-3-project-context")
        assert not page.errors, page.errors
    finally:
        page.close()


# ------------------------------------------------------------------ the window stopping

# Returns: the Task Planner turn processes running with this UI's mark (tests/support/ui_leaks).
def _turn_children() -> list[int]:
    import os

    from tests.support import ui_leaks

    mark = os.environ.get(ui_leaks.MARK, "")
    return [p for p in ui_leaks.marked(mark) if b"spec-turn" in ui_leaks._read(f"/proc/{p}/cmdline")]


# Opens a conversation about "Add a word counter." on a chosen repository and returns its id,
# with the turn's thread started.
def _open(ui: dict, tmp_path, rid: str) -> str:
    from tests.ui.test_projects import _checkout

    ui["state"].target_override = _checkout(tmp_path / "w" / rid, "https://github.com/octo/w.git")
    status, out = api(ui, "POST", "/api/session", {"objective": "Add a word counter.",
                                                   "request_id": rid})
    assert status == 202, out
    return out["session_id"]


# The window stops (its server shut down) while a turn is still placing its conversation in its
# project (before its child starts): the turn starts no child, ends at once with the reason, and nothing it would
# have started is running.
def test_a_window_stopping_during_placement_starts_no_turn_child(journey, tmp_path, monkeypatch):
    import threading

    from harness.context import project_context

    ui, state = journey, journey["state"]
    placing, go = threading.Event(), threading.Event()
    real = project_context.place_for_turn

    # Placement held until the test lets it go.
    def held(st, session):
        placing.set()
        go.wait(30)
        return real(st, session)

    monkeypatch.setattr(project_context, "place_for_turn", held)
    journey["spec_hold"].write_text("hold")
    try:
        sid = _open(ui, tmp_path, "req-stop-placing")
        assert placing.wait(30), "the turn never placed its conversation"
        thread = state._turns[sid]
        journey["httpd"].shutdown()
        go.set()
        thread.join(15)
        assert not thread.is_alive(), "the turn started a child after the window stopped"
        assert state._turn_procs == {} and _turn_children() == []
        turn = spec_session.load(Path(state.tickets_root), sid).operation or {}
        assert turn.get("state") == "failed" and "stopping" in json.dumps(turn), turn
    finally:
        go.set()
        journey["spec_hold"].unlink(missing_ok=True)


# The window stops (its server shut down) while a turn's child runs (held): the child and every
# process it started end with the window. Letting go of control (stop_control alone, as a window
# does for another to take its runs over) ends no turn.
def test_a_window_stopping_ends_its_running_turn_child(journey, tmp_path):
    ui, state = journey, journey["state"]
    journey["spec_hold"].write_text("hold")
    try:
        sid = _open(ui, tmp_path, "req-stop-running")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not state._turn_procs.get(sid):
            time.sleep(0.05)
        proc = state._turn_procs.get(sid)
        assert proc is not None and proc.poll() is None, "the turn's child did not start"
        state.stop_control()
        time.sleep(0.5)
        assert proc.poll() is None, "letting go of control ended the turn"
        journey["httpd"].shutdown()
        assert proc.poll() is not None, "the turn's child outlived the window"
        deadline = time.monotonic() + 10
        while _turn_children() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _turn_children() == []
    finally:
        journey["spec_hold"].unlink(missing_ok=True)
