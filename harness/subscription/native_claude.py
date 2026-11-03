# harness/subscription/native_claude.py
# Purpose: The trusted macOS Claude model runtime on the official CLI's own sign-in, with agent tools kept in Haskap's sandbox.
# Used by: harness.providers.accounts, harness.providers.availability, harness.providers.connections, harness.subscription.claude_code.

"""Trusted macOS Claude model runtime; agent tools remain in Haskap's sandbox.

The official CLI keeps its own existing Keychain sign-in. No credential is read
or copied by Haskap. This adapter never enables Claude's built-in tools, reads
repository settings, or starts an arbitrary MCP command. Only Haskap's fixed
stdio bridge can reach the role's already-confined tool executors.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

SUPPORTED_VERSION = "2.1.316"
# Anthropic's manifest, read 2026-11-03 over its official HTTPS origin:
# https://downloads.claude.ai/claude-code-releases/2.1.316/manifest.json
# (darwin-arm64 also checked against the published binary downloaded from that
# origin; its OpenPGP signature was not checked: no gpg on the Mac that pinned it).
# The Mac executable's embedded signature currently fails codesign verification
# despite matching the publisher's release bytes, so verify those exact bytes.
PUBLISHED_SHA256 = {
    "arm64": "64c327e92b2c5e0f78c0a980c5a518121e1f0d140ca771ca5dd4488d1a2dcb3f",
    "x86_64": "203d22fbafdab9f6b0cda962ec573e32ab970894c63b1dfb0409378f28b9c344",
}
_installed: tuple[float, dict | None] = (0, None)


def enabled() -> bool:
    return (
        sys.platform == "darwin"
        and os.environ.get("HASKAP_NATIVE_DESKTOP") == "1"
        and os.environ.get("HASKAP_NATIVE_WORKFLOWS") == "1"
    )


NOT_READY = ("The Mac's native workflow sandbox is NOT READY, so native Claude workflows "
             "are not started")


# Returns: (True, "") when native Claude workflow runs may start: the same gate as
#   native Codex's (``native_codex.readiness``) and as the run itself
#   (``cli._enter_sandbox`` -> ``macos_sandbox.available``, whose supervisor also
#   refuses unless the same-user boundary passes every control or worker slots are
#   routed); else (False, why) with the readiness reason. For the Claude card: the
#   run is still refused at start whatever this says.
def readiness() -> tuple[bool, str]:
    if sys.platform != "darwin":
        return False, "native Claude workflows require macOS"
    if not enabled():
        return False, "native Claude workflows are not enabled in this process"
    from harness.runtime import macos_sandbox, macos_worker

    try:
        ok, why = macos_sandbox.available()
        routed = ok and (macos_sandbox.same_user_ready() or macos_worker.routing_enabled())
    except Exception as exc:  # a probe that cannot run is not a ready sandbox
        ok, routed, why = False, False, f"the readiness check failed ({type(exc).__name__})"
    if not ok:
        return False, f"{NOT_READY}: {why or 'no reason given'}."
    if not routed:
        return False, f"{NOT_READY}: agent tools would not run in leased worker slots."
    return True, ""


def environment(**extra: str) -> dict[str, str]:
    # USER/LOGNAME identify the existing macOS Keychain account to the official
    # CLI. No API key, proxy, config override or inherited hook survives.
    result = {
        key: os.environ[key]
        for key in ("USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR")
        if os.environ.get(key)
    }
    result.update(
        HOME=str(Path.home()),
        PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        DISABLE_AUTOUPDATER="1",
        DISABLE_UPDATES="1",
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        ENABLE_CLAUDEAI_MCP_SERVERS="false",
        CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
        CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS="1",
        TERM="dumb",
        NO_COLOR="1",
    )
    # The caller supplies only Haskap's fixed context/output-limit switches.
    allowed = {
        "CLAUDE_CODE_MAX_RETRIES",
        "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK",
        "CLAUDE_ENABLE_BYTE_WATCHDOG",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
        "CLAUDE_CODE_DISABLE_WEB_FETCH",
        "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
        "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE",
        "CLAUDE_CODE_DISABLE_1M_CONTEXT",
        "CLAUDE_CODE_BLOCKING_LIMIT_OVERRIDE",
    }
    result.update({key: value for key, value in extra.items() if key in allowed})
    return result


def installed() -> dict | None:
    global _installed
    if not enabled():
        return None
    if time.monotonic() - _installed[0] < 15:
        return _installed[1]
    found = None
    for path in (
        Path.home() / ".local/bin/claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
    ):
        if not path.is_file() or not os.access(path, os.X_OK):
            continue
        try:
            from harness.runtime.toolchains import file_sha256

            expected = PUBLISHED_SHA256.get(platform.machine())
            if not expected or file_sha256(path.resolve()) != expected:
                continue
            proc = subprocess.run(
                [str(path), "--version"],
                env=environment(),
                cwd="/private/tmp",
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if (
                proc.returncode == 0
                and proc.stdout.strip() == SUPPORTED_VERSION + " (Claude Code)"
            ):
                found = {
                    "version": SUPPORTED_VERSION,
                    "binary": path.resolve(),
                    "home": path.resolve().parent,
                    "native_macos": True,
                    "expected_sha256": expected,
                }
                break
        except (OSError, subprocess.SubprocessError):
            continue
    _installed = (time.monotonic(), found)
    return found


def binary_refusal(found: dict) -> str:
    from harness.runtime.toolchains import file_sha256

    expected = PUBLISHED_SHA256.get(platform.machine())
    try:
        if expected and file_sha256(Path(found["binary"])) == expected:
            return ""
    except OSError:
        pass
    return "Native Claude does not match Anthropic's verified release bytes; no workflow request was sent."


def command(argv: list[str], *, profile, sockets=(), net=None) -> list[str]:
    from harness.subscription import claude_code as cc

    if profile.route != "claude-code" or net is not None:
        raise cc.Unavailable(
            "This native adapter supports the Claude subscription only; GLM/network proxy execution is not ported."
        )
    found = verified()
    return [str(found["binary"]), *checked_args(argv, profile=profile, sockets=sockets)]


# The verified official CLI ({"binary", "home", ...}).
# Errors: claude_code.Unavailable when it is missing or not the publisher's bytes.
def verified() -> dict:
    from harness.subscription import claude_code as cc

    found = installed()
    if found is None:
        raise cc.Unavailable(
            f"The native Claude workflow adapter requires the verified Claude Code {SUPPORTED_VERSION} on this Mac."
        )
    if refusal := binary_refusal(found):
        raise cc.Unavailable(refusal)
    return found


# ``argv`` (the CLI's arguments) checked as a Haskap workflow or control command
# and returned with the native restrictions added. Shared by the Claude
# subscription and the GLM Coding Plan's Seatbelt launch (glm_macos), whose
# bridge path is its own profile's.
# Errors: claude_code.Unavailable for anything else.
def checked_args(argv: list[str], *, profile, sockets=()) -> list[str]:
    from harness.subscription import claude_code as cc

    # Only commands constructed by Haskap use this entry point. The CLI itself
    # is trusted; agent-controlled commands execute solely behind ToolServer.
    if argv[:1] == ["-p"]:
        if argv.count("--tools") != 1 or argv[argv.index("--tools") + 1] != "":
            raise cc.Unavailable(
                "Native workflow sessions must disable all Claude built-in tools."
            )
        required = {"--setting-sources": "", "--allowedTools": "mcp__haskap__*"}
        if (
            any(
                argv.count(flag) != 1 or argv[argv.index(flag) + 1] != value
                for flag, value in required.items()
            )
            or "--disable-slash-commands" not in argv
            or "--no-chrome" not in argv
            or "--settings" not in argv
            or json.loads(argv[argv.index("--settings") + 1])
            != {"disableAllHooks": True}
            or "--dangerously-skip-permissions" in argv
            or "--plugin-dir" in argv
        ):
            raise cc.Unavailable(
                "Native workflow sessions must exclude external settings, customizations and tools."
            )
        if "--strict-mcp-config" not in argv or "--mcp-config" not in argv:
            raise cc.Unavailable(
                "Native workflow sessions require a fixed MCP configuration."
            )
        cfg = json.loads(argv[argv.index("--mcp-config") + 1])
        servers = cfg.get("mcpServers", {})
        if set(servers) - {"haskap"}:
            raise cc.Unavailable(
                "Native workflow sessions may use only Haskap's tools."
            )
        if servers:
            server = servers["haskap"]
            expected = [
                "-i",
                cc.system_python(),
                "-I",
                str(cc.home(profile) / "mcp_bridge.py"),
            ]
            args = server.get("args", [])
            if (
                server.get("command") != "/usr/bin/env"
                or args[: len(expected)] != expected
                or len(args) != len(expected) + 1
                or not sockets
                or args[-1] not in {str(s) for s in sockets}
                or not re.fullmatch(
                    r"haskap-tools-[A-Za-z0-9_-]{6,64}\.sock", Path(args[-1]).name
                )
            ):
                raise cc.Unavailable(
                    "The native MCP bridge is not Haskap's fixed scoped bridge."
                )
        # safe-mode suppresses explicitly configured MCP too (verified against
        # 2.1.311; these flags are still in 2.1.316's --help), so use restricted + empty sources + disabled slash commands,
        # with initialization/tool-pool checks in ClaudeRuntime._event.
        argv = [*argv, "--restricted", "--permission-prompts", "none"]
    elif argv not in (["--version"], ["auth", "status", "--json"], ["auth", "logout"]):
        raise cc.Unavailable("Unsupported native Claude control command.")
    return list(argv)
