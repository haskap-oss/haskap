# tests/ui/test_before_merge_ui.py
# Purpose: Checks in a real Chrome the workflow before a merge (page/before_merge.js,
#   harness.ui.before_merge). On the Workflows tab: a workflow's ⋯ "Run before merging…", its
#   pop-up (the project, what the workflow asks for with its defaults, "Also on pull requests I push
#   myself"), a refusal said in it, the line on the card once saved, and Stop running it. On the run's
#   card: a green pull request held while the workflow runs, its round opened from there ("“Rust and
#   audit” is done on #1", Approve and push), what the card says when it was turned down, with Run it
#   again and Skip it this time, and Merge offered after. At desktop and phone width, light and dark,
#   and right to left.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "before-merge" folder).
#
# The runs are real host runs on a clone of the local GitHub stand-in, as in tests/ui/
# test_run_finish_ui.py; nothing reaches a real remote and no model is called.

from __future__ import annotations

import pytest

from harness.host import publish
from harness.record import before_merge as store
from harness.runtime import confine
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
        page.js("document.querySelector('#before-merge-input-0').value = 'core'; document.querySelector('#before-merge-pushes').click(); return 1")
        page.click("#before-merge-save")
        line = page.js(f"return (await until(() => {card} && {card}.querySelector('[data-part=workflow-before-merge]'), 10000)).innerText")
        assert line == f"Runs before merging in {FULL}"
        kept = store.of(FULL)
        assert kept["workflow"] == wid and kept["pushes"] is False, kept
        assert kept["inputs"] == {"Crate": "core"} and kept["path"] == str(tmp_path), kept
        _shot(page, f"card-{size}.png")
        # Opened again it shows what is chosen, and stops it.
        got = _dialog(page, wid)
        assert got["inputs"] == [["Crate", "core"]] and got["pushes"] is False, got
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
