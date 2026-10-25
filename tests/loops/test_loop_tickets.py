# tests/loops/test_loop_tickets.py
# Purpose: Checks a loop's protected inputs in the ticket file: constraints, a
#   fixed evaluator and a rubric.
# Used by: pytest (scripts/run_tests.py collects it).
#
# They are parsed from the ticket file and rendered back unchanged, and the ticket
# check refuses an evaluator or rubric whose files are not protected inputs, so no
# candidate can change what scores it.

from __future__ import annotations

import pytest

from harness.decide import ticket_doc
from harness.decide.ticket_gate import validate
from harness.models import EvaluatorSpec, Ticket

EV = EvaluatorSpec(command="python bench/evaluate.py", metric="seconds", direction="min",
                   target=0.01, min_delta=0.001, repeats=7, files=("bench/evaluate.py", "bench/data.json"),
                   tests=("tests/test_unique.py",))


# Builds a loop Ticket with constraints, the EV evaluator and a rubric; keyword
# arguments override fields.
def _ticket(**kw) -> Ticket:
    base = {"id": "T-9", "problem": "Make unique() faster.", "definition_of_done": "Faster, same output.",
                "expected_files": ("unique.py",), "acceptance_criteria": ("keeps first-seen order",),
                "protected_files": ("bench/", "tests/test_unique.py", "rubric.yaml"),
                "constraints": ("No new dependencies", "Storage stays JSON Lines"), "evaluator": EV,
                "rubric": "rubric.yaml"}
    return Ticket(**{**base, **kw})


# Checks that constraints, evaluator and rubric render into the ticket file and
# parse back equal.
def test_loop_sections_round_trip_through_the_ticket_file():
    t = _ticket()
    text = ticket_doc.render(t)
    assert "## Constraints\n\n- C1: No new dependencies\n- C2: Storage stays JSON Lines" in text
    back, _ = ticket_doc.parse(text)
    assert back.constraints == t.constraints and back.evaluator == EV and back.rubric == "rubric.yaml"


# Checks that ticket_doc.parse raises TicketDocError for a non-numeric repeats value
# and for an unknown evaluator key.
def test_an_evaluator_line_that_does_not_read_is_refused():
    text = ticket_doc.render(_ticket()).replace("- repeats: 7", "- repeats: seven")
    with pytest.raises(ticket_doc.TicketDocError, match="repeats"):
        ticket_doc.parse(text)
    text = ticket_doc.render(_ticket()).replace("- metric: seconds", "- score_with: vibes")
    with pytest.raises(ticket_doc.TicketDocError):
        ticket_doc.parse(text)


# Provides a temporary repository holding the evaluator, its data, the test file,
# the source file and the rubric named by _ticket().
@pytest.fixture
def repo(tmp_path):
    (tmp_path / "bench").mkdir()
    (tmp_path / "bench" / "evaluate.py").write_text("print(1)\n")
    (tmp_path / "bench" / "data.json").write_text("[]\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_unique.py").write_text("def test_x():\n    pass\n")
    (tmp_path / "unique.py").write_text("def unique(xs):\n    return xs\n")
    (tmp_path / "rubric.yaml").write_text("criteria: []\n")
    return tmp_path


# Checks that validate() reports loop_inputs_unprotected, naming the evaluator and
# rubric files, when they are not in protected_files, and not when they are.
def test_unprotected_evaluator_or_rubric_files_are_refused(repo):
    ok = validate(ticket=_ticket(), repo=repo, max_files=10)
    assert not [p for p in ok.problems if p.check == "loop_inputs_unprotected"]
    loose = validate(ticket=_ticket(protected_files=("tests/test_unique.py",)), repo=repo, max_files=10)
    found = [p for p in loose.problems if p.check == "loop_inputs_unprotected"]
    assert found and "bench/evaluate.py" in found[0].detail and "rubric.yaml" in found[0].detail
    assert not loose.valid
