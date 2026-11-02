# harness/compute/resources.py
# Purpose: Presents this PC and saved SSH hosts as credential-free compute resources.
# Used by: harness.compute.{execution,routing}, UI compute integrations.

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from harness.runtime import exec_hosts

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
    caps = sorted(exec_hosts.local_capabilities() if capabilities is None else set(capabilities))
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


def saved_resource(host: Mapping[str, Any], described: Mapping[str, Any] | None = None,
                   *, limits: Limits | Mapping[str, Any] | None = None) -> dict[str, Any]:
    public = dict(described or exec_hosts.describe(dict(host)))
    last = host.get("last") if isinstance(host.get("last"), Mapping) else {}
    state = str(public.get("state") or "unchecked")
    capabilities = sorted(str(cap) for cap in public.get("capabilities", ()))
    gpu, gpu_present = _gpu(last.get("gpu", host.get("gpu")))
    if gpu_present is None and "gpu" in capabilities:
        gpu, gpu_present = "available", True
    detail = str(public.get("detail") or "")
    key_path = str(host.get("key_path") or "")
    if key_path:
        detail = detail.replace(key_path, "[private key]")
    if state == "key_unusable":
        detail = "The saved machine's private key cannot be used."
    return {"id": str(host.get("id") or public.get("id") or ""),
            "name": str(host.get("label") or public.get("label") or "Saved SSH machine"),
            "label": str(host.get("label") or public.get("label") or "Saved SSH machine"),
            "kind": "ssh", "default": False, "state": state,
            "reachable": state in ("ready", "missing", "busy"), "detail": detail,
            "capabilities": capabilities,
            "cpus": last.get("cpus", host.get("cpus")),
            "memory_mb": last.get("memory_mb", host.get("memory_mb")),
            "gpu": gpu, "gpu_present": gpu_present, "limits": _limits(limits)}


def list_resources(limits: Limits | Mapping[str, Any] | None = None, *,
                   hosts: Sequence[Mapping[str, Any]] | None = None,
                   local_capabilities: Sequence[str] | None = None) -> list[dict[str, Any]]:
    saved = exec_hosts.load() if hosts is None else hosts
    return [local_resource(limits, capabilities=local_capabilities),
            *(saved_resource(host, limits=limits) for host in saved)]


def find_saved(name: str, *, hosts: Sequence[Mapping[str, Any]] | None = None) -> Mapping[str, Any] | None:
    wanted = name.casefold()
    for host in exec_hosts.load() if hosts is None else hosts:
        if wanted in (str(host.get("id", "")).casefold(), str(host.get("label", "")).casefold()):
            return host
    return None


def check_now(name: str, needs: Sequence[str] = (), *,
              limits: Limits | Mapping[str, Any] | None = None,
              forbidden_roots: Sequence[Path] = (),
              hosts: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    if name.casefold() in ("local", "this pc"):
        return local_resource(limits)
    host = find_saved(name, hosts=hosts)
    if host is None:
        raise ValueError(f"no saved compute resource named {name!r}")
    if hosts is not None:
        raise ValueError("check now requires the saved exec_hosts registry")
    checked = exec_hosts.test(str(host["id"]), list(needs), forbidden_roots=list(forbidden_roots))
    current = exec_hosts.get(str(host["id"]))
    return saved_resource(current, checked, limits=limits)
