# harness/record/checks.py
# Purpose: Records a deterministic check's start and end around it.
# Used by: harness.agents.sdk_stages, harness.record.taken_up, harness.specialists.engine.
# Progress records (events.CheckStarted / CheckEnded): the check's result is recorded by its
# own caller, and nothing reads these two events to decide a run's outcome. They are shown
# (harness.ui), held against what pages say (harness.record.truthful), given to the
# escalation summary (harness.record.escalation_facts) and to the pull request text
# (harness.github.drafts). The end event carries the execution's provenance
# (harness.record.check_provenance): what was run, on which candidate, how it ended.

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

from harness.record import events


# What a running check reports on its end event; the block sets `outcome` and `detail`, and
# in `run` what it executed: command (shell text or argv), operation, cwd, exit_code, counts,
# counts_from, attempts, state, evidence_path, and output (kept as the durable log, never on
# the event). The default outcome "error" is what is recorded when the block raises.
@dataclass
class _Check:
    outcome: str = "error"   # what it ends as if the check raises
    detail: str = ""
    run: dict = field(default_factory=dict)

# How much of a check's own report is kept on its end event.
DETAIL_CHARS = 4000


# Context manager: records `check_started` on entry and `check_ended` however the block exits.
# Inputs: audit is the run's audit log; check names the check; revision is the candidate's
#   {commit, tree} the check runs on; identity (ticket_id, round, candidate_id, ...) is
#   copied onto both events.
# Returns: Yields a _Check the block sets `.outcome` and `.detail` on; a block that
#   raises before setting `.outcome` ends as "error"; the exception propagates.
# Side effects: Appends audit events. Both events name the Python environment the check
#   runs on as it is at the start (harness.runtime.run_python.identity: the candidate's
#   own within run_python.use). Before the check, records what earlier evidence on that
#   environment came from another package set (run_python.superseded). At the end,
#   records the package set it ended on when it changed while the check ran, calls
#   harness.agents.resume_notes.fresh_check, and records the evidence made
#   (run_python.evidence_made). The end event's provenance is built from the block's `run`
#   (state "interrupted" when the block raised); its output is written to the run
#   directory's check log (check_provenance.write_log) and named as its evidence_path.
@contextlib.contextmanager
def checking(audit, check: str, *, revision: dict | None = None, **identity) -> Iterator[_Check]:
    from harness.record import check_provenance
    from harness.runtime import run_python

    env = run_python.identity()
    if env:
        run_python.superseded(audit, env, by=f"before the {check} check")
    audit.record(events.CheckStarted(check=check, environment=env, **identity))
    started = time.monotonic()
    started_at = check_provenance.now()
    box = _Check()
    raised = True
    try:
        yield box
        raised = False
    finally:
        after = run_python.identity() if env else {}
        changed = bool(after) and after.get("packages") != env.get("packages")
        # Computed here, not taken up from the run being resumed, so the
        # calls after it are given evidence the origin run did not produce:
        # resume_notes.fresh_check records that divergence.
        from harness.agents import resume_notes

        resume_notes.fresh_check(audit, check, identity)
        audit.record(events.CheckEnded(
            check=check, outcome=box.outcome, detail=str(box.detail or "")[-DETAIL_CHARS:],
            duration_ms=int((time.monotonic() - started) * 1000), environment=env,
            environment_after=after if changed else {},
            provenance=_provenance(audit, check, box, raised, started_at, revision, identity),
            **identity))
        if env:
            run_python.evidence_made(audit, env, {"check": check, **{
                k: getattr(v, "value", v) for k, v in identity.items()}},
                now=after, by=f"the {check} check, while it ran")


# Returns: the provenance record of a check that ran through checking() (check_provenance
#   .build): what the block put in box.run, the candidate's identity and revision, and the
#   state its outcome comes to ("interrupted" when the block raised). Never raises: a log
#   that cannot be written leaves evidence_path "", and a record that cannot be built is {}
#   (not recorded), so the end event is always written.
def _provenance(audit, check: str, box: _Check, raised: bool, started_at: str,
                revision: dict | None, identity: dict) -> dict:
    try:
        return _built(audit, check, box, raised, started_at, revision, identity)
    except Exception:  # noqa: BLE001 - the check's end is recorded without it
        return {}


# Returns: _provenance's record; raises what building it raises.
def _built(audit, check: str, box: _Check, raised: bool, started_at: str,
           revision: dict | None, identity: dict) -> dict:
    from harness.record import check_provenance as cp

    run = dict(box.run or {})
    command = run.get("command") or ""
    state = "interrupted" if raised else str(run.get("state") or cp.state_of(box.outcome))
    path = str(run.get("evidence_path") or "")
    if not path and run.get("output"):
        with contextlib.suppress(Exception):
            path = cp.write_log(getattr(audit, "dir", None), run_id=str(getattr(audit, "run_id", "")),
                                check=check, candidate_id=str(identity.get("candidate_id") or ""),
                                round_no=identity.get("round"),
                                argv=cp.argv_of(command) if command else [],
                                exit_code=run.get("exit_code"), output=str(run["output"]))
    return cp.build(
        check=check, state=state, started_at=started_at, ended_at=cp.now(), command=command,
        operation=str(run.get("operation") or ""), cwd=str(run.get("cwd") or ""),
        candidate={"id": identity.get("candidate_id"), **(revision or {})},
        exit_code=run.get("exit_code"), counts=run.get("counts"),
        counts_from=str(run.get("counts_from") or ""), attempts=int(run.get("attempts") or 1),
        evidence_path=path)
