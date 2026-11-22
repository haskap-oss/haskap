# harness/decide/conversations.py
# Purpose: The earlier name of harness.record.conversations, kept for the old system until it
#   is deleted.
# Used by: the old system's imports of harness.decide.conversations (harness.ui.server,
#   harness.ui.conversation_list, harness.ui.conversation_care, harness.decide.conversation_trash,
#   harness.context.project_context and others); new code imports harness.record.conversations.
#
# This name is that module itself (sys.modules), not a copy: whatever is read or replaced
# through either name is the same.

from __future__ import annotations

import sys

from harness.record import conversations as _moved

sys.modules[__name__] = _moved
