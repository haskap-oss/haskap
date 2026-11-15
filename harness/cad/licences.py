# harness/cad/licences.py
# Purpose: The earlier name of harness.runtime.licences, kept for the old system until it is
#   deleted.
# Used by: the old system's imports of harness.cad.licences (harness.cad.install); new code
#   imports harness.runtime.licences.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.runtime import licences as _moved

sys.modules[__name__] = _moved
