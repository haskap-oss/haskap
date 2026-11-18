# adapters/shinka_evolve_adapter/__init__.py
# Purpose: The adapter for ShinkaEvolve (catalog_upstream/shinka-evolve, Apache-2.0), Sakana AI's
#   evolutionary program search: given the person's evaluator and a first program, its model
#   proposes changes generation by generation, each scored by that evaluator, and the best is
#   kept. Haskap re-measures the claimed score with the same evaluator afterwards (a check's
#   measure, harness.checks.remeasure).
# Used by: harness.entries.registry (this folder is the entry's adapter).
