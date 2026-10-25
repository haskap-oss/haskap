# harness/runtime/faults.py
# Purpose: Finds a context-window overflow nested inside a wrapped provider exception.
# Used by: harness.cli, harness.loop.calls.
# The SDK raises ConversationRunError with the provider's error as the cause, so a
# fault arrives nested, not at the top. harness.record.budget.find_budget_error walks
# that chain for a budget stop; this module does the same for a context-window
# overflow, so the caller can record it instead of the exception ending the process.
# A context overflow is a harness fault (the size bound in sdk_stages let something
# through) and must stay countable apart from an escalation the candidate earned.
# The match is on the exception's class name, not on an imported litellm class: the
# CLI's top-level handler imports this module and must not load a provider SDK, and
# litellm normalises every provider's overflow to ContextWindowExceededError.

from __future__ import annotations

# litellm's normalised class name. A provider-specific subclass keeps it.
_OVERFLOW_NAMES = frozenset({"ContextWindowExceededError"})


# Returns the class names in the exception's MRO, so a subclass also matches.
def _names(exc: BaseException) -> frozenset[str]:
    return frozenset(k.__name__ for k in type(exc).__mro__)


# Finds the first context-window overflow in an exception and the exceptions it carries.
# Inputs: exc is the caught exception; _seen is internal (ids already visited).
# Returns: The matching exception (exc itself or a nested one), or None.
# The walk follows __cause__, __context__ and ExceptionGroup members. _seen stops
# a loop: an implicit __context__ chain can point back to an exception already in
# the chain, and without it the recursion would not end.
def find_context_overflow(
    exc: BaseException, _seen: frozenset[int] = frozenset()
) -> BaseException | None:
    if id(exc) in _seen:
        return None
    _seen = _seen | {id(exc)}
    if _names(exc) & _OVERFLOW_NAMES:
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            found = find_context_overflow(inner, _seen)
            if found is not None:
                return found
    for nested in (exc.__cause__, exc.__context__):
        if nested is not None:
            found = find_context_overflow(nested, _seen)
            if found is not None:
                return found
    return None
