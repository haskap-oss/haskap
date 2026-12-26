# tests/entries/test_shellcheck_adapter.py
# Purpose: Checks the ShellCheck adapter's "formats:" line, which tests/entries/test_lint_
#   entries.py does not: a formats: line writes ShellCheck's checkstyle, gcc and tty reports
#   into reports/ (each its own run beside the SARIF findings), a format it does not write is
#   refused, and formats: is refused on the fix entry point. The argv checks need no installed
#   ShellCheck; one real run (direct, no jail) confirms the reports are produced.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess

import pytest

from adapters._shared import outputs as collect_outputs
from adapters._shared import said, scanner
from adapters.shellcheck_adapter import runner as mod
from harness.entries import install, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from tests.entries.test_sbom_config_doc_entries import _ctx


def _installed():
    e = registry.get("shellcheck")
    return e if e is not None and install.installed(e) is not None else None


# A formats: line builds the each-format shim: the json1 findings first, then each report into
# reports/, every run written to its standard output, the command carrying -f {format}.
def test_formats_builds_a_run_for_each_report(tmp_path):
    ctx = _ctx("shellcheck", tmp_path, task="formats: checkstyle, gcc, tty\n")
    (ctx.workspace / "a.sh").write_text("#!/bin/sh\necho $1\n")
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert a[:3] == [mod.each_format.__globals__["PYTHON"], "-I", str(mod.SHIM)]
    each = [a[i + 1] for i, x in enumerate(a) if x == "--each"]
    assert each == [f"json1={ctx.scratch / mod.RAW}",
                    f"checkstyle={ctx.outputs_dir / 'reports' / 'shellcheck.checkstyle.xml'}",
                    f"gcc={ctx.outputs_dir / 'reports' / 'shellcheck.gcc.txt'}",
                    f"tty={ctx.outputs_dir / 'reports' / 'shellcheck.tty.txt'}"]
    command = a[a.index("--") + 1:]
    assert command[command.index("-f") + 1] == "{format}"
    assert mod.SHIM in mod.RUNNER.prepare(ctx).ro


# A report ShellCheck does not write is refused; so is formats: on the fix entry point.
def test_bad_or_misplaced_formats_are_refused(tmp_path):
    bad = _ctx("shellcheck", tmp_path / "a", task="formats: html\n")
    bad.scratch.mkdir(parents=True, exist_ok=True)
    (bad.workspace / "a.sh").write_text("#!/bin/sh\necho hi\n")
    with pytest.raises(ValueError, match="writes no report"):
        mod.RUNNER.prepare(bad)
    misplaced = _ctx("shellcheck", tmp_path / "b", point="fix", task="formats: gcc\n")
    misplaced.scratch.mkdir(parents=True, exist_ok=True)
    (misplaced.workspace / "a.sh").write_text("#!/bin/sh\necho hi\n")
    with pytest.raises(ValueError, match="its check's"):
        mod.RUNNER.prepare(misplaced)


# With no formats: line the plain json1 run is unchanged.
def test_without_formats_the_run_is_the_plain_json1(tmp_path):
    ctx = _ctx("shellcheck", tmp_path)
    (ctx.workspace / "a.sh").write_text("#!/bin/sh\necho hi\n")
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert "--format=json1" in a and "--each" not in a


# A real run (no jail) writes the reports beside the SARIF findings.
def test_a_real_run_writes_the_reports(tmp_path):
    entry = _installed()
    if entry is None:
        pytest.skip("shellcheck is not installed here")
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir()
    (ws / "deploy.sh").write_text("#!/bin/sh\necho $1\n")
    (tmp_path / "task.md").write_text("formats: checkstyle, gcc, tty\n")
    ctx = RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                     install_dir=install.installed(entry), workspace=ws, outputs_dir=out,
                     scratch=scratch, inputs={"task": tmp_path / "task.md"},
                     connection="api_key", model="", proxy_port=0, proxy_token="")
    plan = mod.RUNNER.prepare(ctx)
    done = subprocess.run(plan.argv, env=plan.env, cwd=plan.chdir, capture_output=True,
                          timeout=120, check=False)
    found, problems = collect_outputs.collect(ctx)
    outcome = entry_run.load_runner(entry).interpret(ctx, done.returncode, found, problems)
    assert outcome.status == "completed", (outcome, done.stderr)
    rep = out / "reports"
    assert (rep / "shellcheck.checkstyle.xml").read_text().lstrip().startswith("<?xml")
    assert "SC2086" in (rep / "shellcheck.gcc.txt").read_text()
    assert "SC2086" in (rep / "shellcheck.tty.txt").read_text()
    results = [r for run in __import__("json").loads(
        (out / scanner.FINDINGS).read_text())["runs"] for r in run.get("results") or []]
    assert any(r["ruleId"] == "SC2086" for r in results)
