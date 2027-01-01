# harness/machines/fit.py
# Purpose: Whether a step fits on a machine, and why not in plain words. A step's needs are its
#   entry's manifest's (compute.memory_mb, compute.gpu or sandbox.needs "gpu", compute.platforms,
#   and its compute exceptions on a machine) and, only when the plan says so, what Haskap
#   inferred from the task ("needs": a GPU, its memory, disk), always shown in the plan and
#   changed there, never guessed silently. A machine's resources are what its last reading found
#   (harness.machines.inventory: its CPUs, memory, GPUs, disk and architecture, and what the
#   "haskap" project's limits allow, with their use now), so a step's instance (its memory and
#   placement.OVERHEAD_MB) is measured against Haskap's share of the machine, not only the
#   machine. What is not known yet is said, and never refuses a step by itself.
#   fit() is placement.fit; at_start() is the check a step on a machine passes before it starts
#   (harness.host.graph), with where else it could run.
# Used by: harness.machines.placement, harness.host.graph, harness.haskap_agents.{planner,tools},
#   tests/machines.

from __future__ import annotations

from dataclasses import dataclass, field

from harness.machines import inventory, registry
from harness.platform import native

# What fits where, and a plan's inferred needs checked (harness/platform/shared/native/src/machines/fit.rs).
_native = native.part("machine_fit")
# What a plan's inferred needs may name (the plan step's "needs").
INFERRED = tuple(_native.INFERRED)


# Whether a step fits on a machine: ``reasons`` it does not (each one plain sentence), and what
# is ``unknown`` of the machine yet (it does not refuse the step).
@dataclass
class Fit:
    machine: str
    label: str
    reasons: list[str] = field(default_factory=list)
    # What each reason is about, for the page to word briefly: "offline", "entry" (its adapter does
    # not run it there), "platform", "gpu", "memory", "busy" (no room now) or "disk".
    lacks: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    # The reasons that a higher limit for Haskap on that machine would answer: (key, MiB).
    raise_limit: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.reasons

    def __bool__(self) -> bool:
        return self.ok

    # Returns: The fit as the planner's tools and the run's records give it.
    def as_dict(self) -> dict:
        return {"machine": self.machine, "label": self.label, "fits": self.ok,
                "reasons": list(self.reasons), "not_known": list(self.unknown)}


# Returns: ``mb`` MiB in plain words ("8 GB", "7.5 GB").
def gb(mb) -> str:
    return _native.gb(mb)


# Returns: The plan's inferred needs ``raw`` checked: {"gpu": bool, "gpu_memory_gb": number,
#   "disk_gb": number, "why": text} with only what is given, and the problems found.
def inferred(raw) -> tuple[dict, list[str]]:
    return _native.inferred(raw)


# Returns: The needs ``inf`` (from inferred()) in words ("a GPU with at least 8 GB of memory and
#   20 GB of disk"), or "".
def inferred_words(inf: dict) -> str:
    parts = []
    if inf.get("gpu"):
        parts.append("a GPU" + (f" with at least {gb(inf['gpu_memory_gb'] * 1024)} of memory"
                                if inf.get("gpu_memory_gb") else ""))
    if inf.get("disk_gb"):
        parts.append(f"{gb(inf['disk_gb'] * 1024)} of disk")
    return " and ".join(parts)


# Returns: Why manifest ``m`` cannot take the inferred needs ``inf`` ("" when it can): a GPU for
#   an entry whose manifest gives it none (Haskap never passes a GPU it does not declare).
def inferred_problem(m, inf: dict) -> str:
    from harness.entries import needs as entry_needs

    if inf.get("gpu") and entry_needs.gpu_mode(m) == "none":
        return (f"{m.name} does not use a GPU (its manifest gives it none), so a GPU would not "
                "help it: drop needs.gpu, or choose an entry that uses one")
    return ""


# Returns: What a step of manifest ``m`` needs (with the plan's inferred needs ``inf``) on
#   ``connection`` ("" for any): {"entry", "memory_mb", "gpu" ("none", "optional",
#   "required"), "gpu_memory_mb", "disk_mb", "platforms" (() for any), "exception" (why its
#   adapter does not run it on a machine, or ""), "inferred"}.
def step_needs(m, inf: dict | None = None, connection: str = "") -> dict:
    from harness.entries import manifest as mf
    from harness.entries import needs as entry_needs

    inf = dict(inf or {})
    gpu = entry_needs.gpu_mode(m)
    if inf.get("gpu") and gpu == "optional":
        gpu = "required"
    platforms = tuple(m.platforms)
    return {"entry": m.name, "memory_mb": int(m.compute.memory_mb), "gpu": gpu,
            "gpu_memory_mb": int(inf["gpu_memory_gb"] * 1024) if inf.get("gpu_memory_gb")
            and gpu != "none" else None,
            "disk_mb": int(inf["disk_gb"] * 1024) if inf.get("disk_gb") else None,
            "platforms": () if set(mf.DEFAULT_PLATFORMS) <= set(platforms) else platforms,
            "exception": _exception(m, connection), "inferred": inf}


def _exception(m, connection: str) -> str:
    from harness.entries import support
    from harness.host import modifiers

    # An entry whose adapter does not run it on a machine at all (compute.machine) says so first:
    # adapter_refusal leaves that declared category out, as it is no gap of a connection.
    if why := support.compute_refusal(m, "machine"):
        return why
    if connection:
        try:
            return support.adapter_refusal(m, connection, "machine")
        except ValueError:
            pass
    status, why = modifiers.support(m, "machine", "")
    return "" if status == "supported" else (why or f"{m.name} does not run on a machine")


# Returns: Machine ``key`` (an id or a label; "this-pc" or "local" for this PC) as fit() reads it:
#   its record, or this PC's facts.
# Errors: registry.MachineError when no machine is named so.
def machine_of(key: str) -> dict:
    if key in (registry.LOCAL_ID, "local", "this PC"):
        return this_pc()
    return registry.get(key)


# Returns: This PC as fit() reads it (kind "local"): its CPUs, memory, GPU, platform.
def this_pc() -> dict:
    import os

    from harness.compute import resources
    from harness.runtime import gpu, toolchains

    try:
        has_gpu = not gpu.problem()
    except Exception:  # noqa: BLE001 - a GPU that cannot be probed is none here
        has_gpu = False
    return {"id": registry.LOCAL_ID, "label": "This PC", "kind": "local", "state": "ready",
            "facts": {"cpus": os.cpu_count() or 1, "memory_mb": resources._memory_mb() or None,
                      "gpu": {"present": has_gpu, "name": "this PC's GPU" if has_gpu
                              else "none"},
                      "platform": toolchains.platform_tag(),
                      "arch": inventory.short_arch(toolchains.machine())}}


# Checks step needs ``needs`` (step_needs) against ``machine`` (a machine's record, or this
# PC's from this_pc()).
# Returns: The Fit: ok, or each reason it does not fit in one plain sentence.
def fit(needs: dict, machine: dict) -> Fit:
    from harness.machines import placement

    got = _native.fit(needs, machine, placement.DEFAULT_MEMORY_MB, placement.OVERHEAD_MB)
    return Fit(machine=str(machine.get("id") or ""), **{**got, "raise_limit": dict(got["raise_limit"])})


# Returns: The Fit of ``needs`` on each machine (this PC first, then each machine added).
def fits(needs: dict) -> list[Fit]:
    out = [fit(needs, this_pc())]
    for m in registry.load():
        out.append(fit(needs, m))
    return out


# Returns: One plain sentence of what would work instead of ``but`` (a machine's id): the
#   machines that fit, this PC, or raising ``failed``'s limit for Haskap there.
def offer(needs: dict, but: str = "", failed: Fit | None = None) -> str:
    good = [f for f in fits(needs) if f.ok and f.machine != but]
    machines = [f.label for f in good if f.machine != registry.LOCAL_ID]
    here = any(f.machine == registry.LOCAL_ID for f in good)
    options = machines + (["this PC"] if here else [])
    raise_words = ""
    # (Only when a higher limit there answers every reason it does not fit.)
    if failed is not None and failed.raise_limit \
            and len(failed.raise_limit) == len(failed.reasons):
        sets = " ".join(f"limits.{k}={-(-int(v) // 1024)}GiB"
                        for k, v in failed.raise_limit.items())
        raise_words = (f"raise {failed.label}'s limit for Haskap (on {failed.label}: incus "
                       f"project set haskap {sets})")
    if options and raise_words:
        return f"It can run on {_or(options)} instead, or {raise_words}."
    if options:
        return f"It can run on {_or(options)} instead."
    if raise_words:
        return f"No other machine fits it; {raise_words}."
    return "No machine you have fits it, and neither does this PC; add a machine that does."


def _or(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


# Returns: Why the step of manifest ``m`` (with the plan's inferred needs ``inf``) cannot start
#   on machine ``key`` now, with where else it could run, in plain words; "" when it fits (what
#   is not known yet does not stop it).
def at_start(m, key: str, inf: dict | None = None, connection: str = "") -> str:
    needs = step_needs(m, inf, connection)
    resume = " Resume the run to go on, choosing where it runs."
    try:
        machine = machine_of(key)
    except registry.MachineError:
        return (f"{m.name} was not started: the machine {key!r} it was to run on is no longer "
                "one of your machines (Settings, Machines). " + offer(needs, key) + resume)
    got = fit(needs, machine)
    if got.ok:
        return ""
    return (f"{m.name} was not started on {got.label}: " + "; ".join(got.reasons) + ". "
            + offer(needs, got.machine, got) + resume)
