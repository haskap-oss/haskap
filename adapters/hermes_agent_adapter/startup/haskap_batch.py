# adapters/hermes_agent_adapter/startup/haskap_batch.py
# Purpose: Hermes Agent's own batch runner (batch_runner.py, unchanged: many prompts answered side by
#   side, each by an agent of its own, their trajectories and tool statistics kept) as Haskap runs it.
#   Upstream's batch runner starts its agents without the configuration's hooks, provider and place of
#   work (its other commands read them); here each of its worker processes first gets:
#   * Haskap's check of each command (the configuration's pre_tool_call hook), or it stops;
#   * the run's one provider, spoken to as Haskap's proxy needs (the grant read from the environment);
#   * where its commands run (the configuration's terminal section), and for a sandbox in the person's
#     account their one answer, asked for before anything starts.
# Used by: adapters/hermes_agent_adapter/runner.py (its batch entry point): haskap_batch.py PLAN.json.

from __future__ import annotations

import functools
import json
import os
import shutil
import sys
from pathlib import Path


# Gives this process what the header says. ``told``: {"api_mode", "asked": {service: yes or no}}.
# Errors: RuntimeError when Haskap's check could not be put before its commands.
def begin(told: dict) -> None:
    from agent import shell_hooks
    from hermes_cli.config import apply_terminal_config_to_env, load_config

    apply_terminal_config_to_env()
    shell_hooks.register_from_config(load_config(), accept_hooks=True)
    if not shell_hooks._registered:
        raise RuntimeError("Haskap's check of its commands could not be started")
    if told["asked"]:
        import away

        away._asked.update(told["asked"])
    import batch_runner

    if not isinstance(batch_runner.AIAgent, functools.partial):
        batch_runner.AIAgent = functools.partial(batch_runner.AIAgent, provider="custom",
                                                 api_mode=told["api_mode"])


# begin() in a worker process: one that cannot start as it should ends the whole batch, as its pool
# would start another in its place for ever.
def _worker(told: dict, parent: int) -> None:
    try:
        begin(told)
    except BaseException as exc:
        import signal

        print(f"Hermes Agent's batch stopped: {exc}", file=sys.stderr, flush=True)
        os.kill(parent, signal.SIGTERM)
        raise


# Writes the dataset ``to`` its batch runner reads: ``lines``, each an object with a "prompt" as it is, or
# a prompt in plain text.
# Returns: How many.
def dataset(lines: list[str], to: Path) -> int:
    rows = [ln if ln.startswith("{") else json.dumps({"prompt": ln}, ensure_ascii=False)
            for ln in (one.strip() for one in lines) if ln]
    to.write_text("".join(row + "\n" for row in rows), encoding="utf-8")
    return len(rows)


# Hands on what its batch ``run`` made in the working copy's data/ (kept there, so a later run may go
# on with it) to the folder ``out``, and writes how it went to ``said``.
def hand_on(run: str, out: Path, said: Path) -> None:
    made = Path("data") / run
    kept, stats = made / "trajectories.jsonl", made / "statistics.json"
    for one in (kept, stats):
        if one.is_file():
            shutil.copyfile(one, out / one.name)
    try:
        told = json.loads(stats.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        told = {}
    said.write_text(json.dumps({
        "kept": len(kept.read_text(encoding="utf-8").splitlines()) if kept.is_file() else 0,
        "discarded": told.get("discarded_no_reasoning", 0)}), encoding="utf-8")


# Returns: The process's exit status, after the batch the plan file ``path`` names.
def main(path: str) -> int:
    plan = json.loads(Path(path).read_text(encoding="utf-8"))
    lines = plan["prompts"]
    if plan["file"]:
        lines = Path(plan["file"]).read_text(encoding="utf-8-sig").splitlines()
    rows = Path(plan["scratch"]) / "batch.jsonl"
    count = dataset(lines, rows)
    if not count:
        print(f"{plan['file']} has no prompt in it", file=sys.stderr)
        return 1
    told = {"api_mode": plan["api_mode"], "asked": {}}
    if plan["service"]:
        import away

        if not away.asked("Hermes Agent", plan["service"], plan["image"], ""):
            print(f"No {plan['service']} sandbox was started: you did not say yes.", file=sys.stderr)
            return 1
        told["asked"] = {plan["service"]: True}
    begin(told)
    import batch_runner

    batch_runner.Pool = functools.partial(batch_runner.Pool, initializer=_worker,
                                          initargs=(told, os.getpid()))
    print(f"Hermes Agent: a batch of {count} prompts begins", flush=True)
    options = plan["options"]
    try:
        batch_runner.main(dataset_file=str(rows), model=plan["model"],
                          # (On Windows its address is known in the jail only.)
                          base_url=os.environ.get("HASKAP_HERMES_BASE") or plan["base_url"],
                          api_key=os.environ["HASKAP_GRANT"], **options)
    finally:
        hand_on(options["run_name"], Path(plan["outputs"]), Path(plan["scratch"]) / "batch-said.json")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
