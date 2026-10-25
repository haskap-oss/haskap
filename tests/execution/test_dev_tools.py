# tests/execution/test_dev_tools.py
# Purpose: Checks the developer tools an agent may be given: structured test runs, code search and git history, on real fixture projects and repositories.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The test runner runs a tiny pytest project and a tiny node --test project for real, confined as
# Haskap's own test runs are, and its counts and each failure's file:line must be the real
# outcome; a subset and a keyword run only those; the run is stopped at its time limit and on an
# interrupt with its whole process tree (a grandchild in its own session too); the tests cannot
# write outside their copy or read a hidden place. Code search finds exact file:line:text with
# context, skips links, binaries, credentials files and node_modules, and keeps its limits. Git
# history reads log, blame and past commits of the copy's own history only, hides credentials
# files, and nothing the tool can run writes the repository. An agent gets the tools only through
# its capabilities, and the path guard judges the reading ones as reads.

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from harness.agents import dev_tools
from harness.agents.dev_tools import Place
from harness.runtime import confine

needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")
ROOT = Path(__file__).resolve().parents[2]
PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q"

CALC_TESTS = '''\
import pytest


def helper(x):
    assert x == 3, "x should be three"


def test_ok():
    assert 1 + 1 == 2


def test_bad():
    helper(2)


class TestMore:
    def test_listed(self):
        assert [1] == [2]


@pytest.mark.skip(reason="not today")
def test_later():
    pass
'''


# Returns: The 1-based number of the first line of text holding needle.
def _line(text: str, needle: str) -> int:
    return next(i for i, ln in enumerate(text.splitlines(), 1) if needle in ln)


# Returns: A pytest project in tmp_path/name with the given test files, and its Place.
def _project(tmp_path: Path, files: dict[str, str], name: str = "proj",
             command: str = PYTEST) -> tuple[Path, Place]:
    proj = tmp_path / name
    for rel, text in files.items():
        (proj / rel).parent.mkdir(parents=True, exist_ok=True)
        (proj / rel).write_text(text)
    scratch = tmp_path / f"{name}-scratch"
    scratch.mkdir()
    return proj, Place(proj, writable=[proj], scratch=scratch, command=command)


# A failing pytest run reports the real counts and, for each failure, its id, the file:line
# where it failed (the assertion in the helper, not the test's def), the message and a trace,
# read from the JUnit report; the text says it is the agent's own run.
@needs_landlock
def test_a_pytest_run_reports_the_real_counts_and_where_each_test_failed(tmp_path):
    _, place = _project(tmp_path, {"tests/test_calc.py": CALC_TESTS})
    res = dev_tools.run_tests(place)
    assert res["state"] == "failed" and res["from"] == "junit" and res["by"] == "agent", res
    assert res["counts"] == {"passed": 1, "failed": 2, "errors": 0, "skipped": 1}
    got = {f["id"]: f for f in res["failures"]}
    assert set(got) == {"tests/test_calc.py::test_bad", "tests/test_calc.py::TestMore::test_listed"}
    bad = got["tests/test_calc.py::test_bad"]
    assert (bad["file"], bad["line"]) == ("tests/test_calc.py", _line(CALC_TESTS, "x == 3"))
    assert "x should be three" in bad["message"] and bad["trace"]
    listed = got["tests/test_calc.py::TestMore::test_listed"]
    assert listed["line"] == _line(CALC_TESTS, "[1] == [2]")
    text = dev_tools.tests_text(res)
    assert "not Haskap's check" in text and f"tests/test_calc.py:{bad['line']}" in text
    # Nothing the run wrote stays in the copy: the report is in the scratch folder.
    assert not (place.workspace / ".pytest_cache").exists()


# A subset and a keyword run only those tests; the same suite run through shell syntax (no
# JUnit report can be asked of it) is read from its output, with the same counts and places.
@needs_landlock
def test_a_subset_a_keyword_and_a_shell_command(tmp_path):
    _, place = _project(tmp_path, {"tests/test_calc.py": CALC_TESTS})
    res = dev_tools.run_tests(place, tests=["tests/test_calc.py::test_ok"])
    assert res["state"] == "passed" and res["counts"]["passed"] == 1, res
    assert sum(res["counts"].values()) == 1
    res = dev_tools.run_tests(place, keyword="listed")
    assert [f["id"] for f in res["failures"]] == ["tests/test_calc.py::TestMore::test_listed"]
    assert res["counts"]["passed"] == 0 and res["counts"]["failed"] == 1
    refused = dev_tools.run_tests(place, tests=["../elsewhere/test_x.py"])
    assert refused["state"] == "refused" and "inside your working copy" in refused["error"]

    _, shell = _project(tmp_path, {"tests/test_calc.py": CALC_TESTS}, "shell",
                        command=f"cd . && {PYTEST}")
    res = dev_tools.run_tests(shell)
    assert res["runner"] == "other" and res["from"] == "output", res
    assert res["counts"] == {"passed": 1, "failed": 2, "errors": 0, "skipped": 1}
    bad = next(f for f in res["failures"] if f["id"].endswith("::test_bad"))
    assert bad["line"] == _line(CALC_TESTS, "x == 3") and "x should be three" in bad["message"]
    assert "takes no list of tests" in dev_tools.run_tests(shell, tests=["tests"])["error"]


# A tiny node project whose npm test runs node --test: the counts and the failing test's
# file:line come from node's own JUnit reporter.
@needs_landlock
def test_a_node_test_run_reports_counts_and_the_failing_line(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    node = toolchains.node()
    if node is None:
        if os.environ.get("HASKAP_NODE_TESTS") == "required":
            pytest.fail("the pinned Node is not installed here")
        pytest.skip("the pinned Node is not installed here")
    monkeypatch.setenv("PATH", f"{node['bin']}{os.pathsep}{os.environ.get('PATH', '')}")
    spec = ("const test = require('node:test');\nconst assert = require('node:assert');\n\n"
            "test('adds', () => {\n  assert.strictEqual(1 + 1, 2);\n});\n\n"
            "test('subtracts', () => {\n  assert.strictEqual(3 - 1, 1, 'subtraction is off');\n});\n\n"
            "test('later', { skip: true }, () => {});\n")
    _, place = _project(tmp_path, {
        "package.json": json.dumps({"name": "calc", "version": "1.0.0",
                                    "scripts": {"test": "node --test"}}),
        "test/calc.test.js": spec}, command="npm test")
    assert dev_tools.runner_of("npm test", place.workspace) == "npm-node"
    res = dev_tools.run_tests(place)
    assert res["state"] == "failed" and res["from"] == "junit", res
    assert res["counts"] == {"passed": 1, "failed": 1, "errors": 0, "skipped": 1}
    [f] = res["failures"]
    assert f["id"] == "test/calc.test.js::subtracts"
    assert (f["file"], f["line"]) == ("test/calc.test.js", _line(spec, "3 - 1"))
    assert "subtraction is off" in f["message"]


SLOW = '''\
import os
import subprocess
import sys
import time


def test_slow():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                             start_new_session=True)
    with open("pids.tmp", "w") as f:
        f.write(f"{os.getpid()} {child.pid}")
    time.sleep(300)
'''


# Returns: Whether pid has ended (gone, or a zombie waiting to be reaped).
def _ended(pid: int) -> bool:
    try:
        state = next(ln for ln in Path(f"/proc/{pid}/status").read_text().splitlines()
                     if ln.startswith("State:"))
    except (OSError, StopIteration):
        return True
    return "Z" in state.split()[1]


# Returns: The pids the slow test wrote, waiting up to 60 s for them.
def _pids(proj: Path) -> list[int]:
    end = time.monotonic() + 60
    while time.monotonic() < end:
        text = (proj / "pids.tmp").read_text() if (proj / "pids.tmp").exists() else ""
        if len(text.split()) == 2:
            return [int(x) for x in text.split()]
        time.sleep(0.1)
    raise AssertionError("the slow test never started")


# An interrupt of the tool (what the SDK calls when the conversation is stopped) stops the run
# at once with its whole process tree, a grandchild in a session of its own included; the time
# limit does the same.
@needs_landlock
def test_an_interrupt_and_the_time_limit_stop_the_whole_process_tree(tmp_path):
    proj, place = _project(tmp_path, {"tests/test_slow.py": SLOW})
    executor = dev_tools.TestRunExecutor(place)
    out: list = []
    worker = threading.Thread(target=lambda: out.append(executor(
        dev_tools.HaskapTestRunAction(timeout_seconds=600))))
    worker.start()
    pids = _pids(proj)
    asked = time.monotonic()
    executor.interrupt()
    worker.join(timeout=30)
    assert not worker.is_alive() and time.monotonic() - asked < 20
    assert out[0].result["state"] == "stopped", out[0].result
    end = time.monotonic() + 10
    while not all(_ended(p) for p in pids) and time.monotonic() < end:
        time.sleep(0.1)
    assert all(_ended(p) for p in pids), pids

    (proj / "pids.tmp").unlink()
    started = time.monotonic()
    res = dev_tools.run_tests(place, timeout=3)
    assert res["state"] == "timeout" and time.monotonic() - started < 30, res
    pids = _pids(proj)
    end = time.monotonic() + 10
    while not all(_ended(p) for p in pids) and time.monotonic() < end:
        time.sleep(0.1)
    assert all(_ended(p) for p in pids), pids


# The tests run confined: they cannot write outside their copy and the scratch folder, nor read
# a place the agent's read scope hides.
@needs_landlock
def test_the_tests_cannot_write_outside_their_copy_or_read_a_hidden_place(tmp_path, monkeypatch):
    from harness.runtime import sandbox

    outside, hidden = tmp_path / "outside", tmp_path / "hidden"
    outside.mkdir()
    hidden.mkdir()
    (hidden / "secret.txt").write_text("hidden words")
    monkeypatch.setattr(sandbox, "agent_scope", lambda: ([str(hidden)], []))
    escape = (f"def test_write():\n    open({str(outside / 'x.txt')!r}, 'w').write('x')\n\n\n"
              f"def test_read():\n    assert open({str(hidden / 'secret.txt')!r}).read()\n")
    _, place = _project(tmp_path, {"tests/test_escape.py": escape})
    res = dev_tools.run_tests(place)
    assert res["counts"]["failed"] == 2 and res["counts"]["passed"] == 0, res
    said = {f["id"].split("::")[-1]: f["message"] for f in res["failures"]}
    assert said["test_write"].startswith("PermissionError") and "x.txt" in said["test_write"]
    assert said["test_read"].startswith("PermissionError") and "secret.txt" in said["test_read"]
    assert not (outside / "x.txt").exists()


# Code search: exact file:line:text with context lines, literal or regular expression; links,
# binary files, node_modules and files that may hold credentials are never read; a path outside
# the copy is refused; the match limit holds and says so.
@needs_landlock
def test_code_search_finds_exact_places_and_keeps_its_limits(tmp_path):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    app = "import os\n\n\ndef compute(a, b):\n    return a + b\n\n\nTOTAL = compute(1, 2)\n"
    (proj / "src" / "app.py").write_text(app)
    (proj / "src" / "util.py").write_text("# compute helpers\nVALUE = 3\n")
    (proj / ".env").write_text("API_KEY=compute-secret\n")
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "x.js").write_text("compute()\n")
    (proj / "blob.bin").write_bytes(b"\0compute\0")
    (tmp_path / "outside.py").write_text("compute = 1\n")
    (proj / "link.py").symlink_to(tmp_path / "outside.py")
    place = Place(proj, writable=[proj], scratch=tmp_path / "scratch")

    got = dev_tools.search_code(place, r"compute\(", context=1)
    places = [(m["file"], m["line"]) for m in got["matches"]]
    assert places == [("src/app.py", _line(app, "def compute")), ("src/app.py", _line(app, "TOTAL"))]
    first = got["matches"][0]
    assert first["text"] == "def compute(a, b):" and first["after"] == ["    return a + b"]
    assert got["skipped"]["secret"] == 1 and got["skipped"]["links"] == 1
    assert got["skipped"]["binary"] == 1
    text = dev_tools.search_text(got, r"compute\(")
    assert f"src/app.py:{_line(app, 'def compute')}:def compute(a, b):" in text
    assert "compute-secret" not in text and "outside" not in text

    lit = dev_tools.search_code(place, "compute(", literal=True, path="src", glob="*.py")
    assert len(lit["matches"]) == 2
    one = dev_tools.search_code(place, "compute", max_results=1)
    assert len(one["matches"]) == 1 and one["truncated"]
    assert "inside your working copy" in dev_tools.search_code(place, "x", path="../")["error"]
    assert "credentials" in dev_tools.search_code(place, "x", path=".env")["error"]
    assert "does not compile" in dev_tools.search_code(place, "(")["error"]


# Runs git in repo with author name, returning stdout.
def _git(repo: Path, *args: str, author: str = "Alice") -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": f"{author}@x.test",
           "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": f"{author}@x.test"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout


# Returns: A repository with three commits on main (Alice adds calc.py, Bob changes line 2 and
#   commits a .env, Carol changes line 3) and one on another branch, checked out on main.
def _history(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "calc.py").write_text("a = 1\nb = 2\nc = 3\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Add calc")
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "other.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Other candidate work", author="Mallory")
    _git(repo, "checkout", "-q", "main")
    (repo / "calc.py").write_text("a = 1\nb = 20\nc = 3\n")
    (repo / ".env").write_text("TOKEN=abc123\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "Change b", author="Bob")
    (repo / "calc.py").write_text("a = 1\nb = 20\nc = 30\n")
    _git(repo, "commit", "-q", "-am", "Change c", author="Carol")
    return repo


# Git history: log newest first (and of one path), blame per line, a past commit's message and
# diff; only commits in the copy's own history (another branch's commit is refused); a
# credentials file is never shown; and nothing the tool runs can write the repository: git runs
# with nothing writable, so even a writing git command through the same runner fails.
@needs_landlock
def test_git_history_reads_only_its_own_history_and_writes_nothing(tmp_path):
    repo = _history(tmp_path)
    place = Place(repo, writable=[repo], scratch=tmp_path / "scratch")
    text, err = dev_tools.git_history(place, "log")
    assert not err and [ln.split(": ", 1)[1] for ln in text.splitlines()] == [
        "Change c", "Change b", "Add calc"]
    assert "Other candidate work" not in text
    text, _ = dev_tools.git_history(place, "log", path="calc.py", max_count=1)
    assert text.count("\n") == 0 and text.endswith("Change c")

    text, err = dev_tools.git_history(place, "blame", path="calc.py", start_line=1, end_line=3)
    rows = text.splitlines()[1:]
    assert not err and [r.split()[1] for r in rows] == ["Alice", "Bob", "Carol"], text
    assert rows[2].endswith("3: c = 30")

    text, err = dev_tools.git_history(place, "show", commit="HEAD~1")
    assert not err and "Change b" in text and "+b = 20" in text and "Author: Bob" in text
    assert "abc123" not in text and "1 file(s) not shown" in text
    assert "credentials" in dev_tools.git_history(place, "blame", path=".env")[0]
    other = _git(repo, "rev-parse", "other").strip()
    text, err = dev_tools.git_history(place, "show", commit=other)
    assert err and "not in your copy's history" in text
    for bad in ("--output=/tmp/x", "main", "HEAD@{1}"):
        text, err = dev_tools.git_history(place, "show", commit=bad)
        assert err and "is not a commit id" in text, bad
    with pytest.raises(ValidationError):
        dev_tools.HaskapGitHistoryAction(op="commit")

    refs = _git(repo, "show-ref")
    for args in (("tag", "v1"), ("update-ref", "refs/heads/x", "HEAD"),
                 ("commit", "--allow-empty", "-q", "-m", "x")):
        code, _, _ = dev_tools._git(place, *args)
        assert code != 0, args
    assert _git(repo, "show-ref") == refs
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "no git history" in dev_tools.git_history(Place(plain), "log")[0]


# The tools come only through capabilities: a custom builder with the three gets them (the test
# runner with its run's test command), one without Run tests or Run commands gets the reading
# two only; a Researcher may not hold Run tests; and the path guard lets a read-only role search
# and read history, judging only the path, while refusing a credentials file and the test runner.
def test_the_tools_come_through_capabilities_and_the_guard(tmp_path):
    from harness.agents import roles
    from harness.catalog import protocols
    from harness.catalog.enforcement import capability_catalogue

    cat = {c["id"]: c for c in capability_catalogue()}
    assert (cat["code_search"]["group"], cat["git_history"]["group"], cat["run_tests"]["group"]) \
        == ("Read", "Read", "Run")
    assert roles.capability_mask({"read_files", "code_search", "git_history", "run_tests"}) \
        >= set(dev_tools.REGISTRY)
    assert set(dev_tools.REGISTRY) <= roles.ALLOWED_TOOLS
    assert protocols.eligible({"name": "T", "capabilities": ["read_files", "run_tests"]}, "writer") \
        == [{"field": "capabilities", "blocks": "save",
             "message": "A writer changes files to make its candidate; turn on Edit files for T."}]
    assert not protocols.eligible({"name": "T", "capabilities": ["read_files", "code_search",
                                                                  "git_history"]}, "researcher")
    assert protocols.eligible({"name": "T", "capabilities": ["read_files", "run_tests"]},
                              "researcher")

    env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1",
               HARNESS_CONFIG=str(ROOT / "config/pipeline.yaml"), HARNESS_READ_ONLY="1",
               HARNESS_PROTECTED="[]")

    def guard(tool: str, tool_input: dict) -> int:
        event = json.dumps({"event_type": "PreToolUse", "tool_name": tool,
                            "tool_input": tool_input, "working_dir": str(tmp_path)})
        return subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"], input=event,
                              capture_output=True, text=True, cwd=ROOT, env=env,
                              check=False).returncode

    assert guard("code_search", {"query": r"/etc/passwd|\.env|\.github/workflows"}) == 0
    assert guard("git_history", {"op": "log", "path": "src"}) == 0
    assert guard("code_search", {"query": "x", "path": f"{tmp_path}/src"}) == 0
    assert guard("code_search", {"query": "x", "path": ".env"}) == 2
    assert guard("run_tests", {"tests": []}) == 2


# A custom agent built in a run's call: with Search code, Read git history and Run tests in the
# Builder's slot it holds all three (the runner carries the run's test command); without Run
# tests and Run commands it holds the reading two and no terminal or runner.
def test_a_custom_agent_is_built_with_the_tools_its_capabilities_name(tmp_path, monkeypatch):
    from harness.agents import roles
    from harness.catalog import custom
    from harness.config import load_config
    from tests.security import test_custom_agent_sandbox as sandbox_test

    trial = load_config(ROOT / "config/pipeline.yaml", mode="trial")
    built = roles.build_agent
    # As run_role and plan_role build it: with the run's developer tool settings.
    monkeypatch.setattr(roles, "build_agent",
                        lambda **kw: built(**kw, dev=roles.dev_settings(trial)))
    _agent, _definition, _tools = sandbox_test._agent, sandbox_test._definition, sandbox_test._tools
    work, scratch = tmp_path / "work", tmp_path / "scratch"
    work.mkdir()
    scratch.mkdir()
    dev = custom.create({"name": "Dev", "capabilities": [
        "read_files", "edit_files", "run_commands", "code_search", "git_history", "run_tests"]})
    got = _tools(_agent(trial, _definition(trial, dev.id), dev.id, work, scratch))
    assert set(dev_tools.REGISTRY) <= set(got) and "terminal" in got
    assert got[dev_tools.TEST_TOOL]["command"] == trial.test_command
    assert got[dev_tools.TEST_TOOL]["writable"] == [str(work)]
    # Each spec makes its tool as the SDK does when the conversation starts.
    from types import SimpleNamespace

    (work / "a.py").write_text("needle = 1\n")
    conv = SimpleNamespace(workspace=SimpleNamespace(working_dir=str(work)))
    made = {n: cls.create(conv, **got[n])[0] for n, cls in (
        (dev_tools.TEST_TOOL, dev_tools.HaskapTestRunTool),
        (dev_tools.SEARCH_TOOL, dev_tools.HaskapCodeSearchTool),
        (dev_tools.GIT_TOOL, dev_tools.HaskapGitHistoryTool))}
    assert [t.name for t in made.values()] == ["run_tests", "code_search", "git_history"]
    assert made[dev_tools.TEST_TOOL].executor.place.command == trial.test_command
    if confine.abi() >= 6:
        obs = made[dev_tools.SEARCH_TOOL].executor(dev_tools.HaskapCodeSearchAction(query="needle"))
        assert "a.py:1:needle = 1" in obs.text
    reader = custom.create({"name": "Reader", "capabilities": [
        "read_files", "edit_files", "code_search", "git_history"]})
    got = _tools(_agent(trial, _definition(trial, reader.id), reader.id, work, scratch))
    assert {dev_tools.SEARCH_TOOL, dev_tools.GIT_TOOL} <= set(got)
    assert dev_tools.TEST_TOOL not in got and "terminal" not in got
