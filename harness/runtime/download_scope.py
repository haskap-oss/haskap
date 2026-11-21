# harness/runtime/download_scope.py
# Purpose: Builds one agent call's download approval and risky-action checking hooks.
# Used by: harness.agents.roles, harness.agents.sdk_stages and harness.agents.confined_terminal;
#   harness.haskap_agents.workspace (check_command before each command in Haskap's workspace).

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

from harness.record import downloads, interruptions, jsonl
from harness.runtime import private_json, risk_checker

SETTINGS_FILE = "risk-checker.json"
_CHECK_LOCK = threading.Lock()
_CALLBACKS: dict[tuple[str, str], dict] = {}


def parameters(scope: dict) -> dict:
    """Keeps callbacks out of SDK parameters and binds them by run and slot instead."""
    key = (str(scope["run_dir"]), str(scope["slot"]))
    _CALLBACKS[key] = scope
    return {key: value for key, value in scope.items() if key not in ("approval", "checker")}


def callbacks(run_dir: str, slot: str) -> dict:
    return _CALLBACKS.get((str(run_dir), str(slot)), {})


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


def _row(config, slot: str) -> dict:
    from harness.workflow import composed

    if isinstance(config, dict):
        try:
            params = config["parameters"]
        except KeyError:
            params = {}
        rows = (config["effective_agent_settings"] if "effective_agent_settings" in config
                else params.get("effective_agent_settings", {}))
    else:
        rows = (getattr(config, "effective_agent_settings", {})
                or getattr(config, "parameters", {}).get("effective_agent_settings", {}) or {})
    return rows.get(slot) or rows.get(composed.slot_id(slot)) or {}


def goal_of(run_dir: Path) -> str:
    try:
        first = next(iter(jsonl.read_jsonl(Path(run_dir) / "audit.jsonl")), {})
    except (OSError, ValueError):
        return ""
    return str(first.get("objective") or "")


def _known_sources() -> tuple[str, ...]:
    from harness.sources import library

    try:
        return tuple(host for row in library.declarations() for host in row.get("hosts", ()))
    except library.SourceError:
        return ()


def check_sync(action: dict, *, run_dir: Path, slot: str, interrupts: str,
               goal: str = "", assignment: str = "", config=None) -> risk_checker.Decision:
    """Runs the bounded async checker off the caller's event loop and returns its decision."""
    from harness.paths import harness_root
    from harness.runtime import risk_model

    with _CHECK_LOCK:
        model = risk_model.caller(config=config, config_path=harness_root() / "config" / "pipeline.yaml") \
            if config is not None else None
        checker = risk_checker.RiskChecker(run_dir, model_caller=model,
                                           known_sources=_known_sources())
        downloaded = downloads.listing(run_dir) if run_dir is not None \
            and (run_dir / downloads.FILE).is_file() else []
        result = {}

        def work():
            try:
                result["decision"] = asyncio.run(checker.check(
                    action, goal=goal, assignment=assignment, downloaded_files=downloaded,
                    interrupts=interrupts, agent=slot))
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


def for_tool(config, slot: str, run_dir: Path, *, assignment: str = "") -> dict | None:
    """Returns DownloadTool.create parameters, or None for an Offline agent."""
    row = _row(config, slot)
    mode = str(row.get("downloads") or "")
    if mode not in ("registries", "open"):
        return None
    level = str(row.get("interrupts") or "silent")

    def approval(url: str) -> bool:
        if level != "approve_all":
            return True
        interruptions.require_approval(
            run_dir, kind="download", key=url, agent=slot,
            question=f"Approve downloading {url}?",
            details={"url": url}, run_scope="key")
        return True

    def checker(metadata: dict) -> bool:
        if not enabled():
            return True
        from urllib.parse import urlsplit

        url = str(metadata.get("final_url") or metadata.get("requested_url") or "")
        action = {**metadata, "kind": "download", "url": url,
                  "host": urlsplit(url).hostname or "",
                  "file_type": str(metadata.get("content_type") or "")}
        decision = check_sync(action, run_dir=run_dir, slot=slot,
                              interrupts=level, goal=goal_of(run_dir), assignment=assignment, config=config)
        if not decision.allowed:
            raise downloads.DownloadRefused(decision.reason)
        return True

    return {"run_dir": str(run_dir), "slot": slot, "mode": mode,
            "approval": approval, "checker": checker, "interrupts": level}


# Checks one terminal command of agent slot (harness.agents.confined_terminal.checked_command).
# Inputs: config is the run's (None: no configuration, so no model is asked and a command that
#   needs one is refused); run_dir None for a call of no run (terminal_net.OUTSIDE_RUN): the
#   decision is recorded nowhere and nothing can be asked of the person.
# Returns: the checker's decision; allowed without a check only when the person turned the
#   Safety checker off.
def check_command(command: str, config, slot: str, run_dir: Path | None,
                  *, assignment: str = "") -> risk_checker.Decision:
    if not enabled():
        return risk_checker.Decision(True, "Safety checker is turned off.", source="setting")
    return check_sync({"kind": "command", "command": command}, run_dir=run_dir, slot=slot,
                      interrupts=str(_row(config, slot).get("interrupts") or "silent"),
                      goal=goal_of(run_dir) if run_dir is not None else "",
                      assignment=assignment, config=config)
