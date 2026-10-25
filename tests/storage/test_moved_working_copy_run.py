# tests/storage/test_moved_working_copy_run.py
# Purpose: Checks end to end a paused run whose working copy moved or vanished: a resume
#   starts nothing until the copy is located or restored from its verified snapshot in the
#   run page, and the resumed run then continues with the exact work, asking no builder
#   again.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/storage/test_origin_moved_during_pause.py,
#   tests/execution/test_newer_base_requirements_run.py,
#   tests/execution/test_newer_base_ticket_link.py and
#   tests/spending/test_checkpoint_names.py import its ui fixture and helpers.
# A real sandboxed run on the scripted models (tests/support/workcopy_world.py) pauses at
#   its spending threshold with its builders' work done: a tracked file edited, a new file,
#   a tracked file deleted, and a backup the harness set aside; its working copy is in a
#   custom copy_root. Moved: a resume starts nothing (no model request, no command, the
#   approval unused), the run page offers Locate, a wrong folder is refused and nothing is
#   written, and the moved folder is located. Deleted: Restore puts the verified snapshot
#   into a new folder, leaving a folder already at its name as it was. Every model request
#   is logged by the stand-in. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harness.runtime import confine, workcopy_state
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support import workcopy_world as ww
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("moved-working-copy-run")


# Returns: every path under roots with its mode, modification time and content digest (or
#   link target), to show that nothing changed.
def snapshot(*roots: Path) -> dict[str, tuple]:
    out = {}
    for r in roots:
        for p in sorted(r.rglob("*")) if r.exists() else []:
            st = p.lstat()
            out[str(p)] = (st.st_mode, st.st_mtime_ns,
                           hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file()
                           and not p.is_symlink() else os.readlink(p) if p.is_symlink() else "")
    return out
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# Returns: the stdout of git -C cwd with args (not checked).
def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=False).stdout


# Returns: the work a run's copy holds: for each candidate branch, the content at the paths
#   the builders touched (None when absent), and the files set aside.
def state_of(copy: Path, run_dir: Path) -> dict:
    out = {}
    for c in workcopy_state.recorded(run_dir)["candidates"]:
        listed = set(git(copy, "ls-tree", "-r", "--name-only", c["branch"]).split())
        out[c["branch"]] = {p: (git(copy, "show", f"{c['branch']}:{p}") if p in listed else None)
                            for p in ww.EXPECTED}
    out["set_aside"] = sorted((str(p.relative_to(copy)), p.read_text())
                              for p in copy.glob(".haskap-worktrees/*.set-aside/**/*") if p.is_file())
    return out


# A copy location a person might have: deep, and over 200 characters with
# no space or hyphen in it, so nothing but the page's own wrapping can break it.
LONG = ("customcopylocation" + "0123456789" * 10, "nestedfolderwithaverylongname" + "abcdefghij" * 8)


# Points the world's configuration at a deep copy root with path segments of over 100
#   characters that have no space or hyphen.
# Returns: the world with that copy_root.
def with_long_copy_root(w: ww.World) -> ww.World:
    import dataclasses

    deep = w.tmp.joinpath(*LONG)
    cfg = w.cfg / "pipeline.yaml"
    cfg.write_text("".join(f'copy_root: "{deep}"\n' if line.startswith("copy_root:") else line
                           for line in cfg.read_text().splitlines(keepends=True)))
    return dataclasses.replace(w, copy_root=deep)


# Per test: the real UI server on the world's configuration, its children run as the world's
#   scripted CLI, and a signed-in session; yields a dict with the world, base URL, session
#   and state. Indirect parameter "long": the copies live under a long, deep folder.
@pytest.fixture
def ui(tmp_path, monkeypatch, request):
    from harness.config import load_config
    from harness.ui import server

    w = ww.make(tmp_path)
    if getattr(request, "param", None) == "long":
        w = with_long_copy_root(w)
    for k, v in w.env.items():
        if k.startswith(("XDG_", "HASKAP_")) or k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.setenv(k, v)
    monkeypatch.chdir(w.work)
    cfg = w.cfg / "pipeline.yaml"
    httpd = server.serve(config=load_config(cfg), config_path=cfg, tickets_root=w.tickets,
                         port=0, target_args=["--repo", str(w.clone)])
    state = httpd.RequestHandlerClass.state
    real = state.cli_argv
    state.cli_argv = lambda *a, **kw: [sys.executable, str(w.script), *real(*a, **kw)[3:]]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    sid = signin.owner_session(base)
    yield {"w": w, "base": base, "session": sid, "state": state}
    httpd.shutdown()
    httpd.server_close()


# Returns: the JSON answer of a signed-in POST of body to path.
def post(ui, path, body):
    import urllib.request

    req = urllib.request.Request(ui["base"] + path, data=json.dumps(body).encode(), method="POST",
                                 headers={**signin.headers(ui["session"]),
                                          "Content-Type": "application/json",
                                          "Origin": ui["base"]})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


# Returns: a headless Chrome page at size opened signed in at the run's page.
def run_page(ui, tmp_path, run_id, size="desktop", name="chrome"):
    from tests.support.browser import Page

    width, h = SIZES[size]
    page = Page(tmp_path / f"{name}-{size}", width=width, height=h)
    signin.open_signed_in(page, ui, f"/#run/{run_id}")
    return page


# The run page draws the working-copy panel from /live and, a moment later,
# its Files tab from a request of its own: for a deleted copy that is an
# error naming the missing folder. The layout is judged once that has
# arrived (the page settled), never in the moment between the two.
SETTLED = ("await until(() => document.getElementById('working-copy')"
           " && !/Loading the change/.test(document.getElementById('thread').innerText), 60000); return 1")
# Nothing wider than the screen: not the panel, not the page's own scroller
# (#chat: the document itself never scrolls), and every control of the panel
# inside the screen.
FITS = ("const w = document.getElementById('working-copy'), c = document.getElementById('chat');"
        " const inside = e => { const b = e.getBoundingClientRect(); return b.width > 0 && b.left >= -1 && b.right <= innerWidth + 1; };"
        " return document.documentElement.scrollWidth <= innerWidth + 1 && c.scrollWidth <= c.clientWidth + 1"
        " && (!w || (w.scrollWidth <= w.clientWidth + 1 && inside(w)"
        "   && [...w.querySelectorAll('button, input')].every(inside)))")
# On failure, what pushes the page wider than the screen: the deepest
# elements past the screen's edge that cannot be any narrower (their
# narrowest possible width, a long unbreakable run of text say, is their
# width), anywhere on the page.
WHY_WIDE = ("const mc = e => { const was = e.style.width; e.style.width = 'min-content';"
            " const v = e.getBoundingClientRect().width; e.style.width = was; return v; };"
            " const all = [...document.querySelectorAll('#thread *')].filter(e => e.getClientRects().length);"
            " const tight = all.filter(e => { const b = e.getBoundingClientRect();"
            "   return b.right > innerWidth + 1 && b.width > 0 && mc(e) >= b.width - 1; });"
            " const leaf = tight.filter(e => !tight.some(x => x !== e && e.contains(x)));"
            " const c = document.getElementById('chat'), w = document.getElementById('working-copy');"
            " return {screen: innerWidth, scroller: [c.clientWidth, c.scrollWidth],"
            " panel: w ? [w.clientWidth, w.scrollWidth, Math.round(w.getBoundingClientRect().right)] : null,"
            " widest: leaf.slice(0, 6).map(e => e.tagName + '.' + e.className + (e.id ? '#' + e.id : '')"
            " + ' ' + Math.round(e.getBoundingClientRect().width) + 'px wide at the narrowest: ' + e.innerText.slice(0, 120))}")


# Waits for the page to settle, then checks that nothing is wider than the screen.
# Returns: (fits, None or a description of what is too wide).
def fits(page) -> tuple[bool, dict | None]:
    page.js(SETTLED)
    ok = page.js(FITS)
    return ok, (None if ok else page.js(WHY_WIDE))


# Scrolls target into view and saves a screenshot when a shots folder is set.
def shot(page, name, target="#working-copy"):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.querySelector('{target}')?.scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 500)); return 1")
    page.shot(SHOTS / name)


# Resumes the run through the CLI and asserts that it finishes awaiting approval without
#   asking a builder or running a command again, replays work, works in copy_expected, which
#   still holds the paused state, and that each candidate is the paused work exactly.
# Returns: the resume's completed process.
def resumed_cleanly(w, run_id, new_id, approval, paused_state, *, copy_expected: Path):
    r = ww.resume(w, run_id, new_id, approval)
    out = r.stdout + r.stderr
    run_dir = w.runs / new_id
    log = ww.audit(run_dir)
    final = [e for e in log if e["event"] == "ticket_outcome"][-1]
    assert final["status"] == "awaiting_approval", (final, out[-3000:])
    # No builder asked again, none of its commands run again.
    assert ww.builder_requests(r.stderr) == [], "a builder was asked again"
    assert ww.commands(run_dir) == [], "a builder's command ran again"
    assert any(s.get("outcome") == "replayed" for s in
               (json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()))
    # It worked in the copy that holds the work, and that copy still holds it.
    [wc] = [e for e in log if e["event"] == "working_copy"]
    assert Path(wc["path"]) == copy_expected.resolve(), wc
    now = state_of(copy_expected, w.runs / run_id)
    assert now == paused_state, "the resumed run's copy does not hold the paused work"
    # Each new candidate is the paused work exactly (adopted, not rebuilt).
    for c in workcopy_state.recorded(run_dir)["candidates"]:
        listed = set(git(copy_expected, "ls-tree", "-r", "--name-only", c["branch"]).split())
        for p, text in ww.EXPECTED.items():
            got = git(copy_expected, "show", f"{c['branch']}:{p}") if p in listed else None
            assert got == text, (c["branch"], p, got)
    return r


# Checks that after the copy is moved a CLI or page resume is refused without requests and
#   the approval stays unused, the page offers Locate and Restore and fits phone and
#   desktop, a wrong folder typed by keyboard is refused and left untouched, the moved
#   folder is located, and the resumed run continues there.
def test_a_moved_working_copy_is_located_in_the_page_and_the_run_continues(ui, tmp_path):
    w = ui["w"]
    run_id, copy, _err = ww.pause(w)
    paused = w.runs / run_id
    before = state_of(copy, paused)
    for branch, files in before.items():
        if branch != "set_aside":
            assert files == ww.EXPECTED, (branch, files)
    n = len(workcopy_state.recorded(paused)["candidates"])
    assert n and [t for _p, t in before["set_aside"]] == [ww.ORIG] * n, before["set_aside"]

    moved = tmp_path / "moved by a person" / "widgets copy"
    moved.parent.mkdir()
    copy.rename(moved)

    # A resume starts nothing: no request, no new run, the approval unused.
    approval = ww.approve(w, run_id)
    r = ww.resume(w, run_id, "run-refused", approval)
    assert r.returncode != 0 and "working copy" in r.stderr, r.stderr[-2000:]
    assert ww.requests(r.stderr) == [] and not (w.runs / "run-refused").exists()
    from harness.record import checkpoints

    assert [x["state"] for x in checkpoints.records(paused)] == ["approved"]
    # The page's resume is refused the same way.
    refused = post(ui, f"/api/run/{run_id}/resume", {"request_id": "r-1"})
    assert refused["started"] is False and refused["kind"] == "working_copy", refused

    other = tmp_path / "another clone"
    subprocess.run(["git", "clone", "-q", str(w.clone), str(other)], check=True)
    outside = snapshot(other, w.clone)
    # The phone first: on the desktop the folder is then located.
    for size in ("phone", "desktop"):
        page = run_page(ui, tmp_path, run_id, size)
        try:
            page.js("await until(() => document.getElementById('working-copy'), 30000); return 1")
            text = page.js("return document.getElementById('working-copy').innerText")
            shot(page, f"locate-panel-{size}.png")
            if size == "desktop":
                # A wrong folder, by keyboard: typed, then Enter.
                page.click("#wc-path")
                page.type(str(other))
                page.press("Enter")
                page.js("await until(() => document.querySelector('#working-copy [data-part=error-box]'), 60000); return 1")
                wrong = page.js("return document.querySelector('#working-copy [data-part=error-box]').innerText")
                shot(page, f"locate-refused-{size}.png")
                assert workcopy_state.status(paused)["state"] == "missing"
                page.js("document.getElementById('wc-path').value = ''; return 1")
                page.click("#wc-path")
                page.type(str(moved))
                page.click("#wc-locate")
                page.js("await until(() => !document.getElementById('working-copy'), 60000); return 1")
                shot(page, f"located-{size}.png", "[data-part=run-summary]")
            ok, why = fits(page) if size == "phone" else (page.js(FITS), None)
            assert ok, f"the page is wider than the {size} screen: {why!r}"
            assert not page.errors, page.errors
        finally:
            page.close()
        assert "Locate working copy" in text and "Restore verified snapshot" in text, text
    assert "different work" in wrong or "not the run" in wrong or "another" in wrong, wrong
    # (c) the wrong folder and the repository: refused, untouched.
    assert snapshot(other, w.clone) == outside
    rel = workcopy_state._read(paused, workcopy_state.RELOCATIONS)
    assert [x["action"] for x in rel] == ["located"] and rel[0]["path"] == str(moved.resolve())

    resumed_cleanly(w, run_id, "run-after-locate", approval, before, copy_expected=moved)
    # Nothing was made in the configured copy root in its place.
    assert not w.copy_root.exists() or not any(w.copy_root.iterdir())


# Checks that after the copy is deleted a resume is refused, the page's Restore on a phone
#   puts the exact state into a new folder beside a squatting folder it leaves untouched,
#   and the resumed run continues there.
def test_a_deleted_working_copy_is_restored_from_its_verified_snapshot(ui, tmp_path):
    w = ui["w"]
    run_id, copy, _err = ww.pause(w)
    paused = w.runs / run_id
    before = state_of(copy, paused)
    shutil.rmtree(copy)
    # A folder already where the restore would go: not the run's, kept.
    from harness.runtime import repo_copy

    squatter = w.copy_root / f"{repo_copy.key_for(w.clone)}-restored-{run_id}"
    squatter.mkdir(parents=True)
    (squatter / "mine.txt").write_text("a person's file\n")
    outside = snapshot(squatter, w.clone)

    approval = ww.approve(w, run_id)
    r = ww.resume(w, run_id, "run-refused", approval)
    assert r.returncode != 0 and ww.requests(r.stderr) == [], r.stderr[-2000:]

    page = run_page(ui, tmp_path, run_id, "phone")
    try:
        page.js("await until(() => document.getElementById('wc-restore'), 30000); return 1")
        ok, why = fits(page)
        shot(page, "restore-panel-phone.png")
        assert ok, f"the panel is wider than the phone screen: {why!r}"
        page.click("#wc-restore")
        page.js("await until(() => !document.getElementById('working-copy'), 120000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
    rel = workcopy_state._read(paused, workcopy_state.RELOCATIONS)
    assert [x["action"] for x in rel] == ["restored"], rel
    restored = Path(rel[0]["path"])
    assert restored.parent == w.copy_root.resolve() and restored != squatter.resolve()
    assert snapshot(squatter, w.clone) == outside          # (d) nothing outside overwritten
    assert state_of(restored, paused) == before            # the exact state, before resuming

    resumed_cleanly(w, run_id, "run-after-restore", approval, before, copy_expected=restored)
    if SHOTS.name:
        page = run_page(ui, tmp_path, "run-after-restore", "desktop", "after")
        try:
            page.js("await until(() => document.querySelector('[data-part=run-summary]'), 30000); return 1")
            shot(page, "restored-run-desktop.png", "[data-part=run-summary]")
        finally:
            page.close()


# Checks at 390 by 844 with paths of over 200 characters that the panel, a refused Locate, a
#   failed Restore (unwritable folder) and the working Restore by keyboard all fit the
#   screen, and that the panel is not redrawn under the person when the page asks for the
#   run again.
@pytest.mark.parametrize("ui", ["long"], indirect=True)
def test_long_paths_and_errors_fit_a_phone_through_locate_and_restore(ui, tmp_path):
    w = ui["w"]
    run_id, copy, _err = ww.pause(w)
    paused = w.runs / run_id
    before = state_of(copy, paused)
    assert len(str(copy)) > 200 and str(w.copy_root) in str(copy), copy
    shutil.rmtree(copy)
    page = run_page(ui, tmp_path, run_id, "phone")
    try:
        page.js("await until(() => document.getElementById('wc-restore'), 30000); return 1")
        ok, why = fits(page)
        # The panel as first drawn: it stays the same element while the person works in it.
        page.js("document.getElementById('working-copy').dataset.first = '1'; window.lives = 0;"
                " const f = window.fetch; window.fetch = async (...a) => { const r = await f(...a);"
                " if (/[/]live$/.test(String(a[0]))) window.lives++; return r; }; return 1")
        shot(page, "long-panel-phone.png")
        assert ok, f"the panel is wider than the phone screen: {why!r}"
        # Locate, from the keyboard: a long folder that is not there is refused, by name.
        wrong = "/" + "/".join(["nosuchfolderanywhere" + "x" * 60] * 3)
        page.click("#wc-path")
        page.type(wrong)
        page.press("Enter")
        said = page.js("return (await until(() => document.querySelector('#working-copy [data-part=error-box]'), 60000)).innerText")
        ok, why = fits(page)
        shot(page, "long-locate-refused-phone.png", "#wc-path")
        assert ok, f"the refused Locate is wider than the phone screen: {why!r}"
        assert said.strip(), said
        # Restore into a folder that cannot be written: its error, then the real restore.
        w.copy_root.chmod(0o500)
        try:
            page.click("#wc-restore")
            failed = page.js("return (await until(() => { const p = document.querySelector('#working-copy [data-part=error-box]');"
                             " return p && p.innerText !== " + json.dumps(said) + " && p.innerText; }, 60000))")
            ok, why = fits(page)
            shot(page, "long-restore-failed-phone.png", "#wc-path")
        finally:
            w.copy_root.chmod(0o700)
        assert ok, f"the failed Restore is wider than the phone screen: {why!r}"
        assert failed.strip() and workcopy_state._read(paused, workcopy_state.RELOCATIONS) == []
        # Not drawn again under the person once the page has asked for the run
        # again (twice): what they typed and read is still there.
        kept = page.js("await until(() => window.lives >= 2, 30000); const w = document.getElementById('working-copy');"
                       " return [w.dataset.first, document.getElementById('wc-path').value]")
        assert kept == ["1", wrong], kept
        # Restore, from the keyboard.
        page.js("document.getElementById('wc-restore').focus(); return 1")
        page.press("Enter")
        gone = page.js("try { await until(() => !document.getElementById('working-copy'), 60000); return ''; }"
                       " catch (e) { return document.querySelector('#working-copy .pmsg').innerText; }")
        assert gone == "", gone
        assert page.js(FITS), page.js(WHY_WIDE)
        assert not page.errors, page.errors
    finally:
        page.close()
    rel = workcopy_state._read(paused, workcopy_state.RELOCATIONS)
    assert [x["action"] for x in rel] == ["restored"], rel
    assert state_of(Path(rel[0]["path"]), paused) == before
