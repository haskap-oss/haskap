# harness/entries/windows_remedies.py
# Purpose: "Fix it and try again" for the failures only native Windows has. Reads what a
#   failed run said (its refusal or the end of what it printed) and its exit code, and names
#   the cause in plain words with one concrete fix the person approves before Haskap retries.
#   A fix Haskap can make itself (sweeping a dead launch's leftovers, checking the sandbox
#   again) is applied by apply(); the others need a setting or a change the person makes.
#   Never loosens the sandbox: no fix turns a control off or grants more than the entry asked.
# Used by: the run failure flow ("Fix it and try again"), on Windows and in its tests.

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

# The launcher's exit code when the jail could not be made (harness.runtime.windows_launch).
SETUP_FAILED = 125
# NTSTATUS a process ends with when an allocation failed: the job's memory limit was reached.
STATUS_NO_MEMORY = 0xC0000017
# Win32 error when a job's active-process limit stops a new process.
ERROR_NOT_ENOUGH_QUOTA = 1816

# The actions a remedy can carry. "auto": Haskap applies it itself, then retries.
# "setting": the person changes a setting it names. "change": the entry or task is changed.
ACTIONS = {
    "recheck_sandbox": "auto",
    "sweep_and_retry": "auto",
    "use_container_backend": "setting",
    "raise_memory": "setting",
    "raise_processes": "setting",
    "run_wrapped_program": "change",
}


@dataclass(frozen=True)
class Remedy:
    cause: str          # a short id of the cause
    title: str          # what went wrong, one plain line
    reason: str         # why, in plain words
    fix: str            # the one fix proposed, in plain words
    action: str         # one of ACTIONS
    kind: str           # ACTIONS[action]: "auto", "setting" or "change"

    def to_dict(self) -> dict:
        return asdict(self)


def _remedy(cause: str, title: str, reason: str, fix: str, action: str) -> Remedy:
    return Remedy(cause, title, reason, fix, action, ACTIONS[action])


_BATCH = re.compile(r"batch file cannot be (?:the jail's program|started in the jail): (.+)")


# Returns: Every reason an entry is refused on Windows for what it needs (harness.entries.needs
#   WINDOWS_REFUSALS and WINDOWS_NETWORK, support.WINDOWS_EXEC_CHECK), as worded there.
def _windows_refusals() -> list[str]:
    from harness.entries import needs, support

    return [*needs.WINDOWS_REFUSALS.values(), *needs.WINDOWS_NETWORK.values(),
            support.WINDOWS_EXEC_CHECK]


def _nt(code: int | None) -> int | None:
    # A Windows exit code as an unsigned 32-bit value (Python may show NTSTATUS as negative).
    return None if code is None else code & 0xFFFFFFFF


# Returns: The Remedy for a run that failed with ``text`` (its refusal, or the end of what it
#   printed) and ``exit_code``, or None when nothing Windows-specific explains it (the shared
#   diagnosis then applies, as on Linux and macOS).
def diagnose(text: str, exit_code: int | None = None) -> Remedy | None:
    t = text or ""
    low = t.lower()
    if "runs only behind the verified windows sandbox" in low:
        if "switched off" in low:
            return _remedy(
                "sandbox_off", "Native Windows runs are switched off",
                "HASKAP_NATIVE_WORKFLOWS is 0, so no entry runs natively on this PC.",
                "Run it with the container backend (the desktop app's default) instead.",
                "use_container_backend")
        return _remedy(
            "sandbox_unverified", "The Windows sandbox did not pass its checks",
            "Before any entry runs, Haskap checks that the sandbox really keeps it in; "
            "a check failed: " + t.split("did not pass:", 1)[-1].strip(),
            "Check the sandbox again now (a passing check is kept); if it still fails, run "
            "it with the container backend instead.",
            "recheck_sandbox")
    m = _BATCH.search(t)
    if m:
        name = m.group(1).strip()
        return _remedy(
            "batch_program", "A script file cannot be started in the sandbox",
            f"{name} is a .bat or .cmd file, which Windows runs through cmd.exe; cmd.exe acts "
            "on & | < > ^ in the arguments however they are quoted.",
            "Start the program the script wraps instead (for an npm script, node.exe with the "
            "script's .js file).",
            "run_wrapped_program")
    if any(r in t for r in _windows_refusals()):
        return _remedy(
            "refused_on_windows", "This entry needs something Windows cannot give it here",
            t.strip() or "It needs a Linux-only part (a container, a display or the GPU).",
            "Run it with the container backend, which gives it a Linux sandbox.",
            "use_container_backend")
    code = _nt(exit_code)
    if code == SETUP_FAILED or "the windows sandbox could not be made" in low \
            or "the jail's way out did not start" in low:
        return _remedy(
            "setup_failed", "The Windows sandbox could not be set up",
            "Nothing of the entry ran. This usually means an earlier launch ended without "
            "cleaning up its folder permissions or its container.",
            "Clean up what earlier launches left behind, then try again.",
            "sweep_and_retry")
    if code == STATUS_NO_MEMORY or "not enough quota" in low \
            or f"winerror {ERROR_NOT_ENOUGH_QUOTA}" in low:
        if code == STATUS_NO_MEMORY:
            return _remedy(
                "memory_limit", "It ran out of the memory it was given",
                "The entry reached its memory limit and could not allocate more.",
                "Give the entry more memory in its settings, then try again.",
                "raise_memory")
        return _remedy(
            "process_limit", "It started more processes than it may",
            "The entry reached its limit on processes running at once.",
            "Allow it more processes in its settings, then try again.",
            "raise_processes")
    return None


# Applies an "auto" remedy. Returns: a plain line of what was done.
# Errors: ValueError for a remedy that is not Haskap's to apply (a setting or a change the
#   person approves and makes).
def apply(remedy: Remedy) -> str:
    if remedy.kind != "auto":
        raise ValueError(f"{remedy.action} is not applied by Haskap")
    if remedy.action == "recheck_sandbox":
        from harness.entries import support

        support._windows_available.cache_clear()
        why = support.windows_readiness()
        return "The sandbox checks pass now." if not why else f"Still failing: {why}"
    if remedy.action == "sweep_and_retry":
        from harness.runtime import windows_jail

        n = windows_jail.sweep()
        return f"Cleaned up {n} earlier launch{'es' if n != 1 else ''}."
    raise ValueError(f"unknown action {remedy.action!r}")
