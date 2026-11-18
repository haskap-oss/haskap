# harness/desktop_host.py
# Purpose: Tells whether this backend runs behind a Haskap desktop app, and words the
#   setup steps Haskap tells people to take (./setup.sh, ./setup.sh link,
#   ./setup.sh recover-owner, sudo apt ...) as what a desktop app's user can do there.
# Used by: harness.ui.server (/api/auth/status, /api/meta), harness.ui.setup_routes,
#   harness.setup_cli, harness.providers (accounts, connections), harness.runtime
#   (confine_check, machines.capabilities, host_git, own_git).
# Two desktop hosts, read from the environment the desktop launchers set:
#   * "container": the backend runs in the desktop image (desktop/windows/backend),
#     inside Windows' local Docker engine (or its managed Windows VM). Its Dockerfile
#     sets HASKAP_DESKTOP_CONTAINER=1. The person has no shell there; the app's
#     Backend menu (the shared Electron host, desktop/electron/main.cjs) starts,
#     rebuilds, stops and recovers it.
#   * "native-macos": the no-VM local Mac API (desktop/native-macos/runtime/launcher.py),
#     which sets HASKAP_NATIVE_DESKTOP=1 and runs on darwin. HASKAP_NATIVE_WORKFLOWS is the
#     launcher's verified capability decision (forced to "0" when its OS probe fails). Its
#     page installs the pinned tools itself (Settings > System & storage > Tools on this Mac,
#     harness.runtime.app_install, into the app's own data folder); it has no rebuild and no
#     owner recovery yet.
#   * "native-linux": the Linux desktop package's native backend. The shared host
#     copies the packaged source into its user-data folder and runs the existing
#     installer there (desktop/electron/runtime.cjs), setting HASKAP_LINUX_DESKTOP=1.
#     Its page keeps Linux wording for everything except where a shell command
#     cannot be run (the person has none inside the app window).
# Anything else (a checkout installed with ./setup.sh, tests) is no desktop host,
# and every caller keeps its Linux text unchanged. This
# module only words messages; it never runs a command, decides access or relaxes a check.
from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping

CONTAINER = "container"
NATIVE_MACOS = "native-macos"
NATIVE_LINUX = "native-linux"

# The Mac app names its menu Runtime; the shared Electron host names it Backend.
_MENU = "the Haskap app’s Runtime menu (Backend menu on Windows and Linux)"
_ELECTRON_MENU = "the Haskap app’s Backend menu"

# For each host, each action as a clause that follows "; " or starts a sentence (lower case
# here). The native Mac runtime installs from its own page (harness.runtime.app_install) but
# cannot rebuild or recover yet: its clauses say so.
ACTIONS: dict[str, dict[str, str]] = {
    CONTAINER: {
        # Installs what is missing: a full (not Lightweight) rebuild runs the whole installer.
        "install": f"turn Lightweight setup off if it is on, then choose Rebuild backend… in {_MENU}",
        # Repairs or updates the installation, keeping its data.
        "rebuild": f"choose Rebuild backend… in {_MENU}",
        # Starts or reconnects; with no owner yet it opens a fresh setup link.
        "link": f"choose Start / Reconnect in {_MENU} for a fresh setup link",
        "recover": f"choose Owner recovery in {_MENU}",
        "status": "open the Haskap app’s startup log",
        "stop": f"choose Stop backend… in {_MENU}",
    },
    NATIVE_MACOS: {
        "install": "choose Install for it in Settings > System & storage > Tools on this Mac",
        "rebuild": "the no-VM Mac app cannot repair this yet; quit and reopen the Haskap app",
        "link": f"choose Start / reconnect in {_ELECTRON_MENU} for a fresh setup link",
        "recover": "owner recovery is not available in the no-VM Mac app yet",
        "status": "open the Haskap app’s Startup and requirements window",
        "stop": f"choose Stop backend… in {_ELECTRON_MENU}",
    },
    NATIVE_LINUX: {
        # The app runs the existing installer on Start; a second run repairs it.
        "install": f"choose Start / reconnect in {_ELECTRON_MENU} (the app runs the installer; a later run repairs it)",
        "rebuild": f"choose Start / reconnect in {_ELECTRON_MENU}; it repairs the installed copy and keeps its data",
        "link": f"choose Start / reconnect in {_ELECTRON_MENU} for a fresh setup link",
        "recover": f"choose Owner recovery in {_ELECTRON_MENU}",
        "status": "open the Haskap app’s startup log",
        "stop": f"choose Stop backend… in {_ELECTRON_MENU}",
    },
}

# The same actions as things that do the job (noun phrases), for documentation such as
# Help that says "`./setup.sh install codex` installs it".
NAMES: dict[str, dict[str, str]] = {
    CONTAINER: {
        "install": "the app’s Rebuild backend… menu command (with Lightweight setup off)",
        "rebuild": "the app’s Rebuild backend… menu command",
        "link": "the app’s Start / Reconnect menu command",
        "recover": "the app’s Owner recovery menu command",
        "status": "the app’s startup log",
        "stop": "the app’s Stop backend… menu command",
    },
    NATIVE_MACOS: {
        "install": "the Install button in Settings > System & storage > Tools on this Mac",
        "rebuild": "a later Haskap app update (the no-VM Mac app cannot repair it yet)",
        "link": "the app’s Start / reconnect menu command",
        "recover": "a later Haskap app update (owner recovery is not available in the no-VM "
                   "Mac app yet)",
        "status": "the app’s Startup and requirements window",
        "stop": "the app’s Stop backend… menu command",
    },
    NATIVE_LINUX: {
        "install": "the app’s Start / reconnect menu command (it runs the installer)",
        "rebuild": "the app’s Start / reconnect menu command (a later run repairs it)",
        "link": "the app’s Start / reconnect menu command",
        "recover": "the app’s Owner recovery menu command",
        "status": "the app’s startup log",
        "stop": "the app’s Stop backend… menu command",
    },
}


# Returns: "container", "native-macos", "native-linux" or None (no desktop host: Linux wording).
# Inputs: env (default os.environ) and platform (default sys.platform), for tests.
def kind(env: Mapping[str, str] | None = None, platform: str | None = None) -> str | None:
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if env.get("HASKAP_NATIVE_DESKTOP") == "1" and platform == "darwin":
        return NATIVE_MACOS
    if env.get("HASKAP_DESKTOP_CONTAINER") == "1":
        return CONTAINER
    if env.get("HASKAP_LINUX_DESKTOP") == "1" and platform.startswith("linux"):
        return NATIVE_LINUX
    return None


# Returns: what a page needs to word setup for this host, or None on no desktop host:
#   {"kind", "actions": {action: clause}, "names": {action: noun phrase}} and, on native-macos, "agent_execution" (the
#   launcher's verified decision, never a claim of its own).
def describe(env: Mapping[str, str] | None = None, platform: str | None = None) -> dict | None:
    k = kind(env, platform)
    if k is None:
        return None
    env = os.environ if env is None else env
    out: dict = {"kind": k, "actions": dict(ACTIONS[k]), "names": dict(NAMES[k])}
    if k == NATIVE_MACOS:
        out["agent_execution"] = env.get("HASKAP_NATIVE_WORKFLOWS") == "1"
    return out


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


# Returns: linux unchanged on no desktop host. On a desktop host, the sentence for action
#   ("install", "rebuild", "link", "recover", "status", "stop"): "<lead>; <clause>." when a
#   lead is given (what is wrong, without where to fix it), else "<Clause>.".
def say(linux: str, action: str, lead: str = "", *, env: Mapping[str, str] | None = None,
        platform: str | None = None) -> str:
    k = kind(env, platform)
    if k is None:
        return linux
    clause = ACTIONS[k][action]
    return f"{lead}; {clause}." if lead else _cap(clause) + "."


# Returns: the command itself on no desktop host (for a copyable line or an "install_hint"
#   field); on a desktop host the sentence for action, since there is nothing to copy.
def hint(command: str, action: str, *, env: Mapping[str, str] | None = None,
         platform: str | None = None) -> str:
    return say(command, action, env=env, platform=platform)


# What a desktop app's user cannot run: ./setup.sh (any subcommand) or a sudo apt command.
_COMMAND = re.compile(r"`?\./setup\.sh|\bsudo apt")
# A place to run a command, which says nothing about what is wrong.
_PLACE = re.compile(r"(?i)(?:in|on) (?:the|this) [\w ]*?(?:checkout|folder|computer)(?: that runs Haskap)?")


# Returns: whether text names a ./setup.sh or sudo apt command.
def names_command(text: str) -> bool:
    return isinstance(text, str) and _COMMAND.search(text) is not None


# Returns: text unchanged on no desktop host or when it names no ./setup.sh or sudo apt
#   command. Otherwise what text says before the first command, up to its last ".", ";",
#   ":" or unclosed "(" (what is wrong), followed by the sentence for action (what to
#   choose in the app instead); lead when nothing is said before the command. For
#   Haskap's own messages only, never a person's or an agent's text.
def replace(text: str, action: str, lead: str = "This is not ready", *,
            env: Mapping[str, str] | None = None, platform: str | None = None) -> str:
    if kind(env, platform) is None or not isinstance(text, str):
        return text
    found = _COMMAND.search(text)
    if found is None:
        return text
    before = text[:found.start()]
    said = before[:max(before.rfind(c) for c in ".;:(")] if any(c in before for c in ".;:(") else ""
    while said.count("(") > said.count(")"):
        said = said[:said.rfind("(")]
    said = said.rstrip(" .;:,")
    if _PLACE.fullmatch(said):
        said = ""   # only where to run it ("In the Haskap checkout"): nothing said
    return say(text, action, said or lead, env=env, platform=platform)
