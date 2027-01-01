# adapters/bambooai_adapter/kept_by_project.py
# Purpose: What BambooAI keeps between runs, a project's own for each project (harness.entries.pack_kept): its working
#   folder (KEPT), with its analyst's memory, and its web app's threads, datasets, settings and saved keys. The Python
#   its model writes runs beside it and can write in it as it likes, and its analyst takes a card of its memory for an
#   established rule: what one project's data leads it to write there is no other project's.
# Used by: harness.entries.pack_kept, adapters/bambooai_adapter/runner.py, tests/entries/test_bambooai_by_project.py.

from __future__ import annotations

ENTRY, KEPT = "bambooai", "bambooai"
BY_PROJECT = (KEPT,)
