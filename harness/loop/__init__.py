# harness/loop/__init__.py
# Purpose: The loop workflow: a bounded state machine a blueprint declares.
# Used by: imported as a package by harness.loop.engine, harness.cli, harness.pipeline,
#   harness.agents.sdk_stages, harness.ui.server and 17 other modules.
#
# The loop workflow: a bounded state machine a blueprint declares in its loop:
# section, run by Haskap from records (engine). Modules:
# - spec: the closed vocabulary of actions, guards and checks, and the validation
#   that refuses an unbounded or ill-formed machine.
# - state: the durable, versioned run state in runs/<id>/state/.
# - ledger and detectors: the work ledger and the failure-mode checks.
# - journal: Haskap's own operations, so a resume never redoes finished work.
# - measure: protected-command measurements in fresh sandbox copies.
# - judge and calls: adapters to the gate, completeness and agent calls.
# - schemas: the output schemas of the loop roles.
# - repair, due, blocks, carry, handoff, dep_handoff: the repair workflow's checks,
#   milestone due rules, judged-block classification, carried criteria, and
#   hand-offs between the workflows of a composed plan.
# spec, state, ledger, detectors and schemas import no SDK. The package module
# itself defines nothing.
