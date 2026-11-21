# harness/research/query_guard.py
# Purpose: The earlier name of harness.providers.search.query_guard, kept for the old system
#   until it is deleted.
# Used by: the old system's imports of harness.research.query_guard (harness.research.tools);
#   new code imports harness.providers.search.query_guard.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.providers.search import query_guard as _moved

sys.modules[__name__] = _moved
