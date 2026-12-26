# tests/entries/test_lychee_adapter.py
# Purpose: Checks the lychee adapter's "formats:" line and its "target" input (network.target:
#   app), which tests/entries/test_scanner_entries.py does not: a formats: line writes lychee's
#   markdown, junit and detailed reports into reports/ (each its own run beside the JSON
#   summary and SARIF findings), a format it does not write is refused, and the check-web
#   target input is passed to lychee as its first target (the person's confirmed app/intranet
#   origin, which the harness admits through network.target: app). The argv checks need no
#   installed lychee; one real run (direct, no jail) confirms the reports.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from adapters._shared import outputs as collect_outputs
from adapters._shared import said, scanner
from adapters.lychee_adapter import runner as mod
from harness.entries import install, registry
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.platform.windows import windows_jail
from tests.entries.test_sbom_config_doc_entries import _ctx


def _installed():
    e = registry.get("lychee")
    return e if e is not None and install.installed(e) is not None else None


# A formats: line builds the each-format shim: the JSON summary first, then each report into
# reports/, the command carrying --format {format} --output {report}.
def test_formats_builds_a_run_for_each_report(tmp_path):
    ctx = _ctx("lychee", tmp_path, task="formats: markdown, junit, detailed\n")
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert a[:3] == [mod.each_format.__globals__["PYTHON"], "-I", str(mod.SHIM)]
    each = [a[i + 1] for i, x in enumerate(a) if x == "--each"]
    assert each == [f"json={ctx.outputs_dir / 'links.json'}",
                    f"markdown={ctx.outputs_dir / 'reports' / 'lychee.md'}",
                    f"junit={ctx.outputs_dir / 'reports' / 'lychee.junit.xml'}",
                    f"detailed={ctx.outputs_dir / 'reports' / 'lychee.detailed.txt'}"]
    command = a[a.index("--") + 1:]
    assert command[command.index("--format") + 1] == "{format}"
    assert command[command.index("--output") + 1] == "{report}"


# A report lychee does not write is refused.
def test_a_report_lychee_does_not_write_is_refused(tmp_path):
    with pytest.raises(ValueError, match="writes no report"):
        mod.RUNNER.prepare(_ctx("lychee", tmp_path, task="formats: html\n"))


# With no formats: line the plain JSON run is unchanged.
def test_without_formats_the_run_is_the_plain_json(tmp_path):
    ctx = _ctx("lychee", tmp_path)
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert a[a.index("--format") + 1] == "json" and "--each" not in a
    assert a[a.index("--output") + 1] == str(ctx.outputs_dir / "links.json")


# The check-web target input is checked first (the person's confirmed app/intranet origin).
def test_the_target_app_is_checked_first(tmp_path):
    ctx = _ctx("lychee", tmp_path, point="check-web")
    (tmp_path / "target.txt").write_text("http://127.0.0.1:3000/\n", encoding="utf-8")
    ctx.inputs["target"] = tmp_path / "target.txt"
    a = list(said.command(mod.RUNNER.prepare(ctx).argv))
    assert "http://127.0.0.1:3000/" in a
    # It is the first target (before the working copy).
    assert a.index("http://127.0.0.1:3000/") < a.index(str(ctx.workspace))


# A target that is not a web address is refused; the offline check takes no target.
def test_a_bad_target_is_refused(tmp_path):
    ctx = _ctx("lychee", tmp_path, point="check-web")
    (tmp_path / "t.txt").write_text("not a url\n", encoding="utf-8")
    ctx.inputs["target"] = tmp_path / "t.txt"
    with pytest.raises(ValueError, match="your app's address"):
        mod.RUNNER.prepare(ctx)
    assert mod.target_app(_ctx("lychee", tmp_path / "o")) is None


# A real offline run (no jail) writes the reports beside the JSON summary and SARIF findings.
def test_a_real_run_writes_the_reports(tmp_path):
    entry = _installed()
    if entry is None:
        pytest.skip("lychee is not installed here")
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir()
    (ws / "README.md").write_text("[gone](docs/missing.md)\n", encoding="utf-8")
    (tmp_path / "task.md").write_text("formats: markdown, junit, detailed\n", encoding="utf-8")
    ctx = RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                     install_dir=install.installed(entry), workspace=ws, outputs_dir=out,
                     scratch=scratch, inputs={"task": tmp_path / "task.md"},
                     connection="api_key", model="", proxy_port=0, proxy_token="")
    plan = mod.RUNNER.prepare(ctx)
    argv = list(said.command(plan.argv))
    if sys.platform == "win32" and argv[0] == windows_jail.SYSTEM_PYTHON:
        # (Outside a jail: the system python3 is Haskap's own interpreter on Windows, as the
        # jail gives it there.)
        argv[0] = sys.executable
    done = subprocess.run(argv, env=plan.env, cwd=plan.chdir, capture_output=True,
                          timeout=120, check=False)
    found, problems = collect_outputs.collect(ctx)
    outcome = entry_run.load_runner(entry).interpret(ctx, done.returncode, found, problems)
    assert outcome.status == "completed", (outcome, done.stderr)
    rep = out / "reports"
    assert "missing.md" in (rep / "lychee.md").read_text(encoding="utf-8")
    assert (rep / "lychee.junit.xml").read_text(encoding="utf-8").lstrip().startswith("<")
    assert "missing.md" in (rep / "lychee.detailed.txt").read_text(encoding="utf-8")
    results = [r for run in json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))["runs"]
               for r in run.get("results") or []]
    assert any("missing.md" in json.dumps(r) for r in results)
