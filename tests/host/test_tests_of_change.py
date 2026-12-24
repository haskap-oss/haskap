# tests/host/test_tests_of_change.py
# Purpose: Checks that Haskap's checks of a change find the tests the change itself sets up when
#   the run was given no test command (harness.host.checks.tests_of_change): a new JavaScript
#   project's node:test files run with Node's own runner; a tree with no tests gives "".
# Used by: pytest. Offline.

from __future__ import annotations

from harness.host import checks


def test_a_new_js_project_with_test_files_is_tested_with_node(tmp_path):
    (tmp_path / "game-logic.test.mjs").write_text("import test from 'node:test';\n", encoding="utf-8")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    assert checks.tests_of_change(tmp_path) == "node --test"


def test_test_files_only_under_node_modules_do_not_count(tmp_path):
    (tmp_path / "node_modules" / "dep").mkdir(parents=True)
    (tmp_path / "node_modules" / "dep" / "a.test.js").write_text("", encoding="utf-8")
    (tmp_path / "index.html").write_text("<p>hi</p>", encoding="utf-8")
    assert checks.tests_of_change(tmp_path) == ""


# A Python project's first tests run with Haskap's own pytest command; Python with none sets up none.
def test_a_changes_first_python_tests_are_run_with_pytest(tmp_path):
    (tmp_path / "slug.py").write_text("def slug(t):\n    return t.lower()\n", encoding="utf-8")
    assert checks.tests_of_change(tmp_path) == ""
    (tmp_path / "test_slug.py").write_text("from slug import slug\n", encoding="utf-8")
    assert checks.tests_of_change(tmp_path) == "pytest -q"
