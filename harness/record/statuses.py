# harness/record/statuses.py
# Purpose: The run outcomes a person may approve.
# Used by: harness.github.record (re-exported there).
# A leaf module: it imports nothing from the harness.

from __future__ import annotations

# A person may approve these: publishing refuses the rest.
PUBLISHABLE: tuple[str, ...] = ("awaiting_approval", "ready_for_pr")
