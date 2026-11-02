# tests/ui/test_plan_options_ui.py
# Purpose: Checks the accessible plan-option picker and its trade-off presentation in real Chrome.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.ui.test_workflow_pages import _page


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
@pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
def test_plan_options_present_tradeoffs_and_choice(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        assert page.js("return typeof planOptionsView") == "function"
        got = page.js("""
          const optionRows = JSON.parse('__OPTIONS__');
          const chosen = [];
          const pickerCurrent = {view: () => ({setup: {recommendation: {options: optionRows}}, params: {chosen_plan_option: 0}}),
            chooseOption: i => chosen.push(i)};
          const box = planOptionsView(pickerCurrent); document.body.append(box);
          const second = box.querySelectorAll('input')[1];
          second.checked = true; second.dispatchEvent(new Event('change', {bubbles: true}));
          return {labels: [...box.querySelectorAll('.plan-option')].map(x => x.innerText),
            checked: [...box.querySelectorAll('input')].map(x => [x.value, x.checked, x.disabled]), chosen};
        """.replace("__OPTIONS__", json.dumps([
            {"title": "Low budget", "when": "Choose a small fix.", "recommended": True,
             "estimate": {"expected": 7}, "giveups": [], "affordable": True, "reason": "Recommended",
             "time_estimated": False, "plan": {"stack": ["implement"]}},
            {"title": "Highest quality", "when": "Choose full evidence.", "recommended": False,
             "estimate": {"expected": 15}, "giveups": ["one builder"], "affordable": True, "reason": "",
             "time_estimated": False, "plan": {"stack": ["evidence-research"]}},
            {"title": "Too large", "when": "Not affordable.", "recommended": False,
             "estimate": {"expected": 30}, "giveups": ["more requests"], "affordable": False,
             "reason": "Above the requested cap", "time_estimated": False,
             "plan": {"stack": ["long-horizon"]}},
        ])))
        assert len(got["labels"]) == 3
        assert "Low budget" in got["labels"][0] and "Recommended" in got["labels"][0]
        assert "about 7 requests" in got["labels"][0] and "Time isn’t estimated" in got["labels"][0]
        assert "Gives up: one builder" in got["labels"][1]
        assert "Above the requested cap" in got["labels"][2]
        assert [row[2] for row in got["checked"]] == [False, False, True]
        assert got["chosen"] == [1]
        assert not page.errors, page.errors
    finally:
        page.close()
