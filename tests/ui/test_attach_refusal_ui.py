# tests/ui/test_attach_refusal_ui.py
# Purpose: Checks that a file Haskap cannot read is refused when it is attached, in the page, with one sentence that says what is supported.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Through the real page on the stand-ins (tests/support/standin.py), at desktop (1440x900) and
# phone (390x844) size. A file whose name Haskap does not read is refused in the page before it
# is uploaded; a file whose name looks supported but whose bytes are not is refused by the
# server, and the page shows the server's sentence. Neither is attached. A supported file is
# attached. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import phone_layout
from tests.support.shots import shots_folder
from tests.ui.test_ui_conversation import _signed_in

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("attach-refusal")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}

# Attaches one file (name, bytes) through the file input as a person's choice does, then
# returns the note under the box once it says something other than uploading, and the
# attached files' names.
ATTACH = """
    const [name, bytes] = %s;
    const n = document.getElementById('box-note'); n.textContent = ''; delete n.dataset.part;
    const dt = new DataTransfer(); dt.items.add(new File([new Uint8Array(bytes)], name));
    const i = document.getElementById('file'); i.files = dt.files; i.dispatchEvent(new Event('change'));
    await until(() => n.dataset.part === 'attach-refused' || document.querySelector('#files .fname'), 30000);
    return {note: n.textContent, files: [...document.querySelectorAll('#files .fname')].map(x => x.textContent)};"""


# An .exe is refused in the page with the sentence (nothing uploaded or attached); an MP3
# named .png is refused by the server with its sentence; a Markdown file is attached.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_an_unsupported_file_is_refused_in_the_page_with_the_sentence(journey, tmp_path, size):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        _signed_in(page, journey)
        page.js("await until(() => document.getElementById('attach')); return 1")
        exe = page.js(ATTACH % '["tool.exe", [77, 90, 144, 0]]')
        assert exe["note"].startswith("tool.exe cannot be attached: Haskap reads pictures (.png, "
                                      ".jpg, .webp, .gif), PDF, Word"), exe
        assert "up to 20 MB a file and 5 files a message" in exe["note"] and exe["files"] == []
        if size == "phone":
            phone_layout.assert_fits(page, "an attachment refused", ("#box-note", "#attach"))
        if SHOTS.name:
            page.shot(SHOTS / f"attach-refused-{size}.png")
        mp3 = page.js(ATTACH % '["song.png", [73, 68, 51, 3, 0, 0, 0, 0, 0, 0]]')
        assert mp3["note"].startswith("song.png cannot be attached: Haskap reads"), mp3
        assert mp3["files"] == []
        md = page.js(ATTACH % '["notes.md", [35, 32, 78, 111, 116, 101, 115, 10]]')
        assert md["files"] == ["notes.md"] and not md["note"].startswith("notes.md"), md
        # (An attached file is read in the background, as the page says ("Reading…"): waited for,
        # as a person waits to send, so no reader is still running when the page closes.)
        page.js("await until(() => fileRecs.size && [...fileRecs.values()].every(r => r.state !== 'processing'),"
                " 30000); return 1", timeout=40)
        accept = page.js("return document.getElementById('file').accept")
        assert ".docx" in accept and ".sqlite" in accept and ".exe" not in accept
        assert page.errors == [], page.errors
    finally:
        page.quit()
