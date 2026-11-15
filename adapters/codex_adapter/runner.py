# adapters/codex_adapter/runner.py
# Purpose: How Haskap starts Codex CLI as a catalog entry (its official pinned binary,
#   unmodified) and reads how it ended. Everything is set through its documented options:
#   `codex exec` headless with JSON events, nothing of the person's own Codex (no user
#   config, no rules, no project instructions, an ephemeral session in a home of its own),
#   its model through a provider pointed at Haskap's proxy with the run's grant token, its
#   own sandbox off because Haskap's jail confines it, its sub-agents, web search, update
#   checks and analytics off, and every shell command checked by Haskap through its
#   PreToolUse hook.
#   Its only skills are those Haskap offers (a skill pack's, harness.entries.packs, or those
#   a host step names from the working copy, harness.host.workspace_skills): one link per
#   skill in $CODEX_HOME/skills, which the pinned 0.160.0 reads as user skills even with
#   --ignore-user-config (its user layer stays, empty; it follows directory links there),
#   that folder bound read-only after its scratch (so nothing can be added to it during the
#   run) and the skills' folders bound read-only. Every other place it reads skills from
#   (codex-rs/ext/skills/src/host_roots.rs, rescanned at every step of a turn) is closed:
#   * the working copy's .agents/skills and .codex/skills (repository skills, read in every
#     folder from the project root down to where it works): its project root is where it
#     works (project_root_markers empty, so no parent folder is read), and both folders
#     there are covered by empty read-only folders (LaunchPlan.hidden), so it reads none
#     and can write none; the working copy's own files there are kept, unseen and unchanged;
#   * $HOME/.agents/skills (user skills; its HOME is its scratch): covered the same way;
#   * $CODEX_HOME/skills/.system (its bundled skills): with skills offered, off; with none,
#     put in place by Haskap from the pinned source with the marker Codex writes
#     (system_skills), so it finds them installed and reads them, read-only, as its own;
#   * /etc/codex/skills (admin skills): not in its jail, whose root is read-only, so it
#     cannot be made there either; plugins (its plugins feature off) and a remote
#     environment's skills (none in a local `codex exec`) give none.
#   It reads a skill with its shell, so through the hook.
#   Project notes from Haskap's memory (the "notes" input) are its global $CODEX_HOME/
#   AGENTS.md; the working copy and its own AGENTS.md are untouched.
#   A pack's MCP servers (harness.entries.packs.mcp_servers) are its only MCP servers, each
#   given by Codex's documented `-c mcp_servers.<name>.*` settings: its command, arguments
#   and variables, the run's display passed on (env_vars; Codex gives a stdio server only a
#   few of its own variables), required to start, only the named tools enabled
#   (enabled_tools), each approved by name (tools.<tool>.approval_mode "approve": Haskap's
#   check is the approval, and with approval "never" Codex would refuse a tool its server
#   does not mark read-only). Codex names an MCP tool to its hooks "mcp__<server>__<tool>"
#   (codex-rs/core/src/tools/handlers/mcp.rs hook_tool_name), as Claude Code does, so each
#   tool that runs code is matched by name and checked by the same hook first. A pack that
#   needs the web (manifest network.fetch or search "haskap") is also given Haskap's web
#   tools the same way (adapters/_shared/web_tool.py); its own web search stays off.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import shutil
from pathlib import Path

from adapters._shared import model_env, skills
from adapters.codex_adapter import system_skills
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
PROVIDER = "haskap"
HOOK_TIMEOUT = 120
# Codex features that would give the model a tool or service outside its shell and file
# edits (provider-run image generation, apps, plugins, a browser, computer use, memories,
# sub-agents...): off, as in Haskap's own Codex sessions (harness.subscription.codex_runtime
# FEATURES_OFF), except what an entry needs to do its work: its shell, its command sessions
# and the hooks Haskap's command check runs through, and code mode, through which every
# model in the pinned Codex's catalogue except gpt-5.5 runs its commands (its catalogue's
# ``tool_mode: code_mode_only``; tests/entries/test_codex_adapter.py).
KEPT_ON = ("hooks", "shell_tool", "unified_exec", "unified_exec_tty", "shell_snapshot",
           "write_stdin_approval", "code_mode", "code_mode_only", "code_mode_host")


def _features_off() -> tuple[str, ...]:
    from harness.subscription.codex_runtime import FEATURES_OFF as ALL

    return tuple(f for f in ALL if f not in KEPT_ON)


FEATURES_OFF = _features_off()


# How long a pack's MCP server may take to start (Blender or Godot opening its window on a
# software-rendered display first) and one of its tool calls (a render) may run, in seconds.
MCP_STARTUP_S = 150
MCP_TOOL_S = 900
# Variables of its own environment Codex passes on to a pack's MCP server beyond its few
# defaults (HOME, PATH, TMPDIR, LANG...): the run's virtual display.
MCP_ENV_PASSED = ("DISPLAY",)


# Returns: The folders of ``cwd`` the pinned Codex reads repository skills from when it
#   works there (with project_root_markers empty, as Haskap runs it, no other folder's): a
#   run that starts it there covers both (LaunchPlan.hidden). Orchestrators that start it in
#   folders of their own cover theirs (adapters/_shared/host_agents.py, ``workdirs``).
def repo_skill_folders(cwd) -> tuple[Path, ...]:
    return (Path(cwd) / ".agents" / "skills", Path(cwd) / ".codex" / "skills")


# Returns: ``v`` as a TOML basic string.
def _toml(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


# Returns: ``items`` as a TOML array of strings.
def _toml_list(items) -> str:
    return "[" + ", ".join(_toml(i) for i in items) + "]"


# Returns: (the `-c` settings giving Codex the MCP servers of the skill pack ``ctx`` runs, its
#   hook entry for their tools that run code, {hook tool name: the argument holding the
#   code}); ([], [], {}) for any other run.
# Errors: ValueError when the pack's server is not installed as pinned.
def _pack_mcp(ctx, hook: str) -> tuple[list[str], list[str], dict]:
    if not ctx.pack:
        return [], [], {}
    from adapters._shared import web_tool
    from harness.entries import packs, registry

    pack = registry.get(ctx.pack)
    # Its own servers, and Haskap's web tools for a pack that needs them (web_tool).
    servers = {**(packs.mcp_servers(pack) if pack is not None else {}),
               **web_tool.servers(ctx)}
    over: list[str] = []
    for name, s in servers.items():
        k = f"mcp_servers.{name}"
        over += [f"{k}.command={_toml(s['command'])}", f"{k}.args={_toml_list(s['args'])}",
                 *(f"{k}.env.{e}={_toml(v)}" for e, v in sorted(s["env"].items())),
                 f"{k}.env_vars={_toml_list(MCP_ENV_PASSED)}",
                 f"{k}.cwd={_toml(ctx.workspace)}", f"{k}.required=true",
                 f"{k}.startup_timeout_sec={MCP_STARTUP_S}",
                 f"{k}.tool_timeout_sec={MCP_TOOL_S}",
                 f"{k}.enabled_tools={_toml_list(s['tools'])}",
                 *(f'{k}.tools.{t}.approval_mode="approve"' for t in s["tools"])]
    code = {f"mcp__{name}__{t}": arg for name, s in servers.items()
            for t, arg in s["code_tools"].items()}
    # Matched by exact name (Codex reads a matcher of letters, digits, "_" and "|" as names).
    entry = ["{matcher=" + _toml("|".join(sorted(code))) + ", hooks=[{type=\"command\", "
             f"command={_toml(hook)}, timeout={HOOK_TIMEOUT}}}]}}"] if code else []
    return over, entry, code


class _Runner:

    def prepare(self, ctx):
        from harness import providers
        from harness.providers import wire
        from harness.runtime import toolchains

        found = toolchains.codex()
        if found is None:
            raise ValueError("the pinned Codex is not installed")
        from harness.runtime import proxy

        a = providers.adapter_of(ctx.model)
        relayed = a is not None and proxy.PLAN_RELAY.get(a.id, {}).get("/responses")
        # Re-hosted on a plan, its Responses requests are answered by the plan's own client
        # (harness.entries.rehost).
        rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
        if a is None or wire.protocol_of(a.id) != wire.OPENAI_RESPONSES \
                and not a.protocol_for("/responses") and not relayed and not rehosted:
            raise ValueError("Codex speaks OpenAI's Responses API, which this connection's "
                             "model does not")
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("Codex needs a task")
        shared = HERE.parent / "_shared" / "injail"
        hook = f"/usr/bin/python3 -I {shared / 'pretooluse_hook.py'} {shared}"
        p = f"model_providers.{PROVIDER}"
        # A pack's MCP servers (MCP for Blender's), only their named tools, each that runs
        # code checked by the same hook first.
        mcp_over, mcp_hooks, code_tools = _pack_mcp(ctx, hook)
        over = [
            f'model_provider="{PROVIDER}"', f'{p}.name="Haskap"',
            f"{p}.base_url={_toml(model_env.base_url(ctx))}", f'{p}.env_key="OPENAI_API_KEY"',
            f'{p}.wire_api="responses"', f"{p}.requires_openai_auth=false",
            f"{p}.supports_websockets=false",
            'approval_policy="never"', 'sandbox_mode="danger-full-access"',
            'web_search="disabled"', "agents.enabled=false",
            "check_for_update_on_startup=false", "analytics.enabled=false",
            'history.persistence="none"', "project_doc_max_bytes=0",
            # Headless: nothing that waits for a person.
            "tools.experimental_request_user_input.enabled=false",
            *(f"features.{f}=false" for f in FEATURES_OFF),
            "features.hooks=true",
            "hooks.PreToolUse=[{matcher=" + _toml("^Bash$") + ", hooks=[{type=\"command\", "
            f"command={_toml(hook)}, timeout={HOOK_TIMEOUT}}}]}}"
            + "".join(", " + h for h in mcp_hooks) + "]",
            # Only the skills Haskap offers (a pack's, or a step's from the working copy),
            # then not its bundled ones; and no parent folder's (its project root is the
            # folder it works in).
            *(["skills.bundled.enabled=false"] if ctx.skills else []),
            "project_root_markers=[]",
            *mcp_over,
        ]
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # Its hooks run only once trusted, unless told this run's hooks are already vetted:
        # the one hook is Haskap's own, shipped with this adapter.
        argv = [str(found["binary"]), "exec", "--json", "--ephemeral", "--ignore-user-config",
                "--ignore-rules", "--skip-git-repo-check", "--color", "never",
                "--dangerously-bypass-hook-trust",
                "-m", bare, "-C", str(ctx.workspace),
                "-o", str(ctx.outputs_dir / "last_message.md")]
        for o in over:
            argv += ["-c", o]
        argv.append(Path(task).read_text(encoding="utf-8"))
        home = ctx.scratch / "codex-home"
        home.mkdir(parents=True, exist_ok=True)
        # The skills offered, or with none its own bundled ones as it would install them
        # (system_skills): its skills folder is read-only to it.
        pack_ro = skills.link(ctx.skills, home / "skills")
        if ctx.skills:
            shutil.rmtree(home / "skills" / system_skills.FOLDER, ignore_errors=True)
        else:
            system_skills.install(ctx.entry.source_dir, home / "skills")
        write_notes(ctx, home)
        # A sound client a program it runs may start (a browser's) keeps its runtime folder in
        # the scratch, never a link to an absolute path there (which what is brought back
        # from a saved machine refuses).
        env = {"HOME": str(ctx.scratch), "CODEX_HOME": str(home), "TMPDIR": str(ctx.scratch),
               "PULSE_RUNTIME_PATH": str(ctx.scratch / "pulse"),
               "LANG": "C.UTF-8", "NO_COLOR": "1", "OPENAI_API_KEY": ctx.proxy_token,
               **({"HASKAP_RISK_SOCKET": ctx.risk_socket} if ctx.risk_socket else {}),
               **({"HASKAP_CODE_TOOLS": json.dumps(code_tools)} if code_tools else {})}
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, shared, *pack_ro),
                          rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch),
                          hidden=(*repo_skill_folders(ctx.workspace),
                                  ctx.scratch / ".agents" / "skills"),
                          sealed=(home / "skills",))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="Codex finished its turn.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"Codex exited with status {returncode}.")


# Writes project notes from Haskap's memory (the "notes" input, harness.entries.step) as its
#   own global AGENTS.md in its $CODEX_HOME ``home``, which the pinned 0.160.0 reads as user
#   instructions whatever --ignore-user-config says (codex-rs/codex-home/src/instructions, the
#   app server's CodexHomeUserInstructionsProvider), never the working copy's AGENTS.md.
# Returns: The file written, or None for a run given no notes.
def write_notes(ctx, home: Path) -> Path | None:
    notes = ctx.inputs.get("notes")
    if notes is None:
        return None
    path = Path(home) / "AGENTS.md"
    path.write_text(Path(notes).read_text(encoding="utf-8"), encoding="utf-8")
    return path


RUNNER = _Runner()
