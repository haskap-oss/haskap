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
#     without one it is off; or, with ``search: gemini``, its own Gemini search (its "Google
#     Search Executor" seat on Gemini with Google Search grounding and URL context, its own
#     google-genai client reaching Haskap's Gemini route through the interception of
#     generativelanguage.googleapis.com: paid by the Gemini API key, each search counted and
#     recorded);
#   * a task may start with settings lines, ``mode: quick|deep|adaptive`` (default quick) and
#     ``search: haskap|gemini`` (default haskap).
#   Its report, figures (PNG and the Plotly figure), its synthesis infographic (SVG, on a
#   synthesis), reproduction script and results are written to the outputs folder.
# Used by: harness.entries.run (loaded from this file as RUNNER).
#
# Its other providers' own addresses (Gemini, Groq, Mistral, Ollama, OpenRouter's) no seat
# names: every model reaches it through one of its two clients at the proxy.

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from adapters._shared import grant_env, model_env, search_env
from adapters.bambooai_adapter.kept_by_project import KEPT
from harness.entries.contract import LaunchPlan, Outcome
from harness.runtime import anchored

HERE = Path(__file__).resolve().parent
# Its seats, as its own configuration names them (web_app/LLM_CONFIG_template.json).
SEATS = ("Analyst", "Figures", "Rewriter", "Reader", "Coder", "Reviewer", "Promoter",
         "Knowledge Distiller", "Google Search Executor", "Google Search Summarizer")
DATA_TYPES = frozenset({"csv", "tsv", "tab", "json", "parquet", "xlsx", "xls"})
MODES = ("quick", "deep", "adaptive")
_SETTING = re.compile(r"^\s*(mode|search):\s*(\w+)\s*$", re.IGNORECASE)
# Its custom prompts file (its custom_prompt_file, a YAML of its own prompts): a task line
# "prompts: <file in the working copy>".
_PROMPTS = re.compile(r"^\s*prompts:\s*(\S.*?)\s*$", re.IGNORECASE)
# The documents it reads (its documents.parse): from the person's Library.
DOCUMENT_TYPES = frozenset({"pdf", "docx", "md", "txt"})
# Its auxiliary datasets beside the main one (it reads three).
AUXILIARY = 3
# Its single user's memory, which its web app builds and its analyst recalls: the same file
# for both (web_app/app.py user_memory_path: BAMBOO_MEMORY_DIR/<user>/memory_pack.yaml, its
# single user "local").
MEMORY = Path("memory") / "local" / "memory_pack.yaml"
SEARCHES = ("haskap", "gemini")
# Its own Gemini search's model (its "Google Search Executor" seat), priced on Haskap's Gemini
# route (config/gemini-prices.yaml).
GEMINI_SEARCH_MODEL = "gemini-3-flash-preview"
# SweatStack's host, reached only from its web app and only while the person's SweatStack
# account is connected (its OAuth sign-in and its data; way_out.ACCOUNT_PATTERNS["sweatstack"],
# set on the web app's LaunchPlan.host_patterns). Off otherwise, so the data source stays off.
SWEATSTACK_HOSTS = ("app.sweatstack.no",)
# The hosts its web app's other two data sources are loaded from, each with the key the person
# saves in the app's own Settings while it runs (so there is no account of Haskap's to go by):
# Intervals.icu's and Endura's APIs. Reached from the web app's run alone (LaunchPlan.hosts),
# never from an analyse run.
DATA_HOSTS = ("intervals.icu", "team-hub.co.uk")


# Returns: The variables that send a client's HTTPS requests through the run's one way out, the
#   only route to its data sources' hosts (Haskap's own addresses, on loopback, not).
def way_out_env(ctx) -> dict[str, str]:
    way = f"http://127.0.0.1:{ctx.proxy_port}"
    return {"HTTPS_PROXY": way, "https_proxy": way,
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}


# Returns: The data file to analyse: the first data file of the ``data`` input, else of the
#   workspace.
# Errors: ValueError when there is none.
def data_file(ctx) -> Path:
    return data_files(ctx)[0]


# Returns: Every data file of the ``data`` input, else of the workspace, in order: the first
#   is the one it analyses, the next (up to three) its auxiliary datasets.
# Errors: ValueError when there is none.
def data_files(ctx) -> list[Path]:
    given = ctx.inputs.get("data")
    folder = Path(given) if given is not None else ctx.workspace
    if folder.is_file():
        return [folder]
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
                   and p.suffix.lower().lstrip(".") in DATA_TYPES) if folder.is_dir() else []
    if not files:
        raise ValueError(f"{folder} holds no data file it reads ("
                         + ", ".join(sorted(DATA_TYPES)) + ")")
    return files


# Returns: The documents of the person's Library it reads (PDF, Word, Markdown, text).
def documents_of(ctx) -> list[Path]:
    given = (getattr(ctx, "inputs", None) or {}).get("library")
    if given is None:
        return []
    lib = Path(given)
    found = [lib] if lib.is_file() else sorted(lib.rglob("*")) if lib.is_dir() else []
    return [p for p in found if p.is_file() and not p.is_symlink()
            and p.suffix.lower().lstrip(".") in DOCUMENT_TYPES]


# Returns: (the question, the mode) from the task's text: a first line ``mode: ...``, if any,
#   is the mode.
def question_of(text: str) -> tuple[str, str]:
    got = settings_of(text)
    return got["question"], got["mode"]


# Returns: {"question", "mode", "search", "prompts"} from the task's text: its first lines
#   ``mode: ...``, ``search: ...`` and ``prompts: <file>``, in any order, are its settings.
# Errors: ValueError for a search it does not have.
def settings_of(text: str) -> dict:
    lines = text.strip().splitlines()
    out = {"mode": "quick", "search": "haskap", "prompts": ""}
    while lines:
        prompts, setting = _PROMPTS.match(lines[0]), _SETTING.match(lines[0])
        if prompts:
            out["prompts"] = prompts.group(1)
        elif setting and setting.group(1).lower() == "mode" and setting.group(2).lower() in MODES:
            out["mode"] = setting.group(2).lower()
        elif setting and setting.group(1).lower() == "search":
            if setting.group(2).lower() not in SEARCHES:
                raise ValueError("search: is haskap (Haskap's search service) or gemini (its "
                                 "own Gemini search, on your Gemini API key)")
            out["search"] = setting.group(2).lower()
        else:
            break
        lines = lines[1:]
    return {"question": "\n".join(lines).strip(), **out}


# Returns: The provider of its own every seat uses for ``ctx``'s run: "anthropic" (its
#   Anthropic client, Messages) for an Anthropic model on an API key, else "openai" (its
#   OpenAI-compatible client, Chat Completions: every other connection, and the plans, whose
#   re-hosting answers Chat Completions).
def provider_of(ctx) -> str:
    route = ctx.model.split("/", 1)[0] if "/" in ctx.model else ""
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    return "anthropic" if route == "anthropic" and not rehosted else "openai"


# Returns: Its LLM_CONFIG.json for model ``bare``: every seat on it, on ``provider``'s client.
def llm_config(bare: str, provider: str = "openai", gemini_search: bool = False) -> dict:
    def seat(s: str) -> dict:
        if gemini_search and s == "Google Search Executor":
            # Its own Gemini search: this seat on Gemini (its gemini_models, Google Search
            # grounding and URL context), at Haskap's Gemini route.
            return {"model": GEMINI_SEARCH_MODEL, "provider": "gemini", "temperature": 0,
                    "max_tokens": 8000}
        return {"model": bare, "provider": provider, "temperature": 0, "max_tokens": 8000,
                "reasoning_effort": "low"}

    props = {bare: {"capability": "base", "multimodal": "false", "templ_formating": "text",
                    **({"api_type": "chat_completions"} if provider == "openai" else {}),
                    "prompt_tokens": 0, "completion_tokens": 0}}
    if gemini_search:
        props[GEMINI_SEARCH_MODEL] = {"capability": "base", "multimodal": "false",
                                      "templ_formating": "text", "prompt_tokens": 0,
                                      "completion_tokens": 0}
    return {"agent_configs": [{"agent": s, "details": seat(s)} for s in SEATS],
            "model_properties": props,
            "analyst_turns_quick": 4, "analyst_turns_deep": 8, "analyst_turns_adaptive": 16,
            "analyst_review_every": 0}


# Effect: Its web app's seats on the run's model: its own template (every tier's seats, which
#   it copies into a user's LLM_CONFIG.json the first time they use it) written into its
#   working folder, and each user's copy already there (config/<user>/LLM_CONFIG.json) moved to
#   the run's model too. Only the model and provider of a seat change; its other settings (its
#   temperature, tokens, reasoning effort, the person's own edits) stay as they are.
def app_config(source: Path, home: Path, bare: str, provider: str) -> None:
    props = llm_config(bare, provider)["model_properties"]

    def moved(cfg: dict) -> dict:
        for key, seats in cfg.items():
            if key.endswith("agent_configs") and isinstance(seats, list):
                for s in seats:
                    if isinstance(s, dict) and isinstance(s.get("details"), dict):
                        s["details"].update(model=bare, provider=provider)
        if isinstance(cfg.get("model_properties"), dict):
            cfg["model_properties"].update(props)
        return cfg

    template = json.loads((source / "web_app" / "LLM_CONFIG_template.json").read_text(
        encoding="utf-8"))
    # (Its app could write in its home: a link left there is replaced, never followed.)
    anchored.put_bytes(home, "LLM_CONFIG_template.json",
                       json.dumps(moved(template), indent=1).encode())
    for name in anchored.names_in(home, "config"):
        rel = f"config/{name}/LLM_CONFIG.json"
        try:
            cfg = json.loads(anchored.read_bytes(home, rel) or b"")
        except (OSError, ValueError):
            continue
        if isinstance(cfg, dict):
            anchored.put_bytes(home, rel, json.dumps(moved(cfg), indent=1).encode())


# Its web app's port (bambooai serve --port), on loopback in the jail: the page the person
# opens (Haskap's preview). Not 5000: the executor service binds that port in the same jail.
APP_PORT = 8080
# The executor service's port (its code_executor_api.py binds 0.0.0.0:5000, hard-coded
# upstream). Internal to the jail, reached only by the web app; kept out of the preview.
EXECUTOR_PORT = 5000


# Returns: Its working folder (its web app's BAMBOO_HOME), the project's own, in the home Haskap keeps for it across
#   runs (kept_by_project.py).
# Errors: ValueError when it cannot be made.
def kept_home(ctx) -> Path:
    from harness.entries import pack_kept

    try:
        return anchored.folder(pack_kept.folder(ctx.entry, ctx.project), KEPT, mode=0o700)
    except OSError as exc:
        raise ValueError(f"what it keeps for this project cannot be read: {exc}") from exc


class _Runner:

    # Returns: The launch of the shim over the task's question and the data.
    # Errors: ValueError without a question or data.
    def prepare(self, ctx):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "app":
            return self._app(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("BambooAI needs a question (the task)")
        got = settings_of(Path(task).read_text(encoding="utf-8"))
        question, mode, gemini_search = got["question"], got["mode"], got["search"] == "gemini"
        if not question:
            raise ValueError("the question is empty")
        provider = provider_of(ctx)
        files = data_files(ctx)
        data, auxiliary = files[0], files[1:1 + AUXILIARY]
        documents = documents_of(ctx)
        prompts = None
        if got["prompts"]:
            prompts = (ctx.workspace / got["prompts"]).resolve()
            if not prompts.is_relative_to(ctx.workspace.resolve()) or not prompts.is_file():
                raise ValueError(f"prompts: {got['prompts']} is not a file of the working copy")
        # Its memory, kept across runs in the project's working folder: the one its web app
        # (the app entry point) builds, which its analyst recalls here as there.
        memory = anchored.folder(kept_home(ctx), str(MEMORY.parent)) / MEMORY.name
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        ctx.scratch.mkdir(parents=True, exist_ok=True)
        (ctx.scratch / "LLM_CONFIG.json").write_text(
            json.dumps(llm_config(bare, provider, gemini_search), indent=1), encoding="utf-8")
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        web = bool(ctx.search_token) or gemini_search
        argv = (str(python), "-m", "haskap_bamboo_run", "--question", question,
                "--data", str(data), "--out", str(ctx.outputs_dir), "--mode", mode,
                *(("--web",) if web else ()),
                *(("--gemini-search",) if gemini_search else ()),
                *(a for p in auxiliary for a in ("--auxiliary", str(p))),
                *(a for p in documents for a in ("--document", str(p))),
                *(("--prompts", str(prompts)) if prompts else ()),
                "--memory", str(memory))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
            "PYTHONPATH": os.pathsep.join([str(HERE / "shim"), str(ctx.entry.source_dir)]),
            # Its own settings (bambooai/bambooai.py, google_search.py): the local kernel, and
            # its synthesis infographic on (its own SVG renderer drawing its model's outline:
            # no image model); its web search is Haskap's (the shim), or with search: gemini
            # its own Gemini search in its Google AI mode.
            "EXECUTION_MODE": "local", "SYNTHESIS_INFOGRAPHIC": "true",
            "WEB_SEARCH_MODE": "google_ai",
            "DO_NOT_TRACK": "1", "ANONYMIZED_TELEMETRY": "false",
            **model_env.for_manifest(ctx),
            # Its Anthropic client (used for an Anthropic model on an API key) at the proxy too,
            # with the grant token, never a key.
            "ANTHROPIC_BASE_URL": model_env.base_url(ctx), "ANTHROPIC_API_KEY": ctx.proxy_token,
            **search_env.for_run(ctx),
            # Its own Gemini search's client key: the run's grant token (the in-jail forwarder
            # puts the run's Gemini grant in its place; the proxy adds the real key).
            **({"GEMINI_API_KEY": ctx.proxy_token} if gemini_search else {}),
        }
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        for f in (*files[:1 + AUXILIARY], *documents):
            if not f.is_relative_to(ctx.workspace) and f.parent not in ro:
                ro.append(f.parent)
        # With Haskap's grant guard in its process: the Python its model writes runs in its
        # kernel's worker process, which neither holds nor can read the grant token.
        return grant_env.guard_python(LaunchPlan(argv=argv, env=env, chdir=ctx.scratch,
                                                 ro=tuple(ro), rw=(ctx.outputs_dir, ctx.scratch,
                                                                   memory.parent)))

    # Returns: The launch of its web app (`bambooai serve`), on the run's model through the
    #   proxy, its working folder (its threads, datasets, memory and settings) kept across runs
    #   in the home Haskap keeps for it, opened by the person from the run's page (Haskap's
    #   preview of the web app's loopback port). Its analysis runs in BambooAI's own executor
    #   service (EXECUTION_MODE api), which the shim starts in the jail as a loopback service
    #   (no Docker): a grant-free child confined by Haskap's grant guard, where the Python its
    #   model writes runs and its integrations (SweatStack, Intervals.icu) fetch their data.
    def _app(self, ctx):
        from harness.entries import accounts

        provider = provider_of(ctx)
        bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        # (Its app could write there: a link it left in its place is replaced, never followed.)
        home = kept_home(ctx)
        app_config(ctx.entry.source_dir, home, bare, provider)
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        executor_source = ctx.entry.source_dir / "containers" / "executor"
        exec_dir = ctx.scratch / "executor"
        # The shim (haskap_bamboo_app) is the GRANT_RUN target: it starts the executor as a
        # grant-free confined child (the grant guard this launch installs confines it) and runs
        # the web app in its own process, keeping the grant for the model client.
        argv = (str(python), "-m", "haskap_bamboo_app",
                "--source", str(executor_source), "--venv-python", str(python),
                "--home", str(home), "--app-port", str(APP_PORT), "--exec-dir", str(exec_dir))
        # Its SweatStack data source, only once the person has connected their own SweatStack
        # OAuth application: its client id and secret turn the integration on and sign them in
        # at app.sweatstack.no (harness.entries.accounts.env_for). Off otherwise, so the data
        # source stays hidden and no way out reaches SweatStack. (The executor is handed the
        # access token per request in the HTTP body, so it needs no SweatStack secret itself.)
        sweat = {k: v for k, v in accounts.env_for(ctx.entry.manifest).items()
                 if k.startswith("SWEATSTACK_")}
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(ctx.scratch / "matplotlib"),
            "PYTHONPATH": f"{HERE / 'shim'}:{ctx.entry.source_dir}",
            "DO_NOT_TRACK": "1", "ANONYMIZED_TELEMETRY": "false",
            **model_env.for_manifest(ctx),
            "ANTHROPIC_BASE_URL": model_env.base_url(ctx), "ANTHROPIC_API_KEY": ctx.proxy_token,
            **search_env.for_run(ctx),
            # Its data sources' hosts, for the web app itself (a sign-in, a saved key's check)
            # and, handed on by the shim, for the executor, which downloads the data.
            **way_out_env(ctx),
            **sweat,
        }
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim",
              *((interpreter,) if interpreter else ())]
        # The executor binds its own port in the jail; it is internal plumbing, not the page the
        # person opens, so it is kept out of the preview (only the web app's port is previewed).
        return grant_env.guard_python(LaunchPlan(
            argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
            rw=(ctx.outputs_dir, ctx.scratch, home), preview_exclude=(EXECUTOR_PORT,),
            hosts=DATA_HOSTS,
            host_patterns=SWEATSTACK_HOSTS if sweat.get("SWEATSTACK_CLIENT_ID") else ()))

    # Returns: Completed when it answered with a report and its replay reproduced what the
    #   report cites; failed when it ended on a question to the person (exit 3), without a
    #   report, or otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == "app":
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="BambooAI's web app was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"BambooAI's web app exited with status {returncode}.")
        try:
            record = json.loads((ctx.outputs_dir / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = {}
        if returncode != 0 or problems:
            why = ("it ended on a question to you, or with no report" if returncode == 3
                   else f"BambooAI exited with status {returncode}")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"{why}.")
        kept = [str(f) for f in record.get("figures") or []]
        figures = [f for f in kept if f.endswith(".png")]
        undrawn = [f for f in kept if f.endswith(".json") and f.removesuffix(".json") + ".png" not in figures]
        replay = str(record.get("replay") or "")
        detail = (f"BambooAI answered in its report, with {len(figures)} figure(s); its replay "
                  f"{'reproduced the cited results' if replay == 'reproduced' else replay or 'did not run'}.")
        if undrawn:
            one = len(undrawn) == 1
            detail += (f" {len(undrawn)} picture{'' if one else 's'} could not be drawn; "
                       f"{'its figure is' if one else 'their figures are'} kept as Plotly data "
                       f"({', '.join(f'figures/{f}' for f in undrawn)}).")
        return Outcome(status="completed", outputs=outputs, detail=detail)


RUNNER = _Runner()
