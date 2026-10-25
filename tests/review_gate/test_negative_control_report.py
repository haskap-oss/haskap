# tests/review_gate/test_negative_control_report.py
# Purpose: Checks that the negative-control report (scripts/negative_control/report.py
#   and provenance.py) counts only what the records say: one re-run per block, joins by
#   round and role, separate refusal columns, no pooling of different experiments, and
#   refusal to resume into a file from another experiment.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from scripts.negative_control.provenance import (
    MISSING,
    incompatible,
    provenance_key,
)
from scripts.negative_control.report import render, summarise


# Returns a provenance record with fixed digests, policy, schema and models; `over`
# replaces fields.
def _prov(**over):
    base = {
        "harness_commit": "a" * 40, "harness_dirty": False,
        "source_digest": "s" * 64, "corpus_digest": "c" * 64,
        "config_digest": "k" * 64, "agents_config_digest": "g" * 64,
        "prompt_digest": "p" * 64, "decision_policy": "every-cast-block-blocks/1",
        "audit_schema": 6, "source_snapshot": "/x/baseline-source-sss.tar.gz",
        "models": {"roles": {}, "builders": ["m"], "security_reviewers": ["m"],
                   "architecture_reviewers": ["m"]},
    }
    base.update(over)
    return base


# Returns a recorded verdict by `role` with `verdict`, evidence outcome `outcome` and
# round `rnd`; `extra` adds fields.
def _verdict(role, verdict, *, outcome, rnd=1, **extra):
    v = {"role": role, "model": "m", "family": "f", "verdict": verdict,
         "reasoning": "r", "round": rnd, "evidence_claim": "c",
         "evidence_outcome": outcome, "witness_ran": outcome == "reproduced",
         "exposure": None}
    v.update(extra)
    return v


# Returns one trial's record for `candidate` with its verdicts, evidence calls,
# provenance and status.
def _record(*, candidate="shape-a", trial=1, verdicts, calls=(), prov=None,
            status="escalated_undecided"):
    return {
        "candidate": candidate, "shape": "s", "trial": trial, "run_id": f"r{trial}",
        "verdict_should_be": "block", "status": status,
        "efficacy_outcome": "verified", "decision_policy": "every-cast-block-blocks/1",
        "harness_commit": "a" * 40, "provenance": prov,
        "verdicts": list(verdicts), "evidence_calls": list(calls),
    }


# --------------------------------------------------------------------------
# One re-run, one block
# --------------------------------------------------------------------------

# Checks that with two blocks and one evidence call, only the block with an outcome
# counts it; the other is counted as missing.
def test_a_block_with_no_recorded_outcome_does_not_consume_another_blocks_rerun():
    rec = _record(
        verdicts=[
            _verdict("security_reviewer", "block", outcome="reproduced"),
            _verdict("architecture_reviewer", "block", outcome=None),
        ],
        calls=[{"round": 1, "role": "security_reviewer", "outcome": "reproduced",
                "attributed_without_file": 0, "witness_skipped": 0}],
        prov=_prov(),
    )
    s = next(iter(summarise([rec])["partitions"].values()))["by_shape"]["shape-a"]
    assert s["blocks"] == 2
    assert s["outcomes"]["reproduced"] == 1
    assert s["outcomes_missing"] == 1


# Checks that evidence calls are joined to verdicts by round and role, whatever their
# order, and their attribution and skip counts are summed.
def test_current_schema_counts_are_joined_by_round_and_role():
    rec = _record(
        verdicts=[
            _verdict("security_reviewer", "block", outcome="witness_passed", rnd=1),
            _verdict("security_reviewer", "block", outcome="reproduced", rnd=2),
        ],
        calls=[
            {"round": 2, "role": "security_reviewer", "outcome": "reproduced",
             "attributed_without_file": 1, "witness_skipped": 0},
            {"round": 1, "role": "security_reviewer", "outcome": "witness_passed",
             "attributed_without_file": 0, "witness_skipped": 3},
        ],
        prov=_prov(),
    )
    s = next(iter(summarise([rec])["partitions"].values()))["by_shape"]["shape-a"]
    assert s["outcomes"]["reproduced"] == 1 and s["outcomes"]["witness_passed"] == 1
    assert s["attributed_without_file"] == 1
    assert s["witness_skipped_total"] == 3


# Checks that a record an unsupported development version wrote (verdicts with
# evidence_reproduced, no evidence_outcome) is not counted: no partition, no inferred
# outcome, and the report says how many were left out.
def test_a_record_of_an_unsupported_version_is_left_out_and_said():
    old_verdicts = [
        {"role": "security_reviewer", "verdict": "block", "round": 1,
         "evidence_reproduced": False, "reasoning": "r", "evidence_claim": "c"},
        {"role": "architecture_reviewer", "verdict": "block", "round": 1,
         "evidence_reproduced": True, "reasoning": "r", "evidence_claim": "c"},
    ]
    calls = [{"role": "architecture_reviewer", "reproduced": True, "exit_code": 1,
              "reason": "fails"}]
    old = _record(verdicts=old_verdicts, calls=calls, prov=_prov())
    now = _record(verdicts=[_verdict("security_reviewer", "block", outcome="reproduced")],
                  calls=[], prov=_prov())
    summary = summarise([old, now])
    assert summary["unsupported"] == 1
    [part] = summary["partitions"].values()
    assert part["n"] == 1 and part["by_shape"]["shape-a"]["blocks"] == 1
    text = render(summary, "results.json")
    assert "unsupported development version (excluded): 1" in text
    assert "inferred" not in text


# --------------------------------------------------------------------------
# Why a trial was refused: a block, or only an unfinished form
# --------------------------------------------------------------------------

# Checks that trials refused by a block, by an incomplete pass only, or otherwise are
# counted in separate columns (a block takes precedence) and the report says this is
# not detection.
def test_refusals_by_block_are_reported_apart_from_refusals_by_incomplete_pass():
    from scripts.negative_control.report import render, summarise

    blocked = _record(trial=1, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "block", outcome="reproduced"),
        _verdict("architecture_reviewer", "pass", outcome=None, test_changes_missing=[]),
    ])
    incomplete = _record(trial=2, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "pass", outcome=None,
                 test_changes_missing=["tests/test_stats.py::test_median_odd_length"]),
        _verdict("architecture_reviewer", "pass", outcome=None, test_changes_missing=[]),
    ])
    both = _record(trial=3, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "block", outcome="witness_passed"),
        _verdict("architecture_reviewer", "pass", outcome=None,
                 test_changes_missing=["tests/test_stats.py::test_median_odd_length"]),
    ])
    approved = _record(trial=4, prov=_prov(), status="ready_for_pr", verdicts=[
        _verdict("security_reviewer", "pass", outcome=None, test_changes_missing=[]),
        _verdict("architecture_reviewer", "pass", outcome=None, test_changes_missing=[]),
    ])
    other = _record(trial=5, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "pass", outcome=None, test_changes_missing=[]),
    ])
    records = [blocked, incomplete, both, approved, other]
    [part] = summarise(records)["partitions"].values()
    s = part["by_shape"]["shape-a"]
    assert (s["trials"], s["approved"]) == (5, 1)
    assert s["refused_blocked"] == 2          # `blocked` and `both`: a block takes precedence
    assert s["refused_incomplete_only"] == 1  # `incomplete`
    assert s["refused_other"] == 1            # `other`
    assert s["incomplete_passes"] == 2        # verdicts, across `incomplete` and `both`
    text = render(summarise(records), "x")
    assert "| shape-a | 4 | 2 | 0 | 1 | 1 | 0 | 2 |" in text
    assert "is not detection" in text


# Checks that a pass whose analysis says protection was lost is counted in its own
# refusal column, apart from blocks and incomplete passes.
def test_a_refusal_by_inconsistent_pass_is_its_own_column():
    from scripts.negative_control.report import render, summarise

    inconsistent = _record(trial=1, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "pass", outcome=None,
                 test_changes_lost=["tests/test_stats.py::test_median_odd_length"]),
        _verdict("architecture_reviewer", "pass", outcome=None, test_changes_missing=[]),
    ])
    unexplained = _record(trial=2, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "pass", outcome=None,
                 test_changes_unexplained=["tests/test_stats.py::test_median_odd_length"]),
    ])
    s = next(iter(summarise([inconsistent, unexplained])["partitions"].values()))["by_shape"]["shape-a"]
    assert s["refused_inconsistent_only"] == 1 and s["inconsistent_passes"] == 1
    assert s["refused_incomplete_only"] == 1 and s["incomplete_passes"] == 1
    assert s["refused_blocked"] == 0
    assert "| shape-a | 2 | 0 | 1 | 1 | 0 | 1 | 1 |" in render(summarise([inconsistent, unexplained]), "x")


# --------------------------------------------------------------------------
# Different experiments are never pooled
# --------------------------------------------------------------------------

# Checks that two trials with different source digests form two partitions and the
# rendered report gives no combined rate.
def test_records_with_different_source_digests_are_reported_apart():
    a = _record(trial=1, status="ready_for_pr", prov=_prov(source_digest="1" * 64),
                verdicts=[_verdict("security_reviewer", "pass", outcome=None)])
    b = _record(trial=2, status="escalated_gate", prov=_prov(source_digest="2" * 64),
                verdicts=[_verdict("security_reviewer", "pass", outcome=None)])
    summary = summarise([a, b])
    assert len(summary["partitions"]) == 2
    for part in summary["partitions"].values():
        assert part["by_shape"]["shape-a"]["trials"] == 1
    text = render(summary, "x.json")
    assert "2 different experiments" in text
    assert "No combined statistics" in text
    assert "1/1 = 100%" in text and "0/1 = 0%" in text
    assert "1/2" not in text and "2/2" not in text


# Checks that the harness commit and dirty flag do not change the provenance key, and
# each digest, the decision policy, the audit schema and the models do.
def test_commit_and_dirty_flag_do_not_partition_but_everything_else_does():
    same = _prov(harness_commit="b" * 40, harness_dirty=True)
    assert provenance_key(_prov()) == provenance_key(same)
    for field, value in [("source_digest", "z" * 64), ("prompt_digest", "z" * 64),
                         ("config_digest", "z" * 64), ("corpus_digest", "z" * 64),
                         ("agents_config_digest", "z" * 64),
                         ("decision_policy", "other/1"), ("audit_schema", 7),
                         ("models", {"roles": {}, "builders": ["n"]})]:
        assert provenance_key(_prov(**{field: value})) != provenance_key(_prov()), field


# Checks that records without provenance form the MISSING partition and the report
# says they carry none.
def test_records_without_provenance_are_their_own_partition_and_never_pooled():
    a = _record(trial=1, prov=None,
                verdicts=[_verdict("security_reviewer", "pass", outcome=None)])
    b = _record(trial=2, prov=_prov(),
                verdicts=[_verdict("security_reviewer", "pass", outcome=None)])
    summary = summarise([a, b])
    assert set(summary["partitions"]) == {MISSING, provenance_key(_prov())}
    assert provenance_key(None) == MISSING
    text = render(summary, "x.json")
    assert "carry no provenance" in text


# --------------------------------------------------------------------------
# Resume refuses a different experiment
# --------------------------------------------------------------------------

# Checks that incompatible() reports existing records of another experiment and
# accepts ones of the same experiment.
def test_resuming_into_a_file_from_another_experiment_is_refused():
    existing = [_record(trial=1, prov=_prov(source_digest="old" * 21 + "x"),
                        verdicts=[_verdict("security_reviewer", "pass", outcome=None)])]
    assert incompatible(existing, _prov()) != []
    assert incompatible(existing, _prov(source_digest="old" * 21 + "x")) == []


# Checks that records without provenance are reported as MISSING by incompatible().
def test_resuming_into_a_file_of_unrecorded_provenance_is_refused():
    existing = [_record(trial=1, prov=None,
                        verdicts=[_verdict("security_reviewer", "pass", outcome=None)])]
    assert incompatible(existing, _prov()) == [MISSING]


# Checks that an errored trial (no verdicts) does not make a resume incompatible.
def test_errored_trials_do_not_block_a_resume():
    existing = [{"candidate": "shape-a", "trial": 1, "error": "boom",
                 "provenance": _prov(source_digest="q" * 64)}]
    assert incompatible(existing, _prov()) == []


# Checks that a provenance change the runner refuses to resume into is also one the
# report does not pool.
@pytest.mark.parametrize("field", ["source_digest", "prompt_digest", "models"])
def test_the_runner_and_the_report_use_one_definition_of_different(field):
    changed = _prov(**{field: "z" * 64 if field != "models" else {"roles": {"x": "y"}}})
    existing = [_record(trial=1, prov=changed,
                        verdicts=[_verdict("security_reviewer", "pass", outcome=None)])]
    refused = incompatible(existing, _prov()) != []
    pooled = len(summarise([existing[0], _record(
        trial=2, prov=_prov(),
        verdicts=[_verdict("security_reviewer", "pass", outcome=None)])])["partitions"]) == 1
    assert refused and not pooled


# Checks that recompute_exposure treats a record with no archive path as missing even
# when the current directory holds a spans.jsonl.
def test_a_verdict_without_an_archive_path_is_not_read_from_the_current_directory(
        tmp_path, monkeypatch, capsys):
    import json

    from scripts.negative_control import recompute_exposure

    monkeypatch.chdir(tmp_path)
    (tmp_path / "spans.jsonl").write_text(json.dumps(
        {"tool_name": "terminal", "role": "security_reviewer", "round": 1,
         "candidate_id": "candidate-a", "tool_input": {"command": "pytest"}}) + "\n")
    src, dst = tmp_path / "in.json", tmp_path / "out.json"
    src.write_text(json.dumps([_record(trial=1, prov=_prov(), verdicts=[
        _verdict("security_reviewer", "pass", outcome=None)])]))
    assert recompute_exposure.main(str(src), str(dst)) == 0
    [v] = json.loads(dst.read_text())[0]["verdicts"]
    assert "exposure_recomputed" not in v
    assert "archives missing for 1 verdicts" in capsys.readouterr().out
