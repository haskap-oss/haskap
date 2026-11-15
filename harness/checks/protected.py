# harness/checks/protected.py
# Purpose: Holds the current run's protected input paths for the sandbox and the path guard to enforce.
# Used by: harness.pipeline and harness.loop.engine (set_current), harness.agents.roles and
#   harness.runtime.protected_fs (current).
#   Moved from harness.decide.protected, kept there as a re-export of this module for the old
#   system until it is deleted.
# The protected inputs of the task this process runs (Ticket.protected_files). Set when a
# run reads its ticket (harness.pipeline; harness.loop.engine.run adds the evaluator's files
# and tests and the rubric) and extended by a loop when it freezes its preregistered
# datasets (harness.loop.engine). Read where an agent's tools are built: the
# paths are made read-only in the sandbox for every process (harness.runtime.protected_fs)
# and given to the path guard (harness.agents.roles.pathguard_hooks), so the agents' own
# tools refuse to change them. This module only stores the list; enforcement is in those
# modules. One run per process, so the module-level value is the run's. The gate's own
# check of the candidate is separate and reads the ticket itself. Deterministic.

from __future__ import annotations

_CURRENT: tuple[str, ...] = ()


# Replaces the run's protected inputs.
# Inputs: paths are repository-relative; surrounding whitespace and slashes are stripped,
#   empty entries and duplicates dropped (order kept).
# Returns: The stored tuple.
# Side effects: Sets the module-level _CURRENT for the whole process.
def set_current(paths) -> tuple[str, ...]:
    global _CURRENT
    _CURRENT = tuple(dict.fromkeys(str(p).strip().strip("/") for p in paths or ()
                                   if str(p).strip().strip("/")))
    return _CURRENT


# Returns: The run's protected input paths (empty until set_current is called).
def current() -> tuple[str, ...]:
    return _CURRENT
