# harness/context/__init__.py
# Purpose: Package for context and continuation across runtimes.
# Used by: every importer of one of its modules.

# What Haskap observes of a runtime's own context handling (observe), and the project context
# shared between the conversations of a project: its items (project_sources), their derived
# local index (project_index), the background indexer (project_indexer), what Haskap knows of
# a project (project_knowledge) and its reading for a page (project_context). Haskap's records
# are the authority; the index is a working aid built from them.
