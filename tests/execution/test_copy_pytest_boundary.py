# tests/execution/test_copy_pytest_boundary.py
# Purpose: Checks that a working copy's own pytest never loads the conftest.py and pytest settings of the Haskap checkout its data folder lies in (the checkout data layout), outside and inside the sandbox.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The checkout is a stand-in folder in the test's own directory (harness.paths.checkout_root
# pointed at it) with a conftest.py that leaves a mark when loaded and a pyproject.toml whose
# pytest settings would refuse the copy's marker; the copy is a project with one test under
# <checkout>/haskap-data/copies. pytest runs for real in a subprocess, as a builder's terminal
# runs it.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from harness.runtime import repo_copy

LEAK = '''from pathlib import Path
(Path(__file__).parent / "LOADED").write_text("haskap conftest loaded")
'''
SETTINGS = '''[project]
name = "haskap"
version = "0"

[tool.pytest.ini_options]
addopts = "--strict-markers"
norecursedirs = ["tests"]
'''
TEST = '''import pytest


@pytest.mark.mine
def test_it():
    assert True
'''


# Returns: (checkout, copies root, copy) laid out as the checkout data layout has them.
def _layout(tmp_path: Path) -> tuple[Path, Path, Path]:
    checkout = tmp_path / "checkout"
    (checkout / "haskap-data" / "copies" / "proj" / "tests").mkdir(parents=True)
    (checkout / "conftest.py").write_text(LEAK)
    (checkout / "pyproject.toml").write_text(SETTINGS)
    (checkout / "setup.sh").write_text("")
    copies = checkout / "haskap-data" / "copies"
    (copies / "proj" / "tests" / "test_it.py").write_text(TEST)
    return checkout, copies, copies / "proj"


# Runs pytest in the copy as its terminal would. Returns: the completed process.
def _pytest(copy: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST", "HASKAP"))}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "tests"], cwd=copy, env=env, capture_output=True, text=True,
                          timeout=120, check=False)


# Without the boundary the copy's pytest loads the checkout's conftest.py and its settings
# (the leak); with it, pytest stops at the copies folder: the copy's test runs with its own
# marker, and nothing of the checkout is loaded.
def test_a_copys_pytest_stops_at_the_boundary_and_never_loads_haskaps_files(tmp_path,
                                                                          monkeypatch):
    from harness import paths

    checkout, copies, copy = _layout(tmp_path)
    monkeypatch.setattr(paths, "checkout_root", lambda: checkout)
    leaked = _pytest(copy)
    assert (checkout / "LOADED").exists() or "rootdir: " + str(checkout) in leaked.stdout, \
        "the stand-in checkout must show the leak without the boundary"
    (checkout / "LOADED").unlink(missing_ok=True)
    f = repo_copy.pytest_boundary(copies)
    assert f == copies / "pytest.ini" and f.read_text() == repo_copy.BOUNDARY_TEXT
    ran = _pytest(copy)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "1 passed" in ran.stdout and not (checkout / "LOADED").exists()
    assert str(checkout) + "\n" not in ran.stdout and "conftest" not in ran.stdout
    # A folder outside the checkout has no Haskap files above it: nothing is written there.
    assert repo_copy.pytest_boundary(tmp_path / "elsewhere") is None
    assert not (tmp_path / "elsewhere").exists()


# Inside the sandbox the shared folders are hidden and only a run's own part is bound back:
# the boundary file is bound back too (sandbox.binds_for, as for a scoped run), so the copy's
# pytest stops at it there as well.
def test_the_sandbox_shows_the_boundary_over_the_hidden_copies_folder(tmp_path, monkeypatch):
    from harness import paths
    from harness.config import load_config
    from harness.runtime import sandbox

    checkout, copies, copy = _layout(tmp_path)
    monkeypatch.setattr(paths, "checkout_root", lambda: checkout)
    root = Path(__file__).resolve().parents[2]
    cfg = load_config(root / "config/pipeline.yaml").model_copy(update={
        "repo_path": copy, "runs_root": tmp_path / "runs", "copy_root": str(copies)})
    assert Path(cfg.resolved_copy_root).resolve() == copies.resolve()
    b = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, run_id="run-x",
                          records=SimpleNamespace(mount=lambda b: None), own=[copy])
    assert copies.resolve() in [Path(p).resolve() for p in b.hidden]
    assert (copies / "pytest.ini").resolve() in [Path(p).resolve() for p in b.read_only]
    assert (copies / "pytest.ini").read_text() == repo_copy.BOUNDARY_TEXT
