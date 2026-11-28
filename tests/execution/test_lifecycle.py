# tests/execution/test_lifecycle.py
# Purpose: Checks that a stop, signal or refusal at any point of a run leaves a whole audit
#   record (a start with its end), and that a failure is attributed to its stage.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path

from harness.lifecycle import Metered, rounds_started, stage_of
from harness.record import events
from harness.record.budget import BudgetExceeded, Ledger

ROOT = Path(__file__).resolve().parents[2]


# A Ledger with a 1 USD run ceiling.
def _ledger():
    return Ledger(run_usd_ceiling=1.0)


# A SIGTERM inside a Metered session cancels the task, marks the session terminated, and
# the record still ends: run_interrupted then run_end.
def test_a_sigterm_inside_the_session_is_a_cancellation_that_still_ends_the_record(tmp_path):
    seen = {}

    # Opens the session, signals this process and waits to be cancelled.
    # Returns: the Metered object, for its audit.
    async def go():
        m = Metered(runs_root=tmp_path, run_id="run-s", ledger=_ledger())
        async with m.session(events.RunInterrupted()) as s:
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                asyncio.current_task().uncancel()
                seen["terminated"] = bool(s.terminated)
        return m

    m = asyncio.run(go())
    assert seen == {"terminated": True}
    assert [e["event"] for e in m.audit.entries()] == ["run_interrupted", "run_end"]


# Prepares `cmd_run` with config, target checks, keys and the copy stubbed, so nothing past
# the copy can run and only the run's recording frame is exercised.
# Inputs: `prepare` replaces repo_copy.prepare; `unusable` replaces cli._unusable_target.
# Returns: (cli module, run arguments for run-l, the stub copy, list of released copy paths).
def _stubbed_run(tmp_path, monkeypatch, *, prepare=None, unusable=None):
    from types import SimpleNamespace

    from harness import cli
    from harness.config import load_config
    from harness.runtime import repo_copy

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive"})
    released = []
    monkeypatch.setattr(cli, "_config_for", lambda _a: config)
    monkeypatch.setattr(cli, "load_config", lambda *a, **k: config)
    monkeypatch.setattr(cli, "env_is_ready", lambda *_a: [])
    monkeypatch.setattr(cli, "_unusable_target", unusable or (lambda *a, **k: None))
    copy = SimpleNamespace(path=tmp_path / "copy", worktree_root=tmp_path / "copy" / "wt",
                           reused=False, base_sha="0" * 40)
    monkeypatch.setattr(repo_copy, "prepare", prepare or (lambda **_k: copy))
    monkeypatch.setattr(repo_copy, "release", lambda p: released.append(p))
    args = cli.argparse.Namespace(run_id="run-l", fresh_copy=False, config="c",
                                  tickets_root=str(tmp_path / "t"), ticket=None,
                                  objective="x", self_target=False, human_approved=False,
                                  max_tickets=1)
    return cli, args, copy, released


# The event names of run-l's audit log, in order.
def _events(tmp_path):
    import json

    path = tmp_path / "runs" / "run-l" / "audit.jsonl"
    return [json.loads(x)["event"] for x in path.read_text().splitlines()]


# stage_of reads the stage stamped on an error, searches an exception group, takes a
# BudgetExceeded's own stage, and gives None for an unstamped error. A context overflow
# carries no stage of its own; run_traced_role stamps the one it passed through.
def test_a_failure_names_the_stage_it_came_from():
    err = RuntimeError("context window exceeded")
    err.haskap_stage = "review"
    assert stage_of(err) == "review"
    assert stage_of(ExceptionGroup("every builder failed", [ValueError("x"), err])) == "review"
    assert stage_of(BudgetExceeded("stage 'plan'", 2.0, 1.0, "USD", stage="plan")) == "plan"
    assert stage_of(ValueError("x")) is None


# rounds_started counts only the round_start entries of the given ticket.
def test_rounds_are_counted_from_what_the_ticket_started():
    entries = [{"event": "round_start", "ticket_id": "T-1"},
               {"event": "round_start", "ticket_id": "T-2"},
               {"event": "round_start", "ticket_id": "T-1"}]
    assert rounds_started(entries, "T-1") == 2


# run_traced_role stamps its stage on an error raised by the role and re-raises it.
def test_a_role_stamps_its_stage_on_an_error_passing_through(monkeypatch, config):
    from harness.agents import sdk_stages
    from harness.models import Role

    # Stand-in run_role that fails as a context overflow would.
    async def boom(**_kw):
        raise RuntimeError("context window exceeded")

    monkeypatch.setattr(sdk_stages, "run_role", boom)
    try:
        asyncio.run(sdk_stages.run_traced_role(
            stage="review", tracer=None, ledger=None, role=Role.SECURITY_REVIEWER,
            spec=config.roles[Role.PLANNER]))
    except RuntimeError as exc:
        assert stage_of(exc) == "review"
    else:
        raise AssertionError("the error was swallowed")




# A run_end that fails to write is tried again by the next end(), and the heartbeat stops
# even though the first end() raised.
def test_a_failed_run_end_write_is_retried_and_the_heartbeat_still_stops(tmp_path, monkeypatch):
    from harness.record import heartbeat

    stopped = []
    real_stop = heartbeat.Heartbeat.stop
    monkeypatch.setattr(heartbeat.Heartbeat, "stop",
                        lambda self: (stopped.append(1), real_stop(self))[1])
    fail = {"left": 1}

    async def go():
        m = Metered(runs_root=tmp_path, run_id="run-f", ledger=_ledger())
        real_record = m.audit.record

        def flaky(event):
            if isinstance(event, events.RunEnd) and fail["left"]:
                fail["left"] -= 1
                raise OSError("disk full")
            return real_record(event)

        m.audit.record = flaky
        try:
            async with m.session(events.RunInterrupted()):
                pass
        except OSError:
            pass
        assert stopped == [1]
        m.end()
        m.end()
        return m

    m = asyncio.run(go())
    names = [e["event"] for e in m.audit.entries()]
    assert names.count("run_end") == 1
