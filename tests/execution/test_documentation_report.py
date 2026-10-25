# tests/execution/test_documentation_report.py
# Purpose: Checks that the Documentation role's report keeps its evidence rules: every
#   statement has a source, and every unverified check says why.
# Used by: pytest (scripts/run_tests.py collects it).
# Covers the structured report (harness.agents.schemas.DocumentationOut) and the
# instructions that ask for it (harness/catalog/profiles/documentation.yaml).

from __future__ import annotations

import pytest

from harness import catalog
from harness.agents import schemas as S
from harness.subscription import schema as strict_schema


# Returns: a DocumentationOut validated from the given fields.
def _report(**kw) -> S.DocumentationOut:
    return S.DocumentationOut(**kw)


# A statement with a blank source is dropped from statements and recorded as an
# uncertainty marked NO_SOURCE.
def test_a_statement_without_a_source_is_recorded_as_an_uncertainty_not_as_a_statement():
    out = _report(statements=[
        {"file": "README.md", "statement": "make lint runs ruff", "source": "Makefile:12"},
        {"file": "README.md", "statement": "the port is 8000", "source": "  "},
    ])
    assert [s.statement for s in out.statements] == ["make lint runs ruff"]
    assert all(s.source.strip() for s in out.statements)
    assert out.uncertainties == [f"README.md: the port is 8000 ({S.NO_SOURCE})"]


# A not_run check keeps its given note, and one without a note gets NO_REASON.
def test_an_unverified_check_always_carries_a_reason():
    out = _report(checks=[
        {"check": "command", "target": "make deploy", "result": "not_run",
         "note": "needs the deployment credentials"},
        {"check": "example", "target": "curl https://api.example.com", "result": "not_run"},
        {"check": "link", "target": "docs/setup.md", "result": "passed", "note": "exists"},
    ])
    notes = {c.target: c.note for c in out.checks}
    assert notes["make deploy"] == "needs the deployment credentials"
    assert notes["curl https://api.example.com"] == S.NO_REASON
    assert all(c.note.strip() for c in out.checks if c.result == "not_run")


# Validating a dumped report again (as a resume reads a recorded answer) gives the same
# report, with the unsourced statement's uncertainty recorded once.
def test_reading_a_report_again_changes_nothing():
    out = _report(statements=[{"file": "a.md", "statement": "x", "source": ""}],
                  checks=[{"check": "command", "target": "make x", "result": "not_run"}])
    again = S.DocumentationOut.model_validate(out.model_dump(mode="json"))
    assert again.model_dump() == out.model_dump()
    assert len(again.uncertainties) == 1


# The strict schema the model is given (as the plan runtimes receive it) has each part of
# the account, check results that include not_run and unverified, and a required source
# on statements.
@pytest.mark.parametrize("field", ["statements", "checks", "uncertainties", "outside_docs",
                                   "unchanged_because"])
def test_the_report_has_a_place_for_each_kind_of_evidence(field):
    sch = strict_schema.strict(S.DocumentationOut)
    assert field in sch["properties"], field
    checks = sch["$defs"]["DocCheckOut"]["properties"]
    assert "not_run" in str(checks["result"]) and "unverified" in str(checks["result"])
    assert "source" in sch["$defs"]["DocStatementOut"]["required"]


# The documentation profile's instructions contain each authoring rule, compared with
# whitespace collapsed.
def test_the_instructions_state_the_authoring_rules():
    text = " ".join(catalog.catalog().profiles["documentation"].instructions.split())
    for words in ("Change only the documents the change affects",
                  "Leave other text and other documents unchanged",
                  "Do not put source citations in the documents",
                  "only when it needs no credentials, no network access",
                  "with the reason it is unverified",
                  "Never report a check as passed that you did not run",
                  "including code that does not do what it should",
                  "When the change affects no documented behaviour, change nothing",
                  "Do not use em dashes"):
        assert words in text, words
