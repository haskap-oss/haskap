# tests/support/delegation_resume_worker.py
# Purpose: One resume of a stopped run's delegation tree, in a process of its own.
# Used by: tests/delegation/test_delegation_reliability.py (launched as
#   `python -m tests.support.delegation_resume_worker`; it starts two at once).
# It takes the code path a resumed `harness run` takes: a tree continuing the origin run
# (replay_from), the same agent offered its helpers, the same assignments asked for again, the
# claims in the runs root's `claims` directory, and the checkpoint written when it ends. Only the
# helper's model is stood in: the runner notes each helper it starts and ends in a shared log and
# holds for `--hold` seconds. What the agent was told and the checkpoint are printed as JSON.
#     python -m tests.support.delegation_resume_worker RUNS_ROOT ORIGIN RUN_ID LOG GO [--hold S]
#         [--ready FILE] [--wait S]

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TASKS = ("finished part", "second part", "third part")


# Appends one line to the shared log in a single write.
def _note(log: Path, line: str) -> None:
    # One write per line, appended: two processes share the log.
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, (line + "\n").encode())
    finally:
        os.close(fd)


# Resumes the delegation tree once the GO file exists and prints the outcome as one JSON line.
# Returns: 0. The printed JSON holds the answers to each request, the results by helper id, the
#   checkpoint, this pid and the end time.
# Errors: SystemExit when GO does not appear within --wait seconds; harness errors through the tree.
# Side effects: writes the run's records and claims under RUNS_ROOT; touches --ready; appends to LOG.
def main(argv: list[str]) -> int:
    from harness import delegation as dlg
    from harness.record.audit import AuditLog

    p = argparse.ArgumentParser()
    p.add_argument("runs_root", type=Path)
    p.add_argument("origin")
    p.add_argument("run_id")
    p.add_argument("log", type=Path)
    p.add_argument("go", type=Path, help="start once this file exists")
    p.add_argument("--hold", type=float, default=0.5)
    p.add_argument("--ready", type=Path, help="touched once it waits for GO")
    p.add_argument("--wait", type=float, default=300.0, help="seconds to wait for GO")
    a = p.parse_args(argv)

    # The parent agent's model spec, as the tree reads it.
    class _Spec:
        model = "kimi/kimi-k3"

    # The stand-in helper runner: notes start and end in the log, holds, and reports its task.
    async def runner(tree, node, parent):
        _note(a.log, f"{a.run_id} start {node.id}")
        await asyncio.sleep(a.hold)
        _note(a.log, f"{a.run_id} end {node.id}")
        return {"report": f"{node.task} in {a.run_id}"}

    # Builds the tree on the origin run, offers it to the builder, waits for GO, asks for TASKS again,
    # collects the results, ends the agent and closes the tree.
    # Returns: the outcome dict main prints.
    async def resume() -> dict:
        from tests.support.delegation_world import agent_for, declared_for

        tree = dlg.DelegationTree(
            dlg.Limits(enabled=True, max_depth=2, max_children=6, concurrency=3),
            run_dir=a.runs_root / a.run_id, audit=AuditLog(a.runs_root, a.run_id),
            runner=runner, replay_from=a.runs_root / a.origin,
            agents=declared_for(_Spec.model))
        parent = dlg.Parent(label="builder-1", role="builder", stage="build", spec=_Spec(),
                            permissions="reader", agent_id=agent_for(_Spec.model),
                            identity={"ticket_id": "T-1", "round": 1, "builder_id": "builder-1"})
        h = tree.offer(parent)
        if a.ready is not None:
            a.ready.touch()
        end = time.monotonic() + a.wait
        while not a.go.exists():
            if time.monotonic() > end:
                raise SystemExit(f"{a.run_id}: {a.go} did not appear within {a.wait:g} s")
            await asyncio.sleep(0.01)
        asked = [await asyncio.to_thread(tree.request, h, t) for t in TASKS]
        res = await asyncio.to_thread(tree.results, h)
        await tree.end(h)
        cp = await tree.close(reason="ended")
        return {"asked": asked, "results": {r["id"]: r for r in res}, "checkpoint": cp,
                "pid": os.getpid(), "at": time.time()}

    print(json.dumps(asyncio.run(resume()), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
