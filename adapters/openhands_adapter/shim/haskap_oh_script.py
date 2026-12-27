# adapters/openhands_adapter/shim/haskap_oh_script.py
# Purpose: Runs one workflow script of OpenHands' workflow tool, by OpenHands' own code
#   (openhands.tools.workflow.impl: WorkflowContext and execute_workflow_script), in this process
#   apart from the agent's: closed in before the script is run (script_cell.close_in), so it can
#   open no file, start no program and reach no network, and holding no grant. Each sub-agent
#   the script asks for is a line on its output, answered by a line on its input; what the script
#   prints goes to the run's log, as upstream's goes to the server's.
# Used by: adapters/openhands_adapter/shim/haskap_oh_workflow.py.

from __future__ import annotations

import itertools
import json
import os
import queue
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0, os.environ.get("HASKAP_SHARED", ""))
import script_cell

# Every kind of step a script can take, once with nothing asked, so all it needs is imported
# before the process is closed in.
REHEARSAL = '''
async def main(wf):
    async def stage(value):
        return await wf.run_agent(f"{value}")
    def fails(value):
        raise ValueError(value)
    got = await wf.map_agents(["a", {"b": 1}], "see {item}", max_concurrency=2)
    await wf.pipeline([1, 2], stage, fails)
    try:
        await wf.map_agents(["x"], "fail")
    except Exception as error:
        got.append(str(error))
    print("")
    return await wf.reduce_agent(wf.flatten([got]), "all")
'''


# What OpenHands' WorkflowContext starts its sub-agents by: here, by asking the agent's process.
class Asker:
    def __init__(self, out) -> None:
        self.out, self.lock = out, threading.Lock()
        self.ids, self.waiting = itertools.count(1), {}

    # Writes ``message`` to the agent's process.
    def send(self, message: dict) -> None:
        with self.lock:
            self.out.write(json.dumps(message) + "\n")
            self.out.flush()

    # Hands each answer that comes to the thread waiting for it.
    def listen(self, answers) -> None:
        for line in answers:
            said = json.loads(line)
            waiting = self.waiting.pop(said["id"], None)
            if waiting is not None:
                waiting.put(said)

    # Asks for one sub-agent and waits until it has ended. Returns: its result and its error.
    def start_task(self, prompt, subagent_type="default", resume=None, description=None,
                   conversation=None):
        n, answer = next(self.ids), queue.SimpleQueue()
        self.waiting[n] = answer
        self.send({"id": n, "prompt": str(prompt), "subagent_type": str(subagent_type),
                   "description": None if description is None else str(description)})
        said = answer.get()
        return SimpleNamespace(result=said["result"], error=said["error"])

    def close(self) -> None:
        pass


# Answers a rehearsal's sub-agents itself.
class Nobody:
    def start_task(self, prompt, **_kw):
        return SimpleNamespace(result="", error="no" if prompt == "fail" else None)

    def close(self) -> None:
        pass


def main() -> int:
    # Its answers go out by a file of their own; whatever else is printed, to the run's log.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    from openhands.tools.workflow import impl

    job = json.loads(sys.stdin.readline())
    # (What the rehearsal logs and prints is nobody's news.)
    log, nowhere = os.dup(2), os.open(os.devnull, os.O_WRONLY)
    for fd in (1, 2):
        os.dup2(nowhere, fd)
    impl.execute_workflow_script(REHEARSAL, impl.WorkflowContext(None, 2, manager=Nobody()))
    sys.stdout.flush()
    sys.stderr.flush()
    for fd in (1, 2):
        os.dup2(log, fd)
    sys.stdout.reconfigure(line_buffering=True)
    asker = Asker(out)
    threading.Thread(target=asker.listen, args=(sys.stdin,), daemon=True).start()
    script_cell.close_in()
    context = impl.WorkflowContext(None, job["max_concurrency"], manager=asker)
    try:
        asker.send({"ended": "well", "said": str(impl.execute_workflow_script(job["script"],
                                                                              context))})
    except Exception as exc:  # noqa: BLE001 (any failure is the model's to be told)
        asker.send({"ended": "badly", "said": impl._format_exception(exc) or type(exc).__name__})
    return 0


if __name__ == "__main__":
    main()
    sys.stderr.flush()
    os._exit(0)
