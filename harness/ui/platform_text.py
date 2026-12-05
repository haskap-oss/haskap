# harness/ui/platform_text.py
# Purpose: What the native Mac app says instead of Linux-only setup commands and sandbox names.
# Used by: desktop/native-macos/runtime/routes.py (API answers and the wording sent to the page),
#   harness.providers.accounts and connections (route reasons and install hints),
#   harness/ui/index.html (platformText, from the ``wording`` list the API sends).
#
# Haskap's messages name the Linux way to fix something: `./setup.sh install
# claude-code`, `./setup.sh recover-owner`, "on the execution computer", "Landlock
# and bubblewrap". In the native Mac app (Electron window, Python API on macOS, no VM)
# none of that exists: there is no setup.sh, the menus are Haskap, File, Edit, View,
# Backend and Window, and the native isolation is Seatbelt. Linux keeps its text:
# nothing here runs unless ``native_mac()`` is true, and the native routes apply it
# only to the API answers they list (never to conversation or run records).
#
# One ordered table, ``WORDING``, does it for the API (``mac_text``/``localize``) and
# for the page (sent as ``native_macos.wording``; the frontend applies the same pairs
# with ``RegExp(pattern, 'g')``), so both say the same thing. Patterns use only syntax
# Python's ``re`` and JavaScript share. The Mac menu paths it names are the Electron
# app's own (desktop/electron/main.cjs): a fresh setup link is Backend > Stop backend,
# then Backend > Start / reconnect (the launcher issues a new grant on start while no
# owner exists). Owner recovery has no native path yet and is said so plainly.

from __future__ import annotations

import os
import re
import sys

# The native Mac app's Electron menu items, as the person sees them.
NEW_SETUP_LINK = ("in the Haskap app, choose Backend > Stop backend, then Backend > Start / "
                  "reconnect: Haskap opens its setup page with a new link")
NO_RECOVERY = ("owner recovery is not available in the Mac app yet (your data and settings "
               "are kept)")
CANNOT_INSTALL = "the Mac app cannot install or repair this yet"
# Where the Mac app installs Haskap's pinned components itself (harness.runtime.app_install,
# harness/ui/page/app_install.js), into its own data folder.
TOOLS_PAGE = "Settings > System > Tools on this Mac"
IN_APP_INSTALL = f"install it in {TOOLS_PAGE}"


def native_mac() -> bool:
    """The API runs as the native Mac app's local process (launcher sets HASKAP_NATIVE_DESKTOP)."""
    return sys.platform == "darwin" and os.environ.get("HASKAP_NATIVE_DESKTOP") == "1"


# What a runtime-backed connection needs on the Mac, by the setup.sh component it
# names on Linux: (action id, text). ``action`` lets a page offer its own control; the
# text names the exact version the Mac app runs and where the app installs it.
# The versions are read from the Mac app's own pins, never written here a second time.
from harness.subscription.native_claude import SUPPORTED_VERSION as _CLAUDE_VERSION
from harness.subscription.native_codex import VERSION as _CODEX_VERSION

INSTALL = {
    "claude-code": ("install-official-cli",
                    (f"Install Claude Code {_CLAUDE_VERSION} (Anthropic's published build) in "
                    f"{TOOLS_PAGE}, or with Anthropic's own installer, and sign in to it (claude "
                    "auth login), then check again in Settings > Models.")),
    "codex": ("install-official-cli",
              (f"Install Codex {_CODEX_VERSION} in {TOOLS_PAGE} (Apple silicon), or the official "
              "Codex CLI for macOS, and sign in to it (codex login), then check again in "
              "Settings > Models.")),
    "kimi-code": ("app-install",
                  (f"Install the pinned Kimi Code CLI in {TOOLS_PAGE} (Haskap's toolchains "
                  "folder).")),
}


# Returns: {"action", "text"} for component on the Mac, or {"action": "setup-sh", "text":
#   "./setup.sh install <component>"} elsewhere (the Linux text, unchanged).
def install_hint(component: str) -> dict:
    if native_mac():
        action, text = INSTALL.get(component, ("unavailable", _cap(CANNOT_INSTALL) + "."))
        return {"action": action, "text": text}
    return {"action": "setup-sh", "text": f"./setup.sh install {component}"}


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


_CLAUDE = INSTALL["claude-code"][1]
_CODEX = INSTALL["codex"][1]
_KIMI = INSTALL["kimi-code"][1]

# (pattern, replacement) in order. Replacements are plain text ($ and \ never appear).
WORDING: list[tuple[str, str]] = [
    # The setup link (harness.ui.setup_routes.REFUSED, harness.access.setup).
    (r"Open the setup link that \./setup\.sh printed on the computer that runs Haskap\.",
     ("Start Haskap from the Mac app (Backend > Start / reconnect): it opens the setup page "
     "with its link.")),
    (r"On the computer that runs Haskap, run \./setup\.sh again for a new link\.",
     _cap(NEW_SETUP_LINK) + "."),
    ((r"Setup works only in a browser on the computer that runs Haskap, or through an SSH "
     r"tunnel to it\."), "Setup works only in the Haskap app on this Mac."),
    (r"There is no owner to recover: run \./setup\.sh to set Haskap up\.",
     ("There is no owner to recover: in the Haskap app, choose Backend > Start / reconnect "
     "to set Haskap up.")),
    (r"To set a new password \(or recover access\), run \./setup\.sh recover-owner\.",
     _cap(NO_RECOVERY) + "."),
    ((r"The mail settings are repaired on the computer that runs Haskap: \./setup\.sh "
     r"recover-owner\."), ("The mail settings are repaired through owner recovery, which is "
     "not available in the Mac app yet (your data and settings are kept).")),
    ((r"Haskap did not answer\. On this computer, \./setup\.sh status says whether it is "
     r"running\."), ("Haskap did not answer. In the Haskap app, choose Backend > Start / "
     "reconnect.")),
    # Runtimes with no macOS sandbox path (harness.specialists.browser; the Kimi Code
    # CLI's Linux-only message, kept for a Linux answer shown on a Mac).
    ((r"Bubblewrap \(bwrap\) is not installed, so the Kimi Code CLI cannot be kept in a "
     r"sandbox of its own\."), _KIMI),
    (r"bubblewrap is not installed, and a browser session needs it",
     "browser roles are not available in the Mac app yet: they have no macOS sandbox"),
    # Help (harness/ui/index.html HELP): the Claude sign-in is the official CLI's own.
    ((r"\*\*Sign-in, in a terminal\.\*\* Anthropic does not let other apps offer Claude "
     r"sign-in\.[^\n]*"), ("**Sign-in on the Mac.** Anthropic does not let other apps offer "
     "Claude sign-in. Sign in to the official Claude Code for macOS yourself (`claude auth "
     "login` in Terminal), then choose Check connection under Mac accounts in Model "
     "providers. Haskap never sees your password, the code or the token.")),
    (r"Run the `\./setup\.sh install …` command the card shows\.",
     f"Do what the card says; the Mac app installs its runtimes in {TOOLS_PAGE}."),
    (r"The execution computer is off or off the network\.",
     "The Mac running Haskap is asleep, off or off the network."),
    # Whole sentences whose generic replacement below would read badly.
    (r"Not installed yet: \./setup\.sh installs it \(a run that failed is retried\)\.",
     f"Not installed: {IN_APP_INSTALL}."),
    (r" on this computer\. Run \./setup\.sh\.",
     f" in the Mac app: {IN_APP_INSTALL}."),
    ((r"There is one owner: `\./setup\.sh` on the execution computer sets it up, and "
     r"`\./setup\.sh recover-owner` there resets a forgotten password\."),
     ("There is one owner: the Haskap app's setup page sets it up the first time you choose "
     "Backend > Start / reconnect. Resetting a forgotten password (owner recovery) is not "
     "available in the Mac app yet.")),
    (r"No owner is set up yet: \./setup\.sh opens the owner's setup in the browser\.",
     ("No owner is set up yet: choose Backend > Start / reconnect in the Haskap app to open "
     "the owner's setup.")),
    # Install commands, with the words that lead into them.
    (r"Install it with `?\./setup\.sh install claude-code`?\.", _CLAUDE),
    (r"Install it with `?\./setup\.sh install codex`?\.", _CODEX),
    (r"Run `?\./setup\.sh install claude-code`?(?: there| on this computer)?\.?", _CLAUDE),
    (r"run `?\./setup\.sh install claude-code`?(?: there| on this computer)?\.?",
     _CLAUDE[:1].lower() + _CLAUDE[1:]),
    (r"Run `?\./setup\.sh install codex`?(?: there| on this computer)?\.?", _CODEX),
    (r"run `?\./setup\.sh install codex`?(?: there| on this computer)?\.?",
     _CODEX[:1].lower() + _CODEX[1:]),
    (r"Run `?\./setup\.sh install kimi-code`?(?: there| on this computer)?\.?", _KIMI),
    (r"run `?\./setup\.sh install kimi-code`?(?: there| on this computer)?\.?",
     _KIMI[:1].lower() + _KIMI[1:]),
    (r"`?\./setup\.sh install claude-code`?", _CLAUDE),
    (r"`?\./setup\.sh install codex`?", _CODEX),
    (r"`?\./setup\.sh install kimi-code`?", _KIMI),
    ((r"(?:in the Haskap checkout, )?run `?\./setup\.sh install (?:cad|documents|writing|node)`? "
     r"to repair (?:it|them)"), f"install them again in {TOOLS_PAGE}"),
    (r"In the Haskap checkout: `?\./setup\.sh install (?:cad|documents|writing|node)`?",
     f"Install it in {TOOLS_PAGE}"),
    (r"`?\./setup\.sh install (?:cad|documents|writing|node)`? installs (?:it|them) again\.?",
     f"Install it again in {TOOLS_PAGE}."),
    (r"`?\./setup\.sh install (?:cad|documents|writing|node)`?", f"Install in {TOOLS_PAGE}"),
    ((r"in the Haskap checkout, run `?\./setup\.sh`?(?: again)? to repair (?:it|them|the "
     r"installation)"), f"install it again in {TOOLS_PAGE}"),
    (r"which `?\./setup\.sh`? installs\b", f"which the Mac app installs in {TOOLS_PAGE}"),
    (r"[Rr]un `?\./setup\.sh`?(?: again)? to repair (?:it|them|the installation)",
     f"install it again in {TOOLS_PAGE}"),
    (r"`?\./setup\.sh`? builds it", CANNOT_INSTALL),
    (r"`?\./setup\.sh`? installs (?:it|them)", f"the Mac app installs it in {TOOLS_PAGE}"),
    (r"\(`?\./setup\.sh`? installs them\)", f"(the Mac app installs them in {TOOLS_PAGE})"),
    # Owner recovery and setup links named anywhere else.
    (r"[Rr]un `?\./setup\.sh recover-owner`?(?: on [^.;]+)?", NO_RECOVERY),
    (r"`?\./setup\.sh recover-owner`?", "owner recovery (not available in the Mac app yet)"),
    (r"[Rr]un `?\./setup\.sh link`? in a terminal on this computer for the setup link",
     NEW_SETUP_LINK),
    (r"`?\./setup\.sh link`?", "Backend > Stop backend, then Backend > Start / reconnect"),
    (r"`?\./setup\.sh (?:status|stop)`?", "the Haskap app's Backend menu"),
    (r"Run `?\./setup\.sh`?\.", "Choose Backend > Start / reconnect in the Haskap app."),
    # (A whole code span, so none of its arguments or its closing backtick is left behind.)
    (r"Install it with `\./setup\.sh install [a-z0-9-]+`\.", f"Install it in {TOOLS_PAGE}."),
    (r"`\./setup\.sh install [a-z0-9-]+`", f"the Install button in {TOOLS_PAGE}"),
    (r"`\./setup\.sh[^`\n]*`", "the Haskap app (Backend > Start / reconnect)"),
    (r"`?\./setup\.sh`?", "the Haskap app (Backend > Start / reconnect)"),
    # Linux package commands mean nothing on a Mac.
    ((r" ?\((?:On )?(?:Ubuntu|Ubuntu or Debian|Debian or Ubuntu): sudo apt(?:-get)? install "
     r"[a-z0-9 .-]+\)"), ""),
    # Where things run.
    (r"in a terminal on the execution computer", "in Terminal on this Mac"),
    (r"on the computer that runs Haskap", "in the Haskap app on this Mac"),
    (r"On the computer that runs Haskap", "In the Haskap app on this Mac"),
    (r"on the execution computer", "on this Mac"),
    (r"the execution computer", "this Mac"),
    (r"The execution computer", "This Mac"),
    (r"on this computer", "on this Mac"),
    # Compute (harness.compute.resources, routing, ui.server): the Mac is "this Mac".
    (r"\bThis PC\b", "This Mac"),
    (r"\bthis PC\b", "this Mac"),
    # What enforces a restriction (harness.catalog.enforcement): the native port's
    # Seatbelt broker, or nothing at all where no macOS path exists.
    (r"bubblewrap --unshare-net and a fresh browser profile \(harness\.specialists\.browser\)",
     ("not available in the Mac app: browser roles have no macOS sandbox yet, so they do not "
     "run")),
    (r"bubblewrap --unshare-net \(harness\.specialists\.browser\)",
     ("not available in the Mac app: browser roles have no macOS sandbox yet, so they do not "
     "run")),
    (r"the app-scoped terminal mode: a confined shell[\s\S]*",
     ("not available in the Mac app: the sealed network namespace this mode needs exists only "
     "on Linux, so the mode is refused")),
    # Catalog entries (harness.entries.support, needs): the Mac runs them behind Seatbelt
    # now; an older answer's Linux-only wording says what the Mac does instead.
    (r"which Haskap gives only on Linux so far",
     "which the Mac app cannot give (it needs Linux)"),
    ((r"checks every command at exec, which needs Linux seccomp user notification, and this "
      r"computer's kernel does not offer it"),
     ("checks every command before it runs, which needs Linux seccomp user notification; "
      "macOS has no equivalent Haskap can use without root")),
    (r"Landlock and bubblewrap", "the macOS sandbox (Seatbelt)"),
    (r"Landlock read rules", "Seatbelt read rules"),
    (r"Landlock writes only", "Seatbelt writes only"),
    (r"Landlock, the environment allow-list", "Seatbelt, the environment allow-list"),
    # (Not "bubblewrap sandbox": that names a machine's own Linux sandbox, a machine being
    # Linux whichever computer the page is on.)
    (r"\bbubblewrap\b(?! sandbox)", "a macOS sandbox"),
]
_COMPILED = [(re.compile(p), r) for p, r in WORDING]


def mac_text(text: str) -> str:
    """text with every Linux-only instruction replaced by what the Mac app offers; a fenced
    code block (```...```) is left as it is, being what a terminal shows."""
    parts = re.split(r"(```[\s\S]*?```)", text)
    for i in range(0, len(parts), 2):
        for pattern, replacement in _COMPILED:
            parts[i] = pattern.sub(lambda _m, r=replacement: r, parts[i])
    return "".join(parts)


def localize(value):
    """value (an API answer) with every string passed through ``mac_text``; keys unchanged."""
    if isinstance(value, str):
        return mac_text(value) if ("setup.sh" in value or "computer" in value or "PC" in value
                                   or "bubblewrap" in value or "Landlock" in value
                                   or "apt" in value or "app-scoped" in value
                                   or "Linux so far" in value) else value
    if isinstance(value, dict):
        return {k: localize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [localize(v) for v in value]
    return value


# The wording the page applies to its own Linux-only text, as [pattern, replacement].
def client_wording() -> list[list[str]]:
    return [[p, r] for p, r in WORDING]
