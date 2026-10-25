# tests/subscriptions/test_plan_check.py
# Purpose: Checks scripts/plan_check.py rehearsed against local stand-ins of OpenAI, and
#   that its real check refuses to start in a stand-in-only process.
# Used by: pytest (scripts/run_tests.py collects it).
# scripts/plan_check.py --stand-in runs the same code as --start: the browser sandbox
# takes the screenshots, and the pinned Codex runtime runs the visual inspector with
# Haskap's closer-view tool, on the subscription only, under the request bound and with
# no retry. OpenAI is a local stand-in here, so a pass shows the check works, not that
# OpenAI accepted anything.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import sandbox
from tests.support.browser import CHROME
from tests.support.plan_standin import needs_codex, needs_playwright

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.browser, pytest.mark.toolchain,
              needs_codex(), pytest.mark.skipif(CHROME is None, reason="no headless Chrome"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]


# Parses the JSON report the script prints last (from the final line that is "{").
def _report(out: str) -> dict:
    return json.loads(out[out.rfind("\n{\n"):])


# Checks that the stand-in rehearsal exits 0 and reports authentication, model, images,
# one tool round trip, task, billing, API keys and request count separately, without
# using or printing the planted OPENAI_API_KEY.
@needs_playwright()
def test_the_check_rehearsed_records_each_question_separately(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_API_KEY")}
    env.update(HOME=str(Path.home()), OPENAI_API_KEY="sk-must-not-be-used", PYTHONUNBUFFERED="1")
    proc = subprocess.run([sys.executable, "scripts/plan_check.py", "--stand-in", "--max-requests", "4"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=600,
                          check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    rep = _report(proc.stdout)
    assert rep["mode"].startswith("stand-in")
    assert rep["authentication"]["result"] == "worked"
    assert rep["model_accepted"]["result"] == "accepted"
    assert rep["tools_and_images"]["images_in_opening_message"] >= 1
    assert rep["tools_and_images"]["tool_calls"] == rep["tools_and_images"]["tool_results_returned"] == 1
    assert rep["task"]["result"] == "completed"
    assert rep["limits_and_billing"]["billing_transitions"] == []
    assert rep["limits_and_billing"]["api_keys_loaded"] is False
    assert rep["plan_usage"]["requests"] <= 4
    assert "removed from this process: OPENAI_API_KEY" in proc.stdout
    assert "sk-must-not-be-used" not in proc.stdout + proc.stderr


# Checks that --start exits 2 with an explanation when HASKAP_LOCAL_ONLY is set.
def test_the_real_check_refuses_inside_a_stand_in_process(tmp_path):
    env = {**os.environ, "HASKAP_LOCAL_ONLY": "1"}
    proc = subprocess.run([sys.executable, "scripts/plan_check.py", "--start"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 2 and "only reaches local stand-ins" in proc.stderr
