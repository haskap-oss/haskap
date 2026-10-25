# tests/subscriptions/test_plan_probe.py
# Purpose: Checks scripts/plan_probe.py, the image probe: a code and a coloured shape
#   that exist only as pixels, fetched by the model with Haskap's closer-view tool and
#   compared mechanically.
# Used by: pytest (scripts/run_tests.py collects it).
# The rehearsal runs scripts/plan_probe.py --stand-in, the same code as --start (the
# browser sandbox, the pinned Codex runtime in its own sandbox, the MCP bridge, Haskap's
# tool server), with OpenAI as a local stand-in that cannot read pictures and is handed
# the answer out of band. So it shows the transport and the comparison, not that a model
# reads.

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import sandbox
from tests.support.browser import CHROME
from tests.support.plan_standin import needs_codex, needs_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import plan_probe

CAN, WHY = sandbox.available()


# Parses the JSON report the script prints last (from the final line that is "{").
def _report(out: str) -> dict:
    return json.loads(out[out.rfind("\n{\n"):])


# Checks that the stand-in rehearsal exits 0 and that each numbered report question
# (tool invoked, executed through the boundary, image in the next request, answer
# extracted) is answered yes from its own evidence, without using the planted key.
@pytest.mark.browser
@pytest.mark.toolchain
@needs_codex()
@needs_playwright()
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_the_probe_rehearsed_answers_each_question_from_its_own_evidence():
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_API_KEY")}
    env.update(HOME=str(Path.home()), OPENAI_API_KEY="sk-must-not-be-used", PYTHONUNBUFFERED="1")
    proc = subprocess.run([sys.executable, "scripts/plan_probe.py", "--stand-in"], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=600, check=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    rep = _report(proc.stdout)
    assert rep["mode"] == "stand-in (no OpenAI)"
    called = rep["1_model_invoked_the_tool"]
    assert called["result"] == "yes" and called["calls"][0]["tool"] == "haskap_closer_view"
    assert called["calls"][0]["server"] == "haskap"
    run = rep["2_haskap_executed_it_through_the_intended_boundary"]
    assert run["result"] == "yes" and run["runtime_sandbox"] == "bwrap"
    assert run["mcp_servers_the_runtime_started"] == {"haskap": "ready"}
    ids = [c["call_id"] for c in called["calls"]]
    assert run["runtime_call_ids_served_by_haskap"] == ids == run["trace_spans_with_runtime_call_ids"]
    assert run["path_guard_records"] >= 1 and run["closer_views_made"]
    got = rep["3_the_image_reached_the_next_request"]
    assert got["result"] == "yes" and got["requests_after_the_tool_call"] >= 1
    sent = rep["stand_in"]
    assert sent["images_in_the_first_request"] == 0, "the opening message carries no image"
    assert sent["the_returned_image_is_in_the_next_request"]
    assert got["same_image_in_the_runtime_record"] == sent["tool_result_images_in_later_requests"]
    assert sent["answers_in_any_request_text"] == [] and rep["leak_check"]["answers_found_in"] == []
    read = rep["4_the_model_extracted_the_image_only_information"]
    assert read["result"] == "correct" and read["commitment_matches"] is True
    assert rep["plan_usage"]["requests"] <= 4 and rep["limits_and_billing"]["api_requests"] == 0
    assert "OPENAI_API_KEY" in proc.stdout, "the key in the environment was named as removed"
    assert "sk-must-not-be-used" not in proc.stdout + proc.stderr


# Checks over 12 seeds that the expected answers appear in no text the model is given
# and that the private expected file is mode 0600.
def test_the_answers_exist_only_as_pixels(tmp_path):
    texts = plan_probe.supplied_texts()
    for seed in range(12):
        where = tmp_path / f"f{seed}"
        fx = plan_probe.make_fixture(where, rng=random.Random(seed))
        exp = plan_probe.expected_of(where)
        assert fx["leaks"] == [] and plan_probe.leaks(exp, texts) == []
        page = (where / "app" / "index.html").read_text()
        assert exp["code"] not in page and exp["shape"] not in page and exp["colour"] not in page
        assert sorted(p.name for p in (where / "app").iterdir()) == ["index.html", "panel.png"]
        assert 'alt=""' in page, "no accessible text names the picture"
        assert oct((where / "private" / "expected.json").stat().st_mode & 0o777) == "0o600"
        assert fx["commitment"] == plan_probe.commitment(exp, exp["salt"])
    # Nothing the model is offered lists the possible answers.
    for name in ("circle", "square", "triangle", "red", "green", "blue", "orange", "purple"):
        assert name not in plan_probe.message("S1", (960, 400)).lower().split()


# Checks that the leak finder reports a code, colour synonym or shape word in any text.
def test_a_planted_answer_is_found():
    exp = {"code": "AC3D4E", "shape": "triangle", "colour": "purple"}
    assert plan_probe.leaks(exp, {"message": "the code is ac3d4e"}) == ["the code is in message"]
    assert plan_probe.leaks(exp, {"tool": "a violet thing"}) == ["the colour (violet) is in tool"]
    assert plan_probe.leaks(exp, {"page": "triangular"}) == ["the shape (triangular) is in page"]
    assert plan_probe.leaks(exp, {"x": "nothing here"}) == []


# Checks that the comparison accepts loose spellings and synonyms per field and rejects
# wrong or hedged values.
@pytest.mark.parametrize("line,ok", [
    ("code=AC3D4E; shape=circle; colour=red", {"code": True, "shape": True, "colour": True}),
    ("code=ac3d4e; shape=a filled disc; color=Red", {"code": True, "shape": True, "colour": True}),
    ("code=A C 3 D 4 E; shape=round dot; colour=bright red", {"code": True, "shape": True, "colour": True}),
    ("code=AC3D4F; shape=circle; colour=red", {"code": False, "shape": True, "colour": True}),
    ("code=AC3D4E; shape=square; colour=red", {"code": True, "shape": False, "colour": True}),
    ("code=AC3D4E; shape=circle; colour=red or orange", {"code": True, "shape": True, "colour": False}),
    ("code=unseen; shape=unseen; colour=unseen", {"code": False, "shape": False, "colour": False}),
    ("I could not see an image.", {"code": False, "shape": False, "colour": False}),
])
def test_the_answer_is_compared_field_by_field(line, ok):
    got = plan_probe.compare({"code": "AC3D4E", "shape": "circle", "colour": "red"}, line)
    assert {k: got[k] for k in ok} == ok and got["all"] is all(ok.values())
