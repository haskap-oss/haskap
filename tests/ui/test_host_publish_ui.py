# tests/ui/test_host_publish_ui.py
# Purpose: Checks in a real Chrome the host run page's publishing (page/entry_run.js, Publish
#   to GitHub) for a run whose change was approved, against the local GitHub stand-in
#   (nothing reaches a real remote): the pull request's title and description are drafted
#   from the run's records and editable; nothing is sent until a step is pressed and
#   confirmed; Open the pull request pushes the branch and opens it as a draft; Mark ready
#   for review; "Can it be merged?" lists every precondition; Merge merges it; the run's
#   events say each step; nothing scrolls sideways on a phone.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.github import auth
from harness.runtime import confine
from tests.host.test_host_jail import _bwrap_works
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.github_world import TOKEN

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(not _bwrap_works(), reason="no sandbox for the host run"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_publish_an_approved_change_from_its_run_page(journey, tmp_path, monkeypatch):
    from tests.host.test_publish import _world
    from tests.ui.test_entry_run_ui import _page

    w, g = _world(tmp_path / "w", monkeypatch)
    state = journey["state"]
    state.host_runs_root = w.root
    monkeypatch.setattr(state, "github_git", g["git_base"], raising=False)
    monkeypatch.setattr(state, "_client", lambda: g["client"])
    page = _page(journey, tmp_path)
    # GitHub connected once signed in (the sign-in page asks first otherwise).
    monkeypatch.setattr(auth, "load_token", lambda: (TOKEN, "file"))
    try:
        page.js(f"location.hash = '#entryrun/{w.run_id}';"
                " await until(() => document.querySelector('[data-publish=open_pr]'), 20000);"
                " return 1")
        got = page.js("""const b = document.querySelector('[data-part=entry-run-publish]');
            return {text: b.innerText, title: b.querySelector('[data-part=entry-run-publish-title]').value,
              body: b.querySelector('[data-part=entry-run-publish-body]').value,
              draft: b.querySelector('[data-part=entry-run-publish-draft]').checked}""")
        assert "Publish to GitHub" in got["text"] and "acme/widgets" in got["text"]
        assert "## What was asked" in got["body"] and "## Cost" in got["body"]
        assert got["title"] and got["draft"]
        assert "gate" not in got["text"].lower()
        # Not confirmed: nothing is sent.
        page.js("window.confirm = () => false;"
                " document.querySelector('[data-publish=open_pr]').click(); return 1")
        assert not g["fake"].pulls
        assert not any(m != "GET" for m, _path in g["fake"].calls)
        assert not (g["bare"] / "refs" / "heads" / "haskap").exists()
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        page.size(1280, 900)
        page.js("window.confirm = () => true;"
                " document.querySelector('[data-part=entry-run-publish-title]').value = 'Fix greet';"
                " document.querySelector('[data-publish=open_pr]').click();"
                " await until(() => document.querySelector('[data-publish=mark_ready]'), 30000);"
                " return 1")
        (pr,) = g["fake"].pulls
        assert pr["title"] == "Fix greet" and pr["draft"] and "## Who did the work" in pr["body"]
        page.js("document.querySelector('[data-publish=mark_ready]').click();"
                " await until(() => document.querySelector('[data-publish=preconditions]'), 30000);"
                " return 1")
        assert g["fake"].marked_ready == [1]
        page.js("document.querySelector('[data-part=entry-run-publish-method]').value = 'squash';"
                " document.querySelector('[data-publish=preconditions]').click();"
                " await until(() => document.querySelectorAll('[data-part=entry-run-publish-preconditions] li').length > 3"
                "   && !document.querySelector('[data-publish=merge]').disabled, 30000); return 1")
        rows = page.js("return [...document.querySelectorAll('[data-part=entry-run-publish-preconditions] li')]"
                       ".map(l => l.dataset.ok)")
        assert rows and all(r == "true" for r in rows), rows
        page.js("document.querySelector('[data-publish=merge]').click();"
                " await until(() => /merged/.test(document.querySelector('[data-part=entry-run-publish]').innerText)"
                "   && !document.querySelector('[data-publish=merge]'), 30000); return 1")
        (merge,) = g["fake"].merges
        assert merge["method"] == "squash"
        events = page.js("return [...document.querySelectorAll('[data-part=entry-run-events] li')]"
                         ".map(l => l.innerText).join('\\n')")
        assert "You opened pull request #1" in events and "You merged pull request #1" in events
        assert not page.errors, page.errors
    finally:
        page.close()
