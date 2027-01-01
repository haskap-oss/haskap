# adapters/ai_scientist_v3_adapter/runner.py
# Purpose: How Haskap starts AI-Scientist-v3 (SakanaAI/AI-Scientist-v3 at its pinned commit,
#   unmodified, run from the pinned source by shim/haskap_agsci_run.py through its own `agsci
#   run` pipeline) and reads how it ended. Everything is set through its own options and
#   environment:
#   * its agents (agent.name): Claude Code, Codex or OpenCode, the one that serves the run's
#     connection (host_agents.choose: the Claude plan's Claude Code, the ChatGPT plan's Codex,
#     else by the model's protocol; OpenCode on a machine on the Claude plan), or the one the
#     task names ("agent: codex"), or several its investigation alone draws from, a cycle each
#     ("agents: claude, opencode": its agent.pool), with the run's model; it starts each through
#     its pinned Headless CLI (`npx -y git+...headless-cli.git#93cd9b06...`, and HEADLESS_BIN in its shell
#     scripts). The `npx` and `headless` first on its PATH are programs Haskap writes for the
#     run, at new paths: they start exactly that pinned Headless from its installed source (its
#     own tsx) and refuse anything else. The `claude`, `codex` or `opencode` there is Haskap's
#     wrapper (adapters/_shared/host_agents.py): that agent's own adapter's controls (every
#     command checked, the run's model through the proxy or the plan's own sign-in, none of the
#     person's settings), Headless's permission-skipping options dropped;
#   * the skills it writes for each call into the call's .claude/skills, .codex/skills or
#     .opencode/skills: checked and recorded by Haskap and offered read-only
#     (harness.entries.rendered_skills);
#   * its container mode, its default: each agent in its own container of its image, built from
#     container/, on Haskap's container daemon (its `docker` is Haskap's: shim/haskap_docker.py,
#     which says what each is given);
#   * its paper: TinyTeX's pdflatex and bibtex from the installation on its PATH; its literature
#     search reaches Semantic Scholar's and OpenAlex's APIs through the run's way out (manifest
#     network.hosts), with the person's Semantic Scholar key (the semantic-scholar account,
#     S2_API_KEY) and OpenAlex email (an `openalex:` task line, OPENALEX_EMAIL) when given, so it
#     is not throttled; its scholarly (Google Scholar) fallback is not reachable;
#   * its paper's concept figure: Autoillustrate 0.4.8 and draw.io from its agent image, in a
#     container of its own as it always runs them, its agents the run's own and its audits and
#     restyled picture on the person's OpenAI key, in the run's spending limit; with no
#     connection that makes images it is the editable diagram's own export (concept_figure);
#   * the task's settings lines (`ideas:`, `replications:`, `analyses:`, `paper: on|off`,
#     `example: circpack`, `openalex: you@example.org`) set its budgets and its OpenAlex email.
#   Its run folder is written under the outputs folder (study/), with Haskap's record (run.json)
#   and summary (summary.md).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path

from adapters._shared import host_agents
from harness.entries.contract import LaunchPlan, Outcome
from harness.entries.install import platform_key
from harness.entries.packs import TOOLS_INSIDE

HERE = Path(__file__).resolve().parent
# Its run inspector's port (its launcher's own default).
INSPECT_PORT = 8765
# The Headless CLI it pins, as it names it to npx (src/investigation/script_runners.py,
# src/scripts/lib/container_agent.sh).
HEADLESS_SPEC = ("git+https://github.com/RobertTLange/headless-cli.git#"
                 "93cd9b06b85f848af1308c41e018991b33907c5e")
# Where the installation holds Node, Headless (with its node_modules) and TinyTeX.
NODE = "node/bin/node"
HEADLESS = "headless/src/cli.ts"
TSX = "headless/node_modules/tsx/dist/esm/index.mjs"
# TinyTeX's programs, in the folder TeX Live names for each platform it is pinned for
# (manifest install.extra).
TEX_BINS = {"linux-x64": "tex/bin/x86_64-linux", "linux-arm64": "tex/bin/aarch64-linux"}
OFFERED = "offered-skills"
AGENTIC_TEMP = "/tmp/haskap-agsci"
# Each host agent's name in its own configuration (agent.name), and the folder of each call
# where it writes that agent's skills (src/orchestrator/paper_step.py AGENT_SKILL_DIR_PREFIXES).
AGENT_NAMES = {"claude-code": "claude", "codex": "codex", "opencode": "opencode", "pi": "pi",
               "gemini-cli": "gemini"}
SKILL_DIRS = {"claude-code": ".claude/skills", "codex": ".codex/skills",
              "opencode": ".opencode/skills", "pi": ".pi/agent/skills",
              "gemini-cli": ".gemini/skills"}
# Its agent image (container.image): built from container/ (its Containerfile and hash-locked
# Python packages) on Haskap's container daemon, named by their content.
CONTAINER = HERE / "container"
IMAGE_REPO = "localhost/haskap/ai-scientist-v3-agent"
# Where its scripts mount each call folder in an agent container (src/scripts/lib/
# container_agent.sh): Codex may be started there too.
CONTAINER_WORKSPACE = "/workspace"
# Its image's own Python, which starts Haskap's relay in each agent container.
IMAGE_PYTHON = "/usr/local/bin/python3"
# The settings file Haskap's `docker` reads (shim/haskap_docker.py), in the run's programs.
CONTAINERS = "containers.json"


# Returns: The tag of its agent image: IMAGE_REPO at the sha256 of what it is built from.
def image_tag() -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in CONTAINER.rglob("*") if p.is_file()):
        h.update(f.relative_to(CONTAINER).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return f"{IMAGE_REPO}:{h.hexdigest()[:16]}"


# Returns: Whether ``p`` is ``root`` or inside it.
def _within(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


# Returns: The host agent the task names in a leading settings line ("agent: codex"), or "".
def named_agent(task_text: str) -> str:
    for line in task_text.strip().splitlines():
        key, sep, value = line.partition(":")
        if not sep or not key.strip().isalpha():
            break
        if key.strip().lower() == "agent":
            want = value.strip().lower()
            return next((h for h, n in AGENT_NAMES.items() if want in (h, n)), want)
    return ""


# Returns: The host agents an "agents: claude, opencode" line among the first of the task names,
#   which its investigation draws from (its agent.pool), of those ``offered``; () without the line.
# Errors: ValueError for a name that is none of them, or fewer than two.
def pooled_agents(task_text: str, offered: tuple[str, ...]) -> tuple[str, ...]:
    from adapters.ai_scientist_v3_adapter.shim.haskap_agsci_run import settings_of

    line = settings_of(task_text)[1].get("agents", "")
    if not line:
        return ()
    out = []
    for want in dict.fromkeys(w.strip().lower() for w in line.split(",") if w.strip()):
        host = next((h for h in offered if want in (h, AGENT_NAMES[h])), "")
        if not host:
            raise ValueError(f"its agent {want!r} is not one Haskap runs it with "
                             f"({', '.join(AGENT_NAMES[h] for h in offered)})")
        out.append(host)
    if len(set(out)) < 2:
        raise ValueError("an agents: line names two agents or more, by commas (agent: names one)")
    return tuple(dict.fromkeys(out))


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


# Returns: (address, port) at which a container on Haskap's container daemon reaches the run's
#   way out (harness.runtime.podman_engine).
def podman_way_out() -> tuple[str, int]:
    from harness.runtime import podman_engine

    return podman_engine.WAY_OUT_ADDRESS, podman_engine.PROXY_PORT


# What its concept figure's step clears from its container's environment
# (src/scripts/lib/concept_figure.sh, CONCEPT_FIGURE_ENV_COMMANDS) and its agents and its Python
# need there: where Haskap's helpers and checks are, never the run's grant (the agent's wrapper
# finds that itself: injail/host_grant.py).
CONCEPT_ENV = ("HASKAP_INJAIL", "HASKAP_RISK_SOCKET", "HASKAP_SKILLS_SEND", "CLAUDE_CODE_BIN",
               "PI_CODING_AGENT_BIN", "OPENAI_BASE_URL")


# Returns: Autoillustrate's options for what the person's connections can make, put after its
#   script's own (the last one counts): () when ``payer`` (harness.runtime.images
#   .connected_payer) is their OpenAI key, which pays for the picture and the audits by its
#   vision model; the picture alone, unaudited, when it is another connection or the run is on
#   the ChatGPT plan; and no picture, only the diagram's own export, when nothing makes images.
def concept_options(payer: str, connection: str) -> tuple[str, ...]:
    if not payer:
        return ("--skip-enhance", "--panel-inspects", "0")
    if payer != "openai" or connection == "chatgpt_sub":
        return ("--panel-inspects", "0", "--enhancement-attempts", "1")
    return ()


# Returns: The text of the `autoillustrate` Haskap writes for the run, first on PATH in its
#   agents' containers: the image's own Autoillustrate (the next one on PATH), with the variables
#   its step cleared (CONCEPT_ENV) read back from the container's first process by ``shared``'s
#   host_grant.py, and ``more`` options after those it is given.
def concept_stand_in(shared: Path, more: tuple[str, ...]) -> str:
    helper = shlex.quote(str(Path(shared) / "host_grant.py"))
    return "\n".join([
        "#!/bin/bash",
        "# Written by Haskap for this run (adapters/ai_scientist_v3_adapter/runner.py): the",
        "# agent image's own Autoillustrate, on the run's agents and way out.",
        f"for name in {' '.join(CONCEPT_ENV)}; do",
        '  if [ -z "${!name-}" ]; then',
        f'    value="$(/usr/bin/python3 -I {helper} "$name")"',
        '    if [ -n "$value" ]; then export "$name=$value"; fi',
        "  fi",
        "done",
        'for real in $(type -ap autoillustrate); do',
        '  if ! [ "$real" -ef "$0" ]; then',
        '    if [ "$1" = --help ] || [ "$1" = --version ]; then exec "$real" "$@"; fi',
        f'    exec "$real" "$@" {" ".join(more)}'.rstrip(),
        "  fi",
        "done",
        'echo "Autoillustrate is in AI-Scientist-v3\'s agent image, not here" >&2',
        "exit 127"]) + "\n"


# Returns: The text of the `uv` Haskap writes for the run: its reviewer's own command
#   (`uv run --script <source>/src/aireview.py ...`, src/agsci/review.py and the review phase),
#   run by the pinned Python with the reviewer's hash-locked dependencies in its venv (the
#   script's own header, requirements.in); anything else refused.
def uv_stand_in(source: Path, python: Path) -> str:
    script = shlex.quote(str(Path(source).resolve() / "src" / "aireview.py"))
    return "\n".join([
        "#!/bin/sh",
        "# Written by Haskap for this run (adapters/ai_scientist_v3_adapter/runner.py): uv, only",
        "# for AI-Scientist-v3's reviewer script, from its pinned installation.",
        ('if [ "$1" = run ] && [ "$2" = --script ] && [ -n "$3" ] && '
        f'[ "$(realpath -- "$3" 2>/dev/null)" = {script} ]; then'),
        "  shift 3",
        f'  exec {shlex.quote(str(python))} -I -B {script} "$@"',
        "fi",
        'echo "uv is offered here only for AI-Scientist-v3\'s reviewer script" >&2',
        "exit 64"]) + "\n"


class _Runner:

    # Returns: The launch of the shim over the task, with its agent (through its wrapper) and
    #   the pinned Headless first on its PATH.
    # Errors: ValueError without a task, or when none of its agents can serve the connection.
    def prepare(self, ctx):
        point = getattr(getattr(ctx, "entry_point", None), "id", "study")
        if point == "review":
            return self._prepare_review(ctx)
        if point == "inspect":
            return self._prepare_inspect(ctx)
        task = ctx.inputs.get("task")
        if point == "doctor" and (task is None or not Path(task).read_text(encoding="utf-8").strip()):
            # Its setup checked as a study would run: the run's own agent and container mode.
            task = ctx.scratch / "doctor-task.md"
            task.parent.mkdir(parents=True, exist_ok=True)
            task.write_text("Check its setup.\n", encoding="utf-8")
        if task is None or not Path(task).read_text(encoding="utf-8").strip():
            raise ValueError("AI-Scientist-v3 needs a task: what to study")
        # (Its agents' trust lines are Haskap's to read for each session's own folder, never
        # their prompt: the task without them; its agent: line is read from it below.)
        from adapters._shared import agent_project

        task = agent_project.orchestrator_task(task, ctx.scratch)
        tex_bin = TEX_BINS.get(platform_key(), TEX_BINS["linux-x64"])
        for p, what in ((NODE, "Node"), (HEADLESS, "Headless CLI"), (TSX, "tsx"),
                        (f"{tex_bin}/pdflatex", "TinyTeX")):
            if not (ctx.install_dir / p).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        bin_dir = ctx.scratch / "bin"
        offered = ctx.scratch / OFFERED
        offered.mkdir(parents=True, exist_ok=True)
        offered_hosts = tuple(ctx.entry.manifest.agents)
        text = Path(task).read_text(encoding="utf-8")
        named = named_agent(text)
        pool = pooled_agents(text, offered_hosts) if point == "study" else ()
        if named and named not in offered_hosts:
            raise ValueError(f"its agent {named!r} is not one Haskap runs it with "
                             f"({', '.join(AGENT_NAMES[h] for h in offered_hosts)})")
        host = pool[0] if pool else named or host_agents.choose(ctx, offered_hosts)
        # On a plan whose own client reaches it without Haskap's proxy (Claude Code on the
        # Claude plan), its sessions report each request to Haskap's meter, held to the run's
        # request limit (host_agents.meter_bound).
        bound = host_agents.meter_bound(ctx, [(h, ctx.connection) for h in pool or (host,)])
        # (One agent, or each its investigation draws from.)
        hosts = [host_agents.prepare(
            ctx, h, bin_dir, rendered_skills=SKILL_DIRS[h],
            # Codex is started in the call folders it makes under its work and output folders.
            workdirs=(ctx.scratch / "work", ctx.outputs_dir) if h == "codex" else (),
            **({"elsewhere": (CONTAINER_WORKSPACE,)} if h == "codex" else {}),
            # (Its agents work in its containers' own folders, not the working copy: the
            # working copy's own Claude Code settings are not theirs.)
            **({"project_settings": False} if h == "claude-code" else {}),
            **host_agents.metered(h, bound)) for h in pool or (host,)]
        if len({h.rehosted for h in hosts}) > 1:
            own = [AGENT_NAMES[n] for n, h in zip(pool, hosts) if not h.rehosted]
            raise ValueError(f"on this plan {', '.join(own)} uses the plan's own sign-in and the "
                             "others go through Haskap: a run's requests go one way, so name them "
                             "in runs of their own, or use an API key")
        for name in ("npx", "headless"):
            host_agents.safe_write_program(bin_dir / name, stand_in(name, ctx.install_dir))
        from harness.runtime import images

        host_agents.safe_write_program(bin_dir / "autoillustrate", concept_stand_in(
            HERE.parent / "_shared" / "injail",
            concept_options(images.connected_payer(), ctx.connection)))
        python = ctx.install_dir / "venv" / "bin" / "python"
        # Its reviewer's `uv run --script src/aireview.py` (the review phase).
        host_agents.safe_write_program(bin_dir / "uv", uv_stand_in(ctx.entry.source_dir, python))
        shared = HERE.parent / "_shared" / "injail"
        # Its `docker`: Haskap's, which gives each agent container what its agents have here
        # (shim/haskap_docker.py), from these settings.
        containers = bin_dir / CONTAINERS
        containers.write_text(json.dumps(
            self._containers(ctx, hosts, bin_dir, offered, shared), indent=1) + "\n",
            encoding="utf-8")
        host_agents.safe_write_program(bin_dir / "docker", "\n".join([
            "#!/bin/sh",
            "# Written by Haskap for this run (adapters/ai_scientist_v3_adapter/runner.py): docker,",
            "# Haskap's in front of the container daemon's (shim/haskap_docker.py).",
            (f"exec {shlex.quote(str(python))} -I {shlex.quote(str(HERE / 'shim' / 'haskap_docker.py'))}"
            ' "$@"')]) + "\n")
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        from harness.entries import accounts

        # The person's Semantic Scholar key, mapped to the name its scripts read (S2_API_KEY);
        # empty when the account is not connected, and then its lookups stay anonymous.
        s2_key = accounts.env_for(ctx.entry.manifest).get("SEMANTIC_SCHOLAR_API_KEY", "")
        study = ctx.inputs.get("study")
        previous = ctx.inputs.get("previous")
        library = ctx.inputs.get("library")
        argv = [str(python), "-m", "haskap_agsci_run", "--task", str(task),
                "--source", str(ctx.entry.source_dir), "--out", str(ctx.outputs_dir),
                "--work", str(ctx.scratch / "work"), "--model", bare,
                "--agent", AGENT_NAMES[host],
                *(("--agents", ",".join(AGENT_NAMES[h] for h in pool)) if pool else ()),
                *(("--study", str(study)) if study is not None else ()),
                *(("--previous", str(previous)) if previous is not None else ()),
                *(("--doctor",) if point == "doctor" else ())]
        tex = ctx.install_dir / tex_bin
        env = {
            # The grant token its agent's wrapper reads (never written into it).
            **{k: v for h in hosts for k, v in h.orchestrator_env.items()},
            "HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch / "tmp"),
            # Its own temporary storage must have no ancestor another user owns or could write:
            # the jail's own /tmp (empty, the jail's alone), made by the shim.
            "AGENTIC_TEMP_ROOT": AGENTIC_TEMP, "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
            # Its programs first (its `docker` is Haskap's, before the container daemon's
            # tools, which the jail adds as packs.TOOLS_INSIDE).
            "PATH": f"{bin_dir}:{TOOLS_INSIDE}:{python.parent}:{tex}:"
                    f"{(ctx.install_dir / NODE).parent}:/usr/bin:/bin",
            # Its shell scripts' interpreter and Headless (src/scripts/lib/python_bin.sh,
            # container_agent.sh): the pinned ones.
            "WRAPPER_PYTHON": str(python), "HEADLESS_BIN": str(bin_dir / "headless"),
            # Headless's own choice of Claude Code (it would take $HOME/.local/bin/claude, a
            # place its agents can write), and of pi: Haskap's wrappers, always.
            **({"CLAUDE_CODE_BIN": str(bin_dir / "claude")} if "claude-code" in (pool or (host,))
               else {}),
            **({"PI_CODING_AGENT_BIN": str(bin_dir / "pi")} if "pi" in (pool or (host,)) else {}),
            # TinyTeX's own writable places, in the scratch.
            "TEXMFVAR": str(ctx.scratch / "texmf-var"),
            "TEXMFCONFIG": str(ctx.scratch / "texmf-config"),
            "HASKAP_INJAIL": str(shared),
            "DO_NOT_TRACK": "1",
            # The person's Semantic Scholar key (its literature search's reference lookups,
            # src/orchestrator/semantic_scholar.py and its retrieve-references skill), when the
            # account is connected: in the orchestrator's environment and, by the pass list of
            # its containers, in its agents' too. Without it the lookups run anonymous.
            **({"S2_API_KEY": s2_key} if s2_key else {}),
            # Its agent image, built when the daemon does not have it (the shim), and the
            # settings Haskap's `docker` reads.
            "HASKAP_AGSCI_IMAGE": image_tag(), "HASKAP_AGSCI_IMAGE_CONTEXT": str(CONTAINER),
            "HASKAP_AGSCI_CONTAINERS": str(containers),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        for d in ("home", "tmp", "texmf-var", "texmf-config", "work"):
            (ctx.scratch / d).mkdir(parents=True, exist_ok=True)
        # Its evaluations keep their records only in a home no other account may write
        # (src/variants_pipeline/host_eval.py), whatever this account's umask gives new folders.
        (ctx.scratch / "home").chmod(0o700)
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [Path(task), *(Path(x) for x in (study, previous, library) if x is not None),
              ctx.install_dir,
              ctx.entry.source_dir, HERE / "shim", CONTAINER, shared,
              *(p for h in hosts for p in h.ro),
              *((interpreter,) if interpreter else ())]
        rw = [ctx.outputs_dir, ctx.scratch,
              *(p for h in hosts for p in h.rw
                if p not in (ctx.workspace, ctx.outputs_dir, ctx.scratch))]

        # What every one of its agents asks of the jail in ``name``, together.
        def every(name: str) -> tuple:
            return tuple(dict.fromkeys(x for h in hosts for x in getattr(h, name)))

        # (Codex's skill folders of the working copy, which its jail has none of, are not there to be covered; those of
        # a part of it that was given, as an earlier study in it, are.)
        hidden = tuple(p for p in every("hidden") if not p.is_relative_to(ctx.workspace)
                       or any(p.is_relative_to(x) for x in (*ro, *rw)))
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.scratch / "work",
                          ro=tuple(dict.fromkeys(ro)), rw=tuple(dict.fromkeys(rw)),
                          # Its programs (the wrapper, npx, headless) and the checked skills
                          # are read-only to it and its agents.
                          hidden=hidden, sealed=(*every("sealed"), bin_dir, offered),
                          offered_skills=offered, meter_bound=bound,
                          # Its agent when it runs in this jail, whose manifest's Windows needs
                          # the jail is given (a hosted Copilot CLI's pipes by their names).
                          hosted=host_agents.in_jail(tuple(hosts)),
                          # Its agent's names for the run's model, and whether it speaks
                          # Gemini's API (a hosted Gemini CLI).
                          model_names={k: v for h in hosts for k, v in h.model_names.items()},
                          gemini_client=any(h.gemini_client for h in hosts),
                          plan_rehosted=hosts[0].rehosted,
                          # A call folder's own project MCP servers (Haskap's session-start
                          # step): their programs checked at exec (injail/checked_server.py).
                          exec_check_marked=any(h.exec_check_marked for h in hosts),
                          # The hosts its sessions' own folders' packages and URL servers are
                          # reached at (npm's registry, a git host: Hosted.hosts), as
                          # Bernstein's.
                          hosts=every("hosts"), http_hosts=every("http_hosts"))

    # Returns: The launch of its reviewer alone (`agsci review <paper>`: its automated reviewer
    #   on the paper, its OpenAI calls on the run's tool route), the review written as
    #   review.json in the outputs.
    def _prepare_review(self, ctx):
        paper = ctx.inputs.get("paper")
        library = ctx.inputs.get("library")
        if paper is None and library is not None:
            # The first PDF among the person's Library files (bound read-only).
            paper = next((f for f in sorted(Path(library).rglob("*.pdf"))
                          if f.is_file() and not f.is_symlink()), None)
        if paper is None or not Path(paper).is_file():
            raise ValueError("AI-Scientist-v3's reviewer needs a paper (a PDF)")
        python = ctx.install_dir / "venv" / "bin" / "python"
        bin_dir = ctx.scratch / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        host_agents.safe_write_program(bin_dir / "uv", uv_stand_in(ctx.entry.source_dir, python))
        for d in ("home", "tmp", "work"):
            (ctx.scratch / d).mkdir(parents=True, exist_ok=True)
        argv = (str(python), "-m", "haskap_agsci_run", "--review", str(paper),
                "--source", str(ctx.entry.source_dir), "--out", str(ctx.outputs_dir),
                "--work", str(ctx.scratch / "work"))
        env = {"HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch / "tmp"),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
               "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
               "PATH": f"{bin_dir}:{python.parent}:/usr/bin:/bin", "DO_NOT_TRACK": "1"}
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = (Path(paper), ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
              *((interpreter,) if interpreter else ()))
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch / "work", ro=ro,
                          rw=(ctx.outputs_dir, ctx.scratch), sealed=(bin_dir,))

    # Returns: The launch of its run inspector (shim/haskap_agsci_inspect.py: `agsci inspect
    #   start`'s backend and the frontend built at install) on INSPECT_PORT, on the results given
    #   (an earlier run's outputs, its Library files), read-only.
    # Errors: ValueError when no results are given, or its frontend was not built (an
    #   installation from before it was).
    def _prepare_inspect(self, ctx):
        dist = ctx.install_dir / "inspector" / "dist"
        if not (dist / "index.html").is_file():
            raise ValueError("its run inspector's pages are not built in its installation "
                             f"(harness entries install {ctx.entry.id})")
        given = ctx.inputs.get("results") or ctx.inputs.get("library")
        if given is None:
            raise ValueError("its run inspector shows the results you give: an earlier run's "
                             "outputs, or a folder of several")
        results = Path(given)
        if not results.is_dir():
            raise ValueError(f"its results must be a folder: {results}")
        python = ctx.install_dir / "venv" / "bin" / "python"
        (ctx.scratch / "home").mkdir(parents=True, exist_ok=True)
        argv = (str(python), "-m", "haskap_agsci_inspect", "--source", str(ctx.entry.source_dir),
                "--results", str(results), "--dist", str(dist), "--port", str(INSPECT_PORT),
                "--out", str(ctx.outputs_dir))
        env = {"HOME": str(ctx.scratch / "home"), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
               "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
               "PATH": f"{python.parent}:/usr/bin:/bin", "DO_NOT_TRACK": "1"}
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = (results, ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
              *((interpreter,) if interpreter else ()))
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=ro,
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: The settings of Haskap's `docker` (shim/haskap_docker.py) for this run, whose agents
    #   are ``hosts``: what each agent container is given at its own path (Haskap's programs for
    #   the run, the agents' pinned installation and helpers, the checked skills, read-only; the agent's own
    #   writable folders, never the run's whole scratch or outputs, which its scripts mount
    #   for each call themselves), what is hidden or sealed in those, the run's service
    #   sockets, its environment, and the relay to the way out.
    def _containers(self, ctx, hosts, bin_dir, offered, shared) -> dict:
        from adapters._shared.host_agents import HOST_GRANT_ENV, HOST_SEARCH_ENV
        from harness.entries import (
            ask_person,
            broker,
            meter_service,
            rendered_skills,
            signin_hold,
        )

        # Never the orchestrator's own places (its scripts give each call only its folder),
        # except its agents' own folders in its scratch.
        theirs = [Path(ctx.outputs_dir), Path(ctx.scratch), Path(ctx.workspace)]
        agents = Path(ctx.scratch) / "hosts"

        def own(p: Path) -> bool:
            return _within(p, agents) or not any(_within(p, t) or _within(t, p) for t in theirs)

        rw = [Path(p) for h in hosts for p in h.rw if own(Path(p))]
        names = {h.host for h in hosts}
        # (And the folder of the agent's pinned binary, which its wrapper starts.)
        # The relay's native form where it is chosen (Linux, built and current), bound into the
        # container at its own path (the daemon reads it as the jail does: the broker binds it
        # beside this run's helpers' folder).
        from adapters._shared.injail import helper_bin

        native = helper_bin.binary(shared / "way_out_relay.py")
        grants = [HOST_GRANT_ENV, *([HOST_SEARCH_ENV] if ctx.search_token else [])]
        ro = [bin_dir, offered, ctx.install_dir, shared,
              *(Path(h.binary).resolve().parent for h in hosts),
              *(Path(p) for h in hosts for p in h.ro if own(Path(p))), *((Path(native),) if native else ())]
        return {
            "docker": str(broker.DOCKER_SHIM),
            "image": image_tag(),
            "ro": [str(p) for p in dict.fromkeys(ro)],
            "rw": [str(p) for p in dict.fromkeys(rw)],
            "hidden": [str(p) for h in hosts for p in h.hidden],
            "sealed": [str(p) for h in hosts for p in h.sealed],
            "sockets": [broker.RISK_INSIDE, meter_service.SOCKET_INSIDE, ask_person.SOCKET_INSIDE,
                        rendered_skills.SOCKET_INSIDE, signin_hold.SOCKET_INSIDE],
            "headless": str(bin_dir / "headless"),
            "path": [str(bin_dir), str((ctx.install_dir / NODE).parent)],
            "env": {"HASKAP_INJAIL": str(shared), "HASKAP_SKILLS_SEND": "1",
                    **({"CLAUDE_CODE_BIN": str(bin_dir / "claude")}
                       if "claude-code" in names else {}),
                    **({"PI_CODING_AGENT_BIN": str(bin_dir / "pi")} if "pi" in names else {})},
            # Its concept figure's OpenAI calls (Autoillustrate's audits and picture) go to
            # Haskap's proxy, whose address is the same in a container (OPENAI_BASE_URL).
            # S2_API_KEY and OPENALEX_EMAIL (its reference-lookup skill, inside the container)
            # are passed when the orchestrator's own environment has them (by name, never on the
            # command line); absent, the lookups run anonymous, as they do without the account.
            "pass": [*grants, "HASKAP_RISK_SOCKET", rendered_skills.SOCKET_ENV,
                     ask_person.SOCKET_ENV, "OPENAI_BASE_URL", "S2_API_KEY", "OPENALEX_EMAIL"],
            "grants": grants,
            "grant_helper": str(shared / "host_grant.py"),
            "python": IMAGE_PYTHON,
            "relay": str(shared / "way_out_relay.py"),
            "relay_native": native or "",
            "port": broker.PROXY_PORT,
            "way_out": [podman_way_out()[0], podman_way_out()[1]],
        }

    # Returns: Completed when its pipeline ended with every phase it ran done (or degraded, as
    #   it reports them); failed with its own reason otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(ctx.entry_point, "id", "") == "inspect":
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="AI-Scientist-v3's run inspector was served.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"its run inspector ended with status {returncode}.")
        try:
            record = json.loads((ctx.outputs_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        phases = record.get("phases") or {}
        said = ", ".join(f"{k} {v}" for k, v in phases.items()) or "no phase recorded"
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"AI-Scientist-v3 ran its study ({said})."
                                  + host_agents.not_given_said(ctx.scratch))
        why = record.get("error") or f"it exited with status {returncode}"
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"AI-Scientist-v3 ({said}): {why}."
                              + host_agents.not_given_said(ctx.scratch))


RUNNER = _Runner()
