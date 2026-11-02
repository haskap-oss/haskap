# harness/runtime/macos_sandbox.py
# Purpose: The native macOS outer workflow boundary from verified Seatbelt policies, with no filesystem mounts.
# Used by: harness.runtime.sandbox, desktop/native-macos/runtime/launcher.py.

"""Native outer workflow boundary, using verified Seatbelt policies.

Unlike Linux this uses no filesystem mounts. Scoped ticket records live in an
explicit private view, with canonical promotion performed by the host service.
All host paths remain real paths and are granted individually.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

PROOF_ENV = "HASKAP_MACOS_OUTER_PROOF"


def available() -> tuple[bool, str]:
    """Ready only with every Seatbelt control and the worker identity boundary.

    The same-user Seatbelt probe still runs unchanged. Its host-argument
    control fails on current macOS (KERN_PROCARGS2 only compares UIDs); that is
    the exposure the worker identity boundary closes, so it is re-checked from
    inside a worker UID (against an owner fixture and another slot's fixture)
    together with every file, network, signal and process-group control.
    Any other same-user failure, a missing/invalid helper, a failed worker
    control or unstaged workspaces keeps native workflows refused.
    """
    from harness.runtime import macos_seatbelt, macos_worker

    if os.environ.get("HASKAP_NATIVE_WORKFLOWS") != "1":
        return (
            False,
            "native workflows are disabled while their execution broker is being validated",
        )
    if sys.platform != "darwin":
        return False, "the native Seatbelt backend requires macOS"
    _summary, problems = macos_seatbelt.probe()
    if [p for p in problems if p != macos_seatbelt.HOST_ARGUMENTS_PROBLEM]:
        return False, "; ".join(problems)
    ready, reason = macos_worker.readiness()
    if not ready:
        return False, "; ".join([*problems, reason])
    return True, ""


def verify() -> list[str]:
    """Check actual access denials inside the policy, never a claimed ABI/mount."""
    from harness.runtime import record_scope, sandbox

    if os.environ.get(sandbox.MARKER) != "1":
        return ["not started inside the native workflow sandbox"]
    try:
        proof = json.loads(os.environ.get(PROOF_ENV, ""))
        scratch, denied, readonly = (
            Path(proof[k]) for k in ("scratch", "denied", "readonly")
        )
        if not all(p.is_absolute() for p in (scratch, denied, readonly)):
            raise ValueError("relative proof path")
    except (ValueError, TypeError, KeyError):
        return ["the native workflow boundary has no usable denial probes"]
    problems = []
    for op in (
        lambda: denied.read_bytes(),
        lambda: denied.open("ab"),
        lambda: readonly.open("ab"),
    ):
        try:
            result = op()
            if hasattr(result, "close"):
                result.close()
        except PermissionError:
            continue
        except OSError:
            problems.append("a native denial probe could not establish its boundary")
        else:
            problems.append(
                "the native workflow sandbox permits a forbidden read/write"
            )
    try:
        if readonly.read_text() != proof["value"]:
            problems.append("native read-only probe content changed")
        own = scratch / "verify-write"
        own.write_text(proof["value"])
        if own.read_text() != proof["value"]:
            problems.append("the native sandbox cannot read its own writable scratch")
        own.unlink()
    except OSError:
        problems.append(
            "the native sandbox cannot use its declared scratch/read-only paths"
        )
    try:
        os.kill(int(proof["parent"]), 0)
    except PermissionError:
        pass
    except (OSError, ValueError, KeyError):
        problems.append("the native process boundary could not be verified")
    else:
        problems.append("the native sandbox can signal the supervisor")
    for name in sandbox.SCRUBBED_ENV:
        if name in os.environ and name != "XDG_RUNTIME_DIR":
            problems.append(f"${name} is set in the native workflow sandbox")
    scope = record_scope.current()
    if scope is not None:
        problems.extend(record_scope.visible_problems(scope))
    return problems


def grants(binds) -> tuple[list[Path], list[Path], list[Path]]:
    if binds.views:
        raise ValueError("native workflow received filesystem mount views")
    ro = list(dict.fromkeys(Path(p).resolve() for p in binds.read_only))
    rw = list(dict.fromkeys(Path(p).resolve() for p in binds.writable))
    hidden = list(
        dict.fromkeys(Path(p).resolve() for p in [*binds.hidden, *binds.masked])
    )
    return ro, rw, hidden


def shown_inside(binds, path) -> bool:
    ro, rw, hidden = grants(binds)
    p = Path(path).resolve()
    allowed = [r for r in [*ro, *rw] if p == r or p.is_relative_to(r)]
    blocked = [r for r in hidden if p == r or p.is_relative_to(r)]
    return bool(allowed) and (
        not blocked
        or max(len(r.parts) for r in allowed) > max(len(r.parts) for r in blocked)
    )


def _record_argv(argv, binds):
    result = list(argv)
    records = getattr(binds, "native_records", None)
    if records is not None:
        original, stage = records
        for index, value in enumerate(result[:-1]):
            if value == "--tickets-root":
                if Path(result[index + 1]).resolve() != original:
                    raise ValueError(
                        "the native record view does not match the command"
                    )
                result[index + 1] = str(stage)
    return result


def run_supervised(argv, binds, *, cwd=None, env_extra=None, services=None):
    from harness.runtime import macos_seatbelt, sandbox, toolchains
    from harness.runtime.run_env import subprocess_env

    cwd = Path(cwd or Path.cwd()).resolve()
    if not any(
        cwd == p or cwd.is_relative_to(p) for p in binds.read_only + binds.writable
    ):
        binds.add_ro(cwd)
    ro, rw, hidden = grants(binds)
    # Short real paths fit AF_UNIX's native limit without any virtual /tmp view.
    private = Path(tempfile.mkdtemp(prefix="haskap-mac-", dir="/private/tmp"))
    outside = Path(tempfile.mkdtemp(prefix="haskap-mac-proof-", dir="/private/tmp"))
    stop_service = None
    previous = {}
    proc = None
    executor = None
    lease = None
    try:
        scratch = private / "scratch"
        home = private / "home"
        scratch.mkdir(mode=0o700)
        home.mkdir(mode=0o700)
        denied, readonly = outside / "private", outside / "readonly"
        import secrets

        value = secrets.token_hex(24)
        denied.write_text(value)
        readonly.write_text(value)
        extra = dict(env_extra or {})
        reservations = [
            socket.socket(socket.AF_INET, socket.SOCK_STREAM) for _ in range(2)
        ]
        try:
            for reservation in reservations:
                reservation.bind(("127.0.0.1", 0))
            ports = [reservation.getsockname()[1] for reservation in reservations]
        finally:
            for reservation in reservations:
                reservation.close()
        # Exact per-run loopback grants. A bind race fails closed; no listener
        # is reused, stopped or selected by process name.
        extra["HASKAP_NATIVE_MODEL_PROXY_PORT"] = str(ports[0])
        extra["HASKAP_NATIVE_REGISTRY_PROXY_PORT"] = str(ports[1])
        if services is not None:
            service_env, stop_service = services(private)
            # Linux services name their socket in virtual /tmp. Here the
            # service and child share its real private scratch path.
            for key, val in service_env.items():
                if (
                    key.endswith("SOCKET")
                    and isinstance(val, str)
                    and val.startswith("/tmp/")
                ):
                    val = str(private / Path(val).name)
                extra[key] = val
        for key, environment_value in list(extra.items()):
            if (
                key.endswith("SOCKET")
                and isinstance(environment_value, str)
                and environment_value.startswith("/tmp/")
            ):
                extra[key] = str(private / Path(environment_value).name)
        extra["HASKAP_TOOLS_SOCKET_ROOT"] = str(private)
        ro.append(readonly)
        rw.append(private)
        proof = {
            "scratch": str(scratch),
            "denied": str(denied),
            "readonly": str(readonly),
            "value": value,
            "parent": os.getpid(),
        }
        from harness.runtime import macos_worker
        from harness.runtime.macos_exec import Service

        if macos_worker.routing_enabled():
            # Every tool of this run executes as one leased worker UID. Its
            # release (finally) revokes the lease and ends all slot processes.
            lease = macos_worker.acquire(timeout=60)
        executor = Service(
            private,
            readable=ro,
            writable=rw,
            hidden=hidden,
            denied=[*binds.masked, *sandbox.secret_paths()],
            registry_proxy=f"http://127.0.0.1:{ports[1]}",
            worker=lease,
        )
        extra.update(executor.environment)
        base = sandbox.without_secrets(subprocess_env(cwd=cwd))
        base["PATH"] = "/Library/Developer/CommandLineTools/usr/bin:" + base.get(
            "PATH", "/usr/bin:/bin"
        )
        for key in sandbox.SCRUBBED_ENV:
            base.pop(key, None)
        env = {
            **sandbox._path_shown(toolchains.on_path(base), binds),
            **extra,
            **sandbox._git_identity(),
            "HOME": str(home),
            "TMPDIR": str(scratch),
            "TMP": str(scratch),
            "TEMP": str(scratch),
            sandbox.MARKER: "1",
            PROOF_ENV: json.dumps(proof),
            sandbox.SPELLINGS_ENV: "[]",
            sandbox.AGENT_HIDE_ENV: os.pathsep.join(
                str(p) for p in [*binds.agent_hidden, private]
            ),
            sandbox.AGENT_READ_ENV: os.pathsep.join(
                str(p) for p in binds.agent_readable
            ),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        command = macos_seatbelt.command(
            _record_argv(argv, binds),
            rw,
            readable=ro,
            hidden=hidden,
            net="orchestrator",
            sockets=[private],
            denied=[*binds.masked, *sandbox.secret_paths()],
            trusted_outer=True,
            parent=os.getpid(),
            listeners=[f"127.0.0.1:{port}" for port in ports],
        )
        proc = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)

        def forward(signum, _frame):
            if proc is not None and proc.poll() is None:
                proc.send_signal(signum)

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            previous[sig] = signal.signal(sig, forward)
        return proc.wait()
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if executor is not None:
            executor.close()
        if lease is not None:
            lease.release()
        if stop_service is not None:
            stop_service()
        shutil.rmtree(private, ignore_errors=True)
        shutil.rmtree(outside, ignore_errors=True)
