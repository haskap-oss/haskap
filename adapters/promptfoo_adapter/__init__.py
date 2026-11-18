# adapters/promptfoo_adapter/__init__.py
# Purpose: The adapter for promptfoo (catalog_upstream/promptfoo, MIT), the prompt and LLM output
#   evaluation tool, run unmodified on the pinned Node: it judges results against a rubric
#   (its llm-rubric assertion, graded by the run's model) or runs the person's own
#   promptfooconfig.yaml on the run's model, and writes what failed as SARIF 2.1.0, so it can
#   act as a check (a "refine against a rubric" loop's judge).
# Used by: harness.entries.registry (this folder is the entry's adapter).
