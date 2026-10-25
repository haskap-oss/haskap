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
    ("planning: a Task Planner turn to a ticket", [
        ("chatgpt claude-code glm-coding",
         "tests/planning/test_task_planner_plans.py::test_a_subscription_only_installation_has_its_whole_conversation_on_its_plan", "R"),
        ("kimi-code", "tests/planning/test_task_planner_plans.py::test_kimi_code_runs_the_task_planner_through_its_cli_signed_in_not_with_a_key", "R"),
        ("anthropic", "tests/providers/test_reply_stream.py::test_a_turn_streams_its_reply_in_order_and_never_its_reasoning", "P"),
        ("openai", "tests/journeys/test_prelive_routes.py::test_the_task_planner_on_the_openai_api_writes_the_ticket_through_the_proxy", "P"),
        ("kimi", "tests/journeys/test_prelive_routes.py::test_the_task_planner_on_the_kimi_platform_api_writes_the_ticket_through_the_proxy", "P"),
    ]),
    ("structured output", [
        ("claude-code", "tests/subscriptions/test_claude_roles.py::test_each_request_carries_the_role_s_instructions_tools_and_schema", "R"),
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_an_answer_that_never_matches_its_schema_fails_the_role_not_the_connection", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_role_turn_completes_with_a_haskap_tool_call_and_a_structured_answer", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_the_answer_must_come_in_the_role_s_schema", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_a_builder_works_through_haskap_tools_and_answers_in_its_schema", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_roles.py::test_each_request_carries_the_role_s_instructions_tools_and_schema", "R"),
        ("kimi-code", "tests/subscriptions/test_kimi_signin_run.py::test_a_run_on_kimi_sign_in_passes_its_post_run_validation_and_exits_0", "R"),
        ("anthropic openai", "tests/providers/test_model_requests.py::test_every_role_is_offered_its_own_tools_and_its_response_schema", "P"),
    ]),
    ("streaming", [
        ("anthropic openai", "tests/providers/test_proxy_streaming.py::test_the_answer_reaches_the_client_while_the_provider_is_still_sending", "P"),
        ("anthropic", "tests/providers/test_reply_stream.py::test_the_page_shows_the_draft_as_it_arrives_and_the_reply_once", "P"),
        ("openai", "tests/providers/test_reply_stream.py::test_a_route_that_does_not_stream_says_so_before_its_first_request", "P"),
    ]),
    ("tools: Haskap's MCP tools through the runtime", [
        ("claude-code", "tests/subscriptions/test_claude_roles.py::test_the_role_s_tool_calls_ran_through_haskap_s_tool_server", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_gate.py::test_a_turn_goes_through_the_gate_to_api_z_ai_and_the_gate_records_it", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_the_tools_confinement_holds_for_calls_from_the_runtime", "R"),
        ("chatgpt", "tests/security/test_subscription_boundary.py::test_no_native_tool_runs_although_the_model_calls_every_one", "R"),
        ("kimi-code", "tests/subscriptions/test_kimi_runtime.py::test_the_pinned_cli_signs_in_and_runs_a_turn_with_haskaps_tools_only", "R"),
        ("openai anthropic kimi", "tests/delegation/test_delegation_routes.py::test_on_an_api_route_a_helper_runs_on_the_same_route_with_haskaps_tools_only", "P"),
    ]),
    ("images: the Task Planner and visual roles on a vision route; none where a model takes no images", [
        ("claude-code", "tests/subscriptions/test_claude_roles.py::test_the_visual_inspector_s_screenshots_and_closer_views_arrive_as_images", "R"),
        ("anthropic", "tests/research_vision/test_planner_sees_attachments.py::test_an_image_attachment_reaches_the_planner_request_as_an_image", "P"),
        ("glm-coding", "tests/research_vision/test_vision_no_glm_images.py::test_the_coding_plan_route_hands_claude_code_no_picture_and_starts_no_turn", "F"),
        ("kimi", "tests/journeys/test_demo_walkthrough_lanes.py::test_the_planner_is_sent_the_picture_and_the_builder_gets_text", "P"),
        ("kimi-code kimi", "tests/journeys/test_prelive_routes.py::test_a_kimi_task_planner_is_sent_the_picture_itself", "R"),
    ]),
    ("nested delegation", [
        ("claude-code", "tests/delegation/test_delegation_routes.py::test_on_the_claude_subscription_a_helper_runs_through_the_pinned_claude_code", "R"),
        ("chatgpt", "tests/delegation/test_delegation_routes.py::test_on_the_chatgpt_plan_a_helper_runs_through_the_pinned_codex_with_haskaps_tools_only", "R"),
        ("kimi-code", "tests/delegation/test_delegation_routes.py::test_on_kimi_code_sign_in_a_helper_runs_through_the_pinned_cli_with_haskaps_tools_only", "R"),
        ("glm-coding", "tests/delegation/test_delegation_routes.py::test_on_the_glm_coding_plan_a_helper_runs_through_the_pinned_claude_code_with_haskaps_tools_only", "R"),
        ("claude-code kimi openai anthropic",
         "tests/journeys/test_journey_nested_leads.py::test_the_delegation_tree_is_nested_two_deep_with_each_helper_on_its_own_route", "R"),
    ]),
    ("independent review", [
        ("claude-code glm-coding openai", "tests/journeys/test_journey_handoff.py::test_the_run_finished_through_review_and_its_checks", "R"),
        ("claude-code kimi-code",
         "tests/journeys/test_journey_nested_reviewer.py::test_exactly_the_two_top_level_verdicts_are_counted_and_the_helpers_are_evidence_only", "R"),
        ("glm-coding openai anthropic",
         "tests/journeys/test_prelive_routes.py::test_a_reviewer_on_the_glm_coding_plan_reviews_an_openai_build_and_its_verdict_counts", "R"),
    ]),
    ("fallback along the saved chain, and never outside it", [
        ("claude-code glm-coding", "tests/journeys/test_journey_handoff.py::test_the_chain_transition_and_the_billing_records_name_both_entries", "R"),
        ("glm-coding anthropic", "tests/planning/test_chain_plans.py::test_a_plan_limit_moves_to_the_api_backup_within_the_approved_allowance", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_at_a_limit_what_was_done_is_kept_for_the_entry_that_takes_over", "R"),
        ("chatgpt", "tests/planning/test_task_planner_plans.py::test_a_plan_never_moves_a_turn_to_an_api_model_that_is_not_in_its_chain", "F"),
        ("anthropic openai", "tests/execution/test_chain_execution.py::test_a_call_moves_down_three_backups_in_the_saved_order", "P"),
        ("anthropic openai", "tests/execution/test_chain_execution.py::test_what_the_task_did_never_moves_a_call_to_another_model", "P"),
        ("claude-code glm-coding chatgpt kimi-code anthropic openai kimi",
         "tests/journeys/test_prelive_routes.py::test_a_failed_primary_moves_only_to_its_saved_backup_and_no_other_route_is_asked", "R"),
        ("kimi-code anthropic", "tests/journeys/test_prelive_routes.py::test_a_chain_entry_on_kimi_codes_membership_key_is_never_used", "P"),
    ]),
    ("interruption: switched off or disconnected mid-turn", [
        ("claude-code", "tests/providers/test_connection_switch_plan.py::test_the_claude_subscription_turned_off_mid_turn_ends_before_the_answer", "R"),
        ("glm-coding", "tests/providers/test_connection_switch_plan.py::test_turned_off_mid_turn_the_runtime_ends_before_the_answer_and_its_work_stays_once", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_turned_off_mid_turn_the_codex_runtime_ends_before_the_switch_returns", "R"),
        ("kimi-code", "tests/subscriptions/test_kimi_runtime.py::test_the_pinned_cli_turned_off_mid_turn_ends_before_the_switch_returns", "R"),
        ("claude-code glm-coding chatgpt kimi-code", "tests/providers/test_disconnect_runtimes.py", "R"),
        ("anthropic openai kimi", "tests/providers/test_connection_switch.py::test_turned_off_while_a_call_runs_no_new_request_goes_through_it_and_done_work_stays_once", "P"),
        ("anthropic openai", "tests/providers/test_switch_race.py::test_no_api_request_reaches_the_provider_after_the_switch_is_acknowledged", "P"),
    ]),
    ("reconnect and Resume", [
        ("claude-code chatgpt glm-coding", "tests/execution/test_resume_reconnect_runtimes.py", "R"),
        ("kimi", "tests/execution/test_resume_reconnect_run.py::test_an_api_key_disconnected_mid_run_resumes_on_the_new_key_only_when_the_person_resumes", "P"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_a_paused_call_resumes_its_own_thread_after_a_restart", "R"),
        ("anthropic", "tests/providers/test_disconnect_in_run.py::test_every_connection_disconnected_pauses_with_work_saved_and_reconnecting_starts_nothing", "P"),
        ("kimi-code", "tests/journeys/test_prelive_runtime_interrupts.py::test_on_the_pinned_kimi_cli_a_sign_in_kimi_ended_pauses_until_signed_in_again_then_resume_continues", "R"),
    ]),
    ("malformed and interrupted responses: cut streams, missing usage", [
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_an_interrupted_stream_is_not_a_completed_answer", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_cut_stream_then_a_good_one_completes_once", "R"),
        ("anthropic openai", "tests/providers/test_proxy_streaming.py::test_a_stream_cut_off_before_its_usage_stays_counted_at_its_reservation", "P"),
        ("anthropic", "tests/providers/test_proxy_streaming.py::test_an_anthropic_error_event_ends_the_stream_at_its_reservation", "P"),
        ("anthropic openai", "tests/spending/test_spending_admission.py::test_an_error_is_charged_from_its_usage_and_free_only_when_documented_unprocessed", "P"),
        ("anthropic kimi", "tests/journeys/test_prelive_stream_faults.py::test_a_garbled_stream_is_never_an_answer_and_the_tool_call_before_it_ran_once", "P"),
        ("anthropic kimi", "tests/journeys/test_prelive_stream_faults.py::test_a_stream_that_ends_before_its_documented_end_is_never_a_complete_answer", "P"),
        ("anthropic", "tests/journeys/test_prelive_stream_faults.py::test_an_undocumented_event_between_sound_ones_changes_nothing", "P"),
        ("anthropic kimi", "tests/journeys/test_prelive_stream_faults.py::test_an_answer_without_the_usage_it_was_asked_for_stays_counted_at_its_reservation", "P"),
        ("anthropic kimi", "tests/journeys/test_prelive_stream_faults.py::test_a_route_that_only_ever_sends_garbage_fails_the_role_within_its_retries", "P"),
        ("openai", "tests/journeys/test_prelive_stream_faults.py::test_an_openai_chat_stream_that_is_broken_is_charged_its_usage_or_its_reservation", "P"),
        ("openai", "tests/journeys/test_prelive_stream_faults.py::test_an_openai_responses_stream_that_is_broken_is_charged_its_usage_or_its_reservation", "P"),
        ("claude-code", "tests/journeys/test_prelive_stream_faults.py::test_claude_code_a_broken_answer_is_never_the_role_s_and_the_command_before_it_ran_once", "R"),
        ("claude-code", "tests/journeys/test_prelive_stream_faults.py::test_claude_code_a_stream_cut_mid_answer_every_time_gives_up_within_its_retry_bound", "R"),
        ("claude-code", "tests/journeys/test_prelive_stream_faults.py::test_claude_code_an_answer_that_keeps_arriving_broken_pauses_the_role_with_its_work_saved", "R"),
        ("claude-code", "tests/journeys/test_prelive_stream_faults.py::test_claude_code_an_answer_without_usage_is_taken_once_and_its_request_counted", "R"),
        ("chatgpt", "tests/journeys/test_prelive_stream_faults.py::test_codex_a_broken_response_is_never_the_role_s_and_the_command_before_it_ran_once", "R"),
        ("chatgpt", "tests/journeys/test_prelive_stream_faults.py::test_codex_a_response_that_keeps_breaking_pauses_the_role_with_its_work_saved", "R"),
        ("chatgpt", "tests/journeys/test_prelive_stream_faults.py::test_codex_a_response_garbled_every_time_ends_the_role_without_an_answer", "R"),
        ("chatgpt", "tests/journeys/test_prelive_stream_faults.py::test_codex_a_response_without_usage_is_taken_once_and_its_tokens_not_invented", "R"),
    ]),
    ("timeouts", [
        ("anthropic openai", "tests/spending/test_wall_clock.py::test_a_hung_role_is_stopped_by_its_ceiling", "F"),
        ("kimi", "tests/delegation/test_delegation_reliability.py::test_a_helper_whose_model_never_answers_is_ended_with_its_work_kept", "P"),
        ("anthropic", "tests/spending/test_spending_admission.py::test_a_request_the_upstream_never_answers_stays_counted_at_its_bound", "P"),
        ("claude-code glm-coding chatgpt kimi-code", "tests/journeys/test_prelive_runtime_interrupts.py::test_a_provider_that_never_answers_is_ended_by_the_role_time_limit", "R"),
    ]),
    ("limits without a reset time", [
        ("claude-code",
         "tests/providers/test_limit_retry_world.py::test_an_unknown_reset_limit_recovers_through_try_again_and_every_consumer_follows", "R"),
        ("chatgpt",
         "tests/providers/test_limit_retry_world.py::test_try_again_never_moves_a_turn_to_an_api_model_or_spends_without_the_allowance[chatgpt]", "R"),
        ("glm-coding",
         "tests/providers/test_limit_retry_world.py::test_a_paused_run_recovers_through_try_again_without_the_click_sending_anything", "R"),
        ("kimi-code",
         "tests/providers/test_limit_retry_world.py::test_repeated_refusals_are_bounded_and_the_conversation_keeps_its_message", "F"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_limit_without_a_zone_or_without_a_time_has_no_reset_time", "R"),
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_an_unknown_rate_limit_or_an_ended_sign_in_never_hands_off", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_a_bare_429_is_retried_with_backoff_then_pauses_as_unknown", "R"),
        ("kimi-code", "tests/journeys/test_prelive_runtime_interrupts.py::test_on_the_pinned_kimi_cli_a_limit_with_no_reset_time_pauses_and_try_again_sends_nothing", "R"),
    ]),
    ("partial tool execution: no replayed commands", [
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_a_killed_turn_resumes_its_session_with_the_tool_results_it_had", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_killed_turn_resumes_its_session_with_the_tool_results_it_had", "R"),
        ("claude-code glm-coding", "tests/journeys/test_journey_handoff.py::test_the_completed_tool_action_is_not_replayed_and_the_finished_work_is_kept", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_a_finished_call_is_replayed_without_asking_again", "R"),
        ("anthropic", "tests/execution/test_resume_tool_calls.py::test_a_call_cut_off_while_its_tool_ran_is_not_continued", "F"),
        ("claude-code glm-coding chatgpt kimi-code", "tests/journeys/test_prelive_runtime_interrupts.py::test_a_run_killed_while_a_tool_runs_resumes_without_running_it_again", "R"),
    ]),
    ("no paid fallback without approval", [
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_at_a_limit_with_fallback_off_the_role_pauses_with_its_work_saved", "R"),
        ("glm-coding", "tests/planning/test_chain_plans.py::test_without_the_approved_allowance_a_plan_limit_pauses_the_run_and_sends_nothing_to_the_api", "R"),
        ("glm-coding", "tests/providers/test_connection_switch_plan.py::test_without_the_approved_allowance_a_plan_turned_off_mid_turn_pauses_and_spends_nothing", "R"),
        ("chatgpt", "tests/spending/test_mixed_billing_run.py::test_a_plan_entry_without_a_paid_backup_pauses_at_its_limit_and_resumes_on_the_plan", "R"),
        ("chatgpt", "tests/planning/test_task_planner_plans.py::test_a_plan_at_its_limit_never_moves_a_conversation_to_an_api_model_that_is_connected", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_an_expired_sign_in_pauses_and_never_falls_back", "R"),
        ("anthropic openai", "tests/execution/test_spending_limit_runs.py::test_a_subscription_at_its_usage_limit_never_moves_to_an_api_backup_without_a_limit", "P"),
        ("chatgpt claude-code glm-coding kimi-code",
         "tests/journeys/test_prelive_routes.py::test_a_failed_primary_moves_only_to_its_saved_backup_and_no_other_route_is_asked", "R"),
    ]),
    ("completed work preserved after an interruption", [
        ("claude-code", "tests/subscriptions/test_claude_runtime.py::test_at_a_limit_with_fallback_off_the_role_pauses_with_its_work_saved", "R"),
        ("glm-coding", "tests/subscriptions/test_glm_coding_runtime.py::test_a_stopped_turn_ends_within_its_grace_keeps_completed_steps_and_leaves_no_process", "R"),
        ("chatgpt", "tests/subscriptions/test_subscription_codex.py::test_a_call_interrupted_mid_turn_keeps_its_thread_and_resumes_it", "R"),
        ("anthropic openai", "tests/providers/test_connection_switch.py::test_every_connection_off_pauses_with_work_saved_and_turning_on_starts_nothing", "P"),
    ]),
    # The bounds of the first live tests (docs/billing-and-limits.md).
    ("live-test bounds: planner calls, output tokens, API retries, Stop", [
        ("claude-code", "tests/ui/test_planner_turn_bounds.py", "R"),
        ("claude-code glm-coding",
         "tests/subscriptions/test_runtime_output_bound.py::test_claude_code_is_given_the_owner_s_output_bound_and_the_turn_records_it", "R"),
        ("chatgpt", "tests/subscriptions/test_runtime_output_bound.py::test_codex_documents_no_output_limit_so_none_is_given_and_the_record_says_so", "R"),
        ("kimi-code", "tests/subscriptions/test_runtime_output_bound.py::test_the_kimi_code_cli_is_given_the_owner_s_output_bound_and_the_turn_records_it", "R"),
        ("anthropic openai", "tests/providers/test_live_bounds.py", "P"),
    ]),
]

# The files written for this index: every test in them is part of it.
NEW_FILES = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests" / "journeys").glob("test_prelive_*.py")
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
