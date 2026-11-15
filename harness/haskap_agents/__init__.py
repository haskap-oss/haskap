# harness/haskap_agents/__init__.py
# Purpose: Haskap's only two agents of its own, barebones: the Task Planner and the Designer.
#   Each is a catalog host agent (the plan's own client: Claude Code, Codex, ...) given a
#   short Haskap skill file (skills/*.md) and Haskap's MCP tools; everything else (critics,
#   reviewers, explainers, the work itself) comes from the catalog. Also the group chat
#   around a Task Planner conversation, with guests from the catalog.
# Used by: the UI (harness.ui.agents_routes, harness.ui.plan_runs: the conversation box's plan
#   flow), scripts/live_haskap_agents.py, tests/haskap_agents.
#
#   catalog_view.py  what the agents may read of the catalog, and the checks on a plan
#   hosting.py       a connection -> the host agent's session; cross-family guest choice
#   tools.py         the MCP tools (re-hosting's MCP server, answered here)
#   conversation.py  one conversation: record on disk, one turn at a time, transcripts
#   planner.py       Task Planner API: start (create, first_turn), say, answer, get,
#                    listing, close, record_run
#   designer.py      Designer API: start (optionally from a planner), say, get, listing,
#                    close; plan_to_workflow (no model)
#   groupchat.py     guests: roster, invite, dismiss, mention, post (the chat box)
#
# Python API contract (every call returns a conversation "view" dict; errors are
# AgentError, Busy (someone is speaking: HTTP 409) or hosting.HostUnavailable):
#   view = {id, kind: planner|designer, connection, host: {route, model, family, runtime,
#           entry: credit|None}, state: open|asking|proposed, request, spoken,
#           messages: [{who: person|planner|designer|guest|card|haskap, text, at,
#                       guest?, name?, card?, spoken?, to?}],
#           questions: [{n, question, options: [{label, detail}], recommended: 0,
#                        why_recommended, answer|None}],
#           task: {version, title, goal, request, done_when[], kill_criteria[],
#                  assumptions: [{n, text}], questions[]} | None,
#           plan: [{n, entry, entry_point, does, uses[], credit, works_here}],
#           alternatives: [{summary, tradeoff, plan[]}],
#           suggestions: [{guest, name, why, at}],
#           guests: [{id, name, placeholder, invited_at, connection, family, cross_family,
#                     note}],
#           cards: [{guest, name, verdict: agree|concerns|disagree|none, summary, points[],
#                    connection, family, cross_family, placeholder, task_version, asked,
#                    at, failed?, given_to_agent?}],
#           runs (planner): [{run_id, at, task_version, workflow, connection, max_usd,
#                   works_on}] started from its plan on the LangGraph host (harness.ui.plan_runs),
#           workflow (designer): haskap-host/1 | None, workflow_version, workflow_sha256,
#           workflow_notes, source (planner id), source_version (its task version),
#           usage: {turns, input_tokens, output_tokens}, speaking: bool, live: bool}
