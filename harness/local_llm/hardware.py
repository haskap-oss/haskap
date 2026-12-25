# harness/local_llm/hardware.py
# Purpose: What this computer has for local models (its memory, and an NVIDIA graphics card with its memory) and, in plain words, whether a runtime suits it and whether a model fits it, before anything is downloaded.
# Used by: harness.local_llm.route (Settings, Models, Local model), harness.local_llm.install (a
#   model that does not fit is not downloaded), Settings, Machines (this PC's graphics, by name:
#   harness.ui.machine_map and machines_routes), tests/local_llm/, tests/ui/test_machine_map.py.
#
# The computer's memory is the compute probe's (harness.compute.resources, as This PC shows it).
# An NVIDIA card is seen from the PCI devices the kernel lists (vendor 0x10de, a display class),
# and its memory from nvidia-smi when that is installed (else it is said to be unknown). llama.cpp
# and Ollama run on the processor here (the sandbox gives them no graphics device), so a model
# for them fits when its memory_mb is at most FIT_SHARE of this computer's memory; vLLM needs an
# NVIDIA card, and a model for it fits when its gpu_mb fits the card's memory and its memory_mb
# the computer's. The probe is kept for PROBE_SECONDS.

from __future__ import annotations

import contextlib
import functools
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from harness.runtime.run_env import subprocess_env

# The share of this computer's memory a model's server may need and still be said to fit (the
# rest is left for the system, Haskap and the person's own programs).
FIT_SHARE = 0.75
# The least and the most memory for conversations a local server keeps (MB).
KEPT_LEAST_MB, KEPT_MOST_MB = 256, 4096
PROBE_SECONDS = 60.0
_PCI = Path("/sys/bus/pci/devices")
_NVIDIA = "0x10de"
# What an NVIDIA card is called when nvidia-smi does not name it.
UNNAMED = "an NVIDIA graphics card"


# What this computer has: its memory (MB), whether it has an NVIDIA card, its name and its
# memory (MB, 0 when unknown).
@dataclass(frozen=True)
class Machine:
    memory_mb: int
    nvidia: bool = False
    gpu_name: str = ""
    gpu_mb: int = 0


_CACHE: dict = {}
_LOCK = threading.Lock()


# Returns: Whether the kernel lists an NVIDIA display device (pci_root, for tests).
def _nvidia_listed(pci_root: Path = _PCI) -> bool:
    try:
        for dev in pci_root.iterdir():
            try:
                vendor = (dev / "vendor").read_text(encoding="utf-8").strip().lower()
                klass = (dev / "class").read_text(encoding="utf-8").strip().lower()
            except OSError:
                continue
            if vendor == _NVIDIA and klass.startswith("0x03"):
                return True
    except OSError:
        return False
    return False


# Returns: (the first NVIDIA card's name, its memory in MB) from nvidia-smi, or ("", 0) when it
#   is not installed or cannot say.
def _nvidia_smi() -> tuple[str, int]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return "", 0
    try:
        out = subprocess.run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False,
                             env=subprocess_env(harness_tools=False)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "", 0
    first = (out.strip().splitlines() or [""])[0]
    name, _, mb = first.rpartition(",")
    try:
        return name.strip(), int(float(mb.strip()))
    except ValueError:
        return "", 0


# Returns: This computer's Machine, probed at most once per PROBE_SECONDS.
def probe() -> Machine:
    from harness.compute import resources

    with _LOCK:
        got = _CACHE.get("machine")
        if got is not None and time.monotonic() - got[0] < PROBE_SECONDS:
            return got[1]
    nvidia = _nvidia_listed()
    name, mb = _nvidia_smi() if nvidia else ("", 0)
    machine = Machine(memory_mb=resources._memory_mb(), nvidia=nvidia,
                      gpu_name=name or (UNNAMED if nvidia else ""), gpu_mb=mb)
    with _LOCK:
        _CACHE["machine"] = (time.monotonic(), machine)
    return machine


# The makers of graphics other than NVIDIA's (whose own program names its cards), by PCI id.
GRAPHICS = {"1002": "AMD", "8086": "Intel"}


# Returns: This PC's AMD or Intel graphics on Linux as (name, memory in MB or 0), as the system
#   (``cards``) and its list of PCI names (``names``) say it; ("", 0) when there are none.
@functools.cache
def _other_graphics(cards: Path = Path("/sys/class/drm"), names: Path = Path("/usr/share/misc/pci.ids")) -> tuple[str, int]:
    for card in sorted(cards.glob("card[0-9]/device")):
        try:
            vendor, device = ((card / f).read_text(encoding="ascii").strip()[2:] for f in ("vendor", "device"))
        except (OSError, UnicodeError):
            continue
        if vendor not in GRAPHICS:
            continue
        mb, name = 0, ""
        with contextlib.suppress(OSError, ValueError):
            mb = int((card / "mem_info_vram_total").read_text(encoding="ascii")) >> 20
        with contextlib.suppress(OSError):
            found = re.search(rf"^{vendor}  .*\n(?:[\t#].*\n)*?\t{device}  (.+)$",
                              names.read_text(encoding="utf-8", errors="replace"), re.MULTILINE)
            # ("Navi 31 [Radeon RX 7900 XTX]": the name it is sold by, unless there are several.)
            sold = re.search(r"\[([^\]/]+)\]", found[1]) if found else None
            name = sold[1] if sold else found[1].split("[")[0].strip() if found else ""
        return f"{GRAPHICS[vendor]} {name}".strip(), mb
    return "", 0


# Returns: This PC's graphics as (name, memory in MB, 0 when unknown), the one place its map and its line in
#   Settings, Machines have them from; ("", 0) when none are known.
def graphics() -> tuple[str, int]:
    here = probe()
    if here.nvidia:
        return "NVIDIA" if here.gpu_name == UNNAMED else here.gpu_name, here.gpu_mb
    return _other_graphics()


# Returns: A size in megabytes as the person reads it ("2 GB", "800 MB").
def gb(mb: int) -> str:
    if mb >= 1024:
        v = mb / 1024
        return f"{v:.0f} GB" if v >= 10 or v == int(v) else f"{v:.1f} GB"
    return f"{mb} MB"


# Returns: (whether runtime r suits this computer, one plain line saying why).
def suits(r, machine: Machine | None = None) -> tuple[bool, str]:
    machine = probe() if machine is None else machine
    if r.unavailable:
        return False, f"Not available here: {r.unavailable}."
    if r.needs == "nvidia":
        if not machine.nvidia:
            return False, "Not suitable here: this computer has no NVIDIA graphics card."
        return True, f"Suits this computer: it has {machine.gpu_name}."
    return True, "Suits this computer: it runs on the processor."


# Returns: The memory (MB) llama.cpp may keep conversations it is not answering in, beside what model
#   ``m`` needs: agents at work at the same time take turns on it, and one whose conversation was
#   dropped has it read again from the start. What this computer can spare, within bounds.
def kept_mb(m, machine: Machine | None = None) -> int:
    have = (machine or probe()).memory_mb
    return int(min(KEPT_MOST_MB, max(KEPT_LEAST_MB, have * FIT_SHARE - m.memory_mb)))


# Returns: (whether model m fits this computer, one plain line saying why), for its runtime.
def fits(m, machine: Machine | None = None) -> tuple[bool, str]:
    machine = probe() if machine is None else machine
    have = machine.memory_mb
    if m.runtime == "vllm":
        if not machine.nvidia:
            return False, "Does not fit: it needs an NVIDIA graphics card."
        if machine.gpu_mb and m.gpu_mb > machine.gpu_mb:
            return False, (f"Too big for this computer: it needs {gb(m.gpu_mb)} of graphics "
                           f"memory and the card has {gb(machine.gpu_mb)}.")
        if have and m.memory_mb > have * FIT_SHARE:
            return False, (f"Too big for this computer: it needs {gb(m.memory_mb)} of memory and "
                           f"this computer has {gb(have)}.")
        card = (f"{gb(m.gpu_mb)} of the card's {gb(machine.gpu_mb)}" if machine.gpu_mb
                else f"{gb(m.gpu_mb)} of graphics memory (the card's could not be read)")
        return True, f"Fits this computer: it needs {card}."
    if not have:
        return True, f"Needs about {gb(m.memory_mb)} of memory (this computer's could not be read)."
    if m.memory_mb > have * FIT_SHARE:
        return False, (f"Too big for this computer: it needs about {gb(m.memory_mb)} of memory "
                       f"and this computer has {gb(have)}.")
    return True, f"Fits this computer: it needs about {gb(m.memory_mb)} of its {gb(have)} memory."
