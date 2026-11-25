# harness/decide/environment.py
# Purpose: The earlier name of harness.checks.environment, kept for the old system until it is
#   deleted.
# Used by: the old system's imports of harness.decide.environment (harness.agents.spec,
#   harness.agents.dev_tools); new code imports harness.checks.environment.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.checks import environment as _moved

sys.modules[__name__] = _moved
