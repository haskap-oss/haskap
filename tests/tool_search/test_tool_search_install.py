# tests/tool_search/test_tool_search_install.py
# Purpose: Checks tool search's pins and installer: the model pinned at a revision with every file's size and sha256, the runtime's wheels by sha256, downloads refused when they differ, the licence check, setup's component, and the confined worker's protocol.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Downloads are tried against file:// URLs in this test's folder; nothing is fetched from the
# network. The test marked `installed` starts the real installed model, where it exists.

from __future__ import annotations

import json
import re

import pytest

from harness import install as setup
from harness.entries import areas
from harness.paths import harness_root
from harness.runtime import toolchain_install
from harness.runtime.toolchain_install import InstallError
from harness.tool_search import driver, install, runtime

INSTALLED = runtime.find()
installed = pytest.mark.skipif(INSTALLED is None, reason="tool search is not installed here "
                                                         "(./setup.sh install tool-search)")


# The section pins the model's revision, every file by size and sha256, its licence file and its
# query instruction; the model is free (Apache-2.0, main); setup installs it by name and lists
# it as an optional component (so --required-only leaves it out).
def test_tool_search_is_pinned_and_installable():
    decl = runtime.declared()
    model = decl["model"]
    assert re.fullmatch(r"[0-9a-f]{40}", model["revision"])
    assert model["source"] == "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B"
    assert model["licence"] == "Apache-2.0" and areas.is_free(model["licence"])
    assert model["query_prompt"].startswith("Instruct: ") and model["query_prompt"].endswith(
        "\nQuery:")
    files = install.wanted(decl)
    assert [f[0] for f in files] == [model["files"][p]["path"] for p in runtime.PARTS] + [
        "LICENSE"]
    for rel, url, size, sha256 in files[:-1]:
        assert url == f"{model['source']}/resolve/{model['revision']}/{rel}"
        assert size > 0 and re.fullmatch(r"[0-9a-f]{64}", sha256)
    assert files[-1][1].startswith("https://huggingface.co/Qwen/Qwen3-0.6B-Base/resolve/")
    assert toolchain_install.INSTALLERS["tool-search"] is toolchain_install.install_tool_search
    assert "tool-search" in setup.INSTALLABLE
    c = next(c for c in setup.components() if c.id == "tool-search")
    from harness.runtime import toolchains

    if toolchains.unavailable(decl):
        # Where the pins give no build (an Intel or Apple silicon Mac), keyword matching.
        assert not c.required and not c.installable
    else:
        assert not c.required and c.installable and c.state in ("ready", "missing")


# Every requirement of the runtime's lock is pinned with a sha256: torch from PyTorch's CPU
# index for both Linux machines, the rest by exact version.
def test_the_runtime_lock_pins_every_wheel_by_hash():
    text = (harness_root() / runtime.declared()["requirements"]).read_text(encoding="utf-8")
    reqs: list[str] = []
    for line in text.splitlines():
        if line.startswith("    "):
            reqs[-1] += " " + line.strip()
        elif line.strip() and not line.startswith("#"):
            reqs.append(line.strip())
    names = set()
    for r in reqs:
        assert "--hash=sha256:" in r, r
        head = r.split()[0]
        names.add(head.split("==")[0])
        if head == "torch":
            assert "download-r2.pytorch.org/whl/cpu/torch-2.15.0%2Bcpu-cp312" in r
        else:
            assert re.fullmatch(r"[a-z0-9-]+==[\w.]+", head), head
    assert {"torch", "tokenizers", "safetensors", "typing-extensions", "sympy"} <= names
    assert not names & {"transformers", "huggingface-hub", "nvidia-cublas-cu12"}


# Earlier pins' folders (each its own PyTorch and model) go once the declared one is installed;
# until then they stay, and so does anything Haskap did not install (no marker) or a process runs
# from.
def test_earlier_tool_search_folders_are_removed_once_the_declared_one_is_installed(
        tmp_path, monkeypatch):
    from harness.runtime import toolchains

    if toolchains.unavailable(runtime.declared()):
        pytest.skip("tool search uses keyword matching on this computer: nothing to prune")

    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path))
    old = tmp_path / (runtime.PREFIX + "0" * 12)
    (old / runtime.ENGINE).mkdir(parents=True)
    (old / toolchains.MARKER).write_text("0" * 64 + "\n", encoding="utf-8")
    unmarked = tmp_path / (runtime.PREFIX + "1" * 12)
    unmarked.mkdir()
    named = tmp_path / (runtime.PREFIX + "backup")
    named.mkdir()
    (named / toolchains.MARKER).write_text("x\n", encoding="utf-8")
    assert runtime.superseded() == [] and install._pruned() == "" and old.is_dir()
    now = runtime.home_dir()
    (now / runtime.ENGINE).mkdir(parents=True)
    (now / toolchains.MARKER).write_text(runtime.digest() + "\n", encoding="utf-8")
    assert runtime.superseded() == [old]
    with monkeypatch.context() as m:
        m.setattr(toolchains, "running_from", lambda home: [7])
        assert install._pruned() == "" and old.is_dir()
    assert install._pruned() == f"; removed the earlier folder {old.name}"
    assert not old.exists() and now.is_dir() and unmarked.is_dir() and named.is_dir()


# A section missing a file's digest, or the licence file, is refused before anything is
# downloaded.
def test_an_incomplete_pin_is_refused():
    decl = runtime.declared()
    decl["model"]["files"]["weights"].pop("sha256")
    with pytest.raises(InstallError, match="does not pin every model file"):
        install.wanted(decl)
    decl = runtime.declared()
    decl["model"]["licence_file"].pop("sha256")
    with pytest.raises(InstallError, match="licence file"):
        install.wanted(decl)


# A download is kept only when it has the pinned size and sha256; otherwise it is removed and
# the install refused.
def test_a_file_that_is_not_the_pinned_one_is_refused(tmp_path):
    from harness.voice.install import fetch

    src = tmp_path / "model.safetensors"
    src.write_bytes(b"not the weights")
    dest = tmp_path / "got"
    with pytest.raises(InstallError, match="is not the pinned file"):
        fetch(src.as_uri(), dest, 15, "0" * 64)
    assert not dest.exists()
    import hashlib

    fetch(src.as_uri(), dest, 15, hashlib.sha256(b"not the weights").hexdigest())
    assert dest.read_bytes() == b"not the weights"


# The licence scan passes a distribution whose only objections are licences areas.py lists as
# free (PyTorch's BSL-1.0 and LLVM exception), and keeps every other objection.
def test_the_licence_check_keeps_to_the_free_list(monkeypatch, tmp_path):
    from harness.runtime import licences

    monkeypatch.setattr(licences, "scan", lambda home: [
        ("torch-2.15.0+cpu.dist-info declares the licence BSL-1.0, LLVM-exception, which is "
         "outside the declared policy"),
        "x-1.dist-info declares the licence GPL-3.0-only, which is outside the declared policy",
        "y-1.dist-info declares the licence none, which is outside the declared policy",
        "lib/z.so is a native library outside the declared policy"])
    got = install.licence_problems(tmp_path)
    assert len(got) == 3 and not any("torch" in p for p in got)


# The installer's self-check reference is the reference implementation's output for the pinned
# model: unit vectors of the model's width, the query nearer the first document.
def test_the_self_check_reference_is_complete():
    check = json.loads((harness_root() / runtime.declared()["check"]).read_text(encoding="utf-8"))
    assert len(check["query_vector"]) == 1024 and len(check["document_vectors"]) == 2
    norm = sum(x * x for x in check["query_vector"]) ** 0.5
    assert abs(norm - 1) < 0.01 and 0.9 <= check["min_cosine"] < 1
    q, d0, d1 = check["query_vector"], *check["document_vectors"]
    assert sum(a * b for a, b in zip(q, d0)) > sum(a * b for a, b in zip(q, d1))


# The worker's protocol without the model: an unknown request and an embedding before the model
# loads are answered with an error, never a crash.
def test_the_driver_answers_requests_it_cannot_do():
    state: dict = {}
    assert driver.handle({"op": "embed", "texts": ["x"]}, state) == {
        "ok": False, "error": "the model is not loaded"}
    assert driver.handle({"op": "nope"}, state)["ok"] is False


# Where it is installed: the folder holds the pinned files and the licence, and the confined
# worker embeds a request; the model's vectors match the reference again.
@installed
def test_the_installed_model_runs_confined():
    from harness.tool_search import worker

    decl = runtime.declared()
    for rel, _url, size, _sha in install.wanted(decl):
        assert (INSTALLED.model / rel).stat().st_size == size
    assert (INSTALLED.model / "LICENSE").read_text(encoding="utf-8").lstrip().startswith("Apache License")
    check = json.loads((harness_root() / decl["check"]).read_text(encoding="utf-8"))
    try:
        got = install.self_check(INSTALLED, check)
    finally:
        worker.close_all()
    assert got["query_cosine"] >= check["min_cosine"] and got["nearer"]


# uv's cache for the runtime's wheels is kept in the install's own temporary folder (removed with
# it), never in the person's ~/.cache/uv.
def test_the_runtime_install_keeps_uv_cache_in_its_own_folder(tmp_path, monkeypatch):
    from types import SimpleNamespace

    seen = {}

    def run(argv, **kw):
        seen.update(kw["env"])
        return SimpleNamespace(returncode=1, stdout="", stderr="error: Hash mismatch")

    monkeypatch.setattr(install.subprocess, "run", run)
    with pytest.raises(InstallError):
        install._engine(tmp_path / "uv", tmp_path / "home", tmp_path / "r.txt", tmp_path)
    assert seen["UV_CACHE_DIR"] == str(tmp_path / "uv-cache")
