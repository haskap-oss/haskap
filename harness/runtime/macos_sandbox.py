# harness/runtime/macos_sandbox.py
# Purpose: Whether the native macOS Seatbelt boundary holds on this Mac (available, doctor), and the owner's switch for it.
# Used by: harness.runtime.sandbox, harness.entries.support, the native Mac plan routes,
#   desktop/native-macos/runtime/launcher.py.

"""Readiness of the native macOS boundary, from the real Seatbelt controls."""

from __future__ import annotations

import os
import sys

# Owner switch, not a proof: "0" turns native workflows off without probing.
# Unset or "1" leaves the decision to the real kernel controls below, as on
# Linux. Any other value is refused rather than guessed.
WORKFLOWS_ENV = "HASKAP_NATIVE_WORKFLOWS"
DISABLED_REASON = "native workflows are turned off (HASKAP_NATIVE_WORKFLOWS=0)"


def switched_off() -> bool:
    return os.environ.get(WORKFLOWS_ENV, "1") != "1"


# The native Mac launcher's plain, path-free reason (refusal_reason in
# desktop/native-macos/runtime/launcher.py) when its startup check found the sandbox NOT
# READY and so set HASKAP_NATIVE_WORKFLOWS=0. Text for the provider cards only: it never enables anything, and an absent value means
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
