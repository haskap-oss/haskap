# adapters/_shared/grant_env.py
# Purpose: How each entry that hands the run's grant token to its program keeps it from the
#   commands and code that program runs, in one registry the catalog's contract test reads
#   (tests/infra/test_grant_contract.py), so no entry can leak it silently:
#   * GUARDS: entry id -> (mechanism, what it does); every adapter whose runner hands a grant
#     token to its program (ctx.proxy_token) must be listed, with one of MECHANISMS;
#   * kept(): the variables an adapter adds to its launch's environment for Haskap's in-jail
#     guards: HASKAP_CLIENT_ONLY (the variables holding the token) and HASKAP_SHARED (the
#     in-jail helpers' folder, for a shim's grant_guard);
#   * GRANT_RUN: the in-jail program that runs a Python module with the guard installed.
#   Below every entry's own mechanism, the jail itself keeps the token out of the start
#   environment of bubblewrap and the forwarder (harness.runtime.env_exec, JailSpec.env_fd).
# Used by: adapters/*_adapter/runner.py; tests/infra/test_grant_contract.py.

from __future__ import annotations

import re
from pathlib import Path

SHARED = Path(__file__).resolve().parent / "injail"
GRANT_RUN = SHARED / "grant_run.py"
# The variable an agent holds the run's search grant in, for its web tools' server alone
# (web_servers).
OWN_SEARCH = "HASKAP_OWN_SEARCH"


# Returns: (Haskap's tool ``servers`` ({name: {"env", ...}}) with the run's search grant, wherever
#   one's environment holds it, named as the agent's own variable OWN_SEARCH, written as the agent
#   writes one in its settings (``named``: "${%s}", "{env:%s}"), so its settings file, which a
#   command can read, holds no grant; the variables to add to the agent's environment, each of
#   which its commands must not be given (HASKAP_CLIENT_ONLY)).
def web_servers(ctx, servers: dict, named: str) -> tuple[dict, dict[str, str]]:
    held: dict[str, str] = {}

    def value(v):
        if not ctx.search_token or v != ctx.search_token:
            return v
        held[OWN_SEARCH] = v
        return named % OWN_SEARCH

    return {name: {**s, "env": {k: value(v) for k, v in dict(s["env"]).items()}}
            for name, s in servers.items()}, held

# What keeps the grant from a program's commands:
MECHANISMS = {
    # The agent's own shell setting starts every command through Haskap's tool shell or
    # confined shell (injail/tool_shell.py): without the grant's variables, in a Landlock
    # domain of its own.
    "confined-shell": "commands start through Haskap's confined shell",
    # Haskap's Python shim runs in the agent's own process (injail/grant_guard.py): the
    # process non-dumpable, the token read in-process only, every child without it and in a
    # Landlock domain of its own.
    "grant-guard": "Haskap's grant guard in the agent's process",
    # Model-written code runs in the very process of the model client (no environment can be
    # split): the token is a run-scoped grant, revoked when the run ends, and the entry's Risk
    # line says so.
    "same-process": "model-written code shares the model client's process",
    # The model's commands run only in containers of the engine Haskap gives the program
    # (harness.runtime.container_engine, or the machine's own daemon for a machine-appliance):
    # each a sandbox of its own whose environment is its image's alone, with none of the
    # program's processes in sight.
    "container": "commands run in Haskap's container sandboxes",
    # The program runs no command and no code of the model's (its own fixed programs only),
    # which the jail's own protections cover.
    "no-model-code": "runs no command or code of the model's",
    # The program keeps the grant's variable out of its commands itself (its own scrubbing of
    # their environment); its commands are not confined by Haskap, and its Risk line says
    # what that leaves open.
    "program-scrub": "the program's own scrubbing of its commands' environment",
}

# entry id -> (mechanism, how).
GUARDS: dict[str, tuple[str, str]] = {
    "codex": ("confined-shell", ("its login shell is Haskap's confined shell; its shell "
              "environment policy excludes HASKAP_CODEX_GRANT")),
    "claude-code": ("confined-shell", ("CLAUDE_CODE_SHELL_PREFIX is Haskap's tool shell "
                    "(HASKAP_CLIENT_ONLY: ANTHROPIC_AUTH_TOKEN, and on the Claude plan on a "
                    "machine CLAUDE_CODE_OAUTH_TOKEN)")),
    "opencode": ("confined-shell", ("Haskap's plugin starts every shell as Haskap's confined "
                 "shell, without HASKAP_GRANT")),
    "goose": ("confined-shell", ("GOOSE_SHELL is Haskap's tool shell; on Linux goose itself holds "
              "no grant: Haskap's relay (injail/grant_relay.py) adds it to goose's own requests")),
    "jcode": ("confined-shell", ("the bash and git on its PATH, which run every command it starts, are "
              "Haskap's confined shell, without HASKAP_JCODE_GRANT; its MCP servers start with the "
              "grant's variable emptied")),
    "pi": ("confined-shell", ("Haskap's extension runs every command (its bash tool's and its "
           "terminal's) in Haskap's confined shell, without HASKAP_GRANT")),
    "gemini-cli": ("confined-shell", ("the bash on its PATH, which runs every command and hook "
                   "it starts, is Haskap's confined shell, without GEMINI_API_KEY; its MCP "
                   "servers start with the grant's variable emptied and redacted")),
    "qwen-code": ("confined-shell", ("the bash on its PATH, which runs every command and hook "
                  "it starts, is Haskap's confined shell, without OPENAI_API_KEY; its MCP "
                  "servers (Haskap's alone) start with the grant's variable emptied; on "
                  "Windows, where it runs commands in PowerShell, Haskap's Node preload "
                  "removes it from every program Node starts")),
    "copilot-cli": ("confined-shell", ("COPILOT_BASH_PATH, which runs every command and hook "
                    "it starts, is Haskap's confined shell (in an orchestrator's terminal, "
                    "Haskap's checked shell, which confines each line too, as does its SHELL), "
                    "without COPILOT_PROVIDER_API_KEY (also its own --secret-env-vars); its MCP "
                    "servers (Haskap's alone) start with the grant's variable emptied; on "
                    "Windows, where it runs commands in PowerShell 7, its own --secret-env-vars")),
    "roo-cli": ("confined-shell", ("its terminal shell (--terminal-shell), which runs every "
                "command it starts, is Haskap's checked shell, and the git it runs itself is "
                "Haskap's tool shell first on its PATH: each confined, without ROO_API_KEY; its "
                "MCP servers start with their own environment only, a project's each by Haskap's "
                "checked shell (confined, without ROO_API_KEY); a project's custom tools, checked "
                "before it starts, run in its process; its state "
                "and secrets files are read-only, so the key it is given stays in its memory")),
    # Orchestrators: their agents are Haskap's hosted Claude Code and Codex (host_agents), each
    # with its own confined shell; the token reaches the wrappers from HASKAP_HOST_GRANT.
    # What an orchestrator runs itself on its agents' work goes through Haskap's tool shell
    # (host_agents.orchestrator_commands_env: its grant's variables kept out).
    "bernstein": ("confined-shell", ("its Codex and Claude Code agents are Haskap's hosted "
                  "agents; the person's test command, git and its task server, which it "
                  "starts itself, run through Haskap's tool shell; in its whole "
                  "orchestration every program its processes start but an agent or its own runs without "
                  "the grant, in a Landlock domain of its own (its shim)")),
    "gascity": ("confined-shell", ("its agents are Haskap's hosted agents, which run the rig's "
                "test command themselves")),
    "ralph-orchestrator": ("confined-shell", ("its agents are Haskap's hosted agents; each "
                           "command Ralph itself runs (a project's hooks, script hats, gates, a "
                           "custom backend) goes through Haskap's checked shell, and its git "
                           "through its tool shell")),
    "ai-scientist-v3": ("confined-shell", "its agent is Haskap's hosted Claude Code"),
    "spec-kit": ("confined-shell", ("its workflow's agents are Haskap's hosted agents; every "
                 "other program it starts (its workflow's shell steps, a project's hooks) starts "
                 "without the grant and in a Landlock domain of its own (its shim)")),
    "aider": ("grant-guard", ("started by GRANT_RUN; the shell commands, git, linter and tests "
              "it runs are programs it starts, each without the grant")),
    "kimi-cli": ("grant-guard", ("started by GRANT_RUN; its shell commands, background tasks, "
                 "hooks and MCP servers are programs it starts, each without the grant (in an "
                 "orchestrator's terminal, its shell mode's lines through Haskap's checked "
                 "shell: GRANT_RUN --checked-shell); its web server's session workers started by "
                 "GRANT_RUN under the same guard (--hand-on)")),
    "mini-swe-agent": ("grant-guard", ("its environment class installs the guard in its "
                       "process")),
    "openhands": ("grant-guard", "its shim installs the guard before OpenHands starts"),
    "bambooai": ("grant-guard", ("started by GRANT_RUN; the Python its model writes runs in a "
                 "grant-free child it starts, confined in a Landlock domain of its own: the "
                 "analyse run's kernel worker process, or the web app's executor service "
                 "(containers/executor/code_executor_api.py), spawned without the grant")),
    "browser-use": ("grant-guard", ("started by GRANT_RUN; its model's Python runs in its "
                    "REPL worker process")),
    "shinka-evolve": ("grant-guard", ("shinka_run started by GRANT_RUN; the programs its model "
                      "writes are evaluated in processes of their own")),
    "aide": ("same-process", ("started by GRANT_RUN --forked; its model's Python runs in a fork "
             "of its process (confined, its environment without the grant, its memory a copy)")),
    "pynguin": ("same-process", ("it runs the code it tests and its model's test ideas in the "
                "process of its model client")),
    "gpt-researcher": ("no-model-code", ("started by GRANT_RUN; its MCP servers are the "
                       "person's own")),
    "videolingo": ("no-model-code", "started by GRANT_RUN"),
    "promptfoo": ("no-model-code", "its graders run no command; a person's own config may"),
    "pr-agent": ("no-model-code", "runs no command"),
    "paper-qa": ("no-model-code", "runs no command"),
    "docling": ("no-model-code", ("its describe entry point started by GRANT_RUN; it runs no "
                "command but its pinned Tesseract, which never holds the grant")),
    "crewai": ("same-process", ("started by GRANT_RUN; a person's own project's Python (its tools, "
               "callbacks and flow steps) runs in the process of its model client, the programs it "
               "starts without the grant")),
    "codex-security": ("confined-shell", ("its Codex's login shell is Haskap's confined shell; "
                       "its shell environment policy excludes OPENAI_API_KEY (shim/codex)")),
    "strix": ("container", ("its model's commands run only in its containers, each checked by "
              "the engine Haskap gives it")),
    "artex": ("container", ("its appliance runs as containers on the machine's own Docker daemon "
              "Haskap gives it (sandbox.needs machine-appliance); the model's commands run in "
              "per-task worker containers (their own user and egress net) that hold no grant, and "
              "the grant token reaches only its panel container, which drives the model through "
              "the machine-side relay of the run's way out and runs no command of the model's")),
    "pdf-math-translate": ("no-model-code", "runs no command"),
    "hermes-agent": ("confined-shell", ("the bash its terminal runs is Haskap's confined shell "
                     "(first on its PATH, and its SHELL); every program its processes holding "
                     "the grant start without it (its code execution's kernel, its browser "
                     "code) is confined too (startup/sitecustomize.py: "
                     "grant_guard.confine_others)")),
}


# Returns: The environment an adapter adds for Haskap's in-jail guards: the variables
#   ``names`` hold the grant token (HASKAP_CLIENT_ONLY) and the helpers' folder (HASKAP_SHARED).
def kept(*names: str) -> dict[str, str]:
    return {"HASKAP_CLIENT_ONLY": ",".join(names), "HASKAP_SHARED": str(SHARED)}


# Haskap's grant tokens (harness.runtime.proxy.ProxyState.mint): the run's model grant, its search
# grant, its Gemini grant...
_GRANT = re.compile(r"hx-[A-Za-z0-9_-]{32}")


# Returns: ``env`` (a launch's environment) with kept() for every variable of it holding one of
#   Haskap's grant tokens: none of them reaches a program the guarded process starts.
def guarded(env: dict[str, str]) -> dict[str, str]:
    names = sorted(k for k, v in env.items() if _GRANT.fullmatch(str(v)))
    return {**env, **kept(*names)}


# Returns: ``plan`` (a LaunchPlan starting a Python program: `python -m MODULE ...` or
#   `python SCRIPT ...`) started with Haskap's grant guard in its process (GRANT_RUN), its
#   environment guarded() and the in-jail helpers read-only; ``forked`` and ``observable`` as
#   run().
# Errors: ValueError for a plan that does not start Python that way.
def guard_python(plan, *, forked: bool = False, observable: bool = False):
    import dataclasses

    argv = [str(a) for a in plan.argv]
    if len(argv) >= 3 and argv[1] == "-m":
        rest = argv[2:]
    elif len(argv) >= 2 and not argv[1].startswith("-"):
        rest = argv[1:]
    else:
        raise ValueError(f"not a Python program's launch: {argv[:3]}")
    return dataclasses.replace(plan, argv=run(argv[0], *rest, forked=forked,
                                              observable=observable),
                               env=guarded(dict(plan.env)), ro=(*plan.ro, SHARED))


# Returns: The argv that runs Python module (or script) ``target`` with ``python`` and Haskap's
#   grant guard installed in its process first (GRANT_RUN), ``args`` after it; ``forked``:
#   a child it makes by fork alone (that runs code of the model's) is confined too;
#   ``observable``: on Windows the jail's other programs may still wait for it, ask about it and
#   end it, never read it (a program whose worker watches it by its id).
def run(python, target: str, *args, forked: bool = False,
        observable: bool = False) -> tuple[str, ...]:
    return (str(python), str(GRANT_RUN), *(("--forked",) if forked else ()),
            *(("--observable",) if observable else ()), target, *(str(a) for a in args))
