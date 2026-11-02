#!/usr/bin/env python3
"""Start the real Haskap API as a local Mac process, never a virtual machine.

Stdout is a private, one-line JSON handshake to the owning native application.
It can contain a first-run setup grant: do not print, save or forward it to logs.
All backend diagnostics go to stderr. --check is read-only and emits no secrets.
This launcher does not replace Linux agent isolation with unconfined execution.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import os
import signal
import sys
from pathlib import Path

PACKAGES = ("pydantic", "PyYAML", "litellm", "openhands-sdk", "openhands-tools",
            "openhands-workspace", "openhands-agent-server", "pypdf", "PyJWT", "Pillow")
EXECUTION_REASON = (
    "Native workflow validation is unfinished. Agent commands remain blocked "
    "until the native isolation checks pass; no VM or unconfined fallback will be started."
)


def default_source() -> Path:
    return Path(__file__).resolve().parents[3]


def default_data() -> Path:
    return Path.home() / "Library" / "Application Support" / "Haskap Native"


def workflow_capabilities() -> dict:
    """One startup decision for the app and API; never an environment-only proof.

    The normal app does not set the experimental flag. Even an explicit opt-in
    must pass the real OS controls. A missing or failing probe keeps chat mode.
    Provider-specific readiness and Start's capability gates still apply later.
    """
    result = {"agent_execution": False, "conversation_only": True,
              "confinement_verified": False, "execution_reason": EXECUTION_REASON,
              "unsupported": ["browser", "open-terminal-network"]}
    if sys.platform != "darwin" or os.environ.get("HASKAP_NATIVE_WORKFLOWS") != "1":
        return result
    try:
        from harness.runtime import macos_sandbox

        ready, reason = macos_sandbox.available()
    except Exception:  # noqa: BLE001 - a failed probe cannot enable execution or expose diagnostics
        # OS/library diagnostics can contain private paths. Keep them out of
        # the handshake; refusal is enough to prevent enabling the UI.
        return result
    if ready is True:
        result.update(agent_execution=True, conversation_only=False,
                      confinement_verified=True, execution_reason="")
    elif reason:
        result["execution_reason"] = refusal_reason(str(reason))
    return result


# Fixed, path-free explanations keyed by macos_worker's stable reason prefixes.
# Probe text itself never reaches the handshake (it can name private paths).
WORKER_REASONS = (
    ("the native worker identity helper is not installed",
     "Native workflows need the worker identity helper, which is not installed. "
     "Agent commands remain blocked. An administrator can install it with "
     "`sudo desktop/native-macos/worker-helper/install.sh`."),
    ("the native worker identity helper installation is not valid",
     "The native worker identity helper is installed but failed verification. "
     "Agent commands remain blocked; re-run the helper installer."),
    ("the native worker identity controls failed",
     "The native worker identity controls failed. Agent commands remain blocked."),
    ("the native worker slots are busy",
     "Native worker slots were busy during validation. Agent commands remain blocked."),
    ("the native worker identity boundary passed its controls",
     "The native worker identity boundary passed its controls, but workflow "
     "workspaces are not yet staged into worker run roots. Agent commands remain blocked."),
)


def refusal_reason(reason: str) -> str:
    for marker, text in WORKER_REASONS:
        if marker in reason:
            return text
    return "Native isolation validation failed; agent commands remain blocked."


def report(source: Path, data: Path, *, capabilities: dict | None = None) -> dict:
    missing = []
    for name in PACKAGES:
        try:
            importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(name)
    valid_source = all((source / item).is_file() for item in
                       ("pyproject.toml", "config/pipeline.yaml", "harness/ui/server.py"))
    capabilities = workflow_capabilities() if capabilities is None else capabilities
    return {
        "protocol": 1,
        "ok": valid_source and not missing and sys.version_info >= (3, 12),
        "runtime": "native-process", "virtual_machine": False,
        "python": sys.executable, "python_supported": sys.version_info >= (3, 12),
        "source_valid": valid_source, "source_root": str(source),
        "data_root": str(data), "missing_packages": missing,
        "agent_execution": capabilities["agent_execution"],
        "execution_reason": capabilities["execution_reason"],
        "native_capabilities": dict(capabilities),
    }


def native_environment(data: Path, base: dict[str, str]) -> dict[str, str]:
    """Use a distinct native store; never inherit the stopped VM's directories."""
    result = dict(base)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "HASKAP_ARCHIVE_ROOT",
                 "HASKAP_TOOLCHAINS", "HASKAP_SUBSCRIPTIONS", "HASKAP_SANDBOX",
                 "HASKAP_SANDBOX_VIEW", "HASKAP_RELOCATION_PAIRS"):
        result.pop(name, None)
    result["HASKAP_HOME"] = str(data)
    result["HASKAP_NATIVE_DESKTOP"] = "1"
    result["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    result["OPENHANDS_SUPPRESS_BANNER"] = "1"
    return result


def serve(source: Path, data: Path, port: int, output) -> int:
    os.environ.clear()
    os.environ.update(native_environment(data, _START_ENV))
    sys.path.insert(0, str(source))
    os.chdir(source)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Treat this as a normal application entry point, not a scratch helper.
    # The state store still performs its ordinary ownership/path checks.
    from harness.runtime import credentials, root_move
    root_move.ensure_home()
    from harness.access import setup
    from harness.config import load_config
    from harness.paths import resolve
    from harness.ui.server import serve as backend_serve

    credentials.apply_saved_provider_keys()
    config_path = source / "config" / "pipeline.yaml"
    config = load_config(config_path)
    from harness.agents.roles import credential_env_names
    credentials.harden_environment(credential_env_names(config))
    capabilities = workflow_capabilities()
    if not capabilities["agent_execution"]:
        # No provider adapter or resumed continuation may interpret a requested
        # flag as permission when the OS controls refused it.
        os.environ["HASKAP_NATIVE_WORKFLOWS"] = "0"
    server = backend_serve(config=config, config_path=config_path,
                           tickets_root=resolve("tickets"), port=port)
    # Load the native-only extension from this launcher's fixed source folder.
    # Its routes preserve owner, local-client and same-origin checks.
    import accounts
    from chat import ChatService
    from routes import attach

    if capabilities["agent_execution"]:
        # Canonical status belongs to the official provider runtime, not the
        # separate CLI-login badge shown by the tools-disabled chat extension.
        from harness.subscription import claude_signin

        try:
            claude_signin.status()
        except Exception as exc:  # noqa: BLE001 - a status read must not stop other provider routes
            print(f"Native provider status unavailable: {type(exc).__name__}", file=sys.stderr)
        server.RequestHandlerClass.state.fill_profile_defaults()
    native_chat = ChatService()
    attach(server, accounts, native_chat, capabilities=capabilities)
    try:
        handshake = {**report(source, data, capabilities=capabilities), "ok": True,
                     "url": f"http://127.0.0.1:{server.server_address[1]}"}
        if setup.needed():
            handshake["setup_grant"] = setup.begin().token
        output.write(json.dumps(handshake) + "\n")
        output.flush()
        # Interrupt on the main thread; server_close cleans up its background
        # threads. No process-name lookup, VM command or unrelated PID is used.
        def stop(_signum, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
    finally:
        native_chat.close()
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="read-only prerequisite report")
    action.add_argument("--serve", action="store_true", help="start the actual local API")
    parser.add_argument("--source-root", type=Path, default=default_source())
    parser.add_argument("--data-root", type=Path, default=default_data())
    parser.add_argument("--port", type=int, default=0, help="loopback port; 0 chooses a free port")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    source, data = args.source_root.expanduser().resolve(), args.data_root.expanduser().resolve()
    status = report(source, data)
    if args.check or not status["ok"]:
        print(json.dumps(status), flush=True)
        return 0 if status["ok"] else 2
    output = sys.stdout
    try:
        with contextlib.redirect_stdout(sys.stderr):
            return serve(source, data, args.port, output)
    except Exception as exc:  # noqa: BLE001 - redact arbitrary startup exceptions at the process boundary
        # Runtime exceptions can contain submitted credentials or tokens. Give
        # the type and a stable action, never exception text or a traceback.
        output.write(json.dumps({"protocol": 1, "ok": False,
                                 "error_type": type(exc).__name__,
                                 "error": f"Native backend could not start ({type(exc).__name__}). "
                                          "Check the native runtime dependencies and data folder.",
                                 "agent_execution": False}) + "\n")
        output.flush()
        return 1


_START_ENV = dict(os.environ)
if __name__ == "__main__":
    raise SystemExit(main())
