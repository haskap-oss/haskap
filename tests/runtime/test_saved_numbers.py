# tests/runtime/test_saved_numbers.py
# Purpose: A saved JSON value is a number only when it is one. A boolean must not become 1.0,
#   which would be read as a time or a spending limit.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.runtime.private_json import number


def test_a_boolean_is_not_a_saved_number():
    assert number(True) == 0.0 and number(False) == 0.0
    assert number(1) == 1.0 and number(1.5) == 1.5 and number("2") == 2.0
    assert number(None) == 0.0 and number("no") == 0.0
    assert number(float("nan")) == 0.0 and number(float("inf")) == 0.0
