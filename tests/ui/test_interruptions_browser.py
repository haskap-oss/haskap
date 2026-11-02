# tests/ui/test_interruptions_browser.py
# Purpose: Checks accessible question, approval and notice cards and Needs-attention state in Chrome.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.record import interruptions
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


def test_question_approval_and_notice_cards_work_on_phone(journey, tmp_path):
    run_dir = journey["state"].runs_root / "interruption-ui"
    question = interruptions.request(run_dir, agent="builder-a", conversation_id="c1",
                                     question="Keep the interface?", options=["yes", "no"], request_id="ask-1")
    approval = interruptions.request(run_dir, agent="builder-b", conversation_id="c2",
                                     question="Use VM1 for 40 minutes?", kind="approval",
                                     approval_kind="network", details={"machine": "VM1"}, request_id="approval-1")
    notice = interruptions.notify(run_dir, agent="builder-a", conversation_id="c1",
                                  text="Two decisions are waiting", level="important", request_id="notice-1")
    (run_dir / "audit.jsonl").write_text('{"event": "run_start"}\n', encoding="utf-8")
    page = _page(journey, tmp_path)
    try:
        page.size(390, 844)
        got = page.js("""const panel = document.createElement('div'); document.getElementById('chat').append(panel);
          interruptionPanel({run_id: 'interruption-ui'}, panel);
          await until(() => panel.querySelectorAll('.interruption-card').length === 3, 10000);
          const initial = panel.innerText;
          const row = runItem({run_id: 'interruption-ui', status: 'blocked_external', live: false,
            state: 'stopped', phase: {phase: 'record', action: ''}, publication: {}, started: '',
            question: {question: 'Keep the interface?'},
            approval_request: {question: 'Use VM1 for 40 minutes?'},
            notices: [{id: 'notice-1', level: 'important'}]});
          const noticeOnly = runItem({run_id: 'interruption-ui', status: 'running', live: true,
            state: 'working', phase: {phase: 'working', action: ''}, publication: {}, started: '',
            notices: [{id: 'notice-1', level: 'important'}]});
          panel.querySelector('textarea').value = 'yes';
          [...panel.querySelectorAll('button')].find(b => b.textContent === 'Answer and continue').click();
          await until(() => panel.querySelectorAll('.interruption-card').length === 2, 5000);
          [...panel.querySelectorAll('button')].find(b => b.textContent === 'Approve').click();
          await until(() => panel.querySelectorAll('.interruption-card').length === 1, 5000);
          [...panel.querySelectorAll('button')].find(b => b.textContent === 'Acknowledge').click();
          await until(() => ![...panel.querySelectorAll('button')].some(b => b.textContent === 'Acknowledge'), 5000);
          return {initial, needs: row.needs, noticeNeeds: noticeOnly.needs,
                  overflow: document.documentElement.scrollWidth > innerWidth};""")
        assert "Keep the interface?" in got["initial"] and "Use VM1 for 40 minutes?" in got["initial"]
        assert "Two decisions are waiting" in got["initial"]
        assert got["needs"] is True and got["noticeNeeds"] is True and got["overflow"] is False
        rows = interruptions.history(run_dir)
        assert [r["action"] for r in rows if r["event"] == "person_decision"] == ["answered", "approved"]
        assert [r["request_id"] for r in rows if r["event"] == "person_decision"] == [question["id"], approval["id"]]
        assert any(r["event"] == "person_notice_ack" and r["request_id"] == notice["id"] for r in rows)
        assert page.errors == []
    finally:
        page.close()
