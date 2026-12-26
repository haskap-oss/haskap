# tests/entries/test_moving_environment.py
# Purpose: An environment whose publisher keeps only its newest file at the pinned address
#   (PyEnvironment.moving: Scientific Skills' Paperclip): once that file is another one, the entry
#   is installed without that environment and says so; a file that cannot be fetched at all still
#   fails the install, as any other does.
# Used by: pytest.

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from harness.entries import install, manifest, registry

PINNED = "a" * 64


# Returns: A stand-in entry with one environment "clip" (moving), its files in ``folder``.
def _entry(folder):
    (folder / "clip.lock").write_text("", encoding="utf-8")
    (folder / "clip.builds").write_text(
        f"https://clip.example/clip.whl#clip-1.0-py3-none-any.whl --hash=sha256:{PINNED}\n",
        encoding="utf-8")
    env = manifest.PyEnvironment(lockfile="clip.lock", builds="clip.builds", moving=True)
    return SimpleNamespace(adapter_dir=folder, custom=False, manifest=SimpleNamespace(
        name="Clips", install=SimpleNamespace(environments={"clip": env}, source_builds="",
                                              python="3.12")))


def test_a_replaced_file_leaves_only_its_environment_out(tmp_path, monkeypatch):
    def replaced(url, sha256, dest, size_pin=0):
        raise install._NotAsPinned(f"refused: {url} has sha256 {'b' * 64}, not the pinned {sha256}")

    monkeypatch.setattr(install, "_fetch_one", replaced)
    monkeypatch.setattr(install.mirror, "file_url", lambda _sha: "")
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    work, tmp = tmp_path / "work", tmp_path / "tmp"
    work.mkdir()
    tmp.mkdir()
    # (No uv is started: a "uv" that is not there would fail the install.)
    install._environments_into(_entry(tmp_path), tmp_path / "no-uv", work, tmp)
    assert install._moved_mark(work, "clip").is_file() and not (work / install.ENVS / "clip").exists()


def test_a_file_that_cannot_be_fetched_still_fails_the_install(tmp_path, monkeypatch):
    def gone(url, *_a, **_k):
        raise install.InstallError(f"refused: {url} could not be downloaded: HTTP Error 404")

    monkeypatch.setattr(install, "_fetch_one", gone)
    monkeypatch.setattr(install.mirror, "file_url", lambda _sha: "")
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    with pytest.raises(install.InstallError, match="could not be downloaded"):
        install._still_served(_entry(tmp_path), _entry(tmp_path).manifest.install.environments["clip"],
                              tmp_path, "")


def test_only_an_environment_of_its_own_with_builds_may_move():
    with pytest.raises(ValidationError, match="moves on"):
        manifest.PyEnvironment(lockfile="a.lock", moving=True)
    with pytest.raises(ValidationError, match="moves on"):
        manifest.PyEnvironment(lockfile="a.lock", builds="a.builds", layered=True, moving=True)
    envs = registry.get("scientific-skills").manifest.install.environments
    assert [n for n, e in envs.items() if e.moving] == ["paperclip"]
