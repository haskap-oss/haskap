# tests/entries/test_lint_entries.py
# Purpose: Checks the ruff, ShellCheck and typos entries (each its project's own pinned release
#   build, run unmodified). Their manifests (no model, every connection, the read-only working
#   copy, no commands, four pinned release builds each, the shelf), that their upstream copies
#   are pinned, the adapters' own code (the SARIF made from ShellCheck's json1 report, paths
#   made relative, the files ShellCheck is given, the options each program is started with),
#   and real runs on small fixture repositories made here: each finds what its fixture holds,
#   cannot be talked out of it by the scanned repository (its own ruff.toml and its noqa comments,
#   .shellcheckrc, _typos.toml), writes SARIF, and leaves the working copy unchanged. A real
#   run goes two ways: the adapter's command started directly, and, where bubblewrap can start
#   a sandbox, in its own jail through Haskap's entry broker (as test_scanner_entries does).
# Used by: pytest (scripts/run_tests.py collects it). A real run is skipped where its entry is
#   not installed (`harness entries install <id>`); a jailed run too where bubblewrap cannot
#   start a sandbox.

from __future__ import annotations

import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from adapters._shared import lint, said, scanner
from adapters._shared import outputs as collect_outputs
from harness.entries import install, registry, shelves, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.platform.windows import windows_jail
from tests.entries.test_run_entry import _bwrap_works
from tests.entries.test_scanner_entries import _results, _tree, _where, scan
from tests.support.sources import assert_source

ROOT = Path(__file__).resolve().parents[2]
LINTERS = ("ruff", "shellcheck", "typos")
PINS = {
    "ruff": ("https://github.com/astral-sh/ruff", "0.17.6",
             "a7ba68b4919e56b6af949a42b2da38fe4eec67a9", "MIT"),
    "shellcheck": ("https://github.com/koalaman/shellcheck", "v0.11.0",
                   "aac0823e6b58f8a499e856e93738082691cbf212", "GPL-3.0-or-later"),
    "typos": ("https://github.com/crate-ci/typos", "v1.52.2",
              "276087d9a4f06398b3e04825487805e2d7375888", "MIT OR Apache-2.0"),
}
PLATFORMS = {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64"}


def _entry(entry_id: str):
    try:
        return registry.entries().get(entry_id)
    except ValueError:
        return None


def _listed(entry_id: str):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    return e


def _installed(entry_id: str) -> bool:
    e = _entry(entry_id)
    return e is not None and install.installed(e) is not None


# ------------------------------------------------------------------ manifests

@pytest.mark.parametrize("entry_id", LINTERS)
def test_its_manifest_calls_no_model_and_runs_no_commands(entry_id):
    e = _listed(entry_id)
    m = e.manifest
    assert m.models.protocol == "none"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro"
    assert m.network.web == "none" and not m.network.hosts
    assert m.risk.tier == "R0"
    # Its fix (and ruff's format) entry points change a copy of the working copy; ruff's
    # graph maps its imports, read-only.
    assert [p.id for p in m.entry_points] == {"ruff": ["check", "fix", "format", "graph"]}.get(
        entry_id, ["check", "fix"])
    assert [p.id for p in m.entry_points if p.workspace == "rw"] == {
        "ruff": ["fix", "format"]}.get(entry_id, ["fix"])
    point = m.entry_points[0]
    # (Each one's other reports, as a formats: line asks.)
    assert [o.glob for o in point.outputs] == [scanner.FINDINGS, "reports/*"]
    assert point.check is not None
    assert_source(e)


@pytest.mark.parametrize("entry_id", LINTERS)
def test_an_entry_that_calls_no_model_works_on_every_connection(entry_id):
    m = _listed(entry_id).manifest
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS, "")


@pytest.mark.parametrize("entry_id", LINTERS)
def test_it_is_on_the_quality_shelf_and_listed(entry_id):
    e = _listed(entry_id)
    assert e.manifest.shelf == "quality" and e.manifest.group == "lint"
    assert shelves.problem(e.manifest.shelf, e.manifest.group) == ""
    listed = (ROOT / "adapters" / "index.yaml").read_text(encoding="utf-8").split("# quality")[1]
    assert re.search(rf"^  - {entry_id}$", listed, re.MULTILINE)

# The Windows builds each project publishes.
WINDOWS = {"ruff": {"windows-x64", "windows-arm64"}, "shellcheck": {"windows-x64"},
           "typos": {"windows-x64"}}


@pytest.mark.parametrize("entry_id", LINTERS)
def test_it_is_installed_from_the_projects_own_four_pinned_release_builds(entry_id):
    # Linux and macOS, plus the Windows builds each project publishes (its .exe named).
    m = _listed(entry_id).manifest
    assert m.install.method == "release"
    windows = WINDOWS[entry_id]
    assert set(m.install.release) == PLATFORMS | windows
    assert set(m.install.programs) == windows
    assert all(v.endswith(".exe") for v in m.install.programs.values())
    repo, tag, _commit, _licence = PINS[entry_id]
    for d in m.install.release.values():
        assert re.fullmatch(r"[0-9a-f]{64}", d.sha256)
        assert d.url.startswith(f"{repo}/releases/download/{tag}/")
    assert len({d.sha256 for d in m.install.release.values()}) == 4 + len(windows)
    assert not m.install.data and not m.install.extra


@pytest.mark.parametrize("entry_id", LINTERS)
def test_its_upstream_record_is_pinned_to_the_manifests_commit(entry_id):
    m = _listed(entry_id).manifest
    repo, tag, commit, licence = PINS[entry_id]
    assert (m.upstream.repo, m.upstream.tag, m.upstream.commit, m.upstream.licence) == (
        repo, tag, commit, licence)
    record = json.loads((ROOT / "catalog_upstream" / entry_id
                         / ".haskap-upstream.json").read_text(encoding="utf-8"))
    assert (record["repo"], record["tag"], record["commit"], record["licence"]) == (
        repo, tag, commit, licence)
    assert re.fullmatch(r"[0-9a-f]{64}", record["tree_sha256"])


# ------------------------------------------------------------------ the adapters' own code

# What ShellCheck's --format=json1 writes (trimmed to two comments).
SHELLCHECK_JSON1 = {"comments": [
    {"file": "run", "line": 2, "endLine": 2, "column": 6, "endColumn": 8, "level": "info",
     "code": 2086, "message": "Double quote to prevent globbing and word splitting.",
     "fix": {"replacements": []}},
    {"file": "lib/t.sh", "line": 3, "endLine": 3, "column": 1, "endColumn": 8,
     "level": "warning", "code": 2164, "message": "Use 'cd ... || exit'.", "fix": None},
    {"file": "t.sh", "line": 1, "endLine": 1, "column": 1, "endColumn": 1, "level": "error",
     "code": 2148, "message": "Add a shebang.", "fix": None},
    {"file": "t.sh", "line": 4, "endLine": 4, "column": 1, "endColumn": 2, "level": "style",
     "code": 2250, "message": "Prefer putting braces around variable references.",
     "fix": None}]}


def test_shellchecks_report_becomes_sarif_by_rule_level_and_place():
    from adapters.shellcheck_adapter.runner import sarif

    log = sarif(SHELLCHECK_JSON1)
    assert log["version"] == "2.1.0" and len(log["runs"]) == 1
    results = log["runs"][0]["results"]
    assert [(r["ruleId"], r["level"]) for r in results] == [
        ("SC2086", "note"), ("SC2164", "warning"), ("SC2148", "error"), ("SC2250", "note")]
    first = results[0]["locations"][0]["physicalLocation"]
    assert first["artifactLocation"]["uri"] == "run"
    assert first["region"] == {"startLine": 2, "startColumn": 6, "endLine": 2, "endColumn": 8}
    assert results[0]["message"]["text"].startswith("Double quote")
    rules = log["runs"][0]["tool"]["driver"]["rules"]
    assert [r["id"] for r in rules] == ["SC2086", "SC2164", "SC2148", "SC2250"]
    assert sarif({"comments": []})["runs"][0]["results"] == []


@pytest.mark.parametrize("bad", [[], {"comments": {}}, {"comments": [{"level": "error"}]}, "x"])
def test_a_report_that_is_not_shellchecks_json1_is_refused(bad):
    from adapters.shellcheck_adapter.runner import sarif

    with pytest.raises(ValueError):
        sarif(bad)


def test_paths_in_a_sarif_log_are_made_relative_to_the_working_copy(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    root = str(ws.resolve())
    log = {"version": "2.1.0", "runs": [{"results": [
        {"locations": [{"physicalLocation": {"artifactLocation": {"uri": f"file://{root}/a/b.py"}}}],
         "fixes": [{"artifactChanges": [{"artifactLocation": {"uri": f"file://{root}/a/b.py"}}]}]},
        {"locations": [{"physicalLocation": {"artifactLocation": {"uri": "./README.md"}}}]},
        {"locations": [{"physicalLocation": {"artifactLocation": {"uri": "src/c.sh"}}}]}]}]}
    path = tmp_path / "f.sarif.json"
    path.write_text(json.dumps(log), encoding="utf-8")
    lint.make_relative(path, ws)
    text = json.loads(path.read_text(encoding="utf-8"))
    uris = [loc["artifactLocation"]["uri"] for r in text["runs"][0]["results"]
            for loc in (x["physicalLocation"] for x in r["locations"])]
    assert uris == ["a/b.py", "README.md", "src/c.sh"]
    assert text["runs"][0]["results"][0]["fixes"][0]["artifactChanges"][0][
        "artifactLocation"]["uri"] == "a/b.py"
    assert scanner.count_sarif(path) == (3, "")
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError):
        lint.make_relative(path, ws)


def test_standard_output_is_sent_to_a_file_through_exec_so_the_exit_status_is_the_programs(
        tmp_path):
    out = tmp_path / "o.txt"
    prog = (["/bin/sh", "-c", "echo hello; exit 3"] if sys.platform != "win32"
            else [sys.executable, "-c", "print('hello'); raise SystemExit(3)"])
    argv = lint.to_file(out, prog)
    if sys.platform == "win32":
        # The system Python it names is the jail's trusted interpreter: this one, run directly.
        assert argv[0] == windows_jail.SYSTEM_PYTHON
        argv[0] = sys.executable
    assert subprocess.run(argv, check=False).returncode == 3
    assert out.read_text(encoding="utf-8") == "hello\n"


def test_shellcheck_is_given_the_shell_scripts_by_name_and_shebang_only(tmp_path):
    from adapters.shellcheck_adapter.runner import find_scripts

    ws = tmp_path
    (ws / "bin").mkdir()
    (ws / "a.sh").write_text("echo a\n", encoding="utf-8")
    (ws / "b.BASH").write_text("echo b\n", encoding="utf-8")
    (ws / "bin" / "tool").write_text("#!/usr/bin/env bash\necho c\n", encoding="utf-8")
    (ws / "bin" / "tool2").write_text("#! /bin/sh -e\necho d\n", encoding="utf-8")
    (ws / "bin" / "py").write_text("#!/usr/bin/env python3\nprint(1)\n", encoding="utf-8")
    (ws / "bin" / "zsh-tool").write_text("#!/bin/zsh\necho z\n", encoding="utf-8")
    (ws / "bin" / "shy").write_text("#!/usr/bin/shyness\n", encoding="utf-8")
    (ws / "notes.txt").write_text("#!/bin/sh\n", encoding="utf-8")
    (ws / "README.md").write_text("# no\n", encoding="utf-8")
    (ws / "node_modules" / "x").mkdir(parents=True)
    (ws / "node_modules" / "x" / "i.sh").write_text("echo\n", encoding="utf-8")
    (ws / ".venv").mkdir()
    (ws / ".venv" / "v.sh").write_text("echo\n", encoding="utf-8")
    (ws / "link.sh").symlink_to(ws / "a.sh")
    # Bats test files, by extension and shebang, and the other shells ShellCheck reads.
    (ws / "test").mkdir()
    (ws / "test" / "app.bats").write_text('@test "x" {\n  true\n}\n', encoding="utf-8")
    (ws / "test" / "run-tests").write_text("#!/usr/bin/env bats\n", encoding="utf-8")
    (ws / "bin" / "k93").write_text("#!/bin/ksh93\n", encoding="utf-8")
    (ws / "bin" / "bb").write_text("#!/bin/busybox sh\n", encoding="utf-8")
    (ws / "c.dash").write_text("echo\n", encoding="utf-8")
    assert find_scripts(ws) == ["a.sh", "b.BASH", "bin/bb", "bin/k93", "bin/tool", "bin/tool2",
                                "c.dash", "test/app.bats", "test/run-tests"]


# The program _fake_ctx gives every linter, as its argv names it (on Windows \x\prog).
PROG = str(Path("/x/prog"))
# What lint.to_file puts before the report's path: /bin/sh's exec, on Windows the system Python
# (the jail's trusted interpreter there).
TO_FILE = (["/bin/sh", "-c", 'out=$1; shift; exec "$@" > "$out"', "sh"] if sys.platform != "win32"
           else [lint.SYSTEM_PYTHON, "-I", "-c", lint.TO_FILE_PY])


def _fake_ctx(tmp_path: Path, monkeypatch) -> types.SimpleNamespace:
    monkeypatch.setattr(scanner, "program", lambda _c: Path("/x/prog"))
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir()
    # (As a check: none of the project's own settings are read.)
    return types.SimpleNamespace(workspace=ws, outputs_dir=out, scratch=scratch,
                                 install_dir=tmp_path / "inst", inputs={}, as_check=True,
                                 entry_point=types.SimpleNamespace(id="check"))


def test_ruff_is_started_isolated_with_haskaps_own_rules_and_noqa_ignored(tmp_path, monkeypatch):
    from adapters.ruff_adapter.runner import RUNNER

    ctx = _fake_ctx(tmp_path, monkeypatch)
    plan = RUNNER.prepare(ctx)
    a = list(said.command(plan.argv))
    assert a[:2] == [PROG, "check"] and a[-1] == "."
    for flag in ("--isolated", "--ignore-noqa", "--no-cache", "--no-fix"):
        assert flag in a
    assert a[a.index("--select") + 1] == "E4,E7,E9,F,B,PLE"
    assert a[a.index("--output-format") + 1] == "sarif"
    assert a[a.index("--output-file") + 1] == str(ctx.outputs_dir / scanner.FINDINGS)
    assert "--fix" not in a and "--config" not in a
    assert plan.chdir == ctx.workspace and ctx.workspace in plan.ro
    assert plan.env["HOME"].startswith(str(ctx.scratch))


def test_typos_is_started_isolated_and_shellcheck_without_its_rc_file(tmp_path, monkeypatch):
    from adapters.shellcheck_adapter.runner import RUNNER as SHELLCHECK
    from adapters.typos_adapter.runner import RUNNER as TYPOS

    ctx = _fake_ctx(tmp_path, monkeypatch)
    (ctx.workspace / "x.sh").write_text("echo x\n", encoding="utf-8")
    t = list(said.command(TYPOS.prepare(ctx).argv))
    assert t[:4] == TO_FILE
    assert t[5:] == [PROG, "--isolated", "--format", "sarif", "."]
    s = list(said.command(SHELLCHECK.prepare(ctx).argv))
    assert s[5:] == [PROG, "--norc", "--format=json1", "--", "x.sh"]
    # With no script at all it still runs, on a script with nothing to report.
    (ctx.workspace / "x.sh").unlink()
    s = list(said.command(SHELLCHECK.prepare(ctx).argv))
    assert s[-1] == str(ctx.scratch / "empty.sh")
    assert (ctx.scratch / "empty.sh").read_text(encoding="utf-8").startswith("#!/bin/sh")


@pytest.mark.parametrize("entry_id,code", [("ruff", 2), ("shellcheck", 2), ("shellcheck", 4),
                                           ("typos", 1)])
def test_a_crash_is_a_failed_run_not_a_finding(entry_id, code, tmp_path):
    runner = entry_run.load_runner(_listed(entry_id))
    ctx = types.SimpleNamespace(workspace=tmp_path, outputs_dir=tmp_path, scratch=tmp_path)
    outcome = runner.interpret(ctx, code, (), ())
    assert outcome.status == "failed" and f"status {code}" in outcome.detail


def test_a_report_the_linter_did_not_write_is_a_failed_run(tmp_path):
    for entry_id, code in (("shellcheck", 1), ("typos", 2)):
        runner = entry_run.load_runner(_listed(entry_id))
        ctx = types.SimpleNamespace(workspace=tmp_path, outputs_dir=tmp_path, scratch=tmp_path)
        outcome = runner.interpret(ctx, code, (), ())
        assert outcome.status == "failed" and "not usable" in outcome.detail


# ------------------------------------------------------------------ real runs

# Runs ``entry_id``'s check of ``workspace`` the way ``mode`` says: "direct" starts the
# adapter's command itself (no jail), "jail" through the broker in its jail (bubblewrap, or
# Windows' own sandbox).
# Returns: (the Outcome, the outputs folder).
def _check(mode: str, entry_id: str, workspace: Path, run_dir: Path, as_check: bool = True,
           point: str | None = None, task: str | None = None):
    inputs = {}
    if task is not None:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "task.md").write_text(task, encoding="utf-8")
        inputs["task"] = run_dir / "task.md"
    if mode == "jail":
        outcome, out, _gate = scan(entry_id, workspace, run_dir, as_check=as_check,
                                   point_id=point, inputs=inputs)
        return outcome, out
    entry = registry.entries()[entry_id]
    out, scratch = run_dir / "out", run_dir / "scratch"
    for d in (out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(entry=entry, entry_point=next(p for p in entry.manifest.entry_points
                                                    if point in (None, p.id)),
                     install_dir=install.installed(entry), workspace=workspace,
                     outputs_dir=out, scratch=scratch, inputs=inputs, connection="api_key",
                     model="", proxy_port=0, proxy_token="", as_check=as_check)
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    argv = list(said.command(plan.argv))
    if sys.platform == "win32" and argv and argv[0] == windows_jail.SYSTEM_PYTHON:
        # The system Python a jail's helper names is the jail's trusted interpreter on Windows
        # (windows_jail.SYSTEM_PYTHON), which runs it there: this one, run directly.
        argv[0] = sys.executable
    done = subprocess.run(argv, env=plan.env, cwd=plan.chdir, capture_output=True,
                          timeout=120, check=False)
    found, problems = collect_outputs.collect(ctx)
    return runner.interpret(ctx, done.returncode, found, problems), out


def _modes(entry_id: str):
    return pytest.mark.parametrize("mode", [
        pytest.param("direct", marks=pytest.mark.skipif(
            not _installed(entry_id), reason=f"{entry_id} is not installed here")),
        pytest.param("jail", marks=pytest.mark.skipif(
            not (_installed(entry_id) and _sandbox_works()),
            reason=f"{entry_id} is not installed here, or no sandbox"))])


# Returns: Whether an entry's jail can be made here: bubblewrap, or on Windows its own sandbox.
def _sandbox_works() -> bool:
    if sys.platform == "win32":
        return not windows_jail.problem()
    return _bwrap_works()


def _tags(out: Path) -> dict[tuple[str, int], set[str]]:
    got: dict[tuple[str, int], set[str]] = {}
    for r in _results(out):
        got.setdefault(_where(r), set()).add(r.get("ruleId") or "")
    return got


PY = '''import os  # noqa: F401
import sys


def run(items=[], total=0):
    print(undefined_name)
    for i in range(3):
        total += i
    return total


try:
    pass
except:
    pass
'''


@_modes("ruff")
def test_ruff_finds_each_mistake_whatever_the_repository_says(mode, tmp_path):
    ws = tmp_path / "ws"
    (ws / ".venv" / "lib").mkdir(parents=True)
    (ws / "pkg").mkdir()
    (ws / "pkg" / "app.py").write_text(PY, encoding="utf-8")
    (ws / ".venv" / "lib" / "dep.py").write_text("import json\n", encoding="utf-8")
    # The repository's own configuration tries to switch every rule off and hide the files.
    (ws / "pyproject.toml").write_text('[tool.ruff]\nexclude = ["pkg"]\n'
                                       '[tool.ruff.lint]\nselect = []\nignore = ["ALL"]\n', encoding="utf-8")
    (ws / "ruff.toml").write_text('exclude = ["*"]\n', encoding="utf-8")
    (ws / ".ruff.toml").write_text('[lint]\nignore = ["F", "E", "B"]\n', encoding="utf-8")
    before = _tree(ws)
    outcome, out = _check(mode, "ruff", ws, tmp_path)
    assert outcome.status == "completed", outcome
    got = _tags(out)
    assert "F401" in got[("app.py", 1)]            # os unused: its noqa comment is not honoured
    assert "F401" in got[("app.py", 2)]            # sys imported but unused
    assert "B006" in got[("app.py", 5)]            # mutable default argument
    assert "F821" in got[("app.py", 6)]            # undefined name
    assert "E722" in got[("app.py", 14)]           # bare except
    assert all(name == "app.py" for name, _line in got), got
    assert f"found {sum(map(len, got.values()))} Python findings" in outcome.detail
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in _results(out)}
    assert uris == {"pkg/app.py"}
    assert _tree(ws) == before


@_modes("ruff")
def test_ruff_on_a_clean_repository_completes_with_no_findings(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello')\n", encoding="utf-8")
    outcome, out = _check(mode, "ruff", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == [] and "(none)" in outcome.detail


@_modes("ruff")
def test_ruff_on_a_repository_with_no_python_completes_with_no_findings(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# Nothing\n", encoding="utf-8")
    outcome, out = _check(mode, "ruff", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == []


SH = '''#!/bin/bash
# shellcheck disable=SC2164
name=$1
echo $name
cd $name
'''


@_modes("shellcheck")
def test_shellcheck_finds_each_mistake_in_each_script_whatever_the_repository_says(
        mode, tmp_path):
    ws = tmp_path / "ws"
    (ws / "bin").mkdir(parents=True)
    (ws / "deploy.sh").write_text("#!/bin/sh\necho $1\nrm $2\n", encoding="utf-8")
    (ws / "bin" / "tool").write_text(SH, encoding="utf-8")
    (ws / "bin" / "helper.py").write_text("#!/usr/bin/env python3\nprint('$x $y')\n", encoding="utf-8")
    (ws / "README.md").write_text("Run `echo $1`.\n", encoding="utf-8")
    # The repository's own configuration tries to switch the checks off.
    (ws / ".shellcheckrc").write_text("disable=SC2086,SC2164\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out = _check(mode, "shellcheck", ws, tmp_path)
    assert outcome.status == "completed", outcome
    got = _tags(out)
    assert "SC2086" in got[("deploy.sh", 2)] and "SC2086" in got[("deploy.sh", 3)]
    assert "SC2086" in got[("tool", 4)] and "SC2086" in got[("tool", 5)]
    assert {name for name, _line in got} == {"deploy.sh", "tool"}, got
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in _results(out)}
    assert uris == {"deploy.sh", "bin/tool"}
    assert "shell findings" in outcome.detail
    assert _tree(ws) == before


@_modes("shellcheck")
def test_shellcheck_on_a_repository_with_no_scripts_completes_with_no_findings(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello')\n", encoding="utf-8")
    outcome, out = _check(mode, "shellcheck", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == [] and "(none)" in outcome.detail


@_modes("typos")
def test_typos_finds_each_misspelling_whatever_the_repository_says(mode, tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "README.md").write_text("This is teh best project.\nA fine line.\n", encoding="utf-8")
    (ws / "docs" / "guide.md").write_text("Fine.\nPlease recieve the file.\n", encoding="utf-8")
    (ws / "app.py").write_text("def calculate_totla(x):\n    return x\n", encoding="utf-8")
    # The repository's own configuration tries to accept the words and hide the files.
    (ws / "_typos.toml").write_text('[default.extend-words]\nteh = "teh"\nrecieve = "recieve"\n'
                                    'totla = "totla"\n[files]\nextend-exclude = ["docs/*"]\n', encoding="utf-8")
    (ws / ".typos.toml").write_text('[files]\nextend-exclude = ["*"]\n', encoding="utf-8")
    before = _tree(ws)
    outcome, out = _check(mode, "typos", ws, tmp_path)
    assert outcome.status == "completed", outcome
    got = {_where(r) for r in _results(out)}
    assert got == {("README.md", 1), ("guide.md", 2), ("app.py", 1)}, got
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
            for r in _results(out)}
    assert uris == {"README.md", "docs/guide.md", "app.py"}
    assert "possible typos" in outcome.detail
    assert _tree(ws) == before


@_modes("typos")
def test_typos_on_a_clean_repository_completes_with_no_findings(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("Everything is spelled correctly here.\n", encoding="utf-8")
    outcome, out = _check(mode, "typos", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == [] and "(none)" in outcome.detail


def test_a_file_uri_with_a_space_is_made_relative_and_decoded(tmp_path):
    from adapters._shared import lint

    ws = tmp_path / "my repo"
    ws.mkdir()
    root = str(ws.resolve()).replace(" ", "%20")
    assert lint.relative(f"file://{root}/a%20b.sh", ws) == "a b.sh"
    assert lint.relative(f"{ws.resolve()}/c.sh", ws) == "c.sh"


# ------------------------------------------------------------------ a person's own runs, fixes

# In a person's own run ruff reads the project's own settings (here: only F401) and noqa comments.
@_modes("ruff")
def test_ruff_in_a_persons_run_honours_the_projects_settings(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(PY, encoding="utf-8")
    (ws / "pyproject.toml").write_text('[tool.ruff.lint]\nselect = ["F401"]\n', encoding="utf-8")
    outcome, out = _check(mode, "ruff", ws, tmp_path, as_check=False,
                          task="ruff: --line-length 100\n")
    assert outcome.status == "completed", outcome
    got = _tags(out)
    # Only sys's unused import: os's is marked noqa, and no other rule is selected.
    assert got == {("app.py", 2): {"F401"}}, got


# In a person's own run typos reads the project's own _typos.toml: its accepted words and the
# files it leaves out.
@_modes("typos")
def test_typos_in_a_persons_run_honours_the_projects_typos_toml(mode, tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "README.md").write_text("This is teh best project.\nPlease recieve the file.\n", encoding="utf-8")
    (ws / "docs" / "guide.md").write_text("Another totla mistake.\n", encoding="utf-8")
    (ws / "_typos.toml").write_text('[default.extend-words]\nteh = "teh"\n'
                                    '[files]\nextend-exclude = ["docs/*"]\n', encoding="utf-8")
    outcome, out = _check(mode, "typos", ws, tmp_path, as_check=False)
    assert outcome.status == "completed", outcome
    got = {_where(r) for r in _results(out)}
    # Only "recieve": "teh" is accepted by the project, and docs/ is left out.
    assert got == {("README.md", 2)}, got


# Its formatter and its fixes change the working copy (a copy of it: their entry points' own
# workspace).
@_modes("ruff")
def test_ruff_formats_and_fixes_the_working_copy(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("x = {  'a':1 }\n", encoding="utf-8")
    outcome, _out = _check(mode, "ruff", ws, tmp_path, as_check=False, point="format")
    assert outcome.status == "completed", outcome
    assert (ws / "a.py").read_text(encoding="utf-8") == 'x = {"a": 1}\n'
    (ws / "b.py").write_text("import os\nimport sys\nprint(sys.argv)\n", encoding="utf-8")
    outcome, _out = _check(mode, "ruff", ws, tmp_path, as_check=False, point="fix")
    assert outcome.status == "completed", outcome
    assert (ws / "b.py").read_text(encoding="utf-8") == "import sys\nprint(sys.argv)\n"


@_modes("typos")
def test_typos_fixes_the_working_copy(mode, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.md").write_text("The berries are recieved in summer.\n", encoding="utf-8")
    outcome, _out = _check(mode, "typos", ws, tmp_path, as_check=False, point="fix")
    assert outcome.status == "completed", outcome
    assert (ws / "notes.md").read_text(encoding="utf-8") == "The berries are received in summer.\n"


@_modes("shellcheck")
def test_shellcheck_applies_its_own_fixes(mode, tmp_path):
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git is not installed here")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "run.sh").write_text('#!/bin/sh\nname=$1\necho $name\n', encoding="utf-8")
    outcome, _out = _check(mode, "shellcheck", ws, tmp_path, as_check=False, point="fix")
    assert outcome.status == "completed", outcome
    assert (ws / "run.sh").read_text(encoding="utf-8") == '#!/bin/sh\nname=$1\necho "$name"\n'


# Bats test files are checked as ShellCheck reads them (Bash, with their @test blocks): its
# Bats-only check (SC2314: ! in a test does not fail it) among the findings.
@_modes("shellcheck")
def test_shellcheck_checks_bats_test_files(mode, tmp_path):
    ws = tmp_path / "ws"
    (ws / "test").mkdir(parents=True)
    (ws / "test" / "app.bats").write_text('#!/usr/bin/env bats\n\n@test "it runs" {\n'
                                          '  ! true\n  echo $1\n}\n', encoding="utf-8")
    (ws / "test" / "smoke").write_text('#!/usr/bin/env bats\n@test "smoke" {\n  ! false\n}\n', encoding="utf-8")
    outcome, out = _check(mode, "shellcheck", ws, tmp_path)
    assert outcome.status == "completed", outcome
    got = _tags(out)
    assert "SC2314" in got[("app.bats", 4)] and "SC2086" in got[("app.bats", 5)], got
    assert "SC2314" in got[("smoke", 3)], got


# Its other reports, as the task's formats: line asks, in reports/ (each its own run); the
# findings stay its SARIF.
@_modes("ruff")
def test_ruff_writes_the_reports_the_task_asks_for_beside_its_findings(mode, tmp_path):
    import xml.etree.ElementTree as ET

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(PY, encoding="utf-8")
    formats = ("json, json-lines, junit, gitlab, github, pylint, rdjson, azure, grouped, "
               "concise, full, sarif")
    outcome, out = _check(mode, "ruff", ws, tmp_path, task=f"formats: {formats}\n")
    assert outcome.status == "completed", outcome
    assert "F821" in _tags(out)[("app.py", 6)]
    rep = out / "reports"
    assert sorted(p.name for p in rep.iterdir()) == sorted(
        f"ruff.{ext}" for ext in ("json", "jsonl", "junit.xml", "gitlab.json", "github.txt",
                                  "pylint.txt", "rdjson.json", "azure.txt", "grouped.txt",
                                  "concise.txt", "full.txt"))
    assert any(d["code"] == "F821" for d in json.loads((rep / "ruff.json").read_text(encoding="utf-8")))
    lines = (rep / "ruff.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines and all(json.loads(x)["filename"].endswith("app.py") for x in lines)
    assert ET.parse(rep / "ruff.junit.xml").getroot().tag == "testsuites"
    gitlab = json.loads((rep / "ruff.gitlab.json").read_text(encoding="utf-8"))
    assert any(d["check_name"] == "F821" for d in gitlab)
    assert "::error title=ruff (F821)" in (rep / "ruff.github.txt").read_text(encoding="utf-8")
    assert "[F821]" in (rep / "ruff.pylint.txt").read_text(encoding="utf-8")
    assert json.loads((rep / "ruff.rdjson.json").read_text(encoding="utf-8"))["source"]["name"] == "ruff"
    assert "code=F821" in (rep / "ruff.azure.txt").read_text(encoding="utf-8")
    for name in ("grouped", "concise", "full"):
        assert "F821" in (rep / f"ruff.{name}.txt").read_text(encoding="utf-8"), name
    assert "undefined_name" in (rep / "ruff.full.txt").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="writes no report"):
        _check(mode, "ruff", ws, tmp_path / "bad", task="formats: html\n")


# Its import map (ruff analyze graph): each file and the files it imports, or with --direction
# dependents the files that import it, as JSON.
@_modes("ruff")
def test_ruff_maps_the_working_copys_imports(mode, tmp_path):
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "pkg" / "a.py").write_text("from pkg import b\n", encoding="utf-8")
    (ws / "pkg" / "b.py").write_text("import os\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out = _check(mode, "ruff", ws, tmp_path, as_check=False, point="graph")
    assert outcome.status == "completed", outcome
    graph = json.loads((out / "graph.json").read_text(encoding="utf-8"))
    assert graph == {"pkg/__init__.py": [], "pkg/a.py": ["pkg/b.py"], "pkg/b.py": []}, graph
    assert "3 Python files and 1 imports" in outcome.detail
    import shutil

    shutil.rmtree(out)
    outcome, out = _check(mode, "ruff", ws, tmp_path, as_check=False, point="graph",
                          task="ruff: --direction dependents\n")
    assert outcome.status == "completed", outcome
    assert json.loads((out / "graph.json").read_text(encoding="utf-8"))["pkg/b.py"] == ["pkg/a.py"]
    assert _tree(ws) == before
