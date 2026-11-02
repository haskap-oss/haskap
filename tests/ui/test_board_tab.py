# tests/ui/test_board_tab.py
# Purpose: Checks the Board tab lists recorded posts and submits a person's typed post.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.record import board
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_board_tab_lists_posts_and_submits_person_note(journey, tmp_path):
    run_dir = journey["state"].runs_root / "board-ui"
    board.post(run_dir, author="builder-a", step="build", kind="decision",
               text="Use the simpler interface", request_id="board-ui-seed")
    (run_dir / "audit.jsonl").write_text(
        '{"event": "run_start", "effective_agent_settings": '
        '{"builder-a": {"communication": "board"}, "security-reviewer": {"communication": "blind"}}}\n',
        encoding="utf-8")
    page = _page(journey, tmp_path)
    try:
        page.size(390, 844)
        got = page.js("""const panel = document.createElement('div'); document.getElementById('chat').append(panel);
          boardPanel({run_id: 'board-ui'}, panel);
          await until(() => panel.querySelector('.board-post'), 10000);
          panel.querySelector('#board-note').value = 'Share the measured result';
          panel.querySelector('form').dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
          await until(() => panel.querySelectorAll('.board-post').length === 2, 5000);
          return {text: panel.innerText, selects: panel.querySelectorAll('select').length,
                  overflow: document.documentElement.scrollWidth > innerWidth};""")
        assert "Use the simpler interface" in got["text"]
        assert "Share the measured result" in got["text"]
        assert "Reviewers are blind: they never see this board." in got["text"]
        assert got["selects"] == 0
        posts = board.listing(run_dir)
        assert [p["text"] for p in posts] == ["Use the simpler interface", "Share the measured result"]
        assert posts[1]["kind"] == "note" and posts[1]["step"] == "person"
        assert got["overflow"] is False
        assert page.errors == []
    finally:
        page.close()
