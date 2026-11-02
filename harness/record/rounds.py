# harness/record/rounds.py
# Purpose: Defines how Haskap numbers the work of a run, and when a round number counts as used.
# Used by: harness.agents.sdk_stages, harness.cli, harness.loop.engine, harness.pipeline.
# Logical rounds: a build workflow's revision round (`round_start` N with its builds,
# reviews and synthesis) is numbered from 1 in each run; a resume goes through the same
# numbers again, taking up what the continued run finished. A loop's logical round is
# its iteration (kept in the loop's state); a resume continues the iteration it stopped
# in. Each build a loop makes takes the next build number (facts `build_serial`; its
# candidate is "...-bN"), across all loops of a composed plan, so no two candidates of a
# run share a number, branch or working copy. Composition phases are not rounds.
# Attempts and retries of one call (transient retries, a nudge, a continuation, a builder
# sent back once, a backup connection) are requests in its round and never take a number.
# Pauses (the request limit, a call outside a resume's approved plan, a plan's usage
# limit) stop the run in the round they happen in, take no number, and the resume
# continues that round under the same number: a loop hands a paused build's number to
# its resume (facts `resume_serials`); a pipeline reaches it again.
# A round's number is used once its work starts sending (the run's request ledger
# counted a request for it, or a build was made); a round paused before that is not in
# the paused outcome's `rounds_used`. Records are never renumbered.

from __future__ import annotations

from collections.abc import MutableMapping

# facts keys of a loop's state (harness.loop.engine).
SERIAL = "build_serial"
RESUME_SERIALS = "resume_serials"
ITERATION_SENT = "iteration_sent"


# Returns: The model requests this run's request ledger has counted so far (used plus
#   open reservations, under the ledger's lock); 0 when there is no ledger or it cannot be read.
def counted() -> int:
    from harness.subscription import request_limit as rl

    try:
        with rl.STATE.lock, rl.STATE.book.tx():
            return int(rl.STATE.used) + int(rl.STATE.reserved)
    except Exception:  # noqa: BLE001 - no ledger: nothing counted
        return 0


# Returns: The run's request count as a round's work begins (pass it to sent_since).
def mark() -> int:
    return counted()


# Returns: True when a request was counted after `mark` returned `at`.
def sent_since(at: int) -> bool:
    return counted() > at


# Returns: The rounds used when the run paused in round `number` (begun at count `at`):
#   `number` once that round's work started sending (or sent_before), else number - 1 (at least 0).
def used_at_pause(number: int, at: int, *, sent_before: bool = False) -> int:
    return number if sent_before or sent_since(at) else max(0, number - 1)


# Records the rounds a pause leaves used on the stop exception (and on the BudgetExceeded
#   inside it), for whoever records its outcome (the CLI, for a loop's pause).
# Side effects: Sets `rounds_used` on the exception objects; objects that refuse the
#   attribute are skipped.
def note(stop: BaseException, rounds_used: int) -> None:
    from harness.record.budget import find_budget_error

    for s in (stop, find_budget_error(stop)):
        if s is not None:
            try:
                s.rounds_used = int(rounds_used)
            except AttributeError:
                pass


# Returns: The rounds a paused outcome records: the integer `rounds_used` the stop (or the
#   BudgetExceeded inside it) carries, else `fallback`.
def of_stop(stop: BaseException, fallback: int) -> int:
    from harness.record.budget import find_budget_error

    for s in (stop, find_budget_error(stop)):
        n = getattr(s, "rounds_used", None)
        if isinstance(n, int) and not isinstance(n, bool):
            return n
    return fallback


# Returns: True when `exc` is the run pausing (a person request, a
#   harness.subscription.plan_role.PlanPaused or a request-limit pause inside it), not a
#   failure; False when that cannot be decided.
def is_pause(exc: BaseException) -> bool:
    from harness.record.budget import find_budget_error

    try:
        from harness.subscription import plan_role, request_limit

        stop = find_budget_error(exc)
        return (getattr(stop, "scope", "") == "person"
                or isinstance(stop, plan_role.PlanPaused) or request_limit.is_pause(stop))
    except Exception:  # noqa: BLE001 - unknown: treated as a failure
        return False


# ------------------------------------------------------------ a loop's builds

# Takes the number of the build about to start: the lowest number a pause handed to this
#   resume, else the next build number.
# Returns: The number.
# Side effects: Updates `facts` (removes the handed-on number, or advances build_serial).
def take_serial(facts: MutableMapping) -> int:
    held = sorted(int(x) for x in facts.get(RESUME_SERIALS) or ())
    if held:
        n = held.pop(0)
        facts[RESUME_SERIALS] = held
        return n
    n = int(facts.get(SERIAL) or 0) + 1
    facts[SERIAL] = n
    return n


# Hands a paused build's number (paused before sending, or with its work cut short) to the
#   resume, which builds that round again under it.
# Side effects: Adds the number to facts["resume_serials"] (sorted, without duplicates).
def give_back(facts: MutableMapping, serial: int) -> None:
    held = {int(x) for x in facts.get(RESUME_SERIALS) or ()}
    held.add(int(serial))
    facts[RESUME_SERIALS] = sorted(held)


__all__ = ("ITERATION_SENT", "RESUME_SERIALS", "SERIAL", "counted", "give_back", "is_pause",
           "mark", "note", "of_stop", "sent_since", "take_serial", "used_at_pause")
