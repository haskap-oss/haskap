# adapters/openhands_adapter/shim/haskap_oh_workflow.py
# Purpose: Runs the scripts of OpenHands' own workflow tool (openhands.tools.workflow) in a
#   process apart. Upstream runs such a script, Python its model writes, in the agent's own
#   process, which holds the run's grant. Here use() puts run_apart() in place of the one
#   function its tool runs a script by (impl.execute_workflow_script), while the tool runs;
#   its files, its tool, its checks of a script and what the script can do stay its own:
#   * the script runs in haskap_oh_script.py, started without the grant and closed in (no
#     file, program, network or other process: adapters/_shared/injail/script_cell.py), by
#     OpenHands' own code for it;
#   * the one thing a script does, asking for a sub-agent, comes back over a pipe, and the
#     sub-agent is started here by its own task manager, as upstream starts it: its commands
#     are checked like every other conversation's (haskap_openhands.py watch).
# Used by: adapters/openhands_adapter/shim/haskap_openhands.py (for a task whose "tools:" line
#   names workflow). Linux only (script_cell).

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "haskap_oh_script.py"
# The variables the script's process is given: what its Python and OpenHands' own code need to
# be imported, nothing of the run's.
ENV = ("PATH", "HOME", "TMPDIR", "LANG", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "HASKAP_SHARED",
       "LITELLM_LOCAL_MODEL_COST_MAP", "ANONYMIZED_TELEMETRY", "OTEL_SDK_DISABLED", "NO_COLOR",
       "TERM", "OPENHANDS_SUPPRESS_BANNER")


# Has its workflow tool run each script by run_apart().
def use() -> None:
    from openhands.tools.workflow import impl

    impl.execute_workflow_script = run_apart


# Runs workflow ``script`` in a process of its own; each sub-agent it asks for is started by
#   ``context``, OpenHands' own (WorkflowContext), at most as many at once as its tool was told.
# Returns: What the script's main returned, as text.
# Errors: WorkflowScriptError for a script its own checks refuse; RuntimeError with what the
#   script failed with.
def run_apart(script: str, context) -> str:
    from openhands.tools.workflow import impl

    impl.validate_workflow_script(script)
    worker = subprocess.Popen([sys.executable, "-B", str(SCRIPT)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="utf-8",
                              env={k: os.environ[k] for k in ENV if k in os.environ})
    lock = threading.Lock()

    def send(message: dict) -> None:
        with lock:
            try:
                worker.stdin.write(json.dumps(message) + "\n")
                worker.stdin.flush()
            except (OSError, ValueError):
                pass  # (It has ended: nobody waits for the answer.)

    # Starts the sub-agent the script asked for and tells the script how it ended.
    def start(asked: dict) -> None:
        try:
            task = context._manager.start_task(
                prompt=str(asked["prompt"]), subagent_type=str(asked["subagent_type"]),
                description=None if asked["description"] is None else str(asked["description"]),
                conversation=context._parent_conversation)
            send({"id": asked["id"], "result": task.result, "error": task.error})
        except Exception as exc:  # noqa: BLE001 (any failure is the script's to be told)
            send({"id": asked.get("id"), "result": None, "error": str(exc) or type(exc).__name__})

    ended = None
    with ThreadPoolExecutor(max_workers=context._max_concurrency) as agents:
        try:
            send({"script": script, "max_concurrency": context._max_concurrency})
            for line in worker.stdout:
                said = json.loads(line)
                if "ended" in said:
                    ended = said
                    break
                agents.submit(start, said)
        finally:
            worker.kill()
            worker.wait()
            agents.shutdown(wait=True, cancel_futures=True)
    if ended is None:
        raise RuntimeError("the workflow's script stopped without an answer")
    if ended["ended"] != "well":
        raise RuntimeError(str(ended["said"]))
    return str(ended["said"])
