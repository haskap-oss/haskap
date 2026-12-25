# tests/ui/test_go_back_ui.py
# Purpose: Checks in a real Chrome "Go back to here" (page/go_back.js): the button on a finished step in the
#   Steps list and in the graph's step details; the dialog, which says what is kept, what is done again, the
#   spending limit and the pull request, and takes a note and which time the step ran; Start making the new
#   attempt, on its own page or as the next run of its conversation, which shows it by itself; the lines that
#   link the two; the earlier attempt opened beside the chat, still waiting for its decision; a round that
#   fixes a pull request saying a new attempt went on from it; and a run that kept nothing saying so, with
#   nothing to start. Light and dark, at desktop and phone width, and mirrored in Arabic.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots.
#
# The runs are real host runs around stand-in entries (tests/ui/test_go_back_server.Page); no model is called.

from __future__ import annotations

import shutil

import pytest

from harness.haskap_agents import hosting
from harness.runtime import confine
from tests.host.host_world import MODEL
from tests.host.test_host_jail import _bwrap_works
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_go_back_server import Page, plan

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(not _bwrap_works(), reason="no sandbox for the host run"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("go-back")

DIALOG = """const d = document.getElementById('go-back'), q = s => d.querySelector(s), items = s => [...d.querySelectorAll(s + ' li')].map(x => x.innerText);
  const r = d.getBoundingClientRect(), start = q('[data-part=go-back-start]').getBoundingClientRect(), cancel = q('[data-part=go-back-cancel]').getBoundingClientRect();
  return {title: q('h2').innerText, kept: items('[data-part=go-back-kept]'), again: items('[data-part=go-back-again]'), good: items('[data-part=go-back-good]'),
    note: !!q('[data-part=go-back-note]'), visits: [...(q('[data-part=go-back-visit]') || {options: []}).options].map(o => o.value),
    models: [...(q('[data-part=go-back-model]') || {options: []}).options].map(o => o.value),
    why: (q('[data-part=go-back-why]') || {}).innerText || '', canStart: !q('[data-part=go-back-start]').hidden && !q('[data-part=go-back-start]').disabled,
    inside: r.left >= 0 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1 && start.bottom <= r.bottom, startLeft: start.left < cancel.left,
    over: q('.gb-body').scrollWidth - q('.gb-body').clientWidth, wide: document.documentElement.scrollWidth - innerWidth}"""
READY = ("await until(() => { const d = document.getElementById('go-back'); return d && !d.querySelector('[data-part=go-back-start]').disabled"
         " || d && d.querySelector('[data-part=go-back-why]'); }, 20000); return 1")


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => setTimeout(r, 350)); return 1")
        page.shot(SHOTS / f"{name}.png")


# Light and dark, desktop and phone: the dialog fits, nothing scrolls sideways; a screenshot of each.
def _looks(page, name: str) -> None:
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        for width, height, size in ((1280, 900, "desktop"), (390, 844, "phone")):
            page.size(width, height)
            page.js("await new Promise(r => setTimeout(r, 250)); return 1")
            got = page.js(DIALOG)
            assert got["inside"] and got["over"] <= 0 and got["wide"] <= 1, (name, theme, size, got)
            _shot(page, f"{name}-{theme}-{size}")
    page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


# Opens run ``rid``'s page with its Workflow panel as text, and step ``node``'s row there.
def _step(page, rid: str, node: str) -> None:
    page.js(f"""wfChoose('text'); if (location.hash !== '#entryrun/{rid}') location.hash = '#entryrun/{rid}';
        await until(() => document.querySelector('[data-part=ws-open][data-state]'), 30000);
        if (!document.querySelector('[data-part=ws-side] [data-part=run-status]')) document.querySelector('[data-part=ws-open]').click();
        const row = () => document.querySelector('[data-part=run-step][data-node={node}]');
        await until(() => row() && document.querySelector('[data-part=run-status]').dataset.run === '{rid}', 20000);
        await until(() => {{ if (row().querySelector('[data-part=go-back]')) return true;
          const b = row().querySelector('button.cr-step[aria-expanded=false]'); if (b) b.click(); return false; }}, 10000); return 1""", timeout=70)


# The text of the panel's lines about other attempts.
def _lines(page, want: str) -> str:
    return page.js("const b = () => document.querySelector('[data-part=go-back-lines]');"
                   f" await until(() => b() && !b().hidden && b().querySelector('[data-part={want}]'), 30000); return b().innerText",
                   timeout=50)


# On a run's own page: from the Steps list with a note, and from the graph; the new attempt opens, and each
# says which it came from or what came of it.
def test_a_step_is_gone_back_to_from_the_runs_page(journey, tmp_path, monkeypatch):
    page = _page(journey, tmp_path)
    w = Page(tmp_path / "w", monkeypatch, state=journey["state"])
    w.begin(wf=plan(checked=False))
    other = "openrouter/example/gpt-7-mini"
    monkeypatch.setattr(hosting, "offered_refs", lambda: [MODEL, other])
    try:
        _step(page, "host-one", "docs")
        _shot(page, "step-desktop")
        page.js("document.querySelector('[data-node=docs] [data-part=go-back], [data-part=go-back][data-node=docs]').click(); " + READY)
        got = page.js(DIALOG)
        assert got["title"] == "Go back to “Write what changed in the README”", got
        assert got["kept"] == ["Fix the greeting"] and got["again"] == ["Write what changed in the README"], got
        assert got["note"] and got["visits"] == [] and got["canStart"], got
        assert any("spending limit of $5.00" in x for x in got["good"]), got
        assert got["models"] == ["", MODEL, other], got
        _looks(page, "dialog")
        page.js(f"const m = document.querySelector('[data-part=go-back-model]'); m.value = '{other}'; m.dispatchEvent(new Event('change')); return 1")
        page.js("const t = document.querySelector('[data-part=go-back-note]'); t.value = 'in French'; t.dispatchEvent(new Event('input'));"
                " const b = document.querySelector('[data-part=go-back-start]'); b.click(); b.click();"
                " await until(() => /^#entryrun\\/host-/.test(location.hash) && !/host-one/.test(location.hash), 60000);"
                " return 1", timeout=80)
        new = page.js("return location.hash.split('/')[1]")
        assert len(w.argv) == 2                      # (pressed twice, it started once)
        page.js("await until(() => document.querySelector('[data-part=ws-open][data-state]'), 30000);"
                " if (!document.querySelector('[data-part=ws-side] [data-part=run-status]')) document.querySelector('[data-part=ws-open]').click(); return 1", timeout=50)
        text = _lines(page, "go-back-from")
        assert "Goes on from “Write what changed in the README” of an earlier attempt." in text and "“in French”" in text, text
        _shot(page, "new-attempt-desktop")
        page.js("document.querySelector('[data-part=go-back-from]').click(); await until(() => location.hash === '#entryrun/host-one', 10000); return 1")
        _step(page, "host-one", "code")
        assert "You tried another way from “Write what changed in the README”." in _lines(page, "go-back-attempt")
        # The graph's step details have it too.
        page.js("""document.querySelector('[data-part=run-view] [data-view=graph]').click();
            const card = '[data-part=entry-run-graph] .g-node[data-node="wf:code"]';
            await until(() => document.querySelector(card), 20000); await new Promise(r => setTimeout(r, 600));
            document.querySelector(card).dispatchEvent(new MouseEvent('click', {bubbles: true}));
            await until(() => document.querySelector('[data-part=graph-step-back]'), 10000); return 1""", timeout=40)
        _shot(page, "graph-desktop")
        page.js("document.querySelector('[data-part=graph-step-back]').click(); " + READY)
        got = page.js(DIALOG)
        assert got["title"] == "Go back to “Fix the greeting”" and got["kept"] == [] and len(got["again"]) == 2, got
        page.js("document.querySelector('[data-part=go-back-cancel]').click(); await until(() => !document.getElementById('go-back'), 5000); return 1")
        assert len(w.argv) == 2
        assert f"--model {other}" in " ".join(w.argv[-1])
        assert w.view(new)["back"]["from"]["note"] == "in French"
        assert not page.errors, page.errors
    finally:
        page.close()


# In a conversation: a step that ran twice says so; the new attempt is the conversation's next run and shows
# by itself; the earlier one opens beside the chat, still answered there.
def test_in_a_conversation_it_is_the_next_run(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from tests.support import planner_standin

    planner_standin.install(monkeypatch)
    page = _page(journey, tmp_path)
    w = Page(tmp_path / "w", monkeypatch, state=journey["state"])
    try:
        cid = page.js("""const r = await post('/api/agents/planner', {request: 'Fix greet', connection: '""" + planner_standin.CONNECTION + """'});
            await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id""", timeout=60)
        wf = plan(checked=False)
        wf["edges"].insert(-1, {"from": "ask", "to": "code", "when": ["revise"], "max": 2})
        w.begin(wf=wf, cid=cid)
        planner.record_run(cid, {"run_id": "host-one", "folder": str(w.runs / "host-one"), "task_version": 1, "at": 1.0})
        w.decide("host-one", "revise")
        page.js(f"""wfChoose('text'); location.hash = '#planner/{cid}/workflow';
            const row = () => document.querySelector('[data-part=run-step][data-node=code]');
            await until(() => {{ const b = row() && row().querySelector('button.cr-step[aria-expanded=false]'); if (b) b.click();
              return row() && row().querySelector('[data-part=go-back]'); }}, 40000);
            row().querySelector('[data-part=go-back]').click(); """ + READY, timeout=80)
        got = page.js(DIALOG)
        assert got["visits"] == ["1", "2"] and got["kept"] == [
            "Fix the greeting, time 1", "Write what changed in the README, time 1", "Your decision"], got
        _looks(page, "visits")
        page.js("const s = document.querySelector('[data-part=go-back-visit]'); s.value = '1'; s.dispatchEvent(new Event('change'));"
                " await until(() => document.querySelector('[data-part=go-back-kept] .dim'), 10000); " + READY)
        assert page.js(DIALOG)["kept"] == []
        page.js("document.querySelector('[data-part=go-back-start]').click();"
                " await until(() => !document.getElementById('go-back'), 60000);"
                " await until(() => document.querySelector('[data-part=run-status]').dataset.run !== 'host-one', 30000); return 1", timeout=100)
        new = page.js("return document.querySelector('[data-part=run-status]').dataset.run")
        assert "Goes on from “Fix the greeting” of an earlier attempt." in _lines(page, "go-back-from")
        assert page.js("return location.hash") == f"#planner/{cid}/workflow"
        page.js("await until(() => [...document.querySelectorAll('[data-part=run-state-card]')].some(c => /Approve/.test(c.innerText)), 30000); return 1", timeout=40)
        _shot(page, "conversation-desktop")
        # The earlier attempt, opened from there: its decision still can be given.
        page.js("document.querySelector('[data-part=go-back-from]').click();"
                " await until(() => document.querySelector('[data-part=run-status]').dataset.run === 'host-one', 20000);"
                " await until(() => document.querySelector('.cr-why[data-past=\"1\"] [data-part=rc-approve], .cr-why[data-past=\"1\"] [data-part=entry-run-decide]'), 20000); return 1", timeout=50)
        assert "You tried another way from “Fix the greeting”." in _lines(page, "go-back-attempt")
        _shot(page, "earlier-desktop")
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
            page.size(390, 844)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            assert page.js("return document.documentElement.scrollWidth <= innerWidth + 1")
            _shot(page, f"earlier-{theme}-phone")
        page.size(1280, 900)
        assert w.view(new)["state"] == w.view("host-one")["state"] == "waiting"
        assert not page.errors, page.errors
    finally:
        page.close()


# A round that fixes a pull request, whose new attempt pushed on top of it: its card says so and opens that one.
def test_a_round_another_attempt_went_on_from(journey, tmp_path, monkeypatch):
    from harness.ui import run_finish

    monkeypatch.setattr(run_finish, "AUTO", False)
    page = _page(journey, tmp_path)
    w = Page(tmp_path / "w", monkeypatch, state=journey["state"])
    w.fixing()
    w.approve("host-two")
    new = w.back("host-two", "code")
    w.approve(new)
    try:
        page.js("location.hash = '#entryrun/host-two'; await until(() => document.querySelector('[data-part=rc-open-round]'), 40000); return 1", timeout=60)
        text = page.js("return document.querySelector('[data-part=run-state-card]').innerText")
        assert "Another attempt pushed to #1, on top of this one." in text and "follows the pull request from here" in text, text
        _shot(page, "went-on-desktop")
        page.js(f"document.querySelector('[data-part=rc-open-round]').click(); await until(() => location.hash === '#entryrun/{new}', 10000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# A run from before steps were kept: the dialog says so and can only be closed.
def test_a_run_that_kept_nothing_says_so(journey, tmp_path, monkeypatch):
    page = _page(journey, tmp_path)
    w = Page(tmp_path / "w", monkeypatch, state=journey["state"])
    w.begin(wf=plan(checked=False))
    shutil.rmtree(w.runs / "host-one" / "host" / "steps")
    try:
        _step(page, "host-one", "code")
        page.js("document.querySelector('[data-part=go-back][data-node=code]').click(); " + READY)
        got = page.js(DIALOG)
        assert "did not keep" in got["why"] and not got["canStart"] and got["kept"] == [], got
        _looks(page, "nothing-kept")
        page.js("document.querySelector('[data-part=go-back-cancel]').click(); return 1")
        assert len(w.argv) == 1 and not page.errors, page.errors
    finally:
        page.close()


# In Arabic: the page mirrored, every word of it translated.
def test_it_is_mirrored_in_arabic(journey, tmp_path, monkeypatch):
    from harness.runtime import language

    monkeypatch.setattr(language, "current", lambda: "ar")
    page = _page(journey, tmp_path)
    w = Page(tmp_path / "w", monkeypatch, state=journey["state"])
    w.begin(wf=plan(checked=False))
    try:
        assert page.js("return document.documentElement.dir") == "rtl"
        _step(page, "host-one", "docs")
        page.js("document.querySelector('[data-part=go-back][data-node=docs]').click(); " + READY)
        got = page.js(DIALOG)
        assert got["startLeft"] and "Go back" not in got["title"], got
        assert got["good"] and not any("spending limit" in x or "decision" in x for x in got["good"]), got
        _looks(page, "arabic")
        assert not page.errors, page.errors
    finally:
        page.close()
