# tests/entries/test_gpu_nvidia.py
# Purpose: Checks, on fake /dev, /proc and /sys trees (no NVIDIA GPU needed), what an entry's
#   jail is given for an NVIDIA GPU: every NVIDIA device node (nvidia0..., nvidiactl,
#   nvidia-uvm, nvidia-uvm-tools, nvidia-modeset, nvidia-caps) bound with --dev-bind, each
#   NVIDIA GPU's PCI device folder in /sys read-only (once, not when a DRM card already gives
#   it), /dev/nvidia-uvm made first by the driver's nvidia-modprobe when it is missing (as CUDA
#   does on its first use, which a jail cannot), and nothing more for another GPU; and the
#   bubblewrap command line those arguments make.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import functools
import os
import shutil
import sys
from pathlib import Path

import pytest

from harness.entries import broker, manifest
from harness.runtime import gpu, jail
from tests.entries.test_manifest_and_registry import _m

BDF = "0000:01:00.0"

# Linux's NVIDIA device nodes, /proc and /sys, given to a bubblewrap jail; a PCI device's folder
# is named like 0000:01:00.0, a name Windows does not allow.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="Linux's NVIDIA device nodes and /sys PCI folders "
                                       "(named like 0000:01:00.0, a name Windows does not "
                                       "allow), given to a bubblewrap jail")


# Returns: (dev, proc, sys) under ``tmp`` as a computer with one NVIDIA GPU (driver loaded,
#   no nvidia-drm, so no DRM node for it) shows them; /dev/nvidia-uvm only with ``uvm``.
def _nvidia_tree(tmp: Path, uvm: bool = True) -> tuple[Path, Path, Path]:
    dev, proc, sys_ = tmp / "dev", tmp / "proc", tmp / "sys"
    dev.mkdir()
    for name in ("nvidia0", "nvidiactl", "nvidia-modeset", "null",
                 *(("nvidia-uvm", "nvidia-uvm-tools") if uvm else ())):
        (dev / name).touch()
    (dev / "nvidia-caps").mkdir()
    (dev / "nvidia-caps" / "nvidia-cap1").touch()
    pci = sys_ / "devices" / "pci0000:00" / "0000:00:01.0" / BDF
    pci.mkdir(parents=True)
    (sys_ / "dev" / "char").mkdir(parents=True)
    (sys_ / "bus" / "pci" / "devices").mkdir(parents=True)
    (sys_ / "bus" / "pci" / "devices" / BDF).symlink_to(pci)
    (proc / "driver" / "nvidia" / "gpus" / BDF).mkdir(parents=True)
    return dev, proc, sys_


def _pci(sys_: Path) -> Path:
    return sys_ / "devices" / "pci0000:00" / "0000:00:01.0" / BDF


def test_every_nvidia_node_and_the_gpus_pci_folder_are_given(tmp_path):
    dev, proc, sys_ = _nvidia_tree(tmp_path)
    found = gpu.devices(dev, sys_)
    assert found.nodes == (dev / "nvidia0", dev / "nvidiactl", dev / "nvidia-uvm",
                           dev / "nvidia-uvm-tools", dev / "nvidia-modeset", dev / "nvidia-caps")
    again, more = broker._nvidia(found, dev=dev, proc=proc, sys_root=sys_, modprobe=())
    assert again is found
    assert more == [("--ro-bind", str(_pci(sys_)), str(_pci(sys_)))]


def test_the_broker_binds_them_for_an_entry_that_takes_the_gpu(tmp_path, monkeypatch):
    dev, proc, sys_ = _nvidia_tree(tmp_path)
    found = gpu.devices(dev, sys_)
    monkeypatch.setattr(gpu, "devices", lambda: found)
    monkeypatch.setattr(broker, "_nvidia", functools.partial(
        broker._nvidia, dev=dev, proc=proc, sys_root=sys_, modprobe=()))
    m = manifest.EntryManifest.model_validate(_m(compute={"gpu": "optional"}))
    got = broker._gpu_mounts(m)
    for node in ("nvidia0", "nvidiactl", "nvidia-uvm", "nvidia-uvm-tools", "nvidia-modeset",
                 "nvidia-caps"):
        assert ("--dev-bind", str(dev / node), str(dev / node)) in got
    assert ("--dev-bind", str(dev / "null"), str(dev / "null")) not in got
    assert ("--ro-bind", str(sys_ / "dev" / "char"), str(sys_ / "dev" / "char")) in got
    assert got[-1] == ("--ro-bind", str(_pci(sys_)), str(_pci(sys_)))
    # An entry that does not take the GPU is given none of it.
    assert broker._gpu_mounts(manifest.EntryManifest.model_validate(_m())) == []


@pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap is not installed")
def test_the_jails_command_line_carries_them_after_its_own_dev(tmp_path, monkeypatch):
    dev, proc, sys_ = _nvidia_tree(tmp_path)
    found = gpu.devices(dev, sys_)
    monkeypatch.setattr(gpu, "devices", lambda: found)
    monkeypatch.setattr(broker, "_nvidia", functools.partial(
        broker._nvidia, dev=dev, proc=proc, sys_root=sys_, modprobe=()))
    m = manifest.EntryManifest.model_validate(_m(compute={"gpu": "required"}))
    layout = jail.JailSpec(chdir=tmp_path, mounts=tuple(broker._gpu_mounts(m)))
    cmd = jail.argv(layout, ["/bin/true"], missing=RuntimeError("no bwrap"))
    i = cmd.index("--dev")
    assert cmd[i + 1] == "/dev"
    j = cmd.index(str(dev / "nvidiactl"))
    assert cmd[j - 1] == "--dev-bind" and cmd[j + 1] == str(dev / "nvidiactl") and j > i
    assert str(_pci(sys_)) in cmd


def test_a_missing_uvm_node_is_made_by_the_drivers_nvidia_modprobe_first(tmp_path):
    dev, proc, sys_ = _nvidia_tree(tmp_path, uvm=False)
    log = tmp_path / "modprobe.log"
    # Stands in for the setuid nvidia-modprobe: makes the nodes its -u -c=0 makes.
    helper = tmp_path / "nvidia-modprobe"
    helper.write_text(f'#!/bin/sh\necho "$@" > {log}\n'
                      f': > {dev}/nvidia-uvm\n: > {dev}/nvidia-uvm-tools\n', encoding="utf-8")
    helper.chmod(0o755)
    found = gpu.devices(dev, sys_)
    assert dev / "nvidia-uvm" not in found.nodes
    again, _more = broker._nvidia(found, dev=dev, proc=proc, sys_root=sys_,
                                  modprobe=(str(tmp_path / "absent"), str(helper)),
                                  reprobe=lambda: gpu.devices(dev, sys_))
    assert log.read_text(encoding="utf-8").split() == ["-u", "-c=0"]
    assert dev / "nvidia-uvm" in again.nodes and dev / "nvidia-uvm-tools" in again.nodes


def test_without_nvidia_modprobe_the_nodes_found_are_given_as_they_are(tmp_path):
    dev, proc, sys_ = _nvidia_tree(tmp_path, uvm=False)
    found = gpu.devices(dev, sys_)
    again, more = broker._nvidia(found, dev=dev, proc=proc, sys_root=sys_,
                                 modprobe=(str(tmp_path / "absent"),))
    assert again is found and len(more) == 1


def test_a_pci_folder_a_drm_card_gives_already_is_not_bound_again(tmp_path):
    dev, proc, sys_ = _nvidia_tree(tmp_path)
    found = gpu.devices(dev, sys_)
    given = gpu.Devices(nodes=found.nodes, sys=(*found.sys, _pci(sys_)))
    assert broker._nvidia(given, dev=dev, proc=proc, sys_root=sys_, modprobe=())[1] == []


def test_another_gpu_gets_nothing_more_and_nothing_is_run(tmp_path):
    dev, proc, sys_ = _nvidia_tree(tmp_path, uvm=False)
    called = tmp_path / "called"
    helper = tmp_path / "nvidia-modprobe"
    helper.write_text(f"#!/bin/sh\n: > {called}\n", encoding="utf-8")
    helper.chmod(0o755)
    drm = gpu.Devices(nodes=(dev / "dri",), sys=(sys_ / "class" / "drm",))
    assert broker._nvidia(drm, dev=dev, proc=proc, sys_root=sys_,
                          modprobe=(str(helper),)) == (drm, [])
    assert not called.exists()
    assert os.access(helper, os.X_OK)
