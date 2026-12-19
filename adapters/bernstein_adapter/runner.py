# adapters/bernstein_adapter/runner.py
# Purpose: How Haskap starts Bernstein (unmodified, its pinned release on its pinned
#   installation) for "Builders compete", and reads how it ended. The program is
#   shim/haskap_bernstein_compete.py, which drives Bernstein's documented best-of-N API (how
#   many agents attempt, and whether to review, from the task's own "attempts: N" and
#   "review: on|off" lines; two attempts and a review by default); the
#   agents it starts are Haskap's pinned host agents, run by name from PATH through wrappers
#   that give each the controls its own adapter gives it (adapters/_shared/host_agents.py):
#   Claude Code on the Claude plan (its own sign-in, through the allow-list gate), Codex on
#   the ChatGPT plan (relayed by Haskap's proxy), and on any other connection whichever
#   speaks the run's model's protocol, through Haskap's proxy on the run's grant. What the
#   program starts itself on its agents' work (the person's test command, git, Bernstein's
#   task server) runs through Haskap's tool shell, in a Landlock domain of its own and without
#   the grant (HASKAP_CLIENT_ONLY: host_agents.orchestrator_commands_env). Bernstein's
#   own telemetry, update checks and network policy have nothing to reach: its jail's only
#   way out is the run's.
#   On Windows its agents' wrappers are programs it finds on its PATH as any other
#   (host_agents: <command>.exe), the test command runs in BusyBox's sh (--sh), git is this
#   PC's (in its jail's PATH), and the grant reaches its agents through the environment it
#   gives them (its shim lets the grant's variable through Bernstein's allow-list there), as no
#   process of its jail can read another's start environment there (its own process is closed to
#   them: injail/confine.protect_process, and so is each of its workers holding the grant, still
#   observable to it: shim/sitecustomize.py).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import sys
from pathlib import Path

from adapters._shared import host_agents
from adapters._shared.jail_path import git_folder, jail_path
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# How many agents attempt the task, unless the task's "attempts: N" line asks for more, up to
# MAX_ATTEMPTS. Each attempt is a full agent run in its own worktree, so this bounds the work on
# this computer; the run's spending limit and request bound gate its cost either way.
ATTEMPTS = 2
MAX_ATTEMPTS = 8
# How long one attempt may take before Bernstein stops it.
ATTEMPT_TIMEOUT = 1800


# Returns: (the task without its leading settings, how many attempts, whether to review "on"/
#   "off") from the task's first lines "attempts: N" and "review: on|off", in any order.
# Errors: ValueError for a bad number or value.
def settings_of(text: str) -> tuple[str, int, str]:
    lines = text.splitlines()
    attempts, review = ATTEMPTS, "on"
    while lines:
        first = lines[0].strip().lower()
        if first.startswith("attempts:"):
            try:
                attempts = int(first.split(":", 1)[1])
            except ValueError:
                raise ValueError("the task's attempts line must give a number") from None
            if not 1 <= attempts <= MAX_ATTEMPTS:
                raise ValueError(f"attempts must be between 1 and {MAX_ATTEMPTS}")
        elif first.startswith("review:"):
            review = first.split(":", 1)[1].strip()
            if review not in ("on", "off"):
                raise ValueError("review: is on or off")
        else:
            break
        lines = lines[1:]
    return "\n".join(lines).strip(), attempts, review


# Returns: The worktree attempt ``n`` (from 1) works in: the compete program's
#   (shim/haskap_bernstein_compete.py) --work folder's attempt-<n>.
def attempt_dir(ctx, n: int) -> Path:
    return ctx.scratch / "compete" / f"attempt-{n}"


class _Runner:

    # Returns: The launch of the compete program with the host agent that serves this
    #   connection made ready, first on its PATH.
    # Errors: ValueError without a task, or when no host agent serves the connection.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Bernstein needs a task")
        if not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("the task is empty")
        # (Its agents' trust lines, `codex: --trust-project` and the like, are Haskap's to read
        # for each session's own folder, never their prompt: the task without them.)
        from adapters._shared import agent_project

        task = agent_project.orchestrator_task(task, ctx.scratch)
        # The task's own "attempts:" and "review:" lines (read after its trust lines are taken
        # off), then the task without them, so its agents never see the settings.
        body, attempts, review = settings_of(Path(task).read_text(encoding="utf-8"))
        if not body:
            raise ValueError("the task is empty")
        Path(task).write_text(body + "\n", encoding="utf-8")
        host = host_agents.choose(ctx, ctx.entry.manifest.agents)
        # The person's limit of model requests on the whole run, where its agents' requests pass
        # no proxy: its agents report to Haskap's meter, and its program ends them at it
        # (Bernstein's own turn limit of each stays).
        bound = host_agents.meter_bound(ctx, [(host, ctx.connection)])
        # goose and Aider run in a jail of their own, where their every command is checked at
        # exec (their manifests' execve-audit); Bernstein's jail then holds no grant, and its
        # `goose` or `aider` only asks Haskap to start it there.
        apart = host in host_agents.OWN_JAIL_HOSTS
        # Each attempt's agent works in its own worktree (and its reviewer after it).
        hosted = host_agents.prepare(
            ctx, host, ctx.scratch / "bin", own_jail=apart, **host_agents.metered(host, bound),
            **({"workdirs": tuple(attempt_dir(ctx, n) for n in range(1, attempts + 1))}
               if host == "codex" else {}))
        inside = () if apart else (hosted,)
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        if host == "opencode":
            # Bernstein's OpenCode adapter takes a model qualified by its provider (its
            # opencode.py refuses a bare one it finds in no configuration of its own): the
            # run's, as Haskap's OpenCode configuration names it (its wrapper gives that model
            # whatever the orchestrator asks).
            from adapters.opencode_adapter import runner as opencode

            bare = f"{opencode.PROVIDER}/{bare}"
        argv = [str(python), "-m", "haskap_bernstein_compete", "--task", str(task),
                "--workspace", str(ctx.workspace), "--work", str(attempt_dir(ctx, 1).parent),
                "--out", str(ctx.outputs_dir), "--agent", hosted.command, "--model", bare,
                "--attempts", str(attempts), "--review", review,
                "--attempt-timeout", str(ATTEMPT_TIMEOUT)]
        tests = ctx.inputs.get("tests")
        if tests is not None:
            argv += ["--tests", str(tests)]
        windows = sys.platform == "win32"
        sh = ()
        if windows:
            # (Its test command's shell: BusyBox's sh, which Windows has in place of /bin/sh.)
            from harness.runtime import toolchains

            busybox = toolchains.busybox()
            if busybox is None:
                raise ValueError("Bernstein runs its test command on Windows in BusyBox's sh, "
                                 "which is not installed yet: .\\setup.ps1 install busybox")
            argv += ["--sh", str(busybox)]
            sh = (busybox.parent,)
        if bound:
            from harness.entries import meter_service

            argv += ["--meter", meter_service.SOCKET_INSIDE,
                     "--agent-program", str(hosted.binary)]
        shared = HERE.parent / "_shared" / "injail"
        env = {
            # The grant token its agents' wrappers read (never written into them), and kept out
            # of what its program starts through Haskap's tool shell: the person's test
            # command, git, Bernstein's task server (shim: confined).
            **(hosted.orchestrator_env if inside else {}),
            **host_agents.orchestrator_commands_env(ctx),
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "PYTHONPATH": str(HERE / "shim"),
            "PATH": jail_path(hosted.bin_dir, python.parent, git=windows),
            "HASKAP_INJAIL": str(shared),
            # Nothing of Bernstein's reaches out: its telemetry off (DO_NOT_TRACK and its own
            # switch), no OpenTelemetry export, and its update check is opt-in (unset).
            "OTEL_SDK_DISABLED": "true", "DO_NOT_TRACK": "1", "BERNSTEIN_TELEMETRY": "0",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        interpreter = install.interpreter_root(ctx.install_dir)
        # The task and test command files, read-only.
        shared_ro = (Path(task), *((Path(tests),) if tests is not None else ()))
        ro = [*shared_ro, ctx.install_dir, HERE / "shim", shared,
              *(p for h in inside for p in h.ro), *((interpreter,) if interpreter else ()),
              # (On Windows BusyBox's folder and this PC's git's: elsewhere both are the system's.)
              *sh, *(git_folder() if windows else ())]
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch,
              *(p for h in inside for p in h.rw if p not in (ctx.workspace, ctx.outputs_dir))]
        # Its goose's own jail: its adapter's places, the task, and the attempts' worktrees and
        # the working copy whose repository they share, writable.
        jails = (host_agents.agent_jail(hosted, ctx.connection, ro=shared_ro,
                                        rw=(ctx.workspace, attempt_dir(ctx, 1).parent)),) \
            if apart else ()
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          # Its agents' wrappers are read-only to it and to them, so no
                          # session can replace the next one's controls.
                          hidden=tuple(p for h in inside for p in h.hidden),
                          sealed=(*(p for h in inside for p in h.sealed), hosted.bin_dir),
                          # A hosted Copilot CLI's sealed session homes and plugin copies,
                          # written by Haskap (host_agents.offered_skills).
                          offered_skills=host_agents.offered_skills(inside),
                          # Its agent when it runs in this jail, whose manifest's Windows needs
                          # the jail is given (a hosted Copilot CLI's pipes by their names).
                          hosted=host_agents.in_jail(inside),
                          # Its Codex agents' login shell: Haskap's confined shell, so no
                          # command an agent runs can read a start environment through /proc.
                          login_shell=next((h.login_shell for h in inside), None),
                          agent_jails=jails, meter_bound=bound,
                          meter_grace_s=host_agents.METER_GRACE if bound else 0,
                          # Its agent's names for the run's model, and whether it speaks
                          # Gemini's API (a hosted Gemini CLI).
                          model_names=dict(hosted.model_names),
                          gemini_client=hosted.gemini_client,
                          plan_rehosted=hosted.rehosted,
                          # A hosted Claude Code's project MCP servers: their programs
                          # checked at exec (host_agents, injail/checked_server.py).
                          exec_check_marked=any(h.exec_check_marked for h in inside),
                          # A hosted Claude Code's project MCP servers' hosts (Hosted.hosts).
                          hosts=tuple(dict.fromkeys(x for h in inside for x in h.hosts)),
                          http_hosts=tuple(dict.fromkeys(x for h in inside for x in h.http_hosts)))

    # Returns: Completed when the winning attempt's change is in the workspace; failed with
    #   Bernstein's own reason otherwise (no attempt changed anything, none passed the tests).
    def interpret(self, ctx, returncode, outputs, problems):
        record = _record(ctx.outputs_dir / "compete.json")
        cands = record.get("candidates") or []
        said = (f"{len(cands)} attempts" + (", tests " + ", ".join(
            "passed" if c.get("tests_passing") else "failed" for c in cands)
            if record.get("tests") else ""))
        if returncode == 0 and not problems:
            # (And what of the project's own configuration its agents were not given.)
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Bernstein chose attempt {record.get('winner')} of {said}."
                                  + host_agents.not_given_said(ctx.scratch))
        why = record.get("why") or record.get("error") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Bernstein ({said}): {why}."
                              + host_agents.not_given_said(ctx.scratch))


# Returns: The compete record at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()
