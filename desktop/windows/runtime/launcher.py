"""Start the real Haskap API as a local Windows process: no Docker, no WSL, no VM.

The Windows desktop app's default backend (desktop/electron/local_backend.cjs starts it; its
Docker engine is the opt-in, HASKAP_DESKTOP_BACKEND=docker), run on the installer's own
Python with Haskap's locked packages (desktop/electron/stage_runtime.py --windows-runtime),
which also runs --check on it before packaging. --stop-linux-vm stops Haskap's Linux VM as the
app quits. Stdout is a private, one-line JSON
handshake to the owning desktop application (same contract as
desktop/macos/runtime/launcher.py); it can carry a first-run setup grant, so never
print or log it. Diagnostics go to stderr. --check is read-only. --claude-signin runs Claude
Code's own sign-in at the console the app's "Sign in to Claude in Terminal" opens
(desktop/electron/signin.cjs).
Catalog entries are enabled only when harness.platform.windows.windows_sandbox.available() says
the AppContainer + Job object sandbox works; otherwise chat only, never unconfined.
Once it serves, it installs what Haskap needs on this PC and lacks (install_missing: its own
git, BusyBox), so nobody has to install them before opening the app.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

PACKAGES = ("pydantic", "PyYAML", "litellm", "pypdf", "PyJWT", "Pillow")
EXECUTION_REASON = ("Native Windows isolation is not verified on this PC. Agent commands "
                    "remain blocked; no Docker, VM or unconfined fallback will be started.")
_START_ENV = dict(os.environ)


def default_source() -> Path:
    return Path(__file__).resolve().parents[3]


def default_data() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Haskap Native"


def workflow_capabilities() -> dict:
    """One startup decision for the app and API; the real sandbox probe decides.

    HASKAP_NATIVE_WORKFLOWS=0 is only an owner off-switch and no value enables
    execution. Any probe failure or exception keeps chat mode, with a fixed reason
    (probe text can name private paths, so it is never forwarded).
    """
    result = {"agent_execution": False, "conversation_only": True,
              "confinement_verified": False, "execution_reason": EXECUTION_REASON,
              "catalog_entries": False, "unsupported": ["browser", "open-terminal-network"]}
    if sys.platform != "win32" or os.environ.get("HASKAP_NATIVE_WORKFLOWS", "1") != "1":
        return result
    try:
        from harness.platform.windows import windows_sandbox

        ready, _reason = windows_sandbox.available()
    except Exception:  # noqa: BLE001 - a failed probe cannot enable execution or expose text
        return result
    if ready is True:
        result.update(agent_execution=True, conversation_only=False,
                      confinement_verified=True, execution_reason="", catalog_entries=True)
    return result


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
    """A distinct native store; nothing inherited from the Docker backend's layout."""
    result = dict(base)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "HASKAP_ARCHIVE_ROOT",
                 "HASKAP_TOOLCHAINS", "HASKAP_SUBSCRIPTIONS", "HASKAP_SANDBOX",
                 "HASKAP_SANDBOX_VIEW", "HASKAP_RELOCATION_PAIRS"):
        result.pop(name, None)
    result["HASKAP_HOME"] = str(data)
    result["HASKAP_NATIVE_DESKTOP"] = "1"
    result["HASKAP_UPSTREAM_ROOT"] = str(data / "upstream")
    result["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    return result


# What the app installs by itself as it starts, when one is missing and setup can install it
# (harness.install): Haskap's own git where this PC has no Git for Windows recent enough
# (harness.runtime.own_git), and BusyBox, the POSIX shell commands in Haskap's workspace run in.
# These are what .\setup.ps1 installs before anything else; the model clients, Chrome and the
# catalog entries stay the owner's choice and are never downloaded unasked.
AUTO_INSTALL = ("git", "busybox")


def install_missing(log=None) -> list[str]:
    """Install AUTO_INSTALL's missing parts with setup's own checks; returns the ids tried.

    Runs after the handshake, in a thread of the backend, so a download never holds up the
    app's start. A failure is said on stderr (the app's startup log) and never stops the
    backend: the page says what is missing, and the next start tries again.
    """
    log = sys.stderr if log is None else log
    from harness import install

    try:
        found = install.components()
    except Exception as exc:  # noqa: BLE001 - never stops the backend
        print(f"Checking what is installed failed ({type(exc).__name__})", file=log, flush=True)
        return []
    tried = []
    for c in found:
        if c.id not in AUTO_INSTALL or c.state != "missing" or not c.installable:
            continue
        tried.append(c.id)
        print(f"Installing {c.name} ({c.feature}) ...", file=log, flush=True)
        try:
            ok, line = install.install_component(c.id)
        except Exception as exc:  # noqa: BLE001 - never stops the backend
            ok, line = False, f"{c.id}: the install stopped ({type(exc).__name__})"
        print(("  " if ok else "  !! ") + line, file=log, flush=True)
    return tried


def available_port(port: int) -> int:
    """The requested loopback port, or 0 (any free port) when something already holds it."""
    if port == 0:
        return 0
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # No SO_REUSEADDR: on Windows it lets a second socket share a live listener's port.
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
    sys.path.insert(0, str(source))
    os.chdir(source)
    data.mkdir(parents=True, exist_ok=True)
    from harness.runtime import credentials, root_move
    root_move.ensure_home()
    from harness.access import setup
    from harness.config import load_config
    from harness.paths import resolve
    from harness.ui.server import serve as backend_serve

    credentials.apply_saved_provider_keys()
    config_path = source / "config" / "pipeline.yaml"
    config = load_config(config_path)
    credentials.harden_environment(credentials.credential_names())
    capabilities = workflow_capabilities()
    # Every child and provider adapter reads this one startup decision.
    os.environ["HASKAP_NATIVE_WORKFLOWS"] = "1" if capabilities["agent_execution"] else "0"
    try:  # leftovers (AppContainer profiles, ACEs) of dead launches; best effort
        from harness.platform.windows import windows_jail

        windows_jail.sweep()
    except Exception as exc:  # noqa: BLE001 - never stops startup
        print(f"Sandbox sweep skipped: {type(exc).__name__}", file=sys.stderr)
    server = backend_serve(config=config, config_path=config_path,
                           tickets_root=resolve("tickets"), port=available_port(port))
    try:
        handshake = {**report(source, data, capabilities=capabilities), "ok": True,
                     "url": f"http://127.0.0.1:{server.server_address[1]}"}
        if setup.needed():
            handshake["setup_grant"] = setup.begin().token
        output.write(json.dumps(handshake) + "\n")
        output.flush()
        # What Haskap needs on this PC and lacks (its own git, BusyBox), installed while it
        # serves: nobody installs anything before opening the app.
        threading.Thread(target=install_missing, name="haskap-install-missing",
                         daemon=True).start()

        def stop(_signum, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
        with contextlib.suppress(AttributeError, ValueError):
            signal.signal(signal.SIGBREAK, stop)  # type: ignore[attr-defined]
        try:
            server.serve_forever(poll_interval=2.0)
        except KeyboardInterrupt:
            pass
    finally:
        server.server_close()
    return 0


def stop_linux_vm(source: Path, data: Path) -> int:
    """Stop Haskap's Linux VM, unless a run still uses it (runs go on without the app).

    Run by the app once the local API ended: Windows ends that process at once, so it cannot do
    this as it closes, as the Mac's does.
    """
    os.environ.clear()
    os.environ.update(native_environment(data, _START_ENV))
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from harness.machines import windows_vm

    windows_vm.stop_on_quit()
    return 0


def doctor(source: Path, output) -> int:
    """Read-only readiness report from the real sandbox probe; exit 0 = the report ran."""
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    print("runtime: native Windows process; no Docker, WSL or virtual machine", file=output)
    try:
        from harness.platform.windows import windows_sandbox

        ready, reason = windows_sandbox.available()
    except Exception as exc:  # noqa: BLE001 - type only, never private text
        print(f"NATIVE ISOLATION CHECK FAILED ({type(exc).__name__}); agent execution stays blocked",
              file=output)
        return 2
    if ready is True:
        print("READY: agent execution is enabled behind the verified native isolation.",
              file=output)
    else:
        print("NOT READY: " + (str(reason) or "the Windows sandbox check failed")
              + ". Agent commands stay blocked; chat remains available.", file=output)
    output.flush()
    return 0


def claude_signin(source: Path, data: Path) -> int:
    """Claude Code's own sign-in at this console, into the native backend's Claude folder.

    What the Docker route runs in its container (desktop/windows/backend/entrypoint.py
    _claude_signin), on this PC: the pinned, verified Claude Code with the CLAUDE_CONFIG_DIR of the
    local API's sign-in in a terminal (same --data-root, same environment as --serve). The person
    pastes Anthropic's code at Claude Code's own prompt; Haskap reads and relays nothing. API keys
    are left out so the subscription is used. A child process, not exec: Windows has no exec, and
    its os.execv does not quote arguments. Returns Claude Code's exit code.
    """
    if not sys.stdin.isatty():
        raise RuntimeError("Claude Code's sign-in needs a console: choose Sign in to Claude in "
                           "Terminal in Haskap's Account menu.")
    os.environ.clear()
    os.environ.update(native_environment(data, _START_ENV))
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))
    from harness.runtime import root_move

    root_move.ensure_home()  # the owner-only data folder, as --serve makes it
    from harness.subscription import claude_code as cc

    found = cc.installed()
    if not found:
        raise RuntimeError("Haskap's pinned Claude Code is not installed yet: install it in "
                           "Haskap's Settings > System > Tools, then sign in again.")
    refusal = cc.binary_refusal(found)
    if refusal:
        raise RuntimeError(refusal)
    config = cc.terminal_dir()
    env = {key: value for key, value in os.environ.items()
           if key not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")}
    env["CLAUDE_CONFIG_DIR"] = str(config)
    binary = str(found["binary"])
    # (In that folder: no project's settings count there.)
    return subprocess.run([binary, "auth", "login", "--claudeai"], env=env, cwd=str(config),
                          check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="read-only prerequisite report")
    action.add_argument("--serve", action="store_true", help="start the actual local API")
    action.add_argument("--doctor", action="store_true", help="print the sandbox readiness report")
    action.add_argument("--stop-linux-vm", action="store_true",
                        help="stop Haskap's Linux VM unless a run uses it")
    action.add_argument("--claude-signin", action="store_true",
                        help="run Claude Code's own sign-in at this console")
    parser.add_argument("--source-root", type=Path, default=default_source())
    parser.add_argument("--data-root", type=Path, default=default_data())
    parser.add_argument("--port", type=int, default=0, help="loopback port; 0 chooses a free port")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    source, data = args.source_root.expanduser().resolve(), args.data_root.expanduser().resolve()
    if args.doctor:
        return doctor(source, sys.stdout)
    if args.stop_linux_vm:
        return stop_linux_vm(source, data)
    if args.claude_signin:
        try:
            return claude_signin(source, data)
        except (OSError, RuntimeError) as exc:
            print(f"Haskap Claude sign-in: {exc}", file=sys.stderr)
            return 1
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
    except Exception as exc:  # noqa: BLE001 - redact arbitrary startup exceptions
        output.write(json.dumps({"protocol": 1, "ok": False,
                                 "error_type": type(exc).__name__,
                                 "error": f"Native backend could not start ({type(exc).__name__}).",
                                 "agent_execution": False}) + "\n")
        output.flush()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
