# harness/record/revision.py
# Purpose: The number a person is shown for a revision a run's records hold.
# Used by: harness.github.record, harness.ui.run_naming.
# Revision 1 is the original candidate; revision 2 the first one made after feedback. A person
# is shown the stored number less one: the first revision asked for is "Revision 1".

from __future__ import annotations


# Returns: The revision number a person is shown for stored number n (0 for none).
def shown_number(n) -> int:
    try:
        return max(int(n) - 1, 0)
    except (TypeError, ValueError):
        return 0
