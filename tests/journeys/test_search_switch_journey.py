# tests/journeys/test_search_switch_journey.py
# Purpose: Checks a change of search connection when a composed run killed at the
#   hand-off is resumed after the application restarts.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real sandboxed runs on local stand-ins (tests/support/search_switch_journeys.py),
# simulated end to end; nothing is sent to a provider. A stop from the page,
# then Resume, is covered in tests/journeys/test_ui_journey.py; the search
# connection's change on the resume is the same step either way. Checked: the
# change is the person's, made on the run page's resume and recorded before any
# work (search_connection_changed: from, to, who, when, why); the resumed run's
# definition selects the new connection while the earlier run keeps its own;
# nothing finished is done again and Refine against a rubric goes on from the same
# handed candidate; the earlier run's records are not touched; the resume
# preview names the change.

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from harness.runtime import sandbox
from tests.support import search_switch_journeys as ssj

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]


# Returns: All audit rows of run_dir, or only those whose event is name.
def _events(run_dir: Path, name: str | None = None) -> list[dict]:
    rows = [json.loads(x) for x in (Path(run_dir) / "audit.jsonl").read_text().splitlines()
            if x.strip()]
    return [r for r in rows if name is None or r.get("event") == name]


# Returns: The SHA-256 hex digest of p, or "" when it does not exist.
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


# Module-scoped fixture: the search_switch_journeys run named by the parameter
# ("restart-after-kill"); its world is closed after the module.
@pytest.fixture(scope="module", params=["restart-after-kill"])
def journey(request, tmp_path_factory):
    root = tmp_path_factory.mktemp(request.param.replace("-", "_"))
    out = ssj.JOURNEYS[request.param](root / "w")
    out["name"] = request.param
    yield out
    out["world"].close()


# The resumed run records the page's search connection change before its work, its
# definition differs from the earlier run's only in search_connection, and it reaches
# approval.
def test_the_resumed_run_records_the_change_and_searches_on_the_new_connection(journey):
    first_dir, run_dir = journey["first_run_dir"], journey["run_dir"]
    [ch] = _events(run_dir, "search_connection_changed")
    assert (ch["from_connection"], ch["to_connection"], ch["by"], ch["reason"], ch["paid"],
            ch["origin_run_id"]) == ("", ssj.TO, "the run page", ssj.REASON, False,
                                     journey["first_run_id"])
    assert ch["at"] and ch["to_name"].startswith("GLM Coding Plan search")
    names = [e["event"] for e in _events(run_dir)]
    assert names.index("search_connection_changed") < names.index("run_resumed") or \
        names.index("search_connection_changed") < names.index("loop_decision")
    # The resumed run's definition selects it; the earlier run's is its own.
    now = json.loads((run_dir / "workflow.json").read_text())["parameters"]
    was = json.loads((first_dir / "workflow.json").read_text())["parameters"]
    assert now["search_connection"] == ssj.TO and was.get("search_connection", "") == ""
    assert {k: v for k, v in now.items() if k != "search_connection"} == {
        k: v for k, v in was.items() if k != "search_connection"}
    # The kept permissions are the run's own, unchanged.
    assert now["search_policy"] == was["search_policy"]
    [o] = _events(run_dir, "ticket_outcome")
    assert o["status"] == "awaiting_approval", o


# After the resume no research or Long-horizon build runs again and Refine against a rubric
# adopts the same handed candidate and commit.
def test_nothing_finished_is_done_again_and_the_candidate_is_the_same(journey):
    first_dir, run_dir = journey["first_run_dir"], journey["run_dir"]
    # No research and no Long-horizon build after the resume.
    after = journey["builds"].states[len(journey["states_before"]):]
    assert "increment" not in after and "plan" not in after, after
    assert not [e for e in _events(run_dir, "role_started") if e.get("stage") == "compare"]
    assert [e["blueprint"] for e in _events(run_dir, "loop_outcome")] == ["quality-refinement"]
    handed = [e for e in _events(first_dir, "loop_handoff") if e["outcome"] == "handed"]
    adopted = [e for e in _events(run_dir, "loop_handoff") if e["outcome"] == "handed"]
    assert handed and adopted and adopted[-1]["candidate_id"] == handed[-1]["candidate_id"]
    assert adopted[-1]["commit"] == handed[-1]["commit"]
    took = _events(run_dir, "resume_take_up")
    assert took and all(t["origin_run_id"] == journey["first_run_id"] for t in took[:1])


# The earlier run's search records keep their connection and its files are unchanged,
# and the resume preview names the new search connection.
def test_the_earlier_run_is_untouched_and_the_preview_names_the_change(journey):
    from harness.record import resume_preview

    first_dir, run_dir = journey["first_run_dir"], journey["run_dir"]
    # The earlier run's search records keep the connection they were made on.
    rows = [json.loads(x) for x in (first_dir / "research.jsonl").read_text().splitlines()
            if x.strip()] if (first_dir / "research.jsonl").exists() else []
    assert all(r.get("connection", "") != ssj.TO for r in rows if r.get("kind") == "search")
    assert not _events(first_dir, "search_connection_changed")
    w = journey["world"]
    rep = resume_preview.preview(run_dir, config_path=Path(w.state.config_path), check_ticket=False)
    assert rep["search"]["current"]["connection"] == ssj.TO
    assert [(h["run_id"], h["to_name"]) for h in rep["search"]["history"]] == [
        (run_dir.name, rep["search"]["current"]["name"])]
    assert "search connection: GLM Coding Plan search" in resume_preview.render(rep)
    # Nothing of the earlier run was rewritten by the resume.
    assert {n: _sha(first_dir / n) for n in journey["first_kept"]} == journey["first_kept"]


# Every build records its dependency set, and the handed candidate's environment is
# rebuilt from its tree at the hand-off, in the run that made it or the run that took it
# up.
def test_each_build_and_the_handoff_record_their_dependency_sets(journey):
    first_dir, run_dir = journey["first_run_dir"], journey["run_dir"]
    builds = [e for e in _events(first_dir, "dependency_set") if e["point"] == "build"]
    assert builds and all(b["commit"] and "installed" in b for b in builds)
    # (A run killed just after the hand-off may have rebuilt it already; the
    # run that takes the hand-off up rebuilds it in its own process.)
    rebuilt = _events(first_dir, "dependency_handoff") + _events(run_dir, "dependency_handoff")
    assert rebuilt
    h = rebuilt[-1]
    handed = [e for e in _events(first_dir, "loop_handoff") if e["outcome"] == "handed"][-1]
    assert (h["candidate_id"], h["commit"], h["to_blueprint"]) == (
        handed["candidate_id"], handed["commit"], "quality-refinement")
    assert h["hidden"] == [] and h["reconstructed"]["environment"]["env"].endswith(".p1")
