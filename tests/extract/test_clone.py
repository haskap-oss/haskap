# tests/extract/test_clone.py
# Purpose: The instrumented clone of mini-swe-agent: made from its pinned upstream copy
#   (which is only read: its tree hash is unchanged after), verified to be upstream plus
#   exactly its observe-only patches, and refused or reported when it is anything else (a
#   file added or changed, a patch that is not observe-only or does not apply). Where the
#   entry is installed: the upstream test subset gives the same outcome for every test on
#   upstream and on the clone, and the same comparison does catch a real behaviour change.
# Used by: pytest (scripts/run_tests.py collects it). The upstream-test runs are skipped
#   where the entry is not installed (test mode hides the toolchains folder).

from __future__ import annotations

import dataclasses
import shutil

import pytest

from harness.extract import clone

CFG = clone.load_config("mini-swe-agent")


@pytest.fixture
def made(tmp_path):
    return clone.make_clone(CFG, tmp_path / "clone")


def test_the_clone_is_upstream_plus_exactly_its_patches(made):
    assert len(made.patch_files) == 5
    assert sorted(made.patched) == [
        "src/minisweagent/agents/default.py", "src/minisweagent/agents/interactive.py",
        "src/minisweagent/environments/local.py", "src/minisweagent/models/litellm_model.py",
        "src/minisweagent/models/utils/actions_toolcall.py"]
    assert clone.verify_clone(CFG, made) == []
    assert "import hx_observe as _hx" in (
        made.root / "src/minisweagent/agents/default.py").read_text(encoding="utf-8")
    assert clone.upstream_untouched(CFG) == ""


def test_any_other_difference_is_reported(made):
    (made.root / "README.md").write_text("changed", encoding="utf-8")
    (made.root / "extra.py").write_text("x = 1\n", encoding="utf-8")
    local = made.root / "src/minisweagent/environments/local.py"
    local.write_text(local.read_text(encoding="utf-8").replace("returncode\"] == 0", "returncode\"] == 1"), encoding="utf-8")
    (made.root / "LICENSE.md").unlink()
    problems = clone.verify_clone(CFG, made)
    assert problems == ["extra.py: only in the clone", "LICENSE.md: missing from the clone",
                        "README.md: changed, but no patch names it",
                        ("src/minisweagent/environments/local.py: differs from upstream plus "
                         "its patches")]


def test_a_patch_that_could_change_behaviour_or_does_not_apply_is_refused(tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "01.patch").write_text(
        "--- a/src/minisweagent/environments/local.py\n"
        "+++ b/src/minisweagent/environments/local.py\n"
        "@@ -1,1 +1,1 @@\n-import os\n+import os, sys\n", encoding="utf-8")
    with pytest.raises(clone.ExtractionError, match="not observe-only"):
        clone.make_clone(dataclasses.replace(CFG, patches_dir=bad), tmp_path / "c1")
    (bad / "01.patch").write_text(
        "--- a/src/minisweagent/environments/local.py\n"
        "+++ b/src/minisweagent/environments/local.py\n"
        "@@ -1,1 +1,2 @@\n import sys\n+_hx.arm('x', 'y')\n", encoding="utf-8")
    with pytest.raises(clone.ExtractionError, match="expected 'import sys'"):
        clone.make_clone(dataclasses.replace(CFG, patches_dir=bad), tmp_path / "c2")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(clone.ExtractionError, match="no observe-only patches"):
        clone.make_clone(dataclasses.replace(CFG, patches_dir=empty), tmp_path / "c3")


def _installed() -> bool:
    return clone.entry_python(CFG.entry) is not None


@pytest.mark.slow
@pytest.mark.skipif(not _installed(), reason="mini-swe-agent is not installed here")
def test_the_upstream_tests_behave_the_same_on_the_clone(made, tmp_path):
    report = clone.behaviour_check(CFG, made, tmp_path / "work")
    assert report.problems == ()
    assert report.passed >= CFG.minimum_passed
    assert report.upstream == report.clone
    # Recording was on while the clone's tests ran, and saw the loop.
    assert "agent.limits:within" in report.observed_sites
    assert "env.finished:submitted" in report.observed_sites


@pytest.mark.slow
@pytest.mark.skipif(not _installed(), reason="mini-swe-agent is not installed here")
def test_the_comparison_catches_a_real_change(made, tmp_path):
    changed = tmp_path / "changed"
    shutil.copytree(made.root, changed)
    local = changed / "src/minisweagent/environments/local.py"
    text = local.read_text(encoding="utf-8")
    assert '"submission": submission' in text
    local.write_text(text.replace('"submission": submission', '"submission": ""'), encoding="utf-8")
    python = clone.entry_python(CFG.entry)
    paths = ("tests/agents/test_default.py",)
    a = clone.run_upstream_tests(made.root, python, paths, tmp_path / "a")
    b = clone.run_upstream_tests(changed, python, paths, tmp_path / "b")
    assert a and all(v == "passed" for v in a.values())
    assert any(b[k] != a[k] for k in a)
