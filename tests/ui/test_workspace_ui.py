# tests/ui/test_workspace_ui.py
# Purpose: Checks Haskap's workspace and same-named uploads in a real Chrome, at 1280 and 390,
#   light and dark (page/workspace_panel.js, page/results.js, index.html addFiles, page/
#   storage_settings.js): Haskap copies a zip from the Library into its workspace and extracts
#   it, the chat shows each step in the turn's Timeline (page/new_planner.js; its own quiet lines
#   are for a turn with none), the Workspace button opens a panel whose Files tab lists the files
#   (name, kind, size, age) where one opens in its viewer and one is deleted (said in the chat as a
#   quiet line); an upload whose name is in the Library asks Keep both, Replace or Cancel, with "Do
#   this for all N" for several; the same bytes are said to be in the Library already and reused;
#   with asking turned off in Settings, the new name is said in the corner notification and
#   nothing goes into the chat.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's (tests/support/planner_standin.py); nothing reaches a
# provider. HASKAP_TEST_SHOTS names a directory for screenshots (its "workspace" folder).

from __future__ import annotations

import io
import json
import zipfile

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import planner_standin, signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("workspace")
SIZES = ((1280, 860), (390, 844))


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _media(page, scheme: str) -> None:
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme",
                                                       "value": scheme}])


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("budget/totals.csv", "month,total\nJan,120\nFeb,140\n")
        z.writestr("budget/notes.md", "# Budget notes\n\nSpend less on coffee.\n")
        z.writestr("budget/readme.txt", "The 2026 budget.\n")
    return buf.getvalue()


# The stand-in installation with Haskap's model chosen and a Library holding budget.zip (a run's
# output). Returns: the world with "standin" and "zip_id".
@pytest.fixture
def ww(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.record import artifacts
    from harness.runtime import agent_profiles as ap
    from harness.ui import library_view, server
    from tests.support import team_world as tw

    monkeypatch.setattr(server.UIState, "github_status", lambda self: {
        "connected": True, "login": "octo", "source": "token", "can_disconnect": True})
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: True)
    tw.routes(monkeypatch, connected=("claude-code",))
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}, [])
    standin = planner_standin.install(monkeypatch)
    state = world["state"]
    run_dir = state.runs_root / "run-budget"
    (run_dir / "rec").mkdir(parents=True, exist_ok=True)
    (run_dir / "rec" / "budget.zip").write_bytes(_zip())
    artifacts.record(run_dir, name="budget.zip", kind="files", step="build", store="rec/budget.zip")
    ids = {i["name"]: i["id"] for i in library_view.answer(state)["items"]}
    return {**world, "standin": standin, "zip_id": ids["budget.zip"]}


NOTES = "return [...document.querySelectorAll('[data-part=ws-note]')].map(n => n.innerText)"
STEPS = ("const tl = document.querySelector('[data-part=np-timeline]'); tl.querySelector('[data-part=np-tl-head]').click();"
         " const r = await until(() => tl.isConnected ? tl.querySelector('[data-part=np-rail]') : document.querySelector('[data-part=np-timeline] [data-part=np-rail]'), 5000);"
         " return [...r.children].map(s => s.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim())")
PANEL = """const s = document.querySelector('[data-part=ws-side]');
  return s ? {facts: s.querySelector('[data-part=ws-facts]').innerText,
              files: [...s.querySelectorAll('[data-part=ws-file]')].map(r => r.dataset.path),
              metas: [...s.querySelectorAll('.ws-meta')].map(m => m.innerText),
              box: s.getBoundingClientRect().toJSON(), iw: innerWidth,
              sw: document.documentElement.scrollWidth} : null"""


# Haskap copies budget.zip from the Library and extracts it; the turn's Timeline says each step; the
# Workspace panel's Files tab lists the files, opens one in its viewer and deletes one, at desktop
# and phone width, light and dark.
def test_haskap_extracts_a_zip_and_the_workspace_panel_lists_opens_and_deletes(ww, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        signin.open_signed_in(page, ww, "/")
        page.js("await until(() => document.getElementById('attach'), 30000); return 1")
        ww["standin"].queue.append([
            ("call", "workspace_copy_in", {"item": ww["zip_id"], "about": "the 2026 budget"}),
            ("call", "workspace_extract", {"path": "budget.zip"}),
            ("call", "workspace_write", {"path": "notes/totals.md", "text": "Jan 120, Feb 140",
                                         "about": "totals by month"}),
            ("text", "I extracted it and kept the totals in notes/totals.md.")])
        cid = page.js(f"""const r = await post('/api/agents/planner', {{request: 'Look inside my budget.zip',
              connection: '{planner_standin.CONNECTION}', request_id: 'rq-' + Date.now()}});
            if (!r.id) throw new Error(JSON.stringify(r));
            await until(async () => {{ const v = await api('/api/agents/c/' + r.id); return !v.speaking && (v.messages || []).length > 3; }}, 60000);
            return r.id""", timeout=90)
        page.js(f"location.hash = '#planner/{cid}';"
                " await until(() => document.querySelector('[data-part=np-timeline][data-state=done]'), 30000); return 1")
        head = page.js("return document.querySelector('[data-part=np-tl-head]').innerText.replace(/\\s+/g, ' ').trim()")
        assert head.startswith("Worked for ") and head.endswith(
            "· Copied in 1 file, extracted 1 archive, wrote 1 file"), head
        steps = page.js(STEPS)
        assert steps[0].startswith("Copied budget.zip from your Library into the workspace · "), steps
        assert steps[1].startswith("Extracted budget.zip 3 files · "), steps
        assert steps[2].startswith("Wrote notes/totals.md new · "), steps
        # The quiet lines are the Timeline's now: not said twice.
        assert page.js(NOTES) == []
        # Quiet lines, not the notice pills of who joined.
        assert page.js("return document.querySelectorAll('[data-part=np-notice]').length") == 0
        button = page.js("return document.querySelector('#hdrright [data-part=ws-open]').innerText.replace(/\\s+/g, ' ').trim()")
        assert button == "Workspace 5 files", button
        _shot(page, "notes-1280-light.png")
        page.js("document.querySelector('[data-part=ws-open]').click();"
                " (await until(() => document.querySelector('[data-part=ws-tab][data-tab=files]'), 10000)).click();"
                " await until(() => document.querySelectorAll('[data-part=ws-file]').length === 5, 20000); return 1")
        p = page.js(PANEL)
        assert p["facts"].startswith("5 files · "), p
        assert set(p["files"]) == {"budget.zip", "budget/totals.csv", "budget/notes.md",
                                   "budget/readme.txt", "notes/totals.md"}, p["files"]
        assert any(m.startswith("Data · ") and "ago" in m or "just now" in m for m in p["metas"]), p
        # Open: the CSV as a table, in the page's own viewer.
        table = page.js("""const row = [...document.querySelectorAll('[data-part=ws-file]')].find(r => r.dataset.path.endsWith('totals.csv'));
            row.querySelector('[data-part=ws-file-open]').click();
            const t = await until(() => row.querySelector('[data-part=ws-viewer] table'), 15000);
            return [...t.querySelectorAll('tr')].map(tr => tr.innerText.replace(/\\s+/g, ' ').trim())""")
        assert table == ["month total", "Jan 120", "Feb 140"], table
        md = page.js("""const row = [...document.querySelectorAll('[data-part=ws-file]')].find(r => r.dataset.path.endsWith('notes.md') && r.dataset.path.startsWith('budget'));
            row.querySelector('[data-part=ws-file-open]').click();
            const v = await until(() => row.querySelector('[data-part=ws-viewer] h3'), 15000);
            return v.innerText""")
        assert md == "Budget notes", md
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                got = page.js(PANEL)
                assert got["box"]["left"] >= 0 and got["box"]["right"] <= got["iw"] + 1, (w, got)
                assert got["sw"] <= got["iw"] + 1, (w, got)
                _shot(page, f"panel-{w}-{scheme}.png")
        _media(page, "light")
        page.size(1280, 860)
        # Delete: asked first, then gone from the list, and said in the chat.
        left = page.js("""window.confirm = () => true;
            const row = [...document.querySelectorAll('[data-part=ws-file]')].find(r => r.dataset.path === 'budget/readme.txt');
            row.querySelector('[data-part=ws-file-delete]').click();
            await until(() => document.querySelectorAll('[data-part=ws-file]').length === 4, 15000);
            await until(() => [...document.querySelectorAll('[data-part=ws-note]')].some(n => /You deleted/.test(n.innerText)), 15000);
            return [...document.querySelectorAll('[data-part=ws-file]')].map(r => r.dataset.path)""")
        assert "budget/readme.txt" not in left and len(left) == 4, left
        assert page.js(NOTES)[-1] == "You deleted budget/readme.txt from Haskap's workspace"
        _shot(page, "after-delete-1280-light.png")
        # The panel closes with Close, and the chat is whole again.
        page.js("document.querySelector('[data-part=ws-close]').click(); return 1")
        assert page.js("return !document.querySelector('[data-part=ws-side]') && !document.querySelector('.main').classList.contains('cr-open')")
        for scheme in ("light", "dark"):
            _media(page, scheme)
            page.size(390, 844)
            _shot(page, f"notes-390-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()


ADD = """const files = %s.map(([name, text]) => new File([text], name, {type: 'text/plain'}));
  addFiles(files); return 1"""
DIALOG = """const d = await until(() => document.querySelector('[data-part=same-name-dialog]'), 15000);
  return {title: d.querySelector('h3').innerText, body: d.querySelector('[data-part=dialog-body]').innerText,
          all: !!d.querySelector('[data-part=same-name-all]'),
          buttons: [...d.querySelectorAll('[data-part=dialog-actions] button')].map(b => b.innerText),
          box: d.querySelector('.sheet').getBoundingClientRect().toJSON(), iw: innerWidth}"""
CHOOSE = """const d = document.querySelector('[data-part=same-name-dialog]');
  %s d.querySelector('[data-choice=%s]').click();
  await new Promise(r => setTimeout(r, 300)); return 1"""
FILES = """await new Promise(r => setTimeout(r, 400));
  return [...document.querySelectorAll('#files [data-part=attachment] .fname, #files [data-part=library-chip] .fname')].map(x => x.textContent)"""


# Uploads of a name already in the Library: Keep both numbers it, Replace takes its name, Cancel
# keeps nothing, "Do this for all 2" answers two at once; the same bytes are said to be there
# already and reused. At both widths, light and dark.
def test_a_same_named_upload_asks_keep_both_replace_or_cancel_and_reuses_the_same_file(ww, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        signin.open_signed_in(page, ww, "/")
        page.js("await until(() => document.getElementById('attach') && typeof addFiles === 'function', 30000); return 1")
        page.js(ADD % json.dumps([["budget.md", "version one"], ["plan.md", "plan one"]]))
        assert page.js("await until(() => document.querySelectorAll('#files [data-part=attachment]').length === 2, 15000);" + FILES) \
            == ["budget.md", "plan.md"]
        # Keep both.
        page.js(ADD % json.dumps([["budget.md", "version two"]]))
        d = page.js(DIALOG)
        assert d["title"] == "“budget.md” is already in your Library." and not d["all"], d
        assert d["buttons"] == ["Cancel", "Replace", "Keep both"], d
        assert "budget (1).md" in d["body"] and "keeps its own copy" in d["body"], d
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                got = page.js(DIALOG)
                assert got["box"]["left"] >= 0 and got["box"]["right"] <= got["iw"] + 1, (w, got)
                _shot(page, f"same-name-dialog-{w}-{scheme}.png")
        _media(page, "light")
        page.size(1280, 860)
        page.js(CHOOSE % ("", "keep_both"))
        assert page.js("await until(() => document.querySelectorAll('#files [data-part=attachment]').length === 3, 15000);" + FILES)[-1] \
            == "budget (1).md"
        # Cancel keeps nothing.
        page.js(ADD % json.dumps([["budget.md", "version three"]]))
        page.js(DIALOG)
        page.js(CHOOSE % ("", "cancel"))
        assert page.js("return document.getElementById('box-note').innerText") == "Not uploaded: budget.md."
        assert len(page.js(FILES)) == 3
        # Replace takes the name.
        page.js(ADD % json.dumps([["plan.md", "plan two"]]))
        page.js(DIALOG)
        page.js(CHOOSE % ("", "replace"))
        assert page.js("await until(() => document.querySelectorAll('#files [data-part=attachment]').length === 4, 15000);" + FILES)[-1] \
            == "plan.md"
        names = page.js("return (await api('/api/library/items?sort=recent')).items.map(i => i.name).sort()")
        assert names.count("plan.md") == 1 and "budget (1).md" in names, names
        # Two at once: "Do this for all 2", answered once.
        page.js(ADD % json.dumps([["budget.md", "four"], ["plan.md", "plan four"]]))
        d = page.js(DIALOG)
        assert d["all"] and "Do this for all 2" in d["body"], d
        _shot(page, "same-name-for-all-1280-light.png")
        page.js(CHOOSE % ("d.querySelector('[data-part=same-name-all]').click();", "keep_both"))
        got = page.js("await until(() => document.querySelectorAll('#files [data-part=attachment]').length === 6, 15000);"
                      " return [document.querySelectorAll('[data-part=same-name-dialog]').length, " + FILES.split("return ")[1].rstrip() + "]")
        assert got[0] == 0 and got[1][-2:] == ["budget (2).md", "plan (1).md"], got
        # The same bytes again: said, and the one already there is used; no question, no copy.
        before = page.js("return (await api('/api/library/items?sort=recent')).items.length")
        page.js(ADD % json.dumps([["another name.md", "version one"]]))
        said = page.js("await until(() => /Library/.test(document.getElementById('box-note').innerText), 15000);"
                       " return [document.getElementById('box-note').innerText, !!document.querySelector('[data-part=same-name-dialog]')]")
        assert said == ["That file is already in your Library.", False], said
        assert page.js("return (await api('/api/library/items?sort=recent')).items.length") == before
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                assert page.js("return document.documentElement.scrollWidth <= innerWidth + 1")
                _shot(page, f"same-file-{w}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()


# With "Ask when a file with the same name is uploaded" off (Settings, Storage), the upload keeps
# both under the next number and a Saved line (never a card) says the new name; the chat says nothing.
def test_with_asking_off_a_saved_line_says_the_new_name_and_the_chat_nothing(ww, tmp_path):
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        signin.open_signed_in(page, ww, "/")
        page.js("location.hash = '#settings/system';"
                " await until(() => document.getElementById('same-name-switch'), 30000); return 1")
        sw = page.js("const b = document.getElementById('same-name-switch');"
                     " const before = b.getAttribute('aria-checked'); b.click();"
                     " await until(() => b.getAttribute('aria-checked') === 'false' && !b.disabled, 10000);"
                     " return [before, (await api('/api/uploads/settings')).ask_same_name,"
                     " document.getElementById('storage-workspaces').innerText]")
        assert sw[0] == "true" and sw[1] is False and sw[2].startswith("Haskap’s workspaces "), sw
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                page.js("document.querySelector('[data-part=same-name-row]').scrollIntoView({block: 'center'}); return 1")
                _shot(page, f"setting-{w}-{scheme}.png")
        _media(page, "light")
        page.size(1280, 860)
        page.js("location.hash = '#'; await until(() => document.getElementById('attach') && typeof addFiles === 'function', 30000); return 1")
        page.js(ADD % json.dumps([["budget.md", "one"]]))
        page.js("await until(() => document.querySelectorAll('#files [data-part=attachment]').length === 1, 15000); return 1")
        page.js(ADD % json.dumps([["budget.md", "two"]]))
        toast = page.js("const t = await until(() => document.querySelector('[data-part=renamed-toast]'), 15000);"
                        " return [t.innerText.replace(/\\s+/g, ' ').trim(), !!document.querySelector('[data-part=same-name-dialog]'),"
                        " t.closest('#toasts') !== null]")
        assert toast[0].startswith("budget.md was renamed to budget (1).md because that name "
                                   "was already in your Library."), toast
        assert toast[1] is False and toast[2] is False, toast
        # Nothing of it in the chat (no message, no notice).
        assert page.js("return [...document.querySelectorAll('.np-msg, [data-part=np-notice], .msg')]"
                       ".filter(m => /renamed/.test(m.innerText)).length") == 0
        assert page.js(FILES) == ["budget.md", "budget (1).md"]
        for scheme in ("light", "dark"):
            _media(page, scheme)
            for w, h in SIZES:
                page.size(w, h)
                page.js("document.querySelector('[data-part=renamed-toast]') || addFiles([new File(['x' + Math.random()], 'budget.md')]);"
                        " await until(() => document.querySelector('[data-part=renamed-toast]'), 15000); return 1")
                box = page.js("const t = document.querySelector('[data-part=renamed-toast]').getBoundingClientRect();"
                              " return [t.left, t.right, innerWidth]")
                assert box[0] >= 0 and box[1] <= box[2] + 1, (w, box)
                _shot(page, f"renamed-toast-{w}-{scheme}.png")
        assert page.errors == [], page.errors
    finally:
        page.quit()
