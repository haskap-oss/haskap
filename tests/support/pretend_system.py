# tests/support/pretend_system.py
# Purpose: Has a test on Linux see this computer as a Mac or a Windows PC whose native sandbox is
#   ready, for what the catalog says of an entry there (harness.entries.support, install,
#   harness.machines.vm_session): its platform, its manifests read as that computer reads them,
#   and its Linux VM set up or not. Nothing of either system is started.
# Used by: tests/platform/test_every_system.py, tests/machines/test_packs_in_the_vm.py.

from __future__ import annotations

import os
from types import SimpleNamespace

# The systems Haskap's desktop apps are for, and Linux on the other processor.
SYSTEMS = ("darwin-arm64", "darwin-x64", "windows-x64", "windows-arm64", "linux-arm64")


# Makes this process see itself as ``system`` (harness.entries.install.platform_key's name), with
# its sandbox ready and its Linux VM set up when ``vm``.
# Returns: {"ready": bool}: the VM's state, which a test may change.
def pretend(monkeypatch, system: str, *, vm: bool = True) -> dict:
    from harness.entries import install, support
    from harness.entries import manifest as manifest_mod
    from harness.machines import local_vm, windows_vm
    from harness.platform.macos import macos_jail
    from harness.platform.windows import windows_exec_guard, windows_jail
    from harness.runtime import memory_limit, toolchain_install

    kind = system.split("-")[0]
    monkeypatch.setattr(support.sys, "platform",
                        {"darwin": "darwin", "windows": "win32", "linux": "linux"}[kind])
    monkeypatch.setattr(install, "platform_key", lambda: system)
    # Its manifests read as on that system too (sandbox.platform_needs and the like).
    monkeypatch.setattr(manifest_mod, "_platform_key", lambda: system)
    monkeypatch.setattr(manifest_mod, "_LOADED", {})
    real_access = os.access
    monkeypatch.setattr(os, "access", lambda p, mode: str(p) == "/usr/bin/sandbox-exec"
                        or real_access(p, mode))
    for mod, name in ((macos_jail, "problem"), (toolchain_install, "chrome_unavailable"),
                      (memory_limit, "polled_problem"), (windows_jail, "problem"),
                      (windows_exec_guard, "problem"), (support, "mac_readiness"),
                      (support, "windows_readiness")):
        monkeypatch.setattr(mod, name, lambda: "")
    monkeypatch.setenv("HASKAP_NATIVE_DESKTOP", "1")
    monkeypatch.setenv("HASKAP_NATIVE_WORKFLOWS", "1")
    state = {"ready": vm}
    for mod in (local_vm, windows_vm):
        monkeypatch.setattr(mod, "state", lambda: dict(state))
        monkeypatch.setattr(mod, "unavailable", lambda: "")
    return state


# Returns: Every listed entry's manifest by id, read as the pretended system reads it (never the
#   copy already read for this one).
def manifests() -> dict:
    from harness.entries import install, registry
    from harness.entries import manifest as manifest_mod

    system = install.platform_key()
    if system not in _READ:
        _READ[system] = {i: manifest_mod.load(e.adapter_dir / "manifest.yaml")
                         for i, e in registry.entries().items()}
    return dict(_READ[system])


# manifests() as each system read them, kept for this test process (every manifest takes seconds).
_READ: dict[str, dict] = {}


# Returns: ``entry`` with the manifest the pretended system reads.
def entry(entry_id: str) -> SimpleNamespace:
    from dataclasses import replace

    from harness.entries import manifest as manifest_mod
    from harness.entries import registry

    e = registry.get(entry_id)
    return replace(e, manifest=manifest_mod.load(e.adapter_dir / "manifest.yaml"))
