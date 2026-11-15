# adapters/gpt_researcher_adapter/runner.py
# Purpose: How Haskap starts GPT Researcher (unmodified: its own command line, cli.py, run
#   from the pinned upstream folder on its pinned installation) and reads how it ended.
#   Everything is set through its documented options and configuration variables: a
#   research report from the web through Haskap's search service when the run has a search
#   grant (its search provider the retriever plugin "haskap": every search counted, capped
#   by the run's search limit and recorded by Haskap; --report_source web, or hybrid with
#   documents given too), else from local documents only (--report_source local, DOC_PATH,
#   the retriever plugin that searches nothing), keyword ranking of passages instead of
#   embeddings (CONTEXT_FILTER=keyword: no embeddings endpoint is needed), its three models the
#   run's model at Haskap's proxy with the run's grant token, the PDF and Word copies off,
#   and every telemetry, tracing and model-map download off.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env, offline, search_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The document types its loader reads here (gpt_researcher/document/document.py): PDF, text
# and HTML. Its other types (Markdown, Word, PowerPoint, CSV, Excel, EPUB) are read through
# unstructured, which needs langdetect, published only as source and so not installed
# (overrides.txt).
DOCUMENT_TYPES = frozenset({"pdf", "txt", "html", "htm"})


# Returns: The wire protocol of the provider ``model`` is on (harness.providers).
def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# The notes its retriever plugin keeps of the searches it made, in its scratch.
SEARCH_NOTES = "haskap-searches.jsonl"


# Returns: The folder of documents to research: the ``documents`` input, else the
#   workspace; None when ``optional`` (the run can search the web) and neither holds a
#   document it reads.
# Errors: ValueError when it is not a folder or holds no document GPT Researcher reads.
def documents_dir(ctx, optional: bool = False) -> Path | None:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        if optional and given is None:
            return None
        raise ValueError(f"its documents must be a folder: {folder}")
    if not documents_in(folder):
        if optional:
            return None
        raise ValueError(f"{folder} holds no document it can read ("
                         + ", ".join(sorted(DOCUMENT_TYPES)) + ")")
    return folder


# Returns: The links its searches returned, as its retriever plugin noted them.
def searched_urls(ctx) -> list[str]:
    import json

    out: list[str] = []
    try:
        lines = (ctx.scratch / SEARCH_NOTES).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        out += [u for u in row.get("results") or [] if isinstance(u, str) and u not in out]
    return out


# Returns: The names of the documents under ``folder`` it reads, sorted.
def documents_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*")
                  if p.is_file() and p.suffix.lower().lstrip(".") in DOCUMENT_TYPES)


# Returns: (its LLM setting "provider:model", extra environment) for ``ctx``: its OpenAI
#   client at the proxy, or its Anthropic client (langchain-anthropic, whose base URL is
#   ANTHROPIC_API_URL) for a provider that speaks Messages (re-hosting answers Chat
#   Completions on every plan).
def _llm(ctx) -> tuple[str, dict[str, str]]:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    if not rehosted and _protocol(ctx.model) == "anthropic_messages":
        return (f"anthropic:{bare}", {"ANTHROPIC_API_KEY": ctx.proxy_token,
                                      "ANTHROPIC_API_URL": model_env.base_url(ctx)})
    return f"openai:{bare}", model_env.for_manifest(ctx)


class _Runner:

    # Returns: The launch of cli.py for the task's question: over the web through Haskap's
    #   search service when the run has a search grant (with its documents too when given),
    #   else over its documents.
    # Errors: ValueError without a task, or with neither web search nor documents to read.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("GPT Researcher needs a question (the task)")
        question = Path(task).read_text(encoding="utf-8").strip()
        if not question:
            raise ValueError("the question is empty")
        web = bool(ctx.search_token)
        try:
            docs = documents_dir(ctx, optional=web)
        except ValueError as exc:
            if ctx.search_refusal:
                raise ValueError(f"{exc}; and it has no web search here: "
                                 f"{ctx.search_refusal}") from None
            raise
        source = ctx.entry.source_dir
        python = ctx.install_dir / "venv" / "bin" / "python"
        report_source = ("hybrid" if docs is not None else "web") if web else "local"
        argv = (str(python), str(source / "cli.py"), question,
                "--report_type", "research_report", "--report_source", report_source,
                "--tone", "objective", "--no-pdf", "--no-docx")
        llm, client_env = _llm(ctx)
        cache = ctx.scratch / "cache"
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(cache),
            # Its retriever plugin (shim/) first, then its own source.
            "PYTHONPATH": f"{HERE / 'shim'}:{source}",
            # What it researches and how (gpt_researcher/config/variables/default.py).
            "REPORT_SOURCE": report_source, "RETRIEVER": "haskap" if web else "haskap_none",
            **({"DOC_PATH": str(docs)} if docs is not None else {}),
            **search_env.for_run(ctx),
            **({"HASKAP_SEARCH_NOTES": str(ctx.scratch / SEARCH_NOTES)} if web else {}),
            "CONTEXT_FILTER": "keyword", "MCP_STRATEGY": "disabled",
            "CURATE_SOURCES": "false", "IMAGE_GENERATION_ENABLED": "false",
            "FAST_LLM": llm, "SMART_LLM": llm, "STRATEGIC_LLM": llm,
            # No telemetry, tracing or downloads (LangSmith, unstructured's analytics,
            # Hugging Face, NLTK data, LiteLLM's model map).
            "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
            "SCARF_NO_ANALYTICS": "true", "DO_NOT_TRACK": "true",
            "ANONYMIZED_TELEMETRY": "false", "HF_HUB_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1", "TRANSFORMERS_OFFLINE": "1",
            "NLTK_DATA": str(cache / "nltk_data"), "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            # tiktoken's encodings from LiteLLM's wheel, never downloaded.
            **offline.tiktoken_env(ctx.install_dir),
            **client_env,
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, source, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if docs is not None and docs != ctx.workspace:
            ro.append(docs)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.outputs_dir, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when it exited cleanly with its report, and the report cites at
    #   least one of the documents it was given or of the links its searches returned (a
    #   report from them names them).
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"GPT Researcher exited with status {returncode}.")
        report = next((o for o in outputs if o.name == "report"), None)
        text = report.path.read_text(encoding="utf-8", errors="replace") if report else ""
        try:
            docs = documents_dir(ctx, optional=bool(ctx.search_token))
            names = documents_in(docs) if docs is not None else []
        except ValueError:
            names = []
        found = searched_urls(ctx)
        cited = [n for n in names if n in text]
        links = [u for u in found if u in text]
        if not cited and not links:
            what = ("the documents it was given or the links its searches returned" if found
                    else "the documents it was given")
            return Outcome(status="failed", outputs=outputs,
                           problems=(f"report: it cites none of {what}",),
                           detail="GPT Researcher wrote a report that cites no source it had.")
        web_words = f"{len(links)} of the {len(found)} links its searches returned"
        said = ", ".join(cited + ([web_words] if links else []))
        return Outcome(status="completed", outputs=outputs,
                       detail=f"GPT Researcher wrote its report, citing {said}.")


RUNNER = _Runner()
