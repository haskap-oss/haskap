# harness/record/statuses.py
# Purpose: Defines once the sets of run outcomes that decide which actions a run allows.
# Used by: harness.cli, harness.decide.retention, harness.github.record,
#   harness.record.{reassess,resume_preview,work_plan}, harness.runtime.newer_base,
#   harness.ui.{completeness_view,execution,fault_view,reader,server,story,troubleshooting,working_copy}.
# One definition of each set, so the page, the CLI, publish and prune cannot disagree.
# A leaf module: it imports nothing from the harness. The full status vocabulary is
# harness.pipeline.TicketStatus; these are the subsets that gate an action.

from __future__ import annotations

# A person may approve these: publish refuses the rest, the reader offers
# approval only on these, and prune never deletes them.
PUBLISHABLE: tuple[str, ...] = ("awaiting_approval", "ready_for_pr")

# A run that stopped before anything was judged. Every other outcome is an
# answer, and resuming would pay to ask the question again. The reader's
# "resume" action is offered on exactly these.
RESUMABLE: frozenset[str] = frozenset({"interrupted", "escalated_deadline",
                                      "escalated_request_bound",
                                      # paused before sending at the request limit or
                                      # outside a resume's approved plan
                                      "paused_scope",
                                      # an owner's Pause of a loop run (harness.loop)
                                      "paused_by_owner",
                                      # a durable mid-workflow Person review
                                      "awaiting_review",
                                      # a Library limit can be raised or space freed
                                      "storage_limit_reached"})
# Resumable only with an approval of more budget bound to its checkpoint
# (harness.record.checkpoints); the page offers approval, not a plain resume.
RESUMABLE_WITH_APPROVAL: frozenset[str] = frozenset({"paused_budget", "paused_limit"})

# What a `run_failed` record's ``outcome`` says stopped the run when it was an
# agent or its connection, not the harness: the role could not finish (or the
# SDK found it stuck), the provider refused it, its chain ran out, it ran past
# its time limit. ``request_bound`` (the agent used its whole request bound
# outside any ticket; resumable, ``escalated_request_bound``) is not in the set:
# each reader names it on its own. Any other outcome ("error", or an older
# record's) is a harness fault.
AGENT_RUN_FAILURES: frozenset[str] = frozenset({
    "agent_failed", "stuck", "provider_refused", "chain_exhausted", "role_timeout"})
