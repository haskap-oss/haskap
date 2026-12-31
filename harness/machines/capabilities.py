# harness/machines/capabilities.py
# Purpose: What this PC can give the agents' profiles and the measurement runs (bubblewrap,
#   git, python3, Chrome, Docker, Node, the document readers), and what to do for
#   one it lacks. On Windows "bubblewrap" is Haskap's Windows sandbox (an AppContainer and job),
#   as it is the Seatbelt sandbox on a Mac.
# Used by: harness.compute.resources, harness.ui.server (Settings, Machines), tests.

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from harness.runtime import once
from harness.runtime.language import kept
from harness.ui.words import N_, known_saying, saying

# What a capability needs on a host, as programs on its PATH.
CAPABILITIES = {
    "bubblewrap": ["bwrap"],
    "git": ["git"],
    "python3": ["python3"],
    # The browser roles launch Google Chrome itself; Chromium does not do.
    "chrome": ["google-chrome", "google-chrome-stable"],
    "docker": ["docker"],
    "node": ["node"],     # here: the version config/toolchains.yaml declares
    "documents": [],      # here: Haskap's document readers, by their preflight
}
SETUP = {
    "bubblewrap": N_("Install bubblewrap (Ubuntu: sudo apt install bubblewrap)."),
    "git": N_("Install git (Ubuntu: sudo apt install git)."),
    "python3": N_("Install Python 3.12 or later."),
    "chrome": N_("Install Google Chrome (google.com/chrome) on this host; Chromium does not do."),
    "docker": N_("Install Docker Engine and add your user to the docker group."),
    "node": N_("In the Haskap checkout: ./setup.sh install node (Node from nodejs.org, "
               "checked against the sha256 in config/toolchains.yaml)."),
    "documents": N_("The document readers are missing from this installation: in the Haskap "
                    "checkout, run ./setup.sh to repair it."),
}
# Windows' own hints where SETUP's name Linux's tools.
WINDOWS_SETUP = {
    "bubblewrap": N_("Haskap's Windows sandbox did not pass its checks: in the Haskap folder, run "
                     ".\\.venv\\Scripts\\python.exe -m harness.cli sandbox-check to see which "
                     "one."),
    "chrome": N_("Run .\\setup.ps1 install chrome in the Haskap folder: it installs the Google "
                 "Chrome Haskap pins into Haskap's own folder, checked against Google's sha256 "
                 "and signature. An installed Chrome counts only when Google's signature on it "
                 "checks out."),
}


# Returns the CAPABILITIES this computer has: bubblewrap when the sandbox is available (on
# Windows: Haskap's Windows sandbox, once its checks pass, harness.entries.support
# .windows_readiness), git, python3 and docker on PATH (python3 on Windows: Haskap's own Python,
# never what a bare "python3" finds there, the Microsoft Store's stand-in), Google Chrome on PATH
# or at /opt/google/chrome/chrome (on a Mac and on Windows: only the signature-verified Chrome,
# toolchain_install.resolve_chrome_app), Node from Haskap's toolchains, and the document readers
# when their preflight (harness.documents.runtime, without starting them) says they are ready.
def local_capabilities() -> set[str]:
    from harness.runtime import sandbox

    caps = set()
    windows = sys.platform == "win32"
    if windows:
        from harness.entries import support

        if not support.windows_readiness():
            caps.add("bubblewrap")
    elif sandbox.available()[0]:
        caps.add("bubblewrap")
    for c in ("git", "docker") if windows else ("git", "python3", "docker"):
        if shutil.which(c):
            caps.add(c)
    if windows and _own_python():
        caps.add("python3")
    from harness.runtime import toolchains

    if toolchains.is_darwin() or windows:
        # A Mac: only a Chrome whose Developer ID signature, team, bundle id and notarization
        # pass now; Windows: only one whose every program and library Google LLC signed
        # (toolchain_install.resolve_chrome_app); never a google-chrome on PATH.
        from harness.runtime import toolchain_install

        if toolchain_install.resolve_chrome_executable() is not None:
            caps.add("chrome")
    elif any(shutil.which(p) or Path("/opt/google/chrome/chrome").exists()
             for p in CAPABILITIES["chrome"]):
        caps.add("chrome")
    if toolchains.node():
        caps.add("node")
    from harness.documents import runtime as doc_runtime

    try:
        readers = doc_runtime.preflight(probe=False)["state"] == "ready"
    except Exception:  # noqa: BLE001 - unreadable readers are missing ones
        readers = False
    if readers:
        caps.add("documents")
    return caps


# Returns: Whether Haskap's own Python (the interpreter running it, which its jails run Python
#   with on Windows) is there and is Python 3.12 or later.
def _own_python() -> bool:
    exe = getattr(sys, "_base_executable", "") or sys.executable
    return bool(exe) and Path(exe).is_file() and sys.version_info >= (3, 12)


# Returns SETUP's hint for capability m ("" when none): its English, keeping its saying
# (language.kept) for the Machines page, which says it in the person's language. On Windows
# WINDOWS_SETUP's where it has one, and git is Git for Windows, never apt's (the words of
# harness.install.windows_git). Behind a desktop app (harness.desktop_host), whose user has no
# checkout or apt to run, a hint that names ./setup.sh or sudo apt says which app menu action
# installs m instead.
def setup_hint(m: str) -> str:
    from harness import desktop_host

    if m == "git" and sys.platform == "win32":
        return kept(saying("Install Git for Windows (git-scm.com/downloads/win) in its default "
                           "folder, Program Files, then check again."))
    hints = {**SETUP, **WINDOWS_SETUP} if sys.platform == "win32" else SETUP
    text = kept(known_saying(hints[m])) if m in hints else ""
    if desktop_host.kind() is None or not desktop_host.names_command(text):
        return text
    if desktop_host.kind() == desktop_host.NATIVE_MACOS:
        # "Choose Install" only where the Tools page has an Install for it
        # (app_install.APP_COMPONENTS); git comes from Apple's command-line tools.
        from harness.runtime import app_install

        if m == "git":
            return kept(saying("git is missing from this Mac: install Apple's command-line tools "
                               "by running xcode-select --install in Terminal (it needs no "
                               "administrator password), then check again."))
        if m not in app_install.APP_COMPONENTS:
            return kept(saying("{m} is missing from this Mac, and the Mac app cannot install it "
                               "yet.", m=m))
    return desktop_host.say(text, "install", kept(saying("{m} is missing from the backend", m=m)))


# Returns: This PC's capabilities for the Machines page: the ones it has, which of ``needs`` it
#   lacks, and what to do for each one it lacks.
def here(needs: list[str] = ()) -> dict:
    caps = once.of(local_capabilities)
    missing = [n for n in needs if n not in caps]
    return {"capabilities": sorted(caps), "missing": missing,
            "setup": {m: setup_hint(m) for m in missing}}
