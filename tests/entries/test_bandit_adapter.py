# tests/entries/test_bandit_adapter.py
# Purpose: Checks the Bandit adapter's own launch logic that tests/entries/test_code_quality_
#   entries.py does not: that a person's own -x/--exclude, the project's .bandit `exclude` and
#   Haskap's own excludes are merged into the one --exclude Bandit is given (Bandit would let a
#   command-line --exclude replace, not add to, the one in the .bandit), that the scan is
#   limited to the .bandit's `targets` or the bandit: line's paths (with the .bandit still named
#   by --ini), and that acting as a check -x is refused. These exercise prepare()/argv only, so
#   they need no installed Bandit.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from adapters._shared import said
from adapters.bandit_adapter import runner as mod
from tests.entries.test_sbom_config_doc_entries import _ctx


def _prepare(ctx):
    ctx.scratch.mkdir(parents=True, exist_ok=True)
    ctx.outputs_dir.mkdir(parents=True, exist_ok=True)
    return list(said.command(mod.RUNNER.prepare(ctx).argv))


# The person's -x, the project's .bandit exclude and Haskap's own are all in the one --exclude;
# the scan is limited to the .bandit's targets, which is named by --ini so its skips are read.
def test_a_persons_run_merges_the_excludes_and_honours_the_bandit_targets(tmp_path):
    ctx = _ctx("bandit", tmp_path, task="bandit: -x tests,build_scripts\n")
    ws = ctx.workspace
    (ws / ".bandit").write_text("[bandit]\nexclude = vendor,legacy\ntargets = src,lib\n"
                                "skips = B101\n")
    a = _prepare(ctx)
    ex = a[a.index("--exclude") + 1].split(",")
    assert {"tests", "build_scripts", "vendor", "legacy"} <= set(ex), ex
    assert any(".venv" in p for p in ex) and any("site-packages" in p for p in ex), ex
    # Limited to the .bandit's targets, inside the working copy; the whole copy is not scanned.
    assert a[-2:] == [str(ws / "src"), str(ws / "lib")], a[-3:]
    assert str(ws) not in a
    assert a[a.index("--ini") + 1] == str(ws / ".bandit")


# The bandit: line's own paths limit the scan: they stay in its options (Bandit scans them) and
# the whole working copy is not added as a target.
def test_a_persons_run_scans_only_the_paths_the_bandit_line_names(tmp_path):
    ctx = _ctx("bandit", tmp_path, task="bandit: --severity-level high src/app\n")
    ws = ctx.workspace
    a = _prepare(ctx)
    assert "src/app" in a and "high" in a
    # No forced whole-copy target after --output.
    assert a[a.index("--output") + 2 :] == []
    assert str(ws) not in a


# With neither a .bandit nor paths, the whole working copy is scanned and only Haskap's own
# excludes are passed (the former behaviour).
def test_a_persons_run_without_scope_scans_the_whole_working_copy(tmp_path):
    ctx = _ctx("bandit", tmp_path)
    ws = ctx.workspace
    a = _prepare(ctx)
    assert a[-1] == str(ws)
    ex = a[a.index("--exclude") + 1].split(",")
    assert all(str(ws) in p for p in ex)


# Acting as a check, the project cannot exclude folders: -x is refused like its other
# rule-loosening options.
def test_acting_as_a_check_refuses_an_exclude(tmp_path):
    ctx = dataclasses.replace(_ctx("bandit", tmp_path, task="bandit: -x tests\n"),
                              as_check=True)
    ctx.scratch.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="Haskap sets"):
        mod.RUNNER.prepare(ctx)


# project_scope reads the one .bandit's exclude and targets; positional_targets picks the bare
# paths out of the bandit: line, leaving value-taking options' values alone.
def test_scope_helpers(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / ".bandit").write_text("[bandit]\nexclude = a, b\ntargets = src\n")
    assert mod.project_scope(ws) == (["a", "b"], ["src"])
    assert mod.positional_targets(["--severity-level", "high", "src", "-q", "lib"]) == [
        "src", "lib"]
    assert mod.positional_targets(["-n", "3", "pkg"]) == ["pkg"]
    assert mod.positional_targets(["--confidence-level=high", "pkg"]) == ["pkg"]
    assert Path(ws).is_dir()
