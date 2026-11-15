# harness/runtime/gpu.py
# Purpose: This computer's GPU as an entry's jail sees it: the GPU device nodes this user
#   may open (DRM render and card nodes, AMD's compute node, NVIDIA's nodes) and the
#   read-only parts of /sys their drivers look themselves up in, as bubblewrap arguments.
#   Nothing else of /dev or /sys is shown.
# Used by: harness.entries.broker (an entry whose manifest asks for the GPU),
#   harness.entries.needs (whether the "gpu" need is available here), tests/entries.
#
# Rootless: the nodes are bound with --dev-bind as they are; the kernel still checks this
# user's own access to each (its video and render groups, or the seat's ACL), so a node
# this user cannot open is never shown.

from __future__ import annotations

import glob
import os
from dataclasses import dataclass
from pathlib import Path

# The device nodes a GPU is used through, by glob under /dev. A directory is bound whole.
DEVICE_GLOBS = (
    "dri",                 # DRM: card* (display) and renderD* (rendering, compute) nodes
    "kfd",                 # AMD ROCm compute
    "nvidia[0-9]*",        # NVIDIA: one per GPU
    "nvidiactl", "nvidia-uvm", "nvidia-uvm-tools", "nvidia-modeset",
    "nvidia-caps",         # NVIDIA MIG capabilities (a directory)
)
# The parts of /sys a GPU's user-space driver reads (read-only): char device links, the DRM
# and KFD classes and the KFD topology. Each GPU's own PCI device folder is added beside.
SYS_PATHS = ("dev/char", "class/drm", "class/kfd", "devices/virtual/kfd")


# The GPU devices found here: ``nodes`` (bound with --dev-bind) and ``sys`` (read-only).
@dataclass(frozen=True)
class Devices:
    nodes: tuple[Path, ...] = ()
    sys: tuple[Path, ...] = ()

    # Returns: The bubblewrap argument groups showing these devices in a jail (empty
    #   when there are none).
    def mounts(self) -> tuple[tuple[str, ...], ...]:
        return (tuple(("--dev-bind", str(n), str(n)) for n in self.nodes)
                + tuple(("--ro-bind", str(s), str(s)) for s in self.sys))

    # Returns: What these devices are, for a person ("" when none).
    def describe(self) -> str:
        return ", ".join(str(n) for n in self.nodes)


# Returns: Whether this user may open ``node`` for reading and writing (a directory: any
#   node in it).
def _usable(node: Path) -> bool:
    if node.is_dir():
        return any(_usable(c) for c in node.iterdir() if not c.is_dir())
    return os.access(node, os.R_OK | os.W_OK)


# Returns: The GPU device nodes this user may use and the /sys paths their drivers read,
#   found under ``dev`` and ``sys`` (the real /dev and /sys unless a test gives others).
def devices(dev: Path = Path("/dev"), sys: Path = Path("/sys")) -> Devices:
    nodes: list[Path] = []
    for pattern in DEVICE_GLOBS:
        for found in sorted(glob.glob(str(dev / pattern))):
            p = Path(found)
            if p.exists() and _usable(p):
                nodes.append(p)
    if not nodes:
        return Devices()
    paths = [sys / s for s in SYS_PATHS if (sys / s).exists()]
    # Each DRM node's PCI device folder (where /sys/dev/char's links lead), once each; a
    # connector (card1-eDP-1) is inside its card's folder already.
    for link in sorted(glob.glob(str(sys / "class" / "drm" / "*" / "device"))):
        if "-" in Path(link).parent.name:
            continue
        real = Path(os.path.realpath(link))
        if real.is_dir() and real not in paths and str(real).startswith(str(sys) + "/"):
            paths.append(real)
    return Devices(nodes=tuple(nodes), sys=tuple(paths))


# Returns: Why a jail cannot be given a GPU here, or "" when it can.
def problem(found: Devices | None = None) -> str:
    found = devices() if found is None else found
    if not found.nodes:
        return ("needs a GPU, and this computer has no GPU device this user may use "
                "(no /dev/dri render node, /dev/kfd or /dev/nvidia* it can open)")
    return ""
