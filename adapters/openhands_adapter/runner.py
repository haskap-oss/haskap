# adapters/openhands_adapter/runner.py
# Purpose: How Haskap starts OpenHands (its software-agent SDK and tools, unmodified, from the
#   pinned source with their own locked dependencies) and reads how it ended: its default
#   coding agent run headless by shim/haskap_openhands.py on the task, in the working copy,
#   its model through LiteLLM at Haskap's proxy with the run's grant token, its terminal's
#   commands checked first by the shared PreToolUse hook (adapters/_shared/injail), its
#   iterations bounded, its state and every home folder in the run's scratch, its and its
#   browser library's telemetry off. A task's "preset:" line picks another of its presets
#   (gemini: its Gemini-style file tools; gpt5: its apply_patch; planning: its read-only
#   planning agent, its PLAN.md the run's report), and a "tools:" line adds its other tools
#   (glob, grep, apply_patch, its Gemini file tools, planning_file_editor, ask_oracle: the
#   run's model as its "oracle" profile, held in its process; tom_consult and
#   sleeptime_compute: its Tom agent, what it keeps in own_runs.py; workflow: its scripts
#   run in a process apart, on Linux; start_child_conversation: the task then runs on its own
#   agent server, and what each child answered and changed is in the run's results). delegate is
#   refused (REFUSED_TOOLS says why).
#   On Windows its terminal is its own there (its WindowsTerminal: a PowerShell session), found on
#   its PATH, and its hook's line is one cmd.exe reads, its settings in the environment.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

from adapters._shared import jail_path, kept_only, model_env, own_sessions, passed_on
from adapters._shared.injail import helper_bin
from adapters.openhands_adapter import own_runs
from harness.entries.contract import LaunchPlan, Outcome, request_bound
from harness.runtime import anchored, request_limit

HERE = Path(__file__).resolve().parent
# Its plan, as its planning preset writes it (kept as the run's report).
PLAN = "PLAN.md"
# Its presets (openhands-tools/openhands/tools/preset: get_default_agent, get_gemini_agent,
# get_gpt5_agent, get_planning_agent).
PRESETS = ("default", "gemini", "gpt5", "planning")
# The tools a "tools:" line may add to its preset's (by their registered names), and the
# names that stand for several: its Gemini file tools, its Tom agent's two.
TOOLS = ("terminal", "file_editor", "task_tracker", "glob", "grep", "apply_patch",
         "read_file", "write_file", "edit", "list_directory", "planning_file_editor",
         "ask_oracle", "tom_consult", "sleeptime_compute", "workflow", "start_child_conversation")
GROUPS = {"gemini": ("read_file", "write_file", "edit", "list_directory"),
          "tom": ("tom_consult", "sleeptime_compute"),
          # (By the names of their tool set and their module.)
          "workflow_tool_set": ("workflow",), "child_conversation": ("start_child_conversation",)}
# The variable its agent server's key is in (its own name for it).
SERVER_KEY = "OH_SESSION_API_KEYS_0"
# The folder of the run's results its child conversations' answers and patches go in.
CHILDREN = "child-conversations"
# Its tools not offered, and why.
REFUSED_TOOLS = {
    "delegate": "it is deprecated upstream (kept only to read stored events); its sub-agents "
                "(its task tool) are offered by \"subagents: on\"",
}


# Returns: (its preset, the tools the task adds) from the task's "preset:" and "tools:" lines.
# Errors: ValueError for a preset it has not, a tool it has not, or one refused (REFUSED_TOOLS).
def tools_of(text: str) -> tuple[str, list[str]]:
    import re

    presets = re.findall(r"^\s*preset\s*:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    preset = presets[-1].lower() if presets else "default"
    if preset not in PRESETS:
        raise ValueError(f"OpenHands has no preset {preset!r} ({', '.join(PRESETS)})")
    tools: list[str] = []
    for line in re.findall(r"^\s*tools\s*:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE):
        for name in (n.strip().lower() for n in re.split(r"[,\s]+", line) if n.strip()):
            if name in REFUSED_TOOLS:
                raise ValueError(f"OpenHands' {name} tool is not offered: "
                                 f"{REFUSED_TOOLS[name]}")
            if name not in TOOLS and name not in GROUPS:
                raise ValueError(f"OpenHands has no tool {name!r} "
                                 f"({', '.join((*TOOLS, *GROUPS))})")
            tools += GROUPS.get(name, (name,))
    return preset, list(dict.fromkeys(tools))


def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Returns: (its PreToolUse hook's command line, which checks every command its terminal runs; what
#   that needs in the environment; the folders of its PATH). A POSIX shell's line names its own
#   settings; on Windows its SDK runs the line with cmd.exe, so they are the environment's, and
#   PowerShell, its terminal there, is on its PATH.
def _hook(shared: Path, risk_socket: str) -> tuple[str, dict[str, str], tuple[Path, ...]]:
    script = shared / "pretooluse_hook.py"
    if sys.platform != "win32":
        return ("HASKAP_SHELL_TOOLS='[\"terminal\"]' "
                f"HASKAP_RISK_SOCKET={risk_socket} {helper_bin.command(script, shared)}"), {}, ()
    import subprocess

    from adapters.qwen_code_adapter import runner as qwen
    from harness.subscription import codex_runtime

    line = subprocess.list2cmdline([codex_runtime.system_python(), "-I", str(script), str(shared)])
    return (line, {"HASKAP_SHELL_TOOLS": '["terminal"]', "HASKAP_RISK_SOCKET": risk_socket},
            (Path(qwen.windows_powershell()).parent,))


class _Runner:

    def prepare(self, ctx):
        from harness.entries import install

        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("OpenHands needs a task")
        python = install.venv_python(ctx.install_dir / "venv")
        shared = HERE.parent / "_shared" / "injail"
        src = ctx.entry.source_dir
        hook, hook_env, folders = _hook(shared, ctx.risk_socket)
        s = ctx.scratch
        env = {
            "HOME": str(s), "TMPDIR": str(s), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            # The SDK and its tools from the read-only source, and func-timeout (its browser
            # tool's, pinned as its lock's source archive: the manifest's data) beside them.
            "PYTHONPATH": os.pathsep.join(str(p) for p in (
                src / "openhands-sdk", src / "openhands-tools", ctx.install_dir / "pylibs")),
            **({"PATH": jail_path.jail_path(*folders, git=True)} if folders else {}),
            **hook_env,
            "HASKAP_OH_MODEL": model_env.litellm_model(ctx, _protocol(ctx.model)),
            "HASKAP_OH_BASE_URL": model_env.base_url(ctx),
            "HASKAP_OH_TOKEN": ctx.proxy_token, "HASKAP_OH_HOOK": hook,
            # The token is its model client's alone: the shim's grant guard keeps it from
            # every program it starts (adapters/_shared/injail/grant_guard.py, from
            # HASKAP_SHARED).
            "HASKAP_CLIENT_ONLY": "HASKAP_OH_TOKEN", "HASKAP_SHARED": str(shared),
            "HASKAP_OH_STATE": str(s / "openhands"),
            "HASKAP_OH_MAX_ITERATIONS": str(
                request_bound(ctx) or request_limit.MAX),
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            # Its browser library's telemetry, and any observability exporter, off.
            "ANONYMIZED_TELEMETRY": "false", "OTEL_SDK_DISABLED": "true",
        }
        import json
        import re

        from adapters._shared import ask_tool, web_tool

        text = Path(task).read_text(encoding="utf-8")
        if re.search(r"^\s*sub-?agents:\s*(on|yes|true)\s*$", text, re.MULTILINE | re.IGNORECASE):
            env["HASKAP_OH_SUBAGENTS"] = "1"
        # Its public skills (its SDK's load_public_skills), from the pinned copy of
        # OpenHands/extensions in its installation (its own EXTENSIONS_PATH: nothing cloned),
        # with a "marketplace:" line naming one of its marketplaces (or "all").
        if re.search(r"^\s*public[- ]skills:\s*(on|yes|true)\s*$", text, re.MULTILINE | re.IGNORECASE):
            env["HASKAP_OH_PUBLIC_SKILLS"] = "1"
            env["EXTENSIONS_PATH"] = str(ctx.install_dir / "extensions")
            m = re.search(r"^\s*marketplace:\s*([A-Za-z0-9_-]{1,64})\s*$", text, re.MULTILINE)
            if m:
                if m.group(1) != "all" and not (ctx.install_dir / "extensions" / "marketplaces"
                                                / f"{m.group(1)}.json").is_file():
                    raise ValueError(f"OpenHands' public skills have no marketplace "
                                     f"{m.group(1)!r}")
                env["HASKAP_OH_MARKETPLACE"] = m.group(1)
        # Its other presets ("preset: gemini|gpt5|planning") and its tools beyond its preset's
        # ("tools: glob, grep, ask_oracle..."), as its SDK wires them (tools_of).
        preset, tools = tools_of(text)
        env["HASKAP_OH_PRESET"] = preset
        if tools:
            env["HASKAP_OH_TOOLS"] = json.dumps(tools)
        if "workflow" in tools:
            from adapters._shared.injail import script_cell

            if not script_cell.available():
                raise ValueError("OpenHands' workflow tool needs Linux (its scripts run closed in "
                                 "by the Linux kernel)")
        if "start_child_conversation" in tools:
            # Its agent server (shim/haskap_oh_server.py): its key, made for this run, held like
            # the grant.
            env.update({"HASKAP_OH_SERVER": str(s / "agent-server"),
                        "HASKAP_OH_CHILDREN": str(ctx.outputs_dir / CHILDREN),
                        SERVER_KEY: secrets.token_hex(32),
                        "HASKAP_CLIENT_ONLY": f"{env['HASKAP_CLIENT_ONLY']},{SERVER_KEY}"})
        if preset == "planning" or "planning_file_editor" in tools:
            # Its plan (PLAN.md, its planning file editor's plan_path): the run's report.
            env["HASKAP_OH_PLAN"] = str(ctx.outputs_dir / PLAN)
        rw, moved = [ctx.workspace, ctx.outputs_dir, s], ()
        if "tom_consult" in tools or "sleeptime_compute" in tools:
            # Its Tom agent (tom-swe, in its lock) on the run's model at the proxy, by its own
            # variables, its key the grant (read in its process only, as its model client's);
            # its user model and the conversations it indexes in OpenHands' own user folder
            # (OH_PERSISTENCE_DIR, ~/.openhands upstream), kept in its home across the runs on
            # this project (own_runs.py), this run's conversation among them.
            at = own_sessions.place(ctx)
            user = own_runs.folder(at)
            # (Only those: OpenHands starts the plugins of that folder, their hooks and
            # servers too, and takes its instructions from its SOUL.md, so a run that could
            # write there would decide what every later one does.)
            moved = kept_only.only(at.home, own_runs.HOME_DIR, own_runs.TOM_KEEPS, s)
            rw += [anchored.folder(user, d) for d in (*own_runs.TOM_KEEPS, own_runs.MEMORY)]
            env.update({"LITELLM_API_KEY": ctx.proxy_token,
                        "LITELLM_BASE_URL": env["HASKAP_OH_BASE_URL"],
                        "DEFAULT_LLM_MODEL": env["HASKAP_OH_MODEL"],
                        "OH_PERSISTENCE_DIR": str(user),
                        "HASKAP_OH_STATE": str(user / "conversations"),
                        "HASKAP_CLIENT_ONLY": env["HASKAP_CLIENT_ONLY"] + ",LITELLM_API_KEY"})
        servers = {name: {"command": x["command"], "args": list(x["args"]),
                          "env": {**dict(x["env"]), "HASKAP_OH_TOKEN": "",
                                  **{n: "" for n in ("LITELLM_API_KEY", SERVER_KEY)
                                     if n in env}}}
                   for name, x in {**web_tool.servers(ctx), **ask_tool.servers(ctx)}.items()}
        if servers:
            env["HASKAP_OH_MCP"] = json.dumps(servers)
        argv = (str(python), str(HERE / "shim" / "haskap_openhands.py"), str(task))
        interpreter = install.interpreter_root(ctx.install_dir)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.workspace,
                          ro=(ctx.install_dir, src, HERE / "shim", shared, Path(task),
                              *((interpreter,) if interpreter else ()), *jail_path.git_folder()),
                          rw=tuple(rw), sealed=moved)

    # Gives what its Tom agent learned of the person to the other projects' runs, however this one ended.
    def ended(self, ctx) -> None:
        at = own_sessions.place(ctx)
        if own_sessions.own_folder(at).is_dir():
            own_runs.person(at)

    # What it left for the person's other projects (harness.entries.run puts it in the outcome).
    def passed_on(self, ctx) -> str:
        return passed_on.said(own_sessions.place(ctx))

    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail="OpenHands finished its task." + kept_only.said(ctx.scratch))
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"OpenHands exited with status {returncode}." + kept_only.said(ctx.scratch))


RUNNER = _Runner()
