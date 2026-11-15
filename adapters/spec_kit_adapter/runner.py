# adapters/spec_kit_adapter/runner.py
# Purpose: How Haskap starts spec-kit as a catalog entry (its specify command, built from the
#   pinned source into its hash-locked environment, unmodified) and reads how it ended. It
#   runs `specify init --here` in the working copy with its documented options only: the
#   coding agent's integration (claude, the default, codex or opencode, from an
#   "integration:" line of the task), POSIX shell scripts, no prompts, merging into the
#   working copy (--force), and no check for the agent's own program (it is not in the
#   sandbox). It reads no environment of the person's (none of its SPECKIT_* catalogue
#   addresses, no GitHub token), so it uses only what its package bundles.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
from pathlib import Path

from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# Starts specify as its console script does (its own script names a Python that moved).
SHIM = HERE / "shim" / "haskap_specify.py"

# The coding agents a project can be set up for here: the host agents Haskap runs, by
# spec-kit's integration key (its integrations/<key>), and where each one's skills or
# commands land in the project.
INTEGRATIONS = {"claude": ".claude", "codex": ".agents", "opencode": ".opencode"}
DEFAULT = "claude"
# A task line naming the integration ("integration: codex"; "agent:" is the same).
_LINE = re.compile(r"^\s*(?:integration|agent)\s*:\s*(\S+)\s*$", re.IGNORECASE | re.MULTILINE)
# What specify init makes in the project for every integration.
SPECIFY_DIR = ".specify"


# Returns: The integration key the task names (DEFAULT when it names none).
# Errors: ValueError for one Haskap does not set up (not a host agent it runs).
def integration_of(task: Path | None) -> str:
    if task is None or not Path(task).is_file():
        return DEFAULT
    found = _LINE.search(Path(task).read_text(encoding="utf-8", errors="replace"))
    if found is None:
        return DEFAULT
    key = found.group(1).strip().lower()
    key = {"claude-code": "claude", "claude_code": "claude"}.get(key, key)
    if key not in INTEGRATIONS:
        raise ValueError(f"spec-kit sets up a project here for {', '.join(INTEGRATIONS)}, not "
                         f"{found.group(1)!r}")
    return key


# Returns: The command that runs specify, on the installation's ``python``, setting up the
#   working copy for ``integration``.
def init_argv(python: Path, integration: str) -> list[str]:
    return [str(python), "-I", str(SHIM), "init", "--here", "--integration", integration,
            "--script", "sh", "--non-interactive", "--force", "--ignore-agent-tools"]


class _Runner:

    # Returns: The launch of specify init in the working copy, read-write.
    # Errors: ValueError for an integration it does not set up, or when its program is not
    #   in the installation.
    def prepare(self, ctx):
        from harness.entries import install

        integration = integration_of(ctx.inputs.get("task"))
        python = ctx.install_dir / "venv" / "bin" / "python"
        if not (ctx.install_dir / "venv" / "bin" / "specify").is_file():
            raise ValueError("spec-kit's specify is not in its installation")
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        env = {"HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "120",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
               "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
               "XDG_CONFIG_HOME": str(home / ".config"), "PATH": "/usr/bin:/bin"}
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = (ctx.install_dir, SHIM.parent, *((interpreter,) if interpreter else ()))
        return LaunchPlan(argv=tuple(init_argv(python, integration)), env=env,
                          chdir=ctx.workspace, ro=ro,
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when specify init exited 0 and the working copy has spec-kit's
    #   .specify/ folder and the agent's skills or commands; failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        integration = integration_of(ctx.inputs.get("task"))
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"spec-kit's specify init exited with status {returncode}.")
        specify_dir = ctx.workspace / SPECIFY_DIR
        agent_dir = ctx.workspace / INTEGRATIONS[integration]
        missing = [d.name for d in (specify_dir, agent_dir) if not d.is_dir()]
        if missing:
            return Outcome(status="failed", outputs=outputs,
                           problems=tuple(f"{m}: not made" for m in missing),
                           detail="spec-kit ran but did not set up the project.")
        made = sum(1 for p in specify_dir.rglob("*") if p.is_file())
        return Outcome(status="completed", outputs=outputs,
                       detail=f"spec-kit set up spec-driven development for {integration}: "
                              f"{made} files in {SPECIFY_DIR}/ and its /speckit commands in "
                              f"{INTEGRATIONS[integration]}/.")


RUNNER = _Runner()
