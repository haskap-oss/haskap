# harness/agents/output_allowance.py
# Purpose: The earlier name of harness.runtime.output_allowance, kept for the old system until
#   it is deleted.
# Used by: the old system's imports of harness.agents.output_allowance (harness.agents.roles);
#   new code imports harness.runtime.output_allowance.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.runtime import output_allowance as _moved

sys.modules[__name__] = _moved
