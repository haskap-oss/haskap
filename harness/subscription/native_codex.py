# harness/subscription/native_codex.py
# Purpose: Publisher-verified macOS Codex for Haskap's own OpenAI OAuth sessions, never the user's Codex CLI configuration.
# Used by: harness.providers.accounts, harness.providers.availability, harness.providers.connections, harness.subscription.codex_runtime.

"""Publisher-verified macOS Codex for canonical Haskap OAuth sessions.

This adapter never imports the user's Codex CLI auth/configuration. The existing
OpenAI OAuth broker supplies its own token to a private app-server process;
Haskap's tools remain behind the canonical scoped MCP server.
"""

from __future__ import annotations

import os
import platform
import re
import sys
from pathlib import Path

VERSION = "0.160.1"
# Verified 2026-10-29 against the official platform npm package. Download the
# tarball, verify SHA512 before reading any member, then hash this exact member:
# https://registry.npmjs.org/@openai/codex/0.160.1-darwin-arm64
PACKAGE_URL = (
    "https://registry.npmjs.org/@openai/codex/-/codex-0.160.1-darwin-arm64.tgz"
)
PACKAGE_INTEGRITY = "sha512-6Znu97O7+Ie/cnUpsWLx6NlcPc7DNuj6sAs58xpt0/tKRgx4+xgE9zca1YrwqQUBjUQO1HexudyimmhpZjdWlA=="
PACKAGE_MEMBER = "package/vendor/aarch64-apple-darwin/bin/codex"
BINARY_SHA256 = "09fa44fdc37a5fc70dc1ace31235f90468a2e193d0e85f7552eab068ea2582be"
# CFPreferences resolves the current UID through libinfo before synchronizing
# managed policy. A live read-only forced-key→sync probe identifies this exact
# dependency; neither cfprefsd, notification services nor preference writes are
# needed. Domain filters follow Apple's installed /usr/share/sandbox profiles.
# Keep these grants in the trusted model runtime, never agent tool policies.
PREFERENCES_POLICY = '''
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))
(allow user-preference-read (preference-domain "com.openai.codex"))
'''


def enabled() -> bool:
    return (
        sys.platform == "darwin"
        and os.environ.get("HASKAP_NATIVE_DESKTOP") == "1"
        and os.environ.get("HASKAP_NATIVE_WORKFLOWS") == "1"
    )


def installed() -> dict | None:
    """Only exact publisher bytes; never execute a project/npm PATH wrapper."""
    if not enabled() or platform.machine() != "arm64":
        return None
    from harness.runtime.toolchains import file_sha256

    for prefix in (Path("/opt/homebrew"), Path("/usr/local")):
        binary = (
            prefix
            / "lib/node_modules/@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex"
        )
        try:
            if (
                binary.is_file()
                and os.access(binary, os.X_OK)
                and file_sha256(binary) == BINARY_SHA256
            ):
                return {
                    "binary": binary.resolve(),
                    "home": binary.resolve().parent,
                    "version": VERSION,
                    "native_macos": True,
                    "sha256": BINARY_SHA256,
                }
        except OSError:
            continue
    return None


def command(
    argv: list[str], *, home: Path, workdir: Path, binary_dir: Path, sockets=()
) -> list[str]:
    from harness.runtime import macos_seatbelt
    from harness.subscription.codex_runtime import RuntimeUnavailable

    found = installed()
    if found is None:
        raise RuntimeUnavailable(
            "Native ChatGPT workflows require the verified Codex 0.160.1 arm64 runtime on this Mac."
        )
    home, workdir = Path(home).resolve(), Path(workdir).resolve()
    real_home = Path.home().resolve()
    # Canonical runtime state only. Never accept the real CLI's home, even if
    # a caller accidentally supplies it while trying to reuse a CLI sign-in.
    forbidden = [
        real_home / ".codex",
        real_home / ".claude",
        real_home / ".ssh",
        real_home / "Library/Keychains",
    ]
    if (
        home in (Path("/"), real_home)
        or workdir in (Path("/"), real_home)
        or any(
            home == p
            or home.is_relative_to(p)
            or workdir == p
            or workdir.is_relative_to(p)
            for p in forbidden
        )
    ):
        raise RuntimeUnavailable(
            "Native Codex requires a private Haskap runtime home and empty workdir."
        )
    if (
        not argv
        or Path(argv[0]).resolve() != found["binary"]
        or argv[1:4] != ["app-server", "--listen", "stdio://"]
        or Path(binary_dir).resolve() != found["binary"].parent
    ):
        raise RuntimeUnavailable(
            "Native Codex accepts only Haskap's fixed app-server launch."
        )
    for socket in sockets:
        if not re.fullmatch(
            r"haskap-tools-[A-Za-z0-9_-]{6,64}\.sock", Path(socket).name
        ):
            raise RuntimeUnavailable("Native Codex received an unscoped tool socket.")
    # No inherited host grants, user auth files, keychain services or repository
    # tree. This trusted model client may reach its provider; the actual agent
    # tools use the separate confined executor and network policy.
    policy = macos_seatbelt.profile(
        [home, workdir],
        readable=[
            found["binary"],
            Path(sys.executable).resolve(),
            Path(sys.base_prefix),
        ],
        hidden=[real_home, Path("/private/tmp")],
        denied=forbidden,
        net="orchestrator",
        sockets=sockets,
        trusted_outer=True,
    )
    policy += PREFERENCES_POLICY
    return [macos_seatbelt.SANDBOX_EXEC, "-p", policy, *argv]


def verify_configuration(server) -> None:
    """Reject silent defaults before a native thread or model request starts.

    Codex can answer initialize even when managed-preference access failed and
    it fell back to defaults. Initialization alone is never readiness evidence.
    Keep this adapter unavailable until the effective settings and sole MCP
    server can both be read and verified under the actual OS policy.
    """
    from harness.subscription.codex_runtime import (
        FEATURES_OFF,
        PROVIDER_ID,
        RuntimeUnavailable,
    )

    server.boundary["native_config_verified"] = False

    response = server.request("config/read", {"includeLayers": False}, timeout=30)
    config = response.get("config") if isinstance(response, dict) else None
    if not isinstance(config, dict):
        raise RuntimeUnavailable(
            "Native Codex did not report its effective configuration."
        )
    required = {
        "model_provider": PROVIDER_ID,
        "approval_policy": "never",
        "sandbox_mode": "read-only",
        "web_search": "disabled",
        "project_doc_max_bytes": 0,
        "include_apps_instructions": False,
        "include_environment_context": False,
    }
    features = config.get("features")
    if (
        any(config.get(key) != value for key, value in required.items())
        or not isinstance(features, dict)
        or any(features.get(feature) is not False for feature in FEATURES_OFF)
    ):
        raise RuntimeUnavailable(
            "Native Codex effective settings do not exclude its built-in tools and customizations."
        )
    expected = {"haskap"} if server.tools_socket is not None else set()
    configured = config.get("mcp_servers", {})
    if not isinstance(configured, dict) or set(configured) != expected:
        raise RuntimeUnavailable(
            "Native Codex reported an unexpected MCP configuration."
        )
    if expected:
        entry = configured["haskap"]
        from harness.subscription.codex_runtime import system_python

        args = [
            "-i",
            system_python(),
            "-I",
            str(server.home / "mcp_bridge.py"),
            str(server.tools_socket),
        ]
        if (
            not isinstance(entry, dict)
            or entry.get("command") != "/usr/bin/env"
            or entry.get("args") != args
            or entry.get("environment_id", "local") != "local"
            or entry.get("enabled") is not True
            or entry.get("required") is not True
        ):
            raise RuntimeUnavailable(
                "Native Codex did not retain Haskap's isolated fixed MCP bridge."
            )
    status = server.request("mcpServerStatus/list", {"limit": 100}, timeout=30)
    rows = status.get("data") if isinstance(status, dict) else None
    if (
        not isinstance(rows, list)
        or len(rows) != len(expected)
        or any(not isinstance(row, dict) for row in rows)
        or {row.get("name") for row in rows} != expected
    ):
        raise RuntimeUnavailable(
            "Native Codex did not report only its expected Haskap MCP server."
        )
    if expected:
        row = rows[0]
        info = row.get("serverInfo")
        if (not isinstance(info, dict) or info.get("name") != "haskap"
                or not isinstance(row.get("tools"), dict) or row.get("toolsError")
                or row.get("httpOrigin") is not None or row.get("pluginId") is not None):
            raise RuntimeUnavailable("Native Codex did not finish its fixed Haskap MCP handshake.")
    server.boundary.update(
        native_config_verified=True,
        native_tools=False,
        verified_mcp_servers=sorted(expected),
    )
