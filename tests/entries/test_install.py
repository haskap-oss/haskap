# tests/entries/test_install.py
# Purpose: Checks how a catalog entry is installed: exactly as pinned, from the adapter's
#   hash-locked lockfile, into a folder named by the pin and marked with what it holds;
#   a dependency whose hash differs, or an upstream copy that was edited, is refused and
#   nothing is installed.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No real package index is reached: a local index stand-in serves tiny wheels
# (tests/support/pypi_standin.py). Python comes from what uv already manages here.

from __future__ import annotations

import hashlib
import subprocess

import pytest
import yaml

from harness.entries import install, registry, upstream
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.support.pypi_standin import Index


def _can_install() -> bool:
    return toolchains.uv() is not None and install.python_for("3.12") != "3.12"


pytestmark = pytest.mark.skipif(not _can_install(),
                                reason="needs uv and Haskap's own Python 3.12")


@pytest.fixture
def entry_with_index(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    idx_dir = tmp_path / "index"
    with Index(idx_dir, ["echodep"]) as idx:
        wheel = next(idx_dir.rglob("echodep-1.0-*.whl"))
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        data = _m(install={"method": "pip-venv", "lockfile": "requirements.lock",
                           "python": "3.12", "source_use": "path"})
        adapters = tmp_path / "co" / "adapters"
        (adapters / "echo_agent_adapter").mkdir(parents=True)
        (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}))
        (adapters / "echo_agent_adapter" / "manifest.yaml").write_text(yaml.safe_dump(data))
        (adapters / "echo_agent_adapter" / "requirements.lock").write_text(
            f"echodep==1.0 --hash=sha256:{digest}\n")
        src = tmp_path / "co" / "oss" / "echo-agent"
        src.mkdir(parents=True)
        (src / "echo_agent.py").write_text("print('echo')\n")
        upstream.write_record(src, repo="https://github.com/example/echo", commit=COMMIT,
                              tag="v1", licence="MIT", imported="2026-11-13")
        entry = registry.entries(tmp_path / "co")["echo-agent"]
        yield entry, idx.url, src, adapters / "echo_agent_adapter" / "requirements.lock"


def test_installs_the_pinned_dependencies_into_a_folder_named_by_the_pin(entry_with_index):
    entry, url, _, _ = entry_with_index
    assert install.installed(entry) is None
    line = install.install(entry, index_url=url)
    dest = install.installed(entry)
    assert dest is not None and dest == install.install_dir(entry)
    assert dest.name.startswith(COMMIT[:12])
    assert "checked against the lockfile" in line
    py = dest / "venv" / "bin" / "python"
    out = subprocess.run([str(py), "-c", "import echodep; print(echodep.VALUE)"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "echodep-ok"
    assert "installed as pinned" in install.install(entry, index_url=url)


def test_a_dependency_whose_hash_differs_is_refused(entry_with_index):
    entry, url, _, lock = entry_with_index
    lock.write_text("echodep==1.0 --hash=sha256:" + "0" * 64 + "\n")
    with pytest.raises(InstallError):
        install.install(entry, index_url=url)
    assert install.installed(entry) is None


def test_an_edited_upstream_copy_is_refused_before_anything_is_fetched(entry_with_index):
    entry, url, src, _ = entry_with_index
    (src / "echo_agent.py").write_text("print('patched')\n")
    with pytest.raises(InstallError, match="changed since it was imported"):
        install.install(entry, index_url=url)
    assert install.installed(entry) is None


def test_a_changed_lockfile_is_another_installation(entry_with_index):
    entry, url, _, lock = entry_with_index
    install.install(entry, index_url=url)
    first = install.install_dir(entry)
    lock.write_text(lock.read_text() + "\n")
    assert install.install_dir(entry) != first
    assert install.installed(entry) is None
