# tests/planning/test_blueprint_compiler_revision.py
# Purpose: Checks that the blueprint compiler's revision number is held to the plans it produces.
# Used by: pytest (scripts/run_tests.py collects it).
# harness.workflow.blueprints.COMPILER names what compose and plan make of a stack, and every new
# definition records it. A run whose plan another revision made is not resumed
# (harness.record.run_build), so a change that kept the revision number would leave two different
# plans under one name. The test compiles a fixed set of stacks in a fixed team and compares each
# plan's digest with the ones recorded for the current revision
# (tests/fixtures/blueprint_compiler.json). When the compiler or a blueprint changes on purpose:
# bump COMPILER and record the new digests with HASKAP_UPDATE_COMPILER_FIXTURE=1. A change to
# one loop workflow's own machine instead names that workflow in run_build.CHANGED_LOOPS (only
# its earlier plans are refused) and records the new digests under the same revision.

from __future__ import annotations

import json
import os
from pathlib import Path

from harness.workflow import blueprints
from tests.planning.test_blueprints import (  # noqa: F401 - the fixed team
    _definition,
    world,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "blueprint_compiler.json"
STACKS = [
    ["prepare", "implement", "independent-review"],
    ["implement", "independent-review"],
    # (Revision 14: Visual assessment became Test in a browser's appearance option,
    # browser-screenshots; Simulated user journey was removed.)
    ["prepare-delegated", "test-design", "implement-delegated", "browser-validation",
     "browser-screenshots", "independent-review"],
    ["prepare", "browser-validation", "browser-screenshots"],
    ["prepare-delegated"],
    # Revision 4: loop workflows, alone and stacked.
    ["evidence-research"],
    # (Research from sources before Research by computation, and
    # Build in milestones before Refine against a rubric, until revision 9; one
    # loop per new run in revision 10; composed with hand-offs from revision 11.)
    # (Reproduce a paper or result, stacked before Improve a measured result until
    # revision 9, is retired: a new definition cannot name it.)
    ["measured-optimization", "independent-review"],
    # Revision 10: Fix a bug, alone and with Test in a browser.
    ["diagnose-repair", "independent-review"],
    ["test-design", "diagnose-repair", "browser-validation", "independent-review"],
    ["test-design", "long-horizon", "browser-validation", "independent-review"],
    # Revision 11: compositions whose hand-offs a contract carries.
    ["prepare", "long-horizon", "quality-refinement", "browser-validation", "independent-review"],
    ["evidence-research", "computational-research"],
    ["long-horizon", "quality-refinement", "independent-review"],
    ["evidence-research", "long-horizon", "independent-review"],
    # Revision 12: Improve a measured result before Refine against a rubric (which keeps
    # the fixed evaluator), Delegated research and preparation before
    # Build in milestones; Refine against a rubric's revised text.
    ["measured-optimization", "quality-refinement", "independent-review"],
    ["prepare-delegated", "long-horizon", "independent-review"],
    # Revision 20: Build's team and competing choices also accept tests written first.
    ["prepare", "test-design", "implement-collaborate", "independent-review"],
    ["prepare", "test-design", "implement-compete", "independent-review"],
]


# Each fixed stack's plan digest matches the one recorded for the current COMPILER, and every
# plan records that revision.
# Side effects: With HASKAP_UPDATE_COMPILER_FIXTURE set, rewrites the fixture file first.
def test_the_compiler_revision_names_what_it_produces(world):  # noqa: F811
    got = {",".join(ids): _definition(world, ids)["stack"]["plan_sha256"] for ids in STACKS}
    if os.environ.get("HASKAP_UPDATE_COMPILER_FIXTURE"):
        FIXTURE.write_text(json.dumps({"compiler": blueprints.COMPILER, "plans": got},
                                      indent=1, sort_keys=True) + "\n")
    want = json.loads(FIXTURE.read_text())
    assert want["compiler"] == blueprints.COMPILER, (
        "COMPILER changed: record the new revision's digests (see this module)")
    changed = sorted(k for k in got if got[k] != want["plans"].get(k))
    assert not changed, (
        f"the compiler's output changed for {changed} under revision {blueprints.COMPILER}: "
        "bump blueprints.COMPILER, then record the digests (see this module)")
    # Every plan names the revision that made it.
    for ids in STACKS:
        assert _definition(world, ids)["stack"]["plan"]["compiler"] == blueprints.COMPILER
