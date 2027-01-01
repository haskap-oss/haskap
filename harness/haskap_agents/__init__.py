# harness/haskap_agents/__init__.py
# Purpose: Haskap's one agent of its own, barebones: the planner, named "Haskap" to the person.
#   It is a catalog host agent (the plan's own client: Claude Code, Codex, ...) given a short
#   Haskap skill file (skills/task_planner.md) and Haskap's MCP tools. It plans the task, and
#   makes the workflow that runs the plan (built from the plan's steps, or its own when the
#   steps in order are not enough). Everything else (critics, reviewers, explainers, the work
#   itself) comes from the catalog. Also the group chat around a conversation with Haskap,
#   with guests from the catalog.
# Used by: the UI (harness.ui.agents_routes, harness.ui.plan_runs: the conversation box's plan
#   flow), scripts/live_haskap_agents.py, tests/haskap_agents.
#
#   catalog_view.py  what the agents may read of the catalog, and the checks on a plan
#   hosting.py       a connection -> the host agent's session; cross-family guest choice
#   tools.py         the MCP tools (re-hosting's MCP server, answered here)
#   conversation.py  one conversation: record on disk, one turn at a time, transcripts
#   ledger.py        a conversation's ledger, kept by code and given at the top of every turn:
#                    of, update, text, standing, forget, sync, sync_run (its header has the API
#                    and the stored shape)
#   standing.py      the person's standing requests: found, confirmed (remember_request),
#                    followed by the plan's steps, ended (forget_request, plain words)
#   keeping.py       one writer at a time of what is kept of a conversation, and none once it is deleted
#   recall.py        the rolling summary (LangMem) and the searchable archive (search_memory)
#   planner.py       Haskap's API: start (create, first_turn), say, answer, get, listing,
#                    close, record_run; plan_to_workflow and checked (no model)
#   groupchat.py     guests: roster, invite, dismiss, dismiss_now, mention, post (the chat box),
#                    on_event and watch_run (joining in), here (the strip)
#   plan_versions.py  the earlier versions of a conversation's plan, kept for their cards
#   workflow_recipes.py  reusable workflows: propose (propose_reusable_workflow), save, find and
#                    use one on a task (propose_task's from_workflow); a plan saved as one
#   floor.py         the group chat's floor: who speaks in what order, the two-reply cap, the
#                    person going first, claimed topics (on the ledger), leaving
#
# Python API contract (every call returns a conversation "view" dict; errors are
# AgentError, Busy (someone is speaking: HTTP 409) or hosting.HostUnavailable):
#   view = {id, kind: planner, connection, host: {route, model, family, runtime,
#           entry: credit|None}, state: open|asking|proposed, request, spoken,
#           messages: [{who: person|planner|guest|card|haskap, text, at,
#                       guest?, name?, card?, spoken?, to?}],
#           questions: [{n, question, options: [{label, detail}], recommended: 0,
#                        why_recommended, answer|None}],
#           task: {version, title, goal, request, done_when[], kill_criteria[],
#                  assumptions: [{n, text}], questions[]} | None,
#           plan: [{n, entry, entry_point, does, uses[], credit, works_here}],
#           alternatives: [{summary, tradeoff, plan[]}],
#           suggestions: [{guest, name, why, at}],
#           guests: [{id, name, invited_at, connection, family, cross_family,
#                     note}],
#           (messages of an agent also carry topic and joined_in; a system line of a leave
#            carries left, one of an agent stopped for the person floor: stopped; a message of
#            the person's saying @all with no other agent here carries alone: true)
#           floor: {joined: {agent: [event keys]}, steps_seen: [event keys]},
#           cards: [{guest, name, verdict: agree|concerns|disagree|none, summary, points[],
#                    connection, family, cross_family, task_version, asked,
#                    at, failed?, given_to_agent?}],
#           runs: [{run_id, at, task_version, workflow, connection, max_usd, works_on}]
#                   started from its plan on the LangGraph host (harness.ui.plan_runs),
#           workflow: haskap-host/1 | None (what runs the plan: built from its steps, or
#                   Haskap's own), workflow_from: plan|haskap, workflow_task_version,
#                   workflow_sha256, workflow_notes,
#           recipe: a reusable workflow Haskap proposed (workflow_recipes: {version, name,
#                   description, shape, steps, plan, inputs, checks, delivers, workflow,
#                   workflow_sha256, saved, at}) | absent; from_workflow: the saved workflow
#                   its plan came from ({id, name, inputs}) | None; plan_saved: the plan
#                   version saved as a workflow ({task_version, id, name, at}) | absent,
#           plan_at: when its plan was proposed | absent; plan_versions: the earlier versions
#                   kept ([{version, at, title, steps}], plan_versions; plan_version reads one),
#           usage: {turns, input_tokens, output_tokens}, speaking: bool, live: bool}
