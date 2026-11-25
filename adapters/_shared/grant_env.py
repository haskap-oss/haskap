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
    # (harness.runtime.container_engine): each a sandbox of its own whose environment is its
    # image's alone, with none of the program's processes in sight.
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
                    "(HASKAP_CLIENT_ONLY: ANTHROPIC_AUTH_TOKEN)")),
    "opencode": ("confined-shell", ("Haskap's plugin starts every shell as Haskap's confined "
                 "shell, without HASKAP_GRANT")),
    "goose": ("confined-shell", "GOOSE_SHELL is Haskap's tool shell"),
    # Orchestrators: their agents are Haskap's hosted Claude Code and Codex (host_agents), each
    # with its own confined shell; the token reaches the wrappers from HASKAP_HOST_GRANT.
    # What an orchestrator runs itself on its agents' work goes through Haskap's tool shell
    # (host_agents.orchestrator_commands_env: its grant's variables kept out).
    "bernstein": ("confined-shell", ("its Codex and Claude Code agents are Haskap's hosted "
                  "agents; the person's test command, git and its task server, which it "
                  "starts itself, run through Haskap's tool shell")),
    "gastown": ("confined-shell", ("its agents are Haskap's hosted agents; its merge queue's "
                "test command runs through Haskap's tool shell")),
    "gascity": ("confined-shell", ("its agents are Haskap's hosted agents, which run the rig's "
                "test command themselves")),
    "ralph-orchestrator": ("confined-shell", ("its agents are Haskap's hosted agents; it runs "
                           "no command of theirs itself (its hooks and preflight are off)")),
    "ai-scientist-v3": ("confined-shell", "its agent is Haskap's hosted Claude Code"),
    "mini-swe-agent": ("grant-guard", ("its environment class installs the guard in its "
                       "process")),
    "openhands": ("grant-guard", "its shim installs the guard before OpenHands starts"),
    "bambooai": ("grant-guard", ("started by GRANT_RUN; its model's Python runs in its kernel's "
                 "worker process")),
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
    "crewai": ("same-process", ("started by GRANT_RUN; a person's own project's Python (its tools, "
               "callbacks and flow steps) runs in the process of its model client, the programs it "
               "starts without the grant")),
    "codex-security": ("confined-shell", ("its Codex's login shell is Haskap's confined shell; "
                       "its shell environment policy excludes OPENAI_API_KEY (shim/codex)")),
    "strix": ("container", ("its model's commands run only in its containers, each checked by "
              "the engine Haskap gives it")),
    "tradingagents": ("no-model-code", "runs no command"),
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


# Haskap's grant tokens (harness.entries.broker.GRANT_TOKEN): the run's model grant, its search
# grant, its Gemini grant...
_GRANT = re.compile(r"hx-[A-Za-z0-9_-]{32}")


# Returns: ``env`` (a launch's environment) with kept() for every variable of it holding one of
#   Haskap's grant tokens: none of them reaches a program the guarded process starts.
def guarded(env: dict[str, str]) -> dict[str, str]:
    names = sorted(k for k, v in env.items() if _GRANT.fullmatch(str(v)))
    return {**env, **kept(*names)}


# Returns: ``plan`` (a LaunchPlan starting a Python program: `python -m MODULE ...` or
#   `python SCRIPT ...`) started with Haskap's grant guard in its process (GRANT_RUN), its
#   environment guarded() and the in-jail helpers read-only; ``forked`` as run().
# Errors: ValueError for a plan that does not start Python that way.
def guard_python(plan, *, forked: bool = False):
    import dataclasses

    argv = [str(a) for a in plan.argv]
    if len(argv) >= 3 and argv[1] == "-m":
        rest = argv[2:]
    elif len(argv) >= 2 and not argv[1].startswith("-"):
        rest = argv[1:]
    else:
        raise ValueError(f"not a Python program's launch: {argv[:3]}")
    return dataclasses.replace(plan, argv=run(argv[0], *rest, forked=forked),
                               env=guarded(dict(plan.env)), ro=(*plan.ro, SHARED))


# Returns: The argv that runs Python module (or script) ``target`` with ``python`` and Haskap's
#   grant guard installed in its process first (GRANT_RUN), ``args`` after it; ``forked``:
#   a child it makes by fork alone (that runs code of the model's) is confined too.
def run(python, target: str, *args, forked: bool = False) -> tuple[str, ...]:
    return (str(python), str(GRANT_RUN), *(("--forked",) if forked else ()), target,
            *(str(a) for a in args))
