# tests/entries/test_install.py
# Purpose: Checks how a catalog entry is installed: exactly as pinned, from the adapter's
#   hash-locked lockfile, into a folder named by the pin and marked with what it holds;
#   a dependency whose hash differs, or an upstream copy that was edited, is refused and
#   nothing is installed. Its pinned data files (a model, fonts) are fetched into it,
#   checked against their sha256 and size, and are part of the pin.
# Used by: pytest (scripts/run_tests.py collects it).
#
# No real package index is reached: a local index stand-in serves tiny wheels
# (tests/support/pypi_standin.py), and a release stand-in the data files
# (tests/support/release_standin.py). Python comes from what uv already manages here.

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys

import pytest
import yaml

from harness.entries import install, registry, upstream
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from tests.entries.test_manifest_and_registry import COMMIT, _m
from tests.support.pypi_standin import Index
from tests.support.release_standin import Releases


def _can_install() -> bool:
    return toolchains.uv() is not None and install.python_for("3.12") != "3.12"


# Asked when each test runs, not at collection: test mode narrows PATH after the module is
# imported, so a uv found then may be one the installer cannot see.
@pytest.fixture(autouse=True)
def _needs_uv():
    if not _can_install():
        pytest.skip("needs uv and Haskap's own Python 3.12")


@pytest.fixture
def entry_with_index(tmp_path, monkeypatch):
    # The installs go to a folder of the test's own; the uv found before it is kept (the
    # pinned uv lives under the real install root).
    uv = toolchains.uv()
    monkeypatch.setattr(toolchains, "uv", lambda: uv)
    monkeypatch.setattr(toolchains, "install_root", lambda: tmp_path / "toolchains")
    idx_dir = tmp_path / "index"
    with Index(idx_dir, ["echodep"]) as idx:
        wheel = next(idx_dir.rglob("echodep-1.0-*.whl"))
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        data = _m(install={"method": "pip-venv", "lockfile": "requirements.lock",
                           "python": "3.12", "source_use": "path"})
        adapters = tmp_path / "co" / "adapters"
        (adapters / "echo_agent_adapter").mkdir(parents=True)
        (adapters / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}), encoding="utf-8")
        (adapters / "echo_agent_adapter" / "manifest.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
        (adapters / "echo_agent_adapter" / "requirements.lock").write_text(
            f"echodep==1.0 --hash=sha256:{digest}\n", encoding="utf-8")
        src = tmp_path / "co" / "catalog_upstream" / "echo-agent"
        src.mkdir(parents=True)
        (src / "echo_agent.py").write_text("print('echo')\n", encoding="utf-8")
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
    py = install.venv_python(dest / "venv")
    out = subprocess.run([str(py), "-c", "import echodep; print(echodep.VALUE)"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "echodep-ok"
    assert "installed as pinned" in install.install(entry, index_url=url)


# The interpreter folder a jail reads is the one its environment's python runs from: on
# Windows the home pyvenv.cfg names (python.exe sits at its top), not the folder of every
# Python the person has above it; elsewhere the prefix above home's bin.
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_the_interpreter_root_is_the_prefix_of_the_environments_python(tmp_path, monkeypatch,
                                                                       platform):
    home = tmp_path / "Python" / "pythoncore-3.12-64"
    (tmp_path / "inst" / "venv").mkdir(parents=True)
    (tmp_path / "inst" / "venv" / "pyvenv.cfg").write_text(
        f"home = {home if platform == 'win32' else home / 'bin'}\nversion_info = 3.12.10\n",
        encoding="utf-8")
    monkeypatch.setattr(sys, "platform", platform)
    assert install.interpreter_root(tmp_path / "inst") == home
    assert install.interpreter_root(tmp_path / "elsewhere") is None


def test_a_dependency_whose_hash_differs_is_refused(entry_with_index):
    entry, url, _, lock = entry_with_index
    lock.write_text("echodep==1.0 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
    with pytest.raises(InstallError):
        install.install(entry, index_url=url)
    assert install.installed(entry) is None


def test_an_edited_upstream_copy_is_refused_before_anything_is_fetched(entry_with_index):
    entry, url, src, _ = entry_with_index
    (src / "echo_agent.py").write_text("print('patched')\n", encoding="utf-8")
    with pytest.raises(InstallError, match="changed since it was imported"):
        install.install(entry, index_url=url)
    assert install.installed(entry) is None


def test_a_changed_lockfile_is_another_installation(entry_with_index):
    entry, url, _, lock = entry_with_index
    install.install(entry, index_url=url)
    first = install.install_dir(entry)
    lock.write_text(lock.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert install.install_dir(entry) != first
    assert install.installed(entry) is None


# ------------------------------------------------------------------ pinned data files

MODEL = b"onnx-model-bytes" * 64
FONT = b"font-bytes" * 32
HF = "https://huggingface.co/example/model/resolve/0123456789abcdef0123456789abcdef01234567"


# Rewrites the entry's manifest with ``data`` as its pinned data files.
# Returns: The entry as listed now.
def _with_data(entry, data: list[dict]):
    path = entry.adapter_dir / "manifest.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["install"]["data"] = data
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    return registry.entries(entry.adapter_dir.parent.parent)["echo-agent"]


def _data(model: bytes = MODEL, font: bytes = FONT) -> list[dict]:
    return [{"url": f"{HF}/model.onnx", "sha256": hashlib.sha256(model).hexdigest(),
             "size": len(model), "unpack": "file", "to": "assets/model.onnx"},
            {"url": f"{HF}/fonts/font.ttf", "sha256": hashlib.sha256(font).hexdigest(),
             "size": len(font), "unpack": "file", "to": "assets/font.ttf"}]


@pytest.fixture
def served(tmp_path):
    with Releases(tmp_path / "served") as rel:
        rel.put("/example/model/resolve/0123456789abcdef0123456789abcdef01234567/model.onnx",
                MODEL)
        rel.put("/example/model/resolve/0123456789abcdef0123456789abcdef01234567/fonts/"
                "font.ttf", FONT)
        yield rel


def test_its_pinned_data_files_are_fetched_into_the_installation(entry_with_index, served):
    entry, url, _, lock = entry_with_index
    bare = install.lock_sha256(entry)
    # Without data files the pin is the lockfile's sha256, as before.
    assert bare == hashlib.sha256(lock.read_bytes()).hexdigest()
    entry = _with_data(entry, _data())
    assert install.lock_sha256(entry) != bare
    line = install.install(entry, index_url=url, data_url=served.url)
    dest = install.installed(entry)
    assert dest is not None and "every data file against its sha256" in line
    assert (dest / "assets" / "model.onnx").read_bytes() == MODEL
    assert (dest / "assets" / "font.ttf").read_bytes() == FONT
    assert install.venv_python(dest / "venv").exists()
    marker = json.loads((dest / install.MARKER).read_text(encoding="utf-8"))
    assert marker["data"] == [d["sha256"] for d in _data()]
    assert "installed as pinned" in install.install(entry, index_url=url,
                                                    data_url=served.url)
    assert len(served.requests) == 2


def test_a_data_file_that_is_not_the_pinned_one_installs_nothing(entry_with_index, served):
    entry, url, _, _ = entry_with_index
    entry = _with_data(entry, _data(font=b"x" * len(FONT)))
    with pytest.raises(InstallError, match="not the pinned"):
        install.install(entry, index_url=url, data_url=served.url)
    assert install.installed(entry) is None
    assert not install.install_dir(entry).exists()


def test_a_changed_data_pin_is_another_installation(entry_with_index, served):
    entry, url, _, _ = entry_with_index
    entry = _with_data(entry, _data())
    install.install(entry, index_url=url, data_url=served.url)
    first = install.installed(entry)
    model2 = MODEL + b"!"
    served.put("/example/model/resolve/0123456789abcdef0123456789abcdef01234567/model.onnx",
               model2)
    moved = _with_data(entry, _data(model=model2))
    assert install.install_dir(moved) != first and install.installed(moved) is None
    install.install(moved, index_url=url, data_url=served.url)
    # The first installation is left as it was: never updated in place.
    assert (first / "assets" / "model.onnx").read_bytes() == MODEL
    assert (install.installed(moved) / "assets" / "model.onnx").read_bytes() == model2


def test_a_data_file_two_installations_pin_is_stored_once(entry_with_index, served):
    entry, url, _, lock = entry_with_index
    entry = _with_data(entry, _data())
    install.install(entry, index_url=url, data_url=served.url)
    first = install.installed(entry)
    lock.write_text(lock.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    second = install.install_dir(entry)
    assert second != first
    install.install(entry, index_url=url, data_url=served.url)
    # Nothing fetched again: both installations hold the store's one read-only copy.
    assert len(served.requests) == 2
    stored = install.data_store() / hashlib.sha256(MODEL).hexdigest()
    for dest in (first, second):
        f = dest / "assets" / "model.onnx"
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert f.stat().st_ino == stored.stat().st_ino and not f.stat().st_mode & 0o222


def test_a_damaged_stored_file_is_fetched_again(entry_with_index, served):
    entry, url, _, _ = entry_with_index
    store = install.data_store()
    store.mkdir(parents=True)
    bad = store / hashlib.sha256(MODEL).hexdigest()
    bad.write_bytes(b"x" * len(MODEL))
    entry = _with_data(entry, _data())
    install.install(entry, index_url=url, data_url=served.url)
    assert (install.installed(entry) / "assets" / "model.onnx").read_bytes() == MODEL


def test_a_removed_data_file_is_not_installed_until_it_is_fetched_again(entry_with_index,
                                                                        served):
    entry, url, _, _ = entry_with_index
    entry = _with_data(entry, _data())
    install.install(entry, index_url=url, data_url=served.url)
    dest = install.installed(entry)
    font = dest / "assets" / "font.ttf"
    if sys.platform == "win32":  # its read-only attribute keeps Windows from removing it
        font.chmod(stat.S_IWRITE)
    font.unlink()
    assert install.installed(entry) is None
    install.install(entry, index_url=url, data_url=served.url)
    assert (install.installed(entry) / "assets" / "font.ttf").read_bytes() == FONT


def test_uv_reaches_the_network_as_this_computer_does_and_carries_no_credential(monkeypatch):
    # Behind a TLS-inspecting proxy the system trusts, uv must trust it too: the proxy and CA
    # settings pass, uv reads the system's certificate store, and nothing else does.
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("SSL_CERT_FILE", "/etc/ssl/certs/ca-certificates.crt")
    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fixture-never-real")
    monkeypatch.setenv("SOMETHING_ELSE", "x")
    env = install._uv_network_env()
    assert env["UV_SYSTEM_CERTS"] == "1"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:3128"
    assert env["SSL_CERT_FILE"] == "/etc/ssl/certs/ca-certificates.crt"
    assert env["NO_PROXY"] == "localhost"
    assert "OPENAI_API_KEY" not in env and "SOMETHING_ELSE" not in env
