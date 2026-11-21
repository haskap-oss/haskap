# adapters/ai_scientist_v3_adapter/runner.py
# Purpose: How Haskap starts AI-Scientist-v3 (SakanaAI/AI-Scientist-v3 at its pinned commit,
#   unmodified, run from the pinned source by shim/haskap_agsci_run.py through its own `agsci
#   run` pipeline) and reads how it ended. Everything is set through its own options and
#   environment:
#   * its agents: `agent.name=claude` with the run's model; it starts each through its pinned
#     Headless CLI (`npx -y git+...headless-cli.git#93cd9b06...`, and HEADLESS_BIN in its shell
#     scripts), which runs `claude -p ... --dangerously-skip-permissions`. The `npx` and
#     `headless` first on its PATH are programs Haskap writes for the run, at new paths: they
#     start exactly that pinned Headless from its installed source (its own tsx) and refuse
#     anything else. The `claude` there is Haskap's wrapper (adapters/_shared/host_agents.py):
#     Claude Code's own adapter's controls (its PreToolUse command check on every command, the
#     run's model through the proxy or the Claude plan's own sign-in through the gate, none of
#     the person's settings), Headless's --dangerously-skip-permissions dropped;
#   * the skills it writes for each call into the call's .claude/skills: checked and recorded
#     by Haskap and offered read-only (harness.entries.rendered_skills);
#   * no Docker: `container.enabled=false`, its documented local path, inside the jail;
#   * its paper: TinyTeX's pdflatex and bibtex from the installation on its PATH; its literature
#     search reaches Semantic Scholar's and OpenAlex's APIs through the run's way out (manifest
#     network.hosts); its scholarly (Google Scholar) fallback is not reachable;
#   * concept figures need its Autoillustrate renderer, which is not installed: that step says
#     so and the paper goes on with a plain figure (its own fallback);
#   * the task's settings lines (`ideas:`, `replications:`, `analyses:`, `paper: on|off`,
#     `example: circpack`) set its budgets.
#   Its run folder is written under the outputs folder (study/), with Haskap's record (run.json)
#   and summary (summary.md).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import shlex
from pathlib import Path

from adapters._shared import host_agents
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The Headless CLI it pins, as it names it to npx (src/investigation/script_runners.py,
# src/scripts/lib/container_agent.sh).
HEADLESS_SPEC = ("git+https://github.com/RobertTLange/headless-cli.git#"
                 "93cd9b06b85f848af1308c41e018991b33907c5e")
# Where the installation holds Node, Headless (with its node_modules) and TinyTeX.
NODE = "node/bin/node"
HEADLESS = "headless/src/cli.ts"
TSX = "headless/node_modules/tsx/dist/esm/index.mjs"
TEX_BIN = "tex/bin/x86_64-linux"
OFFERED = "offered-skills"
AGENTIC_TEMP = "/tmp/haskap-agsci"


# Returns: The text of the program Haskap writes as ``name`` ("npx" or "headless") for the
#   run: it starts the pinned Headless (on the pinned Node, through its own tsx) with the
#   arguments it was given; npx only for exactly the pinned spec, anything else refused.
def stand_in(name: str, install_dir: Path) -> str:
    node, tsx, cli = (shlex.quote(str(install_dir / p)) for p in (NODE, TSX, HEADLESS))
    start = f'exec {node} --import "file://"{tsx} {cli} "$@"'
    lines = ["#!/bin/sh",
             f"# Written by Haskap for this run (adapters/ai_scientist_v3_adapter/runner.py): {name},",
             "# only the Headless CLI AI-Scientist-v3 pins, from its pinned installation."]
    if name == "headless":
        return "\n".join([*lines, start]) + "\n"
    return "\n".join([*lines,
                      'if [ "$1" = -y ]; then shift; fi',
                      f'if [ "$1" = {shlex.quote(HEADLESS_SPEC)} ]; then shift',
                      f"  {start}",
                      "fi",
                      'echo "npx is offered here only for the Headless CLI AI-Scientist-v3 pins" >&2',
                      "exit 64"]) + "\n"


class _Runner:

    # Returns: The launch of the shim over the task, with Claude Code (through its wrapper)
    #   and the pinned Headless first on its PATH.
    # Errors: ValueError without a task, or when Claude Code cannot serve the connection.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None or not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("AI-Scientist-v3 needs a task: what to study")
        for p, what in ((NODE, "Node"), (HEADLESS, "Headless CLI"), (TSX, "tsx"),
                        (f"{TEX_BIN}/pdflatex", "TinyTeX")):
            if not (ctx.install_dir / p).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        bin_dir = ctx.scratch / "bin"
        offered = ctx.scratch / OFFERED
        offered.mkdir(parents=True, exist_ok=True)
        hosted = host_agents.prepare(ctx, "claude-code", bin_dir,
                                     rendered_skills=".claude/skills")
        for name in ("npx", "headless"):
            host_agents.safe_write_program(bin_dir / name, stand_in(name, ctx.install_dir))
        python = ctx.install_dir / "venv" / "bin" / "python"
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        study = ctx.inputs.get("study")
        argv = [str(python), "-m", "haskap_agsci_run", "--task", str(task),
                "--source", str(ctx.entry.source_dir), "--out", str(ctx.outputs_dir),
                "--work", str(ctx.scratch / "work"), "--model", bare,
                *(("--study", str(study)) if study is not None else ())]
        shared = HERE.parent / "_shared" / "injail"
        tex = ctx.install_dir / TEX_BIN
        env = {
            # The grant token its agent's wrapper reads (never written into it).
            **hosted.orchestrator_env,
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch / "tmp"),
            # Its own temporary storage must have no ancestor another user owns or could write:
            # the jail's own /tmp (empty, the jail's alone), made by the shim.
            "AGENTIC_TEMP_ROOT": AGENTIC_TEMP, "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
            "PATH": f"{bin_dir}:{python.parent}:{tex}:{(ctx.install_dir / NODE).parent}"
                    ":/usr/bin:/bin",
            # Its shell scripts' interpreter and Headless (src/scripts/lib/python_bin.sh,
            # container_agent.sh): the pinned ones.
            "WRAPPER_PYTHON": str(python), "HEADLESS_BIN": str(bin_dir / "headless"),
            # Headless's own choice of Claude Code (it would take $HOME/.local/bin/claude, a
            # place its agents can write): Haskap's wrapper, always.
            "CLAUDE_CODE_BIN": str(bin_dir / "claude"),
            # TinyTeX's own writable places, in the scratch.
            "TEXMFVAR": str(ctx.scratch / "texmf-var"),
            "TEXMFCONFIG": str(ctx.scratch / "texmf-config"),
            "HASKAP_INJAIL": str(shared),
            "DO_NOT_TRACK": "1",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        for d in ("home", "tmp", "texmf-var", "texmf-config", "work"):
            (ctx.scratch / d).mkdir(parents=True, exist_ok=True)
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [Path(task), *((Path(study),) if study is not None else ()), ctx.install_dir,
              ctx.entry.source_dir, HERE / "shim", shared, *hosted.ro,
              *((interpreter,) if interpreter else ())]
        rw = [ctx.outputs_dir, ctx.scratch,
              *(p for p in hosted.rw if p not in (ctx.workspace, ctx.outputs_dir, ctx.scratch))]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch / "work",
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          # Its programs (the wrapper, npx, headless) and the checked skills
                          # are read-only to it and its agents.
                          hidden=hosted.hidden, sealed=(*hosted.sealed, bin_dir, offered),
                          offered_skills=offered)

    # Returns: Completed when its pipeline ended with every phase it ran done (or degraded, as
    #   it reports them); failed with its own reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        try:
            record = json.loads((ctx.outputs_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        phases = record.get("phases") or {}
        said = ", ".join(f"{k} {v}" for k, v in phases.items()) or "no phase recorded"
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"AI-Scientist-v3 ran its study ({said}).")
        why = record.get("error") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"AI-Scientist-v3 ({said}): {why}.")


RUNNER = _Runner()
