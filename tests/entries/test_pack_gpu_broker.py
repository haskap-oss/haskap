# tests/entries/test_pack_gpu_broker.py
# Purpose: Checks, through the real broker's command line (no sandbox started, no download), what
#   a skill pack's run is given of its GPU layer and its optional data: on a computer with an
#   NVIDIA GPU (fake /dev/nvidia* nodes) its layered GPU environment's bin first on its host's
#   PATH, before its own Python's (installed on that first run when it is not yet, with its other
#   GPU environments, which are not put on PATH), and none of
#   it without one; each of its optional data sets that is here bound read-only and named to its
#   host by pack.env "{optional:<name>}" (a variable left unset while its set is not here); and
#   an install on a computer without an NVIDIA GPU saying its GPU layers are left out.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import dataclasses
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import broker, install, manifest, registry
from harness.runtime import confine_check, gpu, host_view

# Godogen needs a virtual X display and its GPU environments are Linux's: on a Mac it runs
# in this Mac's Linux VM, and natively is refused (test_sandbox_needs). Windows has no build of
# it (its manifest names linux-x64 alone), and the command checked here is bubblewrap's.
pytestmark = [pytest.mark.skipif(sys.platform == "darwin",
                                 reason="Godogen runs in this Mac's Linux VM"),
              pytest.mark.skipif(sys.platform == "win32",
                                 reason="Godogen runs only on Linux (its manifest names "
                                        "linux-x64 alone), in a bubblewrap jail")]

BWRAP = "/usr/bin/bwrap"


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which",
                        lambda name, *a, **k: BWRAP if name == "bwrap" else real_which(name))
    monkeypatch.setattr(host_view, "runtime_args", lambda: ["--ro-bind", "/usr", "/usr"])
    monkeypatch.setattr(confine_check, "jailed", lambda argv: argv)
    # godogen (a pack with a Python of its own and a layered GPU environment, "cuda"), with an
    # optional data set of its own named by its pack.env.
    real = registry.load_one("godogen")
    data = {"weights": manifest.OptionalData.model_validate({
        "why": "Some weights.", "first_use": True,
        "files": [{"url": "https://example.org/w.bin", "sha256": "a" * 64, "size": 3,
                   "unpack": "file", "to": "w.bin"}]})}
    m = real.manifest
    m = m.model_copy(update={
        "install": m.install.model_copy(update={"optional_data": data}),
        "pack": m.pack.model_copy(update={"env": {**m.pack.env,
                                                  "HX_WEIGHTS": "{optional:weights}/w.bin"}})})
    pack = dataclasses.replace(real, manifest=m)
    inst = tmp_path / "inst"
    for d in ("venv/bin", "venv/lib/python3.12/site-packages", "rembg"):
        (inst / d).mkdir(parents=True)
    host = registry.load_one("claude-code")
    monkeypatch.setattr(registry, "get",
                        lambda i, base=None: pack if i == "godogen" else host)
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "own_installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    monkeypatch.setattr(broker, "_pack_tool_mounts", lambda req, base: (pack, [("--ro-bind", str(inst), str(inst))]))
    ptmp, ws = tmp_path / "ptmp", tmp_path / "run" / "ws"
    for d in (ptmp, ws):
        d.mkdir(parents=True)
    (ptmp / "relay.sock").touch()
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": "godogen",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {"PATH": "/usr/bin"}, "chdir": str(ws),
                    "ro": [], "rw": [str(ws)]}}

    class World:
        pass

    w = World()
    w.pack, w.inst, w.tmp = pack, inst, tmp_path
    screen = SimpleNamespace(mounts=lambda: (), env=lambda: {"DISPLAY": ":99"})
    w.command = lambda: b.command(req, display=screen)
    return w


def _gpu(monkeypatch, nvidia: bool):
    nodes = (Path("/dev/nvidia0"), Path("/dev/nvidiactl"), Path("/dev/nvidia-uvm")) \
        if nvidia else (Path("/dev/dri"),)
    monkeypatch.setattr(gpu, "devices", lambda: gpu.Devices(nodes=nodes))
    monkeypatch.setattr(broker, "_nvidia", lambda found, **_k: (found, []))


def _mark(w, name: str = "cuda") -> Path:
    layer = w.inst / "envs" / name
    (layer / "bin").mkdir(parents=True)
    (layer / install.GPU_MARK).write_text(install._gpu_pin(w.pack, name), encoding="utf-8")
    return layer


def test_on_an_nvidia_gpu_its_gpu_layer_is_first_on_its_hosts_path(world, monkeypatch):
    _gpu(monkeypatch, True)
    layer = _mark(world)
    cmd, env, _ = world.command()
    path = env["PATH"].split(":")
    assert path.index(str(layer / "bin")) < path.index(str(world.inst.resolve() / "venv" / "bin"))
    assert "/dev/nvidiactl" in cmd


def test_its_gpu_layer_is_installed_on_the_first_run_given_the_gpu(world, monkeypatch):
    _gpu(monkeypatch, True)
    made: list[str] = []

    def build(entry, where, name, *_a):
        made.append(name)
        return _mark(world, name)

    monkeypatch.setattr(install, "install_gpu_environment", build)
    _cmd, env, _ = world.command()
    # Every GPU environment of it is installed but its godogen_assets parts, which wait for
    # godogen_assets (with_data: not fetched here); only its layer (cuda) goes on PATH, those
    # parts being bound in its checkout once they are installed.
    assert made == ["cuda"]
    assert str(world.inst / "envs" / "cuda" / "bin") in env["PATH"]
    assert "assets-image" not in env["PATH"]


def test_a_gpu_layer_that_cannot_be_installed_leaves_its_cpu_python(world, monkeypatch):
    _gpu(monkeypatch, True)

    def refuse(*_a, **_k):
        raise install.InstallError("no download in a test")

    monkeypatch.setattr(install, "install_gpu_environment", refuse)
    _cmd, env, _ = world.command()
    assert "envs/cuda" not in env["PATH"] and "venv/bin" in env["PATH"]


def test_without_an_nvidia_gpu_its_gpu_layer_is_neither_installed_nor_used(world,
                                                                          monkeypatch):
    _gpu(monkeypatch, False)
    _mark(world)
    monkeypatch.setattr(install, "install_gpu_environment",
                        lambda *_a, **_k: pytest.fail("installed without an NVIDIA GPU"))
    _cmd, env, _ = world.command()
    assert "envs/cuda" not in env["PATH"]


def test_its_optional_set_here_is_bound_and_named_and_one_not_here_is_not(world,
                                                                         monkeypatch):
    _gpu(monkeypatch, False)
    cmd, env, _ = world.command()
    assert "HX_WEIGHTS" not in env
    where = install.optional_dir(world.pack, "weights")
    where.mkdir(parents=True)
    (where / "w.bin").write_bytes(b"abc")
    (where / install.OPTIONAL_MARK).write_text("x\n", encoding="utf-8")
    cmd, env, _ = world.command()
    assert env["HX_WEIGHTS"] == str(where.resolve() / "w.bin")
    i = [n for n, a in enumerate(cmd) if a == str(where.resolve())]
    assert i and cmd[i[0] - 1] == "--ro-bind"


def test_installing_it_without_an_nvidia_gpu_says_its_gpu_layers_are_left_out(world,
                                                                            monkeypatch):
    _gpu(monkeypatch, False)
    monkeypatch.setattr(install, "METHODS", {**install.METHODS, "release": lambda *a, **k: "done"})
    monkeypatch.setattr(install, "installed", lambda e: None)
    monkeypatch.setattr(install, "missing_requirements", lambda e: ())
    monkeypatch.setattr(install, "mac_refusal", lambda e: "")
    monkeypatch.setattr(type(world.pack), "source_refusal", lambda self: "")
    from harness.entries import needs

    monkeypatch.setattr(needs, "install_for", lambda e: [])
    said = install.install(world.pack)
    assert "its GPU environments (assets-image, assets-mesh, assets-voice, cuda) are not " \
        "installed: this " \
        "computer has no NVIDIA GPU" \
        in said
    _gpu(monkeypatch, True)
    made: list[str] = []
    monkeypatch.setattr(install, "install_gpu_environment",
                        lambda e, where, name, *_a: made.append(name))
    said = install.install(world.pack)
    assert made == ["cuda"]
    assert "its cuda environment installed for this computer's NVIDIA GPU" in said
    # godogen_assets' parts wait for its set, on any computer.
    for name in ("assets-image", "assets-mesh", "assets-voice", "assets-lipsync",
                 "assets-motion", "assets-rig", "assets-sfx"):
        assert f"its {name} environment is installed once its godogen-assets is here" in said
