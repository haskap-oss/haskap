# tests/review_gate/test_postrun.py
# Purpose: Checks the post-run invariants of harness.decide.postrun in both directions
#   (each violation fires, and stays quiet on a clean run): skipped stages, unused
#   stage ceilings, uninvoked model slots, unevaluated gate rules, the archive record,
#   the report, proxy calls without spans, unmetered spend, path-guard records per
#   role and conversation, and how replayed, failed and interrupted calls are judged.
# Used by: pytest (scripts/run_tests.py collects it).
#
# These checks answer "did the wiring match the config?", so a check that never runs
# in the suite is one nobody has seen work.

from __future__ import annotations

from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import postrun

ROOT = Path(__file__).resolve().parents[2]


# Provides, for the module, the shipped config/pipeline.yaml.
@pytest.fixture(scope="module")
def shipped():
    return load_config(ROOT / "config/pipeline.yaml")


# Returns the set of invariant names in `violations`.
def _kinds(violations):
    return {v.invariant for v in violations}


# --------------------------------------------------------------------------
# skipped_stages
# --------------------------------------------------------------------------

# Checks that a stage_skipped event excuses both its stage and its role.
def test_skipped_stages_reads_stage_and_role_names():
    audit = [
        {"event": "stage_skipped", "stage": "escalate", "role": "escalation",
         "condition": "the gate passed"},
        {"event": "gate", "passed": True},
    ]
    assert postrun.skipped_stages(audit) == {
        "escalate": "the gate passed", "escalation": "the gate passed"}


# Checks that a skip without a stated condition is recorded as "no condition
# recorded", not dropped.
def test_a_skip_without_a_condition_still_records_one():
    got = postrun.skipped_stages([{"event": "stage_skipped", "stage": "plan"}])
    assert got["plan"] == "no condition recorded"


# --------------------------------------------------------------------------
# check_stage_spend
# --------------------------------------------------------------------------

# Checks that a configured stage with no spend is reported as stage-ceiling-unused.
def test_a_configured_stage_that_never_charged_is_a_violation(shipped):
    spend = {"usd_by_stage": {s: 1.0 for s in shipped.budget.stage_usd
                              if s != "review"}}
    violations = postrun.check_stage_spend(shipped, spend, {})
    assert _kinds(violations) == {"stage-ceiling-unused"}
    assert "'review'" in violations[0].detail


# Checks that a stage skipped on record is not reported.
def test_a_stage_skipped_on_record_is_not_a_violation(shipped):
    spend = {"usd_by_stage": {s: 1.0 for s in shipped.budget.stage_usd
                              if s != "review"}}
    assert postrun.check_stage_spend(
        shipped, spend, {"review": "no candidate reached review"}) == []


# Checks that a run charging every configured stage is clean.
def test_every_stage_charging_is_clean(shipped):
    spend = {"usd_by_stage": {s: 1.0 for s in shipped.budget.stage_usd}}
    assert postrun.check_stage_spend(shipped, spend, {}) == []


# --------------------------------------------------------------------------
# check_slot_invocation
# --------------------------------------------------------------------------

# Returns one span per configured slot: single-slot roles, each builder and both
# reviewer pools.
def _all_slots(config):
    from harness.decide.postrun import _SINGLE_SLOT_ROLES

    spans = [{"role": r.value} for r in config.roles if r in _SINGLE_SLOT_ROLES]
    spans += [{"role": "builder", "builder_id": b.id} for b in config.builders]
    spans += [{"role": "security_reviewer"}, {"role": "architecture_reviewer"}]
    return spans


# Checks that a configured builder with no span is reported as never invoked, the
# builder taken from the config rather than named.
def test_a_configured_model_slot_that_never_ran_is_a_violation(shipped):
    dropped = shipped.builders[0].id
    spans = [s for s in _all_slots(shipped) if s.get("builder_id") != dropped]
    violations = postrun.check_slot_invocation(shipped, spans, {})
    assert _kinds(violations) == {"model-slot-never-invoked"}
    assert dropped in violations[0].detail


# Checks that a slot skipped on record is not reported.
def test_a_slot_skipped_on_record_is_not_a_violation(shipped):
    spans = [s for s in _all_slots(shipped) if s["role"] != "dependency_check"]
    assert postrun.check_slot_invocation(
        shipped, spans, {"dependency_check": "no manifest changed"}) == []


# Checks that a run invoking every slot is clean.
def test_every_slot_running_is_clean(shipped):
    assert postrun.check_slot_invocation(shipped, _all_slots(shipped), {}) == []


# A resumed loop's take-up of a build (SIMULATED records in the shape a loop writes): the step
# label names it, not the configured builder; `kind` is the resume_take_up kind.
def _loop_build_take_up(kind="answer", role="builder", stage="build"):
    return {"event": "resume_take_up", "kind": kind, "origin_run_id": "run-origin",
            "stage": stage, "agent_role": role, "builder_id": "step-s1" if role == "builder" else None,
            "candidate_id": "candidate-a-b3", "earlier": ["loop journal 0123"]}


# Checks that a resumed loop whose builds were taken up from the run it resumes counts its one
# configured builder as invoked (its only builder spans are the step's call on the commit), and
# that a slot that truly never ran is still a violation: no take-up, a take-up of another role,
# a call made again, or two configured builders the record does not tell apart.
def test_a_builder_whose_build_was_taken_up_by_a_resumed_loop_ran(shipped):
    one = shipped.model_copy(update={"builders": shipped.builders[:1]})
    spans = [s for s in _all_slots(one) if s.get("builder_id") is None]
    spans.append({"role": "builder", "builder_id": "step-s1", "stage": "build"})
    audit = [{"event": "run_resumed", "resumed_from": "run-origin"}, _loop_build_take_up()]

    def slot_check(cfg, rows):
        return postrun.check_slot_invocation(cfg, spans, {}, {}, postrun.taken_up_slots(cfg, rows))

    assert postrun.taken_up_slots(one, audit) == {one.builders[0].id: "run-origin"}
    assert slot_check(one, audit) == []
    for rows in ([], [_loop_build_take_up(role="evaluator", stage="evaluate")],
                 [_loop_build_take_up(kind="asked_again")]):
        got = slot_check(one, rows)
        assert _kinds(got) == {"model-slot-never-invoked"} and one.builders[0].id in got[0].detail
    if len(shipped.builders) > 1:
        assert len(slot_check(shipped, audit)) == len(shipped.builders)
    # The builder the taken-up candidate's own build record names counts, whichever it is.
    named = {"event": "candidate_taken_up", "builder_id": shipped.builders[-1].id,
             "built_in": "run-origin"}
    assert shipped.builders[-1].id in postrun.taken_up_slots(shipped, [named])


# --------------------------------------------------------------------------
# check_limits_evaluated
# --------------------------------------------------------------------------

# Returns a gate event with a finding for every rule the config makes the gate
# evaluate, except those in `omit`.
def _gate_findings(config, *, omit=()):
    names = [f"required_check:{n}" for n in config.gate.required_checks]
    names += ["denylist_paths", "max_diff_files", "max_diff_lines",
              "reviewer_consensus"]
    if config.gate.require_human_approval:
        names.append("human_approval")
    return [{"event": "gate", "findings": [{"check": n} for n in names
                                           if n not in omit]}]


# Checks that a gate rule with no finding is reported as gate-rule-not-evaluated.
def test_a_configured_gate_rule_that_produced_no_finding_is_a_violation(shipped):
    audit = _gate_findings(shipped, omit={"denylist_paths"})
    violations = postrun.check_limits_evaluated(shipped, audit)
    assert _kinds(violations) == {"gate-rule-not-evaluated"}
    assert "denylist_paths" in violations[0].detail


# Checks that a required check with no finding is reported.
def test_a_required_check_that_produced_no_finding_is_a_violation(shipped):
    omit = {f"required_check:{shipped.gate.required_checks[0]}"}
    violations = postrun.check_limits_evaluated(shipped, _gate_findings(shipped, omit=omit))
    assert _kinds(violations) == {"gate-rule-not-evaluated"}


# Checks that a gate with every finding is clean.
def test_a_gate_that_evaluated_every_rule_is_clean(shipped):
    assert postrun.check_limits_evaluated(shipped, _gate_findings(shipped)) == []


# Checks that a gate recorded as having no code review (a CAD candidate, judged by its own CAD
# Reviewer and Haskap's CAD check) is not asked for reviewer consensus, and that a reviewed one
# still is.
def test_an_unreviewed_gate_needs_no_reviewer_consensus(shipped):
    audit = _gate_findings(shipped, omit={"reviewer_consensus"})
    assert postrun.check_limits_evaluated(shipped, [{**audit[0], "reviewed": False}]) == []
    violations = postrun.check_limits_evaluated(shipped, audit)
    assert _kinds(violations) == {"gate-rule-not-evaluated"} and "reviewer_consensus" in violations[0].detail


# Checks that a run with no gate event is not reported.
def test_a_run_that_never_reached_the_gate_reports_nothing(shipped):
    assert postrun.check_limits_evaluated(shipped, [{"event": "run_start"}]) == []


# --------------------------------------------------------------------------
# check_archive
# --------------------------------------------------------------------------

# Checks that no archive record is reported as archive-not-written.
def test_a_missing_archive_is_a_violation():
    assert _kinds(postrun.check_archive(None)) == {"archive-not-written"}


# Checks that REQUIRED_ARCHIVE_FIELDS lists at least four fields, so the parametrized
# test below cannot vanish to zero cases.
def test_the_required_archive_fields_are_not_empty():
    assert len(postrun.REQUIRED_ARCHIVE_FIELDS) >= 4


# Checks that a record without `missing` is reported incomplete, independently of the
# constant.
def test_an_archive_record_missing_a_field_is_a_violation():
    assert _kinds(postrun.check_archive(
        {"path": "/tmp/x", "files": ["audit.jsonl"], "bytes_written": 4096}
    )) == {"archive-record-incomplete"}


# Checks, per required field, that a record without it is reported incomplete.
@pytest.mark.parametrize("absent", postrun.REQUIRED_ARCHIVE_FIELDS)
def test_an_archive_record_missing_any_required_field_is_a_violation(absent):
    record = {"path": "/tmp/x", "files": ["audit.jsonl"],
              "bytes_written": 4096, "missing": []}
    del record[absent]
    assert _kinds(postrun.check_archive(record)) == {"archive-record-incomplete"}


# Checks that a complete record whose destination holds its archive.json marker is
# clean.
def test_a_complete_archive_record_is_clean(tmp_path):
    # The destination has to exist and carry its marker: the record is the
    # archiver's claim about itself, and the marker is the artifact that
    # backs it.
    (tmp_path / "archive.json").write_text("{}")
    assert postrun.check_archive({
        "path": str(tmp_path), "files": ["audit.jsonl", "spans.jsonl"],
        "bytes_written": 4096, "missing": []}) == []


# --------------------------------------------------------------------------
# format_report
# --------------------------------------------------------------------------

# Checks that format_report names each violation and each skip with its condition.
def test_the_report_names_every_violation_and_every_skip():
    violations = postrun.check_archive(None)
    text = postrun.format_report(violations, {"escalate": "the gate passed"})
    assert violations[0].invariant in text
    assert "escalate" in text and "the gate passed" in text


# Checks that a clean report says OK.
def test_a_clean_report_says_so():
    assert "OK" in postrun.format_report([], {}).upper()


# --------------------------------------------------------------------------
# Spend the proxy saw that no span charged
# --------------------------------------------------------------------------

# Returns a span with grant `grant` and token counts.
def _span(grant, tin=0, tout=0):
    return {"grant_id": grant, "tokens_in": tin, "tokens_out": tout}


# Returns a proxy call row for `grant` with `tokens` and `status`.
def _call(grant, tokens, status=200):
    return {"grant_id": grant, "tokens": tokens, "status": status,
            "role": "architecture_reviewer", "route": "/v1/messages", "reason": ""}


# Checks that proxy calls whose grants a span holds are clean.
def test_the_proxy_check_passes_when_every_call_has_a_span():
    spans = [_span("grant-aaaa")]
    calls = [_call("grant-aaaa", 100), _call("grant-aaaa", 200)]
    assert postrun.check_proxy_calls(spans, calls) == []


# Checks that a call whose grant no span holds is reported as proxy-call-without-span.
def test_the_proxy_check_fails_when_a_call_has_no_span():
    spans = [_span("grant-aaaa")]
    calls = [_call("grant-aaaa", 100), _call("grant-zzzz", 200)]
    v = postrun.check_proxy_calls(spans, calls)
    assert v, "a call carrying a grant no span claims was not flagged"
    assert v[0].invariant == "proxy-call-without-span"


# Checks that rows written by the real proxy call_line carry what the
# unmetered-spend check sums.
def test_a_proxy_row_as_written_is_enough_to_find_unmetered_spend():
    from harness.runtime.proxy import CallRecord, call_line

    rows = [call_line(CallRecord(grant_id="grant-4bde", role="architecture_reviewer",
                                 builder_id=None, provider="gemini",
                                 route="/v1/messages", status=200, tokens=n),
                      "run-x")
            for n in (15095, 17446, 20983, 21180)]
    v = postrun.check_unmetered_spend([_span(None)], rows)
    assert v and v[0].invariant == "unmetered-spend"


# Checks that calls charged to a grant no span covers are reported with their token
# total.
def test_unmetered_spend_is_flagged_when_a_grant_outspends_its_span():
    spans = [_span(None)]                       # span closed with no grant
    calls = [_call("grant-4bde", n) for n in (15095, 17446, 20983, 21180)]
    v = postrun.check_unmetered_spend(spans, calls)
    assert v, "74,704 orphaned tokens were not flagged"
    assert v[0].invariant == "unmetered-spend"
    assert "74,704" in v[0].detail


# Checks that calls covered by their span's tokens are not reported.
def test_unmetered_spend_is_quiet_when_the_span_covers_the_calls():
    spans = [_span("grant-aaaa", tin=30000, tout=5000)]
    calls = [_call("grant-aaaa", 20000), _call("grant-aaaa", 15000)]
    assert postrun.check_unmetered_spend(spans, calls) == []


# Checks that a small gap between proxy and span token counts, within tolerance, is
# not reported.
def test_ordinary_accounting_disagreement_does_not_fire():
    spans = [_span("grant-aaaa", tin=30000, tout=5000)]
    calls = [_call("grant-aaaa", 40000)]   # 5k over, under tolerance
    assert postrun.check_unmetered_spend(spans, calls) == []


# Checks that a refused (403) call is not counted as spend.
def test_a_refused_call_is_not_unmetered_spend():
    spans = [_span("grant-aaaa")]
    calls = [_call("grant-nope", 90000, status=403)]
    assert postrun.check_unmetered_spend(spans, calls) == []


# Checks that postrun.verify runs the unmetered-spend check itself.
def test_verify_actually_runs_the_unmetered_spend_check():
    spans = [{"grant_id": None, "tokens_in": 0, "tokens_out": 0}]
    calls = [{"grant_id": "grant-4bde", "tokens": n, "status": 200,
              "role": "architecture_reviewer", "route": "/v1/messages",
              "reason": ""}
             for n in (15095, 17446, 20983, 21180)]
    config = load_config(
        Path(__file__).resolve().parents[2] / "config/pipeline.yaml")
    found = postrun.verify(
        config=config, spend={"usd_by_stage": {}}, spans=spans, audit=[],
        proxy_calls=calls)
    assert any(v.invariant == "unmetered-spend" for v in found), (
        "verify() does not run the unmetered-spend check")


# Checks that model-call spans with an empty proxy log are reported as
# proxy-log-missing.
def test_spans_with_no_proxy_log_at_all_are_reported():
    got = [v.invariant for v in postrun.check_proxy_calls(
        [{"model": "m", "stage": "review", "grant_id": "grant-aaaa"}],
        [])]
    assert got == ["proxy-log-missing"], got


# Checks that a run with no spans and no proxy log is not reported.
def test_a_run_that_made_no_calls_at_all_is_not_flagged():
    assert postrun.check_proxy_calls([], []) == []


# --------------------------------------------------------------------------
# check_hook_enforcement: per role, per conversation
# --------------------------------------------------------------------------

# Returns a role span (builder for build, security reviewer otherwise) in
# conversation `conv` with `outcome`; `kw` adds fields.
def _tool_role(stage, conv, *, outcome="ok", **kw):
    role = "builder" if stage == "build" else "security_reviewer"
    return {"stage": stage, "role": role, "outcome": outcome,
            "conversation_id": conv, **kw}


# Returns a path-guard allow record for conversation `conv`.
def _hook(conv):
    return {"conversation_id": conv, "tool_name": "finish", "decision": "allow"}


# Checks that a builder conversation with no guard record is reported, naming the
# builder and conversation, even when a reviewer's guard left records.
def test_a_builder_whose_guard_left_no_record_is_a_violation():
    spans = [_tool_role("build", "conv-b", builder_id="builder-x"),
             _tool_role("review", "conv-r")]
    v = postrun.check_hook_enforcement(spans, [_hook("conv-r")])
    assert _kinds(v) == {"pathguard-not-enforced"}
    assert "builder-x" in v[0].detail and "conv-b" in v[0].detail


# Checks that guard records are matched per conversation: one conversation's records
# do not cover another's.
def test_one_role_s_records_do_not_vouch_for_another_s():
    spans = [_tool_role("build", "conv-b"), _tool_role("build", "conv-c")]
    v = postrun.check_hook_enforcement(spans, [_hook("conv-b")])
    assert len(v) == 1 and "conv-c" in v[0].detail


# Checks that every tool-using conversation with guard records is clean.
def test_every_tool_role_with_records_is_clean():
    spans = [_tool_role("build", "conv-b"), _tool_role("review", "conv-r")]
    assert postrun.check_hook_enforcement(
        spans, [_hook("conv-b"), _hook("conv-r")]) == []


# Checks that an errored, replayed or stuck role is not reported for missing guard
# records.
@pytest.mark.parametrize("outcome", ["error", "replayed", "stuck"])
def test_a_role_that_did_not_complete_is_not_blamed_on_the_guard(outcome):
    spans = [_tool_role("build", "conv-b", outcome=outcome)]
    assert postrun.check_hook_enforcement(spans, []) == []


# Checks that a tool span needs no guard records of its own.
def test_a_tool_span_is_not_a_role_that_needs_its_own_records():
    spans = [_tool_role("build", "conv-b"),
             _tool_role("build", "conv-b", tool_name="terminal")]
    assert postrun.check_hook_enforcement(spans, [_hook("conv-b")]) == []


# Checks that a role span without a conversation id is reported.
def test_a_role_with_no_conversation_id_is_unverifiable_not_clean():
    v = postrun.check_hook_enforcement([_tool_role("build", None)], [_hook("x")])
    assert _kinds(v) == {"pathguard-not-enforced"}


# Checks that a tool-less role (the synthesizer) needs no guard records.
def test_tool_less_roles_are_not_expected_to_leave_records():
    spans = [{"stage": "synthesize", "role": "synthesizer", "outcome": "ok",
              "conversation_id": "conv-s"}]
    assert postrun.check_hook_enforcement(spans, []) == []


# Checks that postrun.verify runs the path-guard check.
def test_verify_runs_the_hook_check():
    config = load_config(ROOT / "config/pipeline.yaml")
    found = postrun.verify(config=config, spend={"usd_by_stage": {}},
                           spans=[_tool_role("build", "conv-b")], audit=[],
                           hook_records=[])
    assert "pathguard-not-enforced" in _kinds(found)


# Checks that the planner, which has a terminal and file editor, needs guard records.
def test_the_planner_holds_tools_and_is_held_to_the_same_rule():
    spans = [{"stage": "plan", "role": "planner", "outcome": "ok",
              "conversation_id": "conv-p"}]
    assert _kinds(postrun.check_hook_enforcement(spans, [])) == {
        "pathguard-not-enforced"}
    assert postrun.check_hook_enforcement(spans, [_hook("conv-p")]) == []


# Checks that the agent builder's TOOL_LESS_ROLES is the harness.models set, the one
# postrun's TOOL_ROLES is derived from (postrun may not import the SDK).
def test_the_rule_covers_exactly_the_roles_the_agent_builder_gives_tools():
    from harness.agents import roles
    from harness.models import TOOL_LESS_ROLES

    assert roles.TOOL_LESS_ROLES is TOOL_LESS_ROLES


# --------------------------------------------------------------------------
# A resumed run: replayed spans made no call and charged nothing
# --------------------------------------------------------------------------

# Returns an rnd_compare model span in `stage` with `outcome`, `grant` and no spend;
# `kw` adds fields.
def _model_span(stage, *, outcome="ok", grant="grant-x", **kw):
    return {"stage": stage, "role": "rnd_compare", "outcome": outcome,
            "grant_id": grant, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
            **kw}


# Returns a replayed span with no grant in `stage`.
def _replayed(stage="compare", **kw):
    return _model_span(stage, outcome="replayed", grant=None, **kw)


# Checks that a replayed span is not reported as a span without a grant.
def test_a_replayed_span_is_not_an_ungranted_one():
    spans = [_replayed(), _model_span("build", grant="grant-b")]
    calls = [_call("grant-b", 100)]
    assert "span-without-grant" not in _kinds(postrun.check_proxy_calls(spans, calls))


# Checks that an answered span without a grant is still reported beside a replayed
# one, naming its stage.
def test_a_genuinely_ungranted_span_still_fires_beside_a_replayed_one():
    spans = [_replayed(), _model_span("build", grant=None)]
    v = postrun.check_proxy_calls(spans, [_call("grant-b", 100)])
    assert "span-without-grant" in _kinds(v)
    assert "['build']" in next(x.detail for x in v if x.invariant == "span-without-grant")


# Checks that a replayed span with a grant, a cost or tokens is reported as
# replayed-span-spent.
def test_a_span_marked_replayed_that_spent_is_its_own_violation():
    for bad in (_replayed(grant_id="grant-x"), _replayed(cost_usd=0.2),
                _replayed(tokens_in=500)):
        spans = [bad, _model_span("build", grant="grant-b")]
        assert "replayed-span-spent" in _kinds(
            postrun.check_proxy_calls(spans, [_call("grant-b", 100)])), bad


# Checks that a run of only replayed spans needs no proxy log.
def test_a_wholly_replayed_run_expects_no_proxy_log():
    assert postrun.check_proxy_calls([_replayed(), _replayed("review")], []) == []


# Checks that one made call beside replayed ones still needs the proxy log.
def test_one_call_actually_made_still_needs_the_proxy_log():
    v = postrun.check_proxy_calls([_replayed(), _model_span("build")], [])
    assert _kinds(v) == {"proxy-log-missing"}
    assert "1 span recorded model calls" in v[0].detail


# Returns spend charging every configured stage except `stage`.
def _uncharged(shipped, stage="compare"):
    return {"usd_by_stage": {s: 1.0 for s in shipped.budget.stage_usd if s != stage}}


# Checks that a stage whose calls were all replayed is excused from being charged.
def test_a_wholly_replayed_stage_is_excused_from_being_charged(shipped):
    assert postrun.check_stage_spend(
        shipped, _uncharged(shipped), {}, {}, [_replayed()]) == []


# Checks that a stage with an answered call beside a replayed one is reported as
# uncharged.
def test_a_stage_with_one_call_made_is_not_excused(shipped):
    spans = [_replayed(), _model_span("compare", grant="grant-c")]
    assert postrun.uncharged_stages(spans, [_call("grant-c", 100)]) == {}
    v = postrun.check_stage_spend(shipped, _uncharged(shipped), {}, {}, spans,
                                  [_call("grant-c", 100)])
    assert _kinds(v) == {"stage-ceiling-unused"}
    assert "1 of its model calls got an answer" in v[0].detail


# Checks that a stage whose only made call failed before the provider answered is
# excused, and said so.
def test_a_stage_whose_made_call_failed_unanswered_is_excused(shipped):
    spans = [_replayed("review"), _replayed("review"),
             _model_span("review", outcome="error", grant="grant-r")]
    proxy = [_call("grant-r", 0, status=503)] * 4
    assert postrun.check_stage_spend(
        shipped, _uncharged(shipped, "review"), {}, {}, spans, proxy) == []
    assert "failed before the provider answered" in \
        postrun.uncharged_stages(spans, proxy)["review"]


# Checks that a failed span whose grant got an answered proxy call is still reported.
def test_a_failed_call_the_proxy_forwarded_an_answer_for_still_fires(shipped):
    spans = [_model_span("review", outcome="error", grant="grant-r")]
    proxy = [_call("grant-r", 0, status=503), _call("grant-r", 900)]
    v = postrun.check_stage_spend(shipped, _uncharged(shipped, "review"), {}, {},
                                  spans, proxy)
    assert _kinds(v) == {"stage-ceiling-unused"}
    assert "got an answer" in v[0].detail


# Checks that a failed call without a grant is reported as carrying no grant.
def test_a_failed_call_without_a_grant_is_not_shown_unanswered(shipped):
    spans = [_model_span("review", outcome="error", grant=None)]
    v = postrun.check_stage_spend(shipped, _uncharged(shipped, "review"), {}, {},
                                  spans, [_call("grant-other", 10)])
    assert _kinds(v) == {"stage-ceiling-unused"}
    assert "1 of its failed model calls carries no grant" in v[0].detail


# Checks that an interrupted plan-billed call (no grant, never through the proxy) is
# excused as interrupted, while an interrupted API call or a failed plan call without
# a grant is reported.
def test_a_plan_call_the_stop_interrupted_is_not_an_unattributable_one(shipped):
    plan = {"harness.billing": "plan"}
    spans = [_model_span("build", outcome="interrupted", grant=None, attributes=plan)]
    assert postrun.check_stage_spend(shipped, _uncharged(shipped, "build"), {}, {},
                                     spans, []) == []
    assert "interrupted" in postrun.uncharged_stages(spans, [])["build"]
    for other in (_model_span("build", outcome="interrupted", grant=None),
                  _model_span("build", outcome="error", grant=None, attributes=plan)):
        v = postrun.check_stage_spend(shipped, _uncharged(shipped, "build"), {}, {}, [other], [])
        assert _kinds(v) == {"stage-ceiling-unused"} and "1 of its failed model calls carries no grant" in v[0].detail, other


# Checks that an uncharged stage with no model call says none was recorded.
def test_a_stage_with_no_calls_says_it_did_not_run(shipped):
    v = postrun.check_stage_spend(shipped, _uncharged(shipped, "review"), {}, {},
                                  [_replayed()], [])
    assert "no model call was recorded in it" in v[0].detail


# Checks that format_report prints excused uncharged stages.
def test_uncharged_stages_are_printed_not_hidden():
    report = postrun.format_report([], {}, {},
                                   postrun.uncharged_stages([_replayed()], []))
    assert "replayed" in report and "compare" in report


# Checks that verify applies the replayed-span rules to both the grant and the
# stage-spend checks.
def test_verify_applies_replay_to_both_checks(shipped):
    spend = {"usd_by_stage": {s: 1.0 for s in shipped.budget.stage_usd
                              if s != "compare"}}
    found = postrun.verify(config=shipped, spend=spend, audit=[],
                           spans=[_replayed(), _model_span("build", grant="grant-b")],
                           proxy_calls=[_call("grant-b", 100)])
    assert not {"span-without-grant", "stage-ceiling-unused"} & _kinds(found)
