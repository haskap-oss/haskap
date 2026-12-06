# harness/workflow/__init__.py
# Purpose: Package for workflows: versioned definitions of what a run executes.
# Used by: harness.agents.chain, harness.agents.sdk_stages, harness.agents.spec, harness.cli,
#   harness.decide.criteria_plan, and 41 other modules.
#
# There is one definition id, coding/pipeline, at version 4: a stack of
# workflow blueprints with each agent's model chain (harness.workflow.v4). See
# harness.workflow.definition and docs/guides/workflows.md.
