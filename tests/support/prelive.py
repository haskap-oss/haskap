# tests/support/prelive.py
# Purpose: The pre-live verification index: every execution path on every route, before any real credential is connected.
# Used by: Makefile (`make test-prelive` runs `python -m tests.support.prelive --check` and
#   `--args`), tests/journeys/test_prelive_index.py.
# One index of the tests that verify each path, with which route each covers and how: R the real
# pinned runtime (Claude Code, Codex, the Kimi Code CLI) against a stand-in of its provider, P
# Haskap's own model client, the real SDK and egress proxy against an HTTP stand-in, F the
# production code with a scripted model, or a stand-in in place of the runtime itself. Nothing here
# reaches a provider: the stand-ins listen on 127.0.0.1 and the network guard refuses anything else
# (tests/conftest.py).
# The tests themselves live in their feature directories; the ones written for this index are
# tests/journeys/test_prelive_*.py. tests/journeys/test_prelive_index.py checks that every entry
# here is still collected, so the index cannot silently lose a test that was renamed or moved.
#     python -m tests.support.prelive            # the map, path by path
#     python -m tests.support.prelive --args     # the node ids, one a line
#     python -m tests.support.prelive --check    # the runtimes it needs; exit 1 if one is missing

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# The routes: four subscriptions through their providers' own runtimes, three
# API keys through Haskap's client (the GLM API is not supported:
# tests/providers/test_glm_api_removed.py).
PLAN_ROUTES = ("claude-code", "glm-coding", "chatgpt", "kimi-code")
API_ROUTES = ("anthropic", "openai", "kimi")

# (path, [(routes, node id, how)]). A node id without a parameter selects all
# of a test's parameters. Every route named must be one the test exercises.
PATHS: list[tuple[str, list[tuple[str, str, str]]]] = [
    ("structured output", [
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_an_answer_that_never_matches_its_schema_fails_the_role_not_the_connection", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_the_answer_must_come_in_the_role_s_schema", "R"),
    ]),
    ("streaming", [
        ("anthropic openai", "tests/providers/test_proxy_streaming.py::test_the_answer_reaches_the_client_while_the_provider_is_still_sending", "P"),
    ]),
    ("tools: Haskap's MCP tools through the runtime", [
        ("kimi-code", "tests/subscriptions/test_kimi_runtime.py::test_the_pinned_cli_signs_in_and_runs_a_turn_with_haskaps_tools_only", "R"),
    ]),
    ("a request reaches its route's own endpoint only", [
        ("kimi", "tests/providers/test_api_credentials.py::test_a_kimi_platform_key_goes_to_its_own_regions_endpoint_only", "P"),
    ]),
    ("independent review", [
        # A host run's change and every other result are reviewed by a model of another family
        # (harness.host.checks, harness.checks.review), on stand-in connections.
        ("claude-code chatgpt",
         "tests/host/test_host_checks.py::test_with_no_reviewer_named_a_connected_plan_of_another_family_reviews_it", "F"),
        ("claude-code chatgpt",
         "tests/host/test_general_checks.py::test_the_reviewer_is_of_another_family_or_there_is_none", "F"),
    ]),
    ("malformed and interrupted responses: cut streams, missing usage", [
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_an_interrupted_stream_is_not_a_completed_answer", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_cut_stream_then_a_good_one_completes_once", "R"),
        ("anthropic openai", "tests/providers/test_proxy_streaming.py::test_a_stream_cut_off_before_its_usage_stays_counted_at_its_reservation", "P"),
        ("anthropic", "tests/providers/test_proxy_streaming.py::test_an_anthropic_error_event_ends_the_stream_at_its_reservation", "P"),
        ("openai", "tests/journeys/test_prelive_stream_faults.py::test_an_openai_chat_stream_that_is_broken_is_charged_its_usage_or_its_reservation", "P"),
        ("openai", "tests/journeys/test_prelive_stream_faults.py::test_an_openai_responses_stream_that_is_broken_is_charged_its_usage_or_its_reservation", "P"),
    ]),
    ("limits without a reset time", [
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_limit_without_a_zone_or_without_a_time_has_no_reset_time", "R"),
    ]),
    ("partial tool execution: no replayed commands", [
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_a_killed_turn_resumes_its_session_with_the_tool_results_it_had", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_killed_turn_resumes_its_session_with_the_tool_results_it_had", "R"),
    ]),
    ("completed work preserved after an interruption", [
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_stopped_turn_ends_within_its_grace_keeps_completed_steps_and_leaves_no_process", "R"),
    ]),
]

# The files written for this index: every test in them is part of it.
NEW_FILES = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "tests" / "journeys").glob("test_prelive_*.py")
                   if p.name != "test_prelive_index.py")

# The pinned runtimes the set needs on this computer; --check reports a missing one.
# (make test-prelive also requires Chrome and the sandbox: a test fails, never skips.)
RUNTIMES = {"Claude Code (claude-code, glm-coding)": "./setup.sh install claude-code",
            "Codex (chatgpt)": "./setup.sh install codex",
            "Kimi Code CLI (kimi-code)": "./setup.sh install kimi-code"}


# Every node id of the index, in order without duplicates, then the written-for-the-index files
# not already named.
def node_ids() -> list[str]:
    seen: list[str] = []
    for _, entries in PATHS:
        for _, nid, _ in entries:
            if nid not in seen:
                seen.append(nid)
    return seen + [f for f in NEW_FILES if f not in seen]


# The pinned runtimes that are not installed, each with the command that installs it.
def missing_runtimes() -> list[str]:
    from harness.runtime import toolchains
    from harness.subscription import claude_code, kimi_server

    found = {"Claude Code (claude-code, glm-coding)": claude_code.installed(),
             "Codex (chatgpt)": toolchains.codex(),
             "Kimi Code CLI (kimi-code)": kimi_server.installed()}
    return [f"{name}: not installed; run {RUNTIMES[name]}" for name, ok in found.items() if not ok]


# The index as text: each path with its entries (how, routes, node id), then the files written for it.
def _map() -> str:
    lines = []
    for path, entries in PATHS:
        lines.append(path)
        for routes, nid, how in entries:
            lines.append(f"  {how}  {routes:<40} {nid}")
    if NEW_FILES:
        lines.append("written for this index (every path, the gaps above): " + ", ".join(NEW_FILES))
    return "\n".join(lines)


# Prints the map (default) or the node ids (--args); with --check, reports missing runtimes.
# Returns: 1 with --check when a runtime is missing, else 0.
def main(argv: list[str]) -> int:
    if "--check" in argv:
        missing = missing_runtimes()
        for m in missing:
            print(f"prelive: {m}", file=sys.stderr)
        return 1 if missing else 0
    print("\n".join(node_ids()) if "--args" in argv else _map())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
