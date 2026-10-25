# tests/subscriptions/test_plan_call_provider.py
# Purpose: Checks what a plan_call record's provider and route fields mean on every
#   subscription route.
# Used by: pytest (scripts/run_tests.py collects it).
# provider is the plan runtime's session provider (the harness.providers adapter's
# session): "openai" for the Codex session on the ChatGPT plan, "kimi-code-signin" for
# Kimi Code. It equals the connection id only where the two names are the same (Claude
# Code, the GLM Coding Plan). route is the connection the call ran on
# (harness.record.events.PlanCall).

from __future__ import annotations

from harness import providers
from harness.agents import sdk_stages
from harness.ui import troubleshooting


# Checks that each session provider maps to one connection, that the record writes that
# connection as route, and that the pages map the provider back to the same route.
def test_every_session_provider_names_one_route_and_the_record_writes_it():
    sessions = providers.sessions()
    assert sessions["openai"] == "chatgpt" and sessions["kimi-code-signin"] == "kimi-code"
    for provider, route in sessions.items():
        assert providers.adapter(route) is not None, route
        # The route the record writes for a call outside a chain.
        assert sdk_stages._route_fields(
            None, adapter_id=sdk_stages._PROVIDER_ROUTES[provider]) == {"route": route}
        # And the route the pages read back from ``provider`` for a record
        # that has none.
        assert troubleshooting.PLAN_RUNTIME_ROUTE[provider] == route
