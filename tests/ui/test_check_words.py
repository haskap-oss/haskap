# tests/ui/test_check_words.py
# Purpose: Checks that every check Haskap records as started has words for the live
#   view.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The live view indexes reader.CHECK_WORDS by the running check's name, so a check
# declared by events.CheckStarted (for example app_launch) without an entry there raises
# KeyError and breaks the run's view while that check runs.

from __future__ import annotations

import typing

from harness.record import events
from harness.ui import reader


# Every check name allowed by events.CheckStarted has an entry in reader.CHECK_WORDS.
def test_every_declared_check_has_live_words():
    declared = set(typing.get_args(events.CheckStarted.model_fields["check"].annotation))
    assert declared, "the check names are read from the event"
    missing = declared - set(reader.CHECK_WORDS)
    assert not missing, f"no live-view words for {sorted(missing)}"
