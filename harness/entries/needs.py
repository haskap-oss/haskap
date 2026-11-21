# harness/entries/needs.py
# Purpose: What a catalog entry's sandbox needs beyond every entry's jail (manifest
#   sandbox.needs, compute.gpu, network.hosts), whether this computer can give it, and
#   installing what can be installed for it (its pinned container image, the pinned
#   Xvfb). The same rules for every entry: a need is given exactly as declared or the
#   entry is refused, with the missing piece named.
# Used by: harness.entries.support (each need's cell of the support matrix),
#   harness.entries.broker (what to add to the jail), harness.cli and scripts (installing
#   an entry's needs), tests/entries.
#
#   display    a virtual X display of its own (harness.runtime.display)
#   container  its pinned image as the jail's root (harness.runtime.container)
#   gpu        this computer's GPU device nodes (harness.runtime.gpu)
#   hosts      an allow-list way out to exactly its hosts on 443 (harness.entries.way_out)
#   browser    its pinned browser in a jail of its own, reached through Haskap's relay
#              (harness.runtime.browser_relay)
#   service-stack  a skill pack's server stack on its pinned images, on a private network of
#              its own (harness.runtime.service_stack)

from __future__ import annotations

import sys

from harness.entries.manifest import EntryManifest

NEEDS = ("display", "container", "gpu", "container-engine", "container-daemon", "browser",
         "service-stack")


# Returns: How ``m`` uses the GPU: "required" (sandbox.needs "gpu" or compute.gpu
#   "required": refused without one), "optional" (given when there is one) or "none".
def gpu_mode(m: EntryManifest) -> str:
    asked = getattr(getattr(m, "compute", None), "gpu", "none")
    if "gpu" in (getattr(getattr(m, "sandbox", None), "needs", ()) or ()) or asked == "required":
        return "required"
    return asked


# Returns: Why this computer cannot give ``need`` to an entry's jail, or "" when it can.
#   Nothing is installed or started for good: the container probe starts one throwaway
#   jail, once per process.
def problem(need: str) -> str:
    if not sys.platform.startswith("linux"):
        return f"needs {_WHAT.get(need, need)}, which Haskap gives only on Linux so far"
    if need == "display":
        from harness.runtime import display

        return display.problem()
    if need == "container":
        from harness.runtime import container

        return container.problem()
    if need == "service-stack":
        # Each of its steps is a Haskap container sandbox, the whole stack held to one memory
        # limit: it needs both to work here.
        from harness.runtime import container, memory_limit

        return container.problem() or memory_limit.problem()
    if need == "container-engine":
        # The engine starts each container as a Haskap container sandbox, held to a memory
        # limit: it needs both to work here.
        from harness.runtime import container, memory_limit

        return container.problem() or memory_limit.problem()
    if need == "container-daemon":
        # The pinned Podman in a sandbox of its own, held to a memory limit
        # (harness.runtime.podman_engine); installed with the entry.
        from harness.runtime import memory_limit

        return memory_limit.problem()
    if need == "gpu":
        from harness.runtime import gpu

        return gpu.problem()
    if need == "browser":
        # Its pinned browser is part of its installation; its jail needs bubblewrap and a
        # memory limit (harness.runtime.browser_relay).
        import shutil

        from harness.runtime import memory_limit

        if not shutil.which("bwrap"):
            return ("needs a browser in a sandbox of its own, and bubblewrap (bwrap) is not "
                    "installed")
        why = memory_limit.problem()
        return f"needs a browser held to a memory limit, and {why}" if why else ""
    raise ValueError(f"unknown sandbox need {need!r}")


_WHAT = {"display": "a virtual display", "container": "a container sandbox",
         "gpu": "a GPU passed into its sandbox",
         "container-engine": "a container engine for the containers it starts",
         "container-daemon": "a container daemon for the containers its skills build and run",
         "browser": "a browser in a sandbox of its own",
         "service-stack": "a server stack of its own on its pinned images"}


# Returns: Every need ``m`` has, with "" when this computer can give it or the reason it
#   cannot: its sandbox needs, the GPU when required, and each host of network.hosts
#   (always given locally: the way out is Haskap's own).
def report(m: EntryManifest) -> dict[str, str]:
    out = {n: problem(n) for n in m.sandbox.needs}
    if gpu_mode(m) == "required" and "gpu" not in out:
        out["gpu"] = problem("gpu")
    for host in m.network.hosts:
        out[f"host:{host}"] = ""
    return out


# Installs what ``entry``'s needs can have installed: its pinned container image (pulled
# by digest, every blob's sha256 checked), for a display the pinned Xvfb when this
# computer has no X server for it, for a browser with none of its own the relay's pinned browser,
# and the pinned tools it names (install.toolchains), each checked against its sha256.
# Returns: One line per thing installed or found ([] when it needs nothing installable).
# Errors: container.ImageError or display.DisplayError naming what was refused; OSError.
def install_for(entry) -> list[str]:
    m = entry.manifest
    out: list[str] = []
    if "container" in m.sandbox.needs and m.sandbox.image is not None:
        from harness.runtime import container

        out.append(container.pull(container.pin_of(m.sandbox.image)))
    if "container-engine" in m.sandbox.needs:
        from harness.runtime import container

        for img in m.sandbox.engine_images:
            out.append(container.pull(container.pin_of(img)))
    if "service-stack" in m.sandbox.needs and m.sandbox.stack is not None:
        from harness.runtime import container

        for img in m.sandbox.stack.images:
            out.append(container.pull(container.pin_of(img)))
    if "display" in m.sandbox.needs:
        from harness.runtime import display

        out.append(display.install())
    from harness.runtime import toolchain_install

    if "browser" in m.sandbox.needs and not m.sandbox.browser:
        # The browser Haskap pins for its relay on every platform.
        out.append(f"Its browser: {toolchain_install.install_pinned_tool('relay_browser')}")
    for name in m.install.toolchains:
        out.append(f"{name}: {toolchain_install.install_pinned_tool(name)}")
    if "container-daemon" in m.sandbox.needs and sys.platform.startswith("linux"):
        # The container daemon's pinned Podman, and the Docker CLI and kind its runs call.
        from harness.entries.broker import DAEMON_TOOLS

        for tool in DAEMON_TOOLS.values():
            if tool not in m.install.toolchains:
                out.append(f"{tool}: {toolchain_install.install_pinned_tool(tool)}")
    return out
