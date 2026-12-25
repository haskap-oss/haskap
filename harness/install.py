# harness/install.py
# Purpose: Reports what this installation has and still needs, and starts or finds its running UI.
# Used by: harness.cli, harness.ui.server, harness.setup_cli.
#
# One source for setup's state, read by ./setup.sh (through `harness setup`),
# by `harness setup status` and by the page that ends setup and Settings
# (GET /api/install, harness.ui.server):
#   * Components: each thing Haskap uses on this computer, required or
#     optional, whether it is ready, why not, and whether setup can install it.
#     Required: Linux on x86-64 or ARM64 (or macOS on Apple silicon or Intel, where the
#     bubblewrap and Landlock rows are the native Seatbelt checks instead), git
#     (host_git.MIN_VERSION or later: where the
#     computer's is older, setup builds Haskap's own, harness.runtime.own_git, before
#     anything else), bubblewrap able to make a sandbox, and
#     Landlock ABI MIN_CONFINEMENT or later. Installed by setup, not needed to
#     start: Node, Codex, Kimi Code CLI, Claude Code, GitHub Copilot CLI, Antigravity CLI (the pinned
#     toolchains), Google Chrome, the
#     document readers (harness.documents.install, .runtime), tool search's model
#     (harness.tool_search.install, .runtime; without it search matches keywords) and voice
#     input (harness.voice: its engine and, on a fresh computer, the lightest model). Setup
#     installs those through harness.runtime.toolchain_install; one that fails
#     to install never fails the installation, and setup run again repairs it.
#   * Configuration: the owner's sign-in steps (the email that carries sign-in
#     codes, the owner's enrollment) read from harness.access. Model providers
#     are connected later, in the app.
#   * The UI service: `harness setup` starts `harness ui` in the background for
#     this checkout and records it (ui-<port>.json in the state directory), so
#     a second ./setup.sh finds it, and a port another program holds is told
#     apart from Haskap's own.

from __future__ import annotations

import contextlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from harness import paths as _paths
from harness.paths import config_dir, harness_root
from harness.runtime import file_lock
from harness.runtime.run_env import subprocess_env

DEFAULT_PORT = 8765
PORT_RANGE = range(8765, 8800)
START_SECONDS = 60
TOOLCHAINS = ("node", "codex", "kimi-code", "claude-code", "copilot", "antigravity")
# ("experiments" is installed only when asked for, by name: never by a plain setup run, so it is
# not one of components().)
INSTALLABLE = (*TOOLCHAINS, "chrome", "documents", "git", "voice", "ffmpeg", "incus", "ansible",
               "tool-search", "machine-map", "experiments", "busybox")


# One setup component's status as setup, the CLI and the page show it.
# state is "ready", "missing" or "unavailable" (cannot be used on this
# computer); detail says why not and what to do.
@dataclass
class Component:
    id: str
    name: str
    required: bool
    feature: str            # what it is for, in a few words
    state: str              # ready, missing, unavailable (cannot be used here)
    detail: str = ""        # why not, and what to do
    installable: bool = False
    version: str = ""
    needs: str = ""          # what is required, when the name shows what was found
    # The installed executable's sha256, checked against the one pinned for the
    # file itself (config/toolchains.yaml ``binary_sha256``), when one is.
    binary_sha256: str = ""

    # Returns: The component as a plain dict. Behind a desktop app (harness.desktop_host)
    #   its detail names the app's menu action instead of a ./setup.sh or sudo apt command.
    def view(self) -> dict:
        from harness import desktop_host

        out = asdict(self)
        out["detail"] = desktop_host.replace(self.detail, "install", f"{self.name} is not ready")
        return out


# ------------------------------------------------------------------ components

# Returns: The required platform component: ready on the machines config/toolchains.yaml pins
# tools for (toolchains.PLATFORMS): Linux on x86-64 or ARM64, and macOS on Apple silicon or
# Intel (the Mac app's native runtime).
def _platform() -> Component:
    from harness.runtime import toolchains

    system, machine = platform.system(), platform.machine()
    ok = (toolchains.system(), toolchains.machine()) in toolchains.PLATFORMS
    if sys.platform == "win32":
        from harness.platform.windows import windows_sandbox

        why = windows_sandbox.problem()
        name = {"aarch64": "Windows on Arm", "x86_64": "Windows on x64"}.get(
            toolchains.machine(), "Windows")
        return Component("platform", name, True, "Where Haskap runs",
                         "ready" if ok and not why else "unavailable", "" if ok and not why else
                         (why or f"This is Windows on {machine}. Haskap supports Windows 10 "
                          "(1809 or later) and 11 on x64 and Arm."),
                         version=f"Windows {platform.version()}")
    if toolchains.is_darwin():
        name = {"aarch64": "macOS on Apple silicon", "x86_64": "macOS on Intel"}.get(
            toolchains.machine(), "macOS")
        return Component("platform", name, True, "Where Haskap runs",
                         "ready" if ok else "unavailable", "" if ok else
                         f"This is macOS on {machine}. Haskap's Mac app supports Apple silicon "
                         "and Intel Macs only.", version=f"macOS {platform.mac_ver()[0]}".strip())
    return Component("platform", "Linux on x86-64 or ARM64", True, "Where Haskap runs",
                     "ready" if ok else "unavailable", "" if ok else
                     f"This is {system} on {machine}. Haskap is supported on Linux on "
                     "x86-64 and ARM64, and on macOS with its Mac app.",
                     version=f"{system} {platform.release()}")


# Returns: What to do when this Windows PC has no git, in the person's language: Git for Windows
#   in its default folder (Program Files), where every program in Haskap's sandbox may run it.
#   The Machines page's hint says the same (harness.machines.capabilities.setup_hint).
def windows_git() -> str:
    from harness.ui.words import tr

    return tr("Install Git for Windows (git-scm.com/downloads/win) in its default folder, "
              "Program Files, then check again.")


# Returns: The required git component, for the git Haskap runs (host_git): ready when it is
#   host_git.MIN_VERSION or later (Haskap's own build when setup made one, else the git on
#   PATH); missing and installable when the git on PATH is older or of unknown version and
#   Haskap's own is not built yet (./setup.sh builds it, harness.runtime.own_git); missing
#   when there is no git. On Windows a missing or too old git is installable where MinGit is
#   pinned for this PC (Haskap's own git there, own_git.install_windows; setup and the Windows
#   app install it); where it is not, it is Git for Windows to install (windows_git, in the
#   person's language).
def _git() -> Component:
    from harness.runtime import host_git, own_git

    feature = "Every run works in a git copy"
    pinned = str(own_git.declared().get("version") or "")
    try:
        system = host_git.on_path()
    except FileNotFoundError:
        system = ""
    old = host_git.version_problem(system) if system else "git is not installed"
    have = host_git.version_text(system) if system else ""
    if sys.platform == "win32" and system and not old:
        # A recent Git for Windows is the git that runs, before Haskap's own (host_git._found).
        return Component("git", "git", True, feature, "ready", version=have)
    own = own_git.binary()
    if own is not None and not host_git.version_problem(str(own)):
        name = f"git {pinned}, Haskap's own" + (f" (this computer's git {have} is too old)"
                                                if old and have else "")
        return Component("git", name, True, feature, "ready", version=pinned)
    windows_own = (sys.platform == "win32" and bool(pinned)
                   and not own_git.declared().get("unavailable"))
    if not system and windows_own:
        return Component("git", "git", True, feature, "missing",
                         "Not installed yet: setup installs it.", installable=True)
    if not system:
        return Component("git", "git", True, feature, "missing",
                         windows_git() if sys.platform == "win32" else
                         "Install Apple's command-line developer tools, which include git "
                         "(xcode-select --install)." if platform.system() == "Darwin" else
                         "Install git (Ubuntu or Debian: sudo apt install git).")
    if not old:
        return Component("git", "git", True, feature, "ready", version=have)
    if sys.platform == "win32":
        from harness.ui.words import tr

        return Component("git", "git", True, feature, "missing", tr(
            "Git for Windows {version} is older than Haskap needs: install the current Git for "
            "Windows (git-scm.com/downloads/win), then check again.",
            version=have or "(version unknown)"), installable=windows_own, version=have)
    return Component("git", "git", True, feature, "missing",
                     f"Too old ({have or 'version unknown'}); Haskap builds its own git {pinned} "
                     "from its checked source (./setup.sh).", installable=bool(pinned),
                     version=have)


# Returns: The required bubblewrap component, from
#   harness.runtime.sandbox.available(), with install advice when not ready.
def _sandbox() -> Component:
    from harness.runtime import sandbox

    if sys.platform == "win32":
        # Windows: every entry runs in an AppContainer and job of its own, usable once the
        # sandbox's controls all pass (harness.entries.support.windows_readiness).
        from harness.entries import support

        why = support.windows_readiness()
        return Component("bubblewrap", "Windows sandbox (AppContainer and job)", True,
                         "Every agent runs in it", "ready" if not why else "unavailable",
                         "" if not why else why + ". Agent runs stay off until it is "
                         "(harness sandbox-check shows each control).")
    ok, why = sandbox.available()
    if platform.system() == "Darwin":
        # sandbox.available() is the native Seatbelt backend's own check on macOS
        # (harness.platform.macos.macos_sandbox); no apt or AppArmor advice applies.
        return Component("bubblewrap", "macOS Seatbelt sandbox", True, "Every agent runs in it",
                         "ready" if ok else "unavailable", "" if ok else
                         "The macOS sandbox is not ready: " + (why or "its check did not pass")
                         + ". Agent runs stay off until it is.")
    detail = ""
    if not ok:
        detail = (why[:1].upper() + why[1:] + ". On Ubuntu or Debian: sudo apt install "
                  "bubblewrap. Where Ubuntu restricts user namespaces through AppArmor "
                  "(24.04), ./setup.sh says how to allow them.")
    return Component("bubblewrap", "bubblewrap sandbox", True, "Every agent runs in it",
                     "ready" if ok else "missing", detail)


# Returns: The required Landlock component: ready when the kernel's Landlock
#   ABI (harness.runtime.confine.abi()) is at least MIN_CONFINEMENT.
def _landlock() -> Component:
    from harness.record.events import MIN_CONFINEMENT
    from harness.runtime import confine

    if platform.system() == "Darwin":
        return _macos_confinement()
    if sys.platform == "win32":
        return _windows_confinement()
    have = confine.abi()
    ok = have >= MIN_CONFINEMENT
    return Component("landlock", f"Landlock ABI {have}", True,
                     "Confines what agent tools may write", "ready" if ok else "unavailable",
                     "" if ok else
                     f"This kernel ({platform.release()}) offers Landlock ABI {have}; Haskap "
                     f"needs {MIN_CONFINEMENT}, which Linux 6.12 and later have. Use a "
                     "newer kernel (Ubuntu: the HWE kernel, or a newer release).",
                     version=str(have), needs=f"{MIN_CONFINEMENT} or later")


# Returns: The required tool-confinement component on macOS, in place of Landlock (a Linux
#   kernel feature): ready only when the native confinement probe that runs check
#   (harness.runtime.confine_check.problems("terminal"), the Seatbelt denials actually tested)
#   reports no problem; unavailable with its problems otherwise, or when the probe fails.
def _macos_confinement() -> Component:
    from harness.runtime import confine_check

    feature = "Confines what agent tools may write"
    try:
        found = confine_check.problems("terminal")
    except Exception as exc:  # noqa: BLE001 - a failed probe is not readiness
        found = [f"the macOS confinement check could not run ({type(exc).__name__})"]
    return Component("landlock", "macOS tool confinement (Seatbelt)", True, feature,
                     "ready" if not found else "unavailable",
                     "" if not found else "Not verified on this Mac: " + "; ".join(found)[:600]
                     + ". Agent runs stay off until it is.")


# Returns: The required tool-confinement component on Windows, in place of Landlock: ready when
#   Haskap's own checks, git in agent-written copies and the archive reader can be confined
#   (each in a jail of its own, harness.platform.windows.windows_jail.confine_argv), that is when
#   confine_check.problems("terminal") finds nothing; unavailable with why otherwise.
def _windows_confinement() -> Component:
    from harness.runtime import confine_check

    feature = "Confines what agent tools may write"
    try:
        found = confine_check.problems("terminal")
    except Exception as exc:  # noqa: BLE001 - a failed probe is not readiness
        found = [f"the Windows confinement check could not run ({type(exc).__name__})"]
    return Component("landlock", "Windows tool confinement (AppContainer)", True, feature,
                     "ready" if not found else "unavailable",
                     "" if not found else "Not verified on this PC: " + "; ".join(found)[:600]
                     + ". Agent runs stay off until it is.")


# Returns: One pinned toolchain's component (an id in TOOLCHAINS): installed or
#   not and its pinned version; for Claude Code also its binary checked against
#   the pinned sha256 (_claude_code_detail()).
def _toolchain(cid: str) -> Component:
    from harness.runtime import toolchains

    if cid == "claude-code" and native_mac():
        return _native_claude()
    if cid == "codex" and native_mac():
        return _native_codex()
    decl = toolchains.declared()
    found, name, feature, key = {
        "node": (toolchains.node(), "Node", "Web application checks and the Kimi Code CLI",
                 "node"),
        "codex": (toolchains.codex(), "Codex", "Using a ChatGPT plan", "codex"),
        "kimi-code": (toolchains.kimi_code(), "Kimi Code CLI", "Kimi Code sign-in",
                      "kimi_code"),
        "claude-code": (toolchains.claude_code(), "Claude Code", "Using a Claude subscription or the GLM Coding Plan",
                        "claude_code"),
        "copilot": (toolchains.copilot(), "GitHub Copilot CLI", "Using a GitHub Copilot plan",
                    "copilot"),
        "antigravity": (toolchains.antigravity(), "Antigravity CLI",
                        "Signing in with Google (Antigravity)", "antigravity"),
    }[cid]
    version = str((decl.get(key) or {}).get("version") or "")
    why = toolchains.unavailable(decl.get(key) or {})
    if why and not found:
        # No pin for this machine (macOS without a darwin block): nothing can be installed.
        return Component(cid, f"{name} {version}".strip(), False, feature, "unavailable",
                         f"Not available on this computer: {why}.", version=version)
    detail = "" if found else ("Not installed yet: ./setup.sh installs it (a run that failed is "
                               "retried).")
    digest = ""
    if cid == "claude-code":
        detail, digest, found = _claude_code_detail(version, detail, found)
    return Component(cid, f"{name} {version}".strip(), False, feature,
                     "ready" if found else "missing", detail, installable=True,
                     version=version, binary_sha256=digest)


# Returns: True in the native Mac app (harness.desktop_host "native-macos"), whose
#   workflows run the publisher-verified Claude Code and Codex of
#   harness.subscription.native_claude / native_codex instead of the toolchains pins, and
#   whose page installs components itself (harness.runtime.app_install).
def native_mac() -> bool:
    from harness import desktop_host

    return desktop_host.kind() == desktop_host.NATIVE_MACOS


# What the native Mac app's page says a missing component needs: its in-app install.
_APP_INSTALL = "choose Install for it in Settings > System > Tools on this Mac"


# Returns: The Claude Code component of the native Mac app: native_claude's pinned version
#   (SUPPORTED_VERSION), ready when native_claude.find() finds Anthropic's published build
#   (sha256 and --version checked) in ~/.local/bin, Homebrew's prefixes or Haskap's data
#   folder; installable from Anthropic's origin into the data folder (native_claude.install).
def _native_claude() -> Component:
    from harness.subscription import native_claude

    version = native_claude.SUPPORTED_VERSION
    name, feature = f"Claude Code {version}", "Using a Claude subscription or the GLM Coding Plan"
    expected = native_claude.PUBLISHED_SHA256.get(platform.machine())
    if not expected:
        return Component("claude-code", name, False, feature, "unavailable",
                         f"Not available on this Mac: Haskap has verified no Claude Code {version} "
                         f"build for {platform.machine()}.", version=version)
    found = native_claude.find()
    if found is not None:
        return Component("claude-code", name, False, feature, "ready", installable=True,
                         version=version, binary_sha256=expected)
    return Component("claude-code", name, False, feature, "missing",
                     f"Not installed: Anthropic's published Claude Code {version} for macOS was not "
                     "found in ~/.local/bin, /opt/homebrew/bin, /usr/local/bin or Haskap's data "
                     f"folder. To install it, {_APP_INSTALL}: Haskap downloads it from "
                     "downloads.claude.ai and checks its size and sha256 (or install it with "
                     "Anthropic's own installer). Then sign in to it in Terminal.",
                     installable=True, version=version)


# Returns: The Codex component of the native Mac app: native_codex's pinned version, ready
#   when native_codex.find() finds the pinned executable (sha256 checked); installable from
#   the npm registry into the data folder (native_codex.install) on Apple silicon only.
def _native_codex() -> Component:
    from harness.subscription import native_codex

    version = native_codex.VERSION
    name, feature = f"Codex {version}", "Using a ChatGPT plan"
    if platform.machine() != "arm64":
        return Component("codex", name, False, feature, "unavailable",
                         f"Not available on this Mac: Haskap pins Codex {version} for Apple "
                         "silicon only.", version=version)
    if native_codex.find() is not None:
        return Component("codex", name, False, feature, "ready", installable=True,
                         version=version, binary_sha256=native_codex.BINARY_SHA256)
    return Component("codex", name, False, feature, "missing",
                     f"Not installed: to install it, {_APP_INSTALL}: Haskap downloads OpenAI's "
                     f"npm package for Codex {version} and checks its SHA-512 and the "
                     "executable's sha256.", installable=True, version=version)


# Checks Claude Code beyond being installed.
# Returns: (detail, binary sha256 or "", found). found becomes None (not
#   ready) when the installed binary's sha256 differs from the pin, or when only
#   an earlier version is installed.
def _claude_code_detail(version: str, detail: str, found) -> tuple[str, str, object]:
    from harness.runtime import toolchains

    if found:
        check = toolchains.verify_binary("claude_code")
        if check and check["ok"] is False:
            changed = (f"Its binary ({check['path']}) has sha256 {check['sha256']}, not the "
                       f"published {check['expected']}: ./setup.sh install claude-code installs "
                       "it again.")
            return changed, check["sha256"], None
        return "", check["sha256"] if check and check["ok"] else "", found
    earlier = toolchains.earlier_claude_code()
    if earlier:
        update = (f"Claude Code {earlier[0]['version']} is installed; this Haskap runs {version}: "
                  "./setup.sh install claude-code installs it beside the earlier one (sign-ins "
                  "and settings are kept).")
        return update, "", None
    return detail, "", None


# Returns: The optional Google Chrome component; installable (and "missing"
#   rather than "unavailable") on a Mac, on Windows, and on Debian or Ubuntu with apt-get.
def _chrome() -> Component:
    from harness.runtime import toolchain_install

    refused = toolchain_install.chrome_unavailable()
    where = "PC" if sys.platform == "win32" else "Mac"
    if refused:
        # macOS or Windows with no verifiable Chrome declared: none is downloaded and browser
        # roles stay off.
        return Component("chrome", "Google Chrome", False, "Browser roles", "unavailable",
                         f"Browser roles are off on this {where}: {refused}.")
    ok = toolchain_install.chrome_installed()
    if sys.platform == "win32":
        # A Chrome the person installed, once Google's signature on it is checked; else the
        # pinned one, into the toolchains from Google's offline installer (never run, no
        # administrator).
        return Component("chrome", "Google Chrome", False, "Browser roles",
                         "ready" if ok else "missing",
                         "" if ok else "Not installed yet, or not signed by Google: setup "
                                       "installs the pinned Google Chrome from Google's own "
                                       "installer, without running it, after checking its "
                                       "sha256 and Google's signature.",
                         installable=True)
    if platform.system() == "Darwin":
        # Installed into the toolchains from Google's signed, notarized disk image (no sudo).
        return Component("chrome", "Google Chrome", False, "Browser roles",
                         "ready" if ok else "missing",
                         "" if ok else "Not installed yet: setup installs Google Chrome from "
                                       "Google's signed disk image after checking its signature.",
                         installable=True)
    here = Path("/etc/debian_version").exists() and shutil.which("apt-get") is not None
    return Component("chrome", "Google Chrome", False, "Browser roles",
                     "ready" if ok else "missing" if here else "unavailable",
                     "" if ok else "Not installed yet: ./setup.sh installs it (a run "
                                   "that failed is retried)." if here
                     else "Setup installs Google Chrome on Debian and Ubuntu only; install it "
                          "from google.com/chrome to use the browser roles.",
                     installable=here)


# Returns: The document readers component (harness.documents.runtime.preflight), installed by
#   ./setup.sh as the toolchains are: ready, or missing with what is wrong and what to run.
def _documents() -> Component:
    from harness.documents import runtime as doc_runtime

    pre = doc_runtime.preflight()
    versions = pre.get("versions") or {}
    said = pre["detail"].removeprefix("Document readers: ")
    return Component("documents", "Document readers", False, "Reading PDF and Excel files",
                     "ready" if pre["state"] == "ready" else "missing",
                     "" if pre["state"] == "ready" else said[:1].upper() + said[1:],
                     installable=True,
                     version=" ".join(f"{k} {versions[k]}" for k in ("pypdf", "openpyxl")
                                      if versions.get(k)))


# Returns: The tool search component (harness.tool_search.runtime.preflight), installed by
#   ./setup.sh unless --required-only: ready, missing (search then matches keywords) or
#   unavailable where it is not pinned for this computer.
def _tool_search() -> Component:
    from harness.tool_search import runtime as ts_runtime

    pre = ts_runtime.preflight()
    model = ts_runtime.declared().get("model") or {}
    state = {"ready": "ready", "not_installed": "missing"}.get(pre["state"], "unavailable")
    return Component("tool-search", "Tool search", False,
                     "Finding the right skill in the catalog",
                     state, "" if state == "ready" else pre["detail"],
                     installable=state != "unavailable",
                     version=f"{model.get('name', '')} {str(model.get('revision', ''))[:12]}"
                     .strip())


# Returns: The map of the person's machines (harness.machines.map_app: files only), installed with
#   every size: ready or missing (Settings, Machines then shows a list, and downloads it).
def _machine_map() -> Component:
    from harness.machines import map_app

    ready = map_app.find() is not None
    return Component("machine-map", "Map of your machines", False,
                     "Seeing your machines and what runs on each",
                     "ready" if ready else "missing", "" if ready else "Not installed yet: setup installs it.",
                     installable=True, version=str(map_app.declared().get("version") or ""))


# Returns: The voice input component (harness.voice.runtime.preflight: files only, nothing runs):
#   ready, missing, or unavailable where the speech engine cannot run (no build for this computer,
#   too little memory).
def _voice() -> Component:
    from harness.voice import runtime as voice_runtime

    pre = voice_runtime.preflight()
    state = {"ready": "ready", "not_installed": "missing"}.get(pre["state"], "unavailable")
    return Component("voice", "Voice input", False, "Talking instead of typing, on this computer",
                     state, "" if state == "ready" else pre["detail"],
                     installable=state != "unavailable",
                     version=f"{pre['engine']}, {pre['model']}" if state == "ready" else "")


# Returns: Windows: the BusyBox component, the POSIX shell that commands in Haskap's workspace run
#   in there (harness.runtime.toolchain_install.install_busybox).
def _busybox() -> Component:
    from harness.runtime import toolchains

    decl = toolchains.declared().get("busybox") or {}
    version = str(decl.get("version") or "")
    found = toolchains.busybox()
    why = toolchains.unavailable(decl)
    if why and not found:
        return Component("busybox", f"BusyBox {version}".strip(), False,
                         "Running commands in Haskap's workspace", "unavailable",
                         f"Not available on this computer: {why}.", version=version)
    return Component("busybox", f"BusyBox {version}".strip(), False,
                     "Running commands in Haskap's workspace", "ready" if found else "missing",
                     "" if found else "Not installed yet: setup installs it.", installable=True,
                     version=version)


# Returns: Every component, required ones first.
def components() -> list[Component]:
    return [_platform(), _git(), _sandbox(), _landlock(),
            *(_toolchain(c) for c in TOOLCHAINS), _chrome(), _documents(), _tool_search(),
            _machine_map(), _voice(), *([_busybox()] if sys.platform == "win32" else [])]


# Returns: The required components that are not ready (from found, or from a
#   fresh components() check).
def missing_required(found: list[Component] | None = None) -> list[Component]:
    return [c for c in (found or components()) if c.required and c.state != "ready"]


# Installs one installable component (installing Node first for kimi-code when it
# is missing).
# Inputs: wait applies to Claude Code only: seconds to wait for the Claude Code
#   sessions Haskap started to finish first.
# Returns: (installed, a line saying what happened). A part this computer cannot run
#   (toolchain_install.CannotRun) is (True, the reason): left out, which is no failure. Installation failures
#   (InstallError, OSError, URLError, SubprocessError) become (False, reason);
#   other exceptions propagate.
# Side effects: Downloads and installs files through
#   harness.runtime.toolchain_install.
def install_component(cid: str, *, wait: float = 0) -> tuple[bool, str]:
    from harness.runtime import toolchain_install

    fn = toolchain_install.INSTALLERS.get(cid)
    if fn is None:
        return False, f"{cid}: setup cannot install this"
    if cid in ("claude-code", "codex") and native_mac():
        # The native Mac app runs the publisher-verified CLIs of native_claude / native_codex.
        from harness.subscription import native_claude, native_codex

        fn = native_claude.install if cid == "claude-code" else native_codex.install
        try:
            return True, fn()
        except toolchain_install.InstallError as exc:
            return False, f"{cid}: {exc}"
        except (OSError, urllib.error.URLError, subprocess.SubprocessError) as exc:
            return False, (f"{cid}: the download or installation was interrupted "
                           f"({type(exc).__name__}: {str(exc)[:200]}); try again")
    if cid == "claude-code":
        try:
            line = toolchain_install.install_claude_code(wait=wait)
        except toolchain_install.InstallError as exc:
            return False, f"{cid}: {exc}"
        except (OSError, urllib.error.URLError, subprocess.SubprocessError) as exc:
            return False, (f"{cid}: the download or installation was interrupted "
                           f"({type(exc).__name__}: {str(exc)[:200]}); run ./setup.sh again to "
                           "retry it")
        ok, said = _after_claude_code(line)
        return ok, _with_pruned(ok, said)
    if cid == "kimi-code":
        from harness.runtime import toolchains

        if toolchains.node() is None:
            # The Kimi Code CLI runs on the pinned Node.
            ok, line = install_component("node")
            if not ok:
                return False, f"{cid}: needs Node first, which did not install ({line})"
    if cid == "documents" and platform.system() in ("Darwin", "Windows"):
        from harness.runtime import toolchains

        if toolchains.pinned_uv() is None:
            # The Mac and Windows have no setup.sh to install the pinned uv they are installed
            # with; an unpinned uv on PATH (Homebrew's) is not used for them there.
            ok, line = install_component("uv")
            if not ok:
                return False, f"{cid}: needs the pinned uv first, which did not install ({line})"
    try:
        line = fn()
        return True, _with_pruned(cid in PRUNED_AFTER, line)
    except toolchain_install.CannotRun as exc:
        return True, str(exc)
    except toolchain_install.InstallError as exc:
        return False, f"{cid}: {exc}"
    except (OSError, urllib.error.URLError, subprocess.SubprocessError) as exc:
        return False, (f"{cid}: the download or installation was interrupted "
                       f"({type(exc).__name__}: {str(exc)[:200]}); run ./setup.sh again to "
                       "retry it")


# The components whose earlier versions are removed once the pinned one is installed.
PRUNED_AFTER = ("node", "codex", "kimi-code", "claude-code", "copilot", "antigravity")


# Returns: ``line`` with what toolchain_install.prune_superseded removed appended, when ``done``.
def _with_pruned(done: bool, line: str) -> str:
    if not done:
        return line
    from harness.runtime import toolchain_install

    try:
        said = toolchain_install.prune_superseded()
    except OSError:
        said = ""
    return f"{line}; {said}" if said else line


# Checks a Claude Code installation: the binary against its pinned sha256, the
# version it reports in its sandbox (fresh installs only), and, when the Claude
# sign-in's account record was read with another version, reads the sign-in
# again (`claude auth status`, no model request). The GLM Coding Plan's key and
# configuration are not touched.
# Returns: (ok, lines joined for the terminal); False when the binary is not
#   found, its sha256 differs, or its reported version differs.
# Side effects: Runs Claude Code; may update the Claude sign-in record through
#   harness.subscription.claude_signin.status().
def _after_claude_code(line: str) -> tuple[bool, str]:
    from harness.runtime import toolchains
    from harness.subscription import claude_code as cc

    found = toolchains.claude_code()
    check = toolchains.verify_binary("claude_code")
    if found is None or check is None:
        return False, f"claude-code: {line}; but it is not found where it was installed"
    if check["ok"] is False:
        return False, (f"claude-code: {check['path']} has sha256 {check['sha256']}, not the "
                       f"pinned {check['expected']}")
    lines = [line]
    fresh = "is installed at" not in line
    if check["ok"] and fresh:
        lines.append(f"binary sha256 {check['sha256']}, as pinned")
    if fresh:
        try:
            reported = cc.version()
        except (cc.Unavailable, OSError, subprocess.SubprocessError) as exc:
            lines.append(f"its own version report was not read here ({str(exc)[:160]})")
        else:
            if reported != found["version"]:
                return False, (f"claude-code: the installed binary reports version {reported!r}, "
                               f"not {found['version']}")
            lines.append(f"reports version {reported} in its sandbox")
    from harness.subscription import claude_signin

    acc = claude_signin.account()
    if acc and acc.get("cli_version") != found["version"]:
        try:
            now = claude_signin.status()
        except (cc.Unavailable, OSError, subprocess.SubprocessError) as exc:
            lines.append("the Claude sign-in was not read again here; Settings, Models, "
                         f"Check sign-in reads it ({str(exc)[:160]})")
        else:
            state = now.get("auth_state", "not_connected")
            lines.append(f"Claude sign-in read again with Claude Code {found['version']}: {state}"
                         + (f" ({now['subscription']})" if now.get("subscription") else ""))
    return True, "\n    ".join(lines)


# Returns: The components (only the ids in only, when given) as terminal lines
#   with a status mark, plus detail for one not ready and the binary sha256 for
#   a ready one that has it.
def report(found: list[Component], *, only=None) -> str:
    marks = {"ready": "ok  ", "missing": "--  ", "unavailable": "!!  "}
    lines = []
    for c in found:
        if only and c.id not in only:
            continue
        what = (f"{c.needs} required" if c.needs else "required") if c.required else c.feature
        lines.append(f"  {marks.get(c.state, '?   ')}{c.name} ({what})"
                     + (f"\n        {c.detail}" if c.detail and c.state != "ready" else "")
                     + (f"\n        binary sha256 {c.binary_sha256}, as pinned"
                        if c.binary_sha256 and c.state == "ready" else ""))
    return "\n".join(lines)


# ------------------------------------------------------------------ configuration

# Builds the owner's sign-in setup steps: saved settings (only when malformed),
# the email for sign-in codes, and the owner.
# Inputs: port is ignored (the steps are the same at every address).
# Returns: Dicts with id, title, state ("done", "todo" or "broken") and
#   problems. Never a secret.
def config_steps(port: int | None = None) -> list[dict]:
    from harness.access import config, owner

    del port                                   # the same at every address
    cfg, malformed = config.load_checked()
    own = owner.load()
    # (An owner without sign-in is emailed no code: harness.access.owner, local.)
    local = own is not None and own.local
    mail = [] if local else config.mail_problems(cfg.mail)
    owner_problems = []
    if own is None:
        owner_problems = [("No owner is set up yet: ./setup.sh opens the owner's setup in the "
                           "browser.")]
    elif not (own.has_password or local):
        owner_problems = ["The owner has no password: run ./setup.sh recover-owner."]
    steps = [
        {"id": "mail", "title": "Email for sign-in codes",
         "state": "done" if not mail else ("broken" if cfg.mail.transport else "todo"),
         "problems": mail + ([] if not mail or own is not None else
                             ["The setup page asks for a Gmail app password when you add sign-in."])},
        {"id": "owner", "title": "Owner", "state": "todo" if owner_problems else "done",
         "problems": owner_problems},
    ]
    if malformed:
        steps.insert(0, {"id": "config", "title": "Saved settings", "state": "broken",
                         "problems": [malformed]})
    return steps


# ------------------------------------------------------------------ the UI service

# Returns: Haskap's state folder (harness.paths.state_dir()).
def state_dir() -> Path:
    return _paths.state_dir()


# Returns: install.json in the settings folder: this installation's choices
#   (the UI port). No secret.
def install_path() -> Path:
    return config_dir() / "install.json"


# Returns: The port saved in install.json when it is 1024 to 65535, else None.
def saved_port() -> int | None:
    try:
        port = int(json.loads(install_path().read_text(encoding="utf-8")).get("port"))
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return port if 1024 <= port <= 65535 else None


# Returns: The saved port, else DEFAULT_PORT (8765).
def default_port() -> int:
    return saved_port() or DEFAULT_PORT


# Saves port in install.json (0600, atomic), keeping its other keys.
def save_port(port: int) -> None:
    from harness.access import files

    data = files.read_json(install_path())
    data.update(version=1, port=int(port))
    files.write_json(install_path(), data)


# Returns: The record of the UI started on port (ui-<port>.json).
def service_path(port: int) -> Path:
    return state_dir() / f"ui-{int(port)}.json"


# Returns: The log of the UI started on port (ui-<port>.log).
def log_path(port: int) -> Path:
    return state_dir() / f"ui-{int(port)}.log"


# Returns: The process's argv from /proc, or [] when it cannot be read.
def _cmdline(pid: int) -> list[str]:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return []


# Returns: The process's working directory from /proc, or "" when unreadable.
def _cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


# Listening addresses that 127.0.0.1 reaches, as `ss` prints them.
_LOOPBACK_REACHED = {"127.0.0.1", "0.0.0.0", "*", "[::]", "[::ffff:127.0.0.1]"}


# Finds the process listening on a port that 127.0.0.1 reaches, from the
# socket table (`ss -ltnpH`), so no connection is made to another program's
# port; a connection is tried only when ss cannot run.
# Returns: The pid; -1 when the port is held but the pid is not visible (or ss
#   failed and a connection succeeded); None when nothing listens.
def listener(port: int) -> int | None:
    if sys.platform == "win32":
        # Windows: the TCP table names each listening socket's process.
        from harness.platform.windows import windows_process

        return windows_process.listener(int(port))
    try:
        done = subprocess.run(["ss", "-ltnpH", f"sport = :{int(port)}"], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=5, check=False, env=subprocess_env())
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is None or done.returncode != 0:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
                pass
        except OSError:
            return None
        return -1
    for line in done.stdout.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        host = fields[3].rsplit(":", 1)[0].split("%", 1)[0]
        if host not in _LOOPBACK_REACHED:
            continue
        for part in line.split("pid=")[1:]:
            digits = "".join(ch for ch in part if ch.isdigit() or ch == ",").split(",")[0]
            if digits.isdigit():
                return int(digits)
        return -1
    return None


# Returns: The inodes of the TCP sockets listening on port, from /proc/net/tcp
#   and /proc/net/tcp6 (this network namespace).
def _listening_inodes(port: int) -> set[str]:
    out = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(table).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) > 9 and f[3] == "0A" and f[9] != "0" \
                    and int(f[1].rpartition(":")[2], 16) == int(port):
                out.add(f[9])
    return out


# Returns: True when process pid itself holds a socket listening on port (one of
#   its open descriptors is that socket); False when it holds none or cannot be read.
def _holds_port(pid: int, port: int) -> bool:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process

        return windows_process.listener(int(port)) == int(pid)
    want = {f"socket:[{i}]" for i in _listening_inodes(port)}
    try:
        names = os.listdir(f"/proc/{pid}/fd")
    except OSError:
        return False
    for fd in names:
        try:
            if os.readlink(f"/proc/{pid}/fd/{fd}") in want:
                return True
        except OSError:
            continue
    return False


# Returns: The HASKAP_HOME in process pid's environment (resolved), or "" when it has none or it
#   cannot be read.
def _home_of(pid: int) -> str:
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return ""
    for item in env:
        if item.startswith(b"HASKAP_HOME="):
            value = item[len(b"HASKAP_HOME="):].decode(errors="replace")
            return os.path.realpath(value) if value else ""
    return ""


# Returns: True when pid's command line names harness.cli, ui and the port, and it is this
#   Haskap: its working directory is this checkout (root), or (when this process has a
#   HASKAP_HOME) it serves the same Haskap home from another folder, as an earlier version the
#   desktop app unpacked into a folder of its own does (from_elsewhere).
def is_haskap_ui(pid: int, port: int, root: Path | None = None) -> bool:
    root = Path(root or harness_root()).resolve()
    if sys.platform == "win32":
        return _windows_ui(pid, port, root)
    cmd = _cmdline(pid)
    if not ("harness.cli" in cmd and "ui" in cmd and str(int(port)) in cmd):
        return False
    return _cwd(pid) == str(root) or from_elsewhere(pid, root)


# Windows: is_haskap_ui there, where another process's working directory cannot be read. True
#   when pid's command line names harness.cli, ui and the port, and it is the process this
#   checkout's ui-<port>.json records (its pid and creation time) or descends from it (a
#   virtual environment's python.exe is a launcher with the interpreter as its child).
def _windows_ui(pid: int, port: int, root: Path) -> bool:
    from harness.platform.windows import windows_process
    from harness.runtime import run_control

    cmd = windows_process.cmdline(int(pid))
    if not ("harness.cli" in cmd and " ui" in cmd and str(int(port)) in cmd):
        return False
    try:
        rec = json.loads(service_path(port).read_text(encoding="utf-8"))
        mine, start = int(rec["pid"]), str(rec["start"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if Path(str(rec.get("checkout") or "")).resolve() != root:
        return False
    st = run_control.proc_stat(mine)
    if st is None or st["start"] != start:
        return False
    return int(pid) == mine or int(pid) in windows_process.descendants(mine, start)


# Returns: True when pid serves this process's HASKAP_HOME from a folder other than root (an
#   earlier version of the desktop app's Haskap, its own copy of the code).
def from_elsewhere(pid: int, root: Path | None = None) -> bool:
    root = Path(root or harness_root()).resolve()
    mine = os.environ.get("HASKAP_HOME") or ""
    return bool(mine) and _cwd(pid) != str(root) and _home_of(pid) == os.path.realpath(mine)


# Returns: The first port in PORT_RANGE where this checkout's UI listens,
#   however it was started, or None.
def running_port() -> int | None:
    for port in PORT_RANGE:
        pid = listener(port)
        if pid is not None and pid > 0 and is_haskap_ui(pid, port):
            return port
    return None


# Returns: True when GET /healthz on 127.0.0.1:port answers JSON with ok true.
def healthy(port: int, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/healthz",
                                    timeout=timeout) as resp:
            return json.loads(resp.read(1000)).get("ok") is True
    except (OSError, ValueError):
        return False


# Returns: This checkout's UI record on port when it is running (the saved
#   ui-<port>.json when its pid matches the listener, else {pid, port}), or
#   None.
def running(port: int) -> dict | None:
    pid = listener(port)
    if pid is None or pid <= 0 or not is_haskap_ui(pid, port):
        return None
    try:
        rec = json.loads(service_path(port).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    if rec.get("pid") != pid:
        rec = {"pid": pid, "port": int(port)}
    return rec


# Returns: pids of the UI's long-lived idle service helpers, which it keeps as direct children
#   after use with no run or conversation under way, so busy() does not count them: the Kimi Code
#   server and the tool search's worker (harness.tool_search.worker, kept loaded between
#   searches). Empty when none is recorded for this UI or a record cannot be read.
def _idle_helpers(ui_pid: int) -> set[int]:
    found: set[int] = set()
    # (A record that is missing or cannot load is no helper to skip.)
    with contextlib.suppress(Exception):
        from harness.subscription import kimi_server

        rec = kimi_server._record()
        helper = int(rec.get("pid") or 0)
        if helper > 1 and rec.get("owner") == ui_pid and kimi_server._alive(rec):
            found.add(helper)
    with contextlib.suppress(Exception):
        from harness.tool_search import worker

        search = worker.idle_helper(ui_pid)
        if search:
            found.add(search)
    return found


# Returns: True when the UI process has a child that is not a zombie and is not
# one of its idle service helpers (a run or a conversation's turn is under way),
# or when neither /proc nor ps can be read. The Kimi Code server is a direct child that lingers up
# to IDLE_SECONDS (harness.subscription.kimi_server) after a sign-in or usage
# read with nothing else running; it is not a run or a conversation, so it does
# not make the UI busy. Read from /proc on Linux (a minimal Debian has no procps), with
# `ps -A` (BSD and procps both take it) where there is no /proc, as on macOS.
def busy(pid: int) -> bool:
    children = _children(pid)
    if children is None:
        return True
    helpers = _idle_helpers(pid)
    return any(child not in helpers for child in children)


# Returns: The pids of ``pid``'s children that are not zombies, or None when they cannot be read.
def _children(pid: int) -> list[int] | None:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process

        try:
            return [c for c, parent in windows_process.parents().items() if parent == int(pid)]
        except OSError:
            return None
    rows: list[tuple[str, str, str]] = []
    if os.path.isdir("/proc/self"):
        try:
            names = [n for n in os.listdir("/proc") if n.isdigit()]
        except OSError:
            return None
        for name in names:
            try:
                with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as f:
                    stat = f.read()
            except OSError:
                continue   # ended while listing
            # "pid (comm) state ppid ...": comm may hold spaces or parentheses.
            fields = stat.rpartition(")")[2].split()
            if len(fields) >= 2:
                rows.append((name, fields[1], fields[0]))
    else:
        try:
            proc = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,stat="], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=5, check=False, env=subprocess_env())
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3:
                rows.append((parts[0], parts[1], parts[2]))
    return [int(p) for p, ppid, state in rows
            if ppid == str(pid) and not state.startswith(("Z", "X")) and p.isdigit()]


# Returns: preferred when nothing listens there, else the first free port in
#   PORT_RANGE, else None.
def free_port(preferred: int) -> int | None:
    for port in (preferred, *PORT_RANGE):
        if listener(port) is None:
            return port
    return None


# Returns: The checkout's short HEAD commit, or "" when git cannot say.
def _commit(root: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
                              env=subprocess_env()).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


# A UI log past this many bytes is kept as <log>.1 (replacing an earlier one) before a new start
# appends to a fresh log, so restarts never grow it without limit.
LOG_KEEP_BYTES = 20 * 1024 * 1024


# Moves ``path`` aside to ``path.1`` when it is larger than LOG_KEEP_BYTES (a missing one is left).
# Side effects: Renames the file. A process still writing to the old file keeps writing to it.
def keep_log_size(path: Path) -> None:
    try:
        if path.stat().st_size > LOG_KEEP_BYTES:
            file_lock.replace(path, path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass


# Starts `python -m harness.cli ui --port <port>` for this checkout in the
# background (a new session, output to ui-<port>.log), records it in
# ui-<port>.json (its pid with its kernel start time and boot id, read while it
# is still this process's child), and waits up to START_SECONDS for /healthz.
# Returns: The service record.
# Errors: Raises RuntimeError when the process exits while starting (with the
#   log's last lines) or does not answer in time.
def start(port: int, *, extra_args: list[str] = ()) -> dict:
    root = harness_root()
    state_dir().mkdir(parents=True, exist_ok=True)
    keep_log_size(log_path(port))
    log = open(log_path(port), "ab")  # noqa: SIM115 - handed to the child for its life
    argv = [sys.executable, "-m", "harness.cli", "ui", "--port", str(int(port)), *extra_args]
    if sys.platform == "win32":
        # Windows has no session to leave: the UI is started with no console (closing the
        # terminal setup ran in would end it otherwise) and, where the terminal's job allows,
        # outside that job (a terminal may end its job's processes when it closes).
        detached = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        tries = [{"creationflags": detached | subprocess.CREATE_BREAKAWAY_FROM_JOB},
                 {"creationflags": detached}]
    else:
        tries = [{"start_new_session": True}]
    for n, flags in enumerate(tries):
        try:
            proc = subprocess.Popen(argv, cwd=str(root), stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT,
                                    env=subprocess_env({**os.environ, "PYTHONUNBUFFERED": "1"},
                                                       cwd=root), **flags)
            break
        except PermissionError:         # the terminal's job allows no breakaway
            if n == len(tries) - 1:
                raise
    log.close()
    from harness.runtime import run_control

    ident = run_control.identify(proc.pid)
    rec = {"version": 1, "pid": proc.pid, "port": int(port), "checkout": str(root),
           "commit": _commit(root), "started_at": time.time(), "log": str(log_path(port)),
           **({"start": ident.start, "boot": ident.boot} if ident else {})}
    from harness.access import files

    files.write_json(service_path(port), rec)
    deadline = time.time() + START_SECONDS
    while time.time() < deadline:
        if proc.poll() is not None:
            tail = log_path(port).read_text(errors="replace", encoding="utf-8").splitlines()[-5:]
            raise RuntimeError("Haskap stopped while starting: " + " | ".join(tail)[-600:])
        if healthy(port, timeout=1):
            return rec
        time.sleep(0.3)
    raise RuntimeError(f"Haskap did not answer on port {port} within {START_SECONDS} seconds; "
                       f"see {log_path(port)}")


# Sends SIGTERM to this checkout's UI on port, waits up to wait seconds for the
# port to close, and removes its service record once the UI is gone or this stop
# signalled it. The UI's identity (pid and start time) is read first; then that
# process must itself hold the socket listening on the port (/proc, not the name
# or command line) and work in this checkout, its command line naming the UI as
# an extra check. The signal goes only to that identity (run_control.send),
# never to a process that took its pid. A UI that fails any check is not
# signalled, and its record is kept so a process still running is not orphaned.
# Returns: True when the port is free afterwards; False when no UI of this
#   checkout was running there, or one is still running that could not be stopped.
def stop(port: int, *, wait: float = 20) -> bool:
    from harness.runtime import run_control

    rec = running(port)
    if rec is None:
        return False
    pid = int(rec["pid"])
    ident = run_control.identify(pid)
    signalled = ident is not None and _holds_port(pid, port) and is_haskap_ui(pid, port)
    if signalled:
        run_control.send(ident, signal.SIGTERM)
        deadline = time.time() + wait
        while time.time() < deadline and listener(port) is not None:
            time.sleep(0.2)
    gone = listener(port) is None
    # Keep the record of a UI that is still running and could not be signalled
    # (its identity, port hold or command line did not check out): deleting it
    # would orphan the live process, so a later start could not find and stop it.
    if gone or signalled:
        service_path(port).unlink(missing_ok=True)
    return gone
