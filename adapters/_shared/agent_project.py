# adapters/_shared/agent_project.py
# Purpose: What the coding agents' adapters share to give a working copy's own project
#   configuration (its MCP servers, its hooks) through Haskap's controls, as
#   adapters/_shared/claude_project.py gives Claude Code's:
#   * a project's MCP server that the agent starts itself (a command line) is started through
#     Haskap's checked server (injail/checked_server.py: its line checked first, run confined
#     and without the grant, each program it starts checked at exec, LaunchPlan.
#     exec_check_marked), with the grant's variable emptied in its environment (``wrap``);
#     one whose settings name the grant's variable, or a variable of Haskap's, is not given,
#     said (``names_variable``);
#   * the agent reads Haskap's copy of the project's own settings file in place of the file
#     (``swap_option``: injail/file_swap.mjs in the agent's own Node process, given by
#     --import so a process it starts again of itself gets it too), so every other setting is
#     read as the agent reads it, the servers and hooks in it under their own names, each
#     through Haskap's controls;
#   * JSON with comments, as these agents read their settings (``read_json``).
# Used by: adapters/gemini_cli_adapter, qwen_code_adapter, copilot_cli_adapter, pi_adapter,
#   codex_adapter, opencode_adapter runners; adapters/_shared/host_agents.py.

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

INJAIL = Path(__file__).resolve().parent / "injail"
SWAP = INJAIL / "file_swap.mjs"
HOOK = INJAIL / "project_hook.py"
# What every caller shares, kept in injail/project_config.py (which Haskap's session-start
# step in an orchestrator's jail runs too, injail/project_session.py): variables,
# names_variable, strip_comments, read_json, wrap, hook_command, hook_env_given.
from adapters._shared.injail.project_config import (  # noqa: F401
    hook_command,
    hook_env_given,
    names_variable,
    read_json,
    strip_comments,
    variables,
    wrap,
)


# Returns: The Node option that has the agent's process read ``served`` in place of each
#   ``files`` path (Haskap's copy of each, injail/file_swap.mjs), the map written to ``record``
#   (read-only to it): `--import=<file_swap.mjs>?map=<record>`.
def swap_option(files: dict[Path, Path], record: Path) -> str:
    record.write_text(json.dumps({str(k): str(v) for k, v in files.items()}, indent=2) + "\n",
                      encoding="utf-8")
    return f"--import={SWAP.as_uri()}?map={urllib.parse.quote(str(record))}"


# Returns: The task line that gives an agent's ``flag`` for the run ("<name>: <flag>", alone on
#   its line, any case for the name), as a pattern.
def _flag_line(name: str, flags) -> re.Pattern:
    alts = "|".join(re.escape(f) for f in flags)
    return re.compile(rf"^[ \t]*{re.escape(name)}[ \t]*:[ \t]*(?:{alts})[ \t]*\r?$",
                      re.MULTILINE | re.IGNORECASE)


# Returns: Whether the run's task (``ctx``'s "task" input) has a line giving the agent ``name``
#   one of ``flags`` (`copilot: --trust-folder`); any other line is the task's own text.
def task_flag(ctx, name: str, *flags: str) -> bool:
    task = (getattr(ctx, "inputs", None) or {}).get("task")
    if task is None:
        return False
    text = Path(task).read_text(encoding="utf-8", errors="replace")
    return bool(_flag_line(name, flags).search(text))


# Returns: ``text`` (a task) without its lines giving the agent ``name`` one of ``flags``
#   (Haskap's to read, not the agent's prompt).
def without_flag(text: str, name: str, *flags: str) -> str:
    pattern = _flag_line(name, flags)
    return "".join(line for line in text.splitlines(keepends=True)
                   if not pattern.fullmatch(line.rstrip("\n")))


# The task lines that give a coding agent the trust its headless run needs, each Haskap's to
# read (host_agents.session_spec, the agent's own adapter), never an agent's prompt: GitHub
# Copilot CLI's (copilot_cli_adapter TRUST, and EXPERIMENTAL and PROMPT_MODE, which give its
# extensions: host_agents.prepare), pi's (pi_adapter APPROVE, and its short form) and Codex's
# (codex_adapter TRUST).
TRUST_LINES = (("copilot", ("--trust-folder", "--experimental",
                            "GITHUB_COPILOT_PROMPT_MODE_EXTENSIONS=true")),
               ("pi", ("--approve", "-a")), ("codex", ("--trust-project",)))


# Returns: Whether ``line`` (one line of a task) is one of TRUST_LINES.
def is_trust_line(line: str) -> bool:
    return any(_flag_line(name, flags).fullmatch(line.rstrip("\r\n"))
               for name, flags in TRUST_LINES)


# Returns: ``text`` (a task) without its TRUST_LINES, as each agent's own adapter leaves its own
#   out of its prompt.
def without_trust_lines(text: str) -> str:
    return "".join(line for line in text.splitlines(keepends=True) if not is_trust_line(line))


# Returns: The task file an orchestrator is given to pass on to its agents: ``task`` itself, or,
#   when it has one of TRUST_LINES (which Haskap reads for each session's own folder:
#   host_agents.session_spec), a copy without them in ``scratch`` (``name``), so no agent is
#   given them in its prompt, as a standalone entry is not.
def orchestrator_task(task: Path, scratch: Path, name: str = "task-given.md") -> Path:
    text = Path(task).read_text(encoding="utf-8")
    kept = without_trust_lines(text)
    if kept == text:
        return Path(task)
    copy = Path(scratch) / name
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text(kept, encoding="utf-8")
    return copy
