# tests/execution/test_detect_test_command.py
# Purpose: Checks the test command Haskap detects from a repository's files, and the words for a
#   test command whose program is not installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os

import pytest

from harness.checks import environment
from harness.checks.exit_codes import runner_error


def _js(tmp_path, *lockfiles, test="node --import tsx --test tests/*.test.ts"):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": test}}), encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "a.test.ts").write_text("", encoding="utf-8")
    for name in lockfiles:
        (tmp_path / name).write_text("", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("lock, command", [
    (None, "npm test"), ("pnpm-lock.yaml", "pnpm test"), ("yarn.lock", "yarn test"),
    ("bun.lockb", "bun test")])
def test_a_js_repository_gets_the_package_managers_test_command(tmp_path, lock, command):
    found = environment.detect_test_command(_js(tmp_path, *([lock] if lock else [])), "pytest -q")
    assert found["command"] == command and found["source"] == "detected"


def test_the_npm_placeholder_script_is_no_test_command(tmp_path):
    found = environment.detect_test_command(
        _js(tmp_path, test='echo "Error: no test specified" && exit 1'), "pytest -q")
    assert found["command"] == "" and found["source"] == "none"


def test_go_and_cargo_and_python(tmp_path):
    (tmp_path / "go.mod").write_text("module x\n", encoding="utf-8")
    assert environment.detect_test_command(tmp_path, "pytest -q")["command"] == "go test ./..."
    py = tmp_path / "py"
    py.mkdir()
    (py / "pytest.ini").write_text("", encoding="utf-8")
    assert environment.detect_test_command(py, "pytest -q")["command"] == "pytest -q"
    rs = tmp_path / "rs"
    rs.mkdir()
    (rs / "Cargo.toml").write_text("", encoding="utf-8")
    assert environment.detect_test_command(rs, "pytest -q")["command"] == "cargo test"


def test_a_js_repository_without_tests_has_no_command(tmp_path):
    (tmp_path / "index.js").write_text("", encoding="utf-8")
    assert environment.detect_test_command(tmp_path, "pytest -q")["command"] == ""


def test_a_missing_program_is_named():
    assert runner_error(127, "FOO=1 npm test") == (
        "npm is not installed on this computer, or not on the run's PATH")
    assert runner_error(127) == "the command was not found"


# A JavaScript project with a few Python scripts and their tests (or pytest in a requirements
# file) is tested with its own test script; one set up for pytest keeps pytest.
def test_a_js_projects_own_script_wins_over_stray_python_tests(tmp_path):
    from harness.checks.environment import detect_test_command

    (tmp_path / "package.json").write_text('{"scripts": {"test": "node --test"}}', encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "test_tool.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
    (tmp_path / "requirements-dev.txt").write_text("pytest\n", encoding="utf-8")
    assert detect_test_command(tmp_path, "pytest -q")["command"] == "npm test"
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    assert detect_test_command(tmp_path, "pytest -q")["command"] == "pytest -q"


# A named pipe called package.json is no project's file: opening it would wait for ever.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this system has no named pipes")
def test_a_named_pipe_is_not_read(tmp_path):
    os.mkfifo(tmp_path / "package.json")
    os.symlink("package.json", tmp_path / "setup.cfg")
    assert environment.detect_test_command(tmp_path, "pytest -q")["source"] == "default"
