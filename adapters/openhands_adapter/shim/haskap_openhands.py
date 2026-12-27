# adapters/openhands_adapter/shim/haskap_openhands.py
# Purpose: Runs OpenHands' own default coding agent (openhands.tools.preset.default
#   .get_default_agent: its terminal, file editor, task tracker and browser) on the task, in
#   the working copy, as the SDK's own standalone example does. Its browser tool is given the
#   browser Haskap runs for the run behind its relay (HASKAP_BROWSER_CDP,
#   harness.runtime.browser_relay) as its documented cdp_url (a browser-use BrowserProfile
#   field), so its browser library connects to that browser and never starts one of its own:
#   an LLM, a Conversation on the local workspace, the task sent, the conversation run.
#   Its model is Haskap's proxy (HASKAP_OH_BASE_URL, the run's grant as its key, never a
#   key; Haskap's grant guard keeps it from every program it starts and its own process
#   non-dumpable, so no command can read it), its iterations bounded, and every command its terminal runs checked first by
#   Haskap's safety check through the SDK's documented PreToolUse hook (Claude Code's hook
#   contract: exit 2 blocks), run with the system Python. Its other presets (gemini, gpt5,
#   planning: HASKAP_OH_PRESET) and the tools the task adds (HASKAP_OH_TOOLS), as its SDK
#   wires them: its Oracle the run's model in its LLM registry, its plan at HASKAP_OH_PLAN.
#   It says on its output as each of its steps begins (Steps, on the conversation's own events),
#   one plain line each, which Haskap's live graph reads (manifest.yaml signals).
#   Every conversation OpenHands makes in this process, a sub-agent's or a child's too, is given
#   the same check, steps and browser (watch): its task manager starts a sub-agent with the hooks
#   its own definition names and no others. With sub-agents asked for, its built-in ones are
#   registered, as its SDK's examples do. Its workflow tool runs its scripts in a process apart
#   (haskap_oh_workflow.py), and a task that may start child conversations runs on its own agent
#   server (haskap_oh_server.py).
#   Nothing of OpenHands is changed.
# Used by: adapters/openhands_adapter/runner.py (run inside the entry's jail with its own
#   Python: python haskap_openhands.py TASK_FILE).

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Haskap's grant guard first (adapters/_shared/injail/grant_guard.py): this process
# non-dumpable, the grant's variable read here only, every program it starts (its terminal's
# tmux and commands) without it and in a Landlock domain of its own.
sys.path.insert(0, os.environ.get("HASKAP_SHARED", ""))
import grant_guard

GUARD = grant_guard.install()

if os.environ.get("HASKAP_BROWSER_CDP"):
    # Its browser library's default downloads folder in the jail's temporary folder on Windows,
    # before anything of OpenHands imports it (shim/haskap_oh_tmp.py).
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import haskap_oh_tmp

    haskap_oh_tmp.jail_tmp_for_browser_use()

from openhands.sdk import LLM, Conversation
from openhands.sdk.hooks import HookConfig, HookDefinition, HookMatcher
from openhands.sdk.tool import Tool
from openhands.tools.preset.default import get_default_agent
from pydantic import SecretStr

# The variable the run's grant token is given in (adapters/openhands_adapter/runner.py).
TOKEN_ENV = "HASKAP_OH_TOKEN"
# The module that registers each tool a task may add (adapters/openhands_adapter/runner.py
# TOOLS), by its registered name.
TOOL_MODULES = {
    "terminal": "openhands.tools.terminal", "file_editor": "openhands.tools.file_editor",
    "task_tracker": "openhands.tools.task_tracker", "glob": "openhands.tools.glob",
    "grep": "openhands.tools.grep", "apply_patch": "openhands.tools.apply_patch",
    "read_file": "openhands.tools.gemini", "write_file": "openhands.tools.gemini",
    "edit": "openhands.tools.gemini", "list_directory": "openhands.tools.gemini",
    "planning_file_editor": "openhands.tools.planning_file_editor",
    "ask_oracle": "openhands.tools.ask_oracle", "tom_consult": "openhands.tools.tom_consult",
    "sleeptime_compute": "openhands.tools.tom_consult",
    "workflow": "openhands.tools.workflow",
    "start_child_conversation": "openhands.tools.child_conversation"}


# What each tool's step is said as, by the tool's name (another tool's use begins no step).
TOOL_LINES = {"terminal": "Running a command", "task_tracker": "Updating its plan",
              "task": "Giving work to a sub-agent", "workflow": "Running a workflow",
              "start_child_conversation": "Starting a child conversation",
              **dict.fromkeys(("file_editor", "apply_patch", "read_file", "write_file", "edit",
                               "planning_file_editor"), "Working on a file")}


# Says as each of the agent's steps begins, from its conversation's own events (its documented
# callbacks): the tool it chose, then its next choice once the tool has answered.
class Steps:
    CHOOSING = "Choosing its next step"

    def __init__(self) -> None:
        self.last = ""

    # Says ``line`` at once, unless it said the same line last.
    def say(self, line: str) -> None:
        if line and line != self.last:
            self.last = line
            print(line, flush=True)

    # Takes one event of the conversation.
    def __call__(self, event) -> None:
        from openhands.sdk.event import ActionEvent
        from openhands.sdk.event.llm_convertible.observation import ObservationBaseEvent

        if isinstance(event, ActionEvent):
            self.say("Using its browser" if event.tool_name.startswith("browser_")
                     else TOOL_LINES.get(event.tool_name, ""))
        elif isinstance(event, ObservationBaseEvent):
            self.say(self.CHOOSING)


# Returns: ``agent`` with its browser tool, if it has one, on the browser at ``cdp``: its tool's
#   own options. Its executor looks for a browser program before it reads cdp_url; the relay's
#   is never started from here, so it is named by a path that runs nothing.
def at_relay(agent, cdp: str):
    from openhands.tools.browser_use import BrowserToolSet

    if not any(t.name == BrowserToolSet.name for t in agent.tools):
        return agent
    return agent.model_copy(update={"tools": [
        Tool(name=t.name, params={**t.params, "cdp_url": cdp,
                                  "executable_path": "/nonexistent/haskap-relay-browser"})
        if t.name == BrowserToolSet.name else t for t in agent.tools]})


# Gives every conversation this process makes from now on ``hooks`` before its own, ``steps`` told
#   of its events, the browser at ``cdp`` (when given) and ``oracle`` (when given) as its
#   Oracle's model.
def watch(hooks, steps, cdp: str, oracle) -> None:
    from openhands.sdk.conversation.impl.local_conversation import LocalConversation

    made = LocalConversation.__init__

    def init(self, agent, *args, **kw):
        own = kw.get("hook_config")
        kw["hook_config"] = hooks if own is None else HookConfig.merge([hooks, own])
        kw["callbacks"] = [*(kw.get("callbacks") or ()), steps]
        made(self, at_relay(agent, cdp) if cdp and agent is not None else agent, *args, **kw)
        if oracle is not None:
            self.llm_registry.add(oracle.model_copy())

    LocalConversation.__init__ = init


# Returns: The agent of its preset ``name`` (openhands.tools.preset), on ``llm``.
def preset_agent(name: str, llm, cli_mode: bool):
    if name == "gemini":
        from openhands.tools.preset.gemini import get_gemini_agent

        return get_gemini_agent(llm=llm, cli_mode=cli_mode)
    if name == "gpt5":
        from openhands.tools.preset.gpt5 import get_gpt5_agent

        return get_gpt5_agent(llm=llm, cli_mode=cli_mode)
    if name == "planning":
        from openhands.tools.preset.planning import get_planning_agent

        return get_planning_agent(llm=llm)
    return get_default_agent(llm=llm, cli_mode=cli_mode)


def main(argv: list[str]) -> int:
    task = Path(argv[1]).read_text(encoding="utf-8")
    # The grant token, held by its model client alone (the guard keeps it from every program
    # this process starts).
    token = os.environ[TOKEN_ENV]
    llm = LLM(usage_id="agent", model=os.environ["HASKAP_OH_MODEL"],
              base_url=os.environ["HASKAP_OH_BASE_URL"],
              api_key=SecretStr(token), num_retries=2)
    cdp = os.environ.get("HASKAP_BROWSER_CDP", "")
    # Its preset (its default agent unless the task names another), in its CLI mode (no
    # browser) only where the run has no browser of Haskap's.
    agent = preset_agent(os.environ.get("HASKAP_OH_PRESET") or "default", llm, cli_mode=not cdp)
    from openhands.sdk.context.agent_context import AgentContext

    update: dict = {
        # The project's own skills (.openhands/skills, AGENTS.md) and its memory, as its CLI
        # loads them.
        "agent_context": AgentContext(
            load_project_skills=True, load_memory=True,
            # Its public skills, as the task asks: read from the pinned copy EXTENSIONS_PATH
            # names, by the marketplace it names (all of them for "all").
            **({"load_public_skills": True,
                **({"marketplace_path": None if os.environ["HASKAP_OH_MARKETPLACE"] == "all"
                    else f"marketplaces/{os.environ['HASKAP_OH_MARKETPLACE']}.json"}
                   if os.environ.get("HASKAP_OH_MARKETPLACE") else {})}
               if os.environ.get("HASKAP_OH_PUBLIC_SKILLS") == "1" else {})),
    }
    tools = list(agent.tools)
    added = json.loads(os.environ.get("HASKAP_OH_TOOLS") or "[]")
    if os.environ.get("HASKAP_OH_SUBAGENTS") == "1" or "workflow" in added:
        # Its built-in sub-agents (the project's own, .openhands/agents, are its SDK's to read),
        # for its task tool set, as the task asks, and its workflows.
        from openhands.tools.preset.default import register_builtins_agents
        from openhands.tools.task import TaskToolSet

        register_builtins_agents(enable_browser=bool(cdp))
        if os.environ.get("HASKAP_OH_SUBAGENTS") == "1":
            tools.append(Tool(name=TaskToolSet.name))
    # The tools the task adds to its preset's, each registered by importing its own module.
    import importlib

    for name in added:
        importlib.import_module(TOOL_MODULES[name])
        if not any(t.name == name for t in tools):
            tools.append(Tool(name=name))
    plan = os.environ.get("HASKAP_OH_PLAN")
    if plan:
        # Its planning file editor's plan (its plan_path): the run's report.
        tools = [Tool(name=t.name, params={**t.params, "plan_path": plan})
                 if t.name == "planning_file_editor" else t for t in tools]
    update["tools"] = tools
    # (Taken out of the environment its commands are given: its web tools' grant is in it.)
    servers = json.loads(os.environ.pop("HASKAP_OH_MCP", "") or "{}")
    if servers:
        # Haskap's own MCP servers (its web tools, its ask tool).
        from openhands.sdk.mcp.config import MCPServer

        update["mcp_config"] = {name: MCPServer.model_validate(x) for name, x in servers.items()}
    agent = agent.model_copy(update=update)
    hooks = HookConfig(pre_tool_use=[HookMatcher(matcher="terminal", hooks=[
        HookDefinition(command=os.environ["HASKAP_OH_HOOK"], timeout=120)])])
    steps = Steps()
    oracle = None
    if "ask_oracle" in added:
        # Its Oracle: the LLM profile named "oracle" its tool resolves through the
        # conversation's LLM registry, given there as the run's model at the proxy, held in
        # this process (no profile file is written, so no command can read its key).
        from openhands.tools.ask_oracle.definition import ORACLE_PROFILE_NAME
        from openhands.tools.ask_oracle.impl import ORACLE_USAGE_PREFIX

        oracle = llm.model_copy(update={
            "usage_id": f"{ORACLE_USAGE_PREFIX}:{ORACLE_PROFILE_NAME}"})
    watch(hooks, steps, cdp, oracle)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if "workflow" in added:
        import haskap_oh_workflow

        haskap_oh_workflow.use()
    state = os.environ.get("HASKAP_OH_STATE")
    iterations = int(os.environ.get("HASKAP_OH_MAX_ITERATIONS", "60"))
    if "start_child_conversation" in added:
        import haskap_oh_server

        steps.say(steps.CHOOSING)
        haskap_oh_server.run(agent, task, Path(state), iterations,
                             Path(os.environ["HASKAP_OH_CHILDREN"]), steps.say)
        print("OpenHands finished its task.")
        return 0
    conversation = Conversation(agent=agent, workspace=os.getcwd(), persistence_dir=state,
                                max_iteration_per_run=iterations)
    conversation.send_message(task)
    steps.say(steps.CHOOSING)
    conversation.run()
    print("OpenHands finished its task.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
