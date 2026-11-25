# adapters/opencode_adapter/runner.py
# Purpose: How Haskap starts OpenCode as a catalog entry (its project's own pinned release
#   build, unmodified, with the pinned ripgrep its search tools run) and reads how it ended.
#   Everything is set through its documented configuration and variables
#   (services/site/src/docs/content in catalog_upstream/opencode): `opencode run` headless with JSON
#   events and a private server (--standalone), nothing of the person's own OpenCode (its
#   configuration folder, data, cache and state in the run's scratch, a project's own
#   configuration, plugins and skills off, Claude Code's folders not read), its one provider
#   pointed at Haskap's proxy with the run's grant token as its key, every other provider
#   refused by policy, its update checks, sharing, snapshots, model catalogue download,
#   language servers and formatters off, and only its file tools, its shell and its
#   sub-agents offered (web fetch, web search, questions, Code Mode, schedules, artifacts and
#   its own session tools are removed). Every shell command is checked by Haskap first, through
#   Haskap's own OpenCode plugin (plugin/index.js, its documented tool hook), which also keeps
#   the run's grant token out of every shell's environment (its shell hook). A permission it
#   would ask about is refused (a headless run rejects what would ask).
#   Its model: on an API key it speaks the provider's own protocol (Anthropic Messages for
#   Anthropic, Chat Completions for the rest, which the proxy serves for every provider); re-
#   hosted on a plan (harness.entries.rehost) and on OpenRouter it speaks Chat Completions.
#   For a skill pack (harness.entries.packs) the pack's skills are its only skills: a folder
#   of links to them named in its "skills" setting, its built-in skills refused by permission,
#   and the skills' folders bound read-only. That folder and its configuration folder are
#   bound read-only too (LaunchPlan.sealed), so it cannot add a skill or change its settings
#   while it runs.
#   Its sub-agents (its subagent tool, one level deep) run under exactly its own controls:
#   each is a child session of the same server, so in the same jail, with the same plugins
#   (Haskap's checks each child's shell commands too), the same permissions and policies, and
#   the run's one provider and model (the only model its configuration names, so a sub-agent
#   cannot ask for another), through the same way out on the run's grant: their requests are
#   admitted, counted and charged with its own.
#   Project notes from Haskap's memory (the "notes" input) are an AGENTS.md in its scratch,
#   named in its "instructions" setting; the working copy and its own AGENTS.md are untouched.
#   Web search and page reading are Haskap's (adapters/_shared/web_tool.py): its manifest needs
#   Haskap's search, so a run whose settings allow it is given Haskap's fetch and search as a
#   local MCP server in its configuration (mcp.servers, its tools offered directly, not through
#   Code Mode), on the run's search and fetch limits, each search and page recorded; its own
#   web fetch and search stay removed.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import model_env, skills
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
PLUGIN = HERE / "plugin"
# The variable its provider reads the run's grant token from: its own, and never a command's
# (Haskap's plugin leaves it out of every shell's environment: HASKAP_CLIENT_ONLY).
GRANT_ENV = "HASKAP_GRANT"
# The provider id the run's model is named under in its configuration ("haskap/<model>").
PROVIDER = "haskap"
# Its JSON events, kept whole in its scratch for ``interpret``.
EVENTS = "opencode-events.jsonl"
SKILLS = "opencode-skills"
# The folder in its scratch holding project notes from Haskap's memory (AGENTS.md).
NOTES = "haskap-notes"
# Its built-in plugins that are removed (its documented plugin control, "-<id>"): every
# provider integration (their catalogues, sign-ins and local-server probes; the run's one
# provider is configured, not discovered), the tools that would reach past its sandbox or
# wait for a person (web fetch and search, questions, image generation, schedules,
# artifacts, its own session and worktree tools), the model catalogue download
# and cache warming. Its policy plugin and its own Console connection ignore removal, so the
# policies below refuse every provider but the run's.
PLUGINS_OFF = ("opencode.provider.*", "opencode.models.dev", "opencode.warming",
               "opencode.tool.webfetch", "opencode.tool.websearch", "opencode.websearch.*",
               "opencode.tool.question",
               "opencode.tool.image-generate", "opencode.tool.schedule",
               "opencode.tool.artifact", "opencode.tools", "opencode.tools.mcp-resources")
# Its permission rules, in order, the last match winning (docs: permissions): everything its
# remaining tools do is allowed (its jail is what confines it, and Haskap checks every
# command first), what reaches past the sandbox or needs a person is denied, and a skill is
# denied unless it is one of a pack's (added after these).
PERMISSIONS = (
    {"action": "*", "resource": "*", "effect": "allow"},
    *({"action": a, "resource": "*", "effect": "deny"}
      for a in ("execute", "webfetch", "websearch", "question",
                "experimental_image_generate", "skill")),
)
# The environment that turns off its update checks, its model catalogue download, its free
# models, a project's own configuration and Claude Code's folders (packages/cli/src/
# server-process.ts, services/updater.ts).
QUIET = {"OPENCODE_DISABLE_AUTOUPDATE": "1", "OPENCODE_DISABLE_MODELS_FETCH": "1",
         "OPENCODE_DISABLE_FREE_MODELS": "1", "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
         "OPENCODE_DISABLE_CLAUDE_CODE": "1"}
# The session title it would otherwise ask the model for (one more request per run).
TITLE = "Haskap catalog run"


# Returns: (its provider package, the base URL it is given) for ``ctx``: Anthropic Messages
#   for an Anthropic key (the package adds /messages to a base ending in /v1), else Chat
#   Completions at the proxy's root (the package adds /chat/completions).
def _wire(ctx) -> tuple[str, str]:
    from harness import providers
    from harness.providers import wire

    base = model_env.base_url(ctx)
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    a = providers.adapter_of(ctx.model)
    if not rehosted and a is not None and wire.protocol_of(a.id) == wire.ANTHROPIC:
        return "@opencode/ai/providers/anthropic", base + "/v1"
    return "@opencode/ai/providers/openai-compatible", base


# Returns: The token limits Haskap's catalogue records for ``ctx.model`` on its route
#   ({"context", "output"}), or {} when it records none.
def _limits(ctx) -> dict:
    from harness.catalog import capabilities

    route, _, bare = ctx.model.partition("/")
    try:
        c = capabilities.capability(route, bare)
    except Exception:
        return {}
    if c is None or not c.context:
        return {}
    return {"context": c.context, **({"output": c.max_output} if c.max_output else {})}


# Returns: The run's whole OpenCode configuration (its global file; the person's and a
#   project's are never read).
def config(ctx, skill_folder: Path | None = None, notes: Path | None = None) -> dict:
    package, base = _wire(ctx)
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    model = {"name": bare, **({"limit": _limits(ctx)} if _limits(ctx) else {})}
    allowed = [{"action": "skill", "resource": name, "effect": "allow"}
               for name, _p in ctx.skills]
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": f"{PROVIDER}/{bare}",
        "update": "disable", "share": "disabled", "snapshots": False,
        "formatter": False, "lsp": False,
        "plugins": [*(f"-{p}" for p in PLUGINS_OFF), str(PLUGIN)],
        "permissions": [*PERMISSIONS, *allowed],
        "policies": [{"action": "provider.use", "resource": "*", "effect": "deny"},
                     {"action": "provider.use", "resource": PROVIDER, "effect": "allow"}],
        "providers": {PROVIDER: {
            "name": "Haskap", "package": package,
            "settings": {"baseURL": base, "apiKey": "{env:" + GRANT_ENV + "}"},
            "models": {bare: model}}},
        **({"skills": [str(skill_folder)]} if skill_folder is not None else {}),
        **({"instructions": [str(notes)]} if notes is not None else {}),
        **_web(ctx),
        **plugin_parts(ctx),
    }


# Returns: {"agents": ..., "commands": ...} for a run of a pack of several Claude Code plugins
#   (pack.plugins, or a plugin whose agents are given everywhere:
#   harness.entries.packs.role_sets): each plugin's sub-agents as its agents
#   ("<plugin>/<agent>", sub-agents only, their Markdown body their system prompt, no model or
#   permission of their own beyond refusing the shell or edits an agent's tools leave out: an
#   agent only ever narrows what the run allows) and each plugin's slash commands as its
#   commands ("<plugin>:<command>", their body the template, ${CLAUDE_PLUGIN_ROOT} filled in
#   as Claude Code fills it); {} for any other run.
def plugin_parts(ctx) -> dict:
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack) if getattr(ctx, "pack", "") else None
    plugins = packs.role_sets(pack) if pack is not None else ()
    agents, commands = {}, {}
    for p in plugins:
        for f in sorted(p.agents.glob("*.md")) if p.agents is not None else ():
            fm = packs.frontmatter(f)
            if not fm.get("name") or not fm.get("description"):
                continue
            agents[f"{p.name}/{fm['name']}"] = {
                "description": str(fm["description"]), "mode": "subagent",
                "system": packs.body(f),
                **_narrowed(fm.get("tools"), fm.get("disallowedTools"))}
        for f in sorted(p.commands.glob("*.md")) if p.commands is not None else ():
            fm = packs.frontmatter(f)
            commands[f"{p.name}:{f.stem}"] = {
                "template": packs.body(f).replace("${CLAUDE_PLUGIN_ROOT}", str(p.root)),
                **({"description": str(fm["description"])} if fm.get("description") else {})}
    return {**({"agents": agents} if agents else {}),
            **({"commands": commands} if commands else {})}


# Returns: {"permissions": [...]} refusing the shell and edits to an agent whose Claude Code
#   ``tools`` (a list, or names split by commas or spaces) leave them out, or whose
#   ``disallowedTools`` names them; {} for an agent that names none (it has the run's tools).
def _narrowed(tools, refused=None) -> dict:
    if not tools and not refused:
        return {}

    def words(v) -> set[str]:
        return set(v if isinstance(v, list) else str(v or "").replace(",", " ").split())

    names = words(tools) if tools else {"Bash", "Edit", "Write"}
    names -= words(refused)
    deny = ([] if "Bash" in names else ["shell"]) + \
        ([] if names & {"Edit", "Write", "MultiEdit", "NotebookEdit"} else ["edit"])
    return {"permissions": [{"action": a, "resource": "*", "effect": "deny"} for a in deny]} \
        if deny else {}


# Returns: {"mcp": {"servers": ...}} naming Haskap's web tools as a local MCP server for a run
#   that holds a grant for them (web_tool), its tools offered directly; {} for any other run.
def _web(ctx) -> dict:
    from adapters._shared import ask_tool, web_tool

    # Haskap's question to the person too (ask_tool): OpenCode's own limit on one MCP tool
    # call (12 hours) is past the longest a question waits.
    servers = {**web_tool.servers(ctx), **ask_tool.servers(ctx)}
    if not servers:
        return {}
    return {"mcp": {"servers": {
        # (It starts a local server with its own environment over these: the grant's
        # variable emptied, so no server holds the grant token.)
        name: {"type": "local", "command": [s["command"], *s["args"]],
               "environment": {**dict(s["env"]), GRANT_ENV: ""}, "codemode": False}
        for name, s in servers.items()}}}


class _Runner:

    # Returns: The LaunchPlan: its program with the run's configuration in its own
    #   configuration folder, its JSON events written to its scratch.
    # Errors: ValueError when it is not installed as pinned or has no task.
    def prepare(self, ctx):
        from harness.entries import install

        program = install.program(ctx.entry, ctx.install_dir)
        if not program.is_file():
            raise ValueError("the pinned OpenCode is not installed")
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("OpenCode needs a task")
        home, conf = ctx.scratch / "home", ctx.scratch / "opencode-config"
        from adapters._shared import host_agents

        shell = host_agents.write_confined_shell(ctx.scratch / "confined-shell")
        for d in (home, conf):
            d.mkdir(parents=True, exist_ok=True)
        folder, pack_ro = None, ()
        if ctx.skills:
            folder = ctx.scratch / SKILLS
            pack_ro = skills.link(ctx.skills, folder)
        notes = write_notes(ctx)
        (conf / "opencode.json").write_text(json.dumps(config(ctx, folder, notes), indent=2)
                                            + "\n", encoding="utf-8")
        inner = [str(program), "run", "--standalone", "--format", "json", "--title", TITLE,
                 Path(task).read_text(encoding="utf-8")]
        # A shell started as `exec`, the arguments passed as arguments: its events kept whole.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        xdg = ctx.scratch / "xdg"
        env = {
            **QUIET,
            "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "SHELL": "/bin/bash",
            # Its bundled ripgrep first: its search tools find it there and download none.
            "PATH": f"{program.parent}:/usr/bin:/bin",
            "OPENCODE_CONFIG_DIR": str(conf),
            "XDG_CONFIG_HOME": str(xdg / "config"), "XDG_DATA_HOME": str(xdg / "data"),
            "XDG_CACHE_HOME": str(xdg / "cache"), "XDG_STATE_HOME": str(xdg / "state"),
            "HASKAP_STREAM": str(ctx.scratch / EVENTS),
            # The grant token, named only in its configuration's {env:...} (never a key), and
            # kept out of every shell it starts by Haskap's plugin (HASKAP_CLIENT_ONLY).
            GRANT_ENV: ctx.proxy_token,
            "HASKAP_CLIENT_ONLY": GRANT_ENV,
            # The shell Haskap's plugin starts every command in: Haskap's confined shell
            # (host_agents.confined_shell_text), in a folder sealed read-only.
            "HASKAP_CONFINED_SHELL": str(shell),
            **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
        }
        # Its configuration folder (which it watches, and where it would also find skills)
        # and the folder of links to the skills offered: read-only to it, so it can change
        # neither during the run.
        # Haskap's in-jail helpers, read-only: its web tools' server is one (web_tool).
        shared = HERE.parent / "_shared" / "injail"
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, PLUGIN, shared, *pack_ro),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          sealed=(conf, *((folder,) if folder is not None else ()),
                                  shell.parent))

    # Returns: completed when it exited 0 with no error event and every output present;
    #   failed otherwise, saying what it reported.
    def interpret(self, ctx, returncode, outputs, problems):
        seen = events(ctx.scratch / EVENTS)
        steps = sum(1 for e in seen if e.get("type") == "step_finish")
        errors = [e for e in seen if e.get("type") == "error"]
        said = f" in {steps} model requests" if steps else ""
        if returncode == 0 and not problems and not errors and steps:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"OpenCode finished its task{said}.")
        why = ""
        if errors:
            err = errors[-1].get("error")
            why = str(err.get("message") if isinstance(err, dict) else err or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"OpenCode exited with status {returncode}{said}"
                              + (f": {why}" if why else "."))


# Writes project notes from Haskap's memory (the "notes" input, harness.entries.step) as an
#   AGENTS.md in a notes folder of its scratch, which its configuration names in its documented
#   "instructions" setting (packages/core/src/config/plugin/instruction.ts: an explicit request,
#   read even with discovery off), never the working copy's AGENTS.md.
# Returns: The file written, or None for a run given no notes.
def write_notes(ctx) -> Path | None:
    if ctx.inputs.get("notes") is None:
        return None
    path = ctx.scratch / NOTES / "AGENTS.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(Path(ctx.inputs["notes"]).read_text(encoding="utf-8"), encoding="utf-8")
    return path


# Returns: The JSON events of a `run --format json` record, in order ([] when unreadable).
def events(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


RUNNER = _Runner()
