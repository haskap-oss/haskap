# adapters/bambooai_adapter/runner.py
# Purpose: How Haskap starts BambooAI (pgalko/BambooAI, unmodified, run from the pinned source
#   on its pinned installation by shim/haskap_bamboo_run.py, through its documented library
#   API) and reads how it ended. Everything is set through its own configuration:
#   * its seats (Analyst, Figures, Rewriter, Reviewer and the rest) are all the run's model,
#     in the LLM_CONFIG.json it reads from its working folder (the run's scratch): on its
#     OpenAI-compatible client (provider "openai", Chat Completions) at Haskap's proxy with the
#     run's grant token (OPENAI_BASE_URL, OPENAI_API_KEY), or, for an Anthropic model on an API
#     key, on its own Anthropic client (provider "anthropic", Messages; the pinned anthropic
#     SDK reads ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY), at the proxy the same way;
#   * its analysis runs in its local kernel (EXECUTION_MODE local) inside the jail: the Python
#     its model writes runs there unchecked, and every program it starts is checked at the
#     kernel first (manifest controls.risky_commands: execve-audit);
#   * the data is one file of the ``data`` input (else of the workspace): CSV, TSV, JSON,
#     Parquet or Excel;
#   * with a search grant its web search is on, through Haskap's search service (the shim);
#     without one it is off;
#   * a task may start with a settings line, ``mode: quick|deep|adaptive`` (default quick).
#   Its report, figures (PNG and the Plotly figure), its synthesis infographic (SVG, on a
#   synthesis), reproduction script and results are written to the outputs folder.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# Its other providers' own addresses (Gemini, Groq, Mistral, Ollama, OpenRouter's) no seat
# names: every model reaches it through one of its two clients at the proxy.

from __future__ import annotations

import json
import re
from pathlib import Path

from adapters._shared import model_env, search_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# Its seats, as its own configuration names them (web_app/LLM_CONFIG_template.json).
SEATS = ("Analyst", "Figures", "Rewriter", "Reader", "Coder", "Reviewer", "Promoter",
         "Knowledge Distiller", "Google Search Executor", "Google Search Summarizer")
DATA_TYPES = frozenset({"csv", "tsv", "tab", "json", "parquet", "xlsx", "xls"})
MODES = ("quick", "deep", "adaptive")
_MODE = re.compile(r"^\s*mode:\s*(\w+)\s*$", re.IGNORECASE)


# Returns: The data file to analyse: the first data file of the ``data`` input, else of the
#   workspace.
# Errors: ValueError when there is none.
def data_file(ctx) -> Path:
    given = ctx.inputs.get("data")
    folder = Path(given) if given is not None else ctx.workspace
    if folder.is_file():
        return folder
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                   and p.suffix.lower().lstrip(".") in DATA_TYPES) if folder.is_dir() else []
    if not files:
        raise ValueError(f"{folder} holds no data file it reads ("
                         + ", ".join(sorted(DATA_TYPES)) + ")")
    return files[0]


# Returns: (the question, the mode) from the task's text: a first line ``mode: ...``, if any,
#   is the mode.
def question_of(text: str) -> tuple[str, str]:
    lines = text.strip().splitlines()
    mode = "quick"
    if lines and _MODE.match(lines[0]) and _MODE.match(lines[0]).group(1).lower() in MODES:
        mode = _MODE.match(lines[0]).group(1).lower()
        lines = lines[1:]
    return "\n".join(lines).strip(), mode


# Returns: The provider of its own every seat uses for ``ctx``'s run: "anthropic" (its
#   Anthropic client, Messages) for an Anthropic model on an API key, else "openai" (its
#   OpenAI-compatible client, Chat Completions: every other connection, and the plans, whose
#   re-hosting answers Chat Completions).
def provider_of(ctx) -> str:
    route = ctx.model.split("/", 1)[0] if "/" in ctx.model else ""
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    return "anthropic" if route == "anthropic" and not rehosted else "openai"


# Returns: Its LLM_CONFIG.json for model ``bare``: every seat on it, on ``provider``'s client.
def llm_config(bare: str, provider: str = "openai") -> dict:
    return {"agent_configs": [{"agent": s, "details": {
                "model": bare, "provider": provider, "temperature": 0, "max_tokens": 8000,
                "reasoning_effort": "low"}} for s in SEATS],
            "model_properties": {bare: {"capability": "base", "multimodal": "false",
                                        "templ_formating": "text",
                                        **({"api_type": "chat_completions"}
                                           if provider == "openai" else {}),
                                        "prompt_tokens": 0, "completion_tokens": 0}},
            "analyst_turns_quick": 4, "analyst_turns_deep": 8, "analyst_turns_adaptive": 16,
            "analyst_review_every": 0}


class _Runner:

    # Returns: The launch of the shim over the task's question and the data.
    # Errors: ValueError without a question or data.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("BambooAI needs a question (the task)")
        question, mode = question_of(Path(task).read_text(encoding="utf-8"))
        if not question:
            raise ValueError("the question is empty")
        provider = provider_of(ctx)
        data = data_file(ctx)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        (ctx.scratch / "LLM_CONFIG.json").write_text(
            json.dumps(llm_config(bare, provider), indent=1), encoding="utf-8")
        python = ctx.install_dir / "venv" / "bin" / "python"
        web = bool(ctx.search_token)
        argv = (str(python), "-m", "haskap_bamboo_run", "--question", question,
                "--data", str(data), "--out", str(ctx.outputs_dir), "--mode", mode,
                *(("--web",) if web else ()))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
            "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
            # Its own settings (bambooai/bambooai.py, google_search.py): the local kernel, and
            # its synthesis infographic on (its own SVG renderer drawing its model's outline:
            # no image model); its web search is Haskap's (the shim), so the mode its own
            # Gemini search would read is never reached.
            "EXECUTION_MODE": "local", "SYNTHESIS_INFOGRAPHIC": "true",
            "WEB_SEARCH_MODE": "google_ai",
            "DO_NOT_TRACK": "1", "ANONYMIZED_TELEMETRY": "false",
            **model_env.for_manifest(ctx),
            # Its Anthropic client (used for an Anthropic model on an API key) at the proxy too,
            # with the grant token, never a key.
            "ANTHROPIC_BASE_URL": model_env.base_url(ctx), "ANTHROPIC_API_KEY": ctx.proxy_token,
            **search_env.for_run(ctx),
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if data.parent != ctx.workspace and not str(data).startswith(str(ctx.workspace)):
            ro.append(data.parent)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it answered with a report and its replay reproduced what the
    #   report cites; failed when it ended on a question to the person (exit 3), without a
    #   report, or otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        try:
            record = json.loads((ctx.outputs_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if returncode != 0 or problems:
            why = ("it ended on a question to you, or with no report" if returncode == 3
                   else f"BambooAI exited with status {returncode}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"{why}.")
        figures = [f for f in record.get("figures") or [] if f.endswith(".png")]
        replay = str(record.get("replay") or "")
        detail = (f"BambooAI answered in its report, with {len(figures)} figure(s); its replay "
                  f"{'reproduced the cited results' if replay == 'reproduced' else replay or 'did not run'}.")
        return Outcome(status="completed", outputs=outputs, detail=detail)


RUNNER = _Runner()
