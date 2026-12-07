# harness/checks/test_changes.py
# Purpose: Lists the existing tests a candidate modified or removed, and checks reviewers' analyses of them.
# Used by: harness.checks.requirement_changes.
# A candidate can weaken an existing test instead of fixing the code, and reviewers reading
# the diff can notice and still pass it. So each change to an existing test becomes an
# explicit object: from the base and candidate versions of every test file the diff
# touched, the existing tests modified or removed, with their source before and after. The
# review packet carries that list; the verdict schema asks for one analysis per entry; a
# pass that omits one is incomplete and does not count as approval
# (the gate). Python test files are compared by AST, so a test
# is a function with its decorators, and a comment or formatting change is not a change
# (a docstring change is). Code outside the test functions (module data a parametrize
# points at, fixtures, helpers, a marked Test* class) is compared as one unit and reported
# as a single <module> entry when it changed in a way that can remove protection; a
# non-Python or unparseable test file, a changed pytest configuration section and a new
# conftest.py are each one <file> entry. Standard library and the domain models only.

from __future__ import annotations

import re

# A source longer than this is cut with a marker. A reviewer reading a
# 2,000-line fixture module as one "changed test" is not reviewing a test.
SOURCE_CAP = 6000


MODULE_ENTRY = "<module>"
FILE_ENTRY = "<file>"


# Names pytest calls without being asked: xunit setup/teardown at module,
# class and function level, unittest's module hooks, and pytest's plugin hooks.
_IMPLICIT = re.compile(r"^(setup|teardown)(_|$)|^(setUp|tearDown)|^pytest_", re.IGNORECASE)


# Files whose pytest settings decide which existing tests run.
PYTEST_CONFIG = frozenset({"pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"})


# Returns: One spelling of a changed-test id, "path::Class.method", whitespace stripped and
#   pytest's Class::method form converted.
def normalise_test_id(test_id: str) -> str:
    path, sep, name = test_id.strip().partition("::")
    return f"{path.strip()}{sep}{name.strip().replace('::', '.')}" if sep else path.strip()


