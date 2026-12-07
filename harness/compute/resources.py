# harness/compute/resources.py
# Purpose: Presents this PC and the machines added to Haskap (harness.machines) as
#   credential-free compute resources.
# Used by: harness.machines.{fit,join}, harness.haskap_agents.machines_view,
#   harness.local_llm.hardware, harness.ui.{machines_routes,entries_routes}.

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from harness.machines import capabilities as here_caps
from harness.machines import registry

from . import settings
from .models import Limits


def _memory_mb() -> int:
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 * 1024))
    except (OSError, ValueError):
        return 0


def _limits(value: Limits | Mapping[str, Any] | None) -> dict[str, int]:
    return (settings.defaults() if value is None else Limits.from_envelope(value)).record()


def local_resource(limits: Limits | Mapping[str, Any] | None = None, *,
                   capabilities: Sequence[str] | None = None) -> dict[str, Any]:
    caps = sorted(here_caps.local_capabilities() if capabilities is None else set(capabilities))
    return {"id": "local", "name": "This PC", "label": "This PC", "kind": "local",
            "default": True, "state": "ready", "reachable": True, "detail": "Ready.",
            "capabilities": caps, "cpus": os.cpu_count() or 1, "memory_mb": _memory_mb(),
            "gpu": "none", "gpu_present": False, "limits": _limits(limits)}


def _gpu(value: Any) -> tuple[Any, bool | None]:
    if isinstance(value, Mapping):
        present = bool(value.get("present", value.get("count", 0)))
        return ("none" if not present else value.get("name") or "available"), present
    if value in (None, "", "unknown"):
        return "unknown", None
    if value in (False, "none"):
        return "none", False
    return value, True


def machine_resource(m: Mapping[str, Any], *,
                     limits: Limits | Mapping[str, Any] | None = None) -> dict[str, Any]:
    facts = m.get("facts") if isinstance(m.get("facts"), Mapping) else {}
    gpu, gpu_present = _gpu(facts.get("gpu"))
    state = str(m.get("state") or "unchecked")
    label = str(m.get("label") or m.get("id") or "Machine")
    ssh = m.get("ssh") if isinstance(m.get("ssh"), Mapping) else {}
    return {"id": str(m.get("id") or ""), "name": label, "label": label, "kind": "machine",
            "default": False, "state": state, "reachable": state == "ready",
            "detail": str(m.get("detail") or ""),
            "address": f"{ssh.get('user', '')}@{ssh.get('host', '')}" if ssh else "",
            "port": ssh.get("port"),
            # (A machine reached by SSH alone runs each step in its bubblewrap sandbox there.)
            "capabilities": ["bubblewrap"] if m.get("kind") == "ssh" else ["incus"],
            "machine_kind": "ssh" if m.get("kind") == "ssh" else "incus",
            "cpus": facts.get("cpus"), "memory_mb": facts.get("memory_mb"),
            "os": facts.get("os") or "", "checked": m.get("checked"),
            "gpu": gpu, "gpu_present": gpu_present, "limits": _limits(limits),
            **share_of(facts)}


# Returns: What a machine's facts say beyond its CPUs, memory and GPU (harness.machines
#   .inventory): its architecture, the GPU's memory, its disk (in all, and free), and Haskap's
#   share of it: the "haskap" project's limits ("share": None for no limit), their use now
#   ("used") and what is free of them ("free").
def share_of(facts: Mapping[str, Any]) -> dict[str, Any]:
    g = facts.get("gpu") if isinstance(facts.get("gpu"), Mapping) else {}
    share = dict(facts.get("share") or {}) if isinstance(facts.get("share"), Mapping) else {}
    used = dict(facts.get("used") or {}) if isinstance(facts.get("used"), Mapping) else {}
    free = {k: max(int(v) - int(used.get(k) or 0), 0) for k, v in share.items()
            if v is not None and used.get(k) is not None}
    return {"arch": str(facts.get("arch") or ""), "platform": str(facts.get("platform") or ""),
            "gpu_memory_mb": g.get("memory_mb"), "gpu_count": g.get("count"),
            "disk_mb": facts.get("disk_mb"), "disk_free_mb": facts.get("disk_free_mb"),
            "share": share, "used": used, "free": free,
            "resources_read": facts.get("resources_read")}


def list_resources(limits: Limits | Mapping[str, Any] | None = None, *,
                   hosts: Sequence[Mapping[str, Any]] | None = None,
                   local_capabilities: Sequence[str] | None = None) -> list[dict[str, Any]]:
    saved = registry.load() if hosts is None else hosts
    return [local_resource(limits, capabilities=local_capabilities),
            *(machine_resource(m, limits=limits) for m in saved)]


def find_saved(name: str, *, hosts: Sequence[Mapping[str, Any]] | None = None) -> Mapping[str, Any] | None:
    wanted = name.casefold()
    for m in registry.load() if hosts is None else hosts:
        if wanted in (str(m.get("id", "")).casefold(), str(m.get("label", "")).casefold()):
            return m
    return None


def check_now(name: str, needs: Sequence[str] = (), *,
              limits: Limits | Mapping[str, Any] | None = None,
              hosts: Sequence[Mapping[str, Any]] | None = None, checker=None) -> dict[str, Any]:
    if name.casefold() in ("local", "this pc", registry.LOCAL_ID):
        return local_resource(limits)
    m = find_saved(name, hosts=hosts)
    if m is None:
        raise ValueError(f"no machine named {name!r}")
    if checker is None:
        from harness.machines import join

        checker = join.check
    return machine_resource(checker(str(m["id"])), limits=limits)
