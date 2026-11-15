# adapters/ralph_orchestrator_adapter/shim/haskap_ralph_build.py
# Purpose: "Build in milestones" with Ralph Orchestrator, unmodified: runs its own built-in
#   build hat collection, code-assist (`ralph run -H builtin:code-assist`, its documented
#   headless command: a Planner that writes the plan and a task queue of milestones, a Builder
#   that builds each test-first, a Fresh-Eyes Critic that reviews each and advances the
#   queue, a Finalizer that checks the whole request), in the working copy, on the
#   configuration adapters/ralph_orchestrator_adapter/runner.py wrote. Ralph keeps its state
#   (plan, progress, task queue, memories, events) in the working copy's .ralph folder; once
#   the loop ends it is moved out into the run's scratch, so the change is only the work, and
#   its plan and progress become the report (OUT/report.md) and its iterations OUT/loop.json.
# Used by: adapters/ralph_orchestrator_adapter/runner.py (run inside the entry's jail with
#   the system Python: python3 -I haskap_ralph_build.py ...).
#
# Exit codes: 0 the loop ended as complete; 2 it ended without completing; 3 the working copy
# already holds a .ralph folder of its own (nothing ran); 1 anything else. Its record (Ralph's
# exit status, why it failed) is RECORD.

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

# The hat collection: Ralph's own, as built into its pinned binary.
HATS = "builtin:code-assist"
# The event its Finalizer publishes when the whole request is done (the collection's
# completion promise).
COMPLETE = "LOOP_COMPLETE"


# Returns: What each of Ralph's iterations reported (its hat's backend, model requests,
#   tokens), and whether the loop published its completion, from its events files.
def iterations(ralph_dir: Path) -> tuple[list[dict], bool]:
    rows, done = [], False
    for events in sorted(ralph_dir.glob("events-*.jsonl")):
        for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            if e.get("topic") == COMPLETE:
                done = True     # (its record; Ralph's exit status 0 is what decides)
            if e.get("topic") != "iteration.summary":
                continue
            try:
                p = json.loads(e.get("payload") or "{}")
            except (ValueError, TypeError):
                continue
            rows.append({"iteration": e.get("iteration"), "backend": p.get("backend"),
                         **{k: p[k] for k in ("hat", "num_turns", "input_tokens",
                                              "output_tokens", "duration_ms") if k in p}})
    return rows, done


# Returns: The report: Ralph's own plan and progress files (each spec folder's plan.md,
#   progress.md and context.md), else a note that it left none.
def report_text(ralph_dir: Path, task: str) -> str:
    parts = ["# Build in milestones", "", "What was asked:", "", task.strip(), ""]
    for spec in sorted((ralph_dir / "specs").glob("*")) if (ralph_dir / "specs").is_dir() \
            else []:
        for name in ("plan.md", "progress.md"):
            p = spec / name
            if p.is_file():
                parts += [f"## {spec.name}: {name}", "",
                          p.read_text(encoding="utf-8", errors="replace").strip(), ""]
    if len(parts) == 6:
        parts += ["_Ralph left no plan or progress file._", ""]
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ralph", required=True)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--task", required=True, type=Path)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--record", required=True, type=Path)
    ap.add_argument("--max-iterations", type=int, default=12)
    ap.add_argument("--timeout", type=int, default=3500)
    args = ap.parse_args(argv)
    record: dict = {"exit": None, "hats": HATS}
    status = 1
    own = args.workspace / ".ralph"
    try:
        if own.exists() or own.is_symlink():
            record["why"] = ("the working copy already holds a .ralph folder of its own; "
                             "Haskap keeps Ralph's state apart from the work")
            return 3
        task = args.task.read_text(encoding="utf-8")
        prompt = args.state / "PROMPT.md"
        args.state.mkdir(parents=True, exist_ok=True)
        prompt.write_text(task.strip() + "\n", encoding="utf-8")
        log = args.record.with_name("ralph.log")
        with open(log, "wb") as out:
            try:
                ran = subprocess.run(
                    [args.ralph, "run", "-c", str(args.config), "-H", HATS, "-a",
                     "--skip-preflight", "--max-iterations", str(args.max_iterations),
                     "-P", str(prompt)], cwd=args.workspace, stdin=subprocess.DEVNULL,
                    stdout=out, stderr=subprocess.STDOUT, timeout=args.timeout, check=False)
                record["exit"] = ran.returncode
            except subprocess.TimeoutExpired:
                record["exit"] = "timeout"
        kept = args.state / ".ralph"
        if own.is_dir() and not own.is_symlink():
            shutil.rmtree(kept, ignore_errors=True)
            shutil.move(str(own), str(kept))
        elif own.exists() or own.is_symlink():
            own.unlink()
        rows, done = iterations(kept) if kept.is_dir() else ([], False)
        record.update(iterations=rows, complete=done)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.md").write_text(report_text(kept, task), encoding="utf-8")
        (args.out / "loop.json").write_text(json.dumps(
            {"hats": HATS, "ralph_exit": record["exit"], "complete": done,
             "iterations": rows}, indent=2), encoding="utf-8")
        # Ralph's own exit status: 0 when its completion promise ended the loop.
        if record["exit"] == 0:
            status = 0
        else:
            tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
            record["why"] = (f"the loop ended without completing (Ralph exited with "
                             f"{record['exit']})" + (f": {' / '.join(tail)[:400]}" if tail
                                                     else ""))
            status = 2
    except Exception as exc:  # noqa: BLE001 - recorded; the run fails
        record["why"] = f"{type(exc).__name__}: {exc}"[:2000]
    finally:
        args.record.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps({k: record.get(k) for k in ("exit", "complete", "why") if k in record}))
    return status


if __name__ == "__main__":
    sys.exit(main())
