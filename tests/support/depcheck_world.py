# tests/support/depcheck_world.py
# Purpose: A synthetic run with a dependency check between rounds, for the dependency views.
# Used by: tests/ui/test_dependency_views.py, tests/support/resumed_views_world.py.
# Shaped like a live pattern: two rounds of one candidate; the dependency check ran between them on
# round 1's revision and could not complete; Documentation ran in round 1 and was skipped by its
# rule in round 2; round 2's browser acceptance failed 3 of 17 assertions, one of them on found
# text with a literal backslash. Every name, text and value here is made up.

from __future__ import annotations

from pathlib import Path

from harness.record import events
from tests.support import audit_fixture as af

BUILDER = "builder-anthropic"            # builder-a on Claude (graph_world)
MANIFESTS = {"requirements.txt": "1" * 64}
UNKNOWN = "acme-slugs==4.2.0 (the version could not be verified in this session)"
FINDING = "acme-slugs is a known package; its name is not a typosquat."
FOUND = '{"notes":[{"text":"Cr\\u00e8me"}]}'          # a backslash-u on the page, as text
SKIP = ("the documentation rule does not hold: the change touches only tests "
        "(tests/test_api.py)")


# The browser acceptance assertions: the last `n_failed` of `total` fail, the first failing one
# on the text with the literal backslash.
def _assertions(n_failed: int = 3, total: int = 17) -> list[dict]:
    out = []
    for i in range(1, total + 1):
        failed = i > total - n_failed
        out.append({"id": f"A{i}", "kind": "assert_text", "selector": "body",
                    "expected": "Crème" if i == total - n_failed + 1 else f"item {i}",
                    "actual": FOUND if i == total - n_failed + 1 else f"item {i}" if not failed
                    else "Not Found", "passed": not failed})
    return out


# The dependency_set event for round `rnd` at `commit`.
def _dep_set(rnd: int, commit: str) -> events.DependencySet:
    return events.DependencySet(ticket_id="T-1", point="build", round=rnd,
                                candidate_id="candidate-a", commit=commit, manifests=MANIFESTS,
                                sha256="2" * 64, declared=["acme-slugs"])


# Writes the run described in the module comment to `run_dir`, ending escalated_round_cap.
# Inputs: recorded_outcome=False writes the dependency check's record in the older format, without
#   `outcome`; outcome is incomplete, refused or approved; doc_skip records Documentation's skip in
#   round 2; team saves graph_world's team definition with Documentation added.
# Returns: the run directory.
def between_rounds(run_dir: Path, *, recorded_outcome: bool = True, outcome: str = "incomplete",
                   doc_skip: bool = True, team: bool = True) -> Path:
    risk, unknown = ("low", [UNKNOWN]) if outcome == "incomplete" else (
        ("high", []) if outcome == "refused" else ("low", []))
    dep = {"ticket_id": "T-1", "round": 1, "branch": "b1", "changes": ["acme-slugs"],
           "approved": outcome == "approved", "candidate_id": "candidate-a",
           "specs": ["added acme-slugs ==4.2.0 (requirements.txt)"], "risk": risk,
           "findings": [FINDING], "unknown_packages": unknown, "when": "baseline"}
    if recorded_outcome:
        dep["outcome"] = outcome
    found = (f"assertion A15 (assert_text body): expected 'Crème', found {FOUND!r}")
    recs = [
        af.round_start(1),
        af.role_started(builder_id=BUILDER), af.role_ended(builder_id=BUILDER),
        af.build(builder_id=BUILDER),
        _dep_set(1, "a" * 40),
        af.role_started(stage="document", role="documentation", candidate_id="candidate-a",
                        builder_id=None),
        af.role_ended(stage="document", role="documentation", candidate_id="candidate-a",
                      builder_id=None),
        af.verdict(),
        events.Synthesis(ticket_id="T-1", round=1, action="revise", branches=["b1"],
                         rationale="another round",
                         repair_baseline="b1"),
        af.role_started(stage="dependency_check", role="dependency_check", builder_id=None,
                        round=None),
        af.role_ended(stage="dependency_check", role="dependency_check", builder_id=None,
                      round=None),
        events.DependencyCheck(**dep),
        af.round_start(2),
        af.role_started(round=2, builder_id=BUILDER), af.role_ended(round=2, builder_id=BUILDER),
        af.build(round=2, branch="b2", builder_id=BUILDER),
        _dep_set(2, "b" * 40),
    ]
    if doc_skip:
        recs.append(events.StageSkipped(ticket_id="T-1", round=2, stage="document",
                                        role="documentation", condition=SKIP))
    recs += [
        events.SpecialistChecked(
            ticket_id="T-1", round=2, stage="acceptance", role="browser_acceptance",
            profile="browser-acceptance@1", revision="b" * 40, outcome="failed",
            authority="blocking", blocking=True, label="Browser acceptance",
            candidate_id="candidate-a", classification="application", reproduced=True,
            summary="3 of 17 assertions failed; the replay failed the same way.",
            assertions=_assertions(), evidence=[found, "the replay failed the same way"]),
        af.verdict(round=2, branch="b2"),
    ]
    run_dir = Path(run_dir)
    if team:
        # Saved as a version 4 team definition with Documentation (graph_world's).
        from harness.workflow import definition as wf
        from tests.support import graph_world as gw

        d = gw.team(helpers={}, max_rounds=2)
        d["parameters"]["agents"]["documentation"] = {
            "profile": "documentation", "parent": None, "edited": False, "chain": [gw.KIMI_CODE]}
        d["slots"].append({"id": "documentation", "role": "documentation", "class": "Build",
                           "part": "conditional", "profile": "documentation@1"})
        steps = d["steps"]
        at = next(i for i, x in enumerate(steps) if x["id"] == "build")
        steps.insert(at + 1, {"id": "document", "kind": "agent", "after": ["build"],
                              "slot": "documentation", "within": "rounds"})
        nxt = next(x for x in steps if x["id"] == "checks")
        nxt["after"] = ["document"]
        run_dir.mkdir(parents=True, exist_ok=True)
        wf.save(run_dir, d)
    return af.finished(run_dir, "escalated_round_cap", *recs)
