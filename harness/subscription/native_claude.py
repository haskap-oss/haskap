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

from harness.runtime import file_lock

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
# The published file sizes from the same manifest: the in-app install (``install``) reads no
# more than this many bytes and refuses any other length before the sha256 is compared.
PUBLISHED_SIZE = {"arm64": 310114176, "x86_64": 324381312}
# Anthropic's own download origin (the manifest above lives beside these files).
DOWNLOAD_URL = "https://downloads.claude.ai/claude-code-releases/{version}/{platform}/claude"
_DOWNLOAD_PLATFORM = {"arm64": "darwin-arm64", "x86_64": "darwin-x64"}
_installed: tuple[float, dict | None] = (0, None)


def enabled() -> bool:
    return (
        sys.platform == "darwin"
        and os.environ.get("HASKAP_NATIVE_DESKTOP") == "1"
        and os.environ.get("HASKAP_NATIVE_WORKFLOWS") == "1"
    )


NOT_READY = ("The Mac's native workflow sandbox is NOT READY, so native Claude workflows "
             "are not started")


# Returns: (True, "") when native Claude sessions may start: the same gate as native
#   Codex's (``macos_sandbox.available``: every same-user Seatbelt control); else
#   (False, why) with the readiness reason. Read for the Claude card
#   (harness.providers.accounts) and so a run's start (harness.host.cli.plan_refusals),
#   and checked again by ``command`` before every session, whatever opened it.
def readiness() -> tuple[bool, str]:
    if sys.platform != "darwin":
        return False, "native Claude workflows require macOS"
    if not enabled():
        return False, "native Claude workflows are not enabled in this process"
    from harness.runtime import macos_sandbox

    try:
        ok, why = macos_sandbox.available()
    except Exception as exc:  # noqa: BLE001 - a probe that cannot run is not a ready sandbox
        ok, why = False, f"the readiness check failed ({type(exc).__name__})"
    if not ok:
        return False, f"{NOT_READY}: {why or 'no reason given'}."
    return True, ""


# Errors: claude_code.Unavailable with ``readiness``'s reason while NOT READY.
def require_ready() -> None:
    from harness.subscription import claude_code as cc

    ok, why = readiness()
    if not ok:
        raise cc.Unavailable(why)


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


# The in-app copy (``install``): <toolchains>/native-claude/<version>/claude inside Haskap's
# own data folder (``toolchains.install_root``), the last place ``find`` looks.
def app_binary() -> Path:
    from harness.runtime import toolchains

    return toolchains.install_root() / "native-claude" / SUPPORTED_VERSION / "claude"


# Returns: True when path's mode lets only its owner write it and its owner is this user;
#   the in-app copy must pass this (the official locations keep their earlier checks).
def _private(path: Path) -> bool:
    try:
        info = path.stat()
        parent = path.parent.stat()
    except OSError:
        return False
    return (info.st_uid == os.getuid() and not info.st_mode & 0o022
            and not parent.st_mode & 0o022)


# Returns: {"version", "binary", "home", "native_macos", "expected_sha256"} when path is
#   an executable file with Anthropic's published bytes for this Mac that reports
#   SUPPORTED_VERSION (the in-app copy must also be private to this user), else None.
def _check(path: Path) -> dict | None:
    if not path.is_file() or not os.access(path, os.X_OK):
        return None
    if path == app_binary() and not _private(path):
        return None
    try:
        from harness.runtime.toolchains import file_sha256

        expected = PUBLISHED_SHA256.get(platform.machine())
        if not expected or file_sha256(path.resolve()) != expected:
            return None
        proc = subprocess.run(
            [str(path), "--version"],
            env=environment(),
            cwd="/private/tmp",
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or proc.stdout.strip() != SUPPORTED_VERSION + " (Claude Code)":
        return None
    return {
        "version": SUPPORTED_VERSION,
        "binary": path.resolve(),
        "home": path.resolve().parent,
        "native_macos": True,
        "expected_sha256": expected,
    }


# The verified official CLI wherever it is installed, whether or not native workflows are
# enabled in this process (the setup report and the ready dialog show it either way):
# Anthropic's install (~/.local/bin), Homebrew's two prefixes, then Haskap's in-app copy
# (``_check`` for each). Returns: the first found, or None. Cached for 15 seconds
# (``fresh`` reads again).
def find(*, fresh: bool = False) -> dict | None:
    global _installed
    if sys.platform != "darwin":
        return None
    if not fresh and time.monotonic() - _installed[0] < 15:
        return _installed[1]
    found = None
    for path in (
        Path.home() / ".local/bin/claude",
        Path("/opt/homebrew/bin/claude"),
        Path("/usr/local/bin/claude"),
        app_binary(),
    ):
        found = _check(path)
        if found is not None:
            break
    _installed = (time.monotonic(), found)
    return found


# A Claude Code at one of the official locations that ``find`` did not accept (another
# version, usually one that updated itself), so the card can say what it found instead of
# only "not installed". Nothing is run: the version comes from the name of the file the
# official installer's link points to (~/.local/share/claude/versions/<version>), else "".
# Returns: {"path", "version"} for the first such file, or None (not a Mac, or none there).
def other_install() -> dict | None:
    if sys.platform != "darwin":
        return None
    for path in (Path.home() / ".local/bin/claude", Path("/opt/homebrew/bin/claude"),
                 Path("/usr/local/bin/claude")):
        if not path.is_file() or not os.access(path, os.X_OK) or _check(path) is not None:
            continue
        try:
            target = path.resolve()
        except OSError:
            target = path
        version = target.name if target.parent.name == "versions" else ""
        if not all(part.isdigit() for part in version.split(".")) or version.count(".") != 2:
            version = ""
        return {"path": str(path), "version": version}
    return None


# What the Claude card says when ``other_install`` found another Claude Code.
def other_words(other: dict) -> str:
    found = f"Claude Code {other['version']}" if other.get("version") else "A different Claude Code"
    return (f"{found} is installed ({other['path']}), but Haskap runs only Anthropic's published "
            f"Claude Code {SUPPORTED_VERSION}. Install {SUPPORTED_VERSION} here: it goes into "
            "Haskap's own folder, needs no administrator password, leaves your other copy as it "
            "is, and uses the same Claude sign-in.")


# The verified official CLI for this process's native workflows, or None while they are
# not enabled (``enabled``). The same places and checks as ``find``.
def installed() -> dict | None:
    if not enabled():
        return None
    return find()


# Installs Anthropic's published Claude Code SUPPORTED_VERSION for this Mac into Haskap's
# data folder (``app_binary``), for the native Mac app's in-app installer
# (harness.install.install_component). Nothing is installed when ``find`` already finds the
# verified CLI. The download comes from Anthropic's origin (DOWNLOAD_URL); at most
# PUBLISHED_SIZE bytes are read, and the file must have exactly that size and the
# PUBLISHED_SHA256 digest before it is made executable and renamed into place. Afterwards
# ``find`` must accept it (its own sha256 and ``--version`` checks), or it is removed again.
# No sudo, no sign-in, nothing outside the data folder; the official locations are not touched.
# Returns: A line for the person.
# Errors: toolchain_install.InstallError (refused: not a Mac, no published build for this Mac,
#   wrong size or digest, or the installed file does not report the version); network and
#   OSError errors propagate.
def install() -> str:
    import hashlib
    import tempfile
    import urllib.request

    from harness.runtime.toolchain_install import InstallError

    machine = platform.machine()
    expected, size = PUBLISHED_SHA256.get(machine), PUBLISHED_SIZE.get(machine)
    if sys.platform != "darwin" or not expected or not size:
        raise InstallError(f"refused: Anthropic publishes no Claude Code {SUPPORTED_VERSION} build "
                           f"Haskap has verified for this computer ({sys.platform} {machine}); "
                           "nothing was downloaded")
    found = find(fresh=True)
    if found is not None:
        return f"Claude Code {SUPPORTED_VERSION} is installed at {found['binary']}"
    dest = app_binary()
    dest.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    url = DOWNLOAD_URL.format(version=SUPPORTED_VERSION, platform=_DOWNLOAD_PLATFORM[machine])
    with tempfile.TemporaryDirectory(dir=dest.parent.parent, prefix=".claude-") as tmp:
        staged = Path(tmp) / SUPPORTED_VERSION
        staged.mkdir(mode=0o700)
        part = staged / "claude"
        digest, got = hashlib.sha256(), 0
        with urllib.request.urlopen(url, timeout=120) as resp, open(part, "wb") as fh:
            while chunk := resp.read(1 << 20):
                got += len(chunk)
                if got > size:
                    raise InstallError(f"refused: the download is larger than Anthropic's "
                                       f"published {size} bytes; nothing was installed")
                digest.update(chunk)
                fh.write(chunk)
        if got != size or digest.hexdigest() != expected:
            raise InstallError(f"refused: the download has {got} bytes and sha256 "
                               f"{digest.hexdigest()}, not Anthropic's published {size} bytes "
                               f"and {expected}; nothing was installed")
        part.chmod(0o755)
        staged.chmod(0o755)
        file_lock.rmtree(dest.parent, ignore_errors=True)
        staged.rename(dest.parent)
    if _check(dest) is None:
        file_lock.rmtree(dest.parent, ignore_errors=True)
        raise InstallError(f"refused: the downloaded file has Anthropic's published bytes but did "
                           f"not report Claude Code {SUPPORTED_VERSION}; it was removed")
    find(fresh=True)
    return (f"Claude Code {SUPPORTED_VERSION} installed at {dest} (Anthropic's published build: "
            f"size and sha256 {expected} checked, reports {SUPPORTED_VERSION})")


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
    require_ready()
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
