# tests/delegation/test_glm_delegation_scenario.py
# Purpose: Checks that the scripted GLM Coding Plan delegation scenario
#   (tests/support/glm_delegation_scenario.py) leaves run records the page can read:
#   each helper with the route, model and billing it ran on, under the lead that asked,
#   and the checkpoint.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The same scenario module produces the records for screenshots of the page.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, sandbox
from harness.ui import reader
from tests.support import glm_coding_fixture
from tests.support.glm_delegation_scenario import run_scenario

needs_shell = pytest.mark.skipif(not sandbox.available()[0] or confine.abi() < 6,
                                 reason="the confined shell needs bubblewrap and Landlock ABI 6")


# Returns: (the live view's helpers by id, the live view) of run_dir.
def _helpers(run_dir):
    view = reader.live_view(run_dir)
    return {h["id"]: h for h in view["delegation"]}, view


# A Lead Builder on the GLM Coding Plan with one helper on the plan and one on the Kimi
# Platform: each helper is done and integrated under the lead with its route and
# billing, the checkpoint is finished, and the saved definition holds the hierarchy with
# no GLM API entry.
@pytest.mark.toolchain
@glm_coding_fixture.needs_claude()
@needs_shell
def test_the_scenario_with_a_coding_plan_lead_leaves_a_run_the_page_reads(tmp_path):
    coding = run_scenario(tmp_path / "coding", "glm-coding-lead")
    h_coding, view = _helpers(coding)
    assert {k: (h["route"], h["billing"]) for k, h in h_coding.items()} == {
        "d1": ("glm-coding", "subscription"), "d2": ("kimi", "api")}
    assert all(h["status"] == "done" and h["integrated"] for h in h_coding.values())
    tree = json.loads((coding / "delegations" / "tree.json").read_text())
    assert {n["status"] for n in tree["nodes"]} == {"done"}
    assert tree["checkpoint"]["reason"] == "ended"
    assert {n["agent"]: tuple(n["families"]) for n in tree["nodes"]} == {
        "builder-a.code": ("zai",), "builder-a.tests": ("moonshot",)}
    assert view["delegation_checkpoint"]["finished"] and not view["delegation_checkpoint"][
        "remaining"]
    audit = [json.loads(ln) for ln in (coding / "audit.jsonl").read_text().splitlines()]
    assert audit[0]["event"] == "run_start" and audit[-1]["event"] == "run_end"
    saved = json.loads((coding / "workflow.json").read_text())["parameters"]["agents"]
    assert saved["builder-a"]["profile"] == "lead-builder"
    assert {k: (v["parent"], v["chain"][0]["route"]) for k, v in saved.items()
            if v["parent"]} == {"builder-a.code": ("builder-a", "glm-coding"),
                                "builder-a.tests": ("builder-a", "kimi")}
    assert "glm" not in {e["route"] for v in saved.values() for e in v["chain"]}
