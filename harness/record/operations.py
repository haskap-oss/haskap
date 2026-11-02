# harness/record/operations.py
# Purpose: Tells what state an operation (a spec turn, a run, a publication) is in and how live it is.
# Used by: harness.github.drafts (LOST_AFTER_SECONDS), harness.record.heartbeat,
#   harness.ui.{reader,server,story,troubleshooting}.
# One vocabulary for everything the UI shows as happening. The run statuses
# (harness.pipeline.TicketStatus) stay the precise record; each maps to one state here
# (STATE_OF_STATUS also maps the spec-session and loop outcomes).
# States: starting (accepted, nothing recorded yet); running (its process is recording);
# completed (finished with a result: an answer, a candidate awaiting approval, a draft
# PR); blocked (a check or the reviewers refused the result); stopped (told to stop by a
# person or its time limit, recorded, resumable); failed (the harness or a provider
# failed it); interrupted (its process ended without recording how).
# Liveness of a starting or running operation, from its heartbeat
# (harness.record.heartbeat) and, when the UI started it, its process: live (heard from
# recently), quiet (late: inside a long step, or gone), lost (known to have ended
# without recording an outcome).
# Display only: no gate, replay or approval reads this module. A leaf module: it imports
# nothing from the harness.

from __future__ import annotations

STARTING = "starting"
RUNNING = "running"
COMPLETED = "completed"
BLOCKED = "blocked"
STOPPED = "stopped"
FAILED = "failed"
INTERRUPTED = "interrupted"

STATES = (STARTING, RUNNING, COMPLETED, BLOCKED, STOPPED, FAILED, INTERRUPTED)
ACTIVE = frozenset({STARTING, RUNNING})
ENDED = frozenset({COMPLETED, BLOCKED, STOPPED, FAILED, INTERRUPTED})

LIVE, QUIET, LOST = "live", "quiet", "lost"

# How often a running process says it is alive, and how late a heartbeat may
# be before the operation reads as quiet, then as lost. The writer is a thread,
# so a step that blocks the event loop (a test suite running) does not silence
# it; a heartbeat this late means the process is stopped or gone.
HEARTBEAT_SECONDS = 10
QUIET_AFTER_SECONDS = 45
LOST_AFTER_SECONDS = 180

# Every run outcome, as the state it leaves the run in.
STATE_OF_STATUS: dict[str, str] = {
    "awaiting_approval": COMPLETED,
    "awaiting_review": COMPLETED,
    "ready_for_pr": COMPLETED,
    "no_change_needed": COMPLETED,
    "report_ready": COMPLETED,
    "spec_ticket_written": COMPLETED,
    "spec_paused": COMPLETED,
    "escalated_gate": BLOCKED,
    "escalated_round_cap": BLOCKED,
    "escalated_undecided": BLOCKED,
    "escalated_no_valid_branch": BLOCKED,
    "escalated_context_overflow": BLOCKED,
    "budget_exceeded": BLOCKED,
    "ticket_invalid": BLOCKED,
    "spec_refused": BLOCKED,
    "spec_no_ticket": BLOCKED,
    "no_work_started": BLOCKED,
    "interrupted": STOPPED,
    "escalated_deadline": STOPPED,
    "escalated_request_bound": STOPPED,
    "paused_scope": STOPPED,
    "paused_budget": STOPPED,
    "paused_limit": STOPPED,
    "spec_interrupted": STOPPED,
    # A loop's own endings: paused by the owner at a safe point (resumable),
    # converged below its target, or stopped by something outside the work.
    "paused_by_owner": STOPPED,
    "target_unmet": BLOCKED,
    "blocked_external": BLOCKED,
    "run_failed": FAILED,
    "agent_failed": FAILED,
    "unreadable": FAILED,
}

# What a person reads, and the tone the page gives it.
LABEL = {
    STARTING: ("Starting", "run"),
    RUNNING: ("Running", "run"),
    COMPLETED: ("Completed", "ok"),
    BLOCKED: ("Blocked", "err"),
    STOPPED: ("Stopped", ""),
    FAILED: ("Failed", "err"),
    INTERRUPTED: ("Ended unexpectedly", "warn"),
}


# Returns: The state for a run's outcome status. A running run is "running", or
#   "interrupted" when its liveness is "lost"; a stopped run with an unknown status
#   (no outcome recorded) is "interrupted".
def state_of_status(status: str, *, running: bool, liveness: str = LIVE) -> str:
    if running:
        return INTERRUPTED if liveness == LOST else RUNNING
    if status in STATE_OF_STATUS:
        return STATE_OF_STATUS[status]
    # No outcome and not running: the process ended without saying how.
    return INTERRUPTED


# Classifies how an unfinished operation sounds: "live", "quiet" or "lost".
# Inputs: exited is the process's own answer when the caller started it (True wins:
#   lost; False: lost only when the heartbeat is marked ended, else quiet or live). heartbeat_age is seconds since the last
#   heartbeat, None when there is no heartbeat; then fallback_age (seconds since the
#   newest write to its record) can only make it "quiet" (past fallback_quiet_after),
#   never "lost". A heartbeat marked ended means lost.
# Returns: One of LIVE, QUIET, LOST.
def liveness(*, heartbeat_age: float | None, heartbeat_ended: bool = False,
             exited: bool | None = None, fallback_age: float | None = None,
             fallback_quiet_after: float = 900.0) -> str:
    if exited:
        return LOST
    if heartbeat_age is not None:
        if heartbeat_ended:
            # It said goodbye and recorded no outcome: it is not coming back.
            return LOST
        if exited is False:
            # Its process is alive. However late the heartbeat, it is not lost.
            return QUIET if heartbeat_age > QUIET_AFTER_SECONDS else LIVE
        if heartbeat_age > LOST_AFTER_SECONDS:
            return LOST
        return QUIET if heartbeat_age > QUIET_AFTER_SECONDS else LIVE
    if fallback_age is not None and fallback_age > fallback_quiet_after:
        return QUIET
    return LIVE


# Returns: Every state with its label and tone, for the page.
def table() -> dict[str, dict[str, str]]:
    return {s: {"label": LABEL[s][0], "tone": LABEL[s][1]} for s in STATES}
