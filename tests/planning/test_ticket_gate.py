# tests/planning/test_ticket_gate.py
# Purpose: Checks the ticket gate (harness.decide.ticket_gate.validate), which refuses a malformed
#   ticket before any builder works on it.
# Used by: pytest (scripts/run_tests.py collects it).
# Covers scope, missing files, the definition of done, referenced symbols (and the false
# positives the symbol check must not raise), and the denylist the pipeline passes it.

from __future__ import annotations

import pytest

from harness.decide.ticket_gate import validate
from harness.models import Ticket


# Provides a repository with src/paginate.py (last_page and Paginator) and a README.
@pytest.fixture
def repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "paginate.py").write_text(
        "def last_page(n, per):\n    return (n // per) - 1\n\n\nclass Paginator:\n    pass\n"
    )
    (tmp_path / "README.md").write_text("# project\n")
    return tmp_path


# Returns: A well-formed ticket on src/paginate.py, with keyword overrides.
def _ticket(**kw):
    base = {
        "id": "T-1",
        "problem": "Fix the off-by-one in `last_page`.",
        "expected_files": ("src/paginate.py",),
        "definition_of_done": "last_page returns the final page; regression test added.",
    }
    return Ticket(**{**base, **kw})


# Returns: The gate's verdict for ticket on repo with the given file limit.
def _validate(ticket, repo, max_files=20):
    return validate(ticket=ticket, repo=repo, max_files=max_files)


# A well-formed ticket passes.
def test_a_well_formed_ticket_passes(repo):
    assert _validate(_ticket(), repo).valid


# A ticket naming a file that does not exist fails files_exist.
def test_nonexistent_file_is_rejected(repo):
    v = _validate(_ticket(expected_files=("src/nope.py",)), repo)
    assert not v.valid
    assert any(p.check == "files_exist" for p in v.problems)


# A ticket with no expected files fails the scope check.
def test_empty_scope_is_rejected(repo):
    v = _validate(_ticket(expected_files=()), repo)
    assert not v.valid
    assert any(p.check == "scope" for p in v.problems)


# A ticket naming more files than the limit fails the scope check.
def test_scope_beyond_the_gate_limit_is_rejected(repo):
    files = tuple(f"src/f{i}.py" for i in range(30))
    v = _validate(_ticket(expected_files=files), repo, max_files=20)
    assert not v.valid
    assert any(p.check == "scope" for p in v.problems)


# A ticket with no definition of done is refused.
def test_missing_definition_of_done_is_rejected(repo):
    v = _validate(_ticket(definition_of_done=""), repo)
    assert not v.valid
    assert any(p.check == "definition_of_done" for p in v.problems)


# A definition of done too short to check is refused.
def test_uncheckably_short_definition_of_done_is_rejected(repo):
    v = _validate(_ticket(definition_of_done="fix it"), repo)
    assert not v.valid
    assert any(p.check == "definition_of_done" for p in v.problems)


# A backticked reference to a class that exists is accepted.
def test_real_class_reference_is_accepted(repo):
    assert _validate(_ticket(problem="Fix `Paginator` bounds."), repo).valid


# A ticket scoped to non-Python files is not symbol-checked for its backticked words.
def test_non_python_files_do_not_trigger_symbol_checking(repo):
    v = _validate(
        _ticket(
            problem="Document the `--verbose` behaviour.",
            expected_files=("README.md",),
        ),
        repo,
    )
    assert v.valid, v.report()


# Every problem is reported at once, not only the first.
def test_all_problems_are_reported_at_once(repo):
    v = _validate(
        _ticket(expected_files=("src/nope.py",), definition_of_done=""), repo
    )
    checks = {p.check for p in v.problems}
    assert {"files_exist", "definition_of_done"} <= checks


# A backticked filename (paginate.py, test_paginate.py) is not read as a missing symbol.
def test_a_backticked_filename_is_not_a_missing_symbol(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "paginate.py").write_text("def total_pages(items, per_page):\n    return 1\n")
    verdict = validate(
        ticket=Ticket(
            id="T-1",
            problem="`total_pages` in `paginate.py` uses floor division, so "
                    "`paginate.py` drops the final partial page.",
            expected_files=("src/paginate.py",),
            definition_of_done="total_pages returns the ceiling; a regression "
                               "test in `test_paginate.py` covers it.",
        ),
        repo=tmp_path,
        max_files=10,
    )
    assert verdict.valid, [p.detail for p in verdict.problems]


# A misspelled symbol beside a backticked filename is still caught.
def test_a_genuinely_missing_symbol_is_still_caught(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "paginate.py").write_text("def total_pages(items, per_page):\n    return 1\n")
    verdict = validate(
        ticket=Ticket(
            id="T-1",
            problem="`totl_pages` in `paginate.py` is wrong and drops a page.",
            expected_files=("src/paginate.py",),
            definition_of_done="It returns the ceiling of the division instead.",
        ),
        repo=tmp_path,
        max_files=10,
    )
    assert not verdict.valid
    assert any(p.check == "symbols_exist" for p in verdict.problems)


# --------------------------------------------------- the denylist, checked here

DENY = ("harness/decide/**", "vendor/**", ".env*")


# A ticket scoped to a denylisted path is refused before any model call, naming the path and the
# matching pattern, so no builder spends a run on a path the guard will deny.
def test_a_ticket_naming_a_denylisted_path_is_refused_before_any_model_call(repo):
    (repo / "harness" / "decide").mkdir(parents=True)
    (repo / "harness" / "decide" / "gate.py").write_text("X = 1\n")
    v = validate(ticket=_ticket(expected_files=("harness/decide/gate.py",)),
                 repo=repo, max_files=20, denylist=DENY)
    assert not v.valid
    [p] = [p for p in v.problems if p.check == "scope_denylisted"]
    assert "harness/decide/gate.py" in p.detail
    assert "harness/decide/**" in p.detail, "the refusal does not name the pattern"


# A path outside the denylist is unaffected.
def test_an_allowed_path_is_unaffected_by_the_denylist(repo):
    assert validate(ticket=_ticket(), repo=repo, max_files=20,
                    denylist=DENY).valid


# With no denylist (the parameter's empty default) there is no denylist refusal.
def test_no_denylist_means_no_scope_refusal(repo):
    (repo / "harness" / "decide").mkdir(parents=True)
    (repo / "harness" / "decide" / "gate.py").write_text("X = 1\n")
    v = validate(ticket=_ticket(expected_files=("harness/decide/gate.py",)),
                 repo=repo, max_files=20)
    assert not [p for p in v.problems if p.check == "scope_denylisted"]


# ------------------------------------------- symbols_exist false positives

# Filenames in languages this project is not written in (C#, Kotlin, Swift, PHP) are not symbols.
def test_a_filename_in_a_language_the_list_forgot_is_not_a_symbol(repo):
    v = _validate(_ticket(
        problem="Recognise `FooTests.cs`, `FooTest.kt`, `Foo.swift` and "
                "`FooTest.php` as test files."), repo)
    assert not [p for p in v.problems if p.check == "symbols_exist"], v.report()


# A quoted substring in a ticket about matching behaviour is not a symbol.
def test_a_quoted_substring_is_not_a_symbol(repo):
    v = _validate(_ticket(
        problem="A bare `spec` substring is not enough, and it must not match "
                "on a `test` substring either."), repo)
    assert not [p for p in v.problems if p.check == "symbols_exist"], v.report()


# A symbol defined elsewhere in the repository, outside the expected files, counts as a reference.
def test_a_symbol_defined_elsewhere_in_the_repository_is_a_reference(repo):
    (repo / "other.py").write_text("def helper_defined_elsewhere():\n    return 1\n")
    v = _validate(_ticket(
        problem="Fix `last_page`; it is called by `helper_defined_elsewhere`."), repo)
    assert not [p for p in v.problems if p.check == "symbols_exist"], v.report()


# An identifier-shaped string literal in the repository (an audit reason) counts as defined.
def test_an_identifier_shaped_string_literal_counts_as_defined(repo):
    (repo / "events.py").write_text('REASON = "no_suite_at_base"\n')
    v = _validate(_ticket(
        problem="Fix `last_page` so the exemption records `no_suite_at_base`."), repo)
    assert not [p for p in v.problems if p.check == "symbols_exist"], v.report()


# Python keywords quoted in a ticket (continue, break, raise, pass, del) are not missing functions.
def test_a_keyword_of_the_language_is_not_a_missing_function(repo):
    v = _validate(_ticket(
        problem="Fix `last_page`: the loop should `continue` rather than "
                "`break`, and the `except` arm must `raise` instead of "
                "`pass`, so nothing is silently `del`eted."), repo)
    assert not [p for p in v.problems if p.check == "symbols_exist"], v.report()


# The keyword exclusions cover every Python keyword and soft keyword, read from the language.
def test_the_keyword_exclusions_come_from_the_language(repo):
    import keyword

    from harness.decide import ticket_gate

    missing = {k.lower() for k in keyword.kwlist + keyword.softkwlist} - {
        s.lower() for s in ticket_gate._NOT_SYMBOLS}
    assert not missing, f"keywords a ticket cannot quote: {sorted(missing)}"


# A genuinely invented symbol is still caught and named.
def test_a_genuinely_invented_symbol_is_still_caught(repo):
    v = _validate(_ticket(
        problem="Fix `last_page` by calling `frobnicate_the_paginator_xyz`."), repo)
    [p] = [p for p in v.problems if p.check == "symbols_exist"]
    assert "frobnicate_the_paginator_xyz" in p.detail


# Every ticket_gate.validate call in harness/pipeline.py passes denylist=, since an empty default
# fails open.
# The pipeline wires the config denylist into the gate: run_ticket refuses a ticket scoped to a
# denylisted path (".github/**" in the config fixture) before any builder runs, with the denylist
# flowing only from config.gate.denylist_paths — this test never supplies it, so it proves the
# wiring, not validate() itself. (A missing file would also be ticket_invalid, so the
# scope_denylisted reason is asserted specifically.)
def test_run_ticket_wires_the_config_denylist_into_the_gate(config, tmp_path):
    import asyncio

    from harness.pipeline import run_ticket
    from harness.record.audit import AuditLog
    from tests.execution.test_pipeline import _approaches, _stages

    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    stages, builds_seen = _stages()
    audit = AuditLog(tmp_path, "run-deny")
    outcome = asyncio.run(run_ticket(
        ticket=_ticket(expected_files=(".github/workflows/ci.yml",)),
        approaches=_approaches(), config=config, stages=stages, audit=audit, human_approved=True))
    assert outcome.status == "ticket_invalid", outcome
    assert builds_seen == [], "a denylisted ticket must be refused before any builder runs"
    problems = [p for e in audit.entries() if e.get("event") == "ticket_rejected"
                for p in (e.get("problems") or [])]
    assert any(p.get("check") == "scope_denylisted" for p in problems), (
        "the config denylist did not reach the gate (no scope_denylisted refusal)")
    assert any(".github/workflows/ci.yml" in (p.get("detail") or "") for p in problems), problems


# The investigation stage (pipeline.run_investigation) has no behavioral twin here; validate()'s
# denylist default is fail-open, so a scoped structural guard keeps that call from dropping it.
def test_the_investigation_stage_passes_the_denylist():
    import ast
    from pathlib import Path

    tree = ast.parse((Path(__file__).resolve().parents[2] / "harness/pipeline.py").read_text())
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "run_investigation")
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and ast.unparse(n.func).endswith("ticket_gate.validate")]
    assert calls, "run_investigation no longer calls ticket_gate.validate"
    for call in calls:
        assert "denylist" in {k.arg for k in call.keywords}, (
            f"pipeline.py line {call.lineno}: run_investigation calls validate without denylist=")
