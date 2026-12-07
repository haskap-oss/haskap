# tests/security/test_recorded_run_paths.py
# Purpose: Checks that a run id a record names is read only as a plain name beside this
#   installation's own runs (harness.runtime.own_data.run_named).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.runtime import own_data


# Unit check: own_data.run_named accepts only a plain run name.
def test_a_run_id_is_a_plain_name(tmp_path):
    root = tmp_path / "runs"
    assert own_data.run_named(root, "run-abc") == root / "run-abc"
    for bad in ("/elsewhere/runs/run-abc", "../run-abc", "a/b", "..", ".", "", None):
        assert own_data.run_named(root, bad) is None, bad
