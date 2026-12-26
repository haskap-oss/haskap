# tests/entries/test_typos_adapter.py
# Purpose: Checks the typos adapter's "formats:" line and the fix entry point's --diff preview,
#   which tests/entries/test_lint_entries.py does not: a formats: line writes typos' json,
#   brief and long reports into reports/ (each its own run beside the SARIF findings), a format
#   it does not write is refused, and "typos: --diff" on the fix entry point writes a diff
#   preview (reports/typos.diff) leaving the working copy unchanged. The argv checks need no
#   installed typos; the real runs (direct, no jail) confirm the reports and the preview.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess

import pytest

from adapters._shared import outputs as collect_outputs
from adapters._shared import said, scanner
from adapters.typos_adapter import runner as mod
from harness.entries import install, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from tests.entries.test_sbom_config_doc_entries import _ctx


def _installed():
    e = registry.get("typos")
    return e if e is not None and install.installed(e) is not None else None


# A formats: line builds the each-format shim: the SARIF findings first, then each report into
# reports/, every run written to its standard output, the command carrying --format {format}.
def test_formats_builds_a_run_for_each_report(tmp_path):
    ctx = _ctx("typos", tmp_path, task="formats: json, brief, long\n")
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert a[:3] == [mod.each_format.__globals__["PYTHON"], "-I", str(mod.SHIM)]
    each = [a[i + 1] for i, x in enumerate(a) if x == "--each"]
    assert each == [f"sarif={ctx.scratch / mod.RAW}",
                    f"json={ctx.outputs_dir / 'reports' / 'typos.json'}",
                    f"brief={ctx.outputs_dir / 'reports' / 'typos.brief.txt'}",
                    f"long={ctx.outputs_dir / 'reports' / 'typos.long.txt'}"]
    command = a[a.index("--") + 1:]
    assert command[command.index("--format") + 1] == "{format}"


# A report typos does not write is refused, and formats: on the fix entry point is refused.
def test_bad_or_misplaced_formats_are_refused(tmp_path):
    with pytest.raises(ValueError, match="writes no report"):
        mod.RUNNER.prepare(_ctx("typos", tmp_path / "a", task="formats: html\n"))
    with pytest.raises(ValueError, match="its check's"):
        mod.RUNNER.prepare(_ctx("typos", tmp_path / "b", point="fix",
                                task="formats: json\n"))


# The fix entry point's --diff: a preview, so --diff and no --write-changes, the working copy
# read-only.
def test_diff_on_fix_is_a_preview(tmp_path):
    ctx = _ctx("typos", tmp_path, point="fix", task="typos: --diff\n")
    plan = mod.RUNNER.prepare(ctx)
    a = list(said.command(plan.argv))
    assert "--diff" in a and "--write-changes" not in a
    assert ctx.workspace in plan.ro  # not written
    # A plain fix still writes changes.
    plain = _ctx("typos", tmp_path / "p", point="fix")
    pplan = plain.workspace and mod.RUNNER.prepare(plain)
    assert "--write-changes" in list(said.command(pplan.argv)) and plain.workspace in pplan.rw


# With no formats: line the plain SARIF run is unchanged.
def test_without_formats_the_run_is_the_plain_sarif(tmp_path):
    ctx = _ctx("typos", tmp_path)
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert a[-2:] == ["sarif", "."] and "--each" not in a


# A real run (no jail) writes the reports beside the SARIF findings.
def test_a_real_run_writes_the_reports(tmp_path):
    entry = _installed()
    if entry is None:
        pytest.skip("typos is not installed here")
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir()
    (ws / "README.md").write_text("The colour is teh best.\n")
    (tmp_path / "task.md").write_text("formats: json, brief, long\n")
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
    assert any("teh" in json.dumps(json.loads(line)) for line in
               (rep / "typos.json").read_text().splitlines() if line.strip())
    assert "teh" in (rep / "typos.brief.txt").read_text()
    assert "teh" in (rep / "typos.long.txt").read_text()
    results = [r for run in json.loads((out / scanner.FINDINGS).read_text())["runs"]
               for r in run.get("results") or []]
    assert results


# A real fix --diff writes the preview and leaves the working copy unchanged.
def test_a_real_diff_preview(tmp_path):
    entry = _installed()
    if entry is None:
        pytest.skip("typos is not installed here")
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir()
    (ws / "a.md").write_text("The colour is teh best.\n")
    (tmp_path / "task.md").write_text("typos: --diff\n")
    ctx = RunContext(entry=entry, entry_point=next(p for p in entry.manifest.entry_points
                                                   if p.id == "fix"),
                     install_dir=install.installed(entry), workspace=ws, outputs_dir=out,
                     scratch=scratch, inputs={"task": tmp_path / "task.md"},
                     connection="api_key", model="", proxy_port=0, proxy_token="")
    plan = mod.RUNNER.prepare(ctx)
    done = subprocess.run(plan.argv, env=plan.env, cwd=plan.chdir, capture_output=True,
                          timeout=120, check=False)
    found, problems = collect_outputs.collect(ctx)
    outcome = entry_run.load_runner(entry).interpret(ctx, done.returncode, found, problems)
    assert outcome.status == "completed" and "diff preview" in outcome.detail
    diff = (out / "reports" / mod.DIFF).read_text()
    assert "-The colour is teh best." in diff and "+The colour is the best." in diff
    assert (ws / "a.md").read_text() == "The colour is teh best.\n"  # unchanged
