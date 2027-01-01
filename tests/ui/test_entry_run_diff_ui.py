# tests/ui/test_entry_run_diff_ui.py
# Purpose: Checks in a real Chrome that a run's code change opens from its Deliverables tab as
#   its diff (page/entry_run.js over GET /api/entry-runs/<id>/change, harness.host.deliverables.
#   change_of): Open on the code change, a centred pop-up sized to its content and never the whole
#   window, one section per file with what happened to it and its line counts, added and removed
#   lines marked in the theme's own colours (light and dark) with their line numbers, a long file
#   folded with Show more, more than a few files listed first and opened by Expand all, the scroll inside the pop-up, nothing scrolling sideways on a phone;
#   Escape and a click outside close it. The diff is the run's recorded patch, not the project.
# Used by: pytest (scripts/run_tests.py collects it). The host is not run: a host-written run
#   folder stands in for it (as tests/ui/test_entry_run_ui.py does).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CAN, CHROME, WHY

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

from tests.support.shots import shots_folder

SHOTS = shots_folder("run-page-diff")
RID = "host-20261118-100000-cccccc"
LONG = 420


# Returns: The recorded patch of the run's change: app.py changed, a long new file, a file
#   deleted and a binary one added.
def _patch() -> str:
    return ("diff --git a/app.py b/app.py\nindex 1111111..2222222 100644\n--- a/app.py\n+++ b/app.py\n"
            "@@ -1,4 +1,5 @@\n def greet():\n-    return 'hello'\n+    return 'hello, world'\n"
            "+\n \n def main():\n     print(greet())\n"
            f"diff --git a/docs/long.md b/docs/long.md\nnew file mode 100644\n--- /dev/null\n"
            f"+++ b/docs/long.md\n@@ -0,0 +1,{LONG} @@\n"
            + "".join(f"+Line {i + 1} of the long notes the change adds.\n" for i in range(LONG))
            + "diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n--- a/old.txt\n"
            "+++ /dev/null\n@@ -1 +0,0 @@\n-gone\n"
            "diff --git a/logo.png b/logo.png\nnew file mode 100644\n"
            "Binary files /dev/null and b/logo.png differ\n")


# Writes the folder the host leaves for a run of Superpowers that changed the project and waits
# for the person: its workflow, its step's end, Haskap's check and the candidate's patch.
def _code_run(root: Path) -> Path:
    from harness.entries import registry

    d = root / RID
    (d / "host" / "candidates" / "abc123def456").mkdir(parents=True)
    m = registry.get("superpowers").manifest
    wf = host_runs.workflow_of(m, m.entry_points[0], "Fix the greeting", shared=True, model="")
    (d / "host" / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    (d / "host" / "run.json").write_text(json.dumps({"run_id": RID, "model": "a/b", "max_usd": 2,
                                                     "started": "2026-11-18T10:00:00+00:00"}), encoding="utf-8")
    (d / "host" / "status.json").write_text(json.dumps({
        "status": "waiting", "reason": "person", "node": "approve", "question": "Keep it?",
        "approval_mode": {"mode": "ask", "mode_name": "Ask", "why": "You decide."}}), encoding="utf-8")
    folder = d / "host" / "candidates" / "abc123def456"
    (folder / "change.patch").write_text(_patch(), encoding="utf-8")
    (folder / "left_out.json").write_text(json.dumps({
        "left": [["hidden.py", "not_taken"], ["dist/", "ignored"], ["a.py. Nothing else” was changed", "ignored"], ["app.py", "otherwise"]], "copied": True}), encoding="utf-8")
    (d / "host" / "candidate.json").write_text(json.dumps({"id": "abc123def456",
                                                           "folder": str(folder)}), encoding="utf-8")
    (d / "host" / "changes.json").write_text(json.dumps({"added": ["docs/long.md"],
                                                         "changed": ["app.py"], "removed": [],
                                                         "count": 2}), encoding="utf-8")
    rows = [{"ts": "2026-11-18T10:00:00Z", "event": "host_started", "resumed": False},
            {"ts": "2026-11-18T10:00:01Z", "event": "adapter_started", "entry_id": "superpowers",
             "model": "a/b", "connection": "api_key", "state": "run",
             "entry_point": "plan-and-build"},
            {"ts": "2026-11-18T10:00:02Z", "event": "adapter_finished", "entry_id": "superpowers",
             "state": "run", "entry_point": "plan-and-build", "status": "completed",
             "detail": "done", "outputs": [], "problems": []},
            {"ts": "2026-11-18T10:00:03Z", "event": "host_step", "node": "check",
             "node_type": "check", "outcome": "passed", "detail": "checked the change"},
            {"ts": "2026-11-18T10:00:03Z", "event": "host_paused", "node": "approve",
             "reason": "person", "question": "Keep it?"}]
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


# Returns: What the open diff pop-up shows and how it is laid out.
POP = """const w = document.querySelector('[data-part=entry-run-deliverable-popup]');
  const sh = w.querySelector('.sheet'), r = sh.getBoundingClientRect(), body = w.querySelector('.sheet > .body');
  const files = [...w.querySelectorAll('[data-part=entry-run-diff-file]')];
  const row = k => w.querySelector('[data-part=entry-run-diff-lines] [data-kind=' + k + ']');
  const bg = x => x ? getComputedStyle(x).backgroundColor : '';
  return {head: [...w.querySelector('.er-pop-head').children].map(x => x.innerText),
    summary: w.querySelector('[data-part=entry-run-diff-summary]').innerText,
    files: files.map(f => f.querySelector('.er-diff-fhead').innerText.replace(/\\s+/g, ' ')),
    paths: files.map(f => f.dataset.path),
    firstLines: [...files[0].querySelectorAll('[data-part=entry-run-diff-lines] > div')].map(x => [...x.children].map(c => c.textContent)),
    longRows: files[1].querySelectorAll('[data-part=entry-run-diff-lines] > div').length,
    more: (files[1].querySelector('.er-diff-more') || {}).innerText || '',
    binary: files[3].innerText, body: body.innerText,
    add: bg(row('add')), del: bg(row('del')), ctx: bg(row('ctx')),
    addSign: getComputedStyle(row('add').querySelector('.s')).color,
    centred: Math.abs((r.left + r.right) / 2 - innerWidth / 2) < 4 && Math.abs((r.top + r.bottom) / 2 - innerHeight / 2) < 4,
    whole: r.width >= innerWidth - 1 || r.height >= innerHeight - 1,
    width: r.width, height: r.height,
    scrolls: body.scrollHeight > body.clientHeight && getComputedStyle(body).overflowY === 'auto',
    pageWide: document.documentElement.scrollWidth > innerWidth}"""


def test_a_code_change_opens_as_its_diff(journey, tmp_path):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    _code_run(state.host_runs_root)
    page = Page(tmp_path / "chrome")
    try:
        _signed_in(page, journey)
        page.js("location.hash = '#entryrun/" + RID + "';"
                " await until(() => document.querySelector('[data-part=ws-open][data-state]'), 20000);"
                " document.querySelector('[data-part=ws-open]').click();"
                " document.getElementById('ws-tab-deliverables').click();"
                " await until(() => document.querySelector('[data-part=run-file-open]'), 20000);"
                " return 1", timeout=60)
        view = page.js("return document.querySelector('[data-part=run-file]').innerText")
        assert "Code change" in view and "Read the change" in view, view
        shots = []
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            for width, height in ((1280, 900), (390, 844)):
                page.size(width, height)
                page.js("document.querySelector('[data-part=run-file-open]').click();"
                        " await until(() => document.querySelectorAll('[data-part=entry-run-diff-file]').length === 4, 20000);"
                        " return 1")
                # More than a few files start as their list; Expand all shows every file's lines.
                assert page.js("return document.querySelectorAll('[data-part=entry-run-diff-lines]').length") == 0
                page.js("document.querySelector('[data-part=entry-run-diff-summary] [data-part=fold-all]').click();"
                        " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
                got = page.js(POP)
                assert got["head"] == ["Code change", "Close"], got["head"]
                assert "4 files" in got["summary"] and "+422" in got["summary"] and "−2" in got["summary"]
                assert "as Haskap checked it" in got["summary"], got["summary"]
                # (What changed in the copy and is not in it is named, not passed over.)
                assert "not part of this change: hidden.py" in got["body"] and \
                    ".gitignore says: dist/, “a.py. Nothing else\" was changed”" in got["body"]
                assert "not as the run’s copy has it now: app.py" in got["body"], got["body"]
                assert "no longer holds the commit this run began from" in got["body"], got["body"]
                assert got["paths"] == ["app.py", "docs/long.md", "old.txt", "logo.png"]
                assert got["files"][0] == "app.py Changed +2 −1" and "New file" in got["files"][1]
                assert "Deleted" in got["files"][2] and "binary" in got["binary"].lower()
                # Each line with its old and new numbers and its sign.
                assert got["firstLines"][1:4] == [["1", "1", "", "def greet():"],
                                                  ["2", "", "−", "    return 'hello'"],
                                                  ["", "2", "+", "    return 'hello, world'"]]
                # A long file: the first lines, then Show more for the rest.
                assert got["longRows"] == 300 and "121 more lines" in got["more"], got["more"]
                # Added and removed lines in colours of their own; context lines plain.
                assert got["add"] != got["del"] and got["ctx"] == "rgba(0, 0, 0, 0)", got
                assert got["add"] not in ("", "rgba(0, 0, 0, 0)") and got["del"] not in ("", "rgba(0, 0, 0, 0)")
                # Centred, sized to its content, never the whole window; it scrolls inside.
                assert got["centred"] and not got["whole"], got
                assert got["scrolls"] and not got["pageWide"], got
                shots.append((scheme, width, got["add"], got["addSign"]))
                if SHOTS.name:
                    page.shot(SHOTS / f"diff-{width}-{scheme}.png")
                if width == 390:
                    # Escape closes it.
                    page.js("document.querySelector('[data-part=entry-run-deliverable-popup] .sheet').dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
                            " await until(() => !document.querySelector('[data-part=entry-run-deliverable-popup]'), 5000); return 1")
                else:
                    # Show more shows the rest of the long file.
                    page.js("document.querySelector('[data-part=entry-run-diff-more]').click(); return 1")
                    assert page.js("return document.querySelectorAll('[data-part=entry-run-diff-file]')[1].querySelectorAll('[data-part=entry-run-diff-lines] > div').length") == LONG + 1
                    assert not page.js("return !!document.querySelector('[data-part=entry-run-diff-more]:not([hidden])')")
                    # A click outside closes it.
                    page.js("const w = document.querySelector('[data-part=entry-run-deliverable-popup]');"
                            " w.dispatchEvent(new MouseEvent('click', {bubbles: true}));"
                            " await until(() => !document.querySelector('[data-part=entry-run-deliverable-popup]'), 5000); return 1")
        # Nothing shown but something left out: neither place says that nothing changed.
        (state.host_runs_root / RID / "host" / "candidates" / "abc123def456" / "change.patch").write_text("", encoding="utf-8")
        page.size(1280, 900)
        page.js("location.reload(); return 1")
        bare = page.js("""await until(() => window.wsSetOpen && document.querySelector('[data-part=ws-open][data-state]'), 20000);
          document.querySelector('[data-part=ws-open]').click(); document.getElementById('ws-tab-changes').click();
          const sec = await until(() => { const n = document.querySelector('[data-part=run-changes]'); return n && n.innerText.includes('hidden.py') && n; }, 20000);
          return sec.innerText""", timeout=60)
        assert "not part of this change: hidden.py" in bare and "changed no code" not in bare and "No code changed" not in bare, bare
        # The theme's own colours: the added lines' colour differs between light and dark.
        assert shots[0][2] != shots[2][2] and shots[0][3] != shots[2][3], shots
        assert not page.errors, page.errors
    finally:
        page.close()
