# adapters/ralph_orchestrator_adapter/runner.py
# Purpose: How Haskap starts Ralph Orchestrator (unmodified, its project's own pinned release
#   build) for "Review this change", and reads how it ended. Everything Ralph does is set
#   through its documented configuration (docs/guide/configuration.md, backends.md): a hat
#   collection of several reviewer hats, each reviewing the change on its own from a lens of
#   its own and handing off through `ralph emit`, then a coordinator hat that weighs their
#   verdicts into one report and verdict. Each hat names its backend ("claude", "codex",
#   "opencode", "pi", "gemini", "copilot" or "roo", its documented per-hat backend with
#   arguments), which Ralph runs by name from PATH: Haskap's pinned Claude Code, Codex,
#   OpenCode, pi, Gemini CLI, GitHub Copilot CLI or Roo Code CLI (Roo Code CLI started only in
#   the review folder or the working copy, each covered so that no custom tool or MCP server
#   can be added there), through the wrappers that give each
#   the controls its own adapter gives it (adapters/_shared/host_agents.py). Ralph's own Claude flags
#   name settings sources (user, project, local), a list of disallowed tools and
#   --dangerously-skip-permissions; the wrapper drops those, so Claude Code's adapter's own
#   (no settings files; web search, web fetch and sub-agents off) are the ones that hold. The
#   hat's arguments give only the per-run model and turn limit.
#   Ralph's memories, tasks, built-in skills and parallel loops are on, as by its own
#   defaults; its lifecycle hooks and preflight are off, as by its own defaults too (no hook is
#   configured, and preflight runs only when asked); its update check (its only call home) is
#   turned off by its documented variable; its jail has no way out but the run's anyway.
#   On a run with a second connection (ctx.more; its manifest's models.max_connections),
#   the reviewers come from two model families: each connection's agent is the one that
#   serves it (host_agents.choose: the Claude plan's Claude Code, the ChatGPT plan's Codex),
#   made ready by its own adapter on that connection's own grant, both wrappers on the same
#   PATH; the coordinator and the first reviewer run on the run's own connection, the second
#   reviewer on the second's. Two connections served by the same agent are refused. Then
#   each agent runs in a jail of its own (harness.entries.agent_jails), with only its own
#   connection's grant and way out, the change and the working copy read-only and the review
#   folder; Ralph's own jail holds neither grant and has no way out, and its "claude" and
#   "codex" only ask Haskap to start the agent there.
#   The program is shim/haskap_ralph_review.py, which gives the reviewers the change (the
#   diff given, else the working copy's), starts `ralph run` and checks what it left.
#   "Build in milestones" (the build entry point) runs one of Ralph's own built-in hat
#   collections, unmodified (code-assist by default: a Planner, a test-first Builder, a
#   Fresh-Eyes Critic and a Finalizer over a task queue of milestones; or another a "hats:" task
#   line names, BUILD_HATS), every hat on the one connection's
#   agent, in the working copy (writable), by shim/haskap_ralph_build.py.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import dataclasses
import json
from collections import namedtuple
from collections.abc import Sequence
from pathlib import Path

from adapters._shared import host_agents
from harness.entries import meter_service
from harness.entries.contract import LaunchPlan, Outcome, request_bound

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_ralph_review.py"
# The lenses of the reviewers, in the order they review: (hat id, name, what it looks for).
LENSES = (
    ("correctness", "Correctness reviewer",
     ("correctness and regressions: does the change do what the task asks, and could it "
      "break what worked before (edge cases, error handling, callers, tests)?")),
    ("safety", "Safety reviewer",
     ("security and robustness: unsafe input handling, injection, secrets, permissions, "
      "data loss, resource use, and failure modes")),
)
# Iterations beyond one per hat Ralph may take (a hat that forgot to publish, retried).
SLACK = 2
# Seconds without output before Ralph stops an agent (its adapters' inactivity timeout).
INACTIVITY = 900
# The event that ends the loop, published by the coordinator.
COMPLETE = "review.complete"


# One hat of the review loop: its id, name and lens (none for the coordinator), and the
# host agent, model and connection kind it runs on. (A named tuple: Haskap loads this file
# as a module of its own name, which a dataclass cannot be defined in.)
Hat = namedtuple("Hat", "id title lens host model connection", defaults=("",))


# Returns: The reviewers (one per lens, given the hosts in turn) and the coordinator (on the
#   first host), from ``hosts``: (host agent, model[, connection kind]), in order of
#   preference.
def assign(hosts: Sequence[tuple[str, ...]]) -> tuple[list[Hat], Hat]:
    if not hosts:
        raise ValueError("no host agent to review with")
    reviewers = [Hat(i, title, lens, *hosts[n % len(hosts)])
                 for n, (i, title, lens) in enumerate(LENSES)]
    return reviewers, Hat("coordinator", "Review coordinator", "", *hosts[0])


# Returns: Ralph's per-hat backend for ``hat``: its backend by name and the per-run arguments
#   Ralph adds after its own (its model; for Claude Code, a turn limit). Everything else of
#   Claude Code's or Codex's controls is its wrapper's, which drops any of Ralph's own flags
#   that would replace one (adapters/_shared/host_agents.py, _OVERRIDES).
#   ``turns`` is the most model requests one turn of Claude Code may make (None: no limit).
def backend(hat: Hat, turns: int | None) -> dict:
    if hat.host == "claude-code":
        return {"type": "claude", "args": [
            "--model", hat.model, *(["--max-turns", str(turns)] if turns else [])]}
    if hat.host == "codex":
        return {"type": "codex", "args": ["-m", hat.model]}
    if hat.host == "opencode":
        # Its `opencode run` backend (crates/ralph-adapters cli_backend.rs): the model is its
        # adapter's own configuration's, the run's.
        return {"type": "opencode", "args": []}
    if hat.host == "pi":
        # Its pi backend (`pi -p --mode json --no-session`): the model is its adapter's own.
        return {"type": "pi", "args": []}
    if hat.host == "gemini-cli":
        # Its gemini backend (`gemini --yolo -p <prompt>`): the model and approvals are its
        # adapter's own (its wrapper drops --yolo for Haskap's approval mode).
        return {"type": "gemini", "args": []}
    if hat.host == "copilot-cli":
        # Its copilot backend (`copilot --allow-all-tools --output-format json -p <prompt>`):
        # the model, provider and settings are its adapter's own.
        return {"type": "copilot", "args": []}
    if hat.host == "roo-cli":
        # Its roo backend (`roo --print --ephemeral --prompt-file <file>`): the provider, model
        # and settings are its adapter's own (its wrapper drops --ephemeral for its adapter's
        # read-only settings, which keep nothing from one call to the next either).
        return {"type": "roo", "args": []}
    raise ValueError(f"no Ralph backend for {hat.host!r}")


# Returns: The reviewer hat's instructions.
def _review_text(hat: Hat, topic: str) -> str:
    return f"""## {hat.title.upper()}

You are one of several reviewers of one change, each reviewing it on their own. Your lens:
{hat.lens}.

1. Read the change in `change.diff` (described in the objective). Its paths are relative to
   the working copy in `working-copy/`, which is read-only: read any of it you need.
2. Do not change the working copy or any file outside `.ralph/review/`, and do not read the
   other reviewers' files there: your review must be your own.
3. Write your findings to `.ralph/review/{hat.id}.md`: for each, its severity (critical,
   major or minor), where (file:line), what is wrong, and a concrete fix; then your verdict
   and why.
4. Write the same as JSON to `.ralph/review/{hat.id}.json`:
   {{"verdict": "accept|revise|reject", "findings": [{{"severity": "critical|major|minor",
   "file": "path", "line": 12, "summary": "what is wrong, and the fix"}}]}}
   accept: nothing must change first. revise: problems that must be fixed first.
   reject: the change is wrong or harmful and should not be built on.
5. Publish: ralph emit "{topic}" "written"
"""


# Returns: The coordinator hat's instructions, naming each reviewer.
def _coordinate_text(reviewers: Sequence[Hat]) -> str:
    names = "\n".join(f"- `{r.id}` ({r.lens.split(':')[0]}; {r.host}, {r.model}): "
                      f"`.ralph/review/{r.id}.json` and `.ralph/review/{r.id}.md`"
                      for r in reviewers)
    return f"""## REVIEW COORDINATOR

Several reviewers have each reviewed the change in `change.diff` on their own:
{names}

Weigh their verdicts into one. Read every reviewer's files; where they disagree, or a finding
looks doubtful, check it against the change and the working copy (`working-copy/`, read-only).
- Keep a finding unless the change shows it is wrong; say why you drop one.
- Merge findings that are the same, naming every reviewer that raised it.
- The verdict: reject if a reviewer's reject stands; else revise if a critical or major
  finding stands; else accept. A reviewer with no files counts as missing, not as accepting.

Write `.ralph/review/report.md`: the verdict, a short summary, the findings by severity
(each with file:line and its reviewers), where the reviewers disagreed and how you decided,
and the reviewers.
Write `.ralph/review/verdict.json`:
{{"verdict": "accept|revise|reject", "summary": "two or three sentences",
"findings": [{{"severity": "critical|major|minor", "file": "path", "line": 12,
"summary": "what is wrong, and the fix", "reviewers": ["{reviewers[0].id}"]}}]}}
Then publish: ralph emit "{COMPLETE}" "verdict: <your verdict>"
"""


# Returns: Ralph's configuration for the review loop: reviewers in turn, each triggered by
#   the one before, then the coordinator; ``runtime`` its time limit in seconds.
def config(reviewers: Sequence[Hat], coordinator: Hat, runtime: int,
           turns: int | None) -> dict:
    hats: dict[str, dict] = {}
    trigger = "review.start"
    for r in reviewers:
        done = f"review.{r.id}.done"
        hats[f"reviewer_{r.id}"] = {
            "name": r.title, "description": f"Reviews the change for {r.lens.split(':')[0]}.",
            "triggers": [trigger], "publishes": [done], "default_publishes": done,
            "max_activations": 1, "backend": backend(r, turns),
            "instructions": _review_text(r, done)}
        trigger = done
    hats["coordinator"] = {
        "name": coordinator.title,
        "description": "Weighs the reviewers' verdicts into one report and verdict.",
        "triggers": [trigger], "publishes": [COMPLETE], "max_activations": 2,
        "backend": backend(coordinator, turns), "instructions": _coordinate_text(reviewers)}
    own = backend(coordinator, turns)
    return {
        "event_loop": {"prompt_file": "PROMPT.md", "completion_promise": COMPLETE,
                       "starting_event": "review.start",
                       "max_iterations": len(reviewers) + 1 + SLACK,
                       "max_runtime_seconds": runtime, "idle_timeout_secs": INACTIVITY},
        # Its own fallback hat (for an event no hat claims) runs on the coordinator's agent
        # with the same per-run arguments.
        "cli": {"backend": own["type"], "args": own["args"]},
        "adapters": {"default": {"timeout": INACTIVITY}},
        "core": {"scratchpad": {"enabled": False}, "guardrails": [
            ("This is a read-only review: never change the working copy, and write only "
             "under .ralph/review/."),
            ("Every finding names its evidence: a file:line of the change or the working "
             "copy, or a command's output.")]},
        # Its own defaults (docs/guide/configuration.md): memories, tasks, its built-in skills
        # and parallel loops on; no lifecycle hook configured; preflight only when asked.
        "memories": {"enabled": True},
        "tasks": {"enabled": True},
        "skills": {"enabled": True},
        "hooks": {"enabled": False},
        "features": {"parallel": True, "auto_merge": False, "preflight": {"enabled": False}},
        "hats": hats,
    }


# Returns: The plan the review program reads: each reviewer and the coordinator.
def plan_of(reviewers: Sequence[Hat], coordinator: Hat) -> dict:
    return {"reviewers": [r._asdict() for r in reviewers],
            "coordinator": coordinator._asdict()}


# The build: the most iterations of Ralph's loop (each one hat's turn), unless the task's
# first line says fewer ("iterations: N", 1 to BUILD_MAX_ITERATIONS).
BUILD_ITERATIONS = 12
BUILD_MAX_ITERATIONS = 40
BUILD_SHIM = HERE / "shim" / "haskap_ralph_build.py"


# Returns: (the task without its settings line, the iterations it asks for).
# Errors: ValueError for an iterations line out of range.
# Ralph's own built-in hat collections (presets/, embedded in its binary) that give every hat
# the one backend from the config (the run's wrapped agent): their hats name no backend of their
# own, so each runs on the run's model, as code-assist already does. "code-assist-multimodel"
# (a different model per hat) and "merge-loop" (its internal merge loop) are not among them: the
# first needs per-hat backends Haskap would have to wrap one by one (its own review entry point
# already does this for two connections), the second is not a build workflow.
BUILD_HATS = ("code-assist", "debug", "research", "autoresearch", "pdd-to-code-assist",
              "review", "wave-review", "hatless-baseline")


# Returns: (the task without its leading settings, how many iterations, the hat collection to
#   run as "builtin:<name>") from the task's first lines: "iterations: N" and "hats: <name>"
#   (one of BUILD_HATS, bare or as "builtin:<name>"), in any order.
# Errors: ValueError for a bad number, or a hat collection Haskap does not run on one connection.
def build_settings(text: str) -> tuple[str, int, str]:
    lines = text.splitlines()
    n, hats = BUILD_ITERATIONS, "builtin:code-assist"
    while lines:
        first = lines[0].strip()
        low = first.lower()
        if low.startswith("iterations:"):
            try:
                n = int(first.split(":", 1)[1])
            except ValueError:
                raise ValueError("the task's iterations line must give a number") from None
            if not 1 <= n <= BUILD_MAX_ITERATIONS:
                raise ValueError(f"iterations must be between 1 and {BUILD_MAX_ITERATIONS}")
        elif low.startswith("hats:"):
            name = first.split(":", 1)[1].strip().removeprefix("builtin:").strip()
            if name not in BUILD_HATS:
                raise ValueError(f"Ralph's build hat collections are {', '.join(BUILD_HATS)} "
                                 "(each on the run's model); a collection with a model of its "
                                 "own per hat, or one of your own, is not run this way")
            hats = f"builtin:{name}"
        else:
            break
        lines = lines[1:]
    return "\n".join(lines).strip(), n, hats


# Returns: Ralph's configuration for the build: its own code-assist hats come from its binary
#   (-H builtin:code-assist, unmodified); this gives only the backend every hat runs on
#   (``hat``'s: its model and turn limit), and the rest as by its own defaults: its task
#   queue, memories, built-in skills and parallel loops on, no lifecycle hook configured,
#   preflight only when asked.
def build_config(hat: Hat, runtime: int, turns: int | None) -> dict:
    own = backend(hat, turns)
    return {
        "event_loop": {"max_runtime_seconds": runtime, "idle_timeout_secs": INACTIVITY},
        "cli": {"backend": own["type"], "args": own["args"]},
        "adapters": {"default": {"timeout": INACTIVITY}},
        "memories": {"enabled": True},
        "tasks": {"enabled": True},
        "skills": {"enabled": True},
        "hooks": {"enabled": False},
        "features": {"parallel": True, "auto_merge": False, "preflight": {"enabled": False}},
    }


class _Runner:

    # Returns: The launch of the review or build program with the host agent that serves
    #   this connection made ready, first on its PATH, and Ralph's configuration written.
    # Errors: ValueError without a task, or when no host agent serves the connection.
    def prepare(self, ctx):
        if ctx.entry_point.id == "build":
            return self._build(ctx)
        from harness.entries import install

        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Ralph's review needs a task: what the change is for")
        if not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("the task is empty")
        # (Its agents' trust lines are Haskap's to read for each session's own folder, never
        # their prompt: the task without them.)
        from adapters._shared import agent_project

        task = agent_project.orchestrator_task(task, ctx.scratch)
        diff = ctx.inputs.get("diff")
        if diff is not None and not Path(diff).exists():
            raise ValueError(f"its diff {diff} does not exist")
        # Each connection's agent, on its own connection, model and grant: the run's own
        # first (the coordinator's), then a second connection's, if the run holds one.
        offered = ctx.entry.manifest.agents
        bin_dir = ctx.scratch / "bin"
        review = ctx.scratch / "review"
        # With two connections, each agent runs in a jail of its own holding only its own
        # connection's grant and way out; Ralph's jail holds neither.
        apart = bool(ctx.more)
        hosts, agents = [], []
        for i, c in enumerate((ctx, *(dataclasses.replace(ctx, connection=x.connection,
                                                          model=x.model,
                                                          proxy_token=x.proxy_token, more=())
                                      for x in ctx.more))):
            # (A task's agent: line may name one per connection, in order.)
            host = host_agents.choose(c, offered, i)
            if any(h.host == host for h in hosts):
                raise ValueError(
                    f"both connections would run on {host}: a second connection must be one "
                    "another of its agents serves (Claude Code on the Claude plan or an "
                    "Anthropic key; Codex on the ChatGPT plan or an OpenAI key)")
            # Ralph starts its agents in the review folder.
            hosts.append(host_agents.prepare(
                c, host, bin_dir, own_jail=apart,
                **host_agents.metered(host, host_agents.meter_bound(c, [(host, c.connection)])),
                **({"workdirs": (review,)} if host in ("codex", "roo-cli") else {})))
            bare = c.model.split("/", 1)[1] if "/" in c.model else c.model
            agents.append((host, bare, c.connection))
        reviewers, coordinator = assign(agents)
        runtime = max(60, ctx.entry_point.timeout_s - 120)
        cfg = ctx.scratch / "ralph.yml"
        # JSON is YAML: Ralph reads it as its configuration, the program as its plan.
        cfg.write_text(json.dumps(config(reviewers, coordinator, runtime,
                                         request_bound(ctx)), indent=2),
                       encoding="utf-8")
        plan = ctx.scratch / "review-plan.json"
        plan.write_text(json.dumps(plan_of(reviewers, coordinator), indent=2),
                        encoding="utf-8")
        program = install.program(ctx.entry, ctx.install_dir)
        argv = ["/usr/bin/python3", "-I", str(SHIM), "--ralph", str(program),
                "--config", str(cfg), "--plan", str(plan), "--task", str(task),
                "--workspace", str(ctx.workspace), "--review", str(ctx.scratch / "review"),
                "--out", str(ctx.outputs_dir), "--record", str(ctx.scratch / "review.json"),
                "--timeout", str(runtime + 60)]
        if diff is not None:
            argv += ["--diff", str(diff)]
        # The person's limit of model requests on the whole run, where an agent's requests pass no
        # proxy: its program ends the loop at it.
        bound = host_agents.meter_bound(ctx, [(h, c) for h, _m, c in agents])
        if bound:
            argv += ["--meter", meter_service.SOCKET_INSIDE]
        shared = HERE.parent / "_shared" / "injail"
        env = {
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1",
            "PATH": f"{bin_dir}:{program.parent}:/usr/bin:/bin",
            # Its documented switch for its update check (its only call home).
            "RALPH_NO_UPDATE_CHECK": "1",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        review.mkdir(parents=True, exist_ok=True)
        # The working copy stays read-only, whatever its agents' own adapters would write.
        keep_out = (ctx.workspace, ctx.outputs_dir)
        shared_ro = (Path(task), *((Path(diff),) if diff is not None else ()), ctx.workspace)
        inside = () if apart else hosts
        # The grant token its agents' wrappers read (never written into them).
        for h in inside:
            env.update(h.orchestrator_env)
        ro = [*shared_ro, ctx.install_dir, HERE / "shim", shared,
              *(p for h in inside for p in h.ro)]
        rw = [ctx.outputs_dir, ctx.scratch,
              *(p for h in inside for p in h.rw if p not in keep_out)]
        # Each agent's own jail: its adapter's places, the change and the working copy
        # read-only, and the review folder it works in (shared with Ralph and the other
        # reviewer, as Ralph's hats hand off there).
        jails = tuple(host_agents.agent_jail(h, conn, ro=shared_ro, rw=(review,),
                                             keep_out=keep_out, starts=(review,))
                      for h, (_host, _m, conn) in zip(hosts, agents)) if apart else ()
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          hidden=tuple(dict.fromkeys(p for h in inside for p in h.hidden)),
                          # Its agents' wrappers (or relays) are read-only to it and to them.
                          sealed=tuple(dict.fromkeys((*(p for h in inside for p in h.sealed),
                                                      bin_dir))),
                          # A hosted Copilot CLI's sealed session homes and plugin copies,
                          # written by Haskap (host_agents.offered_skills).
                          offered_skills=host_agents.offered_skills(inside),
                          # Its agents that run in this jail, whose manifests' Windows needs
                          # the jail is given (a hosted Copilot CLI's pipes by their names).
                          hosted=host_agents.in_jail(inside),
                          # A Codex agent's login shell: Haskap's confined shell.
                          login_shell=next((h.login_shell for h in inside
                                            if h.login_shell is not None), None),
                          agents=({conn: host for host, _m, conn in agents}
                                  if len(agents) > 1 else {}),
                          agent_jails=jails, meter_bound=bound,
                          meter_grace_s=host_agents.METER_GRACE if bound else 0,
                          # On one connection, its agents' names for the run's model, and
                          # whether one speaks Gemini's API (a hosted Gemini CLI).
                          model_names=({k: v for h in hosts for k, v in h.model_names.items()}
                                       if len(agents) == 1 else {}),
                          gemini_client=len(agents) == 1 and any(h.gemini_client
                                                                 for h in hosts),
                          plan_rehosted=len(agents) == 1 and any(h.rehosted for h in hosts),
                          # A hosted Claude Code's project MCP servers: their programs
                          # checked at exec (host_agents, injail/checked_server.py).
                          exec_check_marked=any(h.exec_check_marked for h in inside),
                          # A hosted Claude Code's project MCP servers' hosts (Hosted.hosts).
                          hosts=tuple(dict.fromkeys(x for h in inside for x in h.hosts)),
                          http_hosts=tuple(dict.fromkeys(x for h in inside for x in h.http_hosts)))

    # Returns: The launch of the build program: Ralph's own code-assist hats in the working
    #   copy (writable), every hat on the agent that serves this connection, through its
    #   wrapper with its own adapter's controls, in Ralph's jail.
    # Errors: ValueError without a task, with a second connection (its hats name no backend
    #   of their own), or when no host agent serves the connection.
    def _build(self, ctx):
        from harness.entries import install

        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Ralph's build needs a task: what to build")
        from adapters._shared import agent_project

        # (Its agents' trust lines are Haskap's to read, never their prompt.)
        text, iterations, hats = build_settings(agent_project.without_trust_lines(
            Path(task).read_text(encoding="utf-8")))
        if not text:
            raise ValueError("the task is empty")
        if ctx.more:
            raise ValueError("Ralph's build hats run on one connection: its own hat "
                             "collections give no hat a backend of its own")
        bin_dir = ctx.scratch / "bin"
        host = host_agents.choose(ctx, ctx.entry.manifest.agents)
        bound = host_agents.meter_bound(ctx, [(host, ctx.connection)])
        hosted = host_agents.prepare(ctx, host, bin_dir, **host_agents.metered(host, bound))
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        hat = Hat("build", "Build hats", "", host, bare, ctx.connection)
        runtime = max(60, ctx.entry_point.timeout_s - 120)
        cfg = ctx.scratch / "ralph.yml"
        cfg.write_text(json.dumps(build_config(hat, runtime, request_bound(ctx)), indent=2),
                       encoding="utf-8")
        given = ctx.scratch / "build-task.md"
        given.write_text(text + "\n", encoding="utf-8")
        program = install.program(ctx.entry, ctx.install_dir)
        argv = ["/usr/bin/python3", "-I", str(BUILD_SHIM), "--ralph", str(program),
                "--config", str(cfg), "--task", str(given), "--workspace", str(ctx.workspace),
                "--state", str(ctx.scratch / "ralph-state"), "--out", str(ctx.outputs_dir),
                "--record", str(ctx.scratch / "build.json"), "--hats", hats,
                "--max-iterations", str(iterations), "--timeout", str(runtime + 60)]
        if bound:
            argv += ["--meter", meter_service.SOCKET_INSIDE]
        env = {
            # The grant token its agent's wrapper reads (never written into it).
            **hosted.orchestrator_env,
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1",
            "PATH": f"{bin_dir}:{program.parent}:/usr/bin:/bin",
            "RALPH_NO_UPDATE_CHECK": "1",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        ro = [ctx.install_dir, HERE / "shim", HERE.parent / "_shared" / "injail", *hosted.ro]
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch, *hosted.rw]
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch,
                          ro=tuple(dict.fromkeys(p for p in ro if p not in rw)),
                          rw=tuple(dict.fromkeys(rw)), hidden=tuple(hosted.hidden),
                          # Its agent's wrapper is read-only to it and to its sessions.
                          sealed=(*hosted.sealed, bin_dir),
                          offered_skills=host_agents.offered_skills((hosted,)),
                          # Its agent when it runs in this jail, whose manifest's Windows needs
                          # the jail is given (a hosted Copilot CLI's pipes by their names).
                          hosted=host_agents.in_jail((hosted,)),
                          login_shell=hosted.login_shell, meter_bound=bound,
                          meter_grace_s=host_agents.METER_GRACE if bound else 0,
                          model_names=dict(hosted.model_names),
                          gemini_client=hosted.gemini_client,
                          plan_rehosted=hosted.rehosted,
                          # Its agent's marked programs (Roo Code's project MCP servers)
                          # checked at exec.
                          exec_check_marked=hosted.exec_check_marked,
                          # A hosted Claude Code's project MCP servers' hosts (Hosted.hosts).
                          hosts=hosted.hosts, http_hosts=hosted.http_hosts)

    # Returns: Completed with the coordinated verdict when the loop left a valid one; failed
    #   with what the program found otherwise (the loop's stop reason, a missing verdict).
    #   For the build: completed when Ralph's loop ended on its completion (its exit 0).
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "build":
            record = _record(ctx.scratch / "build.json")
            its = record.get("iterations") or []
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs, detail=(
                    f"Ralph's build hats finished the request in {len(its)} iterations."
                    + host_agents.not_given_said(ctx.scratch)))
            why = record.get("why") or f"it exited with status {returncode}"
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Ralph's build: {why}."
                                  + host_agents.not_given_said(ctx.scratch))
        record = _record(ctx.scratch / "review.json")
        verdict = _record(ctx.outputs_dir / "verdict.json")
        if returncode == 0 and not problems and verdict.get("verdict"):
            revs = verdict.get("reviewers") or []
            on = ", ".join(sorted({f"{r.get('agent')} on {r.get('model')}" for r in revs})) \
                or "?"
            return Outcome(status="completed", outputs=outputs, detail=(
                f"Ralph's review loop: {verdict['verdict']} with "
                f"{len(verdict.get('findings') or [])} findings, coordinated from "
                f"{len(revs)} reviewers ({on})." + host_agents.not_given_said(ctx.scratch)))
        why = record.get("why") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Ralph's review loop: {why}."
                              + host_agents.not_given_said(ctx.scratch))


# Returns: The JSON object at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()
