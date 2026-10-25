# harness/runtime/saved_teams.py
# Purpose: Stores named teams (workflow parameters) saved from the setup page.
# Used by: harness.ui.server, scripts.demo_walkthrough.
# A saved team is the parameters of a workflow definition under a name, one JSON file per
# team in <config dir>/teams. This module does not validate the parameters: the UI server
# checks them before saving and again when a team is used, so a team that no longer
# validates reports its problems instead of running with something else. A run records the
# resolved definition it executed, never a reference to the saved team.

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

from harness.paths import config_dir
from harness.runtime import private_json
from harness.workflow.definition import CURRENT

_SLUG = re.compile(r"[^a-z0-9]+")


# Returns the directory of saved teams: <config dir>/teams.
def teams_dir() -> Path:
    return config_dir() / "teams"


# Returns the file stem for a team name: lowercase, each run of other characters a dash,
# no leading or trailing dash, at most 48 characters.
# Errors: ValueError when no letter or digit is left.
def _slug(name: str) -> str:
    s = _SLUG.sub("-", (name or "").strip().lower()).strip("-")[:48]
    if not s:
        raise ValueError("give the team a name")
    return s


# Lists the saved teams, newest saved_at first (a missing or non-numeric saved_at reads and
# sorts as 0, a non-numeric version reads as 0).
# Returns: A list of {"id", "name", "mode", "version", "saved_at", "parameters",
#   "unsupported"}; [] when the directory does not exist. unsupported is True for a team
#   whose version is not CURRENT (saved by an unsupported development version): it is
#   listed so it can be removed, never used. Files that cannot be read or parsed, and files
#   that are not an object with a "parameters" object, are skipped.
def list_teams() -> list[dict]:
    out = []
    d = teams_dir()
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("parameters"), dict):
            version = int(private_json.number(data.get("version")))
            out.append({"id": f.stem, "name": str(data.get("name") or f.stem),
                        "mode": str(data.get("mode") or ""), "version": version,
                        "saved_at": private_json.number(data.get("saved_at")),
                        "parameters": data["parameters"], "unsupported": version != CURRENT})
    return sorted(out, key=lambda t: -t["saved_at"])


# Saves parameters under a team name; a name with the same slug replaces the earlier team.
# Inputs: name (whitespace collapsed, first 60 characters stored); mode as given (not
#   checked here); parameters must be JSON-serialisable and are stored as a deep copy.
# Returns: The saved entry {"id", "name", "mode", "saved_at", "version", "parameters"},
#   with version set to the current definition version.
# Errors: ValueError for a name with no usable characters (_slug); TypeError through json
#   for parameters that cannot be serialised; OSError from the filesystem.
# Side effects: Creates the teams directory and sets it to 0700; writes <slug>.json with mode
#   0600 through a temporary file and os.replace, removing the temporary file on failure.
def save(name: str, mode: str, parameters: dict) -> dict:
    sid = _slug(name)
    d = teams_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    data = {"name": " ".join(name.split())[:60], "mode": mode, "saved_at": time.time(),
            "version": CURRENT, "parameters": json.loads(json.dumps(parameters))}
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
        os.replace(tmp, d / f"{sid}.json")
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return {"id": sid, **{k: data[k] for k in ("name", "mode", "saved_at", "version",
                                                "parameters")}}


# Deletes a saved team by id (the id is slugged again, so it cannot leave the teams directory).
# Returns: True when a file was deleted; False when there was none or the id has no usable
#   characters.
# Errors: OSError other than FileNotFoundError (for example a permission error) is raised.
def forget(team_id: str) -> bool:
    try:
        (teams_dir() / f"{_slug(team_id)}.json").unlink()
        return True
    except (FileNotFoundError, ValueError):
        return False
