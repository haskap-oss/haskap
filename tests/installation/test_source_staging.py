# tests/installation/test_source_staging.py
# Purpose: Checks the desktop source staging now in desktop/electron/stage_runtime.py
#   (source_files/stage_source, previously the retired Swift bundle builder):
#   only tracked, nonignored source is staged, credential-like files are refused,
#   symlinks are refused, and the staged package carries the Windows backend files
#   at the package paths its launcher and image expect, with a revision digest.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No network is used; staging copies the current checkout into a temporary folder.

from __future__ import annotations

import importlib.util
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("haskap_stage_source",
                                               ROOT / "desktop/electron/stage_runtime.py")
stage_runtime = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stage_runtime)


def repository(root, names):
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture")


def test_generated_and_private_trees_are_excluded(tmp_path):
    repository(tmp_path, ["harness/ui/index.html", ".env.example", "node_modules/cache.js",
                          "haskap-data/private.json", "__pycache__/cache.pyc",
                          "dev/tools/ui_preview.py", "tests/core/test_example.py",
                          "scripts/run_tests.py", "scripts/test_timings_seed.json"])
    assert set(stage_runtime.source_files(tmp_path)) == {
        Path(".env.example"), Path("harness/ui/index.html"),
        Path("tests/core/test_example.py"), Path("scripts/run_tests.py"),
        Path("scripts/test_timings_seed.json")}


def test_credentials_are_refused(tmp_path):
    repository(tmp_path, ["api.key"])
    with pytest.raises(ValueError, match="credential"):
        stage_runtime.source_files(tmp_path)


def test_symlinks_are_refused(tmp_path):
    repository(tmp_path, ["real.py"])
    (tmp_path / "alias.py").symlink_to("real.py")
    with pytest.raises(ValueError, match="symlink"):
        stage_runtime.source_files(tmp_path)


def test_missing_backend_files_are_refused(tmp_path):
    repository(tmp_path, ["harness/ui/index.html"])
    # A checkout without the Windows backend files cannot be packaged.
    with pytest.raises(ValueError, match="Windows backend"):
        stage_runtime.stage_source(tmp_path / "stage", root=tmp_path)


def test_snapshot_preserves_canonical_source_and_stages_the_backend(tmp_path):
    destination = tmp_path / "source"
    stage_runtime.stage_source(destination, root=ROOT)
    assert (ROOT / "harness/ui/server.py").read_bytes() == (destination / "harness/ui/server.py").read_bytes()
    assert (ROOT / "harness/ui/index.html").read_bytes() == (destination / "harness/ui/index.html").read_bytes()
    # The backend files are staged at the package paths its launcher and image expect.
    assert (destination / "scripts/desktop.py").is_file()
    assert (destination / "desktop/Dockerfile").is_file()
    assert (destination / "desktop/entrypoint.py").is_file()
    entry = (destination / "desktop/entrypoint.py").read_text()
    assert "HASKAP_DESKTOP_CONTAINER" in entry
    assert "original_server" in entry
    assert '"--desktop-container"' not in entry
    # The retired Mac VM overlay is gone; generated and private trees are not staged.
    assert not (destination / "desktop/macos").exists()
    assert not (destination / ".git").exists()
    assert not (destination / "dev").exists()
    assert (destination / "tests").is_dir()
    assert (destination / "scripts/run_tests.py").is_file()
    # The revision digest is recorded for the stale-image check, and labelled into the image.
    digest = (destination / "desktop/package-revision.txt").read_text().strip()
    assert len(digest) == 64 and digest.isalnum()
    assert f'LABEL org.haskap.desktop.source="{digest}"' in (destination / "desktop/Dockerfile").read_text()
