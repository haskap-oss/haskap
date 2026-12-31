"""Small, dependency-free entry point for Haskap's isolated Linux backend.

Installation still goes through setup.sh and its checked lockfiles. The
container does not replace, bypass or emulate the agent confinement layer.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import signal
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = ROOT / ".venv" / "bin" / "python"
MIN_LANDLOCK = 6


def port_from_env() -> int:
    """Return the published/UI port, refusing malformed configuration."""
    value = os.environ.get("HASKAP_DESKTOP_PORT", "8765")
    try:
        port = int(value)
    except ValueError as exc:
        raise ValueError("HASKAP_DESKTOP_PORT must be a port number") from exc
    if not 1024 <= port <= 65535:
        raise ValueError("HASKAP_DESKTOP_PORT must be between 1024 and 65535")
    return port


def kernel_report() -> dict:
    """Actually probe Linux confinement primitives before installing anything.

    The daemon/VM kernel, not the image's distribution or a version string,
    determines whether Haskap can run. In particular, a stock WSL kernel or
    amd64 userspace emulation may not implement the required syscalls.
    """
    report = {"ok": False, "system": platform.system(), "machine": platform.machine(),
              "kernel": platform.release(), "landlock_abi": 0, "problems": []}
    problems = report["problems"]
    if report["system"] != "Linux":
        problems.append("The execution backend must run on Linux.")
        return report
    if report["machine"] not in ("x86_64", "AMD64", "aarch64"):
        problems.append("The pinned tools require a native x86-64 or ARM64 Linux backend; "
                        "on a Mac use its native Lima VM.")
        return report
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = max(0, int(libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0),
                                ctypes.c_uint32(1))))
    report["landlock_abi"] = abi
    if abi < MIN_LANDLOCK:
        problems.append(f"The VM kernel provides Landlock ABI {abi}; ABI {MIN_LANDLOCK} "
                        "or later is required. Update the Linux VM kernel with Landlock "
                        "enabled; on Windows use a compatible Docker Desktop Linux VM "
                        "backend. Updating the container image does not update its kernel.")
    action = ctypes.c_uint32(0x7FC00000)  # SECCOMP_RET_USER_NOTIF
    # seccomp(SECCOMP_GET_ACTION_AVAIL): the system call's number is per architecture.
    seccomp_nr = {"x86_64": 317, "AMD64": 317, "aarch64": 277}[report["machine"]]
    notify = libc.syscall(ctypes.c_long(seccomp_nr), 2, 0, ctypes.byref(action)) == 0
    report["seccomp_user_notification"] = notify
    if not notify:
        problems.append("The VM kernel does not offer seccomp user notification.")
    try:
        probe = subprocess.run(
            ["bwrap", "--ro-bind", "/", "/", "--unshare-pid", "--dev", "/dev",
             "--proc", "/proc", "/bin/true"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        report["bubblewrap"] = probe.returncode == 0
        if probe.returncode:
            detail = (probe.stderr or probe.stdout).strip()[-500:]
            problems.append("bubblewrap cannot create its sandbox: " + detail)
    except (OSError, subprocess.SubprocessError) as exc:
        report["bubblewrap"] = False
        problems.append(f"bubblewrap probe failed: {exc}")
    report["ok"] = not problems
    return report


def healthy(port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
            payload = json.loads(response.read(1000))
            return response.status == 200 and isinstance(payload, dict) and payload.get("ok") is True
    except (OSError, ValueError):
        return False


# What setup wrote or read and the server does not use while idle: the uv cache (its
# downloaded and unpacked wheels), uv's own data and the downloaded toolchains. On
# first setup this is ~4 GB of the VM's page cache. Docker Desktop's WSL2 VM (and
# Lima's) keeps page cache until the VM is short of memory, so Windows shows it as
# vmmem memory long after setup finished. The server, started next, reads back only
# the few MB of interpreter and modules it imports.
_RELEASED_AFTER_SETUP = (Path.home() / ".cache", Path.home() / ".local" / "share" / "uv")


def release_setup_page_cache(roots=None) -> int:
    """Ask the kernel to drop clean cached pages of setup's files; return how many files.

    POSIX_FADV_DONTNEED only drops page cache (never file contents or memory a running
    process maps): a later read comes from disk again. Unprivileged, and best effort.
    """
    if roots is None:
        roots = (*_RELEASED_AFTER_SETUP,
                 Path(os.environ.get("HASKAP_HOME", Path.home() / "haskap-data")) / "toolchains")
    advise = getattr(os, "posix_fadvise", None)
    if advise is None:
        return 0
    try:
        os.sync()  # written pages must be clean before the kernel can drop them
    except OSError:
        pass
    count = 0
    for root in roots:
        for current, _directories, files in os.walk(root, followlinks=False):
            for name in files:
                try:
                    descriptor = os.open(os.path.join(current, name),
                                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except OSError:
                    continue
                try:
                    advise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
                    count += 1
                except OSError:
                    pass
                finally:
                    os.close(descriptor)
    return count


def _run(args: argparse.Namespace) -> int:
    report = kernel_report()
    if not report["ok"]:
        for problem in report["problems"]:
            print("Haskap cannot start: " + problem, file=sys.stderr)
        return 1
    if os.getuid() == 0:
        print("Run the image as its haskap user, not root.", file=sys.stderr)
        return 1
    port = port_from_env()
    command = ["bash", str(ROOT / "setup.sh"), "--no-browser", "--no-start"]
    if args.required_only:
        command.append("--required-only")
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode:
        return result.returncode
    release_setup_page_cache()
    # The CLI must run under the environment setup.sh just created. exec
    # preserves signals and does not put any owner token into container logs.
    os.execv(str(PYTHON), [str(PYTHON), str(Path(__file__).resolve()), "serve",
                         "--port", str(port)])
    return 1  # pragma: no cover - exec does not return


def _serve(port: int) -> int:
    # `docker stop` should unwind the UI's existing finally/cleanup blocks.
    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    # The shipped upstream backend stays unchanged. Only this explicitly
    # container-scoped adapter binds its interface for Lima's host-loopback
    # port publish. Existing Host, Origin, owner and peer checks stay active.
    if os.environ.get("HASKAP_DESKTOP_CONTAINER") != "1" or not Path("/.dockerenv").is_file():
        raise RuntimeError("The desktop adapter may run only in its managed container.")
    from harness.ui import server
    original_server = server._UIServer

    class ContainerUIServer(original_server):
        def __init__(self, address, handler):
            if address[0] != "127.0.0.1":
                raise RuntimeError("Unexpected desktop UI bind request.")
            super().__init__(("0.0.0.0", address[1]), handler)

    server._UIServer = ContainerUIServer
    from harness.cli import main

    try:
        return main(["ui", "--port", str(port)])
    finally:
        server._UIServer = original_server


def _link(port: int, *, recover: bool = False) -> int:
    if not healthy(port):
        print("Haskap is not ready; check desktop logs and wait for installation.",
              file=sys.stderr)
        return 1
    from harness.setup_cli import _link as setup_link

    # The host captures this result, displays it only in its terminal, and
    # opens a private local redirect file. Never add it to the container log.
    url, _mode = setup_link(port, recover=recover)
    print(url, flush=True)
    return 0


def _claude_signin() -> int:
    """Replace this process with Claude Code's own sign-in, at the attached terminal.

    The same command a Linux install shows (``claude_signin.terminal_command``):
    the pinned, verified Claude Code with Haskap's ``CLAUDE_CONFIG_DIR``. The
    person pastes Anthropic's code at Claude Code's own prompt; Haskap reads
    and relays nothing. API keys are left out so the subscription is used.
    """
    if not sys.stdin.isatty():
        raise RuntimeError("Claude Code's sign-in needs a terminal: run it with docker exec -it.")
    from harness.subscription import claude_code as cc

    found = cc.installed()
    if not found:
        raise RuntimeError("Claude Code is not installed in this backend. Rebuild it with the full setup.")
    refusal = cc.binary_refusal(found)
    if refusal:
        raise RuntimeError(refusal)
    config = cc.terminal_dir()
    env = {key: value for key, value in os.environ.items()
           if key not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")}
    env["CLAUDE_CONFIG_DIR"] = str(config)
    binary = str(found["binary"])
    os.chdir(config)  # (no project's settings count there)
    os.execve(binary, [binary, "auth", "login", "--claudeai"], env)
    return 1  # pragma: no cover - exec does not return


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--required-only", action="store_true")
    for command in ("serve", "link", "recover-owner"):
        item = sub.add_parser(command)
        item.add_argument("--port", type=int)
    sub.add_parser("doctor")
    sub.add_parser("health")
    sub.add_parser("status")
    sub.add_parser("claude-signin")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "claude-signin":
            return _claude_signin()
        if args.command == "doctor":
            report = kernel_report()
            print(json.dumps(report))
            return 0 if report["ok"] else 1
        explicit_port = getattr(args, "port", None)
        port = port_from_env() if explicit_port is None else explicit_port
        if not 1024 <= port <= 65535:
            raise ValueError("port must be between 1024 and 65535")
        if args.command == "health":
            return 0 if healthy(port) else 1
        if args.command == "status":
            ready = healthy(port)
            print(json.dumps({"ok": ready, "port": port, "installed": PYTHON.is_file()}))
            return 0 if ready else 1
        if args.command == "run":
            return _run(args)
        if args.command == "serve":
            return _serve(port)
        return _link(port, recover=args.command == "recover-owner")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Haskap desktop: {exc}", file=sys.stderr)
        return 1


# Around the whole program: where Haskap's own code was loaded, it ends as Haskap's programs do, whatever it
# still answers (harness.platform.leaving).
class _Program:
    def __enter__(self) -> None:
        pass

    def __exit__(self, _kind, error, _trace) -> None:
        if "harness.platform.native" in sys.modules:
            from harness.platform import leaving

            leaving.ended(error)


if __name__ == "__main__":
    with _Program():
        raise SystemExit(main())
