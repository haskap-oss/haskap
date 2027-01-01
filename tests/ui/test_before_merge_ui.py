# tests/ui/test_before_merge_ui.py
# Purpose: Checks in a real Chrome the workflow before a merge (page/before_merge.js,
#   harness.ui.before_merge). On the Workflows tab: a workflow's ⋯ "Run before merging…", its
#   pop-up (the project, what the workflow asks for with its defaults, "Also on pull requests I push
#   myself"), a refusal said in it, the line on the card once saved, and Stop running it. On the run's
#   card: a green pull request held while the workflow runs, its round opened from there ("“Rust and
#   audit” is done on #1", Approve and push), what the card says when it was turned down, with Run it
#   again and Skip it this time, and Merge offered after. On the workflow's card: the pull requests the
#   person pushed that it is at work on, failed on or could not start on, with their presses, and the
#   notice of one it could not start on, which opens that tab. At desktop and phone width, light and dark,
#   and right to left.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "before-merge" folder).
#
# The runs are real host runs on a clone of the local GitHub stand-in, as in tests/ui/
# test_run_finish_ui.py; nothing reaches a real remote and no model is called.

from __future__ import annotations

import json

import pytest

from harness.host import graph, publish
from harness.record import before_merge as store
from harness.runtime import confine, ui_target
from harness.ui import before_merge, host_runs
from tests.host.host_world import act
from tests.host.test_host_jail import _bwrap_works
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.support.github_world import FULL
from tests.support.shots import shots_folder
from tests.ui import test_run_finish_ui as finish_ui
from tests.ui.test_before_merge import GREEN, RUST, _drive, chosen  # noqa: F401 - the fixture
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture
from tests.ui.test_run_finish_ui import _EveryCommit, _ready, _until
from tests.ui.test_workflow_manage_ui import WIDE, _workflows

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
needs_runs = pytest.mark.skipif(not CAN or not _bwrap_works() or confine.abi() < 6,
                                reason=f"no sandbox for the host run here: {WHY}")
SHOTS = shots_folder("before-merge")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Opens the pop-up from the workflow card's ⋯. Returns what it shows.
def _dialog(page, wid) -> dict:
    page.click(f"#workflow-card-{wid} [data-part=workflow-card-more]")
    page.js("await until(() => document.querySelector('#conv-menu[data-ui-menu=open]'), 5000); return 1")
    page.click("#workflow-menu-before-merge")
    return page.js("""const d = await until(() => document.querySelector('[data-part=before-merge-dialog]'), 5000);
        await until(() => d.querySelector('#before-merge-repo, [data-part=before-merge-none]'), 10000);
        return {title: d.querySelector('h3').innerText, text: d.innerText,
            repos: [...d.querySelectorAll('#before-merge-repo option')].map(o => o.value),
            inputs: [...d.querySelectorAll('input[type=text]')].map(i => [i.dataset.name, i.value]),
            pushes: (d.querySelector('#before-merge-pushes') || {}).checked,
            buttons: [...d.querySelectorAll('.foot2 button')].filter(b => !b.hidden).map(b => b.innerText)}""")


@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_choice_on_a_workflows_card(world, tmp_path, monkeypatch, chosen, size):  # noqa: F811
    from tests.support.browser import Page

    store.clear(FULL)
    wid = chosen["id"]
    repos = [{"repo": FULL, "path": str(tmp_path)}, {"repo": "acme/site", "path": ""}]
    monkeypatch.setattr(before_merge, "repositories", lambda state: repos)
    ui_target.keep_protected(str(tmp_path), ["tests/**"])
    files = "document.querySelector('[data-part=before-merge-dialog] [data-part=plan-protected]')"
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        _workflows(page)
        card = f"document.getElementById('workflow-card-{wid}')"
        assert not page.js(f"return !!{card}.querySelector('[data-part=workflow-before-merge]')")
        got = _dialog(page, wid)
        assert got["title"] == "Run “Rust and audit” before merging", got
        assert got["repos"] == [FULL, "acme/site"] and got["inputs"] == [["Crate", "rust"]], got
        assert got["pushes"] is True and got["buttons"] == ["Cancel", "Save"], got
        assert page.js(WIDE) <= 1
        assert "What the run that made the pull request may not change, this workflow may not change either." in got["text"], got
        # The files it may not change begin with the person's last ones for the project; the next has none yet.
        assert page.js(f"return {files}.querySelector('textarea').value") == "tests/**"
        page.js("const p = document.getElementById('before-merge-repo'); p.value = 'acme/site'; p.onchange(); return 1")
        assert page.js(f"return {files}.querySelector('textarea').value") == ""
        page.js(f"const p = document.getElementById('before-merge-repo'); p.value = '{FULL}'; p.onchange(); return 1")
        assert page.js(f"return {files}.querySelector('textarea').value") == "tests/**"
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
            _shot(page, f"dialog-{size}-{theme}.png")
        page.js("document.documentElement.dir = 'rtl'; return 1")
        assert page.js(WIDE) <= 1
        _shot(page, f"dialog-{size}-rtl.png")
        page.js("document.documentElement.dir = 'ltr'; document.documentElement.setAttribute('data-theme', 'light'); return 1")
        # A refusal stays in the pop-up.
        repos.pop(0)
        page.click("#before-merge-save")
        assert page.js("return await until(() => document.getElementById('before-merge-why').innerText, 5000)") \
            == "Choose one of your GitHub projects."
        repos.insert(0, {"repo": FULL, "path": str(tmp_path)})
        page.js(f"const b = {files}.querySelector('textarea'); b.value = 'docs/**'; b.dispatchEvent(new Event('input')); return 1")
        page.js("document.querySelector('#before-merge-input-0').value = 'core'; document.querySelector('#before-merge-pushes').click(); return 1")
        page.click("#before-merge-save")
        line = page.js(f"return (await until(() => {card} && {card}.querySelector('[data-part=workflow-before-merge]'), 10000)).innerText")
        assert line == f"Runs before merging in {FULL}"
        kept = store.of(FULL)
        assert kept["workflow"] == wid and kept["pushes"] is False, kept
        assert kept["inputs"] == {"Crate": "core"} and kept["path"] == str(tmp_path), kept
        assert kept["protected"] == ["docs/**"], kept
        _shot(page, f"card-{size}.png")
        # Opened again it shows what is chosen, and stops it.
        got = _dialog(page, wid)
        assert got["inputs"] == [["Crate", "core"]] and got["pushes"] is False, got
        assert page.js(f"return {files}.querySelector('textarea').value") == "docs/**"
        assert got["buttons"] == ["Cancel", "Stop running it", "Save"], got
        page.click("#before-merge-stop")
        page.js(f"await until(() => {card} && !{card}.querySelector('[data-part=workflow-before-merge]'), 10000); return 1")
        assert store.of(FULL) is None
        # With no project on GitHub, it says so and saves nothing.
        repos.clear()
        got = _dialog(page, wid)
        assert "None of your projects is on GitHub yet" in got["text"] and got["buttons"] == ["Cancel"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# The person's own pull requests under the workflow's card: one that waits for a yes, opened from its
# notice, one that failed and one that could not start; each press goes to the server for that one.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_persons_own_pull_requests_on_the_card(world, tmp_path, monkeypatch, chosen, size):  # noqa: F811
    from harness.runtime import notifications
    from tests.support.browser import Page

    wid, presses = chosen["id"], []
    row = {"repo": FULL, "title": "Greet", "url": f"https://github.test/{FULL}/pull/1", "workflow": wid,
           "name": "Rust and audit", "run_id": "", "waiting": False, "why": "", "confirm": []}
    rows = [{**row, "number": 1, "state": "blocked", "confirm": [
                {"entry": "claude-code", "name": "Claude Code", "text": "I may test this."}]},
            {**row, "number": 2, "state": "failed", "run_id": "host-x", "why": "cargo is missing"},
            {**row, "number": 3, "state": "blocked", "why": "Gitleaks is not installed on this computer."},
            {**row, "number": 4, "state": "running", "run_id": "host-y", "waiting": True},
            {**row, "number": 5, "state": "passed"}]

    def press(state, full, n, *, skip, confirmed=()):
        presses.append((full, n, skip, list(confirmed)))
        if n == 3 and not skip:
            return 409, {"error": "It runs once GitHub's checks have passed."}
        rows[:] = [r for r in rows if r["number"] != n]
        return (200 if skip else 202), {"ok": True}

    monkeypatch.setattr(before_merge, "pushed", lambda state: rows)
    monkeypatch.setattr(before_merge, "press_pushed", press)
    page = Page(tmp_path / "chrome", *SIZES[size])
    shown = """return [...document.querySelectorAll('[data-part=before-merge-pushed]')].map(x => [x.innerText,
        [...x.querySelectorAll('button')].map(b => b.innerText)])"""
    count = "await until(() => document.querySelectorAll('[data-part=before-merge-pushed]').length === {}, 10000); return 1"
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await api('/api/notifications?scan=1'); await notifPoll(); return 1")
        (item,) = [i for i in notifications.view()["items"] if i["title"].endswith("on #1")]
        page.js(f"notifOpenId('{item['id']}'); return 1")
        page.js(count.format(4))
        got = page.js(shown)
        assert got[0][0].startswith(f"“Rust and audit” needs your confirmation before it runs on {FULL}#1."), got
        assert "Claude Code: I may test this." in got[0][0], got
        assert got[0][1] == ["Confirm and run it", "Skip it this time"], got
        assert got[1][0].startswith(f"“Rust and audit” did not finish on {FULL}#2."), got
        assert "argo is missing" in got[1][0], got
        assert got[1][1] == ["Run it again", "Open the round", "Skip it this time"], got
        assert got[2][0].startswith(f"“Rust and audit” could not start on {FULL}#3."), got
        assert got[2][1] == ["Try again", "Skip it this time"], got
        assert "waits for your decision" in got[3][0] and got[3][1] == ["Open the round", "Skip it this time"], got
        assert page.js(WIDE) <= 1
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); document.querySelector('[data-part=before-merge-pushed]').scrollIntoView(); return 1")
            _shot(page, f"pushed-{size}-{theme}.png")
        page.js("document.documentElement.dir = 'rtl'; return 1")
        assert page.js(WIDE) <= 1
        _shot(page, f"pushed-{size}-rtl.png")
        page.js("document.documentElement.dir = 'ltr'; return 1")
        page.click("[data-part=before-merge-pushed] [data-part=before-merge-run]")
        page.js(count.format(3))
        # A refusal is said there, and its buttons work again.
        page.js("document.querySelectorAll('[data-part=before-merge-run]')[1].click(); return 1")
        assert page.js("""const x = document.querySelectorAll('[data-part=before-merge-pushed]')[1];
            await until(() => x.querySelector('.problem').innerText, 5000);
            return [x.querySelector('.problem').innerText, x.querySelector('button').disabled]""") \
            == ["It runs once GitHub's checks have passed.", False]
        page.js("document.querySelector('[data-part=before-merge-skip]').click(); return 1")
        page.js(count.format(2))
        assert presses == [(FULL, 1, False, ["claude-code"]), (FULL, 3, False, []), (FULL, 2, True, [])]
        assert not page.errors, page.errors
    finally:
        page.close()


# Light, dark, phone and right to left, as the finish card's own test looks at it.
def _looks(page, name, monkeypatch):
    monkeypatch.setattr(finish_ui, "SHOTS", SHOTS)
    finish_ui._looks(page, name)
    page.js("document.documentElement.dir = 'rtl'; await new Promise(r => setTimeout(r, 200)); return 1")
    assert page.js(WIDE) <= 1
    _shot(page, f"{name}-rtl.png")
    page.js("document.documentElement.dir = 'ltr'; return 1")


@needs_runs
@pytest.mark.parametrize("ends", ["pushed", "turned down"])
def test_the_card_while_the_merge_waits(journey, tmp_path, monkeypatch, chosen, ends):  # noqa: F811
    w, g, page = _ready(journey, tmp_path, monkeypatch)
    # (The stand-in process that would run the round is not alive: until driven, it counts as running.)
    read, driven = before_merge._round, []
    monkeypatch.setattr(before_merge, "_round", lambda state, rid: read(state, rid) if driven
                        else {"state": "running", "waiting": False})
    ui = host_runs._ui_dir(g["state"], w.run_id) / "started.json"
    graph.write_json(ui, {**json.loads(ui.read_text("utf-8")), "protected": ["docs/**", "*.lock"]})
    try:
        g["fake"].check_runs = _EveryCommit(GREEN)
        page.js(f"location.hash = '#entryrun/{w.run_id}'; return 1")
        _until(page, "finish-done")
        page.js("document.querySelector('[data-part=rc-approve]').click(); return 1")
        got = _until(page, "finish-before")
        assert got["text"].startswith("“Rust and audit” runs on #1 before it is merged"), got["text"]
        assert "Merge" not in got["buttons"] and "Skip it this time" in got["buttons"], got
        assert got["n"] == 1, got
        _looks(page, "running", monkeypatch)
        argv = next(a for a in reversed(g["seen"]) if "--follow-up" in a)
        r = _drive(w, g, argv, act(workspace=RUST))
        driven.append(r.run_id)
        page.js("await until(() => /waits for your decision/.test(document.querySelector('[data-part=entry-run-state]').innerText), 40000); return 1", timeout=60)
        page.js("document.querySelector('[data-part=rc-open-round]').click(); return 1")
        got = _until(page, "finish-done")
        assert got["text"].startswith("“Rust and audit” is done on #1."), got["text"]
        assert got["primary"] == "Approve and push to #1" and "2 files changed" in got["text"], got
        # Its page says which files it may not change, and that they are those of the run that made #1.
        page.js("document.querySelector('[data-part=ws-open]').click();"
                " await until(() => document.querySelector('[data-part=run-protected]'), 20000); return 1")
        assert page.js("return document.querySelector('[data-part=run-protected]').innerText") \
            == "Files it may not change: docs/**, *.lock (from the run that made pull request #1)"
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); await new Promise(r => setTimeout(r, 400)); return 1")
            _shot(page, f"round-files-{theme}.png")
        page.js("document.documentElement.setAttribute('data-theme', 'light'); wsClose(true); return 1")
        _looks(page, "round", monkeypatch)
        if ends == "pushed":
            page.js("document.querySelector('[data-part=rc-approve]').click(); return 1")
            got = _until(page, "finish-ready")
            assert "“Rust and audit” finished on it." in got["text"] and "Merge" in got["buttons"], got
            assert len(g["fake"].pulls) == 1 and publish.watched(w.run_dir)["before"]["state"] == "handed"
            _looks(page, "ready", monkeypatch)
            page.js(f"location.hash = '#entryrun/{w.run_id}'; return 1")
            got = _until(page, "finish-fixing")
            assert got["text"].startswith("“Rust and audit” pushed what it made to #1."), got["text"]
        else:
            assert host_runs.decide(g["state"], r.run_id, {"decision": "reject"})[0] == 202
            page.js(f"location.hash = '#entryrun/{w.run_id}'; return 1")
            page.js("await until(() => /did not finish on #1/.test((document.querySelector('[data-part=entry-run-state]') || {}).innerText), 40000); return 1", timeout=60)
            got = page.js(finish_ui.CARD)
            assert "You rejected what it made." in got["text"], got["text"]
            assert got["primary"] == "Run it again" and "Skip it this time" in got["buttons"], got
            _looks(page, "failed", monkeypatch)
            page.js("document.querySelector('[data-part=rc-before-skip]').click(); return 1")
            got = _until(page, "finish-ready")
            assert "Merge" in got["buttons"], got
        assert not page.errors, page.errors
    finally:
        page.close()
