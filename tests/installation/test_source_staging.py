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
        target.write_text("fixture", encoding="utf-8")


def test_generated_and_private_trees_are_excluded(tmp_path):
    repository(tmp_path, ["harness/ui/index.html", ".env.example", "node_modules/cache.js",
                          "haskap-data/private.json", "__pycache__/cache.pyc",
                          "dev/tools/ui_preview.py", "tests/core/test_example.py",
                          "tests/system/check_installation.py",
                          "scripts/run_tests.py", "scripts/test_timings_seed.json",
                          "requirements.lock", "requirements-dev.lock"])
    # (Of the tests only the installation check ships: the suite needs dev/tools;
    # the development lock does not ship either.)
    assert set(stage_runtime.source_files(tmp_path)) == {
        Path(".env.example"), Path("harness/ui/index.html"),
        Path("tests/system/check_installation.py"), Path("scripts/run_tests.py"),
        Path("scripts/test_timings_seed.json"), Path("requirements.lock")}


# The packages stage only what the app reads: translated/test docs, extraction build
# inputs, maintainer scripts, Electron tests/lockfile, adapter compile inputs and
# repository furniture stay out; what the runtime reads stays in.
def test_what_the_app_never_reads_is_not_staged(tmp_path):
    dropped = ["docs/i18n/de/README.md", "docs/testing/notes.md",
               "adapters/x_adapter/extraction/build_spec.py",
               "adapters/x_adapter/extraction/fidelity.yaml",
               "adapters/x_adapter/extraction/extraction.yaml",
               "adapters/x_adapter/extraction/wire/model.json",
               "adapters/x_adapter/extraction/patches/fix.patch",
               "scripts/build_mirror.py", "scripts/__init__.py",
               "assets/haskap-oss.png", "desktop/electron/test/host.test.cjs",
               "desktop/electron/package-lock.json", "adapters/x_adapter/requirements.in",
               "TO-DO.md", ".github/workflows/ci.yml", "conftest.py",
               "AGENTS.md", "CLAUDE.md"]
    kept = ["docs/README.md", "docs/guides/agents.md",
            "adapters/x_adapter/extraction/x.run.agentspec.json",
            "adapters/x_adapter/extraction/fidelity-report.json",
            "adapters/x_adapter/requirements.lock",
            "scripts/run_tests.py", "scripts/test_timings_seed.json",
            "scripts/upstream_restore.py", "LICENSE", "THIRD_PARTY_NOTICES.md",
            "setup.sh", "requirements.lock", "harness/ui/assets/haskap-oss.svg"]
    repository(tmp_path, dropped + kept)
    assert set(stage_runtime.source_files(tmp_path)) == {Path(name) for name in kept}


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
    entry = (destination / "desktop/entrypoint.py").read_text(encoding="utf-8")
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
    # Only what the app reads is staged (test_what_the_app_never_reads_is_not_staged):
    # English docs and the extraction runtime files are in, the rest is out.
    assert (destination / "docs/README.md").is_file()
    assert not (destination / "docs/i18n").exists()
    assert not (destination / "docs/testing").exists()
    assert not (destination / ".github").exists()
    assert not (destination / "desktop/electron/test").exists()
    assert not (destination / "TO-DO.md").exists()
    extraction = destination / "adapters/codex_adapter/extraction"
    assert list(extraction.glob("*.agentspec.json"))
    assert (extraction / "fidelity-report.json").is_file()
    assert not (extraction / "build_spec.py").exists()
    assert not (extraction / "wire").exists()
    # The revision digest is recorded for the stale-image check, and labelled into the image.
    digest = (destination / "desktop/package-revision.txt").read_text(encoding="utf-8").strip()
    assert len(digest) == 64 and digest.isalnum()
    assert f'LABEL org.haskap.desktop.source="{digest}"' in (destination / "desktop/Dockerfile").read_text(encoding="utf-8")


# A pinned upstream copy, which git ignores but for its record, is staged as its record only:
# the desktop packages carry no ignored source.
def test_a_pinned_copy_is_staged_as_its_record_only(tmp_path):
    repository(tmp_path, ["setup.sh"])
    pinned = tmp_path / "system_upstream/langmem"
    (pinned / "pkg").mkdir(parents=True)
    (pinned / "pkg/a.py").write_text("print('a')\n", encoding="utf-8")
    (pinned / ".haskap-upstream.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("/system_upstream/*/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f",
                    "system_upstream/langmem/.haskap-upstream.json"], check=True)
    assert set(stage_runtime.source_files(tmp_path)) == {
        Path(".gitignore"), Path("setup.sh"), Path("system_upstream/langmem/.haskap-upstream.json")}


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
