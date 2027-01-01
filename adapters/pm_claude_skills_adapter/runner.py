# adapters/pm_claude_skills_adapter/runner.py
# Purpose: How Haskap starts PM Claude Skills' own server for the person (entry point "library": its
#   `serve` command): its playground of every skill, its API (/v1) and its review sessions
#   (/session/<id>), open in the run's live preview until the person presses Done. Your own skills
#   in private-skills/<name>/SKILL.md of the working copy are served beside its own, read again
#   each minute; "Edit files" writes them. Its options go on a "pm-skills:" line
#   ("pm-skills: --private my-skills", "pm-skills: --bundle pm-skills-offline-84.tar.gz"). Its
#   review sessions are kept for the next time. No model of Haskap's: its playground asks a model
#   from the person's browser, with the key they type there or an Ollama of their own, as upstream
#   has it. And the schedules its command-line tool sets, for its Setup and for Haskap to start
#   (schedules.py). Its other entry points run on a host agent, not here.
# Used by: harness.entries.run (loaded from this file as RUNNER), harness.entries.setup and
#   harness.entries.schedules (home_*); tests/entries/test_pm_claude_skills.py.

from __future__ import annotations

import contextlib
import dataclasses
from pathlib import Path

from adapters._shared import page, scanner

# Its server's usual port.
PORT = 8080
# What Haskap sets for the run.
REFUSED = ("--port",)
# What the person may edit as text beside its playground.
EDIT = ("*.md",)
SHIM = Path(__file__).resolve().parent / "shim"
# The folder its runs keep, in the home Haskap keeps for it (manifest pack.keeps).
KEPT = ".config/pm-skills"


class _Runner:

    # Returns: The launch of its server, its page in front of it.
    # Errors: ValueError off Linux, or for an option Haskap sets.
    def prepare(self, ctx):
        from harness.entries import homes

        port = page.free(PORT)
        source = ctx.entry.source_dir.resolve()
        kept = homes.home(ctx.entry.id).resolve() / KEPT
        kept.mkdir(parents=True, exist_ok=True)
        env = page.own_env(ctx, PM_SKILLS_SOURCE=str(source), PM_SKILLS_DIR=str(source / "skills"),
                           PM_SKILLS_HOME=str(kept),
                           PM_SESSION_LEDGER=str(kept / "session-ledger.md"))
        argv = [ctx.scratch / "tools" / "node", SHIM / "pm_claude_skills.mjs", "serve",
                "--port", page.behind(port), *scanner.task_options(ctx, "pm-skills", REFUSED)]
        plan = page.plan(ctx, page.command(ctx, argv, port=port, name="PM Claude Skills", edit=EDIT),
                         env, ro=(source, SHIM), hidden=(page.behind(port),))
        return dataclasses.replace(plan, rw=(*plan.rw, kept))

    # Returns: Complete when the person pressed Done.
    def interpret(self, ctx, returncode, outputs, problems):
        return page.interpret(returncode, outputs, problems, "PM Claude Skills")

    def ended(self, ctx):
        page.ended(ctx)


RUNNER = _Runner()


# Returns: What its home holds, for its Setup (harness.entries.setup): what you told it of yourself
#   and its schedules.
def home_listing(home: Path) -> dict:
    kept = Path(home) / KEPT
    return {"memory": sorted(p.relative_to(home).as_posix() for p in kept.glob("*.md")
                             if p.is_file() and not p.is_symlink())[:200],
            "schedules": home_jobs(home)}


# Returns: Its schedules, for its Setup's list (harness.entries.schedules.jobs_view).
def home_jobs(home: Path) -> list[dict]:
    from adapters.pm_claude_skills_adapter import schedules

    return schedules.jobs(Path(home))


# Turns one of its schedules off or on (harness.entries.schedules.turn_job); ``seen``: what the person was shown of it.
def home_turn_job(home: Path, job_id: str, on: bool, seen: str = "") -> str:
    from adapters.pm_claude_skills_adapter import schedules

    return schedules.turn(Path(home), job_id, on, seen)


# Notes that one of its schedules was started as run ``run_id`` (harness.entries.schedules).
def home_job_started(home: Path, job_id: str, run_id: str) -> None:
    from adapters.pm_claude_skills_adapter import schedules

    # (Taken away since: nothing to note.)
    with contextlib.suppress(ValueError):
        schedules.started(Path(home), job_id, run_id)
