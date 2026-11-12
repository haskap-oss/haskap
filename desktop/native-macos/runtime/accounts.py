"""Read official Mac CLI account status for the native, no-tools conversation.

Purpose: Connect already signed-in local Claude/ChatGPT accounts to the native
conversation without importing credentials or claiming Linux workflows work.
Used by: The authenticated native-macos HTTP routes and native chat adapter.

The CLI owns its credentials. This module invokes only its fixed local status
command (and, for a signed-in Codex, ``codex --version``), from an empty private
folder, never a model call or a shell. The result
intentionally contains no email, account identifier, credential or raw output.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
from collections.abc import Mapping


PROVIDERS = {
    "claude-code": {"name": "Claude subscription", "command": "claude", "args": ("auth", "status", "--json")},
    "chatgpt": {"name": "ChatGPT subscription", "command": "codex", "args": ("login", "status")},
}
MAX_STATUS_BYTES = 65_536


def executable(provider_id: str, *, home: Path | None = None) -> Path | None:
    """Find a user-installed official CLI, never a project-local PATH shadow."""
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        return None
    home = home or Path.home()
    name = provider["command"]
    for place in (home / ".local" / "bin" / name,
                  Path("/opt/homebrew/bin") / name,
                  Path("/usr/local/bin") / name):
        if place.is_file() and os.access(place, os.X_OK):
            return place
    return None


def account_environment(*, home: Path | None = None,
                        base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Keep standard CLI stores, but no inherited API keys or project hooks."""
    base = os.environ if base is None else base
    home = home or Path.home()
    result = {key: base[key] for key in ("USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR")
              if base.get(key)}
    result.update({
        "HOME": str(home),
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    })
    return result


def _view(provider_id: str, *, installed: bool, connected: bool, reason: str,
          chat: bool = False) -> dict:
    provider = PROVIDERS.get(provider_id)
    return {
        "id": provider_id,
        "name": provider["name"] if provider else "Unknown provider",
        "installed": installed,
        "connected": connected,
        "chatAvailable": connected and (provider_id == "claude-code" or chat),
        "nativeConversationOnly": True,
        "agentExecution": False,
        "reason": reason,
    }


# Codex settings an administrator can impose that ``--ignore-user-config`` does not
# remove (managed configuration, requirements, MDM preferences). Their presence could
# add MCP servers or tools the text-only boundary was not verified against, so native
# ChatGPT chat is refused while any exists.
MANAGED_CODEX = (Path("/etc/codex"), Path("/Library/Managed Preferences/com.openai.codex.plist"))


def codex_chat_refusal(command: Path, *, home: Path | None = None,
                       managed: tuple[Path, ...] = MANAGED_CODEX) -> str:
    """Why ChatGPT text chat cannot run with this Codex CLI, or "" when it can.

    Runs only ``codex --version`` (no network, no account). The tools-off settings
    were verified against exactly ``native_codex.CHAT_VERSION``.
    """
    from harness.subscription import native_codex

    user = os.environ.get("USER", "")
    places = (*managed, *([Path("/Library/Managed Preferences") / user / "com.openai.codex.plist"]
                          if user and managed is MANAGED_CODEX else []))
    if any(place.exists() for place in places):
        return ("Native ChatGPT conversation is unavailable: this Mac has managed Codex settings "
                "that Haskap cannot verify keep tools off.")
    try:
        with tempfile.TemporaryDirectory(prefix="haskap-native-account-") as temporary:
            result = subprocess.run([str(command), "--version"], cwd=temporary,
                                    env=account_environment(home=home), stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=10, check=False, shell=False)
    except (OSError, subprocess.SubprocessError):
        return "Native ChatGPT conversation is unavailable: the Codex version could not be read."
    verified = native_codex.CHAT_VERSIONS
    found = result.stdout.strip().removeprefix("codex-cli ").strip()
    if result.returncode != 0 or found not in verified:
        names = ", ".join(verified[:-1]) + f" or {verified[-1]}" if len(verified) > 1 else verified[0]
        have = (f"This Mac has Codex CLI {found}. " if result.returncode == 0 and found
                and len(found) <= 40 and found.replace(".", "").replace("-", "").isalnum() else "")
        return (f"Native ChatGPT conversation needs Codex CLI {names}, the versions whose "
                f"tools-off settings Haskap verified. {have}Install one of those versions, "
                "then check again.")
    return ""


def parse_status(provider_id: str, returncode: int, stdout: str, stderr: str = "", *,
                 chat_refusal: str | None = None) -> dict:
    """Reduce provider output to a bounded, public connection state.

    ``chat_refusal`` (ChatGPT only) is ``codex_chat_refusal``'s answer: "" makes
    text chat available; None (not checked) or a reason keeps it unavailable.
    """
    if provider_id not in PROVIDERS:
        return _view(provider_id, installed=False, connected=False,
                     reason="This native conversation provider is not supported.")
    if returncode != 0:
        return _view(provider_id, installed=True, connected=False,
                     reason="Sign in with the official provider CLI on this Mac, then check again.")
    if len(stdout.encode("utf-8")) + len(stderr.encode("utf-8")) > MAX_STATUS_BYTES:
        return _view(provider_id, installed=True, connected=False,
                     reason="The provider returned an unreadable sign-in status.")
    connected = False
    if provider_id == "claude-code":
        try:
            value = json.loads(stdout)
        except (ValueError, TypeError):
            value = None
        connected = (isinstance(value, dict) and value.get("loggedIn") is True
                     and value.get("authMethod") == "claude.ai")
    else:
        connected = any(line.strip() == "Logged in using ChatGPT"
                        for line in (stdout + "\n" + stderr).splitlines())
    reason = "Sign in with your subscription using the official provider CLI, then check again."
    chat = False
    if connected and provider_id == "claude-code":
        reason = "Connected for native conversation with tools disabled."
    elif connected:
        chat = chat_refusal == ""
        reason = ("Connected for native conversation with tools disabled." if chat else
                  chat_refusal or "Signed in on this Mac. Native ChatGPT conversation is not yet available.")
    return _view(provider_id, installed=True, connected=connected, reason=reason, chat=chat)


def account_status(provider_id: str, *, home: Path | None = None) -> dict:
    """Check an account locally; never starts OAuth or model inference by itself."""
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        return parse_status(provider_id, 1, "")
    command = executable(provider_id, home=home)
    if command is None:
        return _view(provider_id, installed=False, connected=False,
                     reason="Install the official provider CLI for macOS, sign in, then check again.")
    try:
        with tempfile.TemporaryDirectory(prefix="haskap-native-account-") as temporary:
            result = subprocess.run(
                [str(command), *provider["args"]], cwd=temporary,
                env=account_environment(home=home), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=10, check=False, shell=False,
            )
        refusal = None
        if provider_id == "chatgpt" and parse_status(provider_id, result.returncode, result.stdout,
                                                      result.stderr)["connected"]:
            refusal = codex_chat_refusal(command, home=home)
        return parse_status(provider_id, result.returncode, result.stdout, result.stderr,
                            chat_refusal=refusal)
    except (OSError, subprocess.SubprocessError):
        # Exception and CLI text may contain private identifiers or paths.
        return _view(provider_id, installed=True, connected=False,
                     reason="The provider sign-in could not be checked. Try again on this Mac.")


def accounts_status() -> dict:
    return {"accounts": [account_status(provider_id) for provider_id in PROVIDERS],
            "nativeConversationOnly": True, "agentExecution": False}


def connect_account(provider_id: str) -> tuple[int, dict]:
    """Confirm the native connection through the existing official sign-in.

    A signed-out account is never relabeled connected; its normal browser login
    must be completed first. No Linux provider record or credential is forged.
    """
    if provider_id not in PROVIDERS:
        return 400, {"ok": False, "error": "Unsupported native conversation provider."}
    account = account_status(provider_id)
    return (200 if account["connected"] else 409), {
        "ok": account["connected"], "account": account,
        "needsSignIn": not account["connected"],
        **({"error": account["reason"]} if not account["connected"] else {}),
    }
