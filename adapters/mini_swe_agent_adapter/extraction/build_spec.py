# adapters/mini_swe_agent_adapter/extraction/build_spec.py
# Purpose: Builds the extracted Agent Spec of mini-swe-agent's "solve" entry point, as
#   Haskap's adapter runs it: the agent (its system and instance templates, the bash tool
#   with its full schema, its model settings) and its exact loop (step, cost and wall-time
#   limits, tool-call parsing and every format error, the consecutive-format-error limit,
#   command execution with its timeout, the submission marker, observation rendering,
#   model retries and aborts), every branch point in the code with its arms, typed inputs
#   and outputs, and provenance. Facts come from the declaration (config/mini.yaml, read
#   by harness.extract.declarations), the pinned code (read by harness.extract.pycode, which
#   fails when upstream no longer says what this spec assumes) and the adapter's runner
#   (the options it passes). The instrumented clone and the fidelity suite check the rest.
# Used by: scripts/extract_entry.py (loaded from this file; ``build(entry)``), tests/extract.

from __future__ import annotations

import ast
from pathlib import Path

from harness.extract import agentspec as spec
from harness.extract import declarations, pycode

FLOW_ID = "mini-swe-agent.solve"
MARKER = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
# Branch-point classifier patterns for decisions made inside a template.
_TRUNCATION = r"^\s*Your previous response reached the output token limit"
_TOOL_ERROR = r"^\s*Tool call error:"


def _abort_exceptions(path: Path) -> list[str]:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == "abort_exceptions"):
            return [e.attr if isinstance(e, ast.Attribute) else e.id for e in node.value.elts]
    raise pycode.CodeFactError(f"{path}: no abort_exceptions")


def _arm(aid: str, reachable: bool = True, why: str = "") -> dict:
    return {"id": aid, "reachable": reachable, **({"why": why} if why else {})}


# Returns: The Agent Spec document of mini-swe-agent's "solve" entry point for ``entry``
#   (a harness.entries.registry.Entry).
def build(entry) -> dict:
    root = Path(entry.source_dir)
    pkg = root / "src" / "minisweagent"
    m = entry.manifest
    # --- declarations: mini.yaml with the static options the adapter's runner passes ------
    config = declarations.mini_swe_agent_config(
        ["mini.yaml", "agent.mode=yolo", "agent.confirm_exit=false", "agent.cost_limit=0"],
        pkg / "config")
    decl = declarations.read_mini_swe_agent(config=config, source="config/mini.yaml")
    # --- code facts --------------------------------------------------------------------------
    toolcall = pkg / "models" / "utils" / "actions_toolcall.py"
    bash_tool = pycode.module_constant(toolcall, "BASH_TOOL")
    agent_defaults = pycode.class_field_defaults(pkg / "agents" / "default.py", "AgentConfig")
    env_defaults = pycode.class_field_defaults(pkg / "environments" / "local.py",
                                               "LocalEnvironmentConfig")
    errors = {
        "no_tool_calls": "No tool calls found in the response. Every response MUST include "
                         "at least one tool call.",
        "bad_arguments": "Error parsing tool call arguments: {error}.",
        "unknown_tool": "Unknown tool '{name}'.",
        "missing_argument": "Missing 'command' argument in bash tool call.",
    }
    pycode.require_strings(toolcall, "parse_toolcall_actions",
                           [errors["no_tool_calls"], "Error parsing tool call arguments: ",
                            "Unknown tool '", errors["missing_argument"]])
    pycode.require_strings(toolcall, "format_toolcall_observation_messages",
                           ["action was not executed"])
    pycode.require_strings(pkg / "environments" / "local.py", "LocalEnvironment._check_finished",
                           [MARKER])
    pycode.require_strings(pkg / "environments" / "local.py", "LocalEnvironment.execute",
                           ["An error occurred while executing the command: "])
    pycode.require_strings(pkg / "models" / "utils" / "retry.py", "retry",
                           ["MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "10"])
    aborts = [a for a in _abort_exceptions(pkg / "models" / "litellm_model.py")
              if a != "KeyboardInterrupt"]
    agent_cfg = decl.settings["agent"]
    env_cfg = decl.settings["environment"]

    def where(rel: str, qual: str) -> str:
        return pycode.where(pkg / rel, qual, root)

    # --- settings and state ------------------------------------------------------------------
    settings = {
        "step_limit": {"type": "integer", "default": agent_cfg.get("step_limit", 0),
                       "path": "agent.step_limit", "set_by": "config/mini.yaml",
                       "description": "Model calls allowed; 0 means no limit."},
        "cost_limit": {"type": "number", "default": agent_cfg.get("cost_limit", 0),
                       "path": "agent.cost_limit", "set_by": "adapter (-l 0)",
                       "description": "Stop once the summed cost reaches this; 0 means no "
                                      "limit (Haskap's proxy holds the run's limits)."},
        "wall_time_limit_seconds": {
            "type": "integer", "default": agent_defaults["wall_time_limit_seconds"],
            "path": "agent.wall_time_limit_seconds", "set_by": "upstream default",
            "description": "Stop once this many whole seconds have passed; 0 means no limit."},
        "max_consecutive_format_errors": {
            "type": "integer", "default": agent_defaults["max_consecutive_format_errors"],
            "path": "agent.max_consecutive_format_errors", "set_by": "upstream default",
            "description": "Stop after this many format errors in a row; 0 means no limit."},
        "timeout": {"type": "integer", "default": env_cfg.get("timeout", env_defaults["timeout"]),
                    "path": "environment.timeout", "set_by": "upstream default",
                    "description": "Seconds a command may run before its process group is "
                                   "killed."},
        "env": {"type": "object", "default": env_cfg.get("env", {}), "path": "environment.env",
                "set_by": "config/mini.yaml",
                "description": "Variables added to every command's environment."},
        "cwd": {"type": "string", "default": "", "path": "environment.cwd",
                "set_by": "adapter (the run's workspace)",
                "description": "Where every command runs."},
        "cost_tracking": {"type": "string", "default": "ignore_errors",
                          "path": "model.cost_tracking", "set_by": "adapter "
                          "(MSWEA_COST_TRACKING)",
                          "description": "A call whose cost cannot be found counts as 0."},
    }
    state = {
        "messages": {"type": "array", "initial": []},
        "n_calls": {"type": "integer", "initial": 0},
        "cost": {"type": "number", "initial": 0.0},
        "elapsed_seconds": {"type": "integer", "initial": 0,
                            "description": "Whole seconds since the agent was made."},
        "n_consecutive_format_errors": {"type": "integer", "initial": 0},
        "submitted": {"type": "boolean", "initial": False},
        "submission": {"type": "string", "initial": ""},
    }
    templates = {"system_template": decl.system_prompt, **decl.templates}
    exit_statuses = ["Submitted", "LimitsExceeded", "TimeExceeded", "RepeatedFormatError",
                     *aborts, "<the error's type name>"]
    outputs = [
        spec.prop("exit_status", "string", "How the agent ended.", examples=exit_statuses),
        spec.prop("submission", "string", "What the submitting command printed after the "
                                          "marker line ('' unless Submitted)."),
        spec.prop("trajectory", "array", "Every message, as saved in trajectory.traj.json.",
                  items={"type": "object"}),
        spec.prop("change", "object", "The changes its commands made to the workspace."),
    ]
    inputs = [spec.prop("task", "string", "The task or problem statement.")]

    # --- components ----------------------------------------------------------------------------
    llm_config = spec.component(
        "OpenAiCompatibleConfig", "llm_config", "the run's model",
        "Chosen by the workflow: any chat model that calls tools, reached through Haskap's "
        "proxy.", haskap={
            "model": "chosen by the workflow",
            "client": "LiteLLM completion (OpenAI Chat Completions with tools)",
            "model_kwargs": decl.model_settings,
            "set_cache_control": {"when": "the model name contains anthropic, sonnet, opus or "
                                          "claude", "value": "default_end"},
            "tool_choice": "not sent (the provider's default, auto)",
        }, model_id=None, url=None, default_generation_parameters={})
    bash = spec.component(
        "ServerTool", "bash", bash_tool["function"]["name"],
        bash_tool["function"]["description"],
        haskap={"wire_schema": bash_tool,
                "runs": "a new /bin/sh -c subshell per call (subprocess shell=True), in cwd, "
                        "with the process environment plus env; stderr joined to stdout; its "
                        "own session, whose whole process group is killed at the timeout",
                "source": where("environments/local.py", "LocalEnvironment.execute")},
        inputs=[spec.prop("command", "string",
                          bash_tool["function"]["parameters"]["properties"]["command"]
                          ["description"])],
        outputs=[spec.prop("output", "string"), spec.prop("returncode", "integer"),
                 spec.prop("exception_info", "string")])
    provenance = {
        "repo": m.upstream.repo, "commit": m.upstream.commit, "tag": m.upstream.tag,
        "licence": m.upstream.licence, "authors": m.upstream.authors,
        "notice": (root / (m.upstream.licence_files or ["LICENSE.md"])[0]).read_text(
            encoding="utf-8").strip(),
        "modified": False, "modifications": [],
        "configured_by_adapter": ["agent.mode=yolo (-y)",
                                  "agent.confirm_exit=false (--exit-immediately)",
                                  "agent.cost_limit=0 (-l 0)",
                                  "model.cost_tracking=ignore_errors",
                                  "environment class: Haskap's checked local environment"],
    }
    agent = spec.component(
        "Agent", "mini-swe-agent.agent", "mini-swe-agent",
        "A small coding agent: it runs bash commands in the workspace until it submits.",
        haskap={"provenance": provenance, "loop": FLOW_ID,
                "first_user_message": "instance_template",
                "templates": templates},
        llm_config=spec.ref("llm_config"), system_prompt=decl.system_prompt, tools=[spec.ref("bash")],
        inputs=inputs, outputs=outputs)

    def rec(*pairs: tuple[str, str]) -> list[list[str]]:
        return [list(p) for p in pairs]

    nodes = [
        spec.node("StartNode", "start", inputs=inputs, outputs=inputs, haskap={
            "op": "init_messages", "start_clock": True,
            "messages": [{"role": "system", "template": "system_template"},
                         {"role": "user", "template": "instance_template"}],
            "source": where("agents/default.py", "DefaultAgent.run")}),
        spec.node("BranchingNode", "guard", name="limits",
                  mapping={"step_limit": "step_limit", "cost_limit": "cost_limit",
                           "wall_time": "wall_time"},
                  haskap={"op": "guard", "source": where("agents/default.py", "DefaultAgent.query"),
                          "rules": [
                              {"branch": "step_limit", "when": "0 < step_limit <= n_calls"},
                              {"branch": "cost_limit", "when": "0 < cost_limit <= cost"},
                              {"branch": "wall_time",
                               "when": "0 < wall_time_limit_seconds <= elapsed_seconds"}],
                          "records": {
                              "default": rec(("agent.limits", "within")),
                              "step_limit": rec(("agent.limits", "step_limit"),
                                                ("agent.step", "interrupt:LimitsExceeded")),
                              "cost_limit": rec(("agent.limits", "cost_limit"),
                                                ("agent.step", "interrupt:LimitsExceeded")),
                              "wall_time": rec(("agent.limits", "wall_time"),
                                               ("agent.step", "interrupt:TimeExceeded"))}}),
        spec.node("LlmNode", "llm", name="model turn", llm_config=spec.ref("llm_config"),
                  prompt_template="", outputs=[spec.prop("response", "object")],
                  haskap={"op": "llm_turn", "conversation": "messages",
                          "tools": ["bash"], "count": "n_calls", "add_cost_to": "cost",
                          "source": where("models/litellm_model.py", "LitellmModel.query"),
                          "cost": {"unpriced": "counts as 0 (cost_tracking ignore_errors)",
                                   "records": "model.cost"},
                          "retry": {
                              "client": {"max_retries": 2, "on_status": [408, 409, 429],
                                         "on_status_at_least": 500,
                                         "note": "the OpenAI client inside LiteLLM, short "
                                                 "backoff"},
                              "agent": {"max_attempts": 10, "abort_on": aborts,
                                        "wait": {"exponential": {"multiplier": 1, "min": 4,
                                                                 "max": 60}},
                                        "records": "model.retry",
                                        "source": where("models/utils/retry.py", "retry")}},
                          "errors": {"by_status": {"400": "BadRequestError",
                                                   "401": "AuthenticationError",
                                                   "403": "PermissionDeniedError",
                                                   "404": "NotFoundError",
                                                   "408": "Timeout",
                                                   "422": "UnprocessableEntityError",
                                                   "429": "RateLimitError",
                                                   "500": "InternalServerError",
                                                   "503": "ServiceUnavailableError"},
                                     "otherwise": "APIError",
                                     "records": rec(("agent.step", "uncaught"))},
                          "on_error": "end_error"}),
        spec.node("BranchingNode", "parse", name="tool calls well formed?",
                  mapping={"format_error": "format_error"},
                  haskap={"op": "parse_tool_calls", "tools": {"bash": {"required": ["command"]}},
                          "source": where("models/utils/actions_toolcall.py",
                                          "parse_toolcall_actions"),
                          "errors": errors, "template": "format_error_template",
                          "template_variables": ["error", "actions", "has_tool_calls",
                                                 "finish_reason"],
                          "records_into": "model.parse",
                          "on_ok": "append the assistant message with its parsed actions",
                          "on_format_error": "the assistant message is not kept; its cost is",
                          "records": {"format_error": rec(("agent.step", "format_error"))}}),
        spec.node("BranchingNode", "format_errors", name="too many format errors?",
                  mapping={"repeated": "repeated"},
                  haskap={"op": "count_format_error", "counter": "n_consecutive_format_errors",
                          "source": where("agents/default.py", "DefaultAgent.run"),
                          "rules": [{"branch": "repeated",
                                     "when": "0 < max_consecutive_format_errors <= "
                                             "n_consecutive_format_errors"}],
                          "records": {"repeated": rec(("agent.format_errors", "repeated")),
                                      "default": rec(("agent.format_errors", "below_limit"))}}),
        spec.node("ToolNode", "run", name="run the commands", tool=spec.ref("bash"),
                  haskap={"op": "run_tool_calls", "observation_template": "observation_template",
                          "source": where("agents/interactive.py",
                                          "InteractiveAgent.execute_actions"),
                          "marker": MARKER,
                          "submitted_when": "the output, leading whitespace removed, has the "
                                            "marker as its first line (stripped) and the "
                                            "command returned 0",
                          "submission": "the rest of that output after its first line",
                          "stop_after_submission": True,
                          "submitting_output_kept": False,
                          "not_executed": {"output": "", "returncode": -1,
                                           "exception_info": "action was not executed"},
                          "exception_info": "An error occurred while executing the command: "
                                            "{error}",
                          "timeout_error": "Command '{command}' timed out after {timeout} "
                                           "seconds",
                          "records_into": {"execute": "env.execute", "finished": "env.finished",
                                           "padding": "observation.padding"}}),
        spec.node("BranchingNode", "submitted", name="submitted?",
                  mapping={"submitted": "submitted"},
                  haskap={"op": "check_submitted",
                          "rules": [{"branch": "submitted", "when": "submitted"}],
                          "effects": {"default": {"n_consecutive_format_errors": 0}},
                          "records": {"submitted": rec(("agent.step", "interrupt:Submitted")),
                                      "default": rec(("agent.step", "clean"))}}),
    ]

    def end(cid: str, status: str, content: str, *, outcome: str = "completed") -> dict:
        return spec.node("EndNode", cid, branch_name=status, outputs=outputs, haskap={
            "op": "exit", "exit_status": status, "content": content,
            "process_exit": "0" if outcome == "completed" else "nonzero",
            "haskap_outcome": outcome})

    nodes += [
        end("end_submitted", "Submitted", "{submission}"),
        end("end_limits", "LimitsExceeded", "LimitsExceeded"),
        end("end_time", "TimeExceeded", "TimeExceeded"),
        end("end_repeated", "RepeatedFormatError", "RepeatedFormatError"),
        end("end_error", "{error_type}", "{error}", outcome="failed"),
    ]
    edges = [
        spec.edge("start", "guard"),
        spec.edge("guard", "llm", "default"),
        spec.edge("guard", "end_limits", "step_limit"),
        spec.edge("guard", "end_limits", "cost_limit"),
        spec.edge("guard", "end_time", "wall_time"),
        spec.edge("llm", "parse"),
        spec.edge("parse", "run", "default"),
        spec.edge("parse", "format_errors", "format_error"),
        spec.edge("format_errors", "end_repeated", "repeated"),
        spec.edge("format_errors", "guard", "default", loop=True),
        spec.edge("run", "submitted"),
        spec.edge("submitted", "end_submitted", "submitted"),
        spec.edge("submitted", "guard", "default", loop=True),
    ]

    # --- branch points: every decision in the code, and how each is seen ----------------------
    headless = "Haskap runs it headless"
    bps = [
        {"id": "agent.limits", "nodes": ["guard"], "observe": {"site": "agent.limits"},
         "source": where("agents/default.py", "DefaultAgent.query"),
         "arms": [_arm("within"), _arm("step_limit"), _arm("cost_limit"), _arm("wall_time")]},
        {"id": "agent.step", "nodes": ["guard", "llm", "parse", "submitted"],
         "observe": {"site": "agent.step"},
         "source": where("agents/default.py", "DefaultAgent.run"),
         "arms": [_arm("clean"), _arm("format_error"), _arm("interrupt:Submitted"),
                  _arm("interrupt:LimitsExceeded"), _arm("interrupt:TimeExceeded"),
                  _arm("uncaught"),
                  _arm("interrupt:UserInterruption", False,
                       f"raised only by a person at a terminal; {headless}")]},
        {"id": "agent.format_errors", "nodes": ["format_errors"],
         "observe": {"site": "agent.format_errors"},
         "source": where("agents/default.py", "DefaultAgent.run"),
         "arms": [_arm("below_limit"), _arm("repeated")]},
        {"id": "model.parse", "nodes": ["parse"], "observe": {"site": "model.parse"},
         "source": where("models/utils/actions_toolcall.py", "parse_toolcall_actions"),
         "arms": [_arm("ok"), _arm("no_tool_calls"), _arm("bad_arguments"),
                  _arm("unknown_tool"), _arm("missing_command")]},
        {"id": "model.retry", "nodes": ["llm"], "observe": {"site": "model.retry"},
         "source": where("models/litellm_model.py", "LitellmModel.query"),
         "arms": [_arm("first_attempt"), _arm("retry")]},
        {"id": "model.cost", "nodes": ["llm"], "observe": {"site": "model.cost"},
         "source": where("models/litellm_model.py", "LitellmModel._calculate_cost"),
         "arms": [_arm("priced"), _arm("unpriced_ignored"),
                  _arm("unpriced_raise", False, "the adapter sets cost_tracking "
                                                "ignore_errors (MSWEA_COST_TRACKING)")]},
        {"id": "env.execute", "nodes": ["run"], "observe": {"site": "env.execute"},
         "source": where("environments/local.py", "LocalEnvironment.execute"),
         "arms": [_arm("ran"), _arm("exception")]},
        {"id": "env.finished", "nodes": ["run"], "observe": {"site": "env.finished"},
         "source": where("environments/local.py", "LocalEnvironment._check_finished"),
         "arms": [_arm("no_marker"), _arm("marker_nonzero_returncode"), _arm("submitted")]},
        {"id": "observation.padding", "nodes": ["run"], "observe": {"site": "observation.padding"},
         "source": where("models/utils/actions_toolcall.py",
                         "format_toolcall_observation_messages"),
         "arms": [_arm("all_executed"), _arm("padded")]},
        {"id": "observation.role", "nodes": [], "observe": {"site": "observation.role"},
         "source": where("models/utils/actions_toolcall.py",
                         "format_toolcall_observation_messages"),
         "arms": [_arm("tool"), _arm("user", False, "only commands a person types (human "
                                                    f"mode); {headless}")]},
        {"id": "template.format_error", "nodes": ["parse"],
         "observe": {"classify": {"message": {"role": "user", "interrupt_type": "FormatError"},
                                  "arms": [["truncation", _TRUNCATION],
                                           ["general", _TOOL_ERROR]]}},
         "source": "config/mini.yaml: model.format_error_template",
         "arms": [_arm("truncation"), _arm("general")]},
        {"id": "template.observation.length", "nodes": ["run"],
         "observe": {"classify": {"message": {"role": "tool"},
                                  "arms": [["long", r'"warning": "Output too long\."'],
                                           ["short", r'"output":']]}},
         "source": "config/mini.yaml: model.observation_template",
         "arms": [_arm("short"), _arm("long")]},
        {"id": "template.observation.exception", "nodes": ["run"],
         "observe": {"classify": {"message": {"role": "tool"},
                                  "arms": [["with", r'"exception_info":'], ["without", ""]]}},
         "source": "config/mini.yaml: model.observation_template",
         "arms": [_arm("without"), _arm("with")]},
        {"id": "interactive.mode", "nodes": [], "observe": {"site": "interactive.mode"},
         "source": where("agents/interactive.py", "InteractiveAgent.query"),
         "arms": [_arm("lm"), _arm("human", False, "the adapter passes -y (yolo)")]},
        {"id": "interactive.limits", "nodes": [], "observe": {"site": "interactive.limits"},
         "source": where("agents/interactive.py", "InteractiveAgent.query"),
         "arms": [_arm("time_exceeded"), _arm("noninteractive_raise"),
                  _arm("prompt_new_limits", False, "its standard input is not a terminal "
                                                   "in its jail")]},
        {"id": "interactive.confirm", "nodes": [], "observe": {"site": "interactive.confirm"},
         "source": where("agents/interactive.py",
                         "InteractiveAgent._ask_confirmation_or_interrupt"),
         "arms": [_arm("skip"), _arm("ask", False, "the adapter passes -y (yolo)")]},
        {"id": "interactive.confirm_exit", "nodes": [],
         "observe": {"site": "interactive.confirm_exit"},
         "source": where("agents/interactive.py",
                         "InteractiveAgent._check_for_new_task_or_submit"),
         "arms": [_arm("submit"), _arm("ask_user", False,
                                       "the adapter passes --exit-immediately")]},
        {"id": "interactive.keyboard_interrupt", "nodes": [],
         "observe": {"site": "interactive.keyboard_interrupt"},
         "source": where("agents/interactive.py", "InteractiveAgent.step"),
         "arms": [_arm("interrupted", False, "Haskap stops an entry by ending its jail, "
                                             "never with Ctrl-C")]},
    ]
    template_variables = {
        "system_template, instance_template": [
            "every agent setting (AgentConfig and InteractiveAgentConfig fields)",
            "every environment setting (cwd, env, timeout)",
            "system, node, release, version, machine (platform.uname of where it runs)",
            "every process environment variable",
            "every model setting (LitellmModelConfig fields)",
            "n_model_calls, model_cost, elapsed_seconds", "task"],
        "observation_template": ["output (output, returncode, exception_info)",
                                 "and everything the instance template sees"],
        "format_error_template": ["error", "actions", "has_tool_calls", "finish_reason"],
        "merge_order": "agent settings < environment (config, uname, process environment) < "
                       "model settings < counters < task; later wins",
    }
    root_meta = {
        "schema": spec.SCHEMA, "entry": m.id, "entry_point": "solve",
        "provenance": provenance, "settings": settings, "state": state,
        "templates": templates, "template_variables": template_variables,
        "branch_points": bps, "sub_agents": [],
        "exit_message": {"role": "exit", "extra": ["exit_status", "submission"]},
        "trajectory": "messages in order: system, user, then per turn the assistant message "
                      "and one tool message per tool call (or one user message on a format "
                      "error), and last an exit message",
        "completeness": {"methods": ["declarations: config/mini.yaml",
                                     "instrumented clone: patches/*.patch",
                                     ("code: BASH_TOOL, AgentConfig, LocalEnvironmentConfig, "
                                      "error texts, abort exceptions"),
                                     "traffic: the stand-in's requests (cross-check only)"],
                         "fidelity_suite": "fidelity.yaml"},
    }
    flow = spec.component(
        "Flow", FLOW_ID, "mini-swe-agent: solve",
        "mini-swe-agent's loop, exactly: query the model, run its bash commands, until it "
        "submits or a limit stops it.", haskap=root_meta,
        inputs=inputs, outputs=outputs, start_node=spec.ref("start"),
        nodes=[spec.ref(n["id"]) for n in nodes], control_flow_connections=edges,
        data_flow_connections=[])
    return spec.document(flow, [llm_config, bash, agent, *nodes])
