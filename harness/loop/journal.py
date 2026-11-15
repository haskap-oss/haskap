# harness/loop/journal.py
# Purpose: The earlier name of harness.host.journal, kept for the old system until it is
#   deleted.
# Used by: the old system's imports of harness.loop.journal (harness.loop.engine,
#   harness.record.resume_identity); new code imports harness.host.journal.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.host import journal as _moved

sys.modules[__name__] = _moved
