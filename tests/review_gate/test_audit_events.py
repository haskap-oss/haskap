# tests/review_gate/test_audit_events.py
# Purpose: Checks the audit log's vocabulary (harness.record.events): only declared
#   events are written, every declared event, outcome and stage is used by the code,
#   one name per concept, refusal of unreadable logs, and the shared JSONL parsing
#   contract for incomplete and corrupt lines.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Most tests read the event registry and the AST of every harness module instead of
# running a pipeline, so a structural fault (an event never written, a writer that
# bypasses the registry, a concept under two names) fails without a run.

from __future__ import annotations

import ast
import typing
from pathlib import Path

import pytest

from harness.models import Role, Stage
from harness.record import events
from harness.record.audit import AuditLog
from harness.record.observability import Outcome, Span
from tests.support import audit_fixture as F
from tests.support.audit_source import recorded

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "harness"


# Returns (path, parsed AST) for every .py file under harness/.
def _harness_trees():
    return [(p, ast.parse(p.read_text(encoding="utf-8"))) for p in HARNESS.rglob("*.py")]


# ------------------------------------------------------------------ writing

# Checks that AuditLog.record refuses a plain dict with TypeError.
def test_the_log_refuses_anything_but_a_declared_event(tmp_path):
    log = AuditLog(tmp_path, "run-x")
    with pytest.raises(TypeError, match="AuditEvent"):
        log.record({"event": "build", "ticket": "T-1"})  # type: ignore[arg-type]


# Checks that an event without a required field cannot be constructed.
def test_an_event_missing_a_field_cannot_be_constructed():
    with pytest.raises(ValueError):
        events.Escalated(ticket_id="T-1", reason="gate")  # no detail, no rounds


# Checks that an event given an undeclared field cannot be constructed.
def test_an_event_given_a_field_it_does_not_declare_cannot_be_constructed():
    with pytest.raises(ValueError):
        events.TicketOutcome(ticket_id="T-1", status="ready_for_pr",
                             rounds_used=1, ticket="T-1")


# The events the old run path (harness.cli's, deleted with the earlier planner) was the last to
# write, still read by the old system's code (the loop engine, its publishing and revisions),
# which is deleted next with them. Each must still be declared: the list only shrinks.
WRITTEN_BY_NOTHING_UNTIL_THE_OLD_SYSTEM_GOES = frozenset({
    "archive_refused", "archived", "billing_routes", "claim_refused", "context_overflow", "plan",
    "postrun_failed", "postrun_result", "prices_pinned", "resolved_routes",
    "resume_plan_approved", "revision_planned", "revision_started", "run_resumed", "spec_start",
    "ticket_source", "working_copy"})


# Checks that every registered event is constructed somewhere in harness/: no event is
# kept only to read logs of other versions (but those listed above, until the old system goes).
def test_every_declared_event_is_written_somewhere():
    written = set().union(*(recorded(tree) for _, tree in _harness_trees()))
    unwritten = set(events.EVENTS) - written - WRITTEN_BY_NOTHING_UNTIL_THE_OLD_SYSTEM_GOES
    assert not unwritten, f"declared and never constructed in harness/: {sorted(unwritten)}"
    assert WRITTEN_BY_NOTHING_UNTIL_THE_OLD_SYSTEM_GOES <= set(events.EVENTS) - written


# Checks that every `events.X(...)` construction in harness/ names a registered event
# class.
def test_nothing_constructs_an_event_the_registry_does_not_know():
    declared = {cls.__name__ for cls in events.EVENTS.values()}
    rogue = []
    for path, tree in _harness_trees():
        for n in ast.walk(tree):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and getattr(n.func.value, "id", "") == "events"):
                cls = getattr(events, n.func.attr, None)
                if (isinstance(cls, type) and issubclass(cls, events.AuditEvent)
                        and n.func.attr not in declared):
                    rogue.append(f"{path.name}:{n.lineno} {n.func.attr}")
    assert not rogue, rogue


# Checks that no `.record("name", ...)` call with a string first argument remains in
# harness/.
def test_no_audit_call_takes_a_bare_name_any_more():
    old = []
    for path, tree in _harness_trees():
        for n in ast.walk(tree):
            if (isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "record"
                    and n.args and isinstance(n.args[0], ast.Constant)
                    and isinstance(n.args[0].value, str)):
                old.append(f"{path.name}:{n.lineno} record({n.args[0].value!r}, ...)")
    assert not old, old


# ------------------------------------------------------------------ reading

# Checks that a written sequence of events parses back equal.
def test_what_is_written_is_what_is_read(tmp_path):
    written = [F.run_start(), F.round_start(), F.build(failing_tests=["t::x"]),
               F.verdict(verdict="block"), F.rerun(outcome="witness_passed"),
               F.escalated("gate", detail="refused"), F.outcome("escalated_gate"),
               F.run_end(usd=0.5)]
    F.write(tmp_path / "run-x", *written)
    back = events.parse_all(AuditLog(tmp_path, "run-x").entries())
    assert back == written


# Checks that a log whose first record is neither run_start nor spec_start (here a
# round_start) is refused.
def test_a_log_that_does_not_open_with_a_start_is_refused():
    with pytest.raises(events.UnreadableEvent, match="opens with"):
        events.parse_all([F.round_start().to_record("r")])


# Checks that a log of an older non-upgradable schema (5), a newer schema or no schema
# version is refused.
@pytest.mark.parametrize("version", [5, events.SCHEMA + 1, None])
def test_a_log_from_another_schema_is_refused(version):
    head = F.run_start().to_record("r")
    head["schema_version"] = version
    with pytest.raises(events.UnreadableEvent, match="schema"):
        events.parse_all([head])


# Checks that an unknown event name is refused.
def test_an_unknown_event_name_is_refused():
    with pytest.raises(events.UnreadableEvent, match="unknown"):
        events.parse({"event": "chained_build", "ts": "2026-01-01T00:00:00+00:00"})


# ------------------------------------------------------------- vocabulary

# The names the collection used for concepts that now have one name each.
_RETIRED = {
    "candidate": "candidate_id",
    "reviewer_slot": "role",
    "ticket": "ticket_id",
    "source": "ticket_path",
    "timestamp": "ts",
    "grant_token": "grant_id",
    "token": "grant_id",
    "session_id (of an SDK conversation)": "conversation_id",
}


# Checks that no event declares a field under a retired name.
def test_no_event_uses_a_retired_name():
    retired = {k for k in _RETIRED if " " not in k}
    clashes = [f"{cls.EVENT} uses {sorted(clash)}; the name is {[_RETIRED[c] for c in sorted(clash)]}"
               for cls in events.EVENTS.values()
               if (clash := retired & set(cls.model_fields))]
    assert not clashes, clashes


# Checks that Span declares no field under a retired name.
def test_the_span_uses_the_same_names():
    retired = {k for k in _RETIRED if " " not in k}
    assert not retired & set(Span.model_fields)


# Checks that every event's `role` field is typed Role and every `stage` field Stage
# (optionally None).
def test_a_role_is_always_a_role_and_a_stage_always_a_stage():
    wrong = []
    for cls in events.EVENTS.values():
        for name, field in cls.model_fields.items():
            ann = field.annotation
            args = set(typing.get_args(ann)) or {ann}
            if name == "role" and not args <= {Role}:
                wrong.append(f"{cls.EVENT}.role is {ann}")
            if name == "stage" and ann not in (Stage, Stage | None):
                wrong.append(f"{cls.EVENT}.stage is {ann}")
    assert not wrong, wrong


# Checks that every stage with a ceiling in config/pipeline.yaml is a Stage value.
def test_every_stage_a_ceiling_names_is_a_stage():
    from harness.config import load_config

    config = load_config(ROOT / "config/pipeline.yaml")
    assert set(config.budget.stage_usd) <= set(typing.get_args(Stage))


# ------------------------------------------------- declared and never written

# Returns every string literal passed as keyword `kw_name` anywhere in harness/.
def _literal_strings(kw_name: str) -> set[str]:
    out = set()
    for _, tree in _harness_trees():
        for n in ast.walk(tree):
            if isinstance(n, ast.keyword) and n.arg == kw_name:
                out |= {c.value for c in ast.walk(n.value)
                        if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    return out


# Checks that every declared span Outcome value is set somewhere in harness/ through
# an `outcome=` keyword (the reverse of the check in test_observability.py).
def test_every_declared_outcome_is_one_the_code_sets():
    unset = set(typing.get_args(Outcome)) - _literal_strings("outcome")
    assert not unset, f"declared and never set: {sorted(unset)}"


# Checks that every declared Stage value is passed as `stage=` somewhere in harness/.
def test_every_declared_stage_is_one_the_code_uses():
    unused = set(typing.get_args(Stage)) - _literal_strings("stage")
    assert not unused, f"declared and never used: {sorted(unused)}"


# --------------------------------------------------------------------------
# One parsing contract for every log
# --------------------------------------------------------------------------

# Checks that jsonl.parse reports an unterminated last line as incomplete, not as a
# record.
def test_an_incomplete_last_line_is_a_write_in_progress_not_a_record():
    from harness.record.jsonl import parse

    got = parse('{"a": 1}\n{"b": ')
    assert got.records == [{"a": 1}] and got.incomplete is True
    assert parse('{"a": 1}\n').incomplete is False


# Checks that a complete line that is not a JSON object raises CorruptRecord at any
# position.
def test_a_completed_line_that_is_not_json_is_corrupt_wherever_it_is():
    from harness.record.jsonl import CorruptRecord, parse

    for text in ('{"a": 1}\nnot json\n', 'not json\n{"a": 1}\n', '[1]\n'):
        with pytest.raises(CorruptRecord):
            parse(text)


# Checks that a new AuditLog cuts an unfinished last line before appending, and
# records the cut with its byte count.
def test_a_restarted_writer_discards_its_predecessors_unfinished_line(tmp_path):
    from harness.record.audit import AuditLog
    from harness.record.jsonl import read

    log = AuditLog(tmp_path, "run-1")
    log.record(events.RunInterrupted())
    with log.path.open("a") as fh:
        fh.write('{"event": "run_end", "spend": {"us')      # the crash
    AuditLog(tmp_path, "run-1").record(events.RunInterrupted())
    got = read(log.path)
    assert got.incomplete is False
    assert [r["event"] for r in got.records] == [
        "run_interrupted", "incomplete_record_discarded", "run_interrupted"]
    assert got.records[1]["bytes"] == len('{"event": "run_end", "spend": {"us')
