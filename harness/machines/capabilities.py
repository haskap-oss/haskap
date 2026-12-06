# harness/machines/capabilities.py
# Purpose: What this PC can give the agents' profiles and the measurement runs (bubblewrap,
#   git, python3, Chrome, Playwright, Docker, Node, the CAD tools, the document readers, the
#   offline TeX engine and diagram tools), and what to do for one it lacks.
# Used by: harness.compute.resources, harness.ui.server (Settings, Machines), tests.

from __future__ import annotations

import shutil
from pathlib import Path

from harness.runtime.language import kept
from harness.ui.words import N_, known_saying, saying

# What a capability needs on a host, as programs on its PATH.
CAPABILITIES = {
    "bubblewrap": ["bwrap"],
    "git": ["git"],
    "python3": ["python3"],
    # The browser roles launch Google Chrome itself (Playwright's "chrome"
    # channel, specialists/browser_worker.py); Chromium does not do.
    "chrome": ["google-chrome", "google-chrome-stable"],
    "playwright": [],     # a Python package: checked by import
    "docker": ["docker"],
    "node": ["node"],     # here: the version config/toolchains.yaml declares
    "cad": [],            # here: Haskap's CAD tools, by their preflight
    "documents": [],      # here: Haskap's document readers, by their preflight
    "tectonic": [],       # here: Haskap's offline TeX engine and template cache
    "diagrams": [],       # here: Haskap's offline Graphviz and Mermaid tools
}
SETUP = {
    "bubblewrap": N_("Install bubblewrap (Ubuntu: sudo apt install bubblewrap)."),
    "git": N_("Install git (Ubuntu: sudo apt install git)."),
    "python3": N_("Install Python 3.12 or later."),
    "chrome": N_("Install Google Chrome (google.com/chrome) on this host; Chromium does not do."),
    "playwright": N_("In the Haskap checkout: ./setup.sh (Playwright is one of Haskap's "
                     "Python packages; it uses the installed Chrome and downloads no browser)."),
    "docker": N_("Install Docker Engine and add your user to the docker group."),
    "node": N_("In the Haskap checkout: ./setup.sh install node (Node from nodejs.org, "
               "checked against the sha256 in config/toolchains.yaml)."),
    "cad": N_("The CAD tools are missing from this installation: in the Haskap checkout, run "
              "./setup.sh to repair it."),
    "documents": N_("The document readers are missing from this installation: in the Haskap "
                    "checkout, run ./setup.sh to repair it."),
    "tectonic": N_("The offline TeX engine or templates are missing: in the Haskap checkout, run "
                   "./setup.sh install writing to repair them."),
    "diagrams": N_("The offline diagram tools are missing: in the Haskap checkout, run "
                   "./setup.sh install writing to repair them."),
}


# Returns the CAPABILITIES this computer has: bubblewrap when the sandbox is available,
# git, python3 and docker on PATH, Google Chrome on PATH or at /opt/google/chrome/chrome
# (on a Mac: only the signature-verified Chrome, toolchain_install.resolve_chrome_app),
# the playwright package importable, Node from Haskap's toolchains, and the CAD tools and the
# document readers when their preflights (harness.cad.runtime, harness.documents.runtime,
# without starting them) say they are ready.
def local_capabilities() -> set[str]:
    import importlib.util

    from harness.runtime import sandbox

    caps = set()
    if sandbox.available()[0]:
        caps.add("bubblewrap")
    for c in ("git", "python3", "docker"):
        if shutil.which(c):
            caps.add(c)
    from harness.runtime import toolchains

    if toolchains.is_darwin():
        # A Mac: only a Chrome whose Developer ID signature, team, bundle id and notarization
        # pass now (toolchain_install.resolve_chrome_app); never a google-chrome on PATH.
        from harness.runtime import toolchain_install

        if toolchain_install.resolve_chrome_executable() is not None:
            caps.add("chrome")
    elif any(shutil.which(p) or Path("/opt/google/chrome/chrome").exists()
             for p in CAPABILITIES["chrome"]):
        caps.add("chrome")
    if importlib.util.find_spec("playwright") is not None:
        caps.add("playwright")
    if toolchains.node():
        caps.add("node")
    from harness.cad import runtime as cad_runtime

    try:
        ready = cad_runtime.preflight(probe=False)["state"] == "ready"
    except Exception:  # noqa: BLE001 - unreadable CAD tools are missing ones
        ready = False
    if ready:
        caps.add("cad")
    from harness.documents import runtime as doc_runtime

    try:
        readers = doc_runtime.preflight(probe=False)["state"] == "ready"
    except Exception:  # noqa: BLE001 - unreadable readers are missing ones
        readers = False
    if readers:
        caps.add("documents")
    from harness.writing import runtime as writing_runtime

    available = writing_runtime.preflight()
    if available["tectonic"]:
        caps.add("tectonic")
    if available["diagrams"]:
        caps.add("diagrams")
    return caps


# Returns SETUP's hint for capability m ("" when none): its English, keeping its saying
# (language.kept) for the Machines page, which says it in the person's language. Behind a desktop app
# (harness.desktop_host), whose user has no checkout or apt to run, a hint that names
# ./setup.sh or sudo apt says which app menu action installs m instead.
def setup_hint(m: str) -> str:
    from harness import desktop_host

    text = kept(known_saying(SETUP[m])) if m in SETUP else ""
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
    caps = local_capabilities()
    missing = [n for n in needs if n not in caps]
    return {"capabilities": sorted(caps), "missing": missing,
            "setup": {m: setup_hint(m) for m in missing}}
