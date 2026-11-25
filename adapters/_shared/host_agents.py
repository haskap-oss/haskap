# adapters/_shared/host_agents.py
# Purpose: Gives an orchestrator entry (one that starts coding agents as its own
#   sub-processes, such as Bernstein or Gas Town) Haskap's host agents, Claude Code and Codex,
#   with exactly the controls each has when it runs as an entry of its own. The orchestrator
#   runs its agents by command name ("claude", "codex") from its PATH, as each project
#   documents; the first folder on that PATH holds one small wrapper per host, written for
#   this run, that starts the host's pinned binary with:
#   * the environment and the flags the host's own adapter gives it (its runner's
#     ``prepare``, called here for the same connection, model and grant): its model through
#     Haskap's proxy on the run's grant token, or on the Claude plan its own sign-in through
#     the allow-list gate; nothing of the person's own settings, MCP servers or skills; web
#     search and fetch off; and every shell command checked by Haskap's PreToolUse hook,
#     whose risk socket the wrapper names whatever environment the orchestrator passes on;
#     neither its own grant token nor the orchestrator's (which reaches it in the environment
#     the orchestrator passes on) in any command it runs (without_grant_in_commands);
#     but none of the host's own sub-agents (without_subagents): the orchestrator is what runs
#     agents, each held to its own turn limit or meter; the grant token itself read from the
#     orchestrator's environment (HOST_GRANT_ENV), or where the orchestrator gave its agent a
#     filtered environment of its own (Bernstein's), from the orchestrator's own process
#     (injail/host_grant.py);
#   * then the orchestrator's own arguments (its prompt, model, output format...), unchanged.
#   What an orchestrator runs itself on its agents' work (a test command, its git) goes
#   through Haskap's tool shell, without its grant (orchestrator_commands_env).
#   The flags each host's adapter decides per run (its prompt, model, output file, turn
#   limit, permission mode) are the orchestrator's to give and are left out.
#   An orchestrator's own arguments come after these flags, so one that names a flag again
#   (Ralph Orchestrator's `--setting-sources user,project,local`) would override it: its
#   adapter gives such flags again after the orchestrator's, by the orchestrator's documented
#   configuration (adapters/ralph_orchestrator_adapter/runner.py, ``backend``).
#   Two per-orchestrator options, given by the orchestrator's ADAPTER (never by the
#   orchestrator, whose arguments only reach the agent through the wrapper):
#   * ``interactive``: the orchestrator also runs its agent as an interactive session (Gas
#     Town drives each of its agents in a tmux pane); such a session gets exactly the
#     flags and environment of a headless one, and the agent's maintenance subcommands
#     (update, mcp, config, login...) are refused. For Codex, the interactive terminal (its
#     TUI) is offered only in a jail whose login shell is Haskap's checked shell
#     (``Hosted.login_shell``, which the orchestrator's adapter gives as its LaunchPlan's
#     ``login_shell``): the TUI's "!command" escape runs a command with no hook, through
#     that login shell, so there every command line is checked before it runs
#     (injail/checked_shell.py). Its wrapper starts the TUI only when the jail's
#     /etc/passwd names that shell, and with what `codex exec`'s exec-only controls do
#     made another way: its configuration file read-only (only the folders it works in,
#     trusted, so it asks nothing) and its rules folder empty and read-only, each folder it
#     works in without a .codex of its own (so trust loads nothing), its shell snapshot off;
#   * ``workdirs``: the folders of its own the orchestrator starts Codex in (Bernstein's
#     attempt worktrees, Ralph's review folder), beside the working copy. Codex reads the
#     repository skills of the folder it works in (adapters/codex_adapter/runner.py,
#     repo_skill_folders), so those of each are covered as in a run of Codex itself
#     (``hidden``, which the orchestrator's adapter adds to its own LaunchPlan with
#     ``sealed``), and the wrapper starts `codex exec` only in one of them: in any other
#     folder it refuses, naming why;
#   * ``own_jail``: the agent runs in a jail of its own, with only its own connection's
#     grant and way out (a run with two connections: harness.entries.agent_jails); its
#     wrapper in the orchestrator's jail holds neither and only relays the orchestrator's
#     arguments to Haskap, which checks them as the wrapper below would and starts it there;
#     ``agent_jail`` gives the jail the orchestrator's adapter adds to its LaunchPlan;
#   * ``hooks``: Claude Code hooks the orchestrator's own workflow needs (Gas Town's
#     `gt prime --hook` at session start), merged into the one --settings the wrapper
#     passes, after Haskap's own. Only events whose hooks add context or record are
#     allowed (EXTRA_HOOK_EVENTS): never PreToolUse or a permission request, so no added
#     hook can allow a tool or a command Haskap's controls refuse.
# Used by: adapters/bernstein_adapter/runner.py, adapters/gastown_adapter/runner.py,
#   adapters/ralph_orchestrator_adapter/runner.py; tests/entries/test_bernstein_adapter.py
#   and tests/entries/test_ralph_orchestrator_adapter.py check the wrappers carry each host
#   adapter's controls.

from __future__ import annotations

import dataclasses
import json
import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path

# Where Haskap's socket for the Claude plan's sign-in is in an orchestrator's jail
# (harness.entries.signin_hold.SOCKET_INSIDE).
SIGNIN_SOCKET = "/run/haskap-signin.sock"
# The command name each host agent is run by.
COMMANDS = {"claude-code": "claude", "codex": "codex"}
# The plan whose own client each host is: on that plan it is the one that may be used.
PLAN_HOST = {"claude_sub": "claude-code", "chatgpt_sub": "codex"}

# Flags of each host's own adapter that are decided per run, and left to the orchestrator:
# those that take a value, and those that do not. Every other flag its adapter gives is kept.
_PER_RUN = {
    # Its permission mode and allowed tools are controls, not per-run: the wrapper keeps the
    # adapter's own (dontAsk, Haskap's tool list), and an orchestrator's are dropped
    # (_OVERRIDES), so a sub-agent never falls back to Claude Code's default mode.
    "claude-code": ({"-p", "--output-format", "--model", "--max-turns", "--plugin-dir"},
                    {"--verbose"}),
    "codex": ({"-m", "-C", "-o"}, {"--json"}),
}
# Claude Code's tools for its own sub-agents (Agent; Task in older versions).
AGENT_TOOLS = ("Agent", "Task")
# Flags of each host's adapter that take a value (to walk its arguments in pairs).
_VALUED = {
    "claude-code": {"-p", "--output-format", "--model", "--setting-sources", "--settings",
                    "--permission-mode", "--allowedTools", "--disallowedTools", "--max-turns",
                    "--plugin-dir"},
    "codex": {"--color", "-m", "-C", "-o", "-c"},
}
# Variables of a host adapter's environment that belong to one run of it alone.
_PER_RUN_ENV = frozenset({"HASKAP_STREAM"})
# Variables of its environment that describe a terminal it does not have when headless: an
# interactive session keeps the terminal it was started in (a tmux pane's).
_TERMINAL_ENV = ("TERM", "NO_COLOR")
# Claude Code hook events an orchestrator's adapter may add hooks for: hooks of these events
# add context or record (and a Stop hook may ask the session to go on), but cannot allow a
# tool, a command or a permission. PreToolUse and PermissionRequest stay Haskap's alone.
EXTRA_HOOK_EVENTS = frozenset({"SessionStart", "SessionEnd", "UserPromptSubmit", "PreCompact",
                               "Stop", "SubagentStop", "PostToolUse", "Notification"})
# Claude Code's maintenance subcommands, refused in a session an orchestrator starts: none is
# a session, and some would change its installation or configuration.
_SUBCOMMANDS = ("mcp", "config", "doctor", "update", "upgrade", "install", "migrate-installer",
                "setup-token", "plugin", "plugins", "auth", "login", "logout")


# One host agent made ready for an orchestrator's run.
@dataclass(frozen=True)
class Hosted:
    host: str           # the host entry's id: "claude-code" or "codex"
    command: str        # the name the orchestrator runs it by
    binary: Path        # its pinned binary
    flags: tuple[str, ...]
    env: dict[str, str]
    bin_dir: Path       # the folder holding its wrapper, first on the orchestrator's PATH
    ro: tuple[Path, ...]
    rw: tuple[Path, ...]
    # Its interactive sessions get the same controls as its headless ones (Claude Code).
    interactive: bool = False
    # Its sessions are kept (in the run's own files) though the orchestrator asks for none
    # (--no-session-persistence): Haskap's meter counts their requests from them.
    keep_sessions: bool = False
    # Folders its jail must cover and bind read-only (its own adapter's LaunchPlan.hidden
    # and .sealed, and for Codex each of ``workdirs``' repository skill folders): the
    # orchestrator's adapter adds them to its own LaunchPlan.
    hidden: tuple[Path, ...] = ()
    sealed: tuple[Path, ...] = ()
    # The only folders Codex is started in (the working copy and ``workdirs``); () for
    # Claude Code.
    workdirs: tuple[Path, ...] = ()
    # It runs in a jail of its own (``own_jail``): its wrapper only relays to Haskap, and
    # ``ro``/``rw``/``hidden``/``sealed`` are its own jail's, never the orchestrator's.
    own_jail: bool = False
    # The run's model, pinned (Claude Code, ``pin_model``): every session gets
    # ``--model <it>`` as a control and an orchestrator's own --model is dropped, so no
    # session of the orchestrator can ask for another model (Gas Town's cost tiers would).
    pin_model: str = ""
    # The folder (under each call's own folder) where the orchestrator writes the skills it
    # renders for its agents (AI-Scientist-v3's ".claude/skills"), or "": before each call
    # the wrapper has Haskap check and record them (harness.entries.rendered_skills, through
    # injail/skills_client.py) and offers only the checked copy, read-only, by --plugin-dir;
    # a skill Haskap refuses stops the call. Claude Code only.
    rendered_skills: str = ""
    # On the Claude plan in the orchestrator's jail: each Claude Code it starts first asks
    # Haskap for the plan's sign-in (injail/signin_hold.py, harness.entries.signin_hold), so
    # one Claude Code of the account at a time is where it may renew the stored sign-in.
    signin: bool = False
    # An interactive Codex: Haskap's checked shell (write_checked_shell), which the
    # orchestrator's LaunchPlan must give as its ``login_shell``; its folder is in ``sealed``.
    login_shell: Path | None = None
    # Variables of ``env`` holding the run's grant token that the wrapper sets from the
    # orchestrator's environment ({name: HOST_GRANT_ENV}), so the token is never written into
    # the wrapper, which any program in the jail could read: the orchestrator's adapter adds
    # ``orchestrator_env`` to its LaunchPlan's environment.
    env_refs: dict[str, str] = field(default_factory=dict)

    # Returns: What the orchestrator's environment must hold for the wrapper (the grant token
    #   under HOST_GRANT_ENV, kept out of every command its agents run).
    @property
    def orchestrator_env(self) -> dict[str, str]:
        token = next((self.env[k] for k in self.env_refs), "")
        return {HOST_GRANT_ENV: token} if token else {}


# Returns: The host agent among ``offered`` that serves ``ctx``'s connection: the plan's own
#   client on a plan whose client is one of them, else the one whose protocol the run's
#   model speaks (Messages: Claude Code; the Responses API: Codex), else the first offered
#   (re-hosted or translated, which answers either).
# Errors: ValueError when none of ``offered`` can serve it.
def choose(ctx, offered: tuple[str, ...]) -> str:
    if ctx.connection in PLAN_HOST:
        host = PLAN_HOST[ctx.connection]
        if host not in offered:
            raise ValueError(f"its plan's own client ({host}) is not one of its agents")
        return host
    route = ctx.entry.manifest.models.connections.get(ctx.connection)
    if route == "proxy":
        from harness import providers
        from harness.providers import translation

        a = providers.adapter_of(ctx.model)
        paths = {"claude-code": translation.MESSAGES_PATH, "codex": translation.RESPONSES_PATH}
        ways = {h: translation.way(a, paths[h]) for h in offered if h in paths}
        # The agent whose protocol the provider speaks; else one whose requests Haskap's proxy
        # translates (harness.providers.translation), Claude Code first.
        for want in (translation.DIRECT, translation.VIA_CHAT, translation.VIA_MESSAGES):
            for h in ("claude-code", "codex"):
                if ways.get(h) == want:
                    return h
        raise ValueError(f"Haskap cannot carry the requests of any of its agents "
                         f"({', '.join(offered)}) to {ctx.model}")
    return offered[0]


# Returns: Host ``host`` ready for ``ctx``'s orchestrator: its own adapter's launch for this
#   connection, model and grant, reduced to the controls (``flags``, ``env``), and its
#   wrapper written as ``bin_dir``/<command>. The orchestrator's adapter may ask for
#   ``interactive`` sessions to be controlled too and add ``hooks`` ({event: [Claude Code
#   hook entries]}, EXTRA_HOOK_EVENTS only), both for Claude Code.
#   For Codex, ``workdirs`` are the folders of its own the orchestrator starts it in.
# Errors: ValueError when the host is not listed or installed as pinned, or its own adapter
#   refuses this connection (a plan not signed in, a model it cannot use), or the options
#   are not for this host or the hooks are not allowed (_checked_hooks).
def prepare(ctx, host: str, bin_dir: Path, *, interactive: bool = False,
            hooks: dict | None = None, workdirs: tuple[Path, ...] = (),
            own_jail: bool = False, pin_model: str = "",
            rendered_skills: str = "", keep_sessions: bool = False) -> Hosted:
    from harness.entries import install, registry
    from harness.entries import run as entry_run

    entry = registry.get(host)
    if entry is None:
        raise ValueError(f"its agent {host} is not a catalog entry here")
    installed = install.installed(entry)
    if installed is None:
        raise ValueError(f"its agent {entry.manifest.name} is not installed as pinned")
    point = next(p for p in entry.manifest.entry_points if p.id == "change")
    if own_jail and interactive:
        raise ValueError("an interactive session runs in the orchestrator's jail, not its own")
    # An agent in a jail of its own keeps its files beside the orchestrator's scratch, never
    # in it: the orchestrator's jail does not bind them.
    scratch = (ctx.scratch.parent / f"{ctx.scratch.name}.agents" / host if own_jail
               else ctx.scratch / "hosts" / host)
    scratch.mkdir(parents=True, exist_ok=True)
    # Its own adapter needs a task to build its command; the orchestrator gives its own.
    placeholder = scratch / "task.md"
    placeholder.write_text("(the orchestrator gives this agent its task)\n", encoding="utf-8")
    # The orchestrator's files from the person's Library (its "library" input, outside every
    # working copy): its agents may read them too, read-only (Claude Code's --add-dir).
    library = ctx.inputs.get("library")
    host_ctx = dataclasses.replace(
        ctx, entry=entry, entry_point=point, install_dir=installed, scratch=scratch,
        inputs={"task": placeholder, **({"library": library} if library is not None else {})},
        skills=(), pack="")
    plan = entry_run.load_runner(entry).prepare(host_ctx)
    if library is not None and Path(library) not in plan.ro:
        plan = dataclasses.replace(plan, ro=(*plan.ro, Path(library)))
    if (hooks or pin_model or rendered_skills) and host != "claude-code":
        raise ValueError(f"added hooks, a pinned model and rendered skills are for Claude "
                         f"Code, not {host}")
    if rendered_skills and (interactive or own_jail):
        raise ValueError("rendered skills are offered to headless calls in the orchestrator's "
                         "jail")
    binary, flags = _controls(host, list(plan.argv))
    # An orchestrator's agent has no sub-agents of its own: the orchestrator is the one that
    # runs agents, each bounded by its own turn limit or meter.
    flags, env = without_subagents(host, flags, plan.env)
    if hooks:
        flags = with_hooks(flags, hooks)
    env = {k: v for k, v in env.items() if k not in _PER_RUN_ENV}
    # The orchestrator's own grant reaches the agent in the environment it passes on (the
    # wrapper exports over it): kept out of the agent's commands as its own grant is.
    flags, env = without_grant_in_commands(host, flags, env, orchestrator_grant_env(ctx))
    if rendered_skills:
        # The checked skills are its only skills: Claude Code's own bundled ones are off, and
        # its Skill tool is allowed so it can use them.
        flags = _with_skill_tool(flags)
        env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] = "1"
    if ctx.risk_socket:
        env["HASKAP_RISK_SOCKET"] = ctx.risk_socket
    # A tool the agent runs (curl to the orchestrator's own server, git) reaches loopback
    # directly, never through the gate.
    if "HTTPS_PROXY" in env:
        env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    hidden, dirs = tuple(plan.hidden), ()
    if host == "codex":
        from adapters.codex_adapter.runner import repo_skill_folders

        dirs = tuple(dict.fromkeys((Path(ctx.workspace), *map(Path, workdirs))))
        hidden = tuple(dict.fromkeys((*hidden, *(f for d in dirs
                                                 for f in repo_skill_folders(d)))))
    elif workdirs:
        raise ValueError(f"the folders an agent is started in are given for Codex, not {host}")
    # Its own launch's login shell (Codex's: Haskap's confined shell, its folder among its
    # sealed ones), which the orchestrator's LaunchPlan gives as its own; an interactive
    # Codex's is the checked shell instead (below), which confines each line as well.
    sealed, login_shell = tuple(plan.sealed), plan.login_shell
    if host == "codex" and interactive:
        # Its terminal's commands go through Haskap's checked shell, the jail's login shell;
        # what --ignore-user-config and --ignore-rules do for `codex exec` (which the TUI
        # does not take), its empty, read-only configuration file and rules folder do; each
        # folder it works in has no .codex of its own (project configuration, hooks, rules).
        login_shell = write_checked_shell(bin_dir.parent / "checked-shell")
        codex_home = Path(env["CODEX_HOME"])
        config = codex_home / "config.toml"
        config.unlink(missing_ok=True)
        # Each folder it works in trusted, so it opens there with no question; trust loads
        # nothing from it, whose .codex (project configuration, hooks, rules) is hidden.
        trusted = dict.fromkeys(g for d in dirs for g in (os.path.abspath(d),
                                                          os.path.realpath(d)))
        config.write_text("# Haskap: Codex's settings are its command line's (read-only).\n" + "".join(
            f"[projects.{json.dumps(d)}]\ntrust_level = \"trusted\"\n" for d in trusted),
            encoding="utf-8")
        sealed = (*sealed, login_shell.parent, config)
        hidden = tuple(dict.fromkeys((*hidden, codex_home / "rules",
                                      *(Path(d) / ".codex" for d in dirs))))
    hosted = Hosted(host=host, command=COMMANDS[host], binary=Path(binary), flags=flags,
                    env=env, bin_dir=bin_dir, ro=tuple(plan.ro), rw=tuple(plan.rw),
                    interactive=interactive, hidden=hidden, sealed=sealed,
                    login_shell=login_shell,
                    workdirs=dirs, own_jail=own_jail, pin_model=pin_model,
                    rendered_skills=rendered_skills, keep_sessions=keep_sessions,
                    signin=host == "claude-code" and ctx.connection == "claude_sub"
                    and not own_jail,
                    # The grant token, from the orchestrator's environment (HOST_GRANT_ENV).
                    env_refs={k: HOST_GRANT_ENV for k, v in env.items()
                              if ctx.proxy_token and v == ctx.proxy_token})
    write_wrapper(hosted)
    return hosted


# Returns: The most model requests the whole run of an orchestrator may make, for Haskap's meter
#   (LaunchPlan.meter_bound), when one of ``agents`` ((host, connection) pairs) is a plan's own
#   client, whose requests pass no proxy: the number the person chose. 0 for any other run: a
#   run through the proxy is held there, Recommended is each agent's own turn limit, and with no
#   limit nothing is.
def meter_bound(ctx, agents) -> int:
    from harness.entries import registry, support

    n = ctx.request_limit
    if not isinstance(n, int):
        return 0
    for host, connection in agents:
        e = registry.get(host)
        if e is not None and support.NATIVE_WAY.get(connection) == "gate" \
                and e.manifest.models.connections.get(connection) == "native":
            return n
    return 0


# Returns: The keyword arguments of ``prepare`` that have ``host``'s sessions report their model
#   requests to Haskap's meter, for a run it bounds (``bound``, meter_bound); {} for any other.
#   (A hook may add a count: it cannot allow a tool or a command, _checked_hooks.)
def metered(host: str, bound: int) -> dict:
    if not bound or host != "claude-code":
        return {}
    from harness.entries import meter_service

    hook = Path(__file__).resolve().parent / "injail" / "meter_hook.py"
    run = [{"type": "command", "timeout": 60,
            "command": f"/usr/bin/python3 -I {hook} {meter_service.SOCKET_INSIDE}"}]
    return {"keep_sessions": True, "hooks": {
        "PostToolUse": [{"matcher": "*", "hooks": run}], "Stop": [{"hooks": run}],
        "SubagentStop": [{"hooks": run}], "SessionEnd": [{"hooks": run}]}}


# Seconds an orchestrator's program has to end its agents at the limit and keep what they made.
METER_GRACE = 20

# The variable of an orchestrator's environment its agents' wrappers read the run's grant token
# from (Hosted.env_refs, orchestrator_env).
HOST_GRANT_ENV = "HASKAP_HOST_GRANT"


# Returns: The variables of an orchestrator's environment (``ctx``, its own run) that hold its
#   grant token: HOST_GRANT_ENV (its agents' wrappers read it) and its manifest's key variable
#   (models.env.key), when it has one.
def orchestrator_grant_env(ctx) -> tuple[str, ...]:
    key = str(getattr(ctx.entry.manifest.models.env, "key", "") or "")
    return (HOST_GRANT_ENV, *((key,) if key else ()))


# Returns: (``flags``, ``env``) of host ``host``'s launch with the variables ``names`` also
#   kept out of every command it runs, as its own grant's variable is: for Claude Code named
#   in HASKAP_CLIENT_ONLY (its tool shell leaves them out), for Codex added to its shell
#   environment policy's exclude.
def without_grant_in_commands(host: str, flags: tuple[str, ...], env: dict,
                              names: tuple[str, ...]) -> tuple[tuple[str, ...], dict]:
    out, env = list(flags), dict(env)
    if not names:
        return tuple(out), env
    if host == "claude-code":
        have = [n for n in str(env.get("HASKAP_CLIENT_ONLY") or "").split(",") if n]
        env["HASKAP_CLIENT_ONLY"] = ",".join(dict.fromkeys((*have, *names)))
    elif host == "codex":
        from adapters.codex_adapter import runner as codex

        setting = "shell_environment_policy.exclude"
        for i in range(len(out) - 1):
            if out[i] == "-c" and out[i + 1].split("=", 1)[0] == setting:
                have = json.loads(out[i + 1].split("=", 1)[1])
                out[i + 1] = setting + "=" + codex._toml_list(dict.fromkeys((*have, *names)))
                break
        else:
            raise ValueError("Codex's launch keeps no variable out of its commands")
    return tuple(out), env


# Returns: (``flags``, ``env``) of host ``host``'s own launch with its own sub-agents off, as
#   an orchestrator's agent runs it: Claude Code's Agent and Task tools refused (out of its
#   allowed tools, into its refused ones), its built-in sub-agents off, its meter hooks on
#   its requests (adapters/_shared/injail/meter_hook.py, for a run of the host itself) left
#   out; Codex's multi-agent tools off (agents.enabled false), with its own bundled model
#   catalogue (the run's, written for a run of the host itself, is left out).
def without_subagents(host: str, flags: tuple[str, ...], env: dict) -> tuple[tuple[str, ...],
                                                                             dict]:
    out, env = list(flags), dict(env)
    if host == "claude-code":
        from adapters.claude_code_adapter import runner as cc

        for flag, change in (("--allowedTools", lambda t: [x for x in t if x not in AGENT_TOOLS]),
                             ("--disallowedTools", lambda t: [*t, *(x for x in AGENT_TOOLS
                                                                    if x not in t)])):
            if flag in out:
                i = out.index(flag) + 1
                out[i] = ",".join(change([x for x in out[i].split(",") if x]))
        if "--settings" in out:
            i = out.index("--settings") + 1
            settings = json.loads(out[i])
            own = settings.get("hooks") or {}
            for event in list(own):
                kept = [e for e in own[event] if not any(
                    cc.METER_HOOK in str(h.get("command") or "") for h in e.get("hooks") or [])]
                if kept:
                    own[event] = kept
                else:
                    del own[event]
            out[i] = json.dumps(settings)
        env.pop("CLAUDE_CODE_SUBAGENT_MODEL", None)
        env[cc.BUILTIN_AGENTS_OFF] = "1"
    elif host == "codex":
        kept: list[str] = []
        i = 0
        while i < len(out):
            a, v = out[i], out[i + 1] if i + 1 < len(out) else ""
            if a == "-c" and v.split("=", 1)[0] in ("agents.enabled", "features.multi_agent"):
                kept += [a, v.split("=", 1)[0] + "=false"]
            elif a == "-c" and v.split("=", 1)[0].startswith(("agents.", "model_catalog_json")):
                pass
            elif a == "-c":
                kept += [a, v]
            else:
                kept.append(a)
                i += 1
                continue
            i += 2
        out = kept
    return tuple(out), env


# Returns: Claude Code's control flags ``flags`` with its Skill tool added to its
#   --allowedTools list.
# Errors: ValueError when there is no such list.
def _with_skill_tool(flags: tuple[str, ...]) -> tuple[str, ...]:
    out = list(flags)
    if "--allowedTools" not in out:
        raise ValueError("Claude Code's adapter gives no tool list")
    i = out.index("--allowedTools") + 1
    tools = [t for t in out[i].split(",") if t]
    out[i] = ",".join([*tools, *(("Skill",) if "Skill" not in tools else ())])
    return tuple(out)


# Returns: The jail of its own of ``h`` (prepared with ``own_jail``) on ``connection``, for
#   the orchestrator's LaunchPlan.agent_jails: its own adapter's places less ``keep_out``
#   (folders of the orchestrator's its own adapter would write, which it may not), plus the
#   orchestrator's folders it shares, read-only (``ro``) or writable (``rw``); it may be
#   started only in ``starts`` (for Codex, its workdirs).
def agent_jail(h: Hosted, connection: str, *, ro: tuple[Path, ...] = (),
               rw: tuple[Path, ...] = (), keep_out: tuple[Path, ...] = (),
               starts: tuple[Path, ...] = ()):
    from harness.entries.contract import AgentJail

    mine_rw = tuple(dict.fromkeys((*(p for p in h.rw if p not in keep_out), *rw)))
    mine_ro = tuple(dict.fromkeys((*h.ro, *ro)))
    return AgentJail(host=h.host, command=h.command, connection=connection, binary=h.binary,
                     flags=h.flags, env=dict(h.env), ro=mine_ro, rw=mine_rw, hidden=h.hidden,
                     sealed=h.sealed, workdirs=tuple(starts or h.workdirs))


# Returns: (the binary, the flags to keep) from host ``host``'s own launch ``argv``.
# Errors: ValueError for a launch this does not know how to read.
def _controls(host: str, argv: list[str]) -> tuple[str, tuple[str, ...]]:
    if host == "claude-code":
        if argv[:2] == ["/bin/sh", "-c"] and len(argv) >= 5:
            # /bin/sh -c 'exec "$@" > "$HASKAP_STREAM"' sh BINARY ARGS...
            binary, rest = argv[4], argv[5:]
        elif (len(argv) >= 8 and argv[1] == "-I" and Path(argv[2]).name == "session_notes.py"
              and argv[5] == "--"):
            # On the Claude plan: python3 -I session_notes.py STREAM TASK -- BINARY -p
            #   --input-format stream-json --replay-user-messages ARGS... (its turns read from
            # Haskap's session program). The orchestrator gives its agent its own prompt, so
            # the -p (here with no prompt) and the stream-json input are its run's alone.
            binary, rest = argv[6], argv[7:]
            if rest[:1] != ["-p"]:
                raise ValueError("Claude Code's adapter launch is not the one this reads")
            rest = rest[1:]
            for flag, valued in (("--input-format", True), ("--replay-user-messages", False)):
                if flag in rest:
                    i = rest.index(flag)
                    del rest[i:i + (2 if valued else 1)]
        else:
            raise ValueError("Claude Code's adapter launch is not the one this reads")
    elif host == "codex":
        if len(argv) < 3 or argv[1] != "exec":
            raise ValueError("Codex's adapter launch is not the one this reads")
        # The last argument is its prompt.
        binary, rest = argv[0], argv[2:-1]
    else:
        raise ValueError(f"no host agent {host!r}")
    with_value, alone = _PER_RUN[host]
    kept: list[str] = []
    i = 0
    while i < len(rest):
        a = rest[i]
        takes = a in _VALUED[host]
        if a not in with_value and a not in alone:
            kept.append(a)
            if takes:
                kept.append(rest[i + 1])
        i += 2 if takes else 1
    return binary, tuple(kept)


# Returns: ``hooks`` when an orchestrator's adapter may add them: a mapping of events of
#   EXTRA_HOOK_EVENTS to lists of {"matcher", "hooks": [{"type": "command", "command",
#   "timeout"}]} entries, nothing else.
# Errors: ValueError naming what is not allowed.
def _checked_hooks(hooks: dict) -> dict:
    if not isinstance(hooks, dict):
        raise ValueError("added hooks are a mapping of hook events to entries")
    for event, entries in hooks.items():
        if event not in EXTRA_HOOK_EVENTS:
            raise ValueError(f"an orchestrator's adapter may not add {event!r} hooks: only "
                             f"{', '.join(sorted(EXTRA_HOOK_EVENTS))}")
        if not isinstance(entries, list):
            raise ValueError(f"the {event} hooks are a list of entries")
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) - {"matcher", "hooks"} \
                    or not isinstance(entry.get("matcher", ""), str) \
                    or not isinstance(entry.get("hooks"), list):
                raise ValueError(f"a {event} hook entry is {{'matcher', 'hooks'}} only")
            for h in entry["hooks"]:
                if not isinstance(h, dict) or set(h) - {"type", "command", "timeout"} \
                        or h.get("type") != "command" or not isinstance(h.get("command"), str) \
                        or not isinstance(h.get("timeout", 60), int):
                    raise ValueError(f"a {event} hook is a command hook "
                                     "({'type', 'command', 'timeout'}) only")
    return hooks


# Returns: Claude Code's control flags ``flags`` with ``hooks`` (checked by _checked_hooks)
#   added to the hooks of the one --settings they pass, after Haskap's own, which are kept
#   whole and first.
# Errors: ValueError when the hooks are not allowed, or the flags pass no settings.
def with_hooks(flags: tuple[str, ...], hooks: dict) -> tuple[str, ...]:
    _checked_hooks(hooks)
    out = list(flags)
    if "--settings" not in out:
        raise ValueError("Claude Code's adapter passes no settings to add hooks to")
    at = out.index("--settings") + 1
    settings = json.loads(out[at])
    own = settings.setdefault("hooks", {})
    for event, entries in hooks.items():
        own[event] = [*own.get(event, []), *entries]
    out[at] = json.dumps(settings)
    return tuple(out)


# Options an orchestrator may not pass to a host agent, because they would replace a control
# its adapter set (a host takes a repeated option's last value, so passing them after the
# adapter's would win): each is dropped from the orchestrator's arguments, with its value.
# Per-run options (the prompt, the model, a turn limit) pass, and so does --add-dir: the
# jail bounds every path, and with no setting sources an added folder brings no settings.
_OVERRIDES = {
    "claude-code": (("--setting-sources", "--settings", "--mcp-config", "--disallowedTools",
                     "--disallowed-tools", "--allowedTools", "--allowed-tools",
                     "--permission-mode", "--tools", "--plugin-dir",
                     "--permission-prompt-tool"),
                    ("--strict-mcp-config", "--dangerously-skip-permissions",
                     "--allow-dangerously-skip-permissions")),
    "codex": (("-c", "--config", "-p", "--profile", "-s", "--sandbox", "--enable",
               "--disable"),
              ("--ignore-user-config", "--dangerously-bypass-hook-trust")),
}


# Returns: The sh lines that rebuild "$@" without ``host``'s _OVERRIDES and the valued
#   ``more`` and lone ``more_alone`` (each valued option with its value, written apart, as
#   --opt=value, or attached to its short form: -cvalue).
def _drop_overrides(host: str, more: tuple[str, ...] = (),
                    more_alone: tuple[str, ...] = ()) -> list[str]:
    valued, alone = _OVERRIDES[host]
    valued, alone = (*valued, *more), (*alone, *more_alone)
    joined = "|".join(valued)
    eq = "|".join([*(f"{v}=*" for v in valued),
                   *(f"{v}?*" for v in valued if len(v) == 2 and v[1] != "-")])
    return ["skip=0",
            'for a do shift; if [ "$skip" = 1 ]; then skip=0; continue; fi',
            (f'  case "$a" in {joined}) skip=1; continue;; '
             f'{eq}|{"|".join(alone)}) continue;; esac'),
            '  set -- "$@" "$a"',
            "done"]


# The wrapper's text for ``h``: its environment set, then its binary started with its
# controls and the orchestrator's arguments, less any that would replace a control
# (_OVERRIDES). Claude Code's flags apply to a headless run (-p/--print), and with
# ``h.interactive`` to an interactive session too (its maintenance subcommands refused, its
# terminal variables kept for the session's own terminal); Codex's apply to `codex exec`;
# a version or help check runs as asked, still with the environment; any other use is refused.
def wrapper_text(h: Hosted) -> str:
    if h.own_jail:
        # Its grant and its way out are in its own jail, not here: this only asks Haskap to
        # start it there (harness.entries.agent_jails checks the request as the lines below
        # would).
        client = Path(__file__).resolve().parent / "injail" / "agent_client.py"
        return "\n".join([
            "#!/bin/sh",
            f"# Written by Haskap for this run (adapters/_shared/host_agents.py): {h.host}",
            "# runs in a jail of its own; this asks Haskap to start it there.",
            f'exec /usr/bin/python3 -I {shlex.quote(str(client))} {h.command} "$@"']) + "\n"
    terminal = {k: v for k, v in h.env.items() if h.interactive and k in _TERMINAL_ENV}
    env = {k: v for k, v in h.env.items() if k not in terminal}
    lines = ["#!/bin/sh",
             f"# Written by Haskap for this run (adapters/_shared/host_agents.py): {h.host},",
             "# its pinned binary with the controls its own adapter gives it.",
             # A grant token from the orchestrator's own variable, never written here; where
             # the orchestrator gave its agent a filtered environment without it (Bernstein's),
             # from the orchestrator's own process (injail/host_grant.py).
             "export " + " ".join(
                 f'{k}="${{{h.env_refs[k]}:-$({_host_grant(h.env_refs[k])})}}"'
                 if k in h.env_refs else f"{k}={shlex.quote(v)}"
                 for k, v in sorted(env.items()))]
    own = (*h.flags, "--model", h.pin_model) if h.pin_model else h.flags
    pinned = ("--model",) if h.pin_model else ()
    flags = " ".join(shlex.quote(f) for f in own)
    binary = shlex.quote(str(h.binary))
    # On the Claude plan: the sign-in asked for first, when Haskap's socket for it is there.
    held = ""
    if h.signin:
        client = Path(__file__).resolve().parent / "injail" / "signin_hold.py"
        held = (f"[ -S {SIGNIN_SOCKET} ] && [ -x /usr/bin/python3 ] && exec /usr/bin/python3 -I "
                f"{shlex.quote(str(client))} {SIGNIN_SOCKET} -- ")
    if h.host == "claude-code" and h.interactive:
        flags = " ".join(shlex.quote(f) for f in _last_single(own))
        lines += ['case "$1" in',
                  f'  --version|-v|-h|--help) exec {binary} "$1";;',
                  f'  {"|".join(_SUBCOMMANDS)})',
                  '    echo "claude $1 is not offered in this sandbox" >&2; exit 64;;',
                  "esac",
                  "headless=0",
                  'for a do case "$a" in -p|--print) headless=1;; esac; done',
                  *(['if [ "$headless" = 1 ]; then export '
                     + " ".join(f"{k}={shlex.quote(v)}" for k, v in sorted(terminal.items()))
                     + "; fi"] if terminal else []),
                  *_drop_overrides("claude-code", pinned),
                  *([f'{held}{binary} {flags} "$@"'] if held else []),
                  f'exec {binary} {flags} "$@"']
        return "\n".join(lines) + "\n"
    if h.host == "claude-code":
        offer = []
        if h.rendered_skills:
            # The skills the orchestrator wrote for this call, checked and recorded by Haskap
            # first; a refusal stops the call (harness.entries.rendered_skills).
            client = Path(__file__).resolve().parent / "injail" / "skills_client.py"
            offer = [(f"  plugin=$(/usr/bin/python3 -I {shlex.quote(str(client))} "
                      f"{shlex.quote(h.rendered_skills)}) || exit 64")]
        plugin = ' --plugin-dir "$plugin"' if h.rendered_skills else ""
        lines += ["headless=0",
                  'for a do case "$a" in -p|--print) headless=1;; esac; done',
                  'if [ "$headless" = 1 ]; then',
                  *("  " + x for x in _drop_overrides(
                      "claude-code", pinned,
                      ("--no-session-persistence",) if h.keep_sessions else ())),
                  *offer,
                  *([f'  {held}{binary} {flags}{plugin} "$@"'] if held else []),
                  f'  exec {binary} {flags}{plugin} "$@"',
                  "fi"]
    else:
        # `codex exec` (or its alias `codex e`), only in one of its folders. The pinned Codex
        # 0.160.0 TUI has a `!command` shell escape (codex-rs/tui/src/bottom_pane/
        # chat_composer.rs, input_submission.rs -> core/src/tasks/user_shell.rs) that runs a
        # shell command with no PreToolUse hook, and it cannot be turned off by configuration.
        # It runs that command through the user's login shell, so the TUI is offered only to
        # an interactive Hosted, whose jail's login shell is Haskap's checked shell: the
        # wrapper reads the jail's /etc/passwd and refuses the TUI unless it names exactly
        # that shell. Elsewhere the TUI is refused, as before.
        lines += ['if [ "$1" = exec ] || [ "$1" = e ]; then shift',
                  *("  " + x for x in _drop_overrides("codex")),
                  *("  " + x for x in _codex_workdir(h.workdirs)),
                  f'  exec {binary} exec {flags} "$@"',
                  "fi"]
        if h.interactive and h.login_shell is not None:
            lines += _codex_tui(h, binary)
    # Any other use runs without the controls, so only a version or help check is offered.
    name = "claude" if h.host == "claude-code" else "codex"
    run_as = "claude -p" if h.host == "claude-code" else "codex exec"
    lines += ['case "$1" in',
              f'  --version|-v|-V|-h|--help) exec {binary} "$1";;',
              "esac",
              f'echo "{name} ${{1:-(interactive)}} is not offered in this sandbox: only {run_as}" >&2',
              "exit 64"]
    return "\n".join(lines) + "\n"


# Returns: The command (for a wrapper's $(...)) printing the value of ``name`` held by the
#   wrapper's nearest ancestor (injail/host_grant.py).
def _host_grant(name: str) -> str:
    helper = Path(__file__).resolve().parent / "injail" / "host_grant.py"
    return f"/usr/bin/python3 -I {shlex.quote(str(helper))} {shlex.quote(name)}"


# Returns: The environment an orchestrator's launch adds so that a program it starts through
#   Haskap's tool shell (a test command, its git, a server of its own: injail/tool_shell.py)
#   gets none of its grant's variables (``ctx``: the orchestrator's run), and the in-jail
#   helpers' folder.
def orchestrator_commands_env(ctx) -> dict[str, str]:
    from adapters._shared import grant_env

    return grant_env.kept(*orchestrator_grant_env(ctx))


# Codex's subcommands: none is its terminal, so an interactive Hosted refuses each (any
# argument that is one: the TUI's only positional argument is its prompt).
_CODEX_SUBCOMMANDS = ("agents", "tcp-tunnel", "exec", "e", "review", "login", "logout", "mcp",
                      "mcp-server", "plugin", "app-server", "remote-control", "app",
                      "completion", "update", "doctor", "sandbox", "debug", "execpolicy",
                      "apply", "a", "resume", "queue", "archive", "delete", "migrate-rollouts",
                      "unarchive", "fork", "cloud", "cloud-tasks", "responses-api-proxy",
                      "stdio-to-uds", "exec-server", "features", "help")
# Flags of Codex's `exec` that its TUI does not take: left out of the TUI's controls, each
# made another way (Hosted.login_shell's comment): (valued, alone).
_EXEC_ONLY = (("--color", "-o"),
              ("--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
               "--skip-git-repo-check"))
# The TUI's own options an orchestrator's arguments may not give: its provider's web search
# (--search, which Haskap's web_search="disabled" keeps off), another provider (--oss,
# --local-provider) or a remote app server (--remote, --remote-auth-token-env).
_TUI_OVERRIDES = (("--local-provider", "--remote", "--remote-auth-token-env"),
                  ("--search", "--oss"))
# What the TUI is given beside its exec controls: in-process (no app-server daemon of its
# own), and no shell snapshot, so each command reaches the checked shell as the line itself.
_TUI_MORE = ("--no-daemon", "-c", "features.shell_snapshot=false")


# Returns: The sh lines that start Codex's terminal (its TUI) for interactive ``h``: a version
#   or help check as asked; a subcommand refused; refused unless the jail's /etc/passwd names
#   ``h.login_shell`` (Haskap's checked shell) as this user's shell; the orchestrator's
#   arguments that would replace a control dropped; only in one of its folders; then the
#   pinned binary with its controls (its exec controls less the exec-only ones, _TUI_MORE).
def _codex_tui(h: Hosted, binary: str) -> list[str]:
    valued, alone = _EXEC_ONLY
    kept, i = [], 0
    while i < len(h.flags):
        a = h.flags[i]
        takes = a in _VALUED["codex"]
        if a not in valued and a not in alone:
            kept += [a, h.flags[i + 1]] if takes else [a]
        i += 2 if takes else 1
    flags = " ".join(shlex.quote(f) for f in (*kept, *_TUI_MORE))
    shell = shlex.quote(str(h.login_shell))
    return [
        "# Its terminal, only where Haskap's checked shell is the jail's login shell.",
        'case "$1" in',
        f'  --version|-v|-V|-h|--help) exec {binary} "$1";;',
        "esac",
        'for a do case "$a" in',
        f'  {"|".join(_CODEX_SUBCOMMANDS)})',
        '    echo "codex $a is not offered in this sandbox: only codex exec and its terminal" >&2',
        "    exit 64;;",
        "esac; done",
        "login=$(awk -F: -v u=\"$(id -u)\" '$3 == u { print $7; exit }' /etc/passwd)",
        f'if [ "$login" != {shell} ]; then',
        ('  echo "the codex terminal is offered only where Haskap checks every command it'
         ' runs: the login shell of this sandbox is not the checked shell of Haskap" >&2'),
        "  exit 64",
        "fi",
        *_drop_overrides("codex", _TUI_OVERRIDES[0], _TUI_OVERRIDES[1]),
        *_codex_workdir(h.workdirs),
        f'exec {binary} {flags} "$@"']


# Returns: The sh lines that refuse a `codex exec` whose folder (its last -C/--cd, else the
#   current folder) is not one of ``workdirs``: elsewhere, the repository skills it would
#   read there are not covered. None when ``workdirs`` is empty (an older Hosted).
def _codex_workdir(workdirs: tuple[Path, ...]) -> list[str]:
    if not workdirs:
        return []
    # As the jail binds it (at the path named) and where it really is.
    allowed = "|".join(shlex.quote(f) for f in dict.fromkeys(
        g for d in workdirs for g in (os.path.abspath(d), os.path.realpath(d))))
    said = ", ".join(str(d) for d in workdirs)
    return ['dir=$PWD; take=0',
            'for a do',
            '  if [ "$take" = 1 ]; then dir=$a; take=0; continue; fi',
            ('  case "$a" in -C|--cd) take=1;; --cd=*) dir=${a#--cd=};; '
             '-C=*) dir=${a#-C=};; -C?*) dir=${a#-C};; esac'),
            'done',
            'real=$(cd "$dir" 2>/dev/null && pwd -P) || real=',
            f'case "$real" in {allowed}) ;; *)',
            '  echo "codex: Haskap runs Codex here only in '
            + said.replace('"', "").replace("$", "").replace("`", "")
            + ', where it sees only the skills Haskap offers; not in $dir" >&2; exit 64;;',
            'esac']


# Returns: Claude Code's control flags ``flags`` ending with its --permission-mode (one value)
#   given again, the same: its tool lists take any number of values, so an orchestrator's
#   positional prompt right after them (`claude "<prompt>"`, as Gas Town starts its
#   sessions) would be read as one more tool name.
def _last_single(flags: tuple[str, ...]) -> tuple[str, ...]:
    if "--permission-mode" not in flags:
        return flags
    at = flags.index("--permission-mode")
    return (*flags, *flags[at:at + 2])


# Writes ``text`` as a new program at ``path`` (readable and runnable only by its owner),
# never through a link and never over a program that is not one of this run's own: the path
# must be what it resolves to (readlink -f), and anything already there must be a regular
# file in the same folder (an earlier wrapper of this run). Written to a temporary file of
# its own, then renamed into place.
# Errors: ValueError naming the refusal.
def safe_write_program(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.realpath(path.parent) != os.path.abspath(path.parent):
        raise ValueError(f"refused to write {path}: its folder is reached through a link")
    if path.is_symlink():
        raise ValueError(f"refused to write {path}: it is a link (to {os.readlink(path)})")
    if path.exists() and not path.is_file():
        raise ValueError(f"refused to write {path}: it is not a regular file")
    tmp = path.with_name(f".{path.name}.haskap-new")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


# The first line after "#!/bin/sh" of Haskap's checked shell: what the broker reads it by.
CHECKED_SHELL_MARK = "# Haskap's checked shell"


# Returns: The text of Haskap's checked shell program: it runs injail/checked_shell.py (in
#   ``shared``, Haskap's in-jail helpers; this checkout's by default), which checks the
#   command line it is given and runs it only when allowed. The broker binds a passwd naming
#   it only when a launch's login shell is exactly this text (harness.entries.broker).
def checked_shell_text(shared: Path | None = None) -> str:
    shared = Path(shared) if shared is not None else Path(__file__).resolve().parent / "injail"
    return "\n".join([
        "#!/bin/sh",
        f"{CHECKED_SHELL_MARK} (adapters/_shared/host_agents.py): each command line is",
        "# checked by Haskap's safety check before it runs (injail/checked_shell.py).",
        f'exec /usr/bin/python3 -I {shlex.quote(str(shared / "checked_shell.py"))} "$@"']) + "\n"


# Returns: Haskap's checked shell written as ``folder``/bash (named so the pinned Codex takes
#   it for bash: codex-rs/shell-command/src/shell_detect.rs), as safe_write_program. The
#   orchestrator's adapter seals ``folder`` and names the program as its LaunchPlan's
#   ``login_shell``.
def write_checked_shell(folder: Path) -> Path:
    return safe_write_program(Path(folder) / "bash", checked_shell_text())


# The first line after "#!/bin/sh" of Haskap's confined shell.
CONFINED_SHELL_MARK = "# Haskap's confined shell"


# Returns: The text of Haskap's confined shell program: it runs injail/tool_shell.py (in
#   ``shared``; this checkout's by default), which starts bash as it was asked to be started,
#   in a Landlock domain of its own and without the agent's grant (injail/confine.py). The
#   login shell of a jail whose agent runs its commands through its user's login shell
#   (Codex: its tool commands are `<login shell> -lc <line>`), so none of them can read the
#   agent's start environment or memory. The broker takes it as a login shell as it takes the
#   checked shell.
def confined_shell_text(shared: Path | None = None) -> str:
    shared = Path(shared) if shared is not None else Path(__file__).resolve().parent / "injail"
    return "\n".join([
        "#!/bin/sh",
        f"{CONFINED_SHELL_MARK} (adapters/_shared/host_agents.py): each command runs in a",
        "# Landlock domain of its own, without the agent's grant (injail/tool_shell.py).",
        f'exec /usr/bin/python3 -I {shlex.quote(str(shared / "tool_shell.py"))} "$@"']) + "\n"


# Returns: Haskap's confined shell written as ``folder``/bash (named so the pinned Codex takes
#   it for bash), as safe_write_program; the adapter seals ``folder`` and names the program
#   as its LaunchPlan's ``login_shell``.
def write_confined_shell(folder: Path) -> Path:
    return safe_write_program(Path(folder) / "bash", confined_shell_text())


# Writes ``h``'s wrapper (readable and runnable only by its owner), as safe_write_program.
def write_wrapper(h: Hosted) -> Path:
    return safe_write_program(h.bin_dir / h.command, wrapper_text(h))
