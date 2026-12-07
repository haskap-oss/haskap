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

    Same-user Seatbelt is the boundary every tool on a Mac runs behind
    (``confine.command``, ``macos_jail``), with no privileged install: ready
    only when every same-user control holds (files, secrets, protected inputs,
    signals, process groups, network, and every way to read another process's
    arguments, environment or process information).

    The KERN_PROCARGS2 family (other same-user processes' argv and
    environment) is closed by macos_seatbelt.PROCESS_INFO_RULES on macOS 27.
    Where it still reads, agent runs are refused with a plain reason.
    """
    from harness.runtime import macos_seatbelt

    if switched_off():
        return False, DISABLED_REASON
    if sys.platform != "darwin":
        return False, "the native Seatbelt backend requires macOS"
    _summary, problems = macos_seatbelt.probe()
    if [p for p in problems if p != macos_seatbelt.HOST_ARGUMENTS_PROBLEM]:
        return False, "; ".join(problems)
    if problems:
        return False, macos_seatbelt.SAME_USER_LEAK_REASON
    return True, ""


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
    never upgrades a control it did not observe. Nothing privileged is
    suggested.
    """
    from harness.runtime import macos_seatbelt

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
    leaked = [k for k in macos_seatbelt.ARGUMENT_CONTROLS if observed.get(k) is True]
    if leaked:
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
    checks.append(("ok", "agent execution", "available: every control passed") if ready else
                  ("missing", "agent execution", "blocked", "see the items marked [--] above"))
    return ready, checks
