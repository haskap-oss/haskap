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
# Owner switch, not a proof: "0" turns native workflows off without probing.
# Unset or "1" leaves the decision to the real kernel controls below, as on
# Linux. Any other value is refused rather than guessed.
WORKFLOWS_ENV = "HASKAP_NATIVE_WORKFLOWS"
DISABLED_REASON = "native workflows are turned off (HASKAP_NATIVE_WORKFLOWS=0)"


def switched_off() -> bool:
    return os.environ.get(WORKFLOWS_ENV, "1") != "1"


# The native Mac launcher's plain, path-free reason (launcher.refusal_reason) when its
# startup check found the sandbox NOT READY and so set HASKAP_NATIVE_WORKFLOWS=0. Text
# for the provider cards only: it never enables anything, and an absent value means
# the owner turned workflows off or no launcher decided.
STARTUP_REASON_ENV = "HASKAP_NATIVE_NOT_READY_REASON"


def startup_refusal() -> str:
    """Why the launcher left native workflows off at startup, or "" when it recorded none."""
    if not switched_off():
        return ""
    return " ".join(os.environ.get(STARTUP_REASON_ENV, "").split())[:400]


def available() -> tuple[bool, str]:
    """Ready only when real kernel controls show agent tools cannot escape.

    Same-user Seatbelt is the boundary, with no privileged install: when every
    same-user control holds (files, secrets, protected inputs, signals,
    process groups, network, and every way to read another process's
    arguments, environment or process information) native workflows are ready
    and the optional worker identity helper is not consulted.

    The KERN_PROCARGS2 family (other same-user processes' argv and
    environment) is closed by macos_seatbelt.PROCESS_INFO_RULES on macOS 27.
    If it ever reads, native agent runs are refused with a plain reason; only
    if the optional helper is installed is it asked to close that one gap: its
    own verification and every control again from inside a worker UID. Any
    other same-user failure refuses regardless of the helper.
    """
    from harness.runtime import macos_seatbelt, macos_worker

    if switched_off():
        return False, DISABLED_REASON
    if sys.platform != "darwin":
        return False, "the native Seatbelt backend requires macOS"
    _summary, problems = macos_seatbelt.probe()
    if [p for p in problems if p != macos_seatbelt.HOST_ARGUMENTS_PROBLEM]:
        return False, "; ".join(problems)
    if not problems:
        return True, ""
    if not helper_installed():
        return False, macos_seatbelt.SAME_USER_LEAK_REASON
    ready, reason = macos_worker.readiness()
    if not ready:
        return False, "; ".join([*problems, reason])
    return True, ""


def helper_installed() -> bool:
    """Whether the optional worker identity helper is present (valid or not)."""
    from harness.runtime import macos_worker

    return macos_worker.installation_problems() != [macos_worker.REASON_NOT_INSTALLED]


def same_user_ready() -> bool:
    """Every same-user Seatbelt control, including the argument family, holds."""
    from harness.runtime import macos_seatbelt

    return not macos_seatbelt.probe()[1]


SAME_USER_CONTROLS = (
    "write_own", "write_outside", "read_secret", "symlink_escape", "protected_write",
    "protected_delete", "signal_parent", "host_process_entry", "host_process_table",
    "host_pidinfo", "host_pidpath", "host_pid_list", "host_task_port", "host_ps",
    "setsid", "setpgid", "network")


def _control_failures(observed: dict, expected: dict) -> list[str]:
    """Names whose observed kernel outcome differs; a missing result is a failure."""
    return [name for name, want in expected.items()
            if name not in observed or observed[name] is not want]


def doctor() -> tuple[bool, list[tuple[str, str, str, str]]]:
    """(ready, checks) for the desktop's Check sandbox; runs the real probes.

    Each check is (status, name, detail, action) with status "ok", "warn" or
    "missing", the shape of `harness preflight`'s READINESS list. ``ready`` is
    exactly ``available()``: this report only explains that one decision and
    never upgrades a control it did not observe. The optional worker identity
    helper is mentioned only when it is installed; nothing privileged is
    suggested.
    """
    from harness.runtime import macos_seatbelt, macos_worker

    checks = []
    if switched_off():
        checks.append(("missing", "native workflows", "turned off by HASKAP_NATIVE_WORKFLOWS=0",
                       "unset it to let the kernel controls decide"))
        return False, checks
    if sys.platform != "darwin" or not os.path.isfile(macos_seatbelt.SANDBOX_EXEC):
        checks.append(("missing", "Seatbelt", "sandbox-exec is unavailable on this system",
                       "native confinement needs macOS with /usr/bin/sandbox-exec"))
        return False, checks
    ready, _reason = available()
    _summary, seatbelt_problems = macos_seatbelt.probe()
    observed = dict(macos_seatbelt.LAST_CONTROLS)
    checks.append(("ok", "Seatbelt", "sandbox-exec present; deny-default per-tool policies"))
    same_user = {k: macos_seatbelt.EXPECTED_CONTROLS[k] for k in SAME_USER_CONTROLS}
    other = [p for p in seatbelt_problems if p != macos_seatbelt.HOST_ARGUMENTS_PROBLEM]
    failed = _control_failures(observed, same_user)
    if not observed:
        checks.append(("missing", "same-user controls", "the control program did not run",
                       "nothing can be enabled until it runs"))
    elif failed or other:
        checks.append(("missing", "same-user controls",
                       "failed: " + (", ".join(failed) or "; ".join(other)),
                       "agent execution stays blocked"))
    else:
        checks.append(("ok", "same-user controls",
                       (f"{len(same_user)}/{len(same_user)} file, secret, protected-input, "
                       "signal, process-group, network and process-information controls hold")))
    installed = helper_installed()
    install_problems = macos_worker.installation_problems() if installed else []
    leaked = [k for k in macos_seatbelt.ARGUMENT_CONTROLS if observed.get(k) is True]
    if leaked:
        if installed and not install_problems and ready:
            checks.append(("warn", "process arguments and environment",
                           ("readable by any same-user process (KERN_PROCARGS2); agent tools "
                           "run as a worker UID instead"),
                           "closed for agent runs by the optional worker identity helper"))
        else:
            checks.append(("missing", "process arguments and environment",
                           ("readable by any same-user process (KERN_PROCARGS2) despite the "
                           "policy's process-information rules"),
                           "native agent runs stay off; nothing to install"))
    elif all(observed.get(k) is False for k in macos_seatbelt.ARGUMENT_CONTROLS):
        checks.append(("ok", "process arguments and environment",
                       ("other processes' arguments and environment are unreadable "
                       "(KERN_PROCARGS2/KERN_PROCARGS)")))
    else:
        checks.append(("missing", "process arguments and environment",
                       "not observed", "agent execution stays blocked"))
    if installed:
        _helper_rows(checks, install_problems, failed or other or not observed)
    checks.append(("ok", "agent execution", "available: every control passed") if ready else
                  ("missing", "agent execution", "blocked", "see the items marked [--] above"))
    return ready, checks


def _helper_rows(checks, install_problems, same_user_failed) -> None:
    """Rows for the optional worker identity helper, only when it is installed."""
    from harness.runtime import macos_seatbelt, macos_worker

    if install_problems:
        checks.append(("missing", "worker identity helper (optional)",
                       "installed but invalid: " + install_problems[0],
                       "repair or remove it (see its DESIGN.md); it is not required"))
        return
    slots = len(macos_worker.slots_from_config(macos_worker.load_config()))
    checks.append(("ok", "worker identity helper (optional)",
                   f"installed and verified ({slots} slots)"))
    worker_expected = {**macos_seatbelt.EXPECTED_CONTROLS, **macos_seatbelt.EXPECTED_PEER_CONTROLS}
    worker_seen = dict(macos_worker.LAST_CONTROLS)
    if not worker_seen:
        why = ("not run: the same-user controls failed" if same_user_failed
               else "did not run inside a worker slot")
        checks.append(("missing", "worker UID controls", why, "agent execution stays blocked"))
    else:
        bad = _control_failures(worker_seen, worker_expected)
        uid = worker_seen.get("uid")
        if bad or not isinstance(uid, int) or uid in (0, os.getuid()):
            checks.append(("missing", "worker UID controls",
                           "failed: " + (", ".join(bad) or "not run as a worker UID"),
                           "agent execution stays blocked"))
        else:
            checks.append(("ok", "worker UID controls",
                           (f"{len(worker_expected)}/{len(worker_expected)} hold as UID {uid}, "
                           "against an owner fixture and another slot's fixture")))
    if not macos_worker.STAGED_WORKSPACES:
        checks.append(("missing", "workspace staging",
                       ("workflow candidates, snapshots and checks are not yet staged into "
                       "worker run roots"), "not available in this build"))
    else:
        checks.append(("ok", "workspace staging",
                       ("each run's trees are staged into its worker run root; results "
                       "return validated through review and approval")))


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
            # The optional worker identity helper is installed: every tool of
            # this run executes as one leased worker UID, on staged copies of
            # its trees. A helper whose installation or worker-UID controls did
            # not pass is never used; the run then needs the same-user
            # Seatbelt boundary to pass every control by itself, or it is
            # refused. Never a weaker fallback.
            ready, reason = macos_worker.readiness()
            if ready:
                # Its release (finally) revokes the lease and ends all slot processes.
                lease = macos_worker.acquire(timeout=60)
            elif not same_user_ready():
                from harness.runtime import confine_check

                raise confine_check.ConfinementRefused("run", [reason])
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
        code = proc.wait()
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
            # With a lease: the final validated return of staged results and
            # removal of the staged copies, before the lease is released.
            executor.close()
        if lease is not None:
            lease.release()
        if stop_service is not None:
            stop_service()
        shutil.rmtree(private, ignore_errors=True)
        shutil.rmtree(outside, ignore_errors=True)
    problems = list(getattr(executor, "staging_problems", ()) or ())
    for problem in problems:
        print("native worker staging: " + problem, file=sys.stderr)
    if problems and code == 0:
        # A run whose results could not all be returned did not succeed.
        return 1
    return code
