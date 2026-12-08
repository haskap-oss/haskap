# harness/subscription/token_enforcement.py
# Purpose: States per route how the task token usage limit is held, and the failure a request
#   refused at a token limit is noted with.
# Used by: harness.runtime.proxy (context_limit, run_input_limit, run_input_words, failure).
# The limit is Settings, Execution's "Task token usage limit"
# (``harness.runtime.token_settings``): the input tokens all requests of one task may carry
# together. ``TASK_LIMIT`` by route: on the API route every request passes Haskap's egress
# proxy, which estimates its input before sending (``observe.CHARS_PER_TOKEN`` characters a
# token, plus images) and does not send one that would pass the limit: hard, on Haskap's
# estimate. On the plan runtimes no request passes Haskap: best effort. Usage that is not known
# is reported as unknown, never 0. A request too large for its model's window is never
# truncated: the proxy does not send one that does not fit (``context_limit``).

from __future__ import annotations

from dataclasses import dataclass

from harness.runtime import token_settings

HARD = "hard"
BEST_EFFORT = "best_effort"
REPORTED, ESTIMATED, UNKNOWN = "reported", "estimated", "unknown"
# The failure codes of a call stopped at a token limit (``classify.BOUND``:
# nothing about the connection, no backup is asked; the run pauses with its
# work saved).
CONTEXT_CODE = "haskapContextLimit"
RUN_INPUT_CODE = "haskapRunInputLimit"


# How one route holds the task token limit (``enforcement``), how its counted usage
# is known (``usage``), and the words for it (``by``).
@dataclass(frozen=True)
class Holding:
    enforcement: str      # HARD | BEST_EFFORT
    usage: tuple[str, ...]  # how the counted usage is known
    by: str


_PLAN = Holding(BEST_EFFORT, (REPORTED, UNKNOWN),
                "checked before each turn from what the runtime reported of each request; a "
                "turn already running is not cut, so the task can go past the limit by what "
                "one turn sends; a turn stopped before it reported counts as unknown")

TASK_LIMIT: dict[str, Holding] = {
    "api": Holding(HARD, (REPORTED, ESTIMATED, UNKNOWN),
                   "Haskap's egress proxy measures each request before it is sent and does not "
                   "send one that would pass the limit (on its estimate of the input; the "
                   "provider's own count may differ a little); usage as the provider reports "
                   "it, else the measured input"),
    "claude-code": _PLAN,
    "glm-coding": _PLAN,
    "openai": _PLAN,
    "kimi-code-signin": _PLAN,
    "copilot": _PLAN,
}
WORDS = {HARD: "Hard limit", BEST_EFFORT: "Best effort"}
USAGE_WORDS = {REPORTED: "reported", ESTIMATED: "estimated", UNKNOWN: "unknown"}


# The entry for a plan provider id; anything else is the API route.
def of(provider: str) -> Holding:
    return TASK_LIMIT.get(provider) or TASK_LIMIT["api"]


# The route's entry as a call's record keeps it, with the current task limit.
def view(provider: str) -> dict:
    h = of(provider)
    return {"task_limit": token_settings.current().task_limit, "enforcement": h.enforcement,
            "usage": list(h.usage)}


# ------------------------------------------------------------------ checks

# The task token usage limit now (token_settings.current).
def run_input_limit() -> int:
    return token_settings.current().task_limit


# The most input one API request to ``model`` may carry: its window on the
# connection less the output it asks for (counted as at most half the window).
# Returns: The token count, or None when the registry does not know the window (the
#   provider's own limit then applies).
def context_limit(adapter: str, model: str, requested_output: int | None) -> int | None:
    from harness.catalog import capabilities

    window = capabilities.window(adapter, model, "")
    if not window:
        return None
    return window - min(int(requested_output or 0), window // 2)


# The reason text for stopping at the task's token limit.
# Inputs: ``before`` is what earlier runs of the task carried; ``unknown`` the runs
#   or turns with no usage on record (the figure is then "at least"); ``held`` what
#   requests sent at the same time and not answered yet are measured to carry.
def run_input_words(used: int, limit: int, more: int = 0, before: int = 0,
                    unknown: int = 0, held: int = 0) -> str:
    tail = f" and the next request would carry about {more:,} more" if more else ""
    if held:
        tail = f", requests running now carry about {held:,} more" + tail

    whose = (f"this task's requests ({before:,} of them in the runs this one continues)"
             if before else "this task's requests")
    least = "at least " if unknown else ""
    gap = (f" ({unknown} with no usage on record, counted as unknown)" if unknown else "")
    return (f"{whose} carried {least}{used:,} input tokens{gap} of its limit of {limit:,}{tail}; "
            f"nothing more was sent. Raise \"{token_settings.LABEL}\" in Settings → Execution "
            "to let it go on: a resume gets only what is left of it")


# A ``classify.BOUND`` failure with ``code`` and ``detail`` and no status.
def failure(code: str, detail: str):
    from harness.subscription import classify

    return classify.Failure(classify.BOUND, detail, None, code)


__all__ = ("BEST_EFFORT", "CONTEXT_CODE", "ESTIMATED", "HARD", "REPORTED", "RUN_INPUT_CODE",
           "TASK_LIMIT", "UNKNOWN", "Holding", "context_limit", "failure", "of", "run_input_limit",
           "run_input_words", "view")
