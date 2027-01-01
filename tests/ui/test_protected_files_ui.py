# tests/ui/test_protected_files_ui.py
# Purpose: Checks "Files it may not change" on a plan's card in a real Chrome (page/protected_files.js): it is
#   above Start run in the look of the keys for runs, easy to leave alone; an entry on each line; one that
#   matches no file is named under the box, looked for when a line is finished or the box is left and not at each
#   key, with the loading arcs meanwhile; what is written outlives the card being drawn again; Start gives it
#   to the run, the next plan begins with it, and emptied it is empty; keyboard and screen reader, phone width,
#   light and dark. And a whole run from the page whose agent changes one: Haskap's checks refuse it,
#   and the page names the file and the entry.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory for
# screenshots (its "protected-files" folder).

from __future__ import annotations

import json
import threading

import pytest

from harness.cli import main
from harness.runtime import run_keys, ui_target
from harness.ui import host_runs, plan_runs
from tests.host.host_world import APP, FIXED, TEST, World, act, git_repo
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import _media
from tests.ui.test_plan_versions_ui import (  # noqa: F401 - the fixtures
    CHROME,
    open_at,
    pw,
    ready,
    start,
    world,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("protected-files")
BOX = "#plan-card [data-part=plan-protected-box]"
PART = """const c = document.querySelector('#plan-card'), s = c.querySelector('[data-part=plan-protected]');
  if (!s) return null;
  const b = s.querySelector('textarea'), n = s.querySelector('[data-part=plan-protected-said]'), k = c.querySelector('[data-part=plan-run-keys]');
  const look = e => { const g = getComputedStyle(e); return [g.fontSize, g.fontWeight, g.color, g.borderTopWidth, g.marginTop, g.marginBottom].join(' '); };
  return {text: b.value, said: n.innerText.trim(), waits: !!n.querySelector('.ui-in'), name: b.getAttribute('aria-label'),
    about: b.getAttribute('aria-describedby').split(' ').map(i => (document.getElementById(i) || {}).tagName), role: n.getAttribute('role'),
    legend: s.querySelector('legend').textContent, same: !k || [[k, s], [k.querySelector('legend'), s.querySelector('legend')],
      [k.querySelector('p'), s.querySelector('p')]].every(([x, y]) => look(x) === look(y)),
    before: !!(s.compareDocumentPosition(c.querySelector('#plan-start')) & Node.DOCUMENT_POSITION_FOLLOWING),
    after: !k || k.nextElementSibling === s, focus: document.activeElement === b, at: b.selectionStart,
    start: !c.querySelector('#plan-start').disabled, side: document.documentElement.scrollWidth > innerWidth + 1}"""


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.shot(SHOTS / f"{name}.png")


# The card's part in light and dark, as ``name``.
def shots(page, name: str) -> None:
    page.js("document.querySelector('[data-part=plan-protected]').scrollIntoView({block: 'center'}); return 1")
    for scheme in ("light", "dark"):
        _media(page, scheme)
        # (The buttons change their colours over a moment: the picture is of them after it.)
        page.js("await new Promise(r => setTimeout(r, 50)); await until(() => document.getAnimations().every(a => !(a instanceof CSSTransition) || a.playState === 'finished'), 5000); return 1")
        shot(page, f"{name}-{scheme}")
    _media(page, "light")


# Waits until the box's note says what ``holds`` (JavaScript over its text t) asks. Returns: PART.
def said(page, holds: str) -> dict:
    page.js("await until(() => { const n = document.querySelector('#plan-card [data-part=plan-protected-said]');"
            f" const t = n && n.innerText.trim(); return n && !n.querySelector('.ui-in') && ({holds}); }}, 20000); return 1")
    return page.js(PART)


# The project with something committed in it. Returns: its folder.
@pytest.fixture
def project(pw, tmp_path):  # noqa: F811
    (tmp_path / "project").rmdir()
    return git_repo(tmp_path / "project", {"app.py": APP, "tests/test_app.py": TEST, "uv.lock": "\n"})


@pytest.mark.parametrize("width,height", [(1280, 900), (390, 844)])
def test_the_files_a_run_may_not_change_are_written_on_its_card(pw, project, tmp_path, monkeypatch, width, height):  # noqa: F811
    asked, real, hold = [], plan_runs.unmatched, threading.Event()
    hold.set()

    def slow(state, cid, body):
        asked.append(body["entries"])
        assert hold.wait(60)
        return real(state, cid, body)

    monkeypatch.setattr(plan_runs, "unmatched", slow)
    run_keys.save("STRIPE_SECRET_KEY", "sk-test-0123456789abcdefXYZ", "api.stripe.com")
    cid = start(pw)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        open_at(page, pw, cid, 1)
        got = page.js(PART)
        assert got == {**got, "text": "", "said": "", "waits": False, "legend": "Files it may not change", "same": True,
                       "name": "Files it may not change", "about": ["P", "P", "P"], "role": "status", "before": True,
                       "after": True, "start": True, "side": False}, got
        shots(page, f"empty-{width}")
        # Written by keyboard, a line each: the project's files are looked at when one is finished, not at each key.
        page.click(BOX)
        for letter in "tests/**":
            page.type(letter)
        assert asked == []
        hold.clear()
        page.press("Enter")
        page.js(f"await until(() => document.querySelector('{BOX}').value.endsWith('\\n'), 5000); return 1")
        page.js("await until(() => document.querySelector('[data-part=plan-protected-said] .ui-in'), 5000); return 1")
        assert "Looking for them in the project" in page.js(PART)["said"]
        hold.set()
        assert said(page, "t === ''")["said"] == "" and asked == [["tests/**"]]
        page.type("tets/**")
        # (The card drawn again meanwhile takes nothing away, nor the place that is written at.)
        page.js("const c = document.getElementById('plan-card'); window.was = c.querySelector('[data-part=plan-protected-box]');"
                " await hostPlanRefill(c.plan.v, c, {say: () => {}});"
                " await until(() => c.querySelector('[data-part=plan-protected-box]') !== window.was, 10000); return 1")
        got = page.js(PART)
        assert got["text"] == "tests/**\ntets/**" and got["focus"] and got["at"] == len(got["text"]), got
        # The box is left by Tab: the one that matches nothing is named, and Start waits for nothing.
        page.press("Tab")
        got = said(page, "t.includes('tets/**')")
        assert got["said"].startswith("Matches no file in the project now: \u2066tets/**\u2069.") and got["start"], got
        assert not got["focus"] and not got["side"]
        shots(page, f"unmatched-{width}")
        page.js("document.getElementById('plan-start').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 30000); return 1")
        argv = pw["started"][-1]
        assert [a for a in argv if a.startswith("--protected")] == ["--protected=tests/**", "--protected=tets/**"]
        assert ui_target.protected(str(project)) == ["tests/**", "tets/**"]
        # The project's next plan begins with them, and says at once which matches nothing.
        open_at(page, pw, start(pw, "Another game"), 1)
        got = said(page, "t.includes('tets/**')")
        assert got["text"] == "tests/**\ntets/**", got
        page.js(f"const b = document.querySelector('{BOX}'); b.focus(); b.select(); document.execCommand('delete'); return 1")
        page.press("Tab")
        assert said(page, "t === ''")["text"] == ""
        page.js("document.getElementById('plan-start').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 30000); return 1")
        assert not any(a.startswith("--protected") for a in pw["started"][-1])
        open_at(page, pw, start(pw, "A third game"), 1)
        assert page.js(PART)["text"] == "" and ui_target.protected(str(project)) == []
        assert not page.errors, page.errors
    finally:
        hold.set()
        page.close()
        run_keys.remove("STRIPE_SECRET_KEY")


# In Arabic: right to left, each entry still read from left to right.
def test_in_arabic(pw, project, tmp_path):  # noqa: F811
    from harness.runtime import language
    from harness.ui import words

    ui_target.keep_protected(str(project), ["tests/**", "tets/**"])
    language.save("ar")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        open_at(page, pw, start(pw), 1)
        got = said(page, "t.includes('tets/**')")
        assert got["legend"] == words.catalogue("ar")["Files it may not change"] and not got["side"], got
        shots(page, "arabic")
        assert not page.errors, page.errors
    finally:
        page.close()
        language.save("en")


# A project whose files cannot be read: said, and the run can start.
def test_files_that_cannot_be_read_are_said(pw, tmp_path):  # noqa: F811
    ui_target.keep_protected(str(tmp_path / "project"), ["tests/**"])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        open_at(page, pw, start(pw), 1)
        got = said(page, "t !== ''")
        assert got["said"].startswith("Haskap could not look through the project’s files") and got["start"], got
    finally:
        page.close()


# An entry no file's name can be as long as: why it is refused is said at the box, and nothing starts with it.
def test_an_entry_too_long_to_be_a_name_is_refused_at_the_box(pw, project, tmp_path):  # noqa: F811
    ui_target.keep_protected(str(project), ["x" * 5000])
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        open_at(page, pw, start(pw), 1)
        got = said(page, "t !== ''")
        assert got["said"].startswith("This is longer than the name of a file can be") and not got["side"], got
        assert "longer than the name of a file can be" in page.js(
            "document.getElementById('plan-start').click(); const c = document.querySelector('#plan-card'), b = c.querySelector('[data-part=plan-protected]');"
            " await until(() => { const t = c.innerText.replace(b.innerText, ''); return t.includes('longer than the name') && t; }, 15000);"
            " return c.innerText.replace(b.innerText, '')")
        assert pw["started"] == []
    finally:
        page.close()


# A whole run started on the page, by the real host: its agent changes a file the person protected. Haskap's checks
# refuse the change and say which file and which entry, in the run's own record and on its page, and nothing of it is
# put in the project.
def test_a_run_that_changes_one_is_refused_naming_the_file(pw, project, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import registry
    from harness.host import cli as host_cli

    get = registry.get
    w = World(tmp_path / "run-world", monkeypatch)
    monkeypatch.setattr(registry, "get", get)
    monkeypatch.setattr(host_cli, "plan_refusals", lambda *_a: [])
    w.script = {"superpowers": lambda _n: act(workspace={"app.py": FIXED, "tests/test_app.py": TEST + "# looser\n"})}
    ends: list[int] = []

    class _Run:
        pid = 999999

        def __init__(self, argv):
            self.at = threading.Thread(target=lambda: ends.append(main(argv[argv.index("harness.cli") + 1:])))
            self.at.start()

        def poll(self):
            return None if self.at.is_alive() else 0

    runs: list[_Run] = []
    pw["state"].host_spawn = lambda argv, **_kw: (runs.append(_Run(list(argv))), runs[-1])[1]
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        open_at(page, pw, start(pw), 1)
        page.click(BOX)
        page.type("tests/**")
        page.press("Tab")
        said(page, "t === ''")
        page.js("document.getElementById('plan-start').click();"
                " await until(() => document.querySelector('#plan-card [data-part=plan-started]'), 30000); return 1")
        rid = page.js("return document.querySelector('#plan-card [data-part=plan-started]').dataset.run")
        runs[0].at.join(90)
        assert not runs[0].at.is_alive() and ends, "the run did not end"
        folder = host_runs.root_of(pw["state"]) / rid
        settings = json.loads((folder / "host" / "run.json").read_text(encoding="utf-8"))
        assert settings["protected"] == ["tests/**"], settings
        [kept] = (folder / "host" / "candidates").glob("*/checks.json")
        [bad] = [f for f in json.loads(kept.read_text(encoding="utf-8"))["findings"] if f["check"] == "protected_files"]
        assert not bad["passed"] and "tests/test_app.py is protected by the task (tests/**)" in bad["detail"], bad
        # (First of all that did not pass: the person named it.)
        page.js("await until(() => document.querySelector('[data-part=agent-conversation]').innerText.includes("
                "'It changed files it may not change: tests/test_app.py (tests/**).'), 30000);"
                " document.getElementById('chat').scrollTop = 1e9; return 1")
        shot(page, "refused-light")
        assert (project / "tests/test_app.py").read_text(encoding="utf-8") == TEST
    finally:
        page.close()
        for r in runs:
            r.at.join(30)
