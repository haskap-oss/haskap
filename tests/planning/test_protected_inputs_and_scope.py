# tests/planning/test_protected_inputs_and_scope.py
# Purpose: Checks the task check's rules on protected inputs beyond a ticket's shape, and that the
#   ticket file records them.
# Used by: pytest (scripts/run_tests.py collects it).
# Protected inputs are stated one way: a file the person said not to change is under
# `protected_files`, never also under the files the task changes or creates, and a promise that a
# file stays unchanged is never made for one the task changes. The ticket file carries them,
# its limitations, and the earlier version a revision replaces. The fixture repository holds two
# placeholder source ZIPs.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.decide import ticket_doc, ticket_gate
from harness.models import Ticket

ROOT = Path(__file__).resolve().parents[2]
ZIPS = ("sample_276_step.zip", "sample_harder_40_step.zip")
CREATES = ("defectgen/__init__.py", "defectgen/generator.py", "tests/test_generator.py")


# Provides a git repository holding the two placeholder source archives in ZIPS (empty ZIP files).
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "caddefect"
    r.mkdir()
    for z in ZIPS:
        (r / z).write_bytes(b"PK\x05\x06" + b"\0" * 18)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    return r


# Builds a T-1 ticket for a STEP defect generator that creates CREATES, with fields overridden.
def _ticket(**kw) -> Ticket:
    base = {"id": "T-1", "problem": "Build a local tool that writes realistic defective copies of "
            "the STEP models in the two archives.",
            "definition_of_done": "1. Each generated file carries the defect it names. "
            "2. The suite passes.", "new_files": CREATES}
    return Ticket(**{**base, **kw})


# Runs `ticket_gate.validate` on the ticket against the repository (at most 40 files).
# Returns: {check: detail} for each problem found.
def _problems(ticket: Ticket, repo: Path, promises: str = "") -> dict[str, str]:
    v = ticket_gate.validate(ticket=ticket, repo=repo, max_files=40, promises=promises)
    return {p.check: p.detail for p in v.problems}


# Both source archives listed as changed files, with a verification promising they stay
# byte-for-byte unchanged, is refused as `unchanged_but_changed`; the reason names
# `protected_files`.
def test_the_screenshot_s_proposal_is_refused_with_a_reason_the_planner_can_fix(repo):
    bad = _ticket(expected_files=ZIPS)
    found = _problems(bad, repo, promises="a test that the source zips are byte-for-byte "
                                          "unchanged after a run")
    assert "unchanged_but_changed" in found
    assert "sample_276_step.zip" in found["unchanged_but_changed"]
    assert "protected_files" in found["unchanged_but_changed"], "the reason names the fix"


# A protected file also listed as changed, or a new file under a protected path, is refused.
def test_a_protected_input_also_listed_as_changed_or_created_is_refused(repo):
    found = _problems(_ticket(expected_files=ZIPS[:1], protected_files=ZIPS), repo)
    assert "protected_conflict" in found and ZIPS[0] in found["protected_conflict"]
    inside = _problems(_ticket(new_files=(*CREATES, "inputs/new.step"),
                               protected_files=("inputs",)), repo)
    assert "protected_conflict" in inside or "protected_exists" in inside


# A definition of done promising a named file is never modified, without protecting it, is refused
# as `unchanged_not_protected`.
def test_a_promise_that_a_named_file_stays_unchanged_needs_it_protected(repo):
    found = _problems(_ticket(definition_of_done="1. sample_276_step.zip is never modified. "
                                                 "2. The generator writes new files."), repo)
    assert "unchanged_not_protected" in found and ZIPS[0] in found["unchanged_not_protected"]


# The archives protected (not changed), with the same unchanged promise, pass the check.
def test_the_corrected_proposal_passes(repo):
    good = _ticket(protected_files=ZIPS,
                   definition_of_done="1. Each generated file carries the defect it names. "
                                      "2. sample_276_step.zip and sample_harder_40_step.zip stay "
                                      "byte-for-byte unchanged. 3. The suite passes.")
    v = ticket_gate.validate(ticket=good, repo=repo, max_files=40,
                             promises="a test that the source zips are byte-for-byte unchanged")
    assert v.valid, v.report()


# A protected path that does not exist, or that leaves the repository, is refused.
def test_a_protected_input_must_exist_and_stay_inside_the_repository(repo):
    found = _problems(_ticket(protected_files=("missing.zip", "../outside.zip")), repo)
    assert "protected_exists" in found and "protected_path" in found


# Outputs written as new files and protected inputs promised never modified, in one sentence,
# raise no problem: the promise about outputs is not read as one about the inputs.
def test_outputs_promised_new_and_inputs_promised_unchanged_are_told_apart(repo):
    good = _ticket(protected_files=ZIPS,
                   definition_of_done="1. Outputs are written as new files under out/; the "
                                      "inputs are never modified. 2. The suite passes.")
    assert _problems(good, repo) == {}


# ------------------------------------------------------------------ the ticket file

# A written ticket parses back with its protected files and limitations, and `revision_of` reads
# the earlier version it names; a plain ticket has neither.
def test_the_ticket_file_carries_protected_inputs_limitations_and_the_version_it_revises(tmp_path):
    t = _ticket(protected_files=ZIPS, limitations=("No 3D preview.",))
    path = ticket_doc.write(t, tmp_path, source="spec", revises=str(tmp_path / "0001-T-1.md"),
                            revises_sha256="ab" * 32)
    text = path.read_text()
    parsed, _ = ticket_doc.parse(text)
    assert parsed.protected_files == ZIPS and parsed.limitations == ("No 3D preview.",)
    assert ticket_doc.revision_of(text) == {"name": "0001-T-1.md", "sha256": "ab" * 32}
    plain = ticket_doc.write(_ticket(), tmp_path)
    assert ticket_doc.revision_of(plain.read_text()) == {}
    assert ticket_doc.parse(plain.read_text())[0].protected_files == ()


