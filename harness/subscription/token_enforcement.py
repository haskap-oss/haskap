# harness/subscription/token_enforcement.py
# Purpose: States per route how the task token usage limit is held, and builds the pause a call stopped at a token limit ends on.
# Used by: harness.runtime.proxy, harness.subscription.plan_role, harness.agents.sdk_stages, harness.ui.server,
#   harness.ui.token_pause.
# The limit is Settings, Execution's "Task token usage limit"
# (``harness.runtime.token_settings``): the input tokens all requests of one task may
# carry together, across a run and every resume that continues it. It does not
# restrict a model's context (that is each agent's Context management). ``TASK_LIMIT``
# by route: on the API route every request passes Haskap's egress proxy, which
# estimates its input before sending (``observe.CHARS_PER_TOKEN`` characters a token,
# plus images) and does not send one that would pass the limit: hard, on Haskap's
# estimate. On the plan runtimes (Claude Code with either profile, Codex, the Kimi
# Code CLI) no request passes Haskap: the limit is checked before each turn
# (``plan_role``) and a running turn is not cut, so a task can pass it by one turn:
# best effort. Usage that is not known is reported as unknown, never 0; the limit
# then holds on what is known ("at least"). A request too large for its model's
# window is never truncated: the proxy does not send one that does not fit
# (``context_limit``), and a plan call still over its window after the runtime
# compacted sends no further turn (``over_context``); either pauses the run with its
# work saved (``stop``).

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


# Each route and how it holds the token limit and the run's request limit
# (``request_enforcement.TABLE``), for Settings, Execution.
def routes_view() -> list[dict]:
    from harness.subscription import request_enforcement as req

    order = ("api", "claude-code", "glm-coding", "openai", "kimi-code-signin", "copilot")
    return [{"route": r, "name": req.NAMES.get(r, r), "enforcement": TASK_LIMIT[r].enforcement,
             "words": WORDS[TASK_LIMIT[r].enforcement],
             "usage": [USAGE_WORDS[u] for u in TASK_LIMIT[r].usage], "by": TASK_LIMIT[r].by,
             "requests": {"kind": req.TABLE[r].kind, "words": WORDS[req.TABLE[r].kind],
                          "by": req.TABLE[r].by}}
            for r in order]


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


# Why a plan call may not send another turn because of its context.
# Inputs: ``context`` is the call's context record (``last_input_tokens``,
#   ``compactions``); ``working`` the window its Context management keeps to.
# Returns: The reason when the runtime has compacted and the last request still
#   carried more than ``working``; "" otherwise, or when either value is unknown.
def over_context(context: dict | None, working: int | None) -> str:
    context = context or {}
    last = context.get("last_input_tokens")
    if not working or not isinstance(last, int) or last <= working \
            or not context.get("compactions"):
        return ""
    return (f"the conversation is still {last:,} tokens after the runtime compacted it, above "
            f"the {working:,}-token window this agent keeps to; nothing more was sent so that "
            "nothing is cut. Resume goes on from there; a model with a larger window, or Favor "
            "quality in the agent's Context management, gives it more room")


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


# The stop each API call's refused request ended it on, by the call's id
# (the proxy's grant): read once when the call ends (``stop_for``, from
#   ``harness.agents.sdk_stages``: ``_refused`` and a proxied call's ``_decide``).
_STOPS: dict[str, dict] = {}


# Keeps, for API call ``call_id``, why the proxy did not send its request, until
# ``stop_for`` reads it. Ignored for an empty ``call_id``.
# Side effects: Writes the module-level ``_STOPS`` (this process only).
def refuse(call_id: str, *, code: str, detail: str, role: str, model: str, provider: str) -> None:
    if call_id:
        _STOPS[call_id] = {"code": code, "detail": detail, "role": role, "model": model,
                           "provider": provider}


# The pause for an API call whose request the proxy refused at a token limit.
# Returns: A ``plan_role.RequestBoundReached`` built by ``stop``, or None when none
#   was kept. The kept entry is removed (read once).
def stop_for(call_id: str, stage=None):
    got = _STOPS.pop(call_id, None) if call_id else None
    if got is None:
        return None
    return stop(got["code"], got["detail"], role=got["role"], model_ref=got["model"],
                provider=got["provider"], stage=stage)


# A ``classify.BOUND`` failure with ``code`` and ``detail`` and no status.
def failure(code: str, detail: str):
    from harness.subscription import classify

    return classify.Failure(classify.BOUND, detail, None, code)


# Builds the pause a call stopped at a token limit ends on: a
# ``plan_role.RequestBoundReached`` (no backup is asked, the work is saved, a resume
# goes on) whose detail is "Paused: " plus ``detail``.
# Returns: The exception instance; the caller raises it.
def stop(code: str, detail: str, *, role: str, model_ref: str, provider: str = "",
         thread_id: str = "", stage=None, requests: int = 0):
    from harness.subscription import plan_role

    s = plan_role.RequestBoundReached(failure(code, detail), role=role, model_ref=model_ref,
                                      provider=provider, thread_id=thread_id, stage=stage,
                                      requests=requests)
    s.detail = "Paused: " + detail
    s.args = (s.detail,)
    return s


__all__ = ("BEST_EFFORT", "CONTEXT_CODE", "ESTIMATED", "HARD", "REPORTED", "RUN_INPUT_CODE",
           "TASK_LIMIT", "UNKNOWN", "Holding", "context_limit", "of", "over_context", "refuse",
           "routes_view", "run_input_limit", "run_input_words", "stop", "stop_for", "view")
