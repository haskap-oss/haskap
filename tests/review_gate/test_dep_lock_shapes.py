# tests/review_gate/test_dep_lock_shapes.py
# Purpose: Checks that a Python lockfile whose "package" is not an array of tables is
#   reported as not locking the declared requirements instead of raising.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.runtime import dep_files

PYPROJECT = '[project]\nname = "x"\nversion = "1"\ndependencies = ["requests>=2"]\n'


# uv.lock with package = 5, or a string: one contradiction naming requests, no TypeError.
@pytest.mark.parametrize("package", ["5", '"requests"'])
def test_a_lock_package_that_is_not_an_array_is_a_contradiction(package):
    files = {"pyproject.toml": PYPROJECT, "uv.lock": f"version = 1\npackage = {package}\n"}
    out = dep_files.contradictions(files.get)
    assert [p.file for p in out] == ["uv.lock"]
    assert "requests" in out[0].words
