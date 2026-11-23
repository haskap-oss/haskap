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
import socket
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

    As on Linux, the real OS controls decide: macos_sandbox.available() runs
    the same-user Seatbelt controls (no privileged install is needed or
    suggested) and, only if the optional worker identity helper is installed,
    every control again as a worker UID. HASKAP_NATIVE_WORKFLOWS=0 is
    only an owner off-switch; no value of it can enable execution. A missing or
    failing probe keeps chat mode. Provider-specific readiness and Start's
    capability gates still apply later.
    """
    result = {"agent_execution": False, "conversation_only": True,
              "confinement_verified": False, "execution_reason": EXECUTION_REASON,
              "catalog_entries": False,
              "unsupported": ["browser", "open-terminal-network"]}
    if sys.platform != "darwin" or os.environ.get("HASKAP_NATIVE_WORKFLOWS", "1") != "1":
        return result
    try:
        from harness.runtime import macos_sandbox

        ready, reason = macos_sandbox.available()
    except Exception:  # noqa: BLE001 - a failed probe cannot enable execution or expose diagnostics
        # OS/library diagnostics can contain private paths. Keep them out of
        # the handshake; refusal is enough to prevent enabling the UI.
        return result
    if ready is True:
        # Catalog entries run behind the same verified controls (harness.entries.support
        # .mac_readiness reads this decision), each still filtered by its support refusal.
        result.update(agent_execution=True, conversation_only=False,
                      confinement_verified=True, execution_reason="", catalog_entries=True)
    elif reason:
        result["execution_reason"] = refusal_reason(str(reason))
    return result


# Fixed, path-free explanations keyed by stable reason prefixes (macos_seatbelt
# and the optional worker identity helper in macos_worker). Probe text itself
# never reaches the handshake (it can name private paths). No reason suggests a
# privileged install: the helper is optional and never required.
WORKER_REASONS = (
    ("macOS lets any process of the same user read other processes' arguments",
     ("Native agent runs are off on this Mac: macOS lets any process of the same user "
     "read other processes' arguments and environment, and the sandbox policy did not block it. "
     "Agent commands remain blocked; chat remains available.")),
    ("the native worker identity helper is not installed",
     ("Native agent runs are off on this Mac: the same-user isolation checks did not "
     "all pass. Agent commands remain blocked; chat remains available.")),
    ("the native worker identity helper installation is not valid",
     ("The optional native worker identity helper is installed but failed verification, "
     "and the same-user isolation checks did not all pass. Agent commands remain blocked.")),
    ("the native worker identity controls failed",
     "The optional native worker identity controls failed. Agent commands remain blocked."),
    ("the native worker slots are busy",
     "Native worker slots were busy during validation. Agent commands remain blocked."),
    ("the native worker identity boundary passed its controls",
     ("The native worker identity boundary passed its controls, but workflow "
     "workspaces are not yet staged into worker run roots. Agent commands remain blocked.")),
)


def refusal_reason(reason: str) -> str:
    for marker, text in WORKER_REASONS:
        if marker in reason:
            return text
    return "Native isolation validation failed; agent commands remain blocked."


STARTUP_REASON_ENV = "HASKAP_NATIVE_NOT_READY_REASON"   # macos_sandbox.STARTUP_REASON_ENV


def export_startup_reason(capabilities: dict, owner_off: bool,
                          environ: dict | None = None) -> None:
    """Hands the provider cards the startup check's plain NOT READY reason.

    Only the fixed, path-free ``execution_reason`` of a check that failed, never
    an inherited value and never when the owner turned workflows off. It is text
    for macos_sandbox.startup_refusal and enables nothing.
    """
    env = os.environ if environ is None else environ
    env.pop(STARTUP_REASON_ENV, None)
    if not capabilities.get("agent_execution") and not owner_off:
        env[STARTUP_REASON_ENV] = str(capabilities.get("execution_reason") or EXECUTION_REASON)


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
    # Catalog entries' pinned sources are fetched into the data folder, never into the app
    # bundle (an added file breaks its code signature): harness.entries.registry.
    result["HASKAP_UPSTREAM_ROOT"] = str(data / "upstream")
    result["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    result["OPENHANDS_SUPPRESS_BANNER"] = "1"
    return result


def available_port(port: int) -> int:
    """The requested loopback port, or 0 (any free port) when something already holds it.

    The desktop app asks for 8765 so browser links stay stable, but another program,
    including an older Haskap still running, may already listen there. Starting on a
    free port beats refusing to start; the handshake reports the real address.
    """
    if port == 0:
        return 0
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Same option the HTTP server sets, so a port left in TIME_WAIT by the last
    # run still counts as free and the address stays stable across restarts.
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind(("127.0.0.1", port))
    except OSError:
        print(f"Port {port} is in use; starting on a free port instead.", file=sys.stderr)
        return 0
    finally:
        probe.close()
    return port


def serve(source: Path, data: Path, port: int, output) -> int:
    os.environ.clear()
    os.environ.update(native_environment(data, _START_ENV))
    # Two fixed import roots, never cwd or PYTHONPATH: the harness source root and
    # this launcher's own folder (accounts/chat/routes). Under `python -I` the
    # script folder is not on sys.path, so name it explicitly.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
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
    # From credentials, not harness.agents.roles: roles loads the agent SDK (openhands,
    # litellm, mcp; about 230 MB resident) that serving the page never needs.
    credentials.harden_environment(credentials.credential_env_names(config))
    owner_off = os.environ.get("HASKAP_NATIVE_WORKFLOWS", "1") != "1"
    capabilities = workflow_capabilities()
    # The provider adapters (native Claude/Codex, the plan broker) and every
    # child command read this one startup decision: "1" only after the real
    # controls passed, otherwise "0" so no continuation can treat an inherited
    # value as permission.
    os.environ["HASKAP_NATIVE_WORKFLOWS"] = "1" if capabilities["agent_execution"] else "0"
    export_startup_reason(capabilities, owner_off)
    server = backend_serve(config=config, config_path=config_path,
                           tickets_root=resolve("tickets"), port=available_port(port))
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
            # The poll interval only bounds how soon a shutdown() from another thread is
            # seen (none is used here: SIGTERM interrupts the wait at once). A longer
            # interval keeps the idle process from waking several times a second.
            server.serve_forever(poll_interval=2.0)
        except KeyboardInterrupt:
            pass
    finally:
        native_chat.close()
        server.server_close()
    return 0


MARKS = {"ok": "[ok]  ", "warn": "[!!]  ", "missing": "[--]  "}


def chatgpt_connection_check() -> tuple[str, str, str, str]:
    """The ChatGPT plan's connection row: one TLS handshake inside Codex's own policy.

    ``native_codex.tls_control`` (fresh; nothing but the handshake is sent). A
    warning, never a blocking item: it decides ChatGPT turns, not agent isolation.
    """
    name = "ChatGPT plan connection"
    try:
        from harness.subscription import native_codex

        why = native_codex.tls_control(fresh=True)
    except Exception as exc:  # noqa: BLE001 - report the failure type only
        why = f"the connection check failed ({type(exc).__name__})"
    if not why:
        return ("ok", name, "a secure connection to chatgpt.com works inside Codex's sandbox", "")
    return ("warn", name, why, "ChatGPT turns would fail to connect; run scripts/macos_tls_probe.py")


def doctor(source: Path, output) -> int:
    """Run the real native isolation probes and print a READINESS report.

    Read-only: no backend, VM, install or agent command starts. The
    verdict is macos_sandbox.available() itself; exit 0 means the report ran
    (READY or NOT READY), 2 means it could not run.
    """
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    print("runtime: native macOS process; no virtual machine", file=output)
    try:
        from harness.runtime import macos_sandbox

        ready, checks = macos_sandbox.doctor()
    except Exception as exc:  # noqa: BLE001 - report the failure type only, never private text
        print(f"NATIVE ISOLATION CHECK FAILED ({type(exc).__name__}); agent execution stays blocked",
              file=output)
        return 2
    if sys.platform == "darwin":
        checks = [*checks, chatgpt_connection_check()]
    print("READINESS", file=output)
    for status, name, detail, *action in checks:
        print(f"  {MARKS[status]}{name:<34} {detail}", file=output)
        if action and action[0] and status != "ok":
            print(f"        -> {action[0]}", file=output)
    print(file=output)
    if ready:
        print("READY: agent execution is enabled behind the verified native isolation.",
              file=output)
    else:
        blocking = sum(1 for c in checks if c[0] == "missing")
        print(f"NOT READY: {blocking} blocking item(s), marked [--] above. "
              "Agent commands stay blocked; chat remains available.", file=output)
    output.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="read-only prerequisite report")
    action.add_argument("--serve", action="store_true", help="start the actual local API")
    action.add_argument("--doctor", action="store_true",
                        help="run the real native isolation probes and print a readiness report")
    parser.add_argument("--source-root", type=Path, default=default_source())
    parser.add_argument("--data-root", type=Path, default=default_data())
    parser.add_argument("--port", type=int, default=0, help="loopback port; 0 chooses a free port")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    source, data = args.source_root.expanduser().resolve(), args.data_root.expanduser().resolve()
    if args.doctor:
        return doctor(source, sys.stdout)
    # The readiness probe in report() imports the harness from this source.
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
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
