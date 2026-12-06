# harness/ui/troubleshooting.py
# Purpose: A connection's name as a person reads it.
# Used by: harness.providers.{availability,chain}, harness.ui.step_details, and the old
#   system's harness.subscription.continuation and harness.record.resume_needs.
#
# Static words, not state: nothing is taken from today's profiles or connections. A run's
# report (the old run page's) is harness.ui.run_troubleshooting.

from __future__ import annotations

from contextvars import ContextVar

# A connection (an adapter id) as a person names it. Static words, not state.
CONNECTION = {
    "anthropic": "Anthropic API", "claude-code": "Claude subscription",
    "openai": "OpenAI API", "chatgpt": "ChatGPT plan",
    "glm": "GLM API", "glm-coding": "GLM Coding Plan",
    "kimi": "Kimi Platform API", "kimi-code": "Kimi Code",
    "local": "Local model",
}
# Kimi Code reached through the Kimi sign-in (Kimi's own CLI, ``kimi_via``
# ``signin``), not a membership key: a plan call names it by its runtime, and a
# run that used it says so in ``billing_routes`` (``SIGNED_IN``).
KIMI_SIGNIN = "Kimi Code (Kimi sign-in)"
# The routes of the run being described that it reached through a sign-in, set
# while one run's report or page is built.
SIGNED_IN: ContextVar[frozenset[str]] = ContextVar("haskap_signed_in_routes", default=frozenset())
# The plan runtime a plan call names, as the connection that served it.
PLAN_RUNTIME_ROUTE = {"claude-code": "claude-code", "openai": "chatgpt", "chatgpt": "chatgpt",
                      "glm-coding": "glm-coding", "kimi-code": "kimi-code",
                      "kimi-code-signin": "kimi-code", "copilot": "copilot"}


# Returns a connection's name from its adapter id; an unknown id is shown as recorded.
# Kimi Code, in a run that reached it through the Kimi sign-in (the SIGNED_IN context
# variable, or the "kimi-code-signin" id), is named KIMI_SIGNIN.
def connection_of(route: str) -> str:
    if route == "kimi-code-signin" or (route == "kimi-code" and route in SIGNED_IN.get()):
        return KIMI_SIGNIN
    return CONNECTION.get(route, route)
