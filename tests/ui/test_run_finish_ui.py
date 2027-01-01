# tests/ui/test_run_finish_ui.py
# Purpose: Checks in a real Chrome the simple finish (page/run_cards.js, harness.ui.run_finish):
#   one card that changes in place, never a second card: Done (what changed, the checks, Approve
#   and Ask for changes, See the change opening Changes, Reject in ⋯), then Approve opening
#   the pull request ("Pull request #1 is open. GitHub's checks are running.", the checks counted
#   as GitHub reports them), then Ready with Merge (how to merge it, among the methods the
#   repository allows, and the message Haskap drafted, folded under its title and editable;
#   none for a rebase), then merged; a failing check turning it into
#   "#1 failed one check: ci / lint" with Fix it (a round that pushes to the same pull request)
#   and Show me (the check's log); every failed check named, a review's first comment on a line
#   quoted when it has no words of its own, and open comments said on Ready with Fix it beside
#   Merge; the corner toasts when the pull request is ready or failed
#   while another page is open; Settings' "When you approve, open a pull request". At desktop and
#   phone width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# The run is a real host run (tests/host/host_world.py) on a repository cloned from the local
# GitHub stand-in (tests/support/github_world.FakeGitHub over a bare repository); nothing reaches
# a real remote and no model is called.

from __future__ import annotations

import json

import pytest

from harness.host import publish
from harness.runtime import confine
from harness.ui import run_finish
from tests.host.test_host_jail import _bwrap_works
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(not _bwrap_works(), reason="no sandbox for the host run"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("run-finish")


# The stand-in's check runs: the same ones on every commit (GitHub starts a repository's checks
# on each push), as ``runs`` says now.
class _EveryCommit(dict):
    def __init__(self, runs):
        super().__init__()
        self.runs = runs

    def get(self, key, default=None):
        return self.runs

CARD = """const c = document.querySelector('[data-part=run-state-card] [data-part=entry-run-state]');
  return {n: document.querySelectorAll('[data-part=run-state-card]').length, scenario: c ? c.dataset.scenario : '',
    text: c ? c.innerText : '', buttons: c ? [...c.querySelectorAll('button')].filter(b => b.offsetParent).map(b => b.innerText) : [],
    primary: c ? ((c.querySelector('button.primary') || {}).innerText || '') : '',
    links: c ? [...c.querySelectorAll('a')].map(a => [a.innerText, a.href]) : [],
    last: (() => { const m = [...document.querySelectorAll('.np-msg')]; return m.length && m[m.length - 1].dataset.part === 'run-state-card'; })(),
    wide: document.documentElement.scrollWidth, win: innerWidth}"""


def _shot(page, name, width=1280):
    if SHOTS.name:
        page.screenshot(SHOTS / name, width)


# Waits until the card's scenario is ``scenario``. Returns the card (CARD).
def _until(page, scenario, timeout=40000):
    page.js("await until(() => { const c = document.querySelector('[data-part=run-state-card] [data-part=entry-run-state]');"
            f" return c && c.dataset.scenario === '{scenario}'; }}, {timeout}); return 1", timeout=timeout / 1000 + 20)
    return page.js(CARD)


# Light and dark, desktop and phone: nothing scrolls sideways; a screenshot of each.
def _looks(page, name):
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); await new Promise(r => setTimeout(r, 200)); return 1")
        _shot(page, f"{name}-{theme}.png")
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        got = page.js(CARD)
        assert got["wide"] <= got["win"] + 1, (name, theme, got)
        _shot(page, f"{name}-{theme}-phone.png", 390)
        page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


def _ready(journey, tmp_path, monkeypatch):
    from tests.ui.test_entry_run_ui import _page
    from tests.ui.test_run_finish import _waiting

    monkeypatch.setattr(run_finish, "FIRST_POLL", 0.5)
    monkeypatch.setattr(run_finish, "TICK", 0.2)
    # (Signed in first: once the run's GitHub stand-in is connected, sign-in asks nothing.)
    page = _page(journey, tmp_path)
    w, g = _waiting(tmp_path / "w", monkeypatch, state=journey["state"])
    return w, g, page


# Done, Approve, the pull request open with its checks running, Ready, Merge: one card, changing
# in place, always the last message.
def test_the_finish_card_changes_in_place_from_done_to_merged(journey, tmp_path, monkeypatch):
    w, g, page = _ready(journey, tmp_path, monkeypatch)
    try:
        page.js(f"location.hash = '#entryrun/{w.run_id}'; return 1")
        got = _until(page, "finish-done")
        assert got["text"].startswith("It is done. Everything passed."), got["text"]
        assert "1 file changed (+1 −1)." in got["text"] and "Tests" in got["text"], got["text"]
        assert got["buttons"] == ["Approve", "Ask for changes", "See the change", "⋯"], got
        assert got["primary"] == "Approve" and got["n"] == 1 and got["last"], got
        _looks(page, "done")
        # Reject is in ⋯ (with Explain this); nothing is pressed.
        menu = page.js("document.querySelector('[data-part=rc-more]').click();"
                       " return [...document.querySelectorAll('.rc-menu [role=menuitem]')].filter(b => b.offsetParent).map(b => b.innerText)")
        assert menu == ["Reject", "Explain this"], menu
        _shot(page, "done-menu.png")
        page.js("document.querySelector('[data-part=rc-more]').click(); return 1")
        # See the change opens Changes beside the chat.
        page.js("document.querySelector('[data-part=rc-see-change]').click();"
                " await until(() => document.querySelector('[data-part=ws-side] [data-part=ws-changes]:not([hidden])'), 20000);"
                " document.querySelector('[data-part=ws-close]').click(); return 1")
        # Ask for changes asks what to change, in the card.
        page.js("document.querySelector('[data-part=rc-ask-changes]').click(); return 1")
        assert page.js("return !!document.querySelector('[data-part=entry-run-note]').offsetParent")
        assert not g["fake"].pulls
        # Approve: the pull request opens, ready for review; GitHub's checks start on it.
        checks = [{"name": "ci / test", "status": "in_progress"},
                  {"name": "ci / lint", "status": "completed", "conclusion": "success"}]
        g["fake"].check_runs = _EveryCommit(checks)
        # (A key stood in what was asked: it is not in the pull request, and the card says so.)
        asked = w.run_dir / "host" / "run.json"
        asked.write_text(json.dumps({**json.loads(asked.read_text()), "goal": "Greet with ghp_" + "aB3d" * 9}), encoding="utf-8")
        page.js("document.querySelector('[data-part=rc-approve]').click(); return 1")
        got = _until(page, "finish-open")
        (pr,) = g["fake"].pulls
        assert not pr["draft"] and "aB3d" not in json.dumps(pr), pr
        assert "looked like a secret, so Haskap left it out." in got["text"], got["text"]
        assert got["text"].startswith("Pull request #1 is open. GitHub’s checks are running."), got["text"]
        assert "I’ll say here when they finish. You don’t need to stay on this page." in got["text"]
        assert ["#1 on GitHub", "https://github.test/acme/widgets/pull/1"] in got["links"], got
        assert got["n"] == 1 and got["last"], got
        final = publish.journal(w.run_dir)[-1]["head_sha"]
        page.js("await until(() => /1 of 2 checks done · nothing has failed/.test(document.querySelector('[data-part=rc-pr-checks]').innerText), 40000); return 1", timeout=60)
        _looks(page, "approved")
        checks[0].update(status="completed", conclusion="success")
        got = _until(page, "finish-ready")
        assert got["text"].startswith("#1 is ready to merge."), got["text"]
        assert "All 2 of GitHub’s checks passed. No one has asked for changes." in got["text"]
        assert got["primary"] == "Merge" and got["n"] == 1 and got["last"], got
        _looks(page, "ready")
        # How to merge it (the repository allows all three) and the message, folded under its
        # title; what the method does is said under the button.
        ui = page.js("const q = s => document.querySelector(s);"
                     " return {opts: [...q('[data-part=rc-merge-method]').options].map(o => o.text),"
                     " chosen: q('[data-part=rc-merge-method]').value, says: q('[data-part=rc-merge-says]').innerText,"
                     " summary: q('[data-part=rc-merge-message] summary').innerText.replace(/\\s+/g, ' '), open: q('[data-part=rc-merge-message]').open,"
                     " tall: q('[data-part=rc-merge-message] summary').offsetHeight, hover: q('[data-part=rc-merge-message] summary b').title}")
        assert ui["opts"] == ["Create a merge commit", "Squash and merge", "Rebase and merge"], ui
        assert ui["chosen"] == "merge" and "merge commit" in ui["says"] and not ui["open"], ui
        assert ui["summary"].startswith("Commit message ") and ui["summary"].endswith("(#1)"), ui
        assert ui["tall"] < 30 and ui["hover"].endswith("(#1)"), ui
        # Squash, the message opened and its title changed; the card drawn again keeps both.
        page.js("const q = s => document.querySelector(s);"
                " const sel = q('[data-part=rc-merge-method]'); sel.value = 'squash'; sel.dispatchEvent(new Event('change'));"
                " q('[data-part=rc-merge-message] summary').click();"
                " const t = q('[data-part=rc-merge-title]'); t.value = 'Greet properly (#1)'; t.dispatchEvent(new Event('input'));"
                " return 1")
        _shot(page, "ready-message.png")
        _shot(page, "ready-message-phone.png", 390)
        # Rebase: no message (each commit keeps its own).
        hidden = page.js("const sel = document.querySelector('[data-part=rc-merge-method]'); sel.value = 'rebase'; sel.dispatchEvent(new Event('change'));"
                         " const h = document.querySelector('[data-part=rc-merge-message]').hidden;"
                         " sel.value = 'squash'; sel.dispatchEvent(new Event('change')); return h")
        assert hidden is True
        assert not g["fake"].merges
        page.js("document.querySelector('[data-part=rc-merge]').click(); return 1")
        got = _until(page, "finish-merged")
        assert got["text"].startswith("Merged #1."), got["text"]
        (m,) = g["fake"].merges
        assert m["head"] == final and m["method"] == "squash" and m["title"] == "Greet properly (#1)", m
        assert "app.py" in m["message"], m
        _shot(page, "merged-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


# What GitHub says, whole on the card: a comment on a line while it can be merged (said above the
# message, Fix it beside Merge), a review asking for changes by its first comment on a line when
# it has no words of its own, and every check that failed.
def test_comments_and_every_failed_check_on_the_card(journey, tmp_path, monkeypatch):
    import time

    from tests.ui.test_run_finish import _thread

    w, g, page = _ready(journey, tmp_path, monkeypatch)
    st, rid, fake = g["state"], w.run_id, g["fake"]
    try:
        page.js(f"location.hash = '#entryrun/{rid}'; return 1")
        _until(page, "finish-done")
        runs = [{"name": "ci / test", "status": "completed", "conclusion": "success"},
                {"name": "ci / lint", "status": "completed", "conclusion": "success"}]
        fake.check_runs = _EveryCommit(runs)
        page.js("document.querySelector('[data-part=rc-approve]').click(); return 1")
        _until(page, "finish-ready")
        fake.review_threads[1] = [_thread("T1", "Should this read the greeting from config.toml?")]
        run_finish.poll(st, rid, now=time.time())
        page.js("await until(() => document.querySelector('[data-part=rc-open-comments]'), 20000); return 1", timeout=40)
        got = page.js(CARD)
        assert got["scenario"] == "finish-ready", got
        assert ("maria left a comment: app.py, line 2: “Should this read the greeting from "
                "config.toml?”") in got["text"], got["text"]
        assert got["buttons"][:2] == ["Merge", "Fix it"] and got["primary"] == "Merge", got
        _looks(page, "ready-comment")
        fake.review_threads[1].append(_thread("T2", "And a docstring, please.", line=1))
        fake.reviews[1] = [{"user": {"login": "maria"}, "state": "CHANGES_REQUESTED", "body": "",
                            "html_url": "https://github.test/acme/widgets/pull/1#review-3"}]
        run_finish.poll(st, rid, now=time.time())
        got = _until(page, "finish-changes")
        assert got["text"].startswith("maria asked for changes on #1: app.py, line 2: “Should this "
                                      "read the greeting from config.toml?” (and 1 more comment)"), got["text"]
        _looks(page, "changes-comments")
        fake.reviews[1], fake.review_threads[1] = [], []
        runs[0].update(conclusion="failure", output={"title": "2 tests failed"})
        runs[1].update(conclusion="failure", output={"title": "a line is too long in app.py"})
        run_finish.poll(st, rid, now=time.time())
        got = _until(page, "finish-failed")
        assert got["text"].startswith("#1 failed 2 checks: ci / test (2 tests failed) and ci / lint "
                                      "(a line is too long in app.py)."), got["text"]
        _looks(page, "failed-two")
        assert not page.errors, page.errors
    finally:
        page.close()


# A failing check: "#1 failed one check: ci / lint" with Fix it and Show me (its log); Fix it
# starts a round that names the pull request it pushes to.
def test_fix_it_on_a_failed_check(journey, tmp_path, monkeypatch):
    from tests.ui.test_run_finish import _open

    w, g, page = _ready(journey, tmp_path, monkeypatch)
    try:
        _open(w, g)
        final = publish.journal(w.run_dir)[-1]["head_sha"]
        g["fake"].check_runs[final] = [
            {"name": "ci / lint", "status": "completed", "conclusion": "failure",
             "details_url": "https://github.test/acme/widgets/runs/7",
             "output": {"title": "a line is too long in app.py", "summary": "E501"}}]
        page.js(f"location.hash = '#entryrun/{w.run_id}'; return 1")
        got = _until(page, "finish-failed")
        assert got["text"].startswith("#1 failed one check: ci / lint (a line is too long in app.py)."), got["text"]
        assert "“Fix it” runs a small round 2 and pushes to the same pull request." in got["text"]
        assert got["buttons"] == ["Fix it", "Show me"] and got["primary"] == "Fix it", got
        assert page.js("return document.querySelector('[data-part=rc-show-me]').dataset.url") \
            == "https://github.test/acme/widgets/runs/7"
        _looks(page, "failed")
        page.js("document.querySelector('[data-part=rc-fix]').click();"
                " await until(() => location.hash !== '#entryrun/" + w.run_id + "', 20000); return 1")
        argv = g["seen"][-1]
        follow = json.loads(argv[argv.index("--follow-up") + 1])
        assert follow["number"] == 1 and follow["head_sha"] == final
        # A run with no conversation: the round opens on a page of its own; its first run's card
        # says the pull request is being fixed there.
        new = argv[argv.index("--run-id") + 1]
        assert page.js("return location.hash") == "#entryrun/" + new
        page.js(f"location.hash = '#entryrun/{w.run_id}'; return 1")
        got = _until(page, "finish-fixing")
        assert got["text"].startswith("Fixing #1 in a new round."), got["text"]
        assert "Open the round" in got["buttons"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# While another page is open, a pull request that becomes ready, then one that fails a check,
# says so in the corner; Settings has "When you approve, open a pull request", on.
def test_corner_toasts_for_the_pull_request(journey, tmp_path, monkeypatch):
    from tests.ui.test_run_finish import _open

    w, g, page = _ready(journey, tmp_path, monkeypatch)
    try:
        _open(w, g)
        final = publish.journal(w.run_dir)[-1]["head_sha"]
        g["fake"].check_runs[final] = [{"name": "ci", "status": "in_progress"}]
        page.js("location.hash = '#settings/machines';"
                " await until(() => document.getElementById('finish-open-pr'), 20000); return 1")
        assert page.js("return document.getElementById('finish-open-pr').getAttribute('aria-checked')") == "true"
        row = page.js("return document.querySelector('[data-part=finish-settings]').innerText")
        assert row.startswith("When you approve, open a pull request"), row
        # The sidebar's first read says nothing; then the checks pass.
        # (Asked for, not waited for: a page nobody uses reads its notifications every 10 s, and
        # what changes is said only against an earlier read.)
        page.js("await loadSidebar(); await new Promise(r => setTimeout(r, 1500)); await loadSidebar();"
                " await notifPoll(true); return 1")
        g["fake"].check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        page.js("await until(async () => { await loadSidebar(); return [...document.querySelectorAll('[data-part=pr-toast]')]"
                ".some(t => /#1 is ready to merge/.test(t.innerText)); }, 40000); return 1", timeout=60)
        _shot(page, "toast-ready-light.png")
        g["fake"].check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "failure"}]
        page.js("await until(async () => { await loadSidebar(); return [...document.querySelectorAll('[data-part=pr-toast]')]"
                ".some(t => /#1 failed a check/.test(t.innerText)); }, 60000); return 1", timeout=80)
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); await new Promise(r => setTimeout(r, 200)); return 1")
        _shot(page, "toast-failed-dark.png")
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        _shot(page, "toast-failed-dark-phone.png", 390)
        # Clicking it opens the run.
        page.js("document.querySelector('[data-part=pr-toast]').click();"
                f" await until(() => location.hash === '#entryrun/{w.run_id}', 10000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
