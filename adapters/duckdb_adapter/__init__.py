# adapters/duckdb_adapter/__init__.py
# Purpose: The adapter for DuckDB (catalog_upstream/duckdb, MIT), a tool that calls no model: it runs
#   the person's SQL over their data files (CSV, Parquet, JSON) from its project's own pinned
#   release build, offline.
# Used by: harness.entries.registry (this folder is the entry's adapter).
