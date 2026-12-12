# tests/local_llm/test_local_llm_install.py
# Purpose: Installing local model runtimes and models through Haskap's installer, on stand-in pins whose downloads are local files: a runtime is checked by size and sha256, unpacked, its program checked and its self-check read before the marker is written; a model is refused before any download when its licence is not one the policy allows or it does not fit this computer; an Ollama model's manifest and layers are checked by digest; downloads run one at a time in the background with progress and Cancel (nothing kept); removing a runtime takes its models with it; the model picked is not deleted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys
import threading
import time

import pytest

from harness.local_llm import catalogue, install, settings
from harness.runtime import toolchains
from harness.runtime.toolchain_install import InstallError
from tests.local_llm.world import world  # noqa: F401


def _runtime(rid="llama_cpp"):
    return catalogue.runtime(rid)


def test_a_runtime_installs_checked_and_marked_last(world):  # noqa: F811
    r = _runtime()
    seen = []
    said = install.install_runtime(r, progress=seen.append)
    home = catalogue.runtime_home(r)
    assert catalogue.runtime_installed(r) and (home / r.binary).is_file()
    assert (home / toolchains.MARKER).read_text(encoding="utf-8").strip() == catalogue.runtime_digest(r)
    assert "self-check said: version: 1.0.0-dev (build 12359)" in said
    assert seen and seen[-1] == r.download_bytes
    # Installing again does nothing.
    assert "is installed at" in install.install_runtime(r)


def test_a_runtime_whose_download_is_not_the_pinned_one_is_refused(world, monkeypatch):  # noqa: F811
    pins = world["pins"]
    pins["runtimes"]["llama_cpp"]["sha256"] = "0" * 64
    r = _runtime()
    with pytest.raises(InstallError, match="not the pinned file"):
        install.install_runtime(r)
    assert not catalogue.runtime_installed(r)
    assert not list(toolchains.install_root().glob(".local-llm-*"))


def test_a_runtime_whose_program_is_not_the_pinned_one_is_refused(world):  # noqa: F811
    world["pins"]["runtimes"]["llama_cpp"]["binary_sha256"] = "1" * 64
    with pytest.raises(InstallError, match="program is not the pinned one"):
        install.install_runtime(_runtime())
    assert not catalogue.runtime_installed(_runtime())


def test_a_runtime_whose_self_check_says_no_version_is_refused(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(install, "run_confined", lambda argv, readable, timeout=60: (1, "boom"))
    with pytest.raises(InstallError, match="did not print its version"):
        install.install_runtime(_runtime())
    assert not catalogue.runtime_installed(_runtime())


def test_a_model_downloads_checked_self_checked_then_marked(world):  # noqa: F811
    r = _runtime()
    install.install_runtime(r)
    m = r.model("small")
    said = install.install_model(r, m)
    assert catalogue.model_installed(m) and "self-check answered: 'ready'" in said
    # The self-check ran on the folder being installed, before it was renamed into place.
    assert world["trials"] and world["trials"][0][:2] == ("llama_cpp", "small")
    assert world["trials"][0][2] != str(catalogue.model_home(m))
    assert catalogue.model_path(m).read_bytes().startswith(b"GGUF")


def test_a_model_is_refused_before_download_for_its_licence_or_its_size(world, monkeypatch):  # noqa: F811
    r = _runtime()
    install.install_runtime(r)
    fetched = []
    monkeypatch.setattr(install, "_fetch", lambda *a, **k: fetched.append(a))
    with pytest.raises(InstallError, match="licence"):
        install.install_model(r, r.model("gemma"))
    with pytest.raises(InstallError, match="Too big for this computer"):
        install.install_model(r, r.model("huge"))
    assert not fetched


def test_a_model_needs_its_runtime_installed_first(world):  # noqa: F811
    r = _runtime()
    with pytest.raises(InstallError, match="install it first"):
        install.install_model(r, r.model("small"))


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in registry serves each "
                    "blob from a file named sha256:<digest>, a name Windows does not allow")
def test_an_ollama_model_comes_from_its_pinned_manifest_by_digest(world):  # noqa: F811
    r = _runtime("ollama")
    install.install_runtime(r)
    m = r.model("tiny")
    install.install_model(r, m)
    store = catalogue.model_path(m)
    assert (store / "manifests" / "registry.ollama.ai" / "library" / "tiny" / "1b").is_file()
    assert len(list((store / "blobs").glob("sha256-*"))) == 3


def test_an_ollama_manifest_that_is_not_the_pinned_one_is_refused(world):  # noqa: F811
    world["pins"]["runtimes"]["ollama"]["models"]["tiny"]["manifest"]["sha256"] = "2" * 64
    r = _runtime("ollama")
    install.install_runtime(r)
    with pytest.raises(InstallError, match="not the pinned manifest"):
        install.install_model(r, r.model("tiny"))


def _wait(cond, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_downloads_run_one_at_a_time_and_cancel_keeps_nothing(world, monkeypatch):  # noqa: F811
    r = _runtime()
    install.install_runtime(r)
    gate = threading.Event()
    real = install._fetch

    def slow(url, dest, size, sha, progress=None):
        while not gate.is_set():
            if progress:
                progress(size // 2)
            time.sleep(0.02)
        real(url, dest, size, sha, progress)

    monkeypatch.setattr(install, "_fetch", slow)
    st = install.start("llama_cpp", "small")
    assert st["state"] == "installing" and st["kind"] == "model"
    assert _wait(lambda: install.job().get("done", 0) > 0)
    with pytest.raises(ValueError, match="one at a time|Something else is being downloaded"):
        install.start("ollama")
    install.cancel()
    assert _wait(lambda: not install.job())
    assert not catalogue.model_installed(r.model("small"))
    assert not list(toolchains.install_root().glob(".local-llm-model-*"))
    # Download again, let it finish: downloaded and, as none was picked, picked.
    install.start("llama_cpp", "small")
    gate.set()
    assert _wait(lambda: not install.job() and catalogue.model_installed(r.model("small")))
    assert settings.load()["model"] == "small"


def test_vllm_needs_an_nvidia_card_and_a_model_its_runtime(world):  # noqa: F811
    with pytest.raises(ValueError, match="no NVIDIA graphics card"):
        install.start("vllm")
    with pytest.raises(ValueError, match="Install llama.cpp first"):
        install.start("llama_cpp", "small")


def test_removing_a_runtime_takes_its_models_and_the_picked_one_stays(world):  # noqa: F811
    r = _runtime()
    install.install_runtime(r)
    install.install_model(r, r.model("small"))
    settings.save(runtime="llama_cpp", model="small")
    assert [g["id"] for g in install.goes_with("llama_cpp")] == ["small"]
    with pytest.raises(ValueError, match="the one picked"):
        install.remove_model("llama_cpp", "small")
    install.remove_runtime("llama_cpp")
    assert not catalogue.runtime_installed(r) and not catalogue.model_installed(r.model("small"))
    assert "runtime" not in settings.load() and "model" not in settings.load()


def test_vllm_environment_licence_scan_lets_through_only_its_named_nonfree_parts(world, monkeypatch, tmp_path):  # noqa: F811
    from harness.runtime import licences

    r = catalogue.runtime("vllm")
    r = r.__class__(**{**r.__dict__, "nonfree": ("nvidia_", "cuda_")})
    monkeypatch.setattr(licences, "scan", lambda home: [
        "nvidia_cublas-13.1.dist-info declares the licence LicenseRef-NVIDIA, which is outside the declared policy",
        "lib/python3.12/site-packages/nvidia/cublas/lib/libcublas.so is a native library outside the declared policy",
        "cuda_bindings-13.5.0.dist-info declares the licence none, which is outside the declared policy",
        "some_gpl_tool-1.0.dist-info declares the licence GPL-3.0-only, which is outside the declared policy"])
    assert install.licence_problems(r, tmp_path) == [
        "some_gpl_tool-1.0.dist-info declares the licence GPL-3.0-only, which is outside the declared policy"]
