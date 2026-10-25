# harness/record/__init__.py
# Purpose: Package for what a run writes down (audit log, spans, budget ledger, pinned
#   prices, checkpoints) and the readers that check pages and resumes against those records.
# Used by: every module that imports a harness.record submodule (`from harness.record import ...`).
# The package module itself defines nothing.
