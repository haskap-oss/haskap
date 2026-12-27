# harness/entries/support.py
# Purpose: Whether a catalog entry is supported on a given connection and compute, and
#   why not when it is not. An entry is supported in the catalog only when every cell of
#   its matrix is supported: the same rule for every entry, shown, never hidden.
# Used by: harness.entries.run (refuses an unsupported combination before anything
#   starts), harness.cli (`harness entries`), harness.ui (the library listing and entry
#   pages), harness.haskap_agents (the planner's catalog), tests/entries/test_contract.py.
#
# A cell is refused for one of two kinds of reason, kept apart (``refusal`` is both):
# * ``adapter_refusal``: what the entry's adapter or Haskap does not do, on any computer:
#   a cell its manifest lists under ``exceptions`` (with its plain reason), a route no
#   connection can take, a sandbox need Haskap does not build. The contract test holds
#   every listed entry to no such refusal outside its exceptions.
# * ``here_refusal``: what this computer, or the machines added to it, lacks now: no machine
#   that passed its test, no Xvfb, no seccomp user notification, another platform than
#   the entry runs on; on a Mac what macOS cannot hold natively runs in this Mac's Linux VM
#   (harness.machines.local_vm.reason: refused only until that VM is set up), and what the VM
#   does not take away stays refused (harness.entries.needs.mac_problem: a GPU), with the
#   native sandbox's readiness (mac_readiness); on Windows what has no Windows build or
#   runs Linux containers runs in this PC's Linux VM (harness.machines.windows_vm.reason,
#   likewise). Once that VM is set up it also takes, where it can, an entry whose parts here are
#   older than its pin and one the native sandbox does not hold now
#   (harness.machines.vm_session.prefers). Never a gap of the adapter.
# Refusals a run makes on top of a cell are declared too: a second connection
# (``second_refusal``: an entry point that takes one, or a machine for an entry whose
# two agents each need a jail of their own), and skills from the working copy on a
# machine (``workspace_skills_refusal``); each is on the entry page (``declared``).
# Each reason is its English, keeping its saying (harness.runtime.language.kept): what a model, a
# log, a record or code that matches its words reads is the English as written; the page shows it
# in the person's language (language.shown). A part from elsewhere (a sandbox need's problem, a
# machine's, this Mac's Linux VM's) is kept as a part of the sentence, so it is said too; the
# reasons written in an entry's manifest stay as written.

from __future__ import annotations

import functools
import sys

from harness.entries.manifest import CONNECTIONS, EntryManifest, own_point
from harness.runtime.language import kept
from harness.ui.words import N_, known_saying, saying

COMPUTE = ("local", "machine")

# What works today. A later milestone adds to these, never the manifests.
AVAILABLE_ROUTES = frozenset({"proxy", "native", "rehost"})
# The plans an entry with a model client of its own can be re-hosted on (each request
# answered by a turn of the plan's own runtime: harness.entries.rehost), and the client
# protocols re-hosting answers.
# Antigravity's own client (the Antigravity CLI) is not a catalog entry either: an entry reaches it
# only re-hosted, each request answered by a turn of the CLI (harness.subscription.antigravity_runtime).
# GitHub Copilot's own client (the GitHub Copilot CLI) is not a catalog entry, and offers no
# local endpoint of Copilot's models: an entry with a model client of its own reaches Copilot
# only re-hosted, each request answered by a turn of the CLI with the entry's tools.
REHOST_PLANS = frozenset({"claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub", "copilot_sub",
                          "antigravity_sub"})
# The connections (not plans) an entry's requests are translated for: its client's
# protocol into the Chat Completions the connection speaks, through the proxy's ordinary
# path. OpenRouter and a local model's server both speak only Chat Completions.
TRANSLATED = frozenset({"openrouter", "local"})
REHOST_PROTOCOLS = frozenset({"openai-chat", "litellm", "openai-responses",
                              "anthropic-messages", "gemini"})
# The plans an entry may use "natively", and the pinned toolchain that is the plan's own
# official client: only an entry that IS that client may use the plan that way (its requests
# relayed by Haskap's proxy with the plan's token, which never enters its jail:
# harness.runtime.proxy.PLAN_RELAY). A plan missing here is not built for entries yet.
NATIVE_CLIENTS = {"chatgpt_sub": "codex", "claude_sub": "claude-code"}
# How each plan's own client reaches it from its jail. "relay": through Haskap's model proxy,
# which sends its requests with the plan's token (harness.runtime.proxy.PLAN_RELAY); the
# entry holds only its grant. "gate": through an allow-list gate to the plan's own hosts
# alone (harness.subscription.zai_gate: CONNECT on port 443, the TLS session the client's
# own), with the client's own sign-in in its sandbox (manifest Sandbox.signin), because the
# plan's rules let only that client hold or send its credential (docs/models/providers-policy.md,
# Claude subscription through Claude Code). On a machine the gated plan's own client is relayed
# instead (MACHINE_RELAY), its sign-in kept on this computer.
NATIVE_WAY = {"chatgpt_sub": "relay", "claude_sub": "gate"}
# The hosts a gate admits, by plan: Anthropic's API and the sign-in's renewal.
NATIVE_HOSTS = {"claude_sub": ("api.anthropic.com", "platform.claude.com",
                               "console.anthropic.com")}
# The provider route whose switch admits a gate's connections, by plan.
NATIVE_ROUTE = {"chatgpt_sub": "chatgpt", "claude_sub": "claude-code"}
# The gated plans whose own client, run on a machine, is relayed there instead: its requests go
# through Haskap's model proxy (through the machine's tunnel), which sends them with the plan's
# sign-in on this computer (harness.runtime.proxy.PLAN_RELAY, harness.subscription
# .claude_relay); the sign-in never leaves this computer, and the jail there holds only the
# run's grant.
MACHINE_RELAY = frozenset({"claude_sub"})


# Returns: Whether ``m`` on ``connection`` is the gated plan's own client itself, which a machine
#   runs relayed (MACHINE_RELAY), not through a gate with the sign-in in its jail.
def relayed_on_machine(m, connection: str) -> bool:
    return (connection in MACHINE_RELAY
            and getattr(getattr(m, "install", None), "toolchain", "") == NATIVE_CLIENTS.get(connection)
            and (getattr(m, "models", None) is not None
                 and m.models.connections.get(connection) == "native"))
# "machine": a whole entry on a machine, in an Incus instance there (harness.machines
# .placement, harness.entries.remote inside it), supported where a machine is ready (this
# PC's own Incus, or a machine added in Settings, Machines that passed its last check); each
# run also probes the instance it is placed in and refuses with the reason.
AVAILABLE_COMPUTE = frozenset({"local", "machine"})
# The sandbox needs Haskap can give (harness.entries.needs); whether this computer can is
# checked for each, and a need it cannot give names what is missing.
AVAILABLE_NEEDS: frozenset[str] = frozenset({"display", "container", "gpu", "container-engine",
                                             "container-daemon",
                                             "browser", "service-stack", "machine-appliance"})
# The sandbox needs Haskap gives on a machine too: a display is an Xvfb of its own
# there (harness.entries.remote_agent), the GPU the machine's own; a browser stays on this
# computer with its relay, and the jail there reaches it through the tunnel home
# (harness.entries.broker); a container daemon is the pinned Podman in a sandbox of its own
# there, started by the machine's agent before the jail, its way out and the run's services
# the jail's own tunnels home (harness.entries.remote); a container engine (an entry's own, or
# a skill pack's for its container tools) and a skill pack's service stack are Haskap's own
# there, started by the machine's agent before the jail, their pinned images pulled there by
# digest through the run's pull gate home into the entry's own image store, every container
# command checked by the run's risk service through the tunnel home. A container root is given
# only on this computer so far.
# A machine appliance is given ONLY on a machine (never on this computer): the machine's own
# container daemon (its real Docker) runs the appliance's containers, each its own user, which
# Haskap's single-UID daemon cannot; the machine's agent pulls its pinned images there by digest
# and binds that daemon's socket into the entry's jail (harness.entries.remote._appliance_request).
REMOTE_NEEDS: frozenset[str] = frozenset({"display", "gpu", "browser", "container-daemon",
                                          "container-engine", "service-stack",
                                          "machine-appliance"})
# The connection kinds Haskap has: every kind there is (manifest.CONNECTIONS).
AVAILABLE_CONNECTIONS = frozenset({"api_key", "openrouter", "local", "claude_sub",
                                   "chatgpt_sub", "kimi_sub", "glm_sub", "copilot_sub",
                                   "antigravity_sub"})

# The connection kind of each provider route (harness.providers): its own plan, OpenRouter,
# a local model's server, or an API key.
_ROUTE_CONNECTION = {"openrouter": "openrouter", "local": "local", "claude-code": "claude_sub",
                     "chatgpt": "chatgpt_sub", "kimi-code": "kimi_sub",
                     "glm-coding": "glm_sub", "copilot": "copilot_sub",
                     "antigravity": "antigravity_sub"}


# Returns: The connection kind of provider route ``route`` (an API key's unless it is
#   OpenRouter, a local model or a plan).
def connection_of(route: str) -> str:
    return _ROUTE_CONNECTION.get(route, "api_key")


# What each missing piece is, in the person's words.
_MISSING = {
    "rehost": N_("needs re-hosting through that plan's own client, which is not built yet"),
    "native": N_("needs the plan's own sign-in inside its sandbox, which is not built yet"),
    "machine": N_("running a whole entry on a machine is not built yet"),
    "display": N_("needs a virtual display, which is not built yet"),
    "container": N_("needs a container sandbox, which is not built yet"),
    "container-engine": N_("needs the container engine for the containers it starts, which is "
                           "not built yet"),
    "container-daemon": N_("needs a container daemon for the containers its skills build and "
                           "run, which is not built yet"),
    "gpu": N_("needs a GPU passed into its sandbox, which is not built yet"),
    "browser": N_("needs a browser in a sandbox of its own, which is not built yet"),
    "service-stack": N_("needs a server stack of its own on its pinned images, which is not "
                        "built yet"),
    "machine-appliance": N_("needs a machine with a container daemon of its own (real Docker) to "
                            "run its appliance, which is not built yet"),
}
# The same pieces as a need given only on this computer so far says them (_machine_gap).
_MISSING_HERE = {
    "rehost": N_("needs re-hosting through that plan's own client"),
    "native": N_("needs the plan's own sign-in inside its sandbox"),
    "machine": N_("running a whole entry on a machine is not built yet"),
    "display": N_("needs a virtual display"),
    "container": N_("needs a container sandbox"),
    "container-engine": N_("needs the container engine for the containers it starts"),
    "container-daemon": N_("needs a container daemon for the containers its skills build and "
                           "run"),
    "gpu": N_("needs a GPU passed into its sandbox"),
    "browser": N_("needs a browser in a sandbox of its own"),
    "service-stack": N_("needs a server stack of its own on its pinned images"),
    "machine-appliance": N_("needs a machine with a container daemon of its own (real Docker) to "
                            "run its appliance"),
}

_CONNECTION_NAMES = {
    "api_key": N_("an API key"), "openrouter": "OpenRouter", "local": N_("a local model"),
    "claude_sub": N_("a Claude plan"), "chatgpt_sub": N_("a ChatGPT plan"),
    "kimi_sub": N_("a Kimi Code plan"), "glm_sub": N_("a GLM Coding Plan"),
    "copilot_sub": N_("a GitHub Copilot plan"),
    "antigravity_sub": N_("an Antigravity sign-in"),
}
_PLATFORM_NAMES = {"linux-x64": "Linux x86-64", "linux-arm64": "Linux ARM64",
                   "darwin-x64": "macOS on Intel", "darwin-arm64": "macOS on Apple silicon",
                   "windows-x64": "Windows on x64", "windows-arm64": "Windows on Arm"}


# Returns: ``connection`` in the person's words ("a local model").
def connection_name(connection: str) -> str:
    return _CONNECTION_NAMES.get(connection, connection)


# Returns: connection_name(connection) as a part of a sentence kept with its saying, so it is
#   said in the person's language too (a name Haskap does not know, as it is).
def _connection_said(connection: str):
    name = connection_name(connection)
    return known_saying(name) if connection in _CONNECTION_NAMES else name


# Returns: "<name> <why>": an entry's name and what it lacks (a part of a sentence, kept with its
#   saying or as it is), as one reason kept with its saying.
def _of(name: str, why) -> str:
    return kept(saying("{name} {why}", name=name, why=why))


# Returns: ``platform`` (harness.entries.install.platform_key) in the person's words.
def platform_name(platform: str) -> str:
    return _PLATFORM_NAMES.get(platform, platform)


# Returns: ``platforms`` in the person's words, a whole family named once ("Linux" for both
#   Linux builds, "macOS" for both Macs), else each one ("Linux x86-64").
def platforms_name(platforms) -> str:
    from harness.entries.manifest import PLATFORMS

    given = list(dict.fromkeys(platforms))
    out: list[str] = []
    for family, name in (("linux-", "Linux"), ("darwin-", "macOS"), ("windows-", "Windows")):
        every = [p for p in PLATFORMS if p.startswith(family)]
        mine = [p for p in given if p.startswith(family)]
        if mine and set(mine) == set(every):
            out.append(name)
        else:
            out += [platform_name(p) for p in mine]
    out += [platform_name(p) for p in given
            if not p.startswith(("linux-", "darwin-", "windows-"))]
    return " and ".join(out) if len(out) < 3 else ", ".join(out[:-1]) + " and " + out[-1]


# Errors: ValueError for a connection or compute Haskap does not have.
def _known(connection: str, compute: str) -> None:
    if connection not in CONNECTIONS:
        raise ValueError(f"unknown connection {connection!r}")
    if compute not in COMPUTE:
        raise ValueError(f"unknown compute {compute!r}")


# Returns: Why ``m`` cannot run on ``connection`` and ``compute``, or "" when it can: what
#   its adapter does not do (adapter_refusal), else what this computer lacks now
#   (here_refusal).
# Errors: ValueError for a connection or compute Haskap does not have.
#   ``entry_point``, when given, is the entry point the run starts: one that drives Apple
#   devices (EntryPoint.apple_devices) is refused off a Mac and on a machine (point_refusal),
#   and on a Mac runs natively whatever its entry needs the Linux VM for (here_refusal).
def refusal(m: EntryManifest, connection: str, compute: str = "local",
            entry_point: str = "") -> str:
    if entry_point and own_point(m, entry_point):
        # A skill pack's own entry point: neither its hosts nor their connection are used.
        return (compute_refusal(m, compute)
                or here_refusal(m, connection, compute, entry_point))
    return (adapter_refusal(m, connection, compute)
            or compute_refusal(m, compute)
            or point_refusal(m, entry_point, compute)
            or here_refusal(m, connection, compute, entry_point))


# What an entry point that drives Apple devices needs, plainly (EntryPoint.apple_devices).
APPLE_DEVICES = N_("needs a Mac with Xcode and your iPhone or iPad plugged in: it builds your app "
                   "with Xcode and installs it on the device")


# Returns: The entry point ``entry_point`` of ``m``, or None (none given, or not one of its).
def _point(m: EntryManifest, entry_point: str):
    return next((p for p in m.entry_points if p.id == entry_point), None) if entry_point \
        else None


# Returns: Whether entry point ``entry_point`` of ``m`` drives Apple devices with this Mac's
#   Xcode (EntryPoint.apple_devices).
def apple_point(m: EntryManifest, entry_point: str) -> bool:
    point = _point(m, entry_point)
    return bool(point is not None and point.apple_devices)


# Returns: Why entry point ``entry_point`` of ``m`` cannot run on ``compute`` here, beside its
#   entry's own refusals ("" when it can): one that drives Apple devices runs only on this
#   computer, a Mac (APPLE_DEVICES).
def point_refusal(m: EntryManifest, entry_point: str, compute: str = "local") -> str:
    if not apple_point(m, entry_point):
        return ""
    if compute == "machine" or sys.platform != "darwin":
        return kept(saying("{name}'s {point} {why}", name=m.name, point=entry_point,
                           why=known_saying(APPLE_DEVICES)))
    return ""


# Returns: Why ``m``'s adapter (or Haskap) does not run it on ``connection`` and ``compute``
#   on any computer, or "": an exception its manifest lists, else a gap (``gap``).
# Errors: ValueError for a connection or compute Haskap does not have.
def adapter_refusal(m: EntryManifest, connection: str, compute: str = "local") -> str:
    _known(connection, compute)
    x = m.exception(connection, compute)
    if x is not None:
        # (The reason is its manifest's, as written.)
        if compute == "machine":
            return kept(saying("{name} does not work on {connection} on a machine: {reason}",
                               name=m.name, connection=_connection_said(connection),
                               reason=x.reason))
        return kept(saying("{name} does not work on {connection}: {reason}", name=m.name,
                           connection=_connection_said(connection), reason=x.reason))
    return gap(m, connection, compute)


# Returns: What the adapter or Haskap does not do for ``m`` on ``connection`` and
#   ``compute``, whatever this computer has and whatever its manifest excepts ("" when
#   nothing): a route no connection takes, or a sandbox need Haskap does not build there.
#   Whether the adapter runs on this compute at all is a declared category of the entry, not a
#   gap (compute_refusal), so a compute the entry does not offer is left out here and never needs
#   an exception. The contract test reads this for an exception, to refuse one the adapter would
#   in fact support.
# Errors: ValueError for a connection or compute Haskap does not have.
def gap(m: EntryManifest, connection: str, compute: str = "local") -> str:
    _known(connection, compute)
    pack = m.kind == "skill-pack"
    # An entry that calls no model never uses its connection: it works on every one.
    if getattr(m.models, "protocol", "") != "none" or pack:
        why = _connection_gap(m, connection, compute)
        if why:
            return why
    # Whether its adapter runs on this compute at all is a declared category of the entry
    # (compute.local / compute.machine), not a gap of its adapter: an entry that runs only on a
    # machine (ARTEX, whose appliance needs a machine's own real Docker) or only on this computer
    # is supported where it runs and says plainly where it does not, the same as the platforms it
    # runs on (compute_refusal) — so it needs no per-connection exception. A gap is only ever on a
    # compute the entry does offer.
    if not runs_on_compute(m, compute):
        return ""
    if compute == "machine":
        if "machine" not in AVAILABLE_COMPUTE:
            return kept(saying("{name}: {why}", name=m.name,
                               why=known_saying(_MISSING["machine"])))
        why = _machine_gap(m, connection)
        if why:
            return why
    for need in _needs_of(m):
        if need not in AVAILABLE_NEEDS:
            return _of(m.name, known_saying(_MISSING[need]))
    return ""


# Returns: Whether ``m``'s adapter runs on ``compute`` at all: a declared category of the entry
#   (compute.local / compute.machine), like the platforms it runs on.
def runs_on_compute(m: EntryManifest, compute: str) -> bool:
    return m.compute.machine if compute == "machine" else m.compute.local


# Returns: Why ``m`` does not run on ``compute`` because its adapter declares it runs only
#   elsewhere, or "": a fact of the entry (compute.local / compute.machine), shown on its page and
#   in the catalog, never a gap needing an exception (gap leaves it out, so the contract test
#   never asks one for it). An entry that runs only on a machine (ARTEX) says it runs on a machine
#   you add, not on this computer; one that runs only on this computer says its adapter does not
#   run it on a machine.
def compute_refusal(m: EntryManifest, compute: str = "local") -> str:
    if compute == "machine" and not m.compute.machine:
        return kept(saying("{name}'s adapter does not run it on a machine", name=m.name))
    if compute == "local" and not m.compute.local:
        return kept(saying("{name} runs on a machine you add, not on this computer", name=m.name))
    return ""


# Returns: Why this computer (or, for ``compute`` "machine", the machines added to it) cannot run
#   ``m`` on ``connection`` now, or "": its platform, a sandbox need it cannot give here,
#   the exec check's kernel feature, no machine that passed its test. A skill pack's
#   is its hosts' (the first that works) and its own.
# Errors: ValueError for a connection or compute Haskap does not have.
#   On a Mac an entry point that drives Apple devices (apple_point) runs natively, never in
#   the Linux VM, without the public web its entry reads elsewhere.
def here_refusal(m: EntryManifest, connection: str, compute: str = "local",
                 entry_point: str = "") -> str:
    _known(connection, compute)
    if m.kind == "skill-pack" and not own_point(m, entry_point):
        from harness.entries import packs

        why = packs.here_refusal(m, connection, compute)
        if why:
            return why
    native = sys.platform == "darwin" and compute == "local" and apple_point(m, entry_point)
    if sys.platform == "darwin" and compute == "local" and not native:
        # What macOS cannot hold natively and this Mac's Linux VM can (a display, containers,
        # the exec check, the public web, interception, a Linux-only build) runs there:
        # supported once the VM is set up, else refused saying how to set it up.
        from harness.machines import local_vm

        in_vm = local_vm.reason(m)
        if in_vm:
            return local_vm.refusal(m.name, in_vm)
    if sys.platform == "win32" and compute == "local":
        # What has no Windows build (jcode) or runs Linux containers runs in this PC's Linux VM on
        # Windows (WSL 2, else QEMU): supported once the VM is set up, else refused saying how to
        # set it up.
        from harness.machines import windows_vm

        in_vm = windows_vm.reason(m)
        if in_vm:
            return windows_vm.refusal(m.name, in_vm)
    if sys.platform in ("darwin", "win32") and compute == "local" and not native:
        # One it has a build for goes to the VM too, once that is set up, while its parts here are
        # older than its pin or this computer's own sandbox cannot hold it.
        from harness.machines import vm_session

        if vm_session.prefers(m, connection):
            return ""
    from harness.entries import install

    here = install.platform_key()
    if sys.platform == "win32" and compute == "machine":
        # From Windows a saved machine runs it by Haskap's Linux side there, as its Linux build
        # (harness.machines.machine_guest): a Linux machine of this PC's architecture.
        here = "linux-" + here.split("-", 1)[1]
    if here not in m.platforms:
        return kept(saying("{name} runs only on {platforms}, and this computer is {platform}",
                           name=m.name, platforms=platforms_name(m.platforms),
                           platform=platform_name(here)))
    if compute == "machine":
        from harness.machines import placement

        why = placement.any_ready()
        return _of(m.name, why) if why else ""
    if sys.platform == "darwin":
        conns = getattr(m.models, "connections", None) or {}
        if connection == "claude_sub" and conns.get("claude_sub") == "native":
            from harness.subscription import native_claude

            if native_claude.enabled():
                return _of(m.name, known_saying(MAC_CLAUDE_PLAN))
    # Each sandbox need (and the GPU when required), as this computer can give it
    # (harness.entries.needs): a missing piece is named, never hidden. A machine's
    # own devices are checked when a run is placed there (harness.entries.remote).
    from harness.entries import needs

    for need in _needs_of(m):
        why = needs.problem(need)
        if why:
            return _of(m.name, why)
    why = needs.network_problem(m, web=not native)
    if why:
        return _of(m.name, why)
    if _checks_at_exec(m):
        if sys.platform == "darwin":
            return _of(m.name, known_saying(MAC_EXEC_CHECK))
        if sys.platform != "win32" and not _exec_check_here():
            return kept(saying("{name} checks every command at exec, which needs Linux seccomp "
                               "user notification, and this computer's kernel does not offer it",
                               name=m.name))
    return sandbox_problem(m)


# Returns: Whether every command ``m`` starts is checked as it starts (controls.risky_commands
#   "execve-audit", or a pack's exec_check).
def _checks_at_exec(m: EntryManifest) -> bool:
    return (m.controls.get("risky_commands") == "execve-audit"
            or (m.pack is not None and m.pack.exec_check))


# Returns: Why this Mac's or Windows PC's own sandbox does not hold ``m`` now, whatever ``m``
#   needs of it, or "" (always on Linux): there is none, on Windows its exec check cannot run,
#   or its checks did not pass (after a system update, say). This computer's Linux VM takes such
#   an entry where it can (harness.machines.vm_session.prefers).
def sandbox_problem(m: EntryManifest) -> str:
    if sys.platform == "darwin":
        why = _mac_refusal(m)
        if why:
            return why
        why = mac_readiness()
        return _of(m.name, why) if why else ""
    if sys.platform == "win32":
        why = _windows_refusal(m)
        if why:
            return why
        if _checks_at_exec(m):
            from harness.platform.windows import windows_exec_guard

            if windows_exec_guard.problem():
                return _of(m.name, known_saying(WINDOWS_EXEC_CHECK))
        why = windows_readiness()
        return _of(m.name, why) if why else ""
    return ""


# Why an entry whose commands are each checked at exec is refused on a Windows PC that cannot
# run the check (harness.platform.windows.windows_exec_guard.problem): it holds each new process of the
# jail before it runs through the debugging interface Windows gives a program over the
# processes it starts, read at its 64-bit places, and compares debug objects
# (NtCompareObjects, Windows 10 1607).
WINDOWS_EXEC_CHECK = N_("checks every command before it runs, which needs a 64-bit Haskap on "
                        "Windows 10 (version 1607) or later")


# Returns: Why catalog entries do not run on this Windows PC now ("" when they do): the native
#   sandbox's readiness, the real controls of harness.platform.windows.windows_sandbox.available() (an
#   AppContainer that cannot read what it was not given, write what it may only read, or reach
#   any network; its way out working; its job ending every process it started), run once per
#   process. In the Windows app the launcher ran them at startup and recorded its decision
#   (HASKAP_NATIVE_WORKFLOWS "1" only after every control passed). "0" is the owner's off
#   switch. Its English, keeping its saying (the sandbox's own reason inside as it is).
def windows_readiness() -> str:
    import os

    if os.environ.get("HASKAP_NATIVE_WORKFLOWS") == "0":
        return kept(saying("runs only behind the verified Windows sandbox, and it is switched "
                           "off (HASKAP_NATIVE_WORKFLOWS=0)"))
    if os.environ.get("HASKAP_NATIVE_DESKTOP") == "1" \
            and os.environ.get("HASKAP_NATIVE_WORKFLOWS") == "1":
        return ""
    import time

    ok, why = _windows_available()
    if not ok:
        # A pass is kept for good; a failure for a minute, so trying again (Fix it and try
        # again) checks again without every catalog listing re-running the sandbox's checks.
        now = time.monotonic()
        if now - _WINDOWS_FAILED_AT.setdefault("at", now) > WINDOWS_RECHECK_SECONDS:
            _windows_available.cache_clear()
            _WINDOWS_FAILED_AT["at"] = now
            ok, why = _windows_available()
    if ok:
        _WINDOWS_FAILED_AT.clear()
        return ""
    return kept(saying("runs only behind the verified Windows sandbox, and its checks did not "
                       "pass: {why}", why=why or known_saying(N_("no result"))))


WINDOWS_RECHECK_SECONDS = 60
_WINDOWS_FAILED_AT: dict[str, float] = {}


@functools.cache
def _windows_available() -> tuple[bool, str]:
    from harness.platform.windows import windows_sandbox

    try:
        return windows_sandbox.available()
    except Exception as exc:  # noqa: BLE001 - a check that cannot be made is a no
        return False, f"the sandbox check could not run ({type(exc).__name__})"


# Returns: Why this PC cannot keep ``m`` in a sandbox at all (harness.platform.windows.windows_jail), or
#   "": no AppContainer. What its jail would need that Windows has no form for follows in
#   here_refusal (needs.windows_problem, needs.network_problem, WINDOWS_EXEC_CHECK), then the
#   sandbox's readiness (windows_readiness).
def _windows_refusal(m: EntryManifest) -> str:
    from harness.platform.windows import windows_jail

    why = windows_jail.problem()
    if why:
        return kept(saying("{name} cannot be kept in a sandbox here: {why}", name=m.name,
                           why=why))
    return ""


# Why an entry whose commands are each checked at exec (controls.risky_commands
# "execve-audit", or a pack's exec_check) stays refused on a Mac. On Linux the kernel stops
# each execve and asks Haskap (seccomp user notification) before it runs. macOS has no
# unprivileged equivalent: Endpoint Security's AUTH_EXEC needs Apple's entitlement and root; a
# Seatbelt policy's process-exec allow-list is fixed when the policy is applied and cannot ask
# about each command; DYLD interposition is skipped by static and hardened programs and by
# direct system calls; kqueue's NOTE_EXEC reports an exec only after it ran.
MAC_EXEC_CHECK = N_("checks every command before it runs, which needs Linux seccomp user "
                    "notification; macOS has no equivalent Haskap can use without root "
                    "(Endpoint Security needs Apple's entitlement and root, and a Seatbelt "
                    "policy cannot ask about each command)")
# Why an entry that signs in to the Claude plan itself (models.connections claude_sub: native)
# cannot run on the plan in the Mac app: the official Claude Code keeps that sign-in in the
# Keychain (harness.subscription.native_claude), which Haskap neither reads nor opens to a
# sandbox, so inside the jail it starts "Not logged in" and ends at once.
MAC_CLAUDE_PLAN = N_("signs in to the Claude plan itself, and on this Mac the plan's sign-in is "
                     "in the Keychain, which Haskap's sandbox does not open: run it on an "
                     "Anthropic API key, or use another agent (such as Codex on a ChatGPT plan) "
                     "for this step")


# Returns: Why catalog entries do not run on this Mac now ("" when they do): exactly the native
#   sandbox's readiness, the Seatbelt kernel controls of harness.platform.macos.macos_sandbox
#   .available(). In the Mac app the launcher ran them at startup and recorded its decision
#   (HASKAP_NATIVE_WORKFLOWS "1" only after every control passed, else "0" with its plain
#   reason); anywhere else they are run here, once per process. "0" is the owner's off switch.
#   Its English, keeping its saying (the sandbox's own reason inside as it is).
def mac_readiness() -> str:
    import os

    from harness.platform.macos import macos_sandbox

    if macos_sandbox.switched_off():
        why = macos_sandbox.startup_refusal() or macos_sandbox.DISABLED_REASON
        return kept(saying("runs only behind the verified macOS sandbox, and it is not ready: "
                           "{why}", why=why))
    if os.environ.get("HASKAP_NATIVE_DESKTOP") == "1" \
            and os.environ.get(macos_sandbox.WORKFLOWS_ENV) == "1":
        return ""
    ok, why = _mac_available()
    if ok:
        return ""
    return kept(saying("runs only behind the verified macOS sandbox, and its checks did not "
                       "pass: {why}", why=why or known_saying(N_("no result"))))


@functools.cache
def _mac_available() -> tuple[bool, str]:
    from harness.platform.macos import macos_sandbox

    try:
        return macos_sandbox.available()
    except Exception as exc:  # noqa: BLE001 - a check that cannot be made is a no
        return False, f"the sandbox check could not run ({type(exc).__name__})"


# Returns: Why this Mac cannot keep ``m`` in a sandbox at all (harness.platform.macos.macos_jail), or
#   "": no sandbox-exec. What its jail would need that macOS has no form for (the public web,
#   interception: harness.entries.needs.network_problem; each sandbox need: needs.mac_problem;
#   the exec check: MAC_EXEC_CHECK) and the sandbox's readiness (mac_readiness) follow in
#   here_refusal.
def _mac_refusal(m: EntryManifest) -> str:
    from harness.platform.macos import macos_jail

    why = macos_jail.problem()
    if why:
        return kept(saying("{name} cannot be kept in a sandbox here: {why}", name=m.name,
                           why=why))
    return ""


# Returns: ``m``'s sandbox needs, with the GPU when it requires one.
def _needs_of(m: EntryManifest) -> list[str]:
    from harness.entries import needs

    wanted = list(m.sandbox.needs)
    if needs.gpu_mode(m) == "required" and "gpu" not in wanted:
        wanted.append("gpu")
    return wanted


# Returns: Why a run of entry point ``entry_point`` of ``m`` on ``compute`` cannot hold a
#   second connection ("" when it can): an entry that takes one, an entry point that takes
#   one (its manifest's max_connections and reason), or a machine for an orchestrator
#   whose two agents each run in a jail of their own (given only on this computer so far).
def second_refusal(m: EntryManifest, entry_point: str = "", compute: str = "local") -> str:
    most = m.models.max_connections if m.models is not None else 1
    if most < 2:
        return kept(saying("{name} takes one connection", name=m.name))
    point = next((p for p in m.entry_points if p.id == entry_point), None)
    if point is not None and point.max_connections == 1:
        return kept(saying("{name}'s {point} takes one connection: {reason}", name=m.name,
                           point=point.id, reason=point.one_connection))
    if compute == "machine":
        return kept(saying("{name} takes one connection on a machine: with two, its agents each "
                           "run in a jail of their own, which Haskap gives only on this "
                           "computer so far", name=m.name))
    return ""


# Returns: Why a run of ``m`` on ``compute`` cannot be offered skills an earlier step wrote
#   into the working copy (harness.host.workspace_skills), or "" when it can: only a host
#   agent is offered them, and only on this computer so far (on a machine they are
#   refused before anything starts, harness.entries.run).
def workspace_skills_refusal(m: EntryManifest, compute: str = "local") -> str:
    if m.kind != "host-agent":
        return kept(saying("{name} is not a host agent; only a host agent is offered skills "
                           "from the working copy", name=m.name))
    if compute == "machine":
        return kept(saying("skills from the working copy are offered only on this computer so "
                           "far, not on a machine"))
    return ""


# Returns: Every refusal ``m`` declares beside its matrix, for its page: [{"what", "why"}]:
#   each entry point that takes one connection, a second connection on a machine,
#   skills from the working copy on a machine (a host agent), and the platforms it
#   runs on when not every one of DEFAULT_PLATFORMS.
def declared(m: EntryManifest) -> list[dict]:
    out = []
    if m.kind == "host-agent":
        why = workspace_skills_refusal(m, "machine")
        out.append({"what": "Skills from the working copy on a machine",
                    "why": why[:1].upper() + why[1:]})
    if m.models is not None and m.models.max_connections > 1:
        for p in m.entry_points:
            if p.max_connections == 1:
                out.append({"what": f"{p.id}: a second connection",
                            "why": f"It takes one connection: {p.one_connection}"})
        out.append({"what": "A second connection on a machine",
                    "why": second_refusal(m, compute="machine")})
    from harness.entries.manifest import DEFAULT_PLATFORMS

    # Windows is never assumed (manifest.DEFAULT_PLATFORMS): an entry that runs on every
    # other platform has no limit to declare, as before Windows was a platform.
    if not set(DEFAULT_PLATFORMS) <= set(m.platforms):
        out.append({"what": "Where it runs",
                    "why": "Only on " + platforms_name(m.platforms)})
    for p in m.entry_points:
        if p.apple_devices:
            out.append({"what": f"{p.id}: where it runs",
                        "why": "Only on a Mac with Xcode, with your iPhone or iPad plugged in"})
    return out


# Returns: Whether this computer can run the kernel-level exec check
#   (harness.runtime.execve_guard: seccomp user notification).
def _exec_check_here() -> bool:
    try:
        from harness.runtime import confine_check

        return bool(confine_check.notify_available())
    except Exception:  # noqa: BLE001 - a check that cannot be made is a no
        return False


# Returns: What Haskap does not give ``m`` on a machine on ``connection`` ("" when it
#   does): a sandbox need given only on this computer (a container root), or the plan's
#   own sign-in (which never leaves this computer). Whether a
#   machine can be used now is here_refusal's; a GPU, a display's X server and the exec
#   check are checked on the machine when a run is placed there.
def _machine_gap(m: EntryManifest, connection: str) -> str:
    for need in _needs_of(m):
        if need not in REMOTE_NEEDS:
            return kept(saying("{name} {why}, which Haskap gives only on this computer so far",
                               name=m.name, why=known_saying(_MISSING_HERE[need])))
    # (An orchestrator that can run OpenCode reaches the plan through it there, re-hosted, as
    # OpenCode itself does on every connection: adapters/_shared/host_agents.choose. The plan's
    # own client itself, the pinned Claude Code, is relayed there: real Claude Code on the
    # machine, its requests through Haskap's proxy here, which adds the plan's sign-in that
    # stays on this computer: relayed_on_machine.)
    if (m.kind != "skill-pack" and getattr(m.models, "protocol", "") != "none"
            and m.models.connections.get(connection) == "native"
            and NATIVE_WAY.get(connection) == "gate"
            and not relayed_on_machine(m, connection)
            and "opencode" not in (getattr(m, "agents", ()) or ())):
        return kept(saying("{name} on {connection} uses the plan's own sign-in, which never "
                           "leaves this computer", name=m.name,
                           connection=_connection_said(connection)))
    # On the ChatGPT plan its agent is the plan's own client, Codex; driven in its terminal,
    # it needs Haskap's checked shell as its login shell (harness.entries.broker), which
    # Haskap gives only on this computer so far.
    if (connection == "chatgpt_sub" and "codex" in getattr(m.sandbox, "terminal_agents", ())
            and m.models.connections.get(connection) == "native"
            and "opencode" not in (getattr(m, "agents", ()) or ())):
        return kept(saying("{name} on {connection} runs Codex's terminal, whose commands Haskap "
                           "checks through a login shell of its own, given only on this "
                           "computer so far", name=m.name,
                           connection=_connection_said(connection)))
    return ""


# Returns: Why ``m``'s model traffic cannot use ``connection`` on ``compute`` on any computer
#   ("" when it can); a skill pack's is that none of its host agents can
#   (harness.entries.packs.gap).
def _connection_gap(m: EntryManifest, connection: str, compute: str) -> str:
    if connection not in AVAILABLE_CONNECTIONS:
        return kept(saying("{connection} is not a connection Haskap has yet",
                           connection=_connection_said(connection)))
    if m.kind == "skill-pack":
        from harness.entries import packs

        return packs.gap(m, connection, compute)
    route = m.models.connections[connection]
    name = _connection_said(connection)
    if route == "unsupported":
        return kept(saying("{name} does not work on {connection}", name=m.name,
                           connection=name))
    if route not in AVAILABLE_ROUTES:
        return kept(saying("{name} on {connection} {why}", name=m.name, connection=name,
                           why=known_saying(_MISSING[route])))
    if route == "proxy":
        unreached = _unreached_providers(m, connection)
        if unreached:
            return kept(saying("{name}'s model client speaks {protocol}, which Haskap does not "
                               "carry to {providers} on {connection} yet", name=m.name,
                               protocol=m.models.protocol, providers=", ".join(unreached),
                               connection=name))
    if route == "rehost":
        if connection not in REHOST_PLANS | TRANSLATED:
            return kept(saying("{name} on {connection} needs its requests translated into a "
                               "protocol that connection speaks, which is not built yet",
                               name=m.name, connection=name))
        if m.models.protocol not in REHOST_PROTOCOLS:
            return kept(saying("{name}'s model client speaks {protocol}, which re-hosting does "
                               "not answer yet", name=m.name, protocol=m.models.protocol))
    if route == "native":
        client = NATIVE_CLIENTS.get(connection)
        if client is None:
            return kept(saying("{name} on {connection} {why}", name=m.name, connection=name,
                               why=known_saying(_MISSING[route])))
        # The plan's own client itself, or an orchestrator whose sub-agents it is (manifest
        # ``agents``: its pinned binary, configured as its own adapter does).
        if m.install.toolchain != client and client not in getattr(m, "agents", ()):
            return kept(saying("{name} is not {connection}'s own client, so it cannot use the "
                               "plan's sign-in", name=m.name, connection=name))
    return ""


# Returns: The providers of ``connection`` (an API key's: Anthropic, OpenAI, the GLM API...)
#   that ``m``'s model client cannot reach through Haskap's proxy, as it is or translated
#   (harness.providers.translation): a connection is supported only when every provider of it
#   is, so a run never meets the gap the matrix did not show.
def _unreached_providers(m: EntryManifest, connection: str) -> list[str]:
    from harness import providers
    from harness.providers import translation

    protocol = getattr(m.models, "protocol", "none")
    return [a.id for a in providers.registry().values()
            if providers.supported(a.id) and connection_of(a.id) == connection
            and not translation.way_for(a, protocol)]


# Returns: Whether an entry with manifest ``m`` runs on ``model`` ("route/model"): its matrix
#   cell for that model's connection is open, so its client reaches that provider as it is or
#   translated by Haskap's proxy (harness.providers.translation); an entry that calls no model
#   runs on any. The one rule Spread models and a plan's pinned step models place a step by.
def runs_on(m: EntryManifest, model: str) -> bool:
    if getattr(getattr(m, "models", None), "protocol", "none") == "none" or "/" not in (model or ""):
        return True
    connection = connection_of(model.split("/", 1)[0])
    if (m.models.connections or {}).get(connection, "unsupported") == "unsupported":
        return False
    return not refusal(m, connection)


# Returns: The matrix of what the adapter does not do: {connection: {compute: reason or
#   ""}}, this computer's own lacks left out (the contract test's view).
def adapter_matrix(m: EntryManifest) -> dict[str, dict[str, str]]:
    return {c: {k: adapter_refusal(m, c, k) for k in COMPUTE} for c in CONNECTIONS}


