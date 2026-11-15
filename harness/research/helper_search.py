# harness/research/helper_search.py
# Purpose: The earlier name of harness.providers.search.helper_search, kept for the old system
#   until it is deleted.
# Used by: the old system's imports of harness.research.helper_search (the research agents
#   (harness.research.run, tools and the rest)); new code imports
#   harness.providers.search.helper_search.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.providers.search import helper_search as _moved

sys.modules[__name__] = _moved
