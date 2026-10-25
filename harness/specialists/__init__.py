# harness/specialists/__init__.py
# Purpose: The agent library's specialists as they run (browser, tests, documentation).
# Used by: imported as a package by harness.agents.sdk_stages, harness.loop.engine, harness.cli,
#   harness.agents.roles, harness.record.reassess and 30 other modules.

# The package holds the browser sandbox and its broker (browser, browser_worker), what each
# specialist does and what counts as its result (runners), the Documentation role's modules
# (documentation, doc_*), and when each specialist runs in a run (engine).
