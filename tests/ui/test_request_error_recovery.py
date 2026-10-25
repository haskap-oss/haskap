# tests/ui/test_request_error_recovery.py
# Purpose: Checks in Chrome that an attached Word file is named "Word document" (not "source"), and that a request that fails leaves its control usable.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through the real page on the stand-ins (the journey fixture of tests/conftest.py). The page is
# served as index.html with each page/*.js added after it, so the two share one scope: a Word
# attachment must take the attachment word, not the diff-file classifier's "source". A GitHub
# connect whose request cannot reach the server must leave the button on "Connect" (not stuck on
# "checking..."), keep the pasted token to try again, and say what went wrong. HASKAP_TEST_SHOTS
# names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("request-errors")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}


# A Word attachment's line reads "Word document", the attachment word, not "source": the diff
# page's file classifier (page/changes.js) no longer wins the shared global name over the
# attachment classifier (index.html).
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_an_attached_word_file_is_named_a_word_document(journey, tmp_path, size):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        _signed_in(page, journey)
        page.js("await until(() => document.getElementById('attach') && typeof drawFiles === 'function'); return 1")
        got = page.js(
            "fileRecs.set('fix2-docx', {id: 'fix2-docx', name: 'spec.docx', kind: 'document', format: 'docx', state: 'done'});"
            " const where = whereNow(); setDraftFiles(where, ['fix2-docx'], []); drawFiles();"
            " const row = document.querySelector('#files .file');"
            " return {name: ((row && row.querySelector('.fname')) || {}).textContent,"
            "         state: ((row && row.querySelector('.fstate')) || {}).textContent};")
        assert got["name"] == "spec.docx", got
        assert got["state"].startswith("Word document"), got
        assert "source" not in got["state"], got
        if SHOTS.name:
            page.shot(SHOTS / f"word-document-label-{size}.png")
    finally:
        page.quit()


# A GitHub connect whose request never reaches the server (the network drops) restores the
# button to "Connect", keeps the pasted token so it can be tried again, and shows the problem.
def test_github_connect_recovers_when_the_request_cannot_be_sent(journey, tmp_path):
    from tests.journeys.test_ui_journey import CONNECT_GITHUB
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        signin.open_signed_in(page, journey)
        page.js(CONNECT_GITHUB)
        got = page.js(
            "const inp = document.querySelector('input[type=password]');"
            " const go = document.querySelector('[data-part=github-connect]');"
            " inp.value = 'github_pat_fix2probe';"
            " const orig = window.fetch; window.fetch = () => Promise.reject(new TypeError('connection refused'));"
            " go.click();"
            " await until(() => go.textContent === 'Connect' && !go.disabled, 15000);"
            " window.fetch = orig; document.querySelectorAll('.demo-banner.offline').forEach(b => b.remove());"
            " const box = document.querySelector('[role=dialog] [data-part=error-box]');"
            " return {text: go.textContent, disabled: go.disabled, token: inp.value,"
            "         err: box ? box.textContent : ''};")
        assert got["text"] == "Connect" and got["disabled"] is False, got
        assert got["token"] == "github_pat_fix2probe", got
        assert got["err"].startswith("Could not reach Haskap"), got
        if SHOTS.name:
            page.shot(SHOTS / "github-connect-failed-desktop.png")
    finally:
        page.quit()
