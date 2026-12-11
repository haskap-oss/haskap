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
                          "tests/system/check_installation.py",
                          "scripts/run_tests.py", "scripts/test_timings_seed.json"])
    # (Of the tests only the installation check ships: the suite needs dev/tools.)
    assert set(stage_runtime.source_files(tmp_path)) == {
        Path(".env.example"), Path("harness/ui/index.html"),
        Path("tests/system/check_installation.py"), Path("scripts/run_tests.py"),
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


@pytest.mark.parametrize("name", [
    "setup.sh", "config/templates/template.tex",
    "config/compatibility.patch", "tests/fixtures/change.diff",
    "harness/ui/assets/site.webmanifest", "Makefile", ".gitignore", ".upstream-sha",
    "vendor/build.spec", "vendor/prompt.j2", "desktop/Dockerfile",
])
def test_windows_text_is_staged_with_canonical_lf(tmp_path, name):
    source = tmp_path / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"first\r\nsecond\r\n")
    assert stage_runtime.source_bytes(source) == b"first\nsecond\n"
    assert source.read_bytes() == b"first\r\nsecond\r\n"


@pytest.mark.parametrize("name", ["image.png", "archive.gz", "font.woff2", "unknown.bin"])
def test_staging_does_not_normalize_binary_bytes(tmp_path, name):
    source = tmp_path / name
    data = b"\x00\xff\r\n\x89binary\r\n"
    source.write_bytes(data)
    assert stage_runtime.source_bytes(source) == data


def test_lf_and_legacy_windows_checkouts_have_the_same_package_revision(tmp_path):
    names = [source for source, _ in stage_runtime.BACKEND_STAGING]
    names += ["config/templates/template.tex", "config/compatibility.patch", "Makefile"]
    revisions = []
    for label, newline in [("linux", b"\n"), ("windows", b"\r\n")]:
        root = tmp_path / label
        repository(root, names)
        for name in names:
            (root / name).write_bytes(newline.join([b"first", b"second", b""]))
        (root / "image.png").write_bytes(b"\x89PNG\x00\r\n")
        destination = tmp_path / (label + "-staged")
        stage_runtime.stage_source(destination, root=root)
        assert (destination / "config/templates/template.tex").read_bytes() == b"first\nsecond\n"
        assert (destination / "image.png").read_bytes() == b"\x89PNG\x00\r\n"
        revisions.append((destination / "desktop/package-revision.txt").read_bytes())
    assert revisions[0] == revisions[1]


def test_snapshot_preserves_canonical_source_and_stages_the_backend(tmp_path):
    destination = tmp_path / "source"
    stage_runtime.stage_source(destination, root=ROOT)
    assert (ROOT / "harness/ui/server.py").read_bytes() == (destination / "harness/ui/server.py").read_bytes()
    assert (ROOT / "harness/ui/index.html").read_bytes() == (destination / "harness/ui/index.html").read_bytes()
    # Linux's Account menu starts this helper from the installed source, not
    # from the developer checkout. A package without it cannot sign in.
    helper = Path("desktop/linux/claude_signin.py")
    assert (destination / helper).read_bytes() == stage_runtime.source_bytes(ROOT / helper)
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
    assert [p.relative_to(destination).as_posix() for p in (destination / "tests").rglob("*")
            if p.is_file()] == ["tests/system/check_installation.py"]
    assert (destination / "scripts/run_tests.py").is_file()
    # The revision digest is recorded for the stale-image check, and labelled into the image.
    digest = (destination / "desktop/package-revision.txt").read_text().strip()
    assert len(digest) == 64 and digest.isalnum()
    assert f'LABEL org.haskap.desktop.source="{digest}"' in (destination / "desktop/Dockerfile").read_text()


# The pinned OpenHands SDK copy, which git ignores but for its record, is staged whole; one
# changed since it was imported (a bytecode cache written into it) is refused.
def test_the_pinned_sdk_copy_is_staged_only_unchanged(tmp_path):
    repository(tmp_path, ["setup.sh"])
    sdk = tmp_path / "system_upstream/openhands-sdk"
    (sdk / "pkg").mkdir(parents=True)
    (sdk / "pkg/a.py").write_text("print('a')\n")
    upstream = stage_runtime._upstream()
    upstream.write_record(sdk, repo="https://example.invalid/sdk", commit="a" * 40, tag="",
                          licence="MIT", imported="2026-11-19")
    (tmp_path / ".gitignore").write_text("/system_upstream/*/\n")
    assert set(stage_runtime.source_files(tmp_path)) == {
        Path(".gitignore"), Path("setup.sh"), Path("system_upstream/openhands-sdk/pkg/a.py"),
        Path("system_upstream/openhands-sdk/.haskap-upstream.json")}
    (sdk / "pkg/__pycache__").mkdir()
    (sdk / "pkg/__pycache__/a.cpython-312.pyc").write_bytes(b"\0")
    with pytest.raises(ValueError, match="changed since it was imported"):
        stage_runtime.source_files(tmp_path)


# The installed app says which commit it was built from (and whether the checkout had
# uncommitted changes); outside a git checkout it records neither.
def test_the_source_revision_names_its_commit(tmp_path):
    import subprocess
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "desktop" / "electron"))
    import stage_runtime

    got = stage_runtime._git_revision()
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=False, cwd=stage_runtime.ROOT).stdout.strip()
    assert got.get("commit") == head and isinstance(got.get("dirty"), bool)
    assert stage_runtime._git_revision(tmp_path) == {}
