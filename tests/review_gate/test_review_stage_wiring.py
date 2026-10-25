# tests/review_gate/test_review_stage_wiring.py
# Purpose: Checks the production review stage built by make_stages: it reports the sha
#   of the packet it was shown, carries the injection report as its own field, and
#   leaves the identity sha for the orchestrator to stamp.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real make_stages closure runs; only the reviewer's model call
# (sdk_stages.run_traced_role) is replaced. Reviewer stand-ins elsewhere in the suite
# set presented_sha256 themselves, so they cannot show that the production stage does.

from __future__ import annotations

import asyncio

import pytest

from harness.agents import sdk_stages
from harness.agents.schemas import VerdictOut
from harness.agents.sdk_stages import make_stages
from harness.config import ModelSpec
from harness.models import Approach, Role
from harness.record.audit import AuditLog


# Provides the real stages for run r with snapshots under tmp_path.
@pytest.fixture
def stages(config, tmp_path):
    cfg = config.model_copy(update={"snapshot_root": tmp_path / "snapshots"})
    return make_stages(
        config=cfg, config_path=tmp_path / "c.yaml", run_id="r",
        audit=AuditLog(tmp_path / "runs", "r"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
        ticket_id="T-1",
    )


# Replaces the reviewer's model call with a pass verdict and no conversation. The
# review stage looks up run_traced_role as a module global at call time, so the rest
# of the stage runs as in production. Side effects: monkeypatches sdk_stages.
@pytest.fixture
def no_model(monkeypatch):
    # Stand-in run_traced_role: records a span id and answers pass.
    async def fake(*, span_ids=None, **kwargs):
        if span_ids is not None:
            span_ids.append("span-1")
        return VerdictOut(verdict="pass", reasoning="ok", checked=["src/x.py"]), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# Returns the blind review packet built from ticket and build.
def _packet(ticket, build, config):
    from harness.review.blind import to_review_packet

    return to_review_packet(ticket=ticket, build=build, config=config)


# Replaces the reviewer's model call with a pass verdict that reports an injection
# attempt in the diff. Side effects: monkeypatches sdk_stages.
@pytest.fixture
def flagging_model(monkeypatch):
    # Stand-in run_traced_role: records a span id and answers pass with
    # injection_attempt_detected set.
    async def fake(*, span_ids=None, **kwargs):
        if span_ids is not None:
            span_ids.append("span-1")
        return VerdictOut(
            verdict="pass", reasoning="ok", checked=["src/x.py"],
            injection_attempt_detected=True,
        ), None

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake)


# Checks that a reported injection attempt is set on the verdict's own field and the
# reasoning stays exactly what the reviewer said.
def test_review_stage_carries_the_injection_report_as_a_field(
    stages, flagging_model, ticket, build, config, tmp_path
):
    snapshot = tmp_path / "snap"
    snapshot.mkdir()

    verdict = asyncio.run(stages.review(
        _packet(ticket, build, config),
        ModelSpec(model="anthropic/claude-sonnet-4-6"),
        Role.SECURITY_REVIEWER, snapshot, "candidate-a", 1))

    assert verdict.injection_attempt_detected is True
    # Compared verbatim: any text the harness appends to `reasoning`, in any
    # wording, mixes its flag back into the reviewer's prose.
    assert verdict.reasoning == "ok", (
        "the flag belongs in its own field; `reasoning` must carry what the "
        "reviewer said and nothing the harness added")


# Checks that the injection flag is false when the reviewer does not report one.
def test_a_reviewer_that_reports_nothing_leaves_the_flag_false(
    stages, no_model, ticket, build, config, tmp_path
):
    snapshot = tmp_path / "snap2"
    snapshot.mkdir()

    verdict = asyncio.run(stages.review(
        _packet(ticket, build, config),
        ModelSpec(model="anthropic/claude-sonnet-4-6"),
        Role.SECURITY_REVIEWER, snapshot, "candidate-a", 1))

    assert verdict.injection_attempt_detected is False


# Checks that the verdict's presented_sha256 is the sha of the packet's diff.
def test_review_stage_reports_the_sha_of_the_packet_it_read(
    stages, no_model, ticket, build, config, tmp_path
):
    packet = _packet(ticket, build, config)
    snapshot = tmp_path / "snap"
    snapshot.mkdir()

    verdict = asyncio.run(stages.review(
        packet, ModelSpec(model="anthropic/claude-sonnet-4-6"),
        Role.SECURITY_REVIEWER, snapshot, "candidate-a", 1))

    assert verdict.presented_sha256 == packet.diff.sha256, (
        "the reviewer must report the bytes it was given; an empty or wrong "
        "value fails the blindness check on every packet")


# Checks that the review stage leaves diff_sha256 empty. The orchestrator stamps it;
# a reviewer that knew it could assert freshness for a change it never saw, and the
# value hashes pre-scrub bytes that could confirm a guessed builder.
def test_review_stage_does_not_supply_an_identity_sha(
    stages, no_model, ticket, build, config, tmp_path
):
    packet = _packet(ticket, build, config)
    snapshot = tmp_path / "snap"
    snapshot.mkdir()

    verdict = asyncio.run(stages.review(
        packet, ModelSpec(model="anthropic/claude-sonnet-4-6"),
        Role.SECURITY_REVIEWER, snapshot, "candidate-a", 1))

    assert verdict.diff_sha256 == ""
