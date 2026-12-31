# tests/runtime/test_saved_numbers.py
# Purpose: A saved JSON value is a number only when it is one. A boolean must not become 1.0,
#   which would be read as a time or a spending limit.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import private_json
from harness.runtime.private_json import number


def test_a_boolean_is_not_a_saved_number():
    assert number(True) == 0.0 and number(False) == 0.0
    assert number(1) == 1.0 and number(1.5) == 1.5 and number("2") == 2.0
    assert number(None) == 0.0 and number("no") == 0.0
    assert number(float("nan")) == 0.0 and number(float("inf")) == 0.0


# The settings lock is never taken through a link planted at its name: opening it
# refuses, and the file the link points at is neither chmodded nor written.
def test_the_settings_lock_is_not_taken_through_a_planted_link(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("the person's own file")
    victim.chmod(0o644)
    lock = private_json.config_dir() / "planted.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.symlink_to(victim)
    with pytest.raises(OSError), private_json.locked("planted.lock"):
        pass
    assert victim.read_text() == "the person's own file"
    assert victim.stat().st_mode & 0o777 == 0o644
    # An ordinary lock still holds and releases.
    with private_json.locked("ordinary.lock"):
        pass
