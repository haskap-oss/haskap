# harness/entries/refusals.py
# Purpose: A catalog entry's refusal kept as its saying (harness.ui.words.Said): str() its English,
#   what a model, a log or another part of Haskap reads; said_error_text(exc) the person's
#   language, what the entry's Setup and the Catalog show.
# Used by: harness.entries.optional_terms, services, schedules and entry_cache (their refusals),
#   harness.ui.entry_setup_routes (shows them).

from __future__ import annotations

from harness.ui.words import Said


# What a catalog entry was asked to do (its Setup, or a run of it) cannot be done (a ValueError).
class EntryRefused(Said, ValueError):

    # Where the project of the run's folder may have been before, when that is why (harness.entries.project_names.was_at).
    moved_from = ""


# Returns: An EntryRefused that says what another refusal says (an error, or a reason a check
#   gave): its saying when it keeps one (a Said error, a text kept with its saying by
#   harness.runtime.language.kept), else its English as it is.
def refused_as(why) -> EntryRefused:
    say = getattr(why, "say", None)
    return EntryRefused(say if isinstance(say, dict) else {"t": str(why), "v": {}})
