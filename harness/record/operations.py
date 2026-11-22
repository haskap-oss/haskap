# harness/record/operations.py
# Purpose: Tells what state an operation (a spec turn, a run, a publication) is in and how live it is.
# Used by: harness.github.drafts (LOST_AFTER_SECONDS), harness.record.heartbeat,
#   harness.ui.{reader,server,story,troubleshooting}.
# One vocabulary for everything the UI shows as happening. The run statuses
# (harness.pipeline.TicketStatus) stay the precise record; each maps to one state here.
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
