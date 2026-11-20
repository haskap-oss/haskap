# harness/machines/inventory.py
# Purpose: What a machine has for Haskap's steps, read through Haskap's own Incus client (the
#   pinned one, its own configuration, the machine's remote reached through its tunnel): the
#   server's architecture, its CPUs, memory, GPUs and disk (/1.0/resources), and what the
#   "haskap" project's limits allow (limits.memory, limits.cpu, limits.disk, limits.instances)
#   with what is in use now (the project's state), so a step's instance is measured against
#   Haskap's share of the machine, not only the machine itself. Incus does not say how much
#   memory a GPU has, so that (and anything Incus does not show a project-restricted client)
#   comes from the facts the machine gives over SSH (harness.machines.join.FACTS).
#   Each read is kept in the machine's record ("facts"), read when it joins and again with
#   Check now (harness.machines.join).
# Used by: harness.machines.join, harness.machines.fit, harness.compute.resources, tests/machines.

from __future__ import annotations

import json
import re
import time

from harness.machines import incus

# An Incus architecture name, as the platform tag Haskap's manifests use (manifest.PLATFORMS).
_ARCH = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}
_SIZE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]i?B|B)?\s*$",
                   re.IGNORECASE)
_UNIT = {"": 1, "B": 1, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4,
         "PB": 1000 ** 5, "EB": 1000 ** 6, "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3,
         "TIB": 1024 ** 4, "PIB": 1024 ** 5, "EIB": 1024 ** 6}


# Returns: The platform tag ("linux-x64", "linux-arm64") of an architecture name, or "".
def platform_of(arch: str, system: str = "linux") -> str:
    short = _ARCH.get(str(arch or "").strip().lower(), "")
    return f"{system}-{short}" if short else ""


# Returns: The short architecture name ("x64", "arm64") of an architecture, or it as given.
def short_arch(arch: str) -> str:
    return _ARCH.get(str(arch or "").strip().lower(), str(arch or ""))


# Returns: An Incus size ("8GiB", "500MB", a number of bytes) in MiB, or None.
def mib(value) -> int | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    if isinstance(value, int | float):
        return int(value // (1024 * 1024)) if value >= 0 else None
    m = _SIZE.match(str(value))
    if not m:
        return None
    return int(float(m.group(1)) * _UNIT[(m.group(2) or "").upper()] // (1024 * 1024))


def _int(value) -> int | None:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


# Returns: The JSON Incus answers for ``path`` on machine ``m``'s remote, or None when it does
#   not answer it (a project-restricted client may not see the server's resources).
def _query(run, m: dict, path: str):
    try:
        p = run(["query", f"{m['remote']}:{path}", "--project",
                 m.get("project") or incus.PROJECT])
        data = json.loads(getattr(p, "stdout", "") or "null")
    except (incus.IncusError, ValueError, TypeError, KeyError):
        return None
    return data if isinstance(data, dict) else None


# Reads machine ``m``'s resources through its Incus remote (its tunnel open), each client call
# through ``call(args, input=None)`` (incus.run by default; a stand-in for tests).
# Returns: The facts read (only what Incus gave): "arch", "platform", "cpus", "memory_mb",
#   "disk_mb", "gpus" ([{"name", "memory_mb"}]), "share" (the project's limits: "memory_mb",
#   "cpus", "disk_mb", "instances"; None for no limit), "used" (the project's use now, the same
#   keys) and "resources_read" (when).
def read(m: dict, *, call=None) -> dict:
    run = call or (lambda args, input=None: incus.run(*args, input=input))
    out: dict = {}
    server = _query(run, m, "/1.0") or {}
    env = server.get("environment") if isinstance(server.get("environment"), dict) else {}
    arch = str(env.get("kernel_architecture") or (env.get("architectures") or [""])[0] or "")
    if arch:
        out["arch"] = short_arch(arch)
        # (Incus runs on Linux only.)
        out["platform"] = platform_of(arch)
    res = _query(run, m, "/1.0/resources") or {}
    cpu = res.get("cpu") if isinstance(res.get("cpu"), dict) else {}
    if _int(cpu.get("total")) is not None:
        out["cpus"] = _int(cpu.get("total"))
    if cpu.get("architecture") and "arch" not in out:
        out["arch"] = short_arch(cpu["architecture"])
        out["platform"] = platform_of(cpu["architecture"])
    mem = res.get("memory") if isinstance(res.get("memory"), dict) else {}
    if mib(mem.get("total")) is not None:
        out["memory_mb"] = mib(mem.get("total"))
    gpu = res.get("gpu") if isinstance(res.get("gpu"), dict) else None
    if gpu is not None:
        cards = [c for c in gpu.get("cards") or [] if isinstance(c, dict)]
        out["gpus"] = [{"name": _card_name(c), "memory_mb": None} for c in cards]
    storage = res.get("storage") if isinstance(res.get("storage"), dict) else {}
    disks = [mib(d.get("size")) for d in storage.get("disks") or [] if isinstance(d, dict)]
    if any(d is not None for d in disks):
        out["disk_mb"] = sum(d for d in disks if d is not None)
    proj_name = m.get("project") or incus.PROJECT
    proj = _query(run, m, f"/1.0/projects/{proj_name}") or {}
    conf = proj.get("config") if isinstance(proj.get("config"), dict) else {}
    if proj:
        out["share"] = {"memory_mb": mib(conf.get("limits.memory")),
                        "cpus": _int(conf.get("limits.cpu")),
                        "disk_mb": mib(conf.get("limits.disk")),
                        "instances": _int(conf.get("limits.instances"))}
    st = _query(run, m, f"/1.0/projects/{proj_name}/state") or {}
    used = st.get("resources") if isinstance(st.get("resources"), dict) else None
    if used is not None:
        def use(key: str, size: bool = True):
            row = used.get(key) if isinstance(used.get(key), dict) else {}
            v = row.get("Usage", row.get("usage"))
            return mib(v) if size else _int(v)

        out["used"] = {"memory_mb": use("memory"), "cpus": use("cpu", False),
                       "disk_mb": use("disk"), "instances": use("instances", False)}
    if out:
        out["resources_read"] = time.time()
    return out


def _card_name(c: dict) -> str:
    nv = c.get("nvidia") if isinstance(c.get("nvidia"), dict) else {}
    return str(nv.get("model") or c.get("product") or c.get("vendor") or c.get("driver")
               or "GPU")[:80]


# Returns: ``facts`` (a machine record's) with ``read`` (from read()) and ``ssh`` (the facts the
#   machine gave over SSH, harness.machines.join._facts) put together: Incus's reading first for
#   what it gave, SSH's for the rest; the GPU from both (Incus names the cards, SSH gives their
#   memory).
def merge(facts: dict, read_now: dict | None = None, ssh: dict | None = None) -> dict:
    out = {**(facts or {})}
    for k, v in (ssh or {}).items():
        if v not in (None, "") and k != "gpu":
            out[k] = v
    for k, v in (read_now or {}).items():
        if v is not None and k != "gpus":
            out[k] = v
    gpus = list((read_now or {}).get("gpus") or [])
    told = (ssh or {}).get("gpu") or {}
    if isinstance(told, dict) and told:
        if not gpus and told.get("present"):
            gpus = [{"name": told.get("name") or "GPU", "memory_mb": told.get("memory_mb")}]
        elif gpus and told.get("memory_mb"):
            gpus = [{**g, "memory_mb": g.get("memory_mb") or told.get("memory_mb")}
                    for g in gpus]
    if (read_now is not None and "gpus" in read_now) or told:
        out["gpu"] = {"present": bool(gpus), "count": len(gpus),
                      "name": gpus[0]["name"] if gpus else "none",
                      "memory_mb": max((g.get("memory_mb") or 0 for g in gpus), default=0)
                      or None}
        out["gpus"] = gpus
    return out
