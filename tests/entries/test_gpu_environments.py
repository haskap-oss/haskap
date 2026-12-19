# tests/entries/test_gpu_environments.py
# Purpose: Checks an entry's GPU environments (install.environments with gpu: nvidia) without a
#   GPU or a download: they are part of its pin, found only where this computer has an NVIDIA
#   GPU (its /dev/nvidiactl and a /dev/nvidiaN), never built with the rest of its installation,
#   built later into envs/<name> of the installation at a partial folder of the same depth,
#   marked with their pin and renamed whole (a layer's path to the main environment holding),
#   kept when there as pinned, and not used when their pin moved. uv is a stand-in that makes
#   the folders a venv has and records each command.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

from harness.entries import install, manifest, registry
from harness.runtime import gpu

FAKE_UV = """#!/bin/sh
echo "$@" >> "{log}"
if [ "$1" = venv ]; then
  for last; do :; done
  mkdir -p "$last/lib/python3.12/site-packages" "$last/bin"
  : > "$last/bin/python"
fi
"""


# GPU environments are CUDA layers for Linux: on Windows an NVIDIA GPU is not looked for
# (install.nvidia_here), and Kokoro TTS, the entry these use, has no Windows build.
LINUX_GPU = pytest.mark.skipif(sys.platform == "win32",
                               reason="GPU environments are Linux CUDA layers, and Kokoro TTS "
                                      "has no Windows build")


# Kokoro TTS (a layered GPU environment, "cuda") with only its wheel-only he layer beside it,
# its entries folder (the install lock) in the test's own place.
@pytest.fixture
def kokoro(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    e = registry.load_one("kokoro-onnx")
    envs = {k: v for k, v in e.manifest.install.environments.items() if k in ("he", "cuda")}
    inst = e.manifest.install.model_copy(update={"environments": envs})
    return dataclasses.replace(e, manifest=e.manifest.model_copy(update={"install": inst}))


@pytest.fixture
def fake_uv(tmp_path, monkeypatch):
    log = tmp_path / "uv.log"
    uv = tmp_path / "uv"
    uv.write_text(FAKE_UV.format(log=log), encoding="utf-8")
    uv.chmod(0o755)
    monkeypatch.setattr(install.toolchains, "uv", lambda: uv)
    return log


def _nvidia(monkeypatch, on: bool) -> None:
    nodes = ("nvidia0", "nvidiactl", "nvidia-uvm") if on else ("dri",)
    monkeypatch.setattr(gpu, "devices", lambda: gpu.Devices(
        nodes=tuple(Path("/dev") / n for n in nodes)))


def test_a_gpu_environment_is_declared_and_pinned(kokoro):
    env = kokoro.manifest.install.environments["cuda"]
    assert env.gpu == "nvidia" and env.layered
    assert install._environments_pin(kokoro)["cuda"]["gpu"] == "nvidia"
    with pytest.raises(ValueError):
        manifest.PyEnvironment(lockfile="x.lock", gpu="amd")


@LINUX_GPU
@pytest.mark.parametrize("nodes,here", [
    (("nvidia0", "nvidiactl"), True), (("nvidiactl",), False), (("nvidia0",), False),
    (("dri", "kfd"), False), ((), False)])
def test_an_nvidia_gpu_is_its_control_node_and_a_gpu_node(monkeypatch, nodes, here):
    monkeypatch.setattr(gpu, "devices", lambda: gpu.Devices(
        nodes=tuple(Path("/dev") / n for n in nodes)))
    assert install.nvidia_here() is here


@LINUX_GPU
def test_the_installation_itself_never_builds_its_gpu_environments(kokoro, fake_uv, tmp_path):
    work = tmp_path / "work"
    (work / "venv" / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    install._environments_into(kokoro, install.toolchains.uv(), work, tmp_path)
    made = sorted(p.name for p in (work / install.ENVS).iterdir())
    assert made == ["he"]
    assert "cuda.lock" not in fake_uv.read_text(encoding="utf-8")
    # Nor does the main environment find a GPU layer's packages.
    assert not list((work / "venv").rglob("_haskap_layer_cuda.pth"))


@LINUX_GPU
def test_it_is_installed_whole_and_marked_into_the_installation(kokoro, fake_uv, tmp_path,
                                                                monkeypatch):
    inst = tmp_path / "inst"
    (inst / "venv" / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    _nvidia(monkeypatch, False)
    assert install.gpu_environment(kokoro, inst, "cuda") is None
    assert not fake_uv.exists()
    _nvidia(monkeypatch, True)
    assert install.gpu_environment(kokoro, inst, "cuda", install_missing=False) is None
    got = install.gpu_environment(kokoro, inst, "cuda")
    assert got == inst / "envs" / "cuda" and not (inst / "envs" / ".cuda.partial").exists()
    assert (got / install.GPU_MARK).read_text(encoding="utf-8") == install._gpu_pin(kokoro, "cuda")
    log = fake_uv.read_text(encoding="utf-8")
    assert "--require-hashes" in log and str(kokoro.adapter_dir / "envs" / "cuda.lock") in log
    # A layer's path to the main environment, written at the partial folder, holds here.
    pth = got / "lib" / "python3.12" / "site-packages" / "_haskap_main_environment.pth"
    assert (pth.parent / pth.read_text(encoding="utf-8").strip()).resolve() == \
        (inst / "venv" / "lib" / "python3.12" / "site-packages").resolve()
    # Once there it is kept, never built again.
    size = len(log)
    assert install.gpu_environment(kokoro, inst, "cuda") == got
    assert len(fake_uv.read_text(encoding="utf-8")) == size


def test_one_of_another_pin_or_unmarked_is_not_used(kokoro, tmp_path, monkeypatch):
    _nvidia(monkeypatch, True)
    where = tmp_path / "inst" / "envs" / "cuda"
    where.mkdir(parents=True)
    assert install.gpu_environment(kokoro, tmp_path / "inst", "cuda",
                                   install_missing=False) is None
    (where / install.GPU_MARK).write_text(json.dumps({"other": 1}), encoding="utf-8")
    assert install.gpu_environment_ready(kokoro, tmp_path / "inst", "cuda") is None
    (where / install.GPU_MARK).unlink()
    os.symlink(tmp_path / "elsewhere", where / install.GPU_MARK)
    assert install.gpu_environment_ready(kokoro, tmp_path / "inst", "cuda") is None


def test_its_gpu_environments_are_those_for_this_platform(kokoro, monkeypatch):
    assert install.gpu_environments(kokoro) == (["cuda"] if install.platform_key() in (
        "linux-x64", "linux-arm64") else [])
    monkeypatch.setattr(install, "platform_key", lambda: "darwin-arm64")
    assert install.gpu_environments(kokoro) == []


# Its size: the GPU environments apart from the rest ("gpu"), counted into the room an install
# needs only where this computer has an NVIDIA GPU.
@LINUX_GPU
def test_its_size_shows_the_gpu_layer_apart_and_counts_it_only_with_an_nvidia_gpu(monkeypatch):
    from harness.entries import sizes

    _nvidia(monkeypatch, False)
    est = sizes.estimate("kokoro-onnx")
    assert est["gpu_bytes"] > 1e9 and est["gpu_words"].startswith("about ")
    assert est["gpu_here"] is False
    base = sizes.needed(["kokoro-onnx"])
    _nvidia(monkeypatch, True)
    assert sizes.estimate("kokoro-onnx")["gpu_here"] is True
    assert sizes.needed(["kokoro-onnx"]) - base == int(est["gpu_bytes"] * (1 + sizes.WORKING_SHARE))


@LINUX_GPU
def test_an_installed_gpu_layer_is_measured_apart(kokoro, tmp_path, monkeypatch):
    from harness.entries import sizes

    inst = tmp_path / "inst"
    (inst / "venv").mkdir(parents=True)
    (inst / "venv" / "a").write_bytes(b"x" * 10000)
    layer = inst / "envs" / "cuda"
    layer.mkdir(parents=True)
    (layer / "lib.so").write_bytes(b"y" * 50000)
    (layer / install.GPU_MARK).write_text(install._gpu_pin(kokoro, "cuda"), encoding="utf-8")
    (inst / "envs" / "he").mkdir()
    monkeypatch.setattr(install, "own_installed", lambda e: inst)
    p = sizes.parts(kokoro)
    assert p["gpu"] == [layer] and inst / "envs" / "he" in p["install"]
    assert layer not in p["install"] and inst not in p["install"]
    got = sizes.measure(kokoro)
    assert got["gpu"] >= 50000 and got["bytes"] >= got["install"] + got["gpu"]
