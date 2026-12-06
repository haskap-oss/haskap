# tests/planning/test_acceptance_criteria.py
# Purpose: Checks the task check's rule on acceptance criteria (ticket_gate.criteria_problems).
# Used by: pytest (scripts/run_tests.py collects it).
# A task that changes the repository must come with acceptance criteria (AC1, AC2, ...), each
# testable on its own: one statement, long enough to say what is checked, not a question, not a
# repeat, and naming an observable result instead of "works correctly" or "as expected", in
# English or in the person's language. A report-only task may have none.

from __future__ import annotations

import pytest

from harness.decide import ticket_gate
from harness.models import Ticket

CRITERIA = ["total([1, 2]) returns 3", "total([]) returns 0",
            "The existing test suite passes"]
TICKET = {"id": "T-1", "problem": "total() adds one to the sum of its arguments.",
          "expected_files": ["app.py"],
          "definition_of_done": "total([1, 2]) returns 3 and total([]) returns 0; the suite passes.",
          "new_files": [], "new_symbols": [], "external_names": []}
# Builds the module's T-1 ticket (expected_files as a tuple) with the given fields overridden.
def _ticket(**kw) -> Ticket:
    return Ticket(**{**{k: v for k, v in TICKET.items() if k != "expected_files"},
                     "expected_files": ("app.py",), **kw})


# Returns: (check, detail) for each problem `ticket_gate.criteria_problems` finds in the ticket.
def _checks(ticket: Ticket, change: bool = True) -> list[tuple[str, str]]:
    return [(p.check, p.detail) for p in ticket_gate.criteria_problems(ticket, change=change)]


# ------------------------------------------------------------------ the rule

# A change without criteria (or with only blank entries) is refused as missing; a report-only
# task without criteria, and a change with CRITERIA, have no problems.
def test_a_change_needs_criteria_and_a_report_may_have_none():
    [(check, detail)] = _checks(_ticket())
    assert check == "acceptance_criteria" and "missing" in detail
    assert _checks(_ticket(acceptance_criteria=("  ", ""))) == _checks(_ticket()), \
        "blank entries are not criteria"
    assert _checks(_ticket(), change=False) == []
    assert _checks(_ticket(acceptance_criteria=tuple(CRITERIA))) == []


# Each untestable second criterion is refused as `criterion_untestable`, its detail naming AC2
# and the reason (too short, a question, several criteria, no observable result, a repeat).
@pytest.mark.parametrize("bad, why", [
    ("Fast", "too short"),
    ("Does total() handle an empty list?", "question"),
    ("1. total([1, 2]) returns 3 2. total([]) returns 0", "several criteria"),
    ("The function works correctly for every input", "names no observable result"),
    ("total() behaves as expected", "names no observable result"),
    ("Edge cases such as negatives, floats, etc. are handled", "names no observable result"),
    ("The code is user-friendly", "names no observable result"),
    ("total([1, 2])  RETURNS 3", "repeats AC1"),
])
def test_each_criterion_must_be_testable_and_the_problem_names_it(bad, why):
    [(check, detail)] = _checks(_ticket(acceptance_criteria=(CRITERIA[0], bad, CRITERIA[2])))
    assert check == "criterion_untestable"
    assert detail.startswith("AC2 ") and why in detail, detail


# Concrete criteria with numbers, code, an error type or a command's exit code pass.
def test_concrete_criteria_with_numbers_and_code_pass():
    good = ("`total_pages([1, 2, 3], 2)` returns 2", "per_page below 1 raises ValueError",
            "An empty list has 0 pages.", "Pressing Add one once shows 1",
            "python -m pytest exits 0, including the new tests")
    assert _checks(_ticket(acceptance_criteria=good)) == []


# Criteria in the person's language are checked the same way:
# a short Chinese criterion is not "too short" for having no spaces, a full-width question mark
# ends a question, and vague wording is known in other languages; English is read as before.
@pytest.mark.parametrize("second, why", [
    ("空列表返回零页", ""),
    ("空のリストは0ページを返す", ""),
    ("Eine leere Liste ergibt 0 Seiten", ""),
    ("修复", "too short"),
    ("空列表会返回零页吗？", "question"),
    ("Die Funktion funktioniert korrekt für jede Eingabe", "names no observable result"),
    ("该函数按预期处理所有输入", "names no observable result"),
    ("入力はすべて期待通りに処理される", "names no observable result"),
    ("La fonction fonctionne correctement", "names no observable result"),
    ("Call foo_bar", "too short"),
])
def test_criteria_in_other_languages_are_checked_alike(second, why):
    got = _checks(_ticket(acceptance_criteria=(CRITERIA[0], second, CRITERIA[2])))
    if not why:
        assert got == []
    else:
        [(check, detail)] = got
        assert check == "criterion_untestable" and detail.startswith("AC2 ") and why in detail


