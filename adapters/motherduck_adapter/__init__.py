# adapters/motherduck_adapter/__init__.py
# Purpose: The adapter for MotherDuck (nonfree_upstream/motherduck: MotherDuck's terms of
#   service, which license its DuckDB extension to its own customers), a tool that calls no
#   model: DuckDB 1.5.6's own pinned release build (MIT) with MotherDuck's pinned extension,
#   run on the person's MotherDuck account once they accept MotherDuck's terms.
# Used by: harness.entries.registry (this folder is the entry's adapter).
