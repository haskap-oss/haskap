# harness/runtime/archive_reader.py
# Purpose: Sends one list or read request about a ZIP archive to the confined archive worker
#   (harness/runtime/archive_inspect.py, run by file path in its own process) and returns its
#   answer.
# Used by: harness.haskap_agents.tools.
#
# Each call runs the worker through harness.runtime.confine with only an empty scratch folder
# writable and no network, in an environment built by subprocess_env and the confined
# allowlist (no credentials); the worker sets its own memory, CPU, file-size and process
# limits and extracts or executes nothing it reads. Which archive may be opened is decided by
# the caller first (harness.runtime.tool_paths.attached_file).

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.runtime import archive_inspect, confine
from harness.runtime.run_env import subprocess_env

WORKER = Path(archive_inspect.__file__).resolve()
TIMEOUT_SECONDS = 60


# Sends one request to the confined archive worker in its own process.
# Inputs: archive is an already resolved path; command "list" or "read"; entry the entry to
#   read; max_bytes bounds a read excerpt.
# Returns: {"result": ...} or {"refused": reason}. A confinement refusal, a timeout
#   (TIMEOUT_SECONDS) or an unreadable answer also comes back as {"refused": ...}.
# Errors: an OSError from starting the process is not caught.
# Side effects: runs a subprocess in a temporary scratch folder that is removed afterwards.
def inspect(archive: Path, *, command: str, entry: str = "", max_bytes: int = 16 * 1024) -> dict:
    request = json.dumps({"command": command, "path": str(archive), "entry": entry,
                          "max_bytes": max_bytes})
    from harness.runtime import confine_check

    try:
        confine_check.require_confined("archive")
    except confine_check.ConfinementRefused as exc:
        return {"refused": str(exc)}
    with tempfile.TemporaryDirectory(prefix="haskap-archive-") as scratch:
        # (The archive and the worker named readable: Windows' sandbox reads nothing it is not
        # given.)
        argv = confine.command([sys.executable, *confine.PYTHON_FLAGS, str(WORKER), request],
                               [scratch], readable=[str(archive), str(WORKER)])
        try:
            proc = subprocess.run(argv, cwd=scratch, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=TIMEOUT_SECONDS, check=False,
                                  env=confine.environment(
                                      confine.untrusted_environment(subprocess_env()), scratch))
        except subprocess.TimeoutExpired:
            return {"refused": f"reading it took longer than {TIMEOUT_SECONDS} s; stopped"}
    try:
        out = json.loads(proc.stdout or "")
    except ValueError:
        tail = (proc.stderr or "").strip().splitlines()[-1:] or [f"exit {proc.returncode}"]
        return {"refused": "the archive reader stopped without an answer: " + tail[0][:200]}
    return out if isinstance(out, dict) and ("result" in out or "refused" in out) else {
        "refused": "the archive reader answered in a shape Haskap does not know"}
