# tests/execution/test_newer_base_requirements.py
# Purpose: Checks how starting again from a newer commit treats requirement changes
#   (harness.runtime.newer_base.requirements and requirement_scope): the comparison with the
#   task file the earlier run approved, what is offered ticked, and review reuse.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/execution/test_newer_base_requirements_run.py imports FLOOR, LEGACY, NEW and V1.
# Runs on a real paused copy (the `paused` fixture from tests/storage/test_workcopy_state.py)
# and the records a run writes. The whole journey, through the page and real sandboxed runs,
# is tests/execution/test_newer_base_requirements_run.py.

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from harness.runtime import newer_base
from tests.storage.test_workcopy_state import paused  # noqa: F401 - fixture

FLOOR = "test_paginate.py::test_floors"
LEGACY = "test_paginate.py::test_legacy_pages"
NEW = "test_paginate.py::test_empty_is_one_page"


# Returns: the text of task file T-1 with `problem` and, when `changes` is not empty, a
# Requirement changes section of (test id, old, new) lines.
def ticket(changes: list[tuple[str, str, str]], problem: str = "Pages must round up.") -> str:
    return ("# T-1: total_pages drops the final partial page.\n\n"
            "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
            f"## Problem\n\n{problem}\n\n## Expected files\n\n- src/paginate.py\n\n"
            "## Definition of done\n\n1. The suite passes.\n\n## Notes\n\n(none)\n"
            + ("\n## Requirement changes\n\n"
               + "".join(f"- {i}: {old} -> {new}\n" for i, old, new in changes) if changes else ""))


V1 = [(FLOOR, "floors", "rounds up"), (LEGACY, "legacy pages exist", "removed")]


# Writes the earlier run's audit.jsonl as `harness run` writes it: its run_start and, when the
# task file declares any, its requirement changes with those in `approved` marked approved.
# Returns: the task file's sha256.
def started(run_dir: Path, path: Path, approved: list[str]) -> str:
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    from harness.decide import ticket_doc

    parsed, _ = ticket_doc.parse(data.decode())
    declared = [c.model_dump() for c in parsed.requirement_changes]
    lines = [{"event": "run_start", "ticket_path": str(path), "objective": "",
              "resumed_from": "", "ticket_sha256": sha}]
    if declared:
        lines.append({"event": "requirement_changes", "ticket_path": str(path),
                      "ticket_sha256": sha, "declared": declared,
                      "approved": [c for c in declared if c["test_id"] in approved]})
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
    return sha


# An unchanged task file is reported unchanged and offers ticked only what the earlier run
# approved.
def test_the_same_task_file_offers_the_earlier_approval_ticked_only(paused, tmp_path):  # noqa: F811
    t = tmp_path / "0001-T-1.md"
    t.write_text(ticket(V1))
    sha = started(paused["run_dir"], t, [FLOOR, LEGACY])
    r = newer_base.requirements(paused["run_dir"])
    assert r["state"] == "unchanged" and r["ticket_sha256"] == r["from_ticket_sha256"] == sha
    assert (r["changed"], r["added"], r["removed"]) == ([], [], [])
    assert r["prefill"] == [FLOOR, LEGACY]
    # Only what was approved then is offered ticked.
    started(paused["run_dir"], t, [FLOOR])
    assert newer_base.requirements(paused["run_dir"])["prefill"] == [FLOOR]


# Changed, added and removed requirements are each named, nothing is offered ticked, and the
# builders' brief names all three.
def test_changed_added_and_removed_requirements_are_named_and_nothing_is_prefilled(paused, tmp_path):  # noqa: F811
    t = tmp_path / "0001-T-1.md"
    t.write_text(ticket(V1))
    sha1 = started(paused["run_dir"], t, [FLOOR, LEGACY])
    t.write_text(ticket([(FLOOR, "floors", "rounds up, and never below one page"),
                         (NEW, "no pages for no items", "one page for no items")]))
    r = newer_base.requirements(paused["run_dir"])
    assert r["state"] == "changed" and r["from_ticket_sha256"] == sha1
    assert r["ticket_sha256"] == hashlib.sha256(t.read_bytes()).hexdigest() != sha1
    [ch] = r["changed"]
    assert (ch["test_id"], ch["was_new"], ch["new"]) == (
        FLOOR, "rounds up", "rounds up, and never below one page")
    assert [c["test_id"] for c in r["added"]] == [NEW]
    assert [c["test_id"] for c in r["removed"]] == [LEGACY]
    assert r["from_approved"] == [FLOOR, LEGACY] and r["prefill"] == []
    # The plan's builders are told what moved under the earlier change.
    brief = newer_base.brief({"from_base_sha": "a" * 40, "base_sha": "b" * 40,
                              "requirements": {k: r[k] for k in ("state", "changed", "added",
                                                                 "removed")}})
    assert FLOOR in brief and NEW in brief and LEGACY in brief


# A task file whose text changed but whose requirement changes did not is text_changed and
# offers nothing ticked.
def test_another_text_with_the_same_changes_must_be_approved_again(paused, tmp_path):  # noqa: F811
    t = tmp_path / "0001-T-1.md"
    t.write_text(ticket(V1))
    started(paused["run_dir"], t, [FLOOR, LEGACY])
    t.write_text(ticket(V1, problem="Pages must round up. Also see the tracker."))
    r = newer_base.requirements(paused["run_dir"])
    assert r["state"] == "text_changed" and r["prefill"] == []
    assert r["ticket_sha256"] != r["from_ticket_sha256"]


# No changes declared then or now is state none; changes declared since are all added; a run
# on an objective has nothing to compare.
def test_none_declared_then_or_now_and_runs_on_an_objective(paused, tmp_path):  # noqa: F811
    t = tmp_path / "0001-T-1.md"
    t.write_text(ticket([]))
    started(paused["run_dir"], t, [])
    r = newer_base.requirements(paused["run_dir"])
    assert r["state"] == "none" and r["declared"] == [] and r["prefill"] == []
    # Declared since: all added, none ticked.
    t.write_text(ticket([V1[0]]))
    r = newer_base.requirements(paused["run_dir"])
    assert r["state"] == "changed" and [c["test_id"] for c in r["added"]] == [FLOOR]
    # A run on an objective has no task file: nothing to compare.
    (paused["run_dir"] / "audit.jsonl").write_text(json.dumps(
        {"event": "run_start", "ticket_path": "", "objective": "fix pages"}) + "\n")
    assert newer_base.requirements(paused["run_dir"]) == {}


# A task file that no longer parses raises NewerBaseError and is the reason starting again
# is refused.
def test_a_task_file_that_no_longer_reads_refuses_starting_again(paused, tmp_path):  # noqa: F811
    t = tmp_path / "0001-T-1.md"
    t.write_text(ticket(V1))
    started(paused["run_dir"], t, [FLOOR])
    t.write_text(ticket(V1) + "- not a requirement change line\n")
    with pytest.raises(newer_base.NewerBaseError, match="does not read"):
        newer_base.requirements(paused["run_dir"])
    assert "does not read" in newer_base.start_again_refusal(paused["run_dir"])


# The requirement scope is the task file digest plus the sorted approved tests, and a review
# is reused only when the requirement approval matches.
def test_a_review_is_reused_only_under_the_same_requirement_approval(paused, tmp_path):  # noqa: F811
    t = tmp_path / "0001-T-1.md"
    t.write_text(ticket(V1))
    sha = started(paused["run_dir"], t, [LEGACY, FLOOR])
    scope = newer_base.requirement_scope(paused["run_dir"])
    assert scope == (sha, tuple(sorted([FLOOR, LEGACY])))
    started(paused["run_dir"], t, [FLOOR])
    assert newer_base.requirement_scope(paused["run_dir"]) == (sha, (FLOOR,)) != scope
    scopes = newer_base.candidate_scopes(paused["run_dir"])
    rec = paused["rec"]
    ok = newer_base.review_reuse_allowed
    assert ok(scopes, 1, "cand-a", rec["base"], rec["tree"])
    # The same candidate under another approval: reviewed again.
    assert not ok(scopes, 1, "cand-a", rec["base"], rec["tree"], requirements_match=False)
