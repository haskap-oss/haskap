# adapters/aide_adapter/runner.py
# Purpose: How Haskap starts AIDE (WecoAI/aideml, unmodified, its `aide` command run from the
#   pinned source on its pinned installation by shim/haskap_aide_run.py) and reads how it
#   ended. Everything is set through its documented OmegaConf options and the environment
#   variables its model clients read:
#   * the task's description is its desc_file, the data folder (the ``data`` input, else
#     the workspace) its data_dir, copied into its own workspace in the run's scratch;
#   * its code, feedback and report models are all the run's model, at Haskap's proxy with
#     the run's grant token: a Claude model through its Anthropic client
#     (ANTHROPIC_BASE_URL), any other through its OpenAI-compatible client
#     (OPENAI_BASE_URL, Chat Completions);
#   * its logs (journal.json, report.md, tree_plot.html, best_solution.py) go to the
#     outputs folder; the best solution is also put into the workspace as the change;
#   * its report is written on every client: on its OpenAI-compatible client v0.2.2 sends
#     the report request's max_tokens as max_output_tokens (a Responses API parameter) to
#     Chat Completions, which its OpenAI library refuses, so the shim gives that library's
#     Chat Completions call the same limit as max_completion_tokens (AIDE's own files
#     unchanged).
#   A task may start with settings lines (steps:, drafts:, timeout:) before its
#   description.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# An OpenAI model (gpt-*, o1..o9*, codex-mini-latest) or a Gemini model (gemini-*) AIDE would
# send to api.openai.com or Google's API itself, whatever OPENAI_BASE_URL says
# (aide/backend/__init__.py, backend_openai.py, backend_gemini.py). So for such a model
# (the ChatGPT plan's, an OpenAI key's, a local model named gpt-oss) AIDE is given the run's
# model under a name of Haskap's (MODEL_NAME) that its own rule sends to its
# OpenAI-compatible client at OPENAI_BASE_URL, the proxy, and the proxy reads that name back
# as the run's model on this run's grant alone (LaunchPlan.model_names).

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import grant_env, model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# AIDE's experiment name (its log and workspace folders are <index>-<name>).
EXP_NAME = "haskap"
# The model names AIDE sends to OpenAI's or Google's own address, never to OPENAI_BASE_URL
# (its determine_provider and backend_openai.is_openai_model).
_OWN_ADDRESS = re.compile(r"^(gpt-.*|o\d+(-.*)?|codex-mini-latest|gemini-.*)$")
# Settings a task may start with, one per line, before its description, with their bounds:
# steps (agent.steps), drafts (agent.search.num_drafts), timeout (exec.timeout, seconds per
# script).
_SETTING = re.compile(r"^\s*(steps|drafts|timeout)\s*:\s*(\d+)\s*$", re.IGNORECASE)
BOUNDS = {"steps": (1, 100), "drafts": (1, 20), "timeout": (10, 3600)}
# The name AIDE is given for a model it would otherwise send to its provider's own address:
# none of its own patterns match it, so with OPENAI_BASE_URL set its determine_provider
# sends it to its OpenAI-compatible client (Chat Completions) at the proxy.
MODEL_NAME = "haskap-run-model"
# AIDE's own defaults, but for the time each script may run (its default is an hour; the
# entry point's whole run is bounded by its manifest's timeout).
DEFAULTS = {"steps": 20, "drafts": 5, "timeout": 600}


# Returns: (the task's description, its settings) from the task's text: leading
#   ``steps:``, ``drafts:`` and ``timeout:`` lines, then the description.
# Errors: ValueError for no description or a setting out of its bounds.
def parse_task(text: str) -> tuple[str, dict[str, int]]:
    rows = text.replace("\r\n", "\n").split("\n")
    settings = dict(DEFAULTS)
    while rows and (not rows[0].strip() or _SETTING.match(rows[0])):
        m = _SETTING.match(rows.pop(0))
        if m:
            name, value = m.group(1).lower(), int(m.group(2))
            low, high = BOUNDS[name]
            if not low <= value <= high:
                raise ValueError(f"{name}: must be from {low} to {high}")
            settings[name] = value
    desc = "\n".join(rows).strip()
    if not desc:
        raise ValueError("the task has no description of what to model")
    return desc, settings


# Returns: (the model name AIDE is given for ``ctx.model``, {that name: the run's model}
#   when it is Haskap's name for it): the bare model, or MODEL_NAME for a model AIDE would
#   send to its provider's own address.
# Errors: ValueError for no model.
def aide_model(ctx) -> tuple[str, dict[str, str]]:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    if not bare:
        raise ValueError("AIDE needs a model")
    if _OWN_ADDRESS.match(bare):
        return MODEL_NAME, {MODEL_NAME: bare}
    return bare, {}


# Returns: The data folder: the ``data`` input, else the workspace.
# Errors: ValueError when it is not a folder or holds no file.
def data_dir(ctx) -> Path:
    given = ctx.inputs.get("data")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        raise ValueError(f"its data must be a folder: {folder}")
    if not any(p.is_file() for p in folder.rglob("*")):
        raise ValueError(f"{folder} holds no data file")
    return folder


class _Runner:

    # Returns: The launch of AIDE's command over the data with the task's description.
    # Errors: ValueError without a task, data or a model.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("AIDE needs a task: what to model and how it is scored")
        desc, settings = parse_task(Path(task).read_text(encoding="utf-8"))
        model, names = aide_model(ctx)
        data = data_dir(ctx)
        desc_file = ctx.scratch / "task.md"
        desc_file.write_text(desc + "\n", encoding="utf-8")
        python = ctx.install_dir / "venv" / "bin" / "python"
        options = [
            f"data_dir={data}", f"desc_file={desc_file}",
            f"log_dir={ctx.outputs_dir}", f"workspace_dir={ctx.scratch / 'workspaces'}",
            f"exp_name={EXP_NAME}",
            f"agent.steps={settings['steps']}",
            f"agent.search.num_drafts={settings['drafts']}",
            f"exec.timeout={settings['timeout']}",
            f"agent.code.model={model}", f"agent.feedback.model={model}",
            f"report.model={model}",
            "generate_report=True",
        ]
        argv = (str(python), "-m", "haskap_aide_run", "--workspace", str(ctx.workspace),
                "--", *options)
        base = model_env.base_url(ctx)
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "120",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
            "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            # Its program first, then its own source.
            "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
            # Plots its scripts make are written, never shown.
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
            # Both its clients at the proxy, with the grant token (never a key).
            "OPENAI_BASE_URL": base, "OPENAI_API_KEY": ctx.proxy_token,
            "ANTHROPIC_BASE_URL": base, "ANTHROPIC_API_KEY": ctx.proxy_token,
            "DO_NOT_TRACK": "1",
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
              *((interpreter,) if interpreter else ())]
        if data != ctx.workspace:
            ro.append(data)
        # With Haskap's grant guard in its process. The Python its model writes runs in a
        # fork of that process (its interpreter's child): confined, and without the grant in
        # its environment, but with a copy of the process's memory, where its model client
        # holds the token (grant_env.GUARDS: same-process; its Risk line says so).
        return grant_env.guard_python(
            LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                       rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch), model_names=names),
            forked=True)

    # Returns: Completed when AIDE finished, kept a best solution and at least one of its
    #   solutions ran without a bug (the detail names the best validation metric); failed
    #   when every solution it tried had a bug, or otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            why = "it kept no best solution" if returncode == 4 else f"status {returncode}"
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"AIDE exited with {why}.")
        journal = next((o for o in outputs if o.name == "journal"), None)
        summary = journal_summary(journal.path) if journal else {}
        if not summary.get("good"):
            return Outcome(status="failed", outputs=outputs,
                           problems=("journal: no solution ran without a bug",),
                           detail=f"AIDE tried {summary.get('steps', 0)} solutions; every "
                                  "one had a bug.")
        best = summary["best"]
        better = "higher" if best.get("maximize") else "lower"
        return Outcome(status="completed", outputs=outputs,
                       detail=f"AIDE tried {summary['steps']} solutions ({summary['good']} ran "
                              f"without a bug); its best scored {best['value']:.6g} on its "
                              f"validation metric ({better} is better).")


# Returns: {"steps": nodes, "good": nodes without a bug, "best": the best one's metric
#   ({"value", "maximize"}) or None}, read from AIDE's journal.json; {} when unreadable.
def journal_summary(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    nodes = data.get("nodes") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        return {}
    good = [n for n in nodes if isinstance(n, dict) and not n.get("is_buggy")
            and isinstance((n.get("metric") or {}).get("value"), (int, float))]
    best = None
    if good:
        maximize = bool((good[0].get("metric") or {}).get("maximize"))
        pick = max if maximize else min
        m = pick(good, key=lambda n: n["metric"]["value"])["metric"]
        best = {"value": float(m["value"]), "maximize": maximize}
    return {"steps": len(nodes), "good": len(good), "best": best}


RUNNER = _Runner()
