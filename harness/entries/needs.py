# harness/entries/needs.py
# Purpose: What a catalog entry's sandbox needs beyond every entry's jail (manifest
#   sandbox.needs, compute.gpu, network.hosts), whether this computer can give it, and
#   installing what can be installed for it (its pinned container image, the pinned
#   Xvfb). The same rules for every entry: a need is given exactly as declared or the
#   entry is refused, with the missing piece named.
# Used by: harness.entries.support (each need's cell of the support matrix),
#   harness.entries.stars and harness.setup_sizes (external, from_person: what the smaller
#   install sizes leave out),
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
#
# On macOS (``mac_problem``, ``network_problem``): a browser is given (the verified Google
# Chrome under Seatbelt's Chrome policy, held to a polled limit), and network.hosts through
# the way out (its Unix socket carried to loopback, macos_jail.LoopbackRelay); a display, a
# container, a container engine or daemon, a service stack, a GPU, the public web and
# interception cannot be given natively, each for its reason. An entry that needs one of them
# (but a GPU) runs in this Mac's Linux VM instead (harness.machines.local_vm, which
# harness.entries.support asks before these reasons are reached).
#
# On Windows (``windows_problem``, ``network_problem``): network.hosts go through the way out
# (its Unix socket, reached from the entry's AppContainer by the in-container forwarder,
# harness.platform.windows.windows_jail), and so do the public web and interception (its proxy, the
# AppContainer having no other network); a display is a desktop of the launch's own
# (harness.runtime.display.WindowsDesktop), and a browser the relay's pinned Chrome Headless Shell
# in an AppContainer of its own (harness.runtime.browser_relay); every other need Windows
# cannot give is refused, each with its reason (WINDOWS_REFUSALS). Haskap never uses an
# administrator, a helper service or Docker for an entry on Windows; an entry that runs Linux
# containers, or has no Windows build, runs in this PC's Linux VM instead (harness.machines.windows_vm: a WSL 2
# distribution of Haskap's own, else QEMU, started as the person), which
# harness.entries.support asks before these reasons are reached.
#
# Each reason is its English, keeping its saying (harness.runtime.language.kept): code that
# matches its words (harness.ui.entries_routes._need_blocks), a model and a log read the English
# as written; the page shows it in the person's language (language.shown).

from __future__ import annotations

import sys
import threading

from harness.entries.manifest import EntryManifest
from harness.runtime.language import kept
from harness.ui.words import N_, known_saying, saying

NEEDS = ("display", "container", "gpu", "container-engine", "container-daemon", "browser",
         "service-stack", "machine-appliance")


# Returns: How ``m`` uses the GPU: "required" (sandbox.needs "gpu" or compute.gpu
#   "required": refused without one), "optional" (given when there is one) or "none".
def gpu_mode(m: EntryManifest) -> str:
    asked = getattr(getattr(m, "compute", None), "gpu", "none")
    if "gpu" in (getattr(getattr(m, "sandbox", None), "needs", ()) or ()) or asked == "required":
        return "required"
    return asked


# Returns: Why this computer cannot give ``need`` to an entry's jail, or "" when it can (its
#   English, keeping its saying). Nothing is installed or started for good: the container probe
#   starts one throwaway jail, once per process. On macOS, ``mac_problem``.
def problem(need: str) -> str:
    if sys.platform == "darwin":
        return mac_problem(need)
    if sys.platform == "win32":
        return windows_problem(need)
    if not sys.platform.startswith("linux"):
        return kept(saying("needs {what}, which Haskap gives only on Linux and macOS",
                           what=known_saying(_WHAT[need]) if need in _WHAT else need))
    if need == "display":
        from harness.runtime import display

        return _said(display.problem())
    if need == "container":
        from harness.runtime import container

        return _said(container.problem())
    if need == "service-stack":
        # Each of its steps is a Haskap container sandbox, the whole stack held to one memory
        # limit: it needs both to work here.
        from harness.runtime import container, memory_limit

        return _said(container.problem() or memory_limit.problem())
    if need == "container-engine":
        # The engine starts each container as a Haskap container sandbox, held to a memory
        # limit: it needs both to work here.
        from harness.runtime import container, memory_limit

        return _said(container.problem() or memory_limit.problem())
    if need == "container-daemon":
        # The pinned Podman in a sandbox of its own, held to a memory limit
        # (harness.runtime.podman_engine); installed with the entry.
        from harness.runtime import memory_limit

        return _said(memory_limit.problem())
    if need == "machine-appliance":
        # Its appliance runs on a machine's OWN container daemon (real Docker, which gives each
        # container its own user), never on Haskap's single-UID daemon here: Haskap places it on a
        # disposable machine you add (harness.machines) that has the "docker" capability, and binds
        # that machine's daemon socket into the entry's jail there. So this computer's own jail does
        # not give it; a machine does (it is one of harness.entries.support.REMOTE_NEEDS).
        return kept(saying("needs a machine with a container daemon of its own (real Docker) to "
                           "run its appliance, which Haskap places on a machine you add in "
                           "Machines"))
    if need == "gpu":
        from harness.runtime import gpu

        return _said(gpu.problem())
    if need == "browser":
        # Its pinned browser is part of its installation; its jail needs bubblewrap and a
        # memory limit (harness.runtime.browser_relay).
        import shutil

        from harness.runtime import memory_limit

        if not shutil.which("bwrap"):
            return kept(saying("needs a browser in a sandbox of its own, and bubblewrap (bwrap) "
                               "is not installed"))
        why = memory_limit.problem()
        return kept(saying("needs a browser held to a memory limit, and {why}",
                           why=_said(why))) if why else ""
    raise ValueError(f"unknown sandbox need {need!r}")


# The reasons the runtime's own checks give (harness.runtime display, container, memory_limit,
# gpu: standard library only, since a machine runs them too, so they write their English as it
# is), each as the saying problem() keeps it with; the first that matches a reason as a whole,
# its {placeholders} standing for any words, says it.
_RUNTIME_REASONS = (
    N_("needs a virtual display, and bubblewrap (bwrap) is not installed to run it"),
    N_("needs a virtual display, and Xvfb is not installed here: installing the entry installs "
       "the pinned Xvfb {version}, or install the system's xvfb package"),
    N_("needs a virtual display, and Xvfb is not installed here: install the system's Xvfb "
       "package (xvfb on Debian and Ubuntu, xorg-x11-server-Xvfb on Fedora)"),
    N_("needs a container sandbox, and bubblewrap (bwrap) is not installed"),
    N_("needs a container sandbox, and bubblewrap could not be probed ({why})"),
    N_("needs a container sandbox, and bubblewrap cannot make an overlay root here (bubblewrap "
       "0.8 or later and Linux 5.11 or later): {why}"),
    N_("needs a container sandbox, and {why}"),
    N_("a memory limit the kernel holds needs Linux cgroups (a systemd scope), which macOS does "
       "not have"),
    N_("a memory limit needs systemd-run and systemctl, which are not installed"),
    N_("a memory limit needs this user's systemd manager (Haskap is not running in a slice of "
       "it)"),
    N_("a memory limit could not be set here ({why})"),
    N_("a memory limit could not be set here: {why}"),
    N_("a polled memory limit is Haskap's macOS limit; Linux uses a systemd scope"),
    N_("a memory limit could not be read on this Mac (libproc answered nothing)"),
    N_("a memory limit could not be read on this Mac ({why})"),
    N_("needs a GPU, and this computer has no GPU device this user may use (no /dev/dri render "
       "node, /dev/kfd or /dev/nvidia* it can open)"),
    N_("needs a GPU, and this PC has no hardware display adapter Windows lists (DXGI) for it"),
)


# Has this computer asked, beside whoever reads the catalog next, what takes a program each to find out: whether a memory
#   limit and a container can be had here. Asked once for this process (once.ever), so that is not waited for twice.
def ahead() -> None:
    from harness.runtime import container, memory_limit

    if sys.platform.startswith("linux"):
        for ask in (memory_limit.problem, container.problem):
            threading.Thread(target=ask, name="haskap-ask-computer", daemon=True).start()


# Returns: A reason of the runtime's own checks (``_RUNTIME_REASONS``) as its English, keeping
#   its saying; a reason none matches, and "", as it is.
def _said(text: str) -> str:
    import re

    if not text or hasattr(text, "say"):
        return text
    for t in _RUNTIME_REASONS:
        parts = re.split(r"\{(\w+)\}", t)
        rx = "".join(re.escape(x) if i % 2 == 0 else f"(?P<{x}>.*)"
                     for i, x in enumerate(parts))
        got = re.fullmatch(rx, text, re.DOTALL)
        if got:
            return kept({"t": t, "v": got.groupdict()})
    return text


# Why each need cannot be given on a Mac, plainly: what it is built from on Linux and why
# macOS has no unprivileged equivalent. Haskap never uses root or a privileged helper, and
# never weakens a jail to give a need: what macOS cannot hold natively runs in this Mac's
# Linux VM (harness.machines.local_vm), started as the person.
MAC_REFUSALS = {
    "display": N_("needs a virtual X display, which macOS does not have: Xvfb comes only with "
                  "XQuartz, whose installer needs an administrator, and Haskap installs nothing "
                  "with administrator rights"),
    "container": N_("needs its pinned Linux container image as its sandbox, and macOS cannot run "
                    "a Linux container natively"),
    "container-engine": N_("needs a container engine for the Linux containers it starts, and "
                           "macOS cannot run Linux containers natively"),
    "container-daemon": N_("needs a container daemon (Podman) for the Linux containers its skills "
                           "build and run, and macOS cannot run one natively"),
    "service-stack": N_("needs a server stack on its pinned Linux container images, and macOS "
                        "cannot run Linux containers natively"),
    "machine-appliance": N_("needs a machine with a container daemon of its own (real Docker) to "
                            "run its appliance; add a Linux machine in Machines and Haskap runs it "
                            "there, as this Mac runs no Linux containers natively"),
    "gpu": N_("needs a GPU passed into its sandbox, and macOS gives a sandboxed process no GPU "
              "device of its own (Haskap's macOS sandbox grants no GPU access)"),
}


# Returns: Why this Mac cannot give ``need`` ("" when it can). "browser": the relay's browser
#   is the signature-verified Google Chrome in a Seatbelt jail of its own under the Chrome
#   tool policy, held to a memory and process limit Haskap's trusted side polls
#   (harness.runtime.browser_relay, memory_limit.PolledLimit): it needs sandbox-exec, a
#   verifiable Chrome declared for this Mac (installed with the entry) and libproc's readings.
#   The Chrome policy's own kernel controls run when the browser starts. Every other need is
#   refused (MAC_REFUSALS).
# Errors: ValueError for a need Haskap does not have.
def mac_problem(need: str) -> str:
    if need not in NEEDS:
        raise ValueError(f"unknown sandbox need {need!r}")
    if need != "browser":
        return kept(known_saying(MAC_REFUSALS[need]))
    import os

    from harness.platform.macos import macos_seatbelt
    from harness.runtime import memory_limit, toolchain_install

    if not os.access(macos_seatbelt.SANDBOX_EXEC, os.X_OK):
        return kept(saying("needs a browser in a sandbox of its own, and this Mac's "
                           "sandbox-exec is missing"))
    why = toolchain_install.chrome_unavailable()
    if why:
        return kept(saying("needs a browser in a sandbox of its own (Google Chrome), and {why}",
                           why=why))
    why = memory_limit.polled_problem()
    return kept(saying("needs a browser held to a memory limit, and {why}",
                       why=_said(why))) if why else ""


# Why each need cannot be given on Windows, plainly: what it is built from on Linux and why
# Windows has no equivalent Haskap can use as an ordinary user, without Docker. Linux containers
# run only in this PC's Linux VM (harness.machines.windows_vm), where an entry that needs them
# runs (harness.entries.support asks it first).
WINDOWS_REFUSALS = {
    "container": N_("needs its pinned Linux container image as its sandbox, which Windows runs "
                    "only in this PC's Linux VM"),
    "container-engine": N_("needs a container engine for the Linux containers it starts, which "
                           "Windows runs only in this PC's Linux VM"),
    "container-daemon": N_("needs a container daemon (Podman) for the Linux containers its skills "
                           "build and run, which Windows runs only in this PC's Linux VM"),
    "service-stack": N_("needs a server stack on its pinned Linux container images, which Windows "
                        "runs only in this PC's Linux VM"),
    "machine-appliance": N_("needs a machine with a container daemon of its own (real Docker) to "
                            "run its appliance; add a Linux machine in Machines and Haskap runs it "
                            "there"),
}


# Returns: Why this Windows PC cannot give ``need`` ("" when it can): a display is a desktop
#   of the launch's own, and a browser the pinned Chrome Headless Shell in an AppContainer of its
#   own behind the relay (harness.runtime.browser_relay), which the Windows sandbox makes
#   wherever it runs; the GPU is given where this PC has a hardware display adapter
#   (harness.platform.windows.windows_gpu: an AppContainer reaches it through the graphics kernel); every
#   other need is refused for now (WINDOWS_REFUSALS).
# Errors: ValueError for a need Haskap does not have.
def windows_problem(need: str) -> str:
    if need not in NEEDS:
        raise ValueError(f"unknown sandbox need {need!r}")
    if need == "gpu":
        from harness.platform.windows import windows_gpu

        return _said(windows_gpu.problem())
    if need not in WINDOWS_REFUSALS:
        return ""
    return kept(known_saying(WINDOWS_REFUSALS[need]))


# Why a Mac cannot give what an entry's network needs beyond the allow-list way out: on Linux
# its jail's network namespace sends every connection to Haskap's gate whatever the program
# does; macOS has no network namespace, so a Mac jail's only way out is the proxy its proxy
# variables name (the way out on loopback, harness.platform.macos.macos_jail.LoopbackRelay), which a
# program may ignore.
MAC_NETWORK = {
    "web": N_("reads public web pages itself, which needs a Linux network namespace to send "
              "every connection its tools make through Haskap's checks; macOS has none, and a way "
              "out its tools could go around is not given"),
    "intercept": N_("has Haskap stand in for model hosts its tools hard-code, which needs a "
                    "Linux network namespace to send their connections to Haskap; macOS has none"),
}


# Returns: Why this computer cannot give ``m``'s network what it declares ("" when it can):
#   on macOS, public web pages (network.web: public) and interception (models.intercept or
#   pack.intercept) are refused (MAC_NETWORK); its own hosts (network.hosts) and a confirmed
#   target app go through the way out's proxy, which it is given. Nothing on Linux, nor on
#   Windows: an AppContainer is given no network of its own (no internetClient capability),
#   so its one way out is the forwarder to Haskap's gate, which its proxy variables name, and a
#   program that ignores them reaches nothing at all; the public web goes through it, checked
#   by the same gate as on Linux, and so do the model hosts its tools hard-code, stood in for
#   by the forwarder (harness.platform.windows.windows_forward). Its English, keeping its saying.
#   ``web`` False leaves its public web out of the question: a run that is not given it (an
#   entry point that drives Apple devices on a Mac, EntryPoint.apple_devices).
def network_problem(m: EntryManifest, web: bool = True) -> str:
    if sys.platform != "darwin":
        return ""
    words = MAC_NETWORK
    if web and getattr(getattr(m, "network", None), "web", "none") == "public":
        return kept(known_saying(words["web"]))
    if (tuple(getattr(getattr(m, "models", None), "intercept", ()) or ())
            or tuple(getattr(getattr(m, "pack", None), "intercept", ()) or ())):
        return kept(known_saying(words["intercept"]))
    return ""


_WHAT = {"display": N_("a virtual display"), "container": N_("a container sandbox"),
         "gpu": N_("a GPU passed into its sandbox"),
         "container-engine": N_("a container engine for the containers it starts"),
         "container-daemon": N_("a container daemon for the containers its skills build and "
                                "run"),
         "browser": N_("a browser in a sandbox of its own"),
         "service-stack": N_("a server stack of its own on its pinned images"),
         "machine-appliance": N_("a machine with a container daemon of its own (real Docker) for "
                                 "its appliance")}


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


# Returns: What ``m`` waits for that only the person can give it, in words: the accounts and the
#   vendor's sign-in it cannot do its main work without (account_use, pack.account: required
#   ones only), a licence it asks accepted before it is installed, and a GPU it is refused
#   without; [] for none. Read from its manifest alone, so it is the same on every computer
#   (problem and report say what THIS computer lacks). A model connection is not one, nor is
#   what Haskap installs itself with the entry (the pinned Xvfb for a display, the relay's
#   pinned browser, its programs).
def from_person(m: EntryManifest) -> list[str]:
    out = [f"an account ({a})" for a, use in sorted((getattr(m, "account_use", None) or {}).items())
           if use.required]
    account = getattr(getattr(m, "pack", None), "account", None)
    if account is not None and account.required:
        out.append(f"a sign-in ({account.name})")
    if getattr(getattr(m, "install", None), "accept", None) is not None:
        out.append("a licence accepted")
    if gpu_mode(m) == "required":
        out.append("a GPU")
    return out


# The sandbox needs built from containers, which a computer may not be able to give and whose
# pinned images are large.
CONTAINERS = ("container", "container-engine", "container-daemon", "service-stack")


# Returns: Everything ``m`` needs from outside beyond a model connection (from_person, then each
#   of its sandbox needs built from containers), in words; [] for an entry that runs on a model
#   connection alone. The entries the smaller install sizes prefer have none
#   (harness.setup_sizes, harness.entries.stars).
def external(m: EntryManifest) -> list[str]:
    return from_person(m) + [_WHAT[n] for n in (getattr(getattr(m, "sandbox", None), "needs", ())
                                                or ()) if n in CONTAINERS]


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
        from harness.runtime import deb_image

        # (Where its project publishes none for this platform, the image Haskap assembles in
        # its place from its lock: harness.runtime.deb_image.)
        for img in m.sandbox.engine_images:
            out.append(deb_image.pull_for(img))
    if "service-stack" in m.sandbox.needs and m.sandbox.stack is not None:
        from harness.runtime import container

        for img in m.sandbox.stack.images:
            out.append(container.pull(container.pin_of(img)))
    mac = sys.platform == "darwin"
    if sys.platform == "win32":
        # A display needs nothing installed (a desktop of the launch's own), and every other
        # need is refused on Windows (windows_problem): nothing to install for one.
        from harness.runtime import toolchain_install

        return [f"{name}: {toolchain_install.install_pinned_tool(name)}"
                for name in m.install.toolchains]
    if "display" in m.sandbox.needs and not mac:
        from harness.runtime import display

        out.append(display.install())
    elif "display" in m.sandbox.optional_needs and sys.platform.startswith("linux"):
        # Only where it can be had: the entry works without, showing no window.
        from harness.runtime import display

        try:
            out.append(display.install())
        except display.DisplayError as exc:
            out.append(f"No virtual display, so it shows no window here: {exc}")
    from harness.runtime import toolchain_install

    if "browser" in m.sandbox.needs and mac:
        # On a Mac the relay runs the signature-verified Google Chrome only
        # (harness.runtime.browser_relay.mac_browser), installed without sudo.
        out.append(f"Its browser: {toolchain_install.install_chrome()}")
    elif "browser" in m.sandbox.needs and not m.sandbox.browser:
        # The browser Haskap pins for its relay on every platform.
        out.append(f"Its browser: {toolchain_install.install_pinned_tool('relay_browser')}")
    for name in m.install.toolchains:
        out.append(f"{name}: {toolchain_install.install_pinned_tool(name)}")
    if "container-daemon" in (*m.sandbox.needs, *getattr(m.sandbox, "optional_needs", ())) \
            and sys.platform.startswith("linux"):
        # The container daemon's pinned Podman, and the Docker CLI and kind its runs call.
        from harness.entries.broker import DAEMON_TOOLS

        for tool in DAEMON_TOOLS.values():
            if tool not in m.install.toolchains:
                out.append(f"{tool}: {toolchain_install.install_pinned_tool(tool)}")
    return out
