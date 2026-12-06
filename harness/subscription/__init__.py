# harness/subscription/__init__.py
# Purpose: Package for subscription (plan) connections: sign-ins, the pinned plan runtimes, the broker and plan-limit handling.
# Used by: every import of a harness.subscription submodule (the package itself defines no names).
# A role can run on the user's own plan beside the API. The routes each provider
# supports, and their rules, are in docs/models/providers.md and docs/models/providers-policy.md.
# Main parts: ``store`` (sign-in records, apart from API keys, outside every
# sandbox); ``openai_signin``, ``claude_signin``, ``kimi_signin`` (sign-ins);
# ``codex_runtime``, ``claude_code`` with ``claude_runtime``, ``kimi_server`` with
# ``kimi_runtime`` (the pinned runtimes and a role's turns through them);
# ``tool_server`` and ``mcp_bridge`` (the role's Haskap tools over MCP); ``broker``
# (starts a runtime outside the run's sandbox, where the credential is);
# ``plan_role`` (one role's call on a plan); ``classify`` (what a failure was);
# ``policy`` (the run's billing frame); ``continuation`` (a run paused at a plan
# limit); ``request_*``, ``token_enforcement``, ``search_cap`` (the run's request,
# token and search limits as each route holds them).
pass
