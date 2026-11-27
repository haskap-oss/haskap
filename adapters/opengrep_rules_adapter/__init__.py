# adapters/opengrep_rules_adapter/__init__.py
# Purpose: The adapter for opengrep-rules (nonfree_upstream/opengrep-rules: the opengrep
#   project's fork of the Semgrep rules, under the Commons Clause on the LGPL 2.1), a tool that
#   calls no model: opengrep's own pinned release build (LGPL-2.1-only, as the opengrep entry's)
#   with that rule set at its pinned commit, fetched only once the person accepts its licence.
#   Its rules for the languages the opengrep entry's bundled set lacks are given to that
#   entry's runs too (adapters/opengrep_adapter/runner.py).
# Used by: harness.entries.registry (this folder is the entry's adapter).
