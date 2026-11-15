# adapters/claude_code_adapter/runner.py
# Purpose: How Haskap starts Claude Code as a catalog entry (its official pinned binary,
#   unmodified, its sha256 checked before each start) and reads how it ended. Everything is
#   set through its documented flags and variables: headless (`-p`, stream-json), nothing of
#   the person's own Claude Code (no settings files, no MCP servers but none, no claude.ai
#   connectors, memory or updates), its built-in tools approved by name with web search, web
#   fetch and its own sub-agents off, the run's request bound as its turn limit, and every
#   shell command checked by Haskap through a PreToolUse hook given as flag settings.
#   On a Claude plan it uses its own sign-in (Claude Code's configuration folder, bound in by
#   the broker; Haskap never reads it) and reaches only Anthropic through the run's allow-list
#   gate, as a proxy (HTTPS_PROXY): its TLS session is its own. On an API key it reaches
#   Haskap's model proxy with the run's grant token as its key.
#   Skills: inline shell in a skill (`!` commands, run without its Bash tool) is off, so every
#   command passes the hook. For a skill pack (harness.entries.packs) the pack's skills are
#   its only skills: a plugin folder of links to them is given by --plugin-dir (the pinned
#   2.1.296 loads --plugin-dir skills even with --setting-sources "", which turns off its
#   user, project and --add-dir skills), its bundled skills are off, the skills' folders and
#   the plugin folder itself are bound read-only (so nothing can be added to it during the
#   run), and its Skill tool is allowed. Skills an earlier host step wrote into
#   the working copy (harness.host.workspace_skills, copied read-only by Haskap) are offered
#   the same way, as the plugin "workspace". A pack's MCP servers (harness.entries.packs
#   .mcp_servers) are its only MCP servers, given by --mcp-config with only their named tools
#   allowed; each of their tools that runs code is checked first by the same hook. A pack
#   that needs the web (manifest network.fetch or search "haskap") is also given Haskap's
#   web tools the same way (adapters/_shared/web_tool.py): its own WebFetch stays off.
#   Project notes from Haskap's memory (the "notes" input) are a CLAUDE.md in its scratch,
#   given by --append-system-prompt-file; the working copy and its own CLAUDE.md are untouched.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import model_env, skills
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
HOOK_TIMEOUT = 120
# The built-in tools it is allowed (code.claude.com/docs/en/settings, tools available to
# Claude): reading, searching, editing and its shell. Anything else asks, and in dontAsk
# mode what asks is refused.
TOOLS = ("Bash", "Read", "Edit", "Write", "MultiEdit", "Glob", "Grep", "LS", "NotebookEdit",
         "TodoWrite")
# Off whatever the mode: web search and fetch (the run's search is through Haskap, and its
# sandbox reaches no web), and its own sub-agents.
DENIED = ("WebSearch", "WebFetch", "Agent", "Task")
# The most model requests one run of it may make unless the run says otherwise.
MAX_TURNS = 60
STREAM = "claude-stream.jsonl"
# The plugin folder in its scratch that names a skill pack's skills to it. The plugin is
# named by the pack's id, so its skills are "<pack>:<skill>", as the pack's own plugin names
# them ("superpowers:test-driven-development").
PACK_PLUGIN = "skill-pack"
# The plugin's name for skills an earlier host step wrote into the working copy
# (harness.host.workspace_skills), offered the same way: "workspace:speckit-plan".
WORKSPACE_PLUGIN = "workspace"
# The folder in its scratch holding project notes from Haskap's memory (CLAUDE.md).
NOTES = "haskap-notes"


class _Runner:

    def prepare(self, ctx):
        from harness.subscription import claude_code as cc
        from harness.subscription import claude_runtime

        found = cc.installed()
        if found is None:
            raise ValueError("the pinned Claude Code is not installed")
        why = cc.binary_refusal(found)
        if why:
            raise ValueError(why)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Claude Code needs a task")
        plan = ctx.connection == "claude_sub"
        if plan:
            if claude_runtime.credit_billed(bare):
                raise ValueError(f"{bare} would be billed to usage credits on a Claude plan")
            status = cc.auth_status()
            if not status.get("loggedIn") or status.get("authMethod") != cc.SUBSCRIPTION_METHOD \
                    or status.get("apiKeySource"):
                raise ValueError("Claude Code is not signed in with a Claude account (run its "
                                 "own sign-in from Settings, Model providers)")
        shared = HERE.parent / "_shared" / "injail"
        hook = f"/usr/bin/python3 -I {shared / 'pretooluse_hook.py'} {shared}"
        settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT}]}]},
            "disableSkillShellExecution": True}
        stream = ctx.scratch / STREAM
        tools, pack_args, pack_ro = TOOLS, [], ()
        if ctx.skills:
            plugin = ctx.scratch / PACK_PLUGIN
            (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
            (plugin / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": ctx.pack or WORKSPACE_PLUGIN}), encoding="utf-8")
            pack_ro = skills.link(ctx.skills, plugin / "skills")
            tools, pack_args = (*TOOLS, "Skill"), ["--plugin-dir", str(plugin)]
        # A pack's MCP servers (MCP for Blender's): given by --mcp-config, only their named
        # tools allowed, and each tool that runs code checked by the same hook first.
        mcp_args, code_tools = _pack_mcp(ctx, settings, hook)
        tools = (*tools, *mcp_args[2:])
        inner = [str(found["binary"]), "-p", Path(task).read_text(encoding="utf-8"),
                 "--output-format", "stream-json", "--verbose", "--model", bare,
                 "--setting-sources", "", "--settings", json.dumps(settings),
                 *mcp_args[:2], "--strict-mcp-config", "--permission-mode", "dontAsk",
                 "--allowedTools", ",".join(tools), "--disallowedTools", ",".join(DENIED),
                 "--max-turns", str(MAX_TURNS), *pack_args, *_notes_args(ctx)]
        # Its stream (every message with its usage) kept whole in its scratch for
        # ``interpret``: a shell started as `exec`, the arguments passed as arguments.
        argv = ["/bin/sh", "-c", 'exec "$@" > "$HASKAP_STREAM"', "sh", *inner]
        home = ctx.scratch / "home"
        home.mkdir(parents=True, exist_ok=True)
        # A sound client a program it runs may start (a browser's) keeps its runtime folder in
        # the scratch, never a link to an absolute path there (which what is brought back
        # from a saved machine refuses).
        env = {**cc.QUIET, "HOME": str(home), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
               "PULSE_RUNTIME_PATH": str(ctx.scratch / "pulse"),
               "TERM": "dumb", "NO_COLOR": "1", "HASKAP_STREAM": str(stream),
               "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
               **({"CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1"} if ctx.skills else {}),
               **({"HASKAP_CODE_TOOLS": json.dumps(code_tools), "MCP_TIMEOUT": "90000"}
                  if mcp_args else {})}
        rw = [ctx.workspace, ctx.outputs_dir, ctx.scratch]
        if plan:
            config = cc.config_dir()
            env["CLAUDE_CONFIG_DIR"] = str(config)
            out = f"http://127.0.0.1:{ctx.proxy_port}"
            # Loopback stays local: an app the entry starts in its own jail is reached
            # directly, never through the gate.
            env.update(HTTPS_PROXY=out, HTTP_PROXY=out, NO_PROXY="127.0.0.1,localhost")
            rw.append(config)
        else:
            env["CLAUDE_CONFIG_DIR"] = str(ctx.scratch / "config")
            (ctx.scratch / "config").mkdir(parents=True, exist_ok=True)
            env.update(model_env.for_manifest(ctx))
            if ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost":
                # Re-hosted on another plan: its side requests (titles, summaries) go to
                # the same model, not to a Claude model the plan does not serve.
                env.update({k: bare for k in ("ANTHROPIC_SMALL_FAST_MODEL",
                                              "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                              "ANTHROPIC_DEFAULT_SONNET_MODEL",
                                              "ANTHROPIC_DEFAULT_OPUS_MODEL")})
        # The plugin folder naming the skills offered is read-only to it, so it cannot add a
        # skill (or a hook, a command, an agent) to it while it runs.
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro), rw=tuple(rw),
                          sealed=(ctx.scratch / PACK_PLUGIN,) if ctx.skills else ())

    def interpret(self, ctx, returncode, outputs, problems):
        result = _result(ctx.scratch / STREAM)
        turns = result.get("num_turns")
        said = f" in {turns} model requests" if isinstance(turns, int) else ""
        if returncode == 0 and not problems and result and not result.get("is_error"):
            return Outcome(status="completed", outputs=outputs,
                           detail=f"Claude Code finished its task{said}.")
        why = str(result.get("subtype") or result.get("result") or "")[:500]
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Claude Code exited with status {returncode}{said}"
                              + (f": {why}" if why else "."))


# Returns: (["--mcp-config", <file>, then each allowed tool's name], {tool: the argument
#   holding its code}) for the MCP servers of the skill pack ``ctx`` runs (written to its
#   scratch, as Claude Code's --mcp-config takes them), adding a PreToolUse entry for the
#   tools that run code to ``settings``; ([], {}) for any other run.
# Errors: ValueError when the pack's server is not installed as pinned.
def _pack_mcp(ctx, settings: dict, hook: str) -> tuple[list[str], dict[str, str]]:
    if not ctx.pack:
        return [], {}
    from adapters._shared import web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack)
    # Its own servers, and Haskap's web tools for a pack that needs them (web_tool).
    servers = {**(packs.mcp_servers(pack) if pack is not None else {}),
               **web_tool.servers(ctx)}
    if not servers:
        return [], {}
    config = ctx.scratch / "pack-mcp.json"
    config.write_text(json.dumps({"mcpServers": {
        name: {"type": "stdio", "command": s["command"], "args": s["args"], "env": s["env"]}
        for name, s in servers.items()}}), encoding="utf-8")
    allowed = [f"mcp__{name}__{t}" for name, s in servers.items() for t in s["tools"]]
    code = {f"mcp__{name}__{t}": arg for name, s in servers.items()
            for t, arg in s["code_tools"].items()}
    if code:
        settings["hooks"]["PreToolUse"].append({"matcher": "|".join(sorted(code)), "hooks": [
            {"type": "command", "command": hook, "timeout": HOOK_TIMEOUT}]})
    return ["--mcp-config", str(config), *allowed], code


# Returns: ["--append-system-prompt-file", <its CLAUDE.md>] for a run given project notes from
#   Haskap's memory (the "notes" input, harness.entries.step): written as CLAUDE.md in a notes
#   folder of its scratch, never the working copy, and added to its system prompt by its
#   documented flag, so the person's own CLAUDE.md is neither read differently nor changed;
#   [] for a run with none.
def _notes_args(ctx) -> list[str]:
    notes = ctx.inputs.get("notes")
    if notes is None:
        return []
    folder = ctx.scratch / NOTES
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "CLAUDE.md"
    path.write_text(Path(notes).read_text(encoding="utf-8"), encoding="utf-8")
    return ["--append-system-prompt-file", str(path)]


# Returns: The last ``result`` message of a stream-json record, or {}.
def _result(path: Path) -> dict:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    for line in reversed(lines):
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("type") == "result":
            return msg
    return {}


RUNNER = _Runner()
