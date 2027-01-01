# adapters/codex_security_adapter/kept_by_project.py
# Purpose: Codex Security's state folder (STATE), a project's own for each project (harness.entries.pack_kept): its scan
#   history, with the findings the person closed as false, which a later scan is told of, and the home its Codex runs in,
#   whose instructions it reads. The commands of a scan's Codex can write there: what one project's scan leaves tells no
#   scan of another project what to find, and shows it nothing of the first one's findings.
# Used by: harness.entries.pack_kept, adapters/codex_security_adapter/runner.py,
#   tests/entries/test_codex_security_by_project.py.

from __future__ import annotations

ENTRY, STATE = "codex-security", "state"
BY_PROJECT = (STATE,)
