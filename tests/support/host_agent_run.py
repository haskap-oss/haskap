# tests/support/host_agent_run.py
# Purpose: A whole run of Haskap's own (`harness host run`) whose steps are Claude Code, the pinned program in its real
#   jail, doing the shell commands a test gives each of them: for what only shows with everything in place (the project's
#   copy, the run's keys, the entry's end, what Haskap makes of the change).
# Used by: tests/host/test_keys_stay_in_the_run.py.

from __future__ import annotations

import json
import re
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from harness.runtime import provider_keys
from tests.support import agent_runs


# Returns: Whether Claude Code and its sandbox are here.
def ready() -> bool:
    from tests.entries.test_claude_code_adapter import _ready

    return _ready()


# Runs one step for each of ``steps`` on project ``repo`` (its shell commands, or (its commands, what it says at its end)),
#   one after the other in the run's working copy, given the person's keys ``keys`` by name. ``more``: further arguments.
# Returns: The run's folder. Errors: AssertionError when the run did not come to its end.
def run(tmp: Path, repo: Path, steps, monkeypatch, *, keys=(), more=()) -> Path:
    from harness.cli import main

    done = [(s, "Done.") if isinstance(s, (list, str)) else s for s in steps]
    done = [([c] if isinstance(c, str) else list(c), said) for c, said in done]

    def step(body):
        at = re.search(r"JOB-(\d+)", json.dumps(body))
        commands, said = done[int(at[1])]
        n = agent_runs._results(body)
        return ("Bash", {"command": commands[n], "description": "go"}) if n < len(commands) else said

    srv = ThreadingHTTPServer(("127.0.0.1", 0), agent_runs.Stand(step).handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, json.dumps({"anthropic": f"http://127.0.0.1:{srv.server_address[1]}"}))
    provider_keys.save("anthropic", "sk-ant-standin-not-a-key")
    wf = {"format": "haskap-host/1", "name": "t", "start": "s0", "nodes": [
        {"id": f"s{i}", "type": "agent", "agent": "claude-code", "task": f"JOB-{i}", "workspace": "shared"}
        for i in range(len(done))],
        "edges": [{"from": f"s{i}", "to": f"s{i + 1}" if i + 1 < len(done) else "end"} for i in range(len(done))]}
    (tmp / "wf.json").write_text(json.dumps(wf), encoding="utf-8")
    root = tmp / "host-runs"
    try:
        code = main(["host", "run", str(tmp / "wf.json"), "--model", "anthropic/claude-sonnet-5-5", "--runs-root", str(root),
                     "--run-id", "r1", "--max-usd", "1", "--no-search", "--repo", str(repo),
                     *(["--run-keys", ",".join(keys)] if keys else []), *more])
    finally:
        srv.shutdown()
        srv.server_close()
    status = json.loads((root / "r1" / "host" / "status.json").read_text(encoding="utf-8"))
    assert status["outcome"] == "completed", (code, status)
    return root / "r1"
