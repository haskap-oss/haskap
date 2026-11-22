#!/usr/bin/env python3
"""Run Haskap's Linux backend on Windows without exposing host files.

Only the Python standard library is needed on the host. The original Linux
installer and sandbox run in the local Docker Linux engine (or Haskap's managed
Windows VM) at the host's own architecture; no native sandbox is bypassed.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

IMAGE = "haskap-desktop:local"
CONTAINER = "haskap-desktop"
VOLUME = "haskap-desktop-data"
DATA_PATH = "/home/haskap/haskap-data"
MANAGED_LABEL = "org.haskap.desktop.managed"
DEFAULT_PORT = 8765
# The packaged app stages this file at <package-root>/scripts/desktop.py, so its
# parent is the staged Haskap source the image is built from. The repository's
# source of truth is desktop/windows/backend/desktop.py; main() refuses a root
# that is not a Haskap source tree.
ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = "/opt/haskap/desktop/entrypoint.py"
GUEST_PYTHON = "/opt/haskap/.venv/bin/python"
START_TIMEOUT = 1800
EXCLUDED_PARTS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".ruff_cache", ".mypy_cache", "haskap-data", "dist", ".DS_Store",
    ".ssh", ".aws", ".azure", ".kube", ".gnupg", ".npmrc", ".pypirc", ".netrc",
})



# The container's own options. Haskap's sandbox inside it (bubblewrap, Landlock and
# seccomp) is the boundary, as on native Linux, so the container must not stand in its
# way: Docker's seccomp and AppArmor profiles block the namespaces and seccomp listener
# it makes, and Docker's masked /proc paths stop bubblewrap mounting a fresh /proc for
# its PID namespace (systempaths). No privilege, capability or host mount is added.
SECURITY_OPTS = ("seccomp=unconfined", "apparmor=unconfined", "systempaths=unconfined")


def security_args() -> list[str]:
    return [arg for opt in SECURITY_OPTS for arg in ("--security-opt", opt)]


class DesktopError(RuntimeError):
    """An actionable host/runtime problem, safe to show without a traceback."""


def choose_port(preferred: int = DEFAULT_PORT) -> int:
    """The preferred loopback port when it is free, otherwise any free one.

    Only used when creating a new container without --port: the container keeps the
    port it was created with, so later starts and browser links stay on it. Something
    else on 8765 (an older Haskap, another dev server) no longer stops a first start.
    """
    for port in (preferred, 0):
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind(("127.0.0.1", port))
            chosen = probe.getsockname()[1]
        except OSError:
            continue
        finally:
            probe.close()
        if chosen >= 1024:
            if chosen != preferred:
                print(f"Port {preferred} is in use; Haskap will use port {chosen}.", flush=True)
            return chosen
    raise DesktopError("No free local port was found for Haskap. Close other local servers and retry.")


def validate_port(value: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("port must be an integer from 1024 to 65535") from exc
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be from 1024 to 65535")
    return port


def validate_endpoint(endpoint: str) -> None:
    """Never send source, credentials, or a loopback-published service to a remote daemon."""
    if endpoint.startswith("unix:///") or endpoint.startswith("npipe:////./pipe/"):
        return
    raise DesktopError(
        "Haskap requires a local Docker engine. Remote TCP/SSH contexts are refused. "
        "Select your local Docker Desktop context and clear DOCKER_HOST if it names a remote host."
    )


def _context_excluded(relative: Path) -> bool:
    return (any(part in EXCLUDED_PARTS for part in relative.parts)
            or relative.suffix in {".pyc", ".pyo", ".zip", ".tar", ".gz"}
            or any(part.startswith(".haskap") or part == ".env"
                   or (part.startswith(".env.") and part not in {".env.example", ".env.sample"})
                   for part in relative.parts))


def build_context(root: Path, destination: Path) -> None:
    """Create a source-only Docker context; never follow symlinks outside the checkout."""
    root = root.resolve()
    destination = destination.resolve()
    private_roots = []
    for key in ("HASKAP_HOME", "HASKAP_DATA_HOME", "HASKAP_CONFIG_HOME",
                "HASKAP_STATE_HOME", "HASKAP_TOOLCHAINS", "HASKAP_ARCHIVE_ROOT"):
        raw = os.environ.get(key, "").strip()
        if raw:
            candidate = Path(raw).expanduser()
            private_roots.append((root / candidate).resolve() if not candidate.is_absolute()
                                 else candidate.resolve())
    if os.environ.get("HASKAP_LAYOUT", "").strip().lower() == "xdg":
        xdg_defaults = {"XDG_CONFIG_HOME": ".config", "XDG_STATE_HOME": ".local/state",
                        "XDG_DATA_HOME": ".local/share", "XDG_CACHE_HOME": ".cache"}
        for key, default in xdg_defaults.items():
            candidate = Path(os.environ.get(key) or Path.home() / default).expanduser() / "haskap"
            private_roots.append((root / candidate).resolve() if not candidate.is_absolute()
                                 else candidate.resolve())
    with tarfile.open(destination, "w:gz", dereference=False) as archive:
        for current, directories, files in os.walk(root, followlinks=False):
            candidates = sorted(directories + files)
            for name in candidates:
                candidate = Path(current) / name
                relative = candidate.relative_to(root)
                resolved = candidate.resolve()
                excluded = (_context_excluded(relative) or resolved == destination
                            or any(resolved == private or private in resolved.parents
                                   for private in private_roots))
                if excluded:
                    if name in directories:
                        directories.remove(name)
                    continue
                if candidate.is_symlink() and not resolved.is_relative_to(root):
                    raise DesktopError(f"Build refused: source symlink leaves the project: {relative}")
                archive.add(candidate, arcname=relative.as_posix(), recursive=False)



# The engine's reported machine and the image platform built for it. The image is
# always built and run at the engine's own architecture (never an emulated one).
ENGINE_PLATFORMS = {"x86_64": "linux/amd64", "amd64": "linux/amd64",
                    "aarch64": "linux/arm64", "arm64": "linux/arm64"}


DOCKER_INSTALL_URL = "https://docs.docker.com/desktop/setup/install/windows-install/"
DOCKER_MISSING = (
    "Haskap runs its agents inside Docker Desktop, which is not installed on this computer.\n"
    f"1. Download and install Docker Desktop for Windows: {DOCKER_INSTALL_URL}\n"
    "   (keep the default \"Use WSL 2\" option; Windows may ask to restart).\n"
    "2. Open Docker Desktop once and accept its terms.\n"
    "3. Return to Haskap and choose Start Haskap again."
)
# Docker Desktop's first start after a reboot (WSL boot, engine start) can take a while.
DOCKER_START_TIMEOUT = 300
IS_WINDOWS = os.name == "nt"


def docker_desktop_paths() -> tuple[Path | None, Path | None]:
    """Docker Desktop's executable and its bundled CLI, wherever Windows installed them."""
    if not IS_WINDOWS:
        return None, None
    bases = [os.environ.get(name) for name in ("ProgramW6432", "ProgramFiles", "LOCALAPPDATA")]
    for base in filter(None, bases):
        for folder in (Path(base) / "Docker" / "Docker", Path(base) / "Programs" / "Docker" / "Docker"):
            app = folder / "Docker Desktop.exe"
            if app.is_file():
                cli = folder / "resources" / "bin" / "docker.exe"
                return app, cli if cli.is_file() else None
    return None, None


class DockerBackend:
    """The local Docker Desktop engine, or Docker inside Haskap's managed Windows VM."""

    def __init__(self, kind: str = "auto") -> None:
        if kind == "auto":
            kind = "docker"
        if kind not in {"docker", "windows-vm"}:
            raise DesktopError(f"Unknown backend: {kind}")
        self.kind = kind
        self.platform: str | None = None
        self.prefix = ["docker"]
        self.env = os.environ.copy()
        if kind == "docker" and shutil.which("docker") is None:
            # Docker Desktop installed but its CLI folder not on this process's PATH (a
            # fresh install before sign-out, or an app started from a stale environment).
            _, cli = docker_desktop_paths()
            if cli is not None:
                self.prefix = [str(cli)]
                # Docker finds its credential helper (docker-credential-desktop.exe) and
                # plugins (buildx) on PATH, so the CLI's own folder must be on it too.
                self.env["PATH"] = os.pathsep.join(filter(None, [str(cli.parent), self.env.get("PATH")]))
        if kind == "windows-vm":
            config = self.env.get("HASKAP_WINDOWS_VM_SSH_CONFIG")
            if not config:
                config = str(Path(self.env.get("LOCALAPPDATA", str(Path.home()))) /
                             "Haskap" / "vm" / "ssh_config")
            self.prefix = ["ssh", "-T", "-oBatchMode=yes", "-F", config,
                           "haskap-desktop", "sudo", "docker"]

    def execute(self, args: list[str], *, capture: bool = False, check: bool = True,
                timeout: float | None = None, stdin=None) -> subprocess.CompletedProcess:
        # OpenSSH joins remote arguments with spaces before invoking the
        # guest's shell. Send one POSIX-quoted command so Docker format strings
        # and all other structured arguments survive that second parse.
        command = (self.prefix[:-2] + [shlex.join(self.prefix[-2:] + args)]
                   if self.kind == "windows-vm" else self.prefix + args)
        try:
            result = subprocess.run(command, env=self.env, stdin=stdin,
                                    capture_output=capture, text=True, timeout=timeout,
                                    check=False)
        except FileNotFoundError as exc:
            if self.kind == "docker":
                raise DesktopError(DOCKER_MISSING) from exc
            raise DesktopError("The Haskap Windows VM's SSH configuration was not found. "
                               "Use the default Docker Desktop backend instead.") from exc
        except subprocess.TimeoutExpired as exc:
            raise DesktopError("The Linux backend did not respond in time. Check that its VM is running.") from exc
        if check and result.returncode:
            detail = ((result.stderr or result.stdout or "").strip()[-1800:] if capture else "")
            raise DesktopError(f"Linux backend command failed (exit {result.returncode})."
                               + ("\n" + detail if detail else " Check the output above."))
        return result

    def _engine_answers(self) -> bool:
        return self.execute(["version", "--format", "{{.Server.Os}}"], capture=True,
                            check=False, timeout=30).returncode == 0

    def ensure_engine(self, *, timeout: float = DOCKER_START_TIMEOUT, poll: float = 3.0) -> None:
        """Start Docker Desktop when it is installed but not running (Windows only).

        Called only from a deliberate launcher action (Start Haskap, Rebuild), never when the
        app merely opens. A DOCKER_HOST override is the person's own choice and is left alone.
        """
        if self.kind != "docker" or not IS_WINDOWS or self.env.get("DOCKER_HOST", "").strip():
            return
        if self._engine_answers():
            return
        app, _ = docker_desktop_paths()
        if app is None:
            raise DesktopError(DOCKER_MISSING)
        print("Docker Desktop is not running. Starting it now; the first start after a "
              "reboot can take a minute or two...", flush=True)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            subprocess.Popen([str(app)], close_fds=True, creationflags=flags,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise DesktopError(f"Could not start Docker Desktop ({exc}). Open it from the Start "
                               "menu, wait for \"Engine running\", then choose Start Haskap again.") from exc
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(poll)
            if self._engine_answers():
                print("Docker Desktop is running.", flush=True)
                return
        raise DesktopError(
            f"Docker Desktop did not finish starting within {int(timeout // 60)} minutes.\n"
            "Open Docker Desktop and check for a prompt (first-run terms, a WSL update or a "
            "restart request). When it shows \"Engine running\", choose Start Haskap again."
        )

    def check_daemon(self) -> dict:
        if self.kind == "docker":
            explicit = self.env.get("DOCKER_HOST", "").strip()
            if explicit:
                validate_endpoint(explicit)
            self.ensure_engine()
            # Context selection takes precedence over DOCKER_HOST in Docker. Check
            # the selected context too, even when DOCKER_HOST was local.
            context = self.execute(["context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"],
                                   capture=True, timeout=30)
            try:
                endpoint = json.loads(context.stdout.strip())
            except (ValueError, TypeError) as exc:
                raise DesktopError("Could not identify the local Docker endpoint. Start Docker Desktop.") from exc
            if not isinstance(endpoint, str):
                raise DesktopError("Docker returned an invalid endpoint.")
            validate_endpoint(endpoint)
        result = self.execute(["info", "--format", "{{json .}}"], capture=True, timeout=45)
        try:
            info = json.loads(result.stdout)
        except ValueError as exc:
            raise DesktopError("Docker did not return server information. Start the Linux engine.") from exc
        if not isinstance(info, dict):
            raise DesktopError("Docker returned invalid server information. Start the Linux engine.")
        if info.get("OSType") != "linux":
            raise DesktopError("Switch Docker Desktop to Linux containers, then try again.")
        # The image is built for the engine's own architecture, so its kernel
        # runs the backend natively; only the pinned machines are accepted.
        if info.get("Architecture") not in ENGINE_PLATFORMS:
            raise DesktopError(
                "The backend must be a real x86-64 or ARM64 Linux kernel. Container emulation "
                "cannot provide Haskap's syscall sandbox. Use the local Docker Linux engine "
                "running at this computer's own architecture."
            )
        self.platform = ENGINE_PLATFORMS[info["Architecture"]]
        return info

    def inspect_container(self, *, timeout: float = 30) -> dict | None:
        result = self.execute(["container", "inspect", CONTAINER], capture=True, check=False, timeout=timeout)
        if result.returncode:
            # A missing container is expected; other engine errors are not.
            if "No such" in (result.stderr or "") or "not found" in (result.stderr or "").lower():
                return None
            raise DesktopError("Could not inspect Haskap's container. Check that the backend is running.\n"
                               + (result.stderr or "").strip()[-600:])
        try:
            record = json.loads(result.stdout)[0]
        except (ValueError, IndexError, TypeError) as exc:
            raise DesktopError("Docker returned an invalid container record.") from exc
        if not isinstance(record, dict) or not isinstance(record.get("Config"), dict):
            raise DesktopError("Docker returned an invalid container record.")
        labels = record["Config"].get("Labels") or {}
        if not isinstance(labels, dict):
            raise DesktopError("Docker returned invalid container ownership labels.")
        if labels.get(MANAGED_LABEL) != "1":
            raise DesktopError(f"Container name {CONTAINER!r} belongs to another installation; "
                               "Haskap will not change it. Rename it manually or choose a different Docker context.")
        validate_container_config(record)
        return record

    def run_arguments(self, port: int, required_only: bool = False) -> list[str]:
        args = ["run", "--detach", "--init", "--name", CONTAINER,
                "--label", f"{MANAGED_LABEL}=1",
                *security_args(),
                "--publish", f"127.0.0.1:{port}:{port}",
                "--mount", f"type=volume,source={VOLUME},target={DATA_PATH}",
                "--env", f"HASKAP_DESKTOP_PORT={port}",
                # Which engine the person's computer reaches the container through,
                # so the backend can show sign-in commands that work from there.
                "--env", f"HASKAP_DESKTOP_ENGINE={self.kind}", IMAGE, "run"]
        if required_only:
            args.append("--required-only")
        return args

    def image_exists(self) -> bool:
        return self.execute(["image", "inspect", IMAGE], capture=True,
                            check=False, timeout=30).returncode == 0

    def build(self) -> None:
        if self.platform is None:
            raise DesktopError("Check the Docker engine's architecture before building the image.")
        print("Building Haskap's Linux image from the project source...", flush=True)
        with tempfile.TemporaryDirectory(prefix="haskap-build-") as temporary:
            context = Path(temporary) / "context.tar.gz"
            build_context(ROOT, context)
            with context.open("rb") as source:
                self.execute(["build", "--platform", self.platform, "--tag", IMAGE, "--file", "desktop/Dockerfile", "-"],
                             stdin=source)

    def sandbox_probe(self) -> dict:
        result = self.execute(["run", "--rm", *security_args(), IMAGE, "doctor"],
                              capture=True, check=False, timeout=45)
        try:
            report = json.loads(result.stdout)
            if not isinstance(report, dict):
                raise ValueError("invalid report")  # noqa: TRY004 - handled with the JSON errors
        except ValueError:
            report = {"detail": (result.stderr or result.stdout or "probe failed").strip()[-1000:]}
        if result.returncode or report.get("ok") is not True:
            raise DesktopError(
                "The Linux VM cannot run Haskap's sandbox. It needs Landlock ABI 6+, seccomp "
                "user notification and working bubblewrap. No agent execution was started.\n"
                + json.dumps(report, indent=2)
                + "\nWindows: update WSL (run `wsl --update` in a terminal) and Docker Desktop "
                "(Settings > Software updates), restart Docker Desktop, then try again; older "
                "WSL kernels lack Landlock. Changing container permissions cannot add a kernel feature."
            )
        return report

    def claude_signin(self) -> int:
        """Run Claude Code's own sign-in at the person's terminal, inside the container.

        Anthropic's rules leave the sign-in to Claude Code itself in a terminal,
        so nothing is relayed: the terminal is attached (``-it``) and the person
        pastes the code Anthropic's page shows at Claude Code's own prompt.
        """
        if not sys.stdin.isatty():
            raise DesktopError("Claude Code's sign-in needs a terminal. Run this command in one.")
        args = ["exec", "-it", CONTAINER, GUEST_PYTHON, ENTRYPOINT, "claude-signin"]
        if self.kind == "windows-vm":
            # -T in the usual prefix would refuse the terminal the sign-in needs.
            prefix = ["-t" if part == "-T" else part for part in self.prefix[:-2]]
            command = prefix + [shlex.join(self.prefix[-2:] + args)]
        else:
            command = self.prefix + args
        try:
            return subprocess.run(command, env=self.env, check=False).returncode
        except FileNotFoundError as exc:
            raise DesktopError("The Linux backend's engine is not installed or not on PATH.") from exc

    def control(self, command: str, port: int) -> str:
        result = self.execute(["exec", CONTAINER, GUEST_PYTHON, ENTRYPOINT,
                               command, "--port", str(port)], capture=True, timeout=30)
        return result.stdout.strip()


def validate_container_config(record: dict) -> None:
    """Refuse an altered/stale container before starting or trusting its service."""
    config = record.get("Config") or {}
    host = record.get("HostConfig") or {}
    mounts = record.get("Mounts") or []
    problems = []
    if config.get("Image") != IMAGE:
        problems.append("unexpected source image")
    if config.get("User") not in {"haskap", "10001"}:
        problems.append("unexpected execution user")
    if config.get("WorkingDir") != "/opt/haskap":
        problems.append("unexpected working directory")
    if config.get("Entrypoint") != ["python3", ENTRYPOINT]:
        problems.append("unexpected entrypoint")
    if config.get("Cmd") not in (["run"], ["run", "--required-only"]):
        problems.append("unexpected startup command")
    if host.get("Privileged") is not False:
        problems.append("privileged mode was enabled or could not be verified")
    if host.get("NetworkMode") not in {"default", "bridge"}:
        problems.append("unexpected container network mode")
    if host.get("PidMode") not in {"", None} or host.get("IpcMode") not in {"private", "", None}:
        problems.append("shared process/IPC namespaces")
    if host.get("UsernsMode") not in {"", None}:
        problems.append("unexpected user namespace mode")
    if host.get("Binds") or host.get("CapAdd") or host.get("Devices") or host.get("Tmpfs"):
        problems.append("extra host mounts, capabilities or devices")
    if len(mounts) != 1 or not isinstance(mounts[0], dict) or not (
            mounts[0].get("Type") == "volume" and mounts[0].get("Name") == VOLUME
            and mounts[0].get("Destination") == DATA_PATH and mounts[0].get("RW") is True):
        problems.append("the expected data volume is missing or extra mounts were attached")
    # Docker records systempaths=unconfined as empty masked and read-only /proc
    # paths, not as a security option; some versions also keep the option.
    security = set(host.get("SecurityOpt") or []) - {"systempaths=unconfined"}
    if security != set(SECURITY_OPTS) - {"systempaths=unconfined"}:
        problems.append("unexpected sandbox/container security options")
    if host.get("MaskedPaths") != [] or host.get("ReadonlyPaths") not in ([], None):
        problems.append("/proc is masked, so bubblewrap cannot mount its own")
    environment = dict(value.split("=", 1) for value in config.get("Env", []) if "=" in value)
    if environment.get("HASKAP_HOME") != DATA_PATH or environment.get("HASKAP_DESKTOP_CONTAINER") != "1":
        problems.append("unexpected application data/sandbox configuration")
    for key in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "HASKAP_CONFIG_HOME", "HASKAP_STATE_HOME",
                "HASKAP_TOOLCHAINS", "LD_PRELOAD", "PYTHONPATH", "PYTHONHOME"):
        if environment.get(key):
            problems.append("unexpected environment override: " + key)
    if problems:
        raise DesktopError("Haskap's existing container has an unsafe or incompatible configuration: "
                           + "; ".join(problems)
                           + ". Inspect it manually; Haskap will not start or modify it. "
                           "Preserve the data volume when replacing the container.")
    port = published_port(record)
    if environment.get("HASKAP_DESKTOP_PORT") != str(port):
        raise DesktopError("Haskap's configured service port differs from its published port. "
                           "Inspect the container before replacing it; preserve its data volume.")


def published_port(record: dict) -> int:
    """Read configured ports even when Docker clears stopped runtime bindings.

    HostConfig.PortBindings survives a daemon restart or an external stop.
    A running container's actual published ports must agree with that saved
    configuration, rather than trusting either record on its own.
    """
    def one_port(mapping: object) -> int:
        if not isinstance(mapping, dict):
            raise DesktopError("Haskap's container has invalid published ports.")
        found = []
        for internal, bindings in mapping.items():
            if bindings is None:
                continue  # An exposed but unpublished image port grants no host access.
            if not isinstance(internal, str) or not internal.endswith("/tcp") or not isinstance(bindings, list):
                raise DesktopError("Haskap's container has an invalid published port.")
            for binding in bindings:
                if not isinstance(binding, dict) or binding.get("HostIp") != "127.0.0.1":
                    raise DesktopError("Haskap's container is not published only on 127.0.0.1. "
                                       "Inspect it before replacing it; preserve its data volume.")
                try:
                    host = int(binding["HostPort"])
                    guest = int(internal.split("/", 1)[0])
                except (KeyError, TypeError, ValueError) as exc:
                    raise DesktopError("Haskap's container has an invalid published port.") from exc
                if not 1024 <= host <= 65535 or host != guest:
                    raise DesktopError("Haskap's host and guest ports must match and be from 1024 to 65535.")
                found.append(host)
        if len(found) != 1:
            raise DesktopError("Haskap's container must have exactly one loopback-published TCP port.")
        return found[0]

    configured = (record.get("HostConfig") or {}).get("PortBindings")
    runtime = (record.get("NetworkSettings") or {}).get("Ports") or {}
    if configured is not None:
        port = one_port(configured)
        if runtime:
            if one_port(runtime) != port:
                raise DesktopError("Haskap's actual published port differs from its saved configuration.")
        elif _running(record):
            raise DesktopError("Haskap's running container has no active published port.")
        return port
    return one_port(runtime)


def _running(record: dict | None) -> bool:
    return bool(record and record.get("State", {}).get("Running"))


def wait_ready(backend: DockerBackend, port: int, timeout: float = START_TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    next_notice = 0.0
    # Never send loopback readiness probes through a corporate/system proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            record = backend.inspect_container(timeout=min(30, remaining))
        except DesktopError:
            if time.monotonic() >= deadline:
                break
            raise
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        if not _running(record):
            # Diagnostic output must not turn a stopped setup into an unbounded
            # wait, or hide the actual stopped-container error if logs fail.
            try:
                backend.execute(["logs", "--tail", "45", CONTAINER], check=False,
                                timeout=min(5, remaining))
            except DesktopError:
                pass
            raise DesktopError("Haskap stopped during setup. Check the output above, repair the problem, then run again.")
        try:
            with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=min(2, remaining)) as response:
                if response.status == 200:
                    result = json.loads(response.read(1000))
                    if (isinstance(result, dict) and result.get("ok") is True
                            and time.monotonic() < deadline):
                        return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        now = time.monotonic()
        if now >= deadline:
            break
        if now >= next_notice:
            print("Waiting for Haskap setup (first start installs checked dependencies). "
                  "Use the logs command in another terminal for details.", flush=True)
            next_notice = now + 30
        time.sleep(min(1, deadline - now))
    raise DesktopError(
        f"Haskap did not become ready within {timeout:g} seconds. "
        "Setup may still be running; check the backend logs for progress or errors. "
        "The container and its data were left in place. After setup finishes, choose "
        "Start / Reconnect in the app, or run the launcher again."
    )


def open_local_browser(url: str) -> None:
    """Keep a setup token out of browser process arguments by opening a private HTML page."""
    try:
        parsed = urllib.parse.urlsplit(url)
        valid = (not any(ord(character) < 32 or ord(character) == 127 for character in url)
                 and parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
                 and parsed.username is None and parsed.password is None
                 and parsed.port is not None and 1024 <= parsed.port <= 65535
                 and parsed.path in {"", "/"} and not parsed.query)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise DesktopError("The backend returned an unexpected browser address.")
    if "#setup=" not in url:
        webbrowser.open(url)
        return
    # This single user-private page is replaced on the next open; setup grants
    # expire on the server. Do not use a shared fixed path in the global temp dir.
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Haskap"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Haskap"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "haskap"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    page = base / "browser-link.html"
    descriptor, temporary = tempfile.mkstemp(prefix="browser-link-", suffix=".html", dir=base)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            safe = html.escape(url, quote=True)
            output.write(f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={safe}">'
                         f'<title>Open Haskap</title><a href="{safe}">Open Haskap</a>')
        os.chmod(temporary, 0o600)
        os.replace(temporary, page)
    finally:
        Path(temporary).unlink(missing_ok=True)
    webbrowser.open(page.as_uri())


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="run",
                        choices=["run", "build", "doctor", "status", "stop", "logs", "link", "recover-owner",
                                 "claude-signin"])
    parser.add_argument("--backend", choices=["auto", "docker", "windows-vm"], default="auto")
    parser.add_argument("--port", type=validate_port, default=None,
                        help="local port (default 8765; existing containers retain their saved port)")
    parser.add_argument("--no-browser", action="store_true", help="print the address without opening a browser")
    parser.add_argument("--required-only", action="store_true", help="skip optional toolchains, browser, CAD and document tools")
    parser.add_argument("--rebuild", action="store_true", help="rebuild the image; stop the container before replacing its image")
    parser.add_argument("--follow", action="store_true", help="follow container logs until interrupted")
    return parser.parse_args(argv)


def verify_packaged_image(backend: DockerBackend) -> None:
    """Refuse stale packaged UI without stopping a running backend."""
    stamp = ROOT / "desktop" / "package-revision.txt"
    if not stamp.is_file() or not backend.image_exists():
        return
    expected = stamp.read_text().strip()
    result = backend.execute(["image", "inspect", IMAGE, "--format",
                              '{{ index .Config.Labels "org.haskap.desktop.source" }}'],
                             capture=True, check=False)
    actual = (result.stdout or "").strip()
    if result.returncode or actual != expected:
        raise DesktopError("This installation has an older Haskap backend image. It was not stopped or replaced. "
                           "Finish any active runs, then choose the appâ€™s Rebuild Backend action. "
                           "That confirmed action rebuilds the bundled UI and preserves VM data.")


def verify_image_architecture(backend: DockerBackend) -> None:
    """Refuse an existing image built for another architecture than the engine's."""
    if not backend.image_exists():
        return
    result = backend.execute(["image", "inspect", IMAGE, "--format", "{{.Os}}/{{.Architecture}}"],
                             capture=True, check=False, timeout=30)
    actual = (result.stdout or "").strip()
    if result.returncode or actual != backend.platform:
        raise DesktopError(f"Haskap's backend image is for {actual or 'an unknown platform'}, but this "
                           f"Docker engine runs {backend.platform}. It was not started or replaced. "
                           "Finish any active runs, then choose the appâ€™s Rebuild Backend action.")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    backend = DockerBackend(args.backend)
    try:
        if not (ROOT / "pyproject.toml").is_file() or not (ROOT / "harness").is_dir():
            raise DesktopError("Run scripts/desktop.py from the Haskap package root (the staged "
                               "source tree the app ships), not from the repository checkout.")
        info = backend.check_daemon()
        command = args.command
        if command == "run" or (command == "doctor" and not args.rebuild):
            verify_image_architecture(backend)
        if command == "run":
            verify_packaged_image(backend)
        if command in {"build", "doctor"}:
            if command == "build" or args.rebuild or not backend.image_exists():
                backend.build()
            if command == "build":
                print("Image built. Run the launcher to install and start Haskap.")
                return 0
            report = backend.sandbox_probe()
            print(json.dumps({"backend": backend.kind, "architecture": info["Architecture"],
                              "sandbox": report}, indent=2))
            return 0
        record = backend.inspect_container()
        if command == "status":
            if record is None:
                print("Haskap has not been created. Run the launcher to start it.")
            else:
                port = published_port(record)
                print(f"Haskap is {'running' if _running(record) else 'stopped'} at http://127.0.0.1:{port}")
            return 0
        if command == "stop":
            if record is not None:
                if _running(record):
                    backend.execute(["stop", "--time", "30", CONTAINER], timeout=60)
                backend.execute(["rm", CONTAINER], timeout=60)
            print("Haskap stopped. Its data volume was preserved.")
            return 0
        if command in {"logs", "link", "recover-owner", "claude-signin"}:
            if record is None:
                raise DesktopError("Haskap has not been created. Run the launcher first.")
            if command == "claude-signin":
                if not _running(record):
                    raise DesktopError("Haskap is stopped. Run the launcher first.")
                return backend.claude_signin()
            port = published_port(record)
            if command == "logs":
                backend.execute(["logs", "--tail", "120", *(["--follow"] if args.follow else []), CONTAINER])
                return 0
            if not _running(record):
                raise DesktopError("Haskap is stopped. Run the launcher first.")
            print(backend.control(command, port))
            return 0
        # An existing container is never silently rebuilt or remapped.
        if record is not None:
            port = published_port(record)
            if args.port is not None and args.port != port:
                raise DesktopError(f"Haskap already uses port {port}. Stop it, then run with --port {args.port}.")
            if args.rebuild:
                raise DesktopError("Stop Haskap before --rebuild; the data volume will be preserved.")
            if not _running(record):
                backend.execute(["start", CONTAINER])
        else:
            port = args.port or choose_port()
            if args.rebuild or not backend.image_exists():
                backend.build()
            backend.sandbox_probe()
            backend.execute(backend.run_arguments(port, args.required_only))
        wait_ready(backend, port)
        url = backend.control("link", port)
        print("Haskap is ready:\n" + url, flush=True)
        if not args.no_browser:
            try:
                open_local_browser(url)
            except (OSError, webbrowser.Error) as exc:
                print(f"Could not open the browser ({exc}). Open the address above.", file=sys.stderr)
        return 0
    except DesktopError as exc:
        print(f"Haskap: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nLauncher interrupted. The backend and its data remain available; use status or logs.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
