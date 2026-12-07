# harness/runtime/download_scope.py
# Purpose: The Safety checker's switch (Settings) and the risky-command check of a command run
#   outside any run.
# Used by: harness.haskap_agents.workspace (check_command before each command in Haskap's
#   workspace), harness.ui.server (the switch).

from __future__ import annotations

import asyncio
import json
import threading

from harness.runtime import private_json, risk_checker

SETTINGS_FILE = "risk-checker.json"
_CHECK_LOCK = threading.Lock()


def enabled() -> bool:
    try:
        raw = json.loads((private_json.config_dir() / SETTINGS_FILE).read_text())
    except (OSError, ValueError):
        return True
    return raw.get("enabled") is not False if isinstance(raw, dict) else True


def set_enabled(value: bool) -> dict:
    if not isinstance(value, bool):
        raise TypeError("Safety checker must be on or off")
    with private_json.locked("risk-checker.lock"):
        private_json.write_json(private_json.config_dir() / SETTINGS_FILE,
                                {"version": 1, "enabled": value})
    return {"ok": True, "enabled": value}


def _known_sources() -> tuple[str, ...]:
    from harness.sources import library

    try:
        return tuple(host for row in library.declarations() for host in row.get("hosts", ()))
    except library.SourceError:
        return ()


# Runs the bounded async checker (no safety model: a command its rules escalate is refused)
# off the caller's event loop and returns its decision.
def check_sync(action: dict, *, slot: str, assignment: str = "") -> risk_checker.Decision:
    with _CHECK_LOCK:
        checker = risk_checker.RiskChecker(None, model_caller=None,
                                           known_sources=_known_sources())
        result = {}

        def work():
            try:
                result["decision"] = asyncio.run(checker.check(
                    action, goal="", assignment=assignment, downloaded_files=[],
                    interrupts="silent", agent=slot))
            except BaseException as exc:  # noqa: BLE001 - propagated to the agent's own thread
                result["error"] = exc

        thread = threading.Thread(target=work, daemon=True, name="haskap-risk-check")
        thread.start()
        thread.join(risk_checker.MODEL_TIMEOUT_SECONDS + 5)
        if thread.is_alive():
            return risk_checker.Decision(False, "Safety checker timed out.", source="fail_safe")
        if "error" in result:
            raise result["error"]
        return result["decision"]


# Checks one command agent ``slot`` would run outside any run (Haskap's own workspace): the
# decision is recorded nowhere and nothing can be asked of the person.
# Returns: the checker's decision; allowed without a check only when the person turned the
#   Safety checker off.
def check_command(command: str, slot: str, *, assignment: str = "") -> risk_checker.Decision:
    if not enabled():
        return risk_checker.Decision(True, "Safety checker is turned off.", source="setting")
    return check_sync({"kind": "command", "command": command}, slot=slot, assignment=assignment)
