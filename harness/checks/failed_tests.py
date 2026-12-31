# harness/checks/failed_tests.py
# Purpose: The ids of the failing tests a Python runner's output names: pytest's FAILED lines, its
#   lines for a failing subtest (each counts for the test it is in), and unittest's own report.
# Used by: harness.checks.efficacy (which tests newly fail), harness.runtime.testing (which failed).
#
# A failing subtest (unittest's ``with self.subTest(...)``, pytest's ``subtests`` fixture) has a line
# of its own and, for a unittest test, the only one: "SUBFAILED(region='BC') tests/t.py::T::test_x -
# ..." (pytest 9) or "(region='BC') SUBFAIL tests/t.py::T::test_x - ..." (the pytest-subtests plugin).
# What it says of the subtest is the test's own words, so it is never part of an id. unittest prints
# "FAIL: test_x (pkg.T.test_x) (region='BC')" under a rule of 70 "="; its closing "FAILED
# (failures=2)" names no test. The output is read in Rust:
# harness/platform/shared/native/src/checks/efficacy.rs.

from __future__ import annotations

from harness.platform import native

_RULES = native.part("efficacy")


# Returns: The ids of the tests ``output`` says failed, in the order named, each once. Those of
#   unittest's report are read only when pytest named none.
def failed(output: str) -> tuple[str, ...]:
    return tuple(_RULES.failed(output))


__all__ = ("failed",)
