# harness/decide/efficacy.py
# Purpose: The earlier name of harness.checks.efficacy, kept for the old system until it is
#   deleted.
# Used by: the old system's imports of harness.decide.efficacy (harness.pipeline, the loop
#   engine and the rest of harness.decide); new code imports harness.checks.efficacy.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.checks import efficacy as _moved

sys.modules[__name__] = _moved
