# harness/subscription/native_codex.py
# Purpose: Publisher-verified macOS Codex for Haskap's own OpenAI OAuth sessions, never the user's Codex CLI configuration.
# Used by: harness.providers.accounts, harness.providers.availability, harness.providers.connections, harness.subscription.codex_runtime,
#   desktop/native-macos/runtime/chat.py (the text-only conversation settings at the end of this file).

"""Publisher-verified macOS Codex for canonical Haskap OAuth sessions.

The workflow adapter never imports the user's Codex CLI auth/configuration. The
existing OpenAI OAuth broker supplies its own token to a private app-server
process; Haskap's tools remain behind the canonical scoped MCP server.

Worker slots: native Codex workflow runs follow the same route as native Claude
and GLM workflows. The app-server is the trusted model client: it holds the
OAuth token, so it stays in the owner UID under its own Seatbelt policy
(``command``), never in a worker slot beside agent tools of the same slot UID.
Every built-in Codex tool is off and verified off (``verify_configuration``)
before any model request, so the model's only way to act on a workspace is
Haskap's MCP bridge -> ToolServer -> ``confine.command`` ->
``macos_exec.Service(worker=lease)``: in a leased worker slot, on staged copies,
with results returned through the validated copy-back and review/approval flow.
``readiness`` gates every workflow start on exactly the gate those tools run
behind (``macos_sandbox.available`` plus either a same-user boundary that
passes every control by itself or routed worker slots of the optional helper);
while it is NOT READY no command is built and nothing falls back to a weaker
boundary.

The separate text-only Mac conversation (``chat_arguments``) runs the person's
own signed-in Codex CLI with its configuration ignored and every tool surface
off; it never reads or copies that sign-in itself.
"""

from __future__ import annotations

import json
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


NOT_READY = ("The Mac's native workflow sandbox is NOT READY, so native ChatGPT (Codex) "
             "workflows are not started")


# Returns: (True, "") when native Codex workflow runs may start: the Mac's native
#   workflow sandbox is ready (``macos_sandbox.available``: every same-user Seatbelt
#   control, or, only where the optional worker identity helper is installed, every
#   worker-UID control) and the run's tools run behind that verified boundary: the
#   same-user boundary passing every control by itself (``same_user_ready``,
#   other processes' arguments and environment included) or leased worker slots
#   (``macos_worker.routing_enabled``);
#   else (False, why), with the readiness reason. The same gate as GLM's
#   (``glm_macos.readiness``) and as the run itself (``cli._enter_sandbox``).
def readiness() -> tuple[bool, str]:
    if sys.platform != "darwin":
        return False, "native ChatGPT (Codex) workflows require macOS"
    if not enabled():
        return False, "native ChatGPT (Codex) workflows are not enabled in this process"
    from harness.runtime import macos_sandbox, macos_worker

    try:
        ok, why = macos_sandbox.available()
        routed = ok and (macos_sandbox.same_user_ready() or macos_worker.routing_enabled())
    except Exception as exc:  # noqa: BLE001 - a probe that cannot run is not a ready sandbox
        ok, routed, why = False, False, f"the readiness check failed ({type(exc).__name__})"
    if not ok:
        return False, f"{NOT_READY}: {why or 'no reason given'}."
    if not routed:
        return False, f"{NOT_READY}: agent tools would not run in leased worker slots."
    return True, ""


# Errors: RuntimeUnavailable with ``readiness``'s reason while NOT READY.
def require_ready() -> None:
    from harness.subscription.codex_runtime import RuntimeUnavailable

    ok, why = readiness()
    if not ok:
        raise RuntimeUnavailable(why)


# The in-app copy (``install``): <toolchains>/native-codex/<VERSION>/codex inside Haskap's
# own data folder (``toolchains.install_root``), the last place ``find`` looks.
def app_binary() -> Path:
    from harness.runtime import toolchains

    return toolchains.install_root() / "native-codex" / VERSION / "codex"


# Returns: True when path and its folder are writable by their owner only and path's owner
#   is this user; the in-app copy must pass this.
def _private(path: Path) -> bool:
    try:
        info, parent = path.stat(), path.parent.stat()
    except OSError:
        return False
    return (info.st_uid == os.getuid() and not info.st_mode & 0o022
            and not parent.st_mode & 0o022)


def find() -> dict | None:
    """The publisher's exact bytes wherever installed, whether or not native workflows
    are enabled here (the setup report shows it either way): the npm global installs
    under Homebrew's two prefixes, then Haskap's in-app copy. Never a PATH wrapper."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return None
    from harness.runtime.toolchains import file_sha256

    app = app_binary()
    for binary in [
        prefix
        / "lib/node_modules/@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex"
        for prefix in (Path("/opt/homebrew"), Path("/usr/local"))
    ] + [app]:
        try:
            if (
                binary.is_file()
                and os.access(binary, os.X_OK)
                and (binary != app or _private(binary))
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


def installed() -> dict | None:
    """Only exact publisher bytes; never execute a project/npm PATH wrapper."""
    if not enabled():
        return None
    return find()


# Largest npm tarball and executable read (the 0.160.1 tarball is 134 MB, its codex
# member 242 MB); anything larger is refused before it is hashed or kept.
_PACKAGE_LIMIT = 400_000_000
_MEMBER_LIMIT = 600_000_000


def install() -> str:
    """Install the pinned Codex VERSION for Apple silicon into Haskap's data folder.

    For the native Mac app's in-app installer (harness.install.install_component).
    The official npm platform tarball (PACKAGE_URL) is downloaded into a private
    temporary folder beside the destination and its whole-file SHA-512 is compared
    with PACKAGE_INTEGRITY before any member is read; then only PACKAGE_MEMBER, a
    regular file, is copied out and must have BINARY_SHA256 before it is made
    executable and renamed into place (``app_binary``). Nothing else from the
    package is kept or run. No sudo, no sign-in, nothing outside the data folder.
    Returns a line for the person. Raises toolchain_install.InstallError when
    refused (not Apple silicon, digest or member mismatch); network and OSError
    errors propagate.
    """
    import base64
    import hashlib
    import shutil
    import tarfile
    import tempfile
    import urllib.request

    from harness.runtime.toolchain_install import InstallError

    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise InstallError(f"refused: Haskap pins Codex {VERSION} for Apple silicon Macs only "
                           f"(this is {sys.platform} {platform.machine()}); nothing was downloaded")
    found = find()
    if found is not None:
        return f"Codex {VERSION} is installed at {found['binary']}"
    dest = app_binary()
    dest.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent.parent, prefix=".codex-") as tmp:
        archive = Path(tmp) / Path(PACKAGE_URL).name
        digest, got = hashlib.sha512(), 0
        with urllib.request.urlopen(PACKAGE_URL, timeout=120) as resp, open(archive, "wb") as fh:
            while chunk := resp.read(1 << 20):
                got += len(chunk)
                if got > _PACKAGE_LIMIT:
                    raise InstallError("refused: the Codex package is larger than expected; "
                                       "nothing was installed")
                digest.update(chunk)
                fh.write(chunk)
        integrity = "sha512-" + base64.b64encode(digest.digest()).decode()
        if integrity != PACKAGE_INTEGRITY:
            raise InstallError(f"refused: {archive.name} has integrity {integrity}, not the "
                               f"pinned {PACKAGE_INTEGRITY}; nothing was installed")
        staged = Path(tmp) / VERSION
        staged.mkdir(mode=0o700)
        part = staged / "codex"
        with tarfile.open(archive) as tar:
            try:
                member = tar.getmember(PACKAGE_MEMBER)
            except KeyError:
                member = None
            if member is None or not member.isreg() or member.size > _MEMBER_LIMIT:
                raise InstallError(f"refused: {archive.name} has no regular file "
                                   f"{PACKAGE_MEMBER}; nothing was installed")
            source = tar.extractfile(member)
            binary_digest = hashlib.sha256()
            with source, open(part, "wb") as fh:
                while chunk := source.read(1 << 20):
                    binary_digest.update(chunk)
                    fh.write(chunk)
        if binary_digest.hexdigest() != BINARY_SHA256:
            raise InstallError(f"refused: {PACKAGE_MEMBER} has sha256 {binary_digest.hexdigest()}, "
                               f"not the pinned {BINARY_SHA256}; nothing was installed")
        part.chmod(0o755)
        staged.chmod(0o755)
        shutil.rmtree(dest.parent, ignore_errors=True)
        staged.rename(dest.parent)
    if find() is None:
        shutil.rmtree(dest.parent, ignore_errors=True)
        raise InstallError("refused: the installed Codex did not pass its checks; it was removed")
    return (f"Codex {VERSION} installed at {dest} (npm package SHA-512 and the codex "
            f"executable's sha256 {BINARY_SHA256} checked)")


def command(
    argv: list[str], *, home: Path, workdir: Path, binary_dir: Path, sockets=()
) -> list[str]:
    """The owner-UID Seatbelt launch of the trusted model client (the app-server).

    Not an agent execution path: Codex's own tools are off and verified off, and
    the agent's tool calls run in leased worker slots behind ``sockets`` (see the
    module docstring). Refused, before anything is built, while ``readiness`` is
    NOT READY. The token is never on this command line: ``AppServer`` gives it to
    the child's environment only.
    """
    from harness.runtime import macos_seatbelt
    from harness.subscription.codex_runtime import RuntimeUnavailable

    require_ready()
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


# ---- Text-only Mac conversation (desktop/native-macos/runtime/chat.py) --------
#
# Not the workflow runtime above. It runs the person's own signed-in Codex CLI
# (`codex exec`) for one text reply, with every tool surface turned off by
# Codex's own settings and checked again on the events it reports:
#   * the user's config.toml and execpolicy rules are not loaded, and the MCP
#     server table is emptied, so no MCP server, profile, hook or customization
#     the person configured is started;
#   * shell/exec, patching, image viewing, browser/computer use, plugins, apps,
#     skills, goals, sub-agents, tool search and web search are off
#     (``codex_runtime.FEATURES_OFF`` plus the settings below); approval is
#     ``never`` and the sandbox read-only, so a tool call could change nothing;
#   * the working directory is an empty private folder, no project instructions
#     or environment context are sent, and nothing is persisted (``--ephemeral``).
# tests/native_runtime/test_chat_codex.py runs the real pinned CLI against a local
# fixture Responses server and asserts the request offers the model no tools
# (``chat_tools_refusal``). The reply is accepted only when every reported item
# is an agent message or reasoning (``chat_reply``): any command, file change,
# MCP call or web search event discards it. Only Codex versions whose behaviour
# was checked with that test (``CHAT_VERSIONS``) are used for this: the pinned
# workflow VERSION, and newer Homebrew/npm releases people already have
# installed. Add a version here only after that test passes against it
# (HASKAP_TEST_CODEX_CLI=<its codex>); every other version is refused.
CHAT_VERSION = VERSION
CHAT_VERSIONS = (VERSION, "0.166.0")
CHAT_ITEMS = frozenset({"agent_message", "reasoning"})


def chat_catalog(binary: Path, directory: Path, env: dict[str, str]) -> Path:
    """Codex's own offline bundled model list with each model's tool modes removed.

    The same edits as ``codex_runtime.model_catalog``: no code mode, sub-agents,
    patch tool or tool search on any model, so the model is offered no tool
    (``apply_patch`` otherwise comes from the model entry, not a feature flag).
    Raises ValueError (no CLI text) when the list cannot be read.
    """
    import subprocess

    proc = subprocess.run([str(binary), "debug", "models", "--bundled"], cwd=directory, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=30, check=False, shell=False)
    catalog = json.loads(proc.stdout) if proc.returncode == 0 else None
    models = catalog.get("models") if isinstance(catalog, dict) else None
    if not isinstance(models, list) or not models or any(not isinstance(m, dict) for m in models):
        raise ValueError("unreadable Codex model list")
    for m in models:
        m.update(tool_mode=None, multi_agent_version=None, apply_patch_tool_type=None,
                 supports_search_tool=False, include_skills_usage_instructions=False,
                 include_apps_usage_instructions=False, include_plugin_usage_instructions=False)
        messages = m.get("model_messages")
        if isinstance(messages, dict):
            for k in ("multi_agent", "collaboration_modes", "auto_review", "guardian_v2",
                      "token_budget"):
                messages.pop(k, None)
    out = Path(directory) / "models.json"
    out.write_text(json.dumps(catalog))
    return out


def chat_overrides(system: str, catalog: Path) -> list[str]:
    """The ``-c`` settings that turn every Codex tool surface off for chat."""
    from harness.subscription.codex_runtime import FEATURES_OFF

    over = [
        'approval_policy="never"', 'sandbox_mode="read-only"', 'web_search="disabled"',
        "agents.enabled=false", "tools.experimental_request_user_input.enabled=false",
        "project_doc_max_bytes=0", "include_environment_context=false",
        "include_apps_instructions=false", "include_permissions_instructions=false",
        "include_collaboration_mode_instructions=false", "skills.include_instructions=false",
        "skills.bundled.enabled=false", 'shell_environment_policy.inherit="none"',
        'history.persistence="none"', "check_for_update_on_startup=false",
        "analytics.enabled=false", "mcp_servers={}",
        f"developer_instructions={json.dumps(system)}",
        f"model_catalog_json={json.dumps(str(catalog))}",
    ]
    over += [f"features.{name}=false" for name in FEATURES_OFF]
    return over


def chat_arguments(system: str, catalog: Path) -> list[str]:
    """Fixed ``codex exec`` arguments for one text-only reply read from stdin."""
    args = ["exec", "--json", "--ephemeral", "--skip-git-repo-check",
            "--ignore-user-config", "--ignore-rules", "--sandbox", "read-only",
            "--color", "never"]
    for value in chat_overrides(system, catalog):
        args += ["-c", value]
    return [*args, "-"]


def chat_tools_refusal(tools: object) -> str:
    """Why a Responses request's tool list is not text-only, or "" when it offers none."""
    if tools in (None, []):
        return ""
    if not isinstance(tools, list):
        return "Codex sent an unreadable tool list."
    names = sorted({str(t.get("name") or t.get("type")) if isinstance(t, dict) else "?" for t in tools})
    return "Codex offered tools: " + ", ".join(names)


def chat_reply(output: bytes) -> str:
    """The agent's text from ``codex exec --json`` events, refusing any tool event.

    Raises ValueError (with no provider text) when the stream is unreadable,
    reports an error or failure, never completes, or contains any item other
    than a message or reasoning: a reply that came with a tool event is never shown.
    """
    text, finished = "", False
    for line in output.decode("utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("unreadable event")  # noqa: TRY004 - the documented unreadable-stream error
        kind = event.get("type")
        if kind in ("error", "turn.failed"):
            raise ValueError("turn failed")
        if isinstance(kind, str) and kind.startswith("item."):
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") not in CHAT_ITEMS:
                raise ValueError("tool event")
            if kind == "item.completed" and item.get("type") == "agent_message":
                if not isinstance(item.get("text"), str):
                    raise ValueError("unreadable message")
                text = item["text"]
        elif kind == "turn.completed":
            finished = True
    if not finished:
        raise ValueError("turn did not complete")
    return text
