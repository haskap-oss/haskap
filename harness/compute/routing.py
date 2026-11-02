# harness/compute/routing.py
# Purpose: Routes named or generic compute requests to explicit, inspectable choices.
# Used by: UI compute integrations and harness.compute.execute callers.

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import journal, resources


def _number(request: Mapping[str, Any], *names: str) -> float:
    value = next((request[name] for name in names if request.get(name) is not None), 0)
    if isinstance(value, bool):
        raise TypeError(f"{names[0]} must be a non-negative number")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{names[0]} must be a non-negative number") from None
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{names[0]} must be a non-negative number")
    return number


def _request(request: Mapping[str, Any]) -> dict[str, Any]:
    name = str(request.get("name") or request.get("resource") or "")
    gpu = request.get("gpu", False)
    if not isinstance(gpu, bool):
        raise TypeError("gpu must be true or false")
    return {"name": name, "gpu": gpu,
            "memory_mb": _number(request, "memory_mb", "mem_mb"),
            "minutes": _number(request, "minutes"), "reason": str(request.get("reason") or "")}


def _hardware_fits(resource: Mapping[str, Any], request: Mapping[str, Any], *,
                   use_limits: bool) -> tuple[bool, str]:
    if not resource.get("reachable", False):
        return False, str(resource.get("detail") or "The saved machine is not reachable.")
    if request["gpu"] and resource.get("gpu_present") is not True:
        return False, "This resource does not offer a usable GPU."
    memory = request["memory_mb"]
    if memory:
        available = resource.get("memory_mb")
        if available is None or float(available) < memory:
            return False, "This resource does not have enough known memory."
    if use_limits:
        limits = resource.get("limits") or {}
        if memory > float(limits.get("mem_mb", 0)):
            return False, "The request needs more memory than this run's local limit."
        if request["minutes"] * 60 > float(limits.get("timeout_s", 0)):
            return False, "The request needs more time than this run's local limit."
    return True, "Fits the request."


def _option(kind: str, *, fits: bool, reason: str, slower: bool = False,
            not_set_up: bool = False, resource: Mapping[str, Any] | None = None,
            limits: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"kind": kind, "action": kind, "fits": fits, "slower": slower,
            "not_set_up": not_set_up, "reason": reason,
            "resource": dict(resource) if resource is not None else None,
            "limits": dict(limits or {})}


def options(request: Mapping[str, Any], *, available: Sequence[Mapping[str, Any]] | None = None
            ) -> list[dict[str, Any]]:
    req = _request(request)
    machines = list(resources.list_resources() if available is None else available)
    local = next(machine for machine in machines if machine["kind"] == "local")
    named = req["name"].casefold()
    if named:
        candidates = [machine for machine in machines
                      if named in (str(machine["id"]).casefold(), str(machine["name"]).casefold())]
    else:
        candidates = machines
    selected = None
    selected_fit = False
    selected_reason = "No saved machine fits this request."
    for machine in candidates:
        fits, reason = _hardware_fits(machine, req, use_limits=machine["kind"] == "local")
        if fits:
            selected, selected_fit, selected_reason = machine, True, reason
            break
        selected_reason = reason
    if named and not candidates:
        selected_reason = f"No saved machine is named {req['name']!r}."
    setup_missing = selected is None and any(
        machine["kind"] == "ssh" and machine.get("state") in
        ("missing", "unchecked", "not_trusted", "key_unusable") for machine in candidates)
    saved = _option("saved-machine", fits=selected_fit, reason=selected_reason,
                    slower=bool(selected and selected["kind"] == "ssh"),
                    not_set_up=bool(named and not candidates) or setup_missing,
                    resource=selected)
    local_limits = dict(local["limits"])
    needed_seconds = max(1, math.ceil(req["minutes"] * 60)) if req["minutes"] else 0
    raised = {"mem_mb": max(local_limits["mem_mb"], math.ceil(req["memory_mb"])),
              "cpu_s": max(local_limits["cpu_s"], needed_seconds),
              "timeout_s": max(local_limits["timeout_s"], needed_seconds)}
    physical_memory = local.get("memory_mb") or 0
    raise_fits = not req["gpu"] and physical_memory >= req["memory_mb"]
    if selected is local and selected_fit:
        raise_fits = False
        raise_reason = "This PC already fits within the current per-run limits."
    elif req["gpu"]:
        raise_reason = "Raising limits cannot add a GPU to this PC."
    elif physical_memory < req["memory_mb"]:
        raise_reason = "This PC does not have that much physical memory."
    else:
        raise_reason = "Use this PC with higher per-run limits; other work may be slower."
    raise_local = _option("raise-local-limits", fits=raise_fits, reason=raise_reason,
                          slower=True, limits=raised)
    decline_reason = "No available machine fits; decline without running the measurement."
    decline = _option("decline", fits=False, reason=decline_reason)
    return [saved, raise_local, decline]


def route(run_dir: Path, request: Mapping[str, Any], *, run_id: str | None = None,
          request_id: str = "", available: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    req = _request(request)
    choices = options(req, available=available)
    recommended = next((choice["kind"] for choice in choices if choice["fits"]), "decline")
    result = {"run_id": run_id or Path(run_dir).name,
              "request_id": request_id or "request-" + uuid.uuid4().hex[:12],
              "request": req, "recommended": recommended, "options": choices}
    journal.append(Path(run_dir), "resource_request", run_id=result["run_id"],
                   request_id=result["request_id"],
                   detail={"request": req, "recommended": recommended, "options": choices})
    return result
