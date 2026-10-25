# tests/review_gate/test_structured_claims.py
# Purpose: Checks harness.record.claims: the structured values a run's pages show
#   beside their words (a result's status, revision, candidate and count, the final
#   checks and approval state, which run made a result, cited replays, the comparison
#   with the original code, the dependency check) are compared with the run's records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each case starts from a synthetic resumed run whose pages agree with its records,
# changes one structured value a page shows, and expects that claim among those
# reported.

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from harness.record import claims, truthful
from harness.specialists import baseline
from harness.ui import reader, run_graph
from tests.support import audit_fixture as af
from tests.support import resumed_views_world as vw


# Provides the synthetic resumed run (resumed_views_world.resumed) as run-1.
@pytest.fixture
def run(tmp_path):
    return vw.resumed(tmp_path / "runs" / "run-1")


# Returns claims.structured for `run` against view `v` and graph `g` (built from the
# run when not given).
def _said(run, v=None, g=None):
    rows = truthful._rows(run)
    return claims.structured(run, rows, v if v is not None else reader.live_view(run),
                             g if g is not None else run_graph.build(run))


# Returns the graph node with id `nid`, or the agent node of `role`.
def _node(g, role=None, nid=None):
    return next(n for n in g["nodes"] if (nid and n["id"] == nid)
                or (role and n.get("role") == role and n["kind"] == "agent"))


# Builds the live view and graph, applies `view`/`graph` to deep copies, and returns
# the claims found on them.
def _change(run, *, view=None, graph=None):
    v, g = copy.deepcopy(reader.live_view(run)), copy.deepcopy(run_graph.build(run))
    if view:
        view(v)
    if graph:
        graph(g)
    return _said(run, v, g)


# Checks that the unchanged run has no structured or unbacked claims, that its cards
# carry check, review, dependency and gate claims, and the per-round browser cards
# name the run that made each result.
def test_a_run_whose_pages_agree_with_its_records_claims_nothing(run):
    assert _said(run) == []
    assert truthful.unbacked(run) == []
    g = run_graph.build(run)
    kinds = {cl.get("kind") for _w, cl in claims._cards(g)}
    # Every kind of card says its result as structure too.
    assert {"check", "review", "dependency", "gate"} <= kinds, kinds
    gate = _node(g, nid="step:gate")["claim"]
    assert (gate["gate"], gate["round"]) == ("incomplete", 2)
    # Round 2's check was made here; round 1's was kept from the run resumed.
    views = _node(g, "browser_acceptance")["rounds_view"]
    assert {k: (v["claim"]["status"], v["claim"]["revision"][:1], v["claim"]["run"])
            for k, v in views.items()} == {"1": ("passed", "a", vw.ORIGIN),
                                           "2": ("passed", "b", "run-1")}, views


# Checks that each single changed value (status, state, counts, revision, candidate,
# gate finding and card, outcome, approval, provenance, cited replay, dependency
# status) is reported with the expected text.
@pytest.mark.parametrize("case", [
    # check status, its words, and the card
    ("status", {"view": lambda v: v["specialists"][1].update(outcome="failed")},
     "specialist Browser acceptance (round 2): shown 'failed'; its record reads 'passed'"),
    ("state", {"view": lambda v: v["specialists"][1].update(state="failed", word="Failed")},
     "specialist Browser acceptance (round 2): drawn 'failed' ('Failed') for a 'passed' result"),
    ("card status", {"graph": lambda g: _node(g, "browser_acceptance")["claim"].update(
        status="failed")}, "graph agent:browser-acceptance: shown 'failed'; its record reads"),
    # counts
    ("held", {"view": lambda v: v["specialists"][1]["count"].update(held=17)},
     "counts held 17; its record and replays give 14"),
    ("withdrawn", {"view": lambda v: v["specialists"][1]["count"].update(withdrawn=0)},
     "counts withdrawn 0; its record and replays give 3"),
    ("head", {"view": lambda v: v["specialists"][1]["count"].update(head="passed, 17 of 17 held")},
     "says 'passed, 17 of 17 held'; its count is '14 of 14 held'"),
    # identity
    ("revision", {"view": lambda v: v["specialists"][1].update(revision="c" * 40)},
     "names revision 'cccccccccccc'; its record is of 'bbbbbbbbbbbb'"),
    ("candidate", {"view": lambda v: v["specialists"][1].update(candidate_id="candidate-b")},
     "names candidate 'candidate-b'; its record is of 'candidate-a'"),
    ("card identity", {"graph": lambda g: _node(g, "browser_acceptance")["claim"].update(
        revision="c" * 40)}, "names 'candidate-a' at 'cccccccccccc'; its record is of"),
    ("offered candidate", {"view": lambda v: v["integrity"]["candidate"].update(branch="other")},
     "approval: offers the candidate with branch 'other'"),
    # the final checks and the final verdict
    ("gate finding", {"view": lambda v: [f.update(passed=True, detail="dependency_scan: passed")
                                         for c in v["candidates"] if c.get("gate")
                                         for f in c["gate"]["findings"]
                                         if f["check"].endswith("dependency_scan")]},
     "'required_check:dependency_scan' shown passed; the gate recorded incomplete"),
    ("gate card", {"graph": lambda g: _node(g, nid="step:gate")["claim"].update(gate="failed")},
     "graph step:gate: final checks shown 'failed'; the records read 'incomplete'"),
    ("verdict", {"view": lambda v: v["outcome"].update(status="ready_for_pr")},
     "outcome: the run is shown as 'ready_for_pr'; it recorded 'escalated_gate'"),
    ("graph verdict", {"graph": lambda g: g["run"].update(status="awaiting_approval")},
     "graph run: the run is shown as 'awaiting_approval'"),
    # the approval
    ("offered", {"view": lambda v: v.update(eligibility={"state": "eligible"})},
     "approval: offered; its final checks did not pass"),
    ("approved card", {"graph": lambda g: _node(g, nid="step:approve").update(
        claim={"kind": "approval", "approval": "approved"})},
     "graph step:approve: shown approved; no approval is recorded"),
    ("published card", {"graph": lambda g: _node(g, nid="step:approve").update(
        claim={"kind": "approval", "approval": "published"})},
     "graph step:approve: shown published; no pr_opened is recorded"),
    # provenance
    ("taken up from", {"graph": lambda g: _node(g, "browser_acceptance")["taken_up"].update(
        {"from": "ffffff"}) if _node(g, "browser_acceptance").get("taken_up") else
        _node(g, "browser_acceptance").update(taken_up={"from": "ffffff", "kind": "check"})},
     "says taken up from 'ffffff'; no run of its lineage by that name is recorded"),
    ("made here", {"graph": lambda g: _node(g, "browser_acceptance")["rounds_view"]["1"][
        "claim"].update(run="run-1")},
     ("graph agent:browser-acceptance round 1: shown as this run's work; no call of it is "
      "recorded here (kept from run-0a1b2c3d4e5f)")),
    ("replay cited", {"view": lambda v: v["specialists"][1]["assertions"][0].update(
        replay={"by": "corrected", "passed": False})},
     "assertion A1 cites Haskap's 'corrected' replay; no such replay is kept with its result"),
    # the dependency check
    ("dependency", {"view": lambda v: [c["dependency"].update(outcome="approved")
                                       for c in v["candidates"] if c.get("dependency")]},
     "dependency check: shown satisfied; its record reads undetermined"),
    ("dependency card", {"graph": lambda g: _node(g, "dependency_check")["claim"].update(
        dependency_status="satisfied")},
     "dependency check shown 'satisfied'; its record reads 'undetermined'"),
], ids=lambda c: c[0] if isinstance(c, tuple) else "")
def test_each_structured_claim_the_records_do_not_back_is_caught(run, case):
    _name, change, want = case
    got = _change(run, **change)
    assert any(want in x for x in got), got


# Checks that a card showing the latest of two round-2 results is not reported, and a
# card showing the earlier, superseded revision is.
def test_a_card_showing_a_superseded_revision_is_caught(run):
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    i = next(k for k, r in enumerate(rows) if r["event"] == "specialist_checked"
             and r["round"] == 2)
    # An earlier build of the same candidate in round 2, checked first.
    earlier = {**rows[i], "revision": "9" * 40, "ts": rows[i - 1]["ts"]}
    rows.insert(i, earlier)
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    af.validated(run)
    g = run_graph.build(run)
    card = _node(g, "browser_acceptance")["rounds_view"]["2"]["claim"]
    assert card["revision"] == "b" * 40            # the card shows the latest
    assert not [x for x in _said(run, g=g) if "superseded" in x or "a later result" in x]
    old = next(r for r in rows if r["event"] == "specialist_checked" and r["revision"] == "9" * 40)

    # Sets the round-2 card to the earlier revision and its time.
    def stale(g):
        _node(g, "browser_acceptance")["rounds_view"]["2"]["claim"].update(
            revision="9" * 40, at=claims._ts(old["ts"]))
    got = _change(run, graph=stale)
    assert any("round 2: shows the result of revision '999999999999'; a later result of round 2 "
               "is of 'bbbbbbbbbbbb'" in x for x in got), got


# Writes a comparison with the original code (`items`, made for `revision`) onto the
# round-2 browser result's record and into its artifacts directory, then revalidates
# the run. Returns: the comparison record.
def _with_baseline(run: Path, items: list[dict], *, revision: str = "b" * 40) -> dict:
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    r = next(r for r in rows if r["event"] == "specialist_checked" and r["round"] == 2)
    r["artifacts"] = r.get("artifacts") or "specialists/acceptance/candidate-a-r2"
    rec = {"by": baseline.BY, "model_requests": 0, "candidate_revision": revision,
           "base_revision": "d" * 40, "items": items, "limit": 3, "not_compared": [],
           "artifacts": r["artifacts"] + "/baseline"}
    r["baseline"] = rec
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    d = run / r["artifacts"] / "baseline"
    d.mkdir(parents=True, exist_ok=True)
    (d / "baseline.json").write_text(json.dumps(rec))
    af.validated(run)
    return rec


# Checks that a kept comparison raises no claim, a changed classification is reported
# as not the one kept, and a comparison shown but missing on disk is reported.
def test_a_comparison_with_the_original_code_is_its_own_record_never_the_result(run):
    held = [{"id": "A1", "classification": baseline.NOT_REPRODUCIBLE,
             "candidate": [{"passed": True}, {"passed": True}], "base": []}]
    _with_baseline(run, held)
    assert _said(run) == []
    [x] = [s for s in reader.live_view(run)["specialists"] if s["round"] == 2]
    assert x["baseline"]["items"][0]["classification"] == baseline.NOT_REPRODUCIBLE
    # Shown, but not the one kept.
    got = _change(run, view=lambda v: v["specialists"][1]["baseline"]["items"][0].update(
        classification=baseline.INTRODUCED))
    assert any("its comparison with the original code is not the one kept" in x for x in got)
    # Not on disk.
    (run / x["artifacts"] / "baseline" / "baseline.json").unlink()
    assert any("shows a comparison with the original code; none is kept" in x
               for x in _said(run))


# Checks that a result shown passed while the candidate failed what the comparison
# replayed is reported.
def test_a_pass_resting_on_the_original_code_s_pass_is_caught(run):
    # The candidate failed A1 in both replays; the original passed it. The
    # result must still not read passed.
    _with_baseline(run, [{"id": "A1", "classification": baseline.INTRODUCED,
                          "candidate": [{"passed": False}, {"passed": False}],
                          "base": [{"passed": True}, {"passed": True}]}])
    assert any("shown passed; the candidate failed what its comparison with the original code "
               "replayed" in x for x in _said(run))


# Checks that a comparison made for another revision, or one that made model
# requests, is reported.
def test_a_comparison_made_for_another_revision_or_by_a_model_is_caught(run):
    _with_baseline(run, [], revision="e" * 40)
    assert any("was made for revision 'eeeeeeeeeeee', not 'bbbbbbbbbbbb'" in x
               for x in _said(run))
    d = next((run / "specialists").rglob("baseline.json"))
    rec = json.loads(d.read_text())
    d.write_text(json.dumps({**rec, "candidate_revision": "b" * 40, "model_requests": 2}))
    assert any("is not Haskap's own replay" in x for x in _said(run))


# Checks that a gate record counting the dependency check satisfied while its record
# of that round reads undetermined is reported.
def test_the_gate_and_the_dependency_check_use_one_vocabulary(run):
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    for r in rows:
        if r["event"] == "gate":
            for f in r["findings"]:
                if f["check"] == "required_check:dependency_scan":
                    f.update(passed=True, detail="dependency_scan: passed")
            r["failures"] = [x for x in r["failures"] if x != "required_check:dependency_scan"]
    (run / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    af.validated(run)
    got = _said(run)
    assert any("final checks (round 2): the dependency check counted satisfied; its record of "
               "that round reads undetermined" in x for x in got), got


# Checks claims.recount's counted, withdrawn, held, session-only, no-result, failed
# and corrected totals for a mix of assertions, replays and corrections.
def test_the_count_is_recounted_from_the_assertions_and_their_replays():
    rows = [{"id": "A1", "passed": True},
            {"id": "A2", "passed": True, "replay": {"by": "replay", "passed": False}},
            {"id": "A3", "passed": True, "replay": {"by": "replay", "passed": None}},
            {"id": "A4", "passed": None}, {"id": "A5", "passed": False},
            {"id": "A6", "passed": False, "withdrawn": {"reason": "x"}}]
    assert claims.recount(rows, [{"result": "passed"}, {"result": "rejected"}]) == {
        "counted": 5, "withdrawn": 1, "held": 1, "session_only": 2, "no_result": 1,
        "failed": 1, "corrected": 1}


# Checks that a round whose kept replay failed an assertion the session held is shown
# re-assessed as incomplete, in the card and the live view, with no claim reported.
@pytest.mark.parametrize("rnd", [2, 1])
def test_a_re_assessed_result_is_claimed_as_the_current_rules_read_it(run, rnd):
    # Haskap's replay of that round's steps failed A1, which held in the
    # session (a replay written before its pace was kept): not a pass now.
    # Round 2 is the round the card shows; round 1 is in its rounds only.
    rows = [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]
    r = next(r for r in rows if r["event"] == "specialist_checked" and r["round"] == rnd)
    r["artifacts"] = f"specialists/acceptance/candidate-a-r{rnd}"
    (run / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    d = run / r["artifacts"] / "replay"
    d.mkdir(parents=True)
    (d / "assertions.json").write_text(json.dumps(
        [{"id": a["id"], "passed": a["id"] != "A1", "actual": "1"} for a in r["assertions"]]))
    af.validated(run)
    g = run_graph.build(run)
    card = _node(g, "browser_acceptance")["rounds_view"][str(rnd)]["claim"]
    assert (card["status"], card.get("reassessed")) == ("incomplete", True), card
    [x] = [s for s in reader.live_view(run)["specialists"] if s["round"] == rnd]
    assert x["outcome"] == "incomplete" and x["count"]["session_only"] == 1
    assert _said(run, g=g) == []
