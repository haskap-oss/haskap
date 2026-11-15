# harness/decide/test_changes.py
# Purpose: The earlier name of harness.checks.test_changes, kept for the old system until it is
#   deleted.
# Used by: the old system's imports of harness.decide.test_changes (harness.pipeline, the loop
#   engine and the rest of harness.decide); new code imports harness.checks.test_changes.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.checks import test_changes as _moved

sys.modules[__name__] = _moved
