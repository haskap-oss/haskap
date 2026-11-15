# harness/decide/attachments.py
# Purpose: The earlier name of harness.documents.attachments, kept for the old system until it
#   is deleted.
# Used by: the old system's imports of harness.decide.attachments (the earlier Task Planner
#   (harness.decide.image_inspection, harness.agents, harness.ui.server)); new code imports
#   harness.documents.attachments.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.documents import attachments as _moved

sys.modules[__name__] = _moved
