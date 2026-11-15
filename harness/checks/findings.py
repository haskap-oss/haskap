# harness/checks/findings.py
# Purpose: A catalog entry run as a check (a scanner such as gitleaks, Opengrep, OSV-Scanner
#   or lychee): its findings output, a SARIF 2.1.0 log, read into plain findings, and the
#   check's decision by a severity threshold the workflow sets (SARIF's levels: error,
#   warning, note). A finding whose level is the threshold's or above fails the check.
# Used by: harness.host.graph (an entry node run as a check),
#   tests/host/test_general_checks.py, tests/host/test_result_checks.py.
#
# A result's level is its own, else its rule's default (defaultConfiguration.level), else
# SARIF's default, "warning". A level of "none" never fails. The default threshold is
# "warning": every error and warning fails the check, a note does not. A log that is not
# SARIF 2.1.0 fails the check (fail closed).

from __future__ import annotations

import json
from pathlib import Path

LEVELS = ("error", "warning", "note")
DEFAULT_FAIL_AT = "warning"
_RANK = {"none": 0, "note": 1, "warning": 2, "error": 3}
# The most findings kept for the run's records and page.
MAX_FINDINGS = 500


class FindingsError(ValueError):
    pass


# Returns: The findings of the SARIF 2.1.0 log at path: [{"rule", "level", "message",
#   "where"}], at most MAX_FINDINGS, and how many there were in all.
# Errors: FindingsError when it is not a SARIF 2.1.0 log with a list of runs.
def read(path: Path) -> tuple[list[dict], int]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FindingsError(f"{Path(path).name} cannot be read as JSON ({exc})") from None
    if not isinstance(data, dict) or data.get("version") != "2.1.0" \
            or not isinstance(data.get("runs"), list):
        raise FindingsError(f"{Path(path).name} is not a SARIF 2.1.0 log")
    out: list[dict] = []
    total = 0
    for run in data["runs"]:
        if not isinstance(run, dict):
            continue
        driver = ((run.get("tool") or {}).get("driver") or {}) if isinstance(
            run.get("tool"), dict) else {}
        rules = {str(r.get("id")): r for r in driver.get("rules") or () if isinstance(r, dict)}
        results = run.get("results") or []
        if not isinstance(results, list):
            raise FindingsError(f"{Path(path).name} has a run whose results are not a list")
        for r in results:
            if not isinstance(r, dict):
                continue
            total += 1
            if len(out) >= MAX_FINDINGS:
                continue
            rule = str(r.get("ruleId") or (r.get("rule") or {}).get("id") or "")
            level = r.get("level") or ((rules.get(rule) or {}).get("defaultConfiguration")
                                       or {}).get("level") or "warning"
            level = level if level in _RANK else "warning"
            msg = r.get("message") or {}
            out.append({"rule": rule, "level": level,
                        "message": str(msg.get("text") if isinstance(msg, dict) else msg
                                       or "")[:600],
                        "where": _where(r)})
    return out, total


def _where(r: dict) -> str:
    for loc in r.get("locations") or ():
        phys = (loc or {}).get("physicalLocation") or {}
        uri = str(((phys.get("artifactLocation") or {}).get("uri")) or "")
        line = (phys.get("region") or {}).get("startLine")
        if uri:
            return f"{uri}:{line}" if isinstance(line, int) else uri
    return ""


# Returns: Why ``fail_at`` is not a threshold, or "".
def threshold_problem(fail_at: str) -> str:
    return "" if fail_at in LEVELS else (f"fail_at must be one of {', '.join(LEVELS)}, not "
                                         f"{fail_at!r}")


# Decides the check on ``found`` (read's findings) at threshold ``fail_at``; ``total`` is
#   how many the log held (more than were kept: the ones not read count as failing).
# Returns: {"passed", "fail_at", "counts" ({level: n}), "failing" (the findings at or above
#   the threshold), "unread" (findings not read)}.
def decide(found: list[dict], fail_at: str = DEFAULT_FAIL_AT, total: int | None = None) -> dict:
    floor = _RANK.get(fail_at, _RANK[DEFAULT_FAIL_AT])
    counts: dict[str, int] = {}
    for f in found:
        counts[f["level"]] = counts.get(f["level"], 0) + 1
    failing = [f for f in found if _RANK.get(f["level"], 2) >= floor and f["level"] != "none"]
    unread = max(0, (total or 0) - len(found))
    return {"passed": not failing and not unread, "fail_at": fail_at, "counts": counts,
            "failing": failing, "unread": unread}


# Returns: A finding in words: "<level> <rule> at <where>: <message>".
def words(f: dict) -> str:
    return (f"{f.get('level')} {f.get('rule') or '(no rule)'}"
            + (f" at {f['where']}" if f.get("where") else "")
            + (f": {f['message']}" if f.get("message") else ""))
