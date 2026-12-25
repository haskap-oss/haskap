# harness/custom_entries/refusals.py
# Purpose: Why a custom entry cannot be used, kept as a saying (harness.ui.words.Said): its
#   English for a model, a log or the agent that makes it, and the person's language on the page.
# Used by: every module of harness.custom_entries.

from __future__ import annotations

from harness.entries.refusals import EntryRefused


# A custom entry, or a file of one, that Haskap refuses (an EntryRefused, so every place that
# shows a catalog entry's refusal shows this one).
class CustomRefused(EntryRefused):
    pass
