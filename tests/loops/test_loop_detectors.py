# tests/loops/test_loop_detectors.py
# Purpose: Checks the loop's failure-mode detectors and requirement ledger on
#   synthetic diffs and records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each detector reads records only; a worker's words are read only for what they
# claim. Covered: placeholders in the change, a changed scope, claimed tests,
# experiments, sources and helper work that the records do not show, a lost
# constraint, repeated attempts, rubric thresholds, and the stall cause named from
# recorded signals in a fixed order; a worker's or the person's words in another language.

from __future__ import annotations

from harness.loop import detectors as d
from harness.loop import ledger


# Returns a unified diff that adds `added` as new lines of `path`.
def _patch(path: str, added: list[str]) -> str:
    body = "".join(f"+{x}\n" for x in added)
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(added)} @@\n{body}")


# Checks that placeholders() reports NotImplementedError, placeholder wording, a
# TODO and an empty body with their file and line.
def test_placeholders_in_source_are_found_with_file_and_line():
    patch = _patch("app.py", ["def total(xs):", "    raise NotImplementedError", "",
                              "def name():", "    return 'Lorem ipsum'", "# TODO: wire the API",
                              "def later(x):", "    pass"])
    hits = d.placeholders(patch)
    whys = {(f, n): w for f, n, w in hits}
    assert whys[("app.py", 2)] == "raises NotImplementedError"
    assert whys[("app.py", 5)] == "placeholder wording"
    assert whys[("app.py", 6)].startswith("a TODO")
    assert ("app.py", 7) in whys and "empty body" in whys[("app.py", 7)]


# Checks that a real change and placeholders inside test files are not reported.
def test_a_complete_change_and_test_files_are_not_placeholders():
    real = _patch("app.py", ["def total(xs):", "    return sum(xs)"])
    test = _patch("tests/test_app.py", ["def test_x():", "    pass  # TODO later"])
    assert d.placeholders(real) == [] and d.placeholders(test) == []
    assert d.placeholder_finding(real) is None


# Returns a ledger seeded with criteria AC1 and AC2 and constraint C1.
def _ledger():
    return ledger.seed([ledger.item("AC1", "sum", "criterion", source="ticket"),
                        ledger.item("AC2", "empty list", "criterion", source="ticket")],
                       [{"id": "C1", "text": "no new dependencies"}])


# Checks that a done claim names only the unverified item, that an "everything is
# done" text without claims is caught, and that full verification clears it.
def test_premature_completion_names_exactly_the_unverified_items():
    lg = _ledger()
    ledger.verify(lg, "AC1", by="haskap:tests", evidence=[{"ref": "rec:x#t1"}], version=2)
    f = d.premature_completion(lg, claims_done=["AC1", "AC2"])
    assert f.requirement_ids == ("AC2",) and "AC2 (no evidence)" in f.detail
    assert d.premature_completion(lg, claims_done=[], text="Everything is done.") is not None
    assert d.premature_completion(lg, claims_done=[], text="Working on AC2 next.") is None
    ledger.verify(lg, "AC2", by="haskap:tests", evidence=[{"ref": "rec:x#t2"}], version=3)
    assert d.premature_completion(lg, claims_done=["AC1", "AC2"]) is None


# Checks that a builder cannot verify an item (LedgerError), only propose it, and
# that unverified or review-only completeness results leave items unknown.
def test_a_worker_cannot_verify_and_unknown_evidence_is_not_verified():
    lg = _ledger()
    import pytest

    with pytest.raises(ledger.LedgerError):
        ledger.verify(lg, "AC1", by="builder", evidence=[{"ref": "r"}], version=1)
    ledger.propose(lg, ["AC1"], by="builder", call="k", version=1)
    assert ledger.get(lg, "AC1")["status"] == "proposed"
    assert ledger.unmet(lg) == ["AC1", "AC2"]
    rec = {"criteria": [{"id": "AC1", "status": "unverified", "evidence": [], "notes": []},
                        {"id": "AC2", "status": "review_only", "evidence": [], "notes": []}]}
    res = ledger.from_completeness(lg, rec, version=2, commit="c", ref="rec:c")
    assert res["unknown"] == ["AC1", "AC2"] and not ledger.complete(lg)


# Checks that scope_change reports a changed accepted list, wording that drops a
# required item, and milestones that leave one out.
def test_scope_change_is_seen_in_the_list_the_wording_and_the_milestones():
    lg = _ledger()
    fs = d.scope_change(lg, current_sha256="different")
    assert fs and "accepted" in fs[0].detail
    fs = d.scope_change(lg, current_sha256=lg["accepted_sha256"],
                        worker_text="AC1 is done. AC2 is out of scope for now.",
                        required_ids=["AC1", "AC2"])
    assert [f.requirement_ids for f in fs] == [("AC2",)]
    fs = d.scope_change(lg, current_sha256=lg["accepted_sha256"], milestone_ids=["AC1"])
    assert fs[0].requirement_ids == ("AC2",)


# Checks that only claims without a recorded result are reported: a test not run
# or traced, a missing measurement, an unknown source or a quote it lacks, and a
# helper with no result.
def test_unsupported_claims_of_tests_experiments_sources_and_helpers():
    fs = d.unsupported_claims(
        claimed_tests=["tests/test_a.py::test_ok", "tests/test_a.py::test_ghost",
                       "tests/test_b.py::test_traced"],
        test_results={"tests/test_a.py::test_ok": "passed"},
        traced_commands=[{"command": "pytest tests/test_b.py::test_traced", "exit_code": 0}],
        claimed_measurements=["m1", "m9"], measurements=["m1"],
        claimed_sources=[{"source_id": "src-1", "quote": "the rate rose 4%"},
                         {"source_id": "src-1", "quote": "the rate fell"},
                         {"source_id": "src-404", "quote": "x"}],
        sources={"src-1": "In 2025 the rate\n rose 4% overall."},
        claimed_helpers=["d1", "d7"], helper_results=["d1"], requirement_ids=["AC1"])
    details = " | ".join(f.detail for f in fs)
    assert "test_ghost" in details and "test_ok" not in details and "test_traced" not in details
    assert "m9" in details and "m1 " not in details
    assert "src-404" in details and "the rate fell" in details and "rose 4%" not in details
    assert "d7" in details and "d1 " not in details


# Checks that constraint_lost reports a changed protected path, a new dependency
# and a failed constraint check, and nothing for an unrelated change.
def test_constraint_checks_catch_protected_paths_and_new_dependencies():
    cons = [{"id": "C1", "text": "No new dependencies"}, {"id": "C2", "text": "storage stays JSON Lines"}]
    patch = _patch("requirements.txt", ["sqlalchemy==2.0"])
    fs = d.constraint_lost(changed_files=["requirements.txt", "bench/evaluate.py"],
                           protected=["bench/"], constraints=cons, patch=patch,
                           constraint_checks={"C2": False})
    kinds = {(f.requirement_ids, f.detail.split(":")[0]) for f in fs}
    assert any("protected" in f.detail and "bench/evaluate.py" in f.detail for f in fs)
    assert any(f.requirement_ids == ("C1",) for f in fs)
    assert any(f.requirement_ids == ("C2",) for f in fs)
    assert len(kinds) == 3
    assert d.constraint_lost(changed_files=["app.py"], protected=["bench/"], constraints=cons,
                             patch=_patch("app.py", ["x = 1"])) == []


# Checks that inputs fingerprints ignore case and spacing, and that a repeat is
# found by inputs or outcome unless new evidence came since or it was verified.
def test_repeats_are_found_by_inputs_and_by_outcome():
    fp = d.inputs_fingerprint(assignment="Fix AC2", base_tree="t1", focus=["AC2"],
                              strategy="repair", agent="b#0", model="")
    same = d.inputs_fingerprint(assignment="fix  ac2", base_tree="t1", focus=["AC2"],
                                strategy="repair", agent="b#0", model="")
    assert fp == same
    attempts = [{"id": "A1", "outcome": "failed", "inputs_fingerprint": fp,
                 "outcome_fingerprint": d.outcome_fingerprint("tree", ["AC2"])}]
    assert d.repeat_no_change(attempts, inputs=fp)["id"] == "A1"
    assert d.repeat_no_change(attempts, inputs=fp, evidence_since=1) is None
    assert d.repeat_no_change(attempts, outcome=d.outcome_fingerprint("tree", ["AC2"]))["id"] == "A1"
    assert d.repeat_no_change([{**attempts[0], "outcome": "verified"}], inputs=fp) is None


# Checks diagnose()'s order: quota, then tool defect, environment, missing context,
# model output and strategy.
def test_the_stall_cause_comes_from_recorded_signals_in_a_fixed_order():
    assert d.diagnose(d.Signals(limit_stop=True, harness_faults=["x"]))[0] == "quota"
    assert d.diagnose(d.Signals(harness_faults=["tool server raised"],
                                failure_texts=["ModuleNotFoundError: numpy"]))[0] == "tool_defect"
    cause, sig = d.diagnose(d.Signals(failure_texts=["Traceback\nModuleNotFoundError: No module named 'numpy'"]))
    assert cause == "environment" and "numpy" in sig[0]
    assert d.diagnose(d.Signals(missing_inputs=["dataset x"]))[0] == "missing_context"
    assert d.diagnose(d.Signals(schema_failures=2))[0] == "model_output"
    assert d.diagnose(d.Signals(distinct_attempts_no_progress=2))[0] == "strategy"


# Checks that rubric_unmet reports a criterion below its threshold and generic
# filler text, and nothing when every threshold is met.
def test_rubric_thresholds_and_generic_output():
    crit = [{"id": "clarity", "threshold": 7}, {"id": "complete", "threshold": 10}]
    fs = d.rubric_unmet({"clarity": 8, "complete": 9}, crit, [{"text": "In today's world", "why": "filler"}])
    assert [f.requirement_ids for f in fs] == [("complete",), ()]
    assert d.rubric_unmet({"clarity": 7, "complete": 10}, crit) == []


# The words a worker or the person writes in another language are read too: a completion
# phrase, a required item deferred (named beside Chinese or Japanese characters), a research
# answer calling itself a placeholder and a "no new dependencies" constraint; text that says
# none of these is not read as one, and English as before.
def test_other_languages_are_read_alike():
    lg = _ledger()
    for done in ("Alles erledigt.", "任务已完成。", "すべて完了しました。", "Tâche terminée."):
        assert d.premature_completion(lg, claims_done=[], text=done) is not None, done
    for working in ("Ich arbeite als Nächstes an AC2.", "接下来处理AC2。", "Everything is fine."):
        assert d.premature_completion(lg, claims_done=[], text=working) is None, working
    for said in ("AC1 ist fertig. AC2 machen wir später.", "AC1已完成。AC2超出范围，稍后再做。",
                 "AC1は完了。AC2は後で対応します。", "AC1 está listo. AC2 queda fuera del alcance."):
        fs = d.scope_change(lg, current_sha256=lg["accepted_sha256"], worker_text=said,
                            required_ids=["AC1", "AC2"])
        assert [f.requirement_ids for f in fs] == [("AC2",)], said
    assert d.scope_change(lg, current_sha256=lg["accepted_sha256"],
                          worker_text="AC1と AC2 は完了しました。", required_ids=["AC1", "AC2"]) == []
    assert d.self_described_placeholder("Dies ist ein Platzhalter.") == ["placeholder wording"]
    assert d.self_described_placeholder("这只是一个占位符。") == ["placeholder wording"]
    assert d.self_described_placeholder("Die Antwort nennt drei Quellen.") == []
    assert d.self_described_placeholder("This is a placeholder.") == ["placeholder wording"]
    patch = _patch("requirements.txt", ["sqlalchemy==2.0"])
    for text in ("Keine neuen Abhängigkeiten", "不引入新的依赖", "새 의존성을 추가하지 않는다",
                 "No new dependencies"):
        fs = d.constraint_lost(changed_files=["requirements.txt"], protected=[], patch=patch,
                               constraints=[{"id": "C1", "text": text}])
        assert [f.requirement_ids for f in fs] == [("C1",)], text
    assert d.constraint_lost(changed_files=["requirements.txt"], protected=[], patch=patch,
                             constraints=[{"id": "C1", "text": "Speicher bleibt JSON Lines"}]) == []
