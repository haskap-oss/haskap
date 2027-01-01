# adapters/claude_bughunter_adapter/kept_by_project.py
# Purpose: What Claude-BugHunter's programs keep between runs, a project's own for each project
#   (harness.entries.pack_kept): the lists of the bounty programs' scopes its `cbh scope import` fetched, its hunt memory
#   and its hit-rate counters (KEPT). Its scope.md, which says what may be tested, is made from those lists, and its
#   engine skips what the memory says is known: what a run on one project leaves there puts no address in another's
#   scope, hides nothing there, and tells it nothing of the first one's findings.
#   Upstream's memory learns across targets. A person who wants that says so in the task (LINE): that run has the memory
#   and the counters (TOGETHER) that all runs with the line have, and never another's lists of scopes.
# Used by: harness.entries.pack_kept, tests/entries/test_claude_bughunter_by_project.py.

from __future__ import annotations

KEPT = ".cache/claude-bughunter"
BY_PROJECT = (KEPT,)
TOGETHER = (f"{KEPT}/memory", f"{KEPT}/attack-metrics")
LINE = r"^[ \t]*memory[ \t]*:[ \t]*all projects[ \t]*$"
MEANS = ("This run used the hunt memory of all projects, as its task asks (\u201cmemory: all projects\u201d). What it noted "
         "of this client can be read in every other run whose task has that line, and what such runs noted of other "
         "clients was open to this one.")
