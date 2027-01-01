# adapters/ralph_orchestrator_adapter/runner.py
# Purpose: How Haskap starts Ralph Orchestrator (unmodified, its project's own pinned release
#   build; on Windows x64, for which it publishes none, its pinned source built by Haskap with
#   Windows stand-ins for its Unix calls, manifest install.builds) for "Review this change",
#   and reads how it ended. Everything Ralph does is set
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
#   (no settings files; its own web search, web fetch and sub-agents off, Haskap's web tools on)
#   are the ones that hold. The hat's arguments give only the per-run model and turn limit.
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
#   diff given, else the working copy's), starts `ralph run` and checks what it left; on
#   Windows the review folder's junction to the working copy is made here, before the jails,
#   and the empty folders a hosted Roo Code CLI's adapter makes in the working copy to cover
#   them are taken away again (the working copy is read-only to every agent in the review).
#   The build, terminal and dashboard entry points give Ralph itself in the working copy
#   (writable), by shim/haskap_ralph_build.py: its loop run once on the task, its commands typed
#   in a terminal, or its web dashboard. They use the project's own ralph.yml, hat collections,
#   .ralph folder, hooks, script hats and gates, the built-in collections (code-assist when
#   nothing else is named) and its questions to the person. Every start of Ralph goes through
#   shim/haskap_ralph.py, which gives it the project's configuration with its backends this run's
#   agents and each command Ralph would run through Haskap's checked shell. Its state is kept
#   between runs, one per project (adapters/_shared/project_home.py). With a second connection
#   (build only) a hat may name either one's agent, each in a jail of its own as above, with the
#   working copy writable.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import shlex
import shutil
import sys
from collections import namedtuple
from collections.abc import Sequence
from pathlib import Path

from adapters._shared import host_agents, project_home, search_env, web_tool
from adapters._shared.jail_path import git_folder, jail_path
from adapters.ralph_orchestrator_adapter import kept_by_project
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


# The iterations of Ralph's loop (each one hat's turn) unless the task's "iterations:" line, or
# the project's ralph.yml (event_loop.max_iterations), says another number.
BUILD_ITERATIONS = 12
BUILD_SHIM = HERE / "shim" / "haskap_ralph_build.py"
# Ralph's command line in the jail, in place of its binary (it says how).
RALPH_SHIM = HERE / "shim" / "haskap_ralph.py"
# Its dashboard's port in the jail (its own frontend's).
WEB_PORT = 5173
# Ralph's own hat collections (presets/, but for FILED embedded in its binary) a task may name: every one but
# "merge-loop", which Ralph itself runs to merge its parallel loops.
BUILD_HATS = ("code-assist", "code-assist-multimodel", "debug", "research", "autoresearch",
              "pdd-to-code-assist", "review", "wave-review", "hatless-baseline")
# The one of them that is in its source alone, not in its binary: Ralph is given the file (presets/).
FILED = "builtin:wave-review"
# The one whose hats each name a Claude model of their own.
MULTIMODEL = "builtin:code-assist-multimodel"
# What of `ralph run`'s options Haskap decides, and why.
REFUSED = {
    "-p": "the task is its prompt", "--prompt": "the task is its prompt",
    "-P": "the task is its prompt", "--prompt-file": "the task is its prompt",
    "-b": "an \"agent:\" line names its agent", "--backend": "an \"agent:\" line names its agent",
    "-c": "a \"config:\" line names the file", "--config": "a \"config:\" line names the file",
    "-H": "a \"hats:\" line names them", "--hats": "a \"hats:\" line names them",
    "--continue": "a line \"resume: on\" goes on from the last run",
    "--rpc": "Haskap reads its loop's own lines", "-a": "it runs on its own here already",
    "--autonomous": "it runs on its own here already",
}
# How a web address begins.
WEB = ("https://", "http://")
# The settings lines each way of running Ralph takes before its task.
SETTINGS = {"build": ("iterations", "hats", "config", "resume", "questions", "options"),
            "terminal": ("resume", "questions", "command"), "dashboard": ("resume", "questions")}


# Returns: The hat collection a "hats:" line names, as Ralph's -H takes it: "builtin:<name>", a
#   file or folder of the project, a web address, or "none" (no hats).
# Errors: ValueError for a built-in one that is not offered.
def hats_of(value: str) -> str:
    bare = value.removeprefix("builtin:").strip()
    if bare in BUILD_HATS:
        return f"builtin:{bare}"
    if value == "none":
        return value
    if value.startswith("builtin:") or "/" not in value and not value.endswith((".yml", ".yaml")):
        raise ValueError(f"Ralph's built-in hat collections are {', '.join(BUILD_HATS)}; "
                         "hats: also takes a file of the project (.ralph/hats/mine.yml), a web "
                         "address or none")
    return value


# Writes to ``to`` the configuration or hat collection at the web address ``url``, which Ralph's
#   sandbox does not reach: read by Haskap before the run as it reads a page for an agent
#   (harness.providers.search.fetch: public addresses alone, no sign-in sent). What it would have
#   Ralph run goes through Haskap's checked shell, as a project's own does. Returns: ``to``.
# Errors: ValueError when it cannot be read, or is no YAML mapping.
def from_web(url: str, to: Path) -> Path:
    import yaml

    from harness.providers.search import fetch

    try:
        page = fetch.fetch(url)
    except fetch.FetchError as exc:
        raise ValueError(f"{url} could not be read: {exc.reason}") from None
    good = False
    if page.status == 200 and not page.html and not page.truncated:
        with contextlib.suppress(yaml.YAMLError):
            good = isinstance(yaml.safe_load(page.text), dict)
    if not good:
        raise ValueError(f"{url} is not a Ralph configuration or hat collection (a YAML file; a "
                         "GitHub file is at its Raw address)")
    to.write_text(page.text, encoding="utf-8")
    return to


# Returns: {"task" (the text without its settings), "iterations" (0: not said), "hats", "config",
#   "resume", "must" (its own line asks for that), "questions", "options", "command"} from the first lines of ``text``,
#   "key: value" in any order, for entry point ``point`` (SETTINGS).
# Errors: ValueError for a value that cannot be, or an option Haskap decides (REFUSED).
def settings_of(text: str, point: str = "build") -> dict:
    out = {"task": "", "iterations": 0, "hats": "", "config": "", "resume": point != "build", "must": False,
           "questions": "", "options": [], "command": ""}
    lines = text.strip().splitlines()
    while lines:
        key, sep, value = lines[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not sep or key not in (*SETTINGS[point], "agent"):
            break
        lines = lines[1:]
        if key == "iterations":
            if not value.isdigit() or int(value) < 1:
                raise ValueError("the task's iterations line must give a number, 1 or more")
            out[key] = int(value)
        elif key == "hats":
            out[key] = hats_of(value)
        elif key == "resume":
            if value.lower() not in ("on", "off"):
                raise ValueError("resume: is on or off")
            out[key] = out["must"] = value.lower() == "on"
        elif key == "questions":
            if value.lower() not in ("on", "off", "telegram"):
                raise ValueError("questions: is on (asked on the run's page), telegram or off")
            out[key] = {"on": "web"}.get(value.lower(), value.lower())
        elif key == "options":
            out[key] += shlex.split(value)
        elif key != "agent":        # (Read by host_agents.named_agent.)
            out[key] = value
    for word in out["options"][:(*out["options"], "--").index("--")]:
        name = word.split("=", 1)[0]
        name = name if name.startswith("--") else name[:2]
        if name in REFUSED:
            raise ValueError(f"options: {name} is not given here: {REFUSED[name]}")
    out["task"] = "\n".join(lines).strip()
    return out


# Returns: What Ralph's configuration is laid over here: its own defaults (its task queue,
#   memories, built-in skills and parallel loops on, preflight only when asked), with the
#   iterations a run has unless told, and no end of its own to the time (the run has one).
def base_config() -> dict:
    return {
        "event_loop": {"max_iterations": BUILD_ITERATIONS, "max_runtime_seconds": 30 * 86400,
                       "idle_timeout_secs": INACTIVITY},
        "adapters": {"default": {"timeout": INACTIVITY}},
        "memories": {"enabled": True},
        "tasks": {"enabled": True},
        "skills": {"enabled": True},
        "features": {"parallel": True, "auto_merge": False, "preflight": {"enabled": False}},
    }


# Returns: The places of ``ws`` a hosted Roo Code CLI's adapter covers (its .roo/tools and
#   .roo/mcp.json, roo_cli_adapter.runner.covered), and the .roo folder they are in, that are
#   there now.
def _there(ws: Path) -> set[Path]:
    from adapters.roo_cli_adapter import runner as roo

    hidden, _kept = roo.covered(ws)
    return {p for p in (ws / ".roo", *hidden) if os.path.lexists(p)}


# Takes away again, on Windows, the empty folders a hosted Roo Code CLI's adapter made in the
# review's working copy ``ws`` (those of _there not in ``before``): Windows' sandbox denies a
# place only when it is there, so its adapter makes each place it covers, but in the review
# the working copy is read-only to Ralph and every agent, so nothing can be added there and
# the working copy is left as it was.
def _unmade(ws: Path, before: set[Path]) -> None:
    for p in sorted(_there(ws) - before, key=lambda x: len(x.parts), reverse=True):
        if p.is_dir() and not p.is_symlink() and not any(p.iterdir()):
            p.rmdir()


class _Runner:

    # Returns: The launch of the review or build program with the host agent that serves
    #   this connection made ready, first on its PATH, and Ralph's configuration written.
    # Errors: ValueError without a task, or when no host agent serves the connection.
    def prepare(self, ctx):
        if ctx.entry_point.id != "review":
            return self._ralph(ctx)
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
        # (On Windows what of the working copy's places a hosted Roo Code CLI covers is there
        # before its adapter makes them: see _unmade.)
        before = _there(Path(ctx.workspace)) if sys.platform == "win32" else set()
        hosts, agents = [], []
        try:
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
        finally:
            if sys.platform == "win32":
                _unmade(Path(ctx.workspace), before)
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
            # (On Windows Ralph's temporary files go where TMP names: Rust's temp_dir.)
            **({"TMP": str(ctx.scratch), "TEMP": str(ctx.scratch)}
               if sys.platform == "win32" else {}),
            "TERM": "dumb", "NO_COLOR": "1",
            # Its agents' wrappers, Ralph itself, then the system's (on Windows also this PC's
            # git, which its loop, its worktrees and the review's diff run).
            "PATH": jail_path(bin_dir, program.parent, git=True),
            # Its documented switch for its update check (its only call home).
            "RALPH_NO_UPDATE_CHECK": "1",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        review.mkdir(parents=True, exist_ok=True)
        # On Windows the review's junction to the working copy is made here, outside the
        # jails: Windows lets a sandboxed process make a mount point only to a folder it may
        # write, and the working copy is read-only in them.
        link = review / "working-copy"
        if sys.platform == "win32" and not os.path.lexists(link):
            from adapters.ralph_orchestrator_adapter.shim import haskap_ralph_review

            haskap_ralph_review.junction(Path(ctx.workspace).resolve(), link)
        # The working copy stays read-only, whatever its agents' own adapters would write.
        keep_out = (ctx.workspace, ctx.outputs_dir)
        shared_ro = (Path(task), *((Path(diff),) if diff is not None else ()), ctx.workspace)
        inside = () if apart else hosts
        # The grant token its agents' wrappers read (never written into them).
        for h in inside:
            env.update(h.orchestrator_env)
        ro = [*shared_ro, ctx.install_dir, HERE / "shim", shared, *git_folder(),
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

    # Returns: The launch of Ralph in the working copy (its entry points "build", "terminal" and
    #   "dashboard"), with the agent of each connection, through its wrapper with its own
    #   adapter's controls, in Ralph's jail (with two connections, each in a jail of its own).
    # Errors: ValueError for a build without a task, a setting that cannot be (settings_of), or
    #   when no host agent serves a connection.
    def _ralph(self, ctx):
        from adapters._shared import agent_project
        from harness.entries import accounts, install

        point = ctx.entry_point.id
        task, text = ctx.inputs.get("task"), ""
        if task is not None:
            # (Its agents' trust lines are Haskap's to read, never their prompt.)
            text = agent_project.without_trust_lines(Path(task).read_text(encoding="utf-8"))
        asked = settings_of(text, point)
        if point == "build" and not asked["task"]:
            raise ValueError("Ralph's build needs a task: what to build")
        if point != "build":
            if asked["task"]:
                raise ValueError(f"Ralph's {point} takes no task: you start its work there")
            if not sys.platform.startswith("linux"):
                raise ValueError(f"Ralph's {point} opens on Linux only so far")
        front = ctx.scratch / "ralph"
        front.mkdir(exist_ok=True)
        for key in ("hats", "config"):
            if asked[key].startswith(WEB):
                asked[key] = str(from_web(asked[key], front / f"web-{key}.yml"))
            elif asked[key] and asked[key] != "none" and not asked[key].startswith("builtin:") \
                    and not (ctx.workspace / asked[key]).exists():
                raise ValueError(f"there is no {asked[key]!r} in the working copy")
        if asked["hats"] == FILED:
            collection = ctx.entry.source_dir / "presets" / f"{FILED.removeprefix('builtin:')}.yml"
            if not collection.is_file():
                raise ValueError(f"Ralph's source is not here, which has its {collection.stem} hats: install the entry again")
            asked["hats"] = str(shutil.copyfile(collection, front / collection.name))
        program = install.program(ctx.entry, ctx.install_dir)
        bin_dir, apart = ctx.scratch / "bin", bool(ctx.more)
        place = project_home.folder(ctx, kept_by_project.TURNS)
        # (A run on this same working copy that was stopped with Ralph's state in it: gone on with, or put where it belongs
        # first.)
        mark, before = kept_by_project.copy_mark(ctx.workspace), None
        name, note = kept_by_project.stopped_in(place, mark)
        there = (ctx.workspace / ".ralph").is_dir()
        left = kept_by_project.work_in(ctx.workspace, note) if name else project_home.Work()
        kept, again = project_home.turn(ctx, place, kept_by_project.KIND, resume=asked["resume"], must=asked["must"],
                                        stopped=(name if there else "", left))
        if name and name != kept.name:
            with contextlib.suppress(project_home.InUse):
                before = project_home.last(ctx, place, name)
        hosted, names, conns = [], {}, []
        # (Its built-in collection of a Claude model per hat keeps them where the plan's own
        # Claude Code runs; everywhere else every agent uses the run's model.)
        own_models = asked["hats"] == MULTIMODEL and ctx.connection == "claude_sub"
        for i, c in enumerate((ctx, *(dataclasses.replace(
                ctx, connection=x.connection, model=x.model, proxy_token=x.proxy_token, more=())
                for x in ctx.more))):
            host = host_agents.choose(c, ctx.entry.manifest.agents, i)
            if any(h.host == host for h in hosted):
                raise ValueError(f"both connections would run on {host}: a second connection must "
                                 "be one another of its agents serves")
            bare = c.model.split("/", 1)[1] if "/" in c.model else c.model
            bound = host_agents.meter_bound(c, [(host, c.connection)])
            more = dict(host_agents.metered(host, bound))
            if host == "claude-code" and not own_models:
                more["pin_model"] = bare
            if point == "terminal" and host not in ("roo-cli", "qwen-code"):
                # (Its plan and code-task open the agent's own terminal.)
                more["interactive"] = True
                # (And with --teams, Claude Code leads helper agents of its own there.)
                more["teams"] = host == "claude-code"
            if apart or (host == "codex" and point == "terminal"):
                more["workdirs"] = (ctx.workspace,)
            hosted.append(host_agents.prepare(c, host, bin_dir, own_jail=apart, **more))
            if more.get("teams"):
                # (Its terminal opens without its first-start questions, this project's folder
                # trusted: this configuration is the run's own, never the person's, and what a
                # project's own settings give goes through Haskap's controls. On the Claude plan
                # it already says whose the sign-in is.)
                state = Path(hosted[-1].env["CLAUDE_CONFIG_DIR"]) / ".claude.json"
                said = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
                state.write_text(json.dumps({
                    **said, "hasCompletedOnboarding": True, "theme": "dark", "projects": {
                        str(f): {"hasTrustDialogAccepted": True}
                        for f in (ctx.workspace, Path(ctx.workspace).resolve())}}),
                    encoding="utf-8")
            given = backend(Hat("", "", "", host, bare, c.connection), request_bound(ctx))
            names[given["type"]] = given["args"][2:] if host == "claude-code" else given["args"]
            conns.append(c.connection)
        if asked["hats"] == MULTIMODEL and "claude" not in names:
            raise ValueError("the hats of code-assist-multimodel each name a Claude model: they "
                             "run on Claude Code (\"agent: claude\"); code-assist runs on any")
        inside = () if apart else hosted
        # (The jail's own Python may have no YAML reader: Haskap's own, its Python files only.)
        import yaml

        shutil.copytree(Path(yaml.__file__).parent, front / "yaml", dirs_exist_ok=True,
                        ignore=lambda _d, found: [n for n in found if not n.endswith(".py")])
        shell = host_agents.write_checked_shell(front / "shell")
        bot = accounts.env_for(ctx.entry.manifest).get("TELEGRAM_BOT_TOKEN", "")
        settings = front / "settings.json"
        settings.write_text(json.dumps({
            "ralph": str(program), "backend": next(iter(names)), "agents": names,
            "own_models": own_models, "shell": str(shell), "base": base_config(),
            # (Whether a plan or a code task may have a team: --teams.)
            "teams": point == "terminal" and "claude" in names,
            # (Where its command line reads a web address typed in its terminal.)
            "fetch": web_tool.servers(ctx).get(web_tool.NAME, {}).get("env", {}).get(
                search_env.FETCH_URL_ENV, ""),
            "ask": asked["questions"],
            "robot": [] if asked["questions"] == "off" else ["web", *(("telegram",) if bot else ())],
        }, indent=2), encoding="utf-8")
        shared = HERE.parent / "_shared" / "injail"
        if sys.platform != "win32":
            python = "/usr/bin/python3"
            host_agents.safe_write_program(bin_dir / "ralph", "\n".join((
                "#!/bin/sh",
                "# Written by Haskap for this run (adapters/ralph_orchestrator_adapter/runner.py).",
                (f"exec {python} -I {shlex.quote(str(RALPH_SHIM))} {shlex.quote(str(settings))} -- "
                 '"$@"'), "")))
            # The git Ralph itself runs (its worktrees and merges): a hook of the project's
            # repository then runs without the run's grant, as in an agent's own command.
            real = shutil.which("git", path="/usr/bin:/bin")
            if real:
                host_agents.safe_write_program(bin_dir / "git", "\n".join((
                    "#!/bin/sh", "# Written by Haskap for this run.",
                    (f"exec {python} -I {shlex.quote(str(shared / 'tool_shell.py'))} {real} "
                     '"$@"'), "")))
        bound = host_agents.meter_bound(ctx, [(h.host, c) for h, c in zip(hosted, conns)])
        runtime = max(60, ctx.entry_point.timeout_s - 60)
        argv = ["/usr/bin/python3", "-I", str(BUILD_SHIM),
                "--mode", {"dashboard": "web"}.get(point, point), "--settings", str(settings),
                "--workspace", str(ctx.workspace), "--kept", str(kept), "--mark", mark,
                *(("--stopped", str(before)) if before is not None else ()),
                "--scratch", str(ctx.scratch), "--out", str(ctx.outputs_dir),
                "--record", str(ctx.scratch / "build.json"), "--timeout", str(runtime),
                *(("--resume",) if again else ())]
        if point == "build":
            given_task = ctx.scratch / "build-task.md"
            given_task.write_text(asked["task"] + "\n", encoding="utf-8")
            argv += ["--task", str(given_task), "--max-iterations", str(asked["iterations"]),
                     f"--hats={asked['hats']}", f"--config={asked['config']}",
                     f"--options={shlex.join(asked['options'])}"]
        elif point == "terminal":
            argv.append(f"--options={asked['command']}")
            # (Which of Claude Code's sessions lead helper agents, for what those do.)
            if any(h.team_flags for h in inside):
                argv += ["--teams", str(ctx.scratch / "hosts" / "claude-code"
                                        / host_agents.TEAM_RECORD)]
        else:
            argv += ["--web", str(ctx.install_dir / "web" / "dist"), "--port", str(WEB_PORT)]
        if bound:
            argv += ["--meter", meter_service.SOCKET_INSIDE,
                     *(x for h in inside for x in ("--agent-program", str(h.binary)))]
        temp = ctx.scratch / "tmp"
        temp.mkdir(exist_ok=True)
        screen = point == "terminal"
        env: dict = {}
        # The grant token its agents' wrappers read (never written into them).
        for h in inside:
            env.update(h.orchestrator_env)
        env.update({
            **host_agents.orchestrator_commands_env(ctx),
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(temp), "LANG": "C.UTF-8",
            # (On Windows Ralph's temporary files go where TMP names: Rust's temp_dir.)
            **({"TMP": str(temp), "TEMP": str(temp)} if sys.platform == "win32" else {}),
            "TERM": "xterm-256color" if screen else "dumb",
            **({"COLORTERM": "truecolor"} if screen else {"NO_COLOR": "1"}),
            # Its agents' wrappers, Ralph itself, then the system's (on Windows also this PC's
            # git, which its loop and its worktrees run).
            "PATH": jail_path(bin_dir, program.parent, git=True), "SHELL": str(shell),
            "RALPH_NO_UPDATE_CHECK": "1",
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
            # (Its bot's token, a stand-in here: Haskap's key gate puts the real one in.)
            **({"RALPH_TELEGRAM_BOT_TOKEN": bot, "HASKAP_RALPH_ALLOWED":
                accounts.env_for(ctx.entry.manifest).get("TELEGRAM_ALLOWED_USERS", "")}
               if bot and asked["questions"] != "off" else {}),
        })
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        ro = [ctx.install_dir, HERE / "shim", shared, *(p for h in inside for p in h.ro),
              *git_folder()]
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch, kept, *((before,) if before is not None else ()),
              *(p for h in inside for p in h.rw)]
        # Each agent's own jail: its adapter's places, the working copy and Ralph's temporary
        # folder (a long prompt is a file there), writable.
        jails = tuple(host_agents.agent_jail(h, c, rw=(ctx.workspace, temp),
                                             starts=(ctx.workspace,))
                      for h, c in zip(hosted, conns)) if apart else ()
        single = len(hosted) == 1
        plan = LaunchPlan(
            argv=tuple(argv), env=env, chdir=ctx.scratch,
            ro=tuple(dict.fromkeys(p for p in ro if p not in rw)), rw=tuple(dict.fromkeys(rw)),
            hidden=tuple(dict.fromkeys(p for h in inside for p in h.hidden)),
            # Its agents' wrappers, and what Ralph is started through, are read-only to it and
            # to its sessions.
            sealed=tuple(dict.fromkeys((*(p for h in inside for p in h.sealed), bin_dir, front))),
            offered_skills=host_agents.offered_skills(inside),
            # Its agents that run in this jail, whose manifests' Windows needs the jail is given.
            hosted=host_agents.in_jail(inside),
            login_shell=next((h.login_shell for h in inside if h.login_shell is not None), None),
            agents={} if single else {c: h.host for h, c in zip(hosted, conns)},
            agent_jails=jails, meter_bound=bound,
            meter_grace_s=host_agents.METER_GRACE if bound else 0,
            model_names=dict(hosted[0].model_names) if single else {},
            gemini_client=single and hosted[0].gemini_client,
            plan_rehosted=single and hosted[0].rehosted,
            # Its agents' marked programs (a project's MCP servers) checked at exec.
            exec_check_marked=any(h.exec_check_marked for h in inside),
            hosts=tuple(dict.fromkeys((*(x for h in inside for x in h.hosts),
                                       *(("api.telegram.org",) if bot else ())))),
            http_hosts=tuple(dict.fromkeys(x for h in inside for x in h.http_hosts)))
        if not screen:
            return plan
        from adapters._shared import terminal

        return dataclasses.replace(plan, argv=terminal.command(ctx, plan.argv, "Ralph"))

    # Returns: Completed with the coordinated verdict when the loop left a valid one; failed
    #   with what the program found otherwise (the loop's stop reason, a missing verdict).
    #   For the build: completed when Ralph's loop ended on its completion (its exit 0); for its
    #   terminal: when the person left it.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id != "review":
            record = _record(ctx.scratch / "build.json")
            its = record.get("iterations") or []
            if returncode == 0 and not problems:
                project_home.completed(ctx)
                said = (f"Ralph's terminal was closed: {len(record.get('commands') or [])} "
                        f"command(s), {len(its)} iteration(s) of its loop."
                        if ctx.entry_point.id == "terminal" else
                        f"Ralph's build hats finished the request in {len(its)} iterations.")
                return Outcome(status="completed", outputs=outputs,
                               detail=said + host_agents.not_given_said(ctx.scratch))
            why = record.get("why") or f"it exited with status {returncode}"
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"Ralph's {ctx.entry_point.id}: {why}."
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

    def ended(self, ctx):
        project_home.ended(ctx)


# Returns: The JSON object at ``path``, or {}.
def _record(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


RUNNER = _Runner()

# What its Setup shows of what it keeps, by project.
_SHOWN = project_home.Shown(kept_by_project.TURNS, "projects",
                            tuple(f"{kept_by_project.STATE}/agent/{n}" for n in ("memories.md", "scratchpad.md")))
home_listing, home_items, home_item_text, home_forget = _SHOWN.listing, _SHOWN.items, _SHOWN.text, _SHOWN.forget
