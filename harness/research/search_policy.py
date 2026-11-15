# harness/research/search_policy.py
# Purpose: The earlier name of harness.providers.search.search_policy, kept for the old system
#   until it is deleted.
# Used by: the old system's imports of harness.research.search_policy (the research agents
#   (harness.research.run, tools and the rest)); new code imports
#   harness.providers.search.search_policy.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.providers.search import search_policy as _moved

sys.modules[__name__] = _moved
