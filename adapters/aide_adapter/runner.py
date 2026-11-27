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
#   Its web UI (the "webui" entry point: aide/webui/app.py, Streamlit, as its README starts
#   it) runs by the same shim in the same environment, on loopback in the jail for Haskap's
#   preview, from a copy of its package in the run's scratch (it saves what is uploaded to it
#   into <its source>/input, which the pinned copy has read-only); its Experiment's models are
#   the run's and its logs go to the outputs folder, given as its command line's options
#   would be, and its optional task's aide: lines are its other configuration.
#   On a computer with an NVIDIA GPU (its jail is then given the GPU's device nodes: manifest
#   compute.gpu "optional") the Python it runs, and so the code its model writes, has the
#   GPU: its cuda layer (PyTorch, torchvision and torchaudio as the PyTorch project's CUDA
#   12.8 builds with NVIDIA's CUDA libraries, install.environments "cuda") is found before the
#   main environment's CPU builds of the same releases, as a pip install of its stack on such a
#   computer would give it; elsewhere the CPU builds, as before.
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
import shutil
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# AIDE's experiment name (its log and workspace folders are <index>-<name>).
EXP_NAME = "haskap"
# Its web UI's port (Streamlit's own default), on loopback in the jail.
WEBUI_PORT = 8501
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
# Its other configuration (aide/utils/config.yaml) a task's "aide:" line may set, key=value as
# its own command line takes it (agent.k_fold_validation=5, agent.expose_prediction=true,
# agent.data_preview=false, agent.code.temp=0.5, agent.search.max_debug_depth=3,
# agent.search.debug_prob=0.5, preprocess_data=false, copy_data=false, generate_report=false,
# exec.agent_file_name=runfile.py...); its folders and models are the run's.
REFUSED_KEYS = ("data_dir", "desc_file", "log_dir", "workspace_dir", "exp_name", "goal",
                "eval", "agent.code.model", "agent.feedback.model", "report.model")


# Returns: Its configuration from the task's "aide:" lines, each key=value.
# Errors: ValueError for one it may not set.
def task_config(text: str) -> list[str]:
    out = []
    for m in re.finditer(r"^\s*aide\s*:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE):
        for item in m.group(1).split():
            key = item.split("=", 1)[0]
            if "=" not in item or not re.fullmatch(r"[a-z_]+(\.[a-z_]+)*", key) \
                    or key in REFUSED_KEYS:
                raise ValueError(f"an aide: line sets key=value of its configuration, not "
                                 f"{item!r}")
            out.append(item)
    return out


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


# Its GPU layer (install.environments "cuda": PyTorch's CUDA builds and NVIDIA's libraries).
CUDA_LAYER = "cuda"


# Returns: The site-packages of its cuda layer for this run, when it reads on an NVIDIA GPU:
#   it runs on this computer (a machine's GPU is found there, not here, so a run there stays
#   on its CPU) and this computer has one, which the broker then gives its jail (its GPU
#   device nodes, NVIDIA's among them: compute.gpu "optional"); the layer installed on this
#   first run given the GPU when it is not yet (harness.entries.install.gpu_environment). None
#   otherwise, and when that install fails (the CPU, as before).
def cuda_site(ctx) -> Path | None:
    if getattr(ctx, "compute", "local") != "local":
        return None
    from harness.entries import install

    try:
        env = install.gpu_environment(ctx.entry, ctx.install_dir, CUDA_LAYER)
    except install.InstallError as exc:
        print(f"its GPU layer could not be installed, so it runs on the CPU: {exc}",
              file=sys.stderr)
        return None
    found = sorted(env.glob("lib/python3*/site-packages")) if env is not None else []
    return found[0] if len(found) == 1 else None


# Returns: The environment of its launch: its program and source on PYTHONPATH (``source``),
#   both its model clients at the proxy with the run's grant token; on an NVIDIA GPU its cuda
#   layer between them, so its PyTorch is the CUDA build (the layer holds only those builds
#   and what they need; everything else comes from the main environment, after it).
def _env(ctx, source: Path) -> dict[str, str]:
    base = model_env.base_url(ctx)
    cuda = cuda_site(ctx)
    return {
        "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
        "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "120",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
        "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
        # Its program first, then its own source.
        "PYTHONPATH": ":".join(str(p) for p in (HERE / "shim", cuda, source) if p),
        # Plots its scripts make are written, never shown.
        "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
        # Both its clients at the proxy, with the grant token (never a key).
        "OPENAI_BASE_URL": base, "OPENAI_API_KEY": ctx.proxy_token,
        "ANTHROPIC_BASE_URL": base, "ANTHROPIC_API_KEY": ctx.proxy_token,
        "DO_NOT_TRACK": "1",
    }


# Returns: What its launch reads (read-only): its installation, source, shim and interpreter.
def _ro(ctx) -> list[Path]:
    from harness.entries import install

    interpreter = install.interpreter_root(ctx.install_dir)
    return [ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
            *((interpreter,) if interpreter else ())]


class _Runner:

    # Returns: The launch of AIDE's command over the data with the task's description, or
    #   for the webui entry point its web UI.
    # Errors: ValueError without a task, data or a model.
    def prepare(self, ctx):
        if ctx.entry_point.id == "webui":
            return self._webui(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("AIDE needs a task: what to model and how it is scored")
        text = Path(task).read_text(encoding="utf-8")
        desc, settings = parse_task(text)
        # (Its aide: lines are its configuration, not its description.)
        desc = "\n".join(line for line in desc.splitlines()
                         if not re.match(r"^\s*aide\s*:", line, re.IGNORECASE)).strip()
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
            *task_config(text),
        ]
        argv = (str(python), "-m", "haskap_aide_run", "--workspace", str(ctx.workspace),
                "--", *options)
        env = _env(ctx, ctx.entry.source_dir)
        ro = _ro(ctx)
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

    # Returns: The launch of its web UI (aide/webui/app.py) by Streamlit on loopback, from a
    #   copy of its package in the run's scratch, its models the run's, its logs the outputs.
    # Errors: ValueError without a model, or for an aide: line it may not set.
    def _webui(self, ctx):
        task = ctx.inputs.get("task")
        config = task_config(Path(task).read_text(encoding="utf-8")) if task is not None else []
        model, names = aide_model(ctx)
        # Its package as pinned, copied: the web UI writes the files uploaded to it into
        # input/ beside it (its project root, three folders up from app.py).
        root = ctx.scratch / "aide"
        shutil.copytree(ctx.entry.source_dir / "aide", root / "aide", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        app = root / "aide" / "webui" / "app.py"
        options = [
            f"log_dir={ctx.outputs_dir}", f"workspace_dir={ctx.scratch / 'workspaces'}",
            f"agent.code.model={model}", f"agent.feedback.model={model}",
            f"report.model={model}",
            *config,
        ]
        python = ctx.install_dir / "venv" / "bin" / "python"
        argv = (str(python), "-m", "haskap_aide_run", "--webui", str(app), "--", *options)
        env = {
            **_env(ctx, root),
            # Streamlit on loopback, headless, its usage statistics off.
            "STREAMLIT_SERVER_ADDRESS": "127.0.0.1", "STREAMLIT_SERVER_PORT": str(WEBUI_PORT),
            "STREAMLIT_SERVER_HEADLESS": "true",
            "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "false",
        }
        ro = [*_ro(ctx), *((Path(task),) if task is not None else ())]
        # As its README starts it: from its own folder (cd aide/webui).
        return grant_env.guard_python(
            LaunchPlan(argv=argv, env=env, chdir=app.parent, ro=tuple(ro),
                       rw=(ctx.workspace, ctx.outputs_dir, ctx.scratch), model_names=names),
            forked=True)

    # Returns: Completed when AIDE finished, kept a best solution and at least one of its
    #   solutions ran without a bug (the detail names the best validation metric); failed
    #   when every solution it tried had a bug, or otherwise.
    #   Its web UI: completed when it was closed, naming the experiments it kept.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "webui":
            if problems or returncode not in (0, -15, 143):
                return Outcome(status="failed", outputs=outputs, problems=problems,
                               detail=f"AIDE's web UI exited with status {returncode}.")
            runs = sorted(p.parent.name for p in Path(ctx.outputs_dir).glob("*/journal.json"))
            return Outcome(status="completed", outputs=outputs,
                           detail="AIDE's web UI was closed" + (
                               f"; it kept {len(runs)} experiment(s): {', '.join(runs)}."
                               if runs else "."))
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
