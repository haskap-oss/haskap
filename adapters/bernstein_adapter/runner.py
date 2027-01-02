# adapters/bernstein_adapter/runner.py
# Purpose: How Haskap starts Bernstein (unmodified, its pinned release on its pinned
#   installation), and reads how it ended:
#   * "orchestrate", its whole orchestration (shim/haskap_bernstein_run.py): `bernstein run` on
#     the task's goal, a plan file ("plan: plan.yaml") or the project's bernstein.yaml, with any
#     option of its own ("options: --cells 2 --workflow governed"), going on from the last run
#     of the project with "resume: on"; its web page is the run's live preview;
#   * "terminal", its own commands typed by the person on that same project, which it keeps;
#   * "compete", "Builders compete" (below).
#   In the first two its processes hand the run's grant to one another, so what each may start
#   is decided in each (shim/haskap_bernstein_guard.py): its agents' wrappers as they are,
#   everything else without the grant and confined, a command shown to Haskap's safety check
#   first. Codex, whose repository skills Haskap covers, runs there in worktrees whose folders
#   are not known before: Haskap checks each call's skills instead (host_agents
#   ``rendered_skills``). goose and Aider run in a sandbox of their own, on the same worktrees
#   (_apart); goose reports to Bernstein's task server through a socket that leads there alone
#   (shim/haskap_bernstein_port.py), and Aider's commit is reported for it, as it runs no command
#   (shim/haskap_bernstein_report.py). Its --auto-pr is kept from Bernstein, which has no account
#   here: Haskap shows the person the pull request at the end and opens it on their yes
#   (shim/haskap_bernstein_pull.py, pull_request.py). Linux only so far.
#   For "Builders compete" the program is
#   shim/haskap_bernstein_compete.py, which drives Bernstein's documented best-of-N API (how
#   many agents attempt, for how long, and whether to review, from the task's own
#   "attempts: N", "timeout: 60m" and "review: on|off" lines; two attempts of half an hour and a
#   review by default); the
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

import dataclasses
import json
import os
import re
import shlex
import sys
from pathlib import Path

from adapters._shared import grant_env, host_agents, project_home
from adapters._shared.jail_path import git_folder, jail_path
from adapters.bernstein_adapter import kept_by_project, pull_request
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored, plain_copy

HERE = Path(__file__).resolve().parent
# How many agents attempt the task, unless the task's "attempts: N" line asks for more (each is a
# full agent run in its own worktree; the run's spending limit and request bound gate its cost).
ATTEMPTS = 2
# How long one attempt, and the test command on it, may take before Bernstein stops it, unless
# the task's "timeout:" line says.
ATTEMPT_TIMEOUT = 1800
# How long its whole orchestration may take, unless the task's "timeout:" line says.
WAIT = 28800
PORT = 8052
_TIME = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|m|h|)$")
# What of `bernstein run`'s options Haskap decides, and why.
REFUSED = {
    "--cli": "Haskap gives it its agent (an \"agent:\" line names one)",
    "--model": "every agent uses the run's model", "--port": "its port is fixed in the sandbox",
    "--container": "its agents run in Haskap's sandbox, where no container starts",
    "--container-image": "its agents run in Haskap's sandbox, where no container starts",
    "--two-phase-sandbox": "its agents run in Haskap's sandbox, where no container starts",
    "--sandbox": "its agents run in Haskap's sandbox (git worktrees in it)",
    "--allow-paid": "its agents run in Haskap's sandbox (git worktrees in it)",
    "--wait": "the run ends when Bernstein has (a \"timeout:\" line says how long it may take)",
    "--quiet": "the run ends when Bernstein has",
    "--remote": "its task server is reached in the sandbox alone",
}


# Returns: The seconds ``value`` ("90m", "2h", "600") says.
# Errors: ValueError for anything else, or no time at all.
def seconds_of(value: str) -> int:
    m = _TIME.match(value.strip().lower())
    n = int(float(m.group(1)) * {"h": 3600, "m": 60}.get(m.group(2), 1)) if m else 0
    if n < 1:
        raise ValueError(f"timeout: is a time like 90m or 2h, not {value.strip()!r}")
    return n


# Returns: (the task without its leading settings, how many attempts, whether to review "on"/
#   "off", the seconds one attempt may take) from the task's first lines "attempts: N",
#   "review: on|off" and "timeout: 60m", in any order.
# Errors: ValueError for a bad number or value.
def settings_of(text: str) -> tuple[str, int, str, int]:
    lines = text.splitlines()
    attempts, review, limit = ATTEMPTS, "on", ATTEMPT_TIMEOUT
    while lines:
        first = lines[0].strip().lower()
        if first.startswith("attempts:"):
            try:
                attempts = int(first.split(":", 1)[1])
            except ValueError:
                raise ValueError("the task's attempts line must give a number") from None
            if attempts < 1:
                raise ValueError("attempts must be 1 or more")
        elif first.startswith("review:"):
            review = first.split(":", 1)[1].strip()
            if review not in ("on", "off"):
                raise ValueError("review: is on or off")
        elif first.startswith("timeout:"):
            limit = seconds_of(first.split(":", 1)[1])
        else:
            break
        lines = lines[1:]
    return "\n".join(lines).strip(), attempts, review, limit


# Returns: {"goal", "plan" (a file of the project), "options" (`bernstein run`'s own),
#   "resume", "must" (the task's own line asks for that), "first" (the terminal's first command), "wait" (the seconds it may
#   take), "auto_pr" (whether a pull request is asked for)} from an "orchestrate" or terminal task.
# Errors: ValueError for an option Haskap decides (REFUSED), or a bad value.
def orchestra_of(text: str, terminal: bool = False) -> dict:
    out = {"goal": "", "plan": "", "options": [], "resume": terminal, "must": False, "first": "",
           "wait": WAIT, "auto_pr": False}
    lines = text.strip().splitlines()
    while lines:
        key, sep, value = lines[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if sep and key == "agent":      # Read by host_agents.named_agent.
            lines = lines[1:]
            continue
        if not sep or key not in ("plan", "options", "resume",
                                  "command" if terminal else "timeout"):
            break
        if key == "resume":
            if value.lower() not in ("on", "off", "yes", "no"):
                raise ValueError("resume: is on or off")
            out["resume"] = out["must"] = value.lower() in ("on", "yes")
        elif key == "options":
            out["options"] += shlex.split(value)
        elif key == "timeout":
            out["wait"] = seconds_of(value)
        else:
            out["first" if key == "command" else key] = value
        lines = lines[1:]
    for word in out["options"]:
        name = "--" + word[5:] if word.startswith("--no-") else word
        why = REFUSED.get(name.split("=", 1)[0])
        if why:
            raise ValueError(f"options: {word.split('=', 1)[0]} is not given here: {why}")
    # (Haskap opens it at the end, on the person's yes: shim/haskap_bernstein_pull.py.)
    out["auto_pr"] = "--auto-pr" in out["options"]
    out["options"] = [x for x in out["options"] if x != "--auto-pr"]
    out["goal"] = "\n".join(lines).strip()
    if terminal and out["goal"]:
        raise ValueError("Bernstein's terminal takes no task: you type its commands there (a line "
                         "\"command: run --goal '...'\" gives the first one)")
    return out


# Returns: The worktree attempt ``n`` (from 1) works in: the compete program's
#   (shim/haskap_bernstein_compete.py) --work folder's attempt-<n>.
def attempt_dir(ctx, n: int) -> Path:
    return ctx.scratch / "compete" / f"attempt-{n}"


# Copies the skills of the project in working copy ``ws`` into folder ``to``, not those of a folder outside it that a
#   link the project carries leads to: its jail reads what is there.
def project_skills(ws: Path, to: Path) -> None:
    top = Path(ws).resolve()
    for at in (top / ".agents/skills", top / ".codex/skills"):
        real = at.resolve()
        if real.is_dir() and real.is_relative_to(top):
            plain_copy.copy_tree(top, to, rel=real.relative_to(top).as_posix(), over=True)


class _Runner:

    # Returns: The launch of the compete program with the host agent that serves this
    #   connection made ready, first on its PATH.
    # Errors: ValueError without a task, or when no host agent serves the connection.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if ctx.entry_point.id != "compete":
            return self._orchestra(ctx, task)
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
        body, attempts, review, limit = settings_of(Path(task).read_text(encoding="utf-8"))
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
                "--attempt-timeout", str(limit)]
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
                          # (Its task server, for its agents alone here.)
                          preview_exclude=(PORT,),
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

    # Returns: The launch of its whole orchestration on ``task`` (its entry points "orchestrate"
    #   and "terminal"), with its agent, or the two its "agent:" line names, ready in the first
    #   folder of its PATH.
    # Errors: ValueError off Linux, for a task or an agent it cannot run.
    def _orchestra(self, ctx, task):
        from adapters._shared import agent_project
        from harness.entries import install

        if not sys.platform.startswith("linux"):
            raise ValueError("Bernstein's whole orchestration runs on Linux only so far: "
                             "Builders compete runs here")
        screen = ctx.entry_point.id == "terminal"
        text = ""
        if task is not None:
            task = agent_project.orchestrator_task(task, ctx.scratch)
            text = Path(task).read_text(encoding="utf-8")
        asked = orchestra_of(text, screen)
        if asked["plan"] and not (ctx.workspace / asked["plan"]).is_file():
            raise ValueError(f"there is no plan {asked['plan']!r} in the working copy")
        if not (screen or asked["goal"] or asked["plan"]
                or (ctx.workspace / "bernstein.yaml").is_file()):
            raise ValueError("Bernstein needs a goal, a plan (\"plan: plan.yaml\") or a "
                             "bernstein.yaml in the working copy")
        # (In its terminal it may be typed, by the person alone.)
        pull = {} if not ctx.asks or ctx.compute == "machine" or not (screen or asked["auto_pr"]) else {
            pull_request.PASS_ENV: pull_request.allow(ctx.scratch / "senders")}
        if asked["auto_pr"] and not pull:
            raise ValueError("options: --auto-pr is not given here: " + (
                "the pull request is opened on this computer, from a run on this computer"
                if ctx.compute == "machine" else "nobody can be asked about the pull request in this run"))
        agents = ctx.entry.manifest.agents
        hosts = tuple(dict.fromkeys(host_agents.choose(ctx, agents, i) for i in (0, 1)))
        if hosts == ("aider",) and not (screen or asked["plan"]
                                        or (ctx.workspace / "bernstein.yaml").is_file()):
            raise ValueError("Aider runs no commands, so it cannot split a goal into Bernstein's "
                             "tasks: give it a plan (\"plan: plan.yaml\")")
        bound = host_agents.meter_bound(ctx, [(h, ctx.connection) for h in hosts])
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        kept, again = project_home.turn(ctx, project_home.folder(ctx, kept_by_project.TURNS), kept_by_project.KIND,
                                        resume=asked["resume"], must=asked["must"])
        bin_dir, project = ctx.scratch / "bin", anchored.folder(kept, kept_by_project.COPY)
        hosted = []
        for h in hosts:
            more = dict(host_agents.metered(h, bound))
            if h == "codex":
                more.update(rendered_skills=".codex/skills", workdirs=(project,))
            elif h == "claude-code":
                # (Its orchestrator names models of its own for some of its work.)
                more["pin_model"] = bare
            hosted.append(host_agents.prepare(ctx, h, bin_dir, **more,
                                              own_jail=h in host_agents.OWN_JAIL_HOSTS))
            if h == "aider":
                # (It works in a worktree of Bernstein's copy, a repository whatever the working
                # copy is, and its commit there is its report.)
                hosted[-1] = dataclasses.replace(
                    hosted[-1], flags=tuple(f for f in hosted[-1].flags if f != "--no-git"))
                # (Which Haskap makes of it: Aider runs no command to report with.)
                started = (bin_dir / "aider").read_text(encoding="utf-8")
                assert started.count("\nexec ") == 1
                host_agents.safe_write_program(bin_dir / "aider", started.replace(
                    "\nexec ", f"\nexec /usr/bin/python3 -I "
                    f"{shlex.quote(str(HERE / 'shim' / 'haskap_bernstein_report.py'))} {PORT} "))
        first = hosted[0]
        # goose and Aider each run in a jail of their own, on the same worktrees; the others in
        # this one.
        apart = [h for h in hosted if h.host in host_agents.OWN_JAIL_HOSTS]
        inside = [h for h in hosted if h not in apart]
        if first.host == "opencode":
            from adapters.opencode_adapter import runner as opencode

            bare = f"{opencode.PROVIDER}/{bare}"
        python = install.venv_python(ctx.install_dir / "venv")
        # Its own command line, which its agents report with (`bernstein task complete`).
        cli = "\n".join((
            "#!/bin/sh", "# Written by Haskap for this run (adapters/bernstein_adapter/runner.py).",
            f'exec {shlex.quote(str(python))} -m bernstein "$@"', ""))
        host_agents.safe_write_program(bin_dir / "bernstein", cli)
        shared = HERE.parent / "_shared" / "injail"
        goal = ctx.scratch / "goal.md"
        goal.write_text(asked["goal"] + "\n", encoding="utf-8")
        argv = [str(python), "-m", "haskap_bernstein_run", "--task", str(goal),
                "--workspace", str(ctx.workspace), "--project", str(project),
                "--work", str(ctx.scratch / "orchestra"), "--out", str(ctx.outputs_dir),
                # (Two agents: Bernstein gives each task to one, as its own routing does.)
                "--agent", first.command if len(hosted) == 1 else "auto", "--model", bare,
                "--wait", str(asked["wait"]), f"--options={shlex.join(asked['options'])}",
                f"--plan={asked['plan']}", f"--first={asked['first']}",
                *(("--resume",) if again else ()),
                *(("--skills", str(ctx.scratch / "project-skills")) if "codex" in hosts else ()),
                *(("--terminal",) if screen else ()),
                *(("--auto-pr",) if asked["auto_pr"] else ())]
        # Where an agent in a jail of its own reaches the task server.
        port = ctx.scratch / "task-port"
        if apart:
            port.mkdir(exist_ok=True)
            argv += ["--share", str(port)]
        if bound:
            from harness.entries import meter_service

            argv += ["--meter", meter_service.SOCKET_INSIDE,
                     *(x for h in hosted for x in ("--agent-program", str(h.binary)))]
        orchestrator_env: dict = {}
        for h in inside:
            orchestrator_env.update(h.orchestrator_env)
        env = {
            **orchestrator_env,
            **grant_env.kept(*host_agents.orchestrator_grant_env(ctx), pull_request.PASS_ENV), **pull,
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "xterm-256color" if screen else "dumb",
            **({"COLORTERM": "truecolor"} if screen else {"NO_COLOR": "1"}),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(HERE / "shim"),
            "PATH": jail_path(bin_dir, python.parent),
            "HASKAP_INJAIL": str(shared), "HASKAP_BERNSTEIN_AGENTS": str(bin_dir),
            "OTEL_SDK_DISABLED": "true", "DO_NOT_TRACK": "1", "BERNSTEIN_TELEMETRY": "0",
            # Its server is reached in this sandbox alone, by its agents and by you (its page).
            "BERNSTEIN_AUTH_DISABLED": "1",
            # What its terminal's own `run` starts with.
            **({"BERNSTEIN_ADAPTER": first.command, "BERNSTEIN_MODEL": bare}
               if len(hosted) == 1 else {}),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        interpreter = install.interpreter_root(ctx.install_dir)
        # Where Haskap writes each Codex call's checked skills.
        skills = ctx.scratch / "offered-skills" if "codex" in hosts else None
        if skills is not None:
            skills.mkdir(exist_ok=True)
            # The project's own skills, which its jail covers in the working copy: put where each
            # call's are checked.
            project_skills(ctx.workspace, ctx.scratch / "project-skills")
        base = (ctx.install_dir, HERE / "shim", *((interpreter,) if interpreter else ()))
        ro = (*base, shared, *(p for h in inside for p in h.ro))
        rw = (ctx.workspace, ctx.outputs_dir, ctx.scratch, kept,
              *(p for h in inside for p in h.rw))
        plan = LaunchPlan(
            argv=tuple(argv), env=env, chdir=ctx.scratch, ro=tuple(dict.fromkeys(ro)),
            rw=tuple(dict.fromkeys(rw)),
            # (Its copy's skill folders stay as they are: each Codex call's are checked first.)
            hidden=tuple(p for h in inside for p in h.hidden if project not in p.parents),
            sealed=(*(p for h in inside for p in h.sealed), bin_dir,
                    *((skills,) if skills is not None else ())),
            offered_skills=host_agents.offered_skills(inside, skills), hosted=host_agents.in_jail(inside),
            login_shell=next((h.login_shell for h in inside if h.login_shell), None),
            agent_jails=tuple(self._apart(ctx, h, project, port, base, cli) for h in apart),
            meter_bound=bound, meter_grace_s=host_agents.METER_GRACE if bound else 0,
            model_names={k: v for h in hosted for k, v in h.model_names.items()},
            gemini_client=any(h.gemini_client for h in hosted),
            plan_rehosted=any(h.rehosted for h in hosted),
            exec_check_marked=any(h.exec_check_marked for h in inside),
            hosts=tuple(dict.fromkeys(x for h in hosted for x in h.hosts)),
            http_hosts=tuple(dict.fromkeys(x for h in hosted for x in h.http_hosts)))
        if not screen:
            return plan
        from adapters._shared import terminal

        return dataclasses.replace(plan, argv=terminal.command(ctx, plan.argv, "Bernstein"))

    # Returns: The jail of its own agent ``h`` (goose or Aider) works in: its adapter's places and
    #   Bernstein's copy of the project with its worktrees. goose, which runs commands, also has
    #   Bernstein's command line (``cli``, with ``base`` it runs from) on its PATH and its task
    #   server on its port, to report with (shim/haskap_bernstein_port.py). Aider runs no command of
    #   its model's: its commit is its report (shim/haskap_bernstein_report.py).
    def _apart(self, ctx, h, project: Path, port: Path, base: tuple, cli: str):
        jail = host_agents.agent_jail(h, ctx.connection, rw=(project,))
        if h.host != "goose":
            return jail
        tools = port.with_name("task-tools")
        tools.mkdir(exist_ok=True)
        host_agents.safe_write_program(tools / "bernstein", cli)
        return dataclasses.replace(
            jail, ro=(*jail.ro, *base, port, tools),
            env={**jail.env, "PATH": f"{tools}{os.pathsep}{jail.env.get('PATH', '/usr/bin:/bin')}"},
            prefix=("/usr/bin/python3", "-I", str(HERE / "shim" / "haskap_bernstein_port.py"),
                    str(port), str(PORT), *jail.prefix))

    # Returns: How its whole orchestration ended: completed when a task of it was done (each one
    #   that was not is named), or its terminal was left.
    def _orchestrated(self, ctx, returncode, outputs, problems):
        record = _record(ctx.outputs_dir / "orchestration.json")
        rows, files = record.get("tasks") or [], record.get("files") or []
        done = [t for t in rows if t.get("status") in ("done", "closed")]
        # (Bernstein's own word is that they are done: shim/haskap_bernstein_unmerged.py.)
        apart, part, undone = ([t for t in done if t.get("merged", True) == x] for x in (False, "part", "undone"))
        done = [t for t in done if t.get("merged", True) is True]
        more = "".join(f" {x}" for x in record.get("told") or []) + host_agents.not_given_said(ctx.scratch)
        left = [str(t.get("title")) for t in rows if t not in (*done, *apart, *part, *undone)]
        said = (f"{len(done)} of {len(rows)} tasks done, {len(files)} file(s) changed"
                + (f"; done, but not in your project: {', '.join(str(t.get('title')) for t in apart[:10])}" if apart else "")
                + (f"; done, but only in part in your project: {', '.join(str(t.get('title')) for t in part[:10])}" if part else "")
                + (f"; taken back: {', '.join(str(t.get('title')) for t in undone[:10])}" if undone else "")
                + (f"; not done: {', '.join(left[:10])}" if left else ""))
        if returncode == 0 and not problems:
            project_home.completed(ctx)
            if ctx.entry_point.id == "terminal":
                said = (f"its terminal was closed: {len(record.get('commands') or [])} "
                        f"command(s), {len(files)} file(s) changed")
            asked = record.get("pull_request") or {}
            if asked:
                said += ("; the pull request is open: " if asked.get("sent") else "; no pull request: ") \
                    + str(asked.get("text"))
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Bernstein: {said.rstrip('.')}." + more)
        why = record.get("why") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Bernstein ({said}): {why}." + more)

    # Returns: Completed when the winning attempt's change is in the workspace; failed with
    #   Bernstein's own reason otherwise (no attempt changed anything, none passed the tests).
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id != "compete":
            return self._orchestrated(ctx, returncode, outputs, problems)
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

    def ended(self, ctx):
        project_home.ended(ctx)


# Returns: The compete record at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()

# What its Setup shows of what it keeps, by project.
_SHOWN = project_home.Shown(kept_by_project.TURNS, "projects", (f"{kept_by_project.COPY}/.sdd/runtime/retrospective.md",))
home_listing, home_items, home_item_text, home_forget = _SHOWN.listing, _SHOWN.items, _SHOWN.text, _SHOWN.forget
