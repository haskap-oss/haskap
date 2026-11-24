# adapters/paper_qa_adapter/runner.py
# Purpose: How Haskap starts PaperQA (unmodified, its pinned release on its pinned
#   installation, asked through its documented Python API by shim/haskap_pqa_ask.py) and
#   reads how it ended. Its models are the run's model through LiteLLM at Haskap's proxy
#   with the run's grant token; its embeddings are its local sparse keyword embedding, so
#   no embeddings endpoint is used; it looks up no paper metadata online; LiteLLM's model
#   map download and every telemetry are off; tiktoken reads the encodings LiteLLM
#   ships in its wheel. With a search grant (manifest network.search: haskap), the ask
#   program first searches the web once for the question through Haskap's search service and
#   has Haskap open the pages it found (each counted against the run's search and fetch
#   limits), and adds them as text papers to a copy of its papers folder in its scratch, so
#   PaperQA answers from them and the given papers alike, with its own citations.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

from pathlib import Path

from adapters._shared import model_env, offline, search_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The paper types it indexes and reads without extras (its IndexSettings.files_filter and
# readers; Word, Excel and PowerPoint need its "office" extra, which is not installed).
PAPER_TYPES = frozenset({"pdf", "txt", "md", "html"})


# Returns: The wire protocol of the provider ``model`` is on (harness.providers).
def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Returns: The names of the papers under ``folder`` it reads, sorted.
def papers_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*")
                  if p.is_file() and p.suffix.lower().lstrip(".") in PAPER_TYPES)


# Returns: The folder of papers: the ``documents`` input, else the workspace.
#   None when ``optional`` (the run can search the web) and neither holds a paper.
# Errors: ValueError when it is not a folder or holds no paper it reads.
def papers_dir(ctx, optional: bool = False) -> Path | None:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        if optional and given is None:
            return None
        raise ValueError(f"its papers must be a folder: {folder}")
    if not papers_in(folder):
        if optional:
            return None
        raise ValueError(f"{folder} holds no paper it can read ("
                         + ", ".join(sorted(PAPER_TYPES)) + ")")
    return folder


# Returns: A writable copy of the papers (or an empty folder) in ctx's scratch, which the
#   ask program adds the pages it found on the web to.
def web_papers_dir(ctx, papers: Path | None) -> Path:
    import shutil

    dest = ctx.scratch / "papers"
    dest.mkdir(parents=True, exist_ok=True)
    if papers is not None:
        for name in papers_in(papers):
            src = next(p for p in sorted(papers.rglob(name)) if p.is_file())
            if not src.is_symlink():
                shutil.copyfile(src, dest / name)
    return dest


class _Runner:

    # Returns: The launch of the ask program for the task's question over its papers.
    # Errors: ValueError without a task, or without papers to read.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("PaperQA needs a question (the task)")
        question = Path(task).read_text(encoding="utf-8").strip()
        if not question:
            raise ValueError("the question is empty")
        web = bool(ctx.search_token)
        try:
            given = papers_dir(ctx, optional=web)
        except ValueError as exc:
            if ctx.search_refusal:
                raise ValueError(f"{exc}; and it has no web search here: "
                                 f"{ctx.search_refusal}") from None
            raise
        papers = web_papers_dir(ctx, given) if web else given
        python = ctx.install_dir / "venv" / "bin" / "python"
        rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
        argv = (str(python), "-m", "haskap_pqa_ask", "--question", question,
                "--papers", str(papers), "--index", str(ctx.scratch / "index"),
                "--out", str(ctx.outputs_dir),
                "--model", model_env.litellm_model(ctx, _protocol(ctx.model)),
                "--api-base", model_env.base_url(ctx),
                # A re-hosted plan answers one request at a time.
                "--max-concurrent", "1" if rehosted else "4",
                # Each answer waited for as long as the proxy waits (its own default is 60
                # seconds, which a local model thinking first on a CPU outlasts).
                "--timeout", str(int(model_env.answer_timeout(ctx))),
                *(("--web",) if web else ()))
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": str(HERE / "shim"),
            # The grant token for whichever provider LiteLLM's route is (never a key).
            "OPENAI_API_KEY": ctx.proxy_token, "ANTHROPIC_API_KEY": ctx.proxy_token,
            "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False",
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
            # tiktoken's encodings from LiteLLM's wheel, never downloaded.
            **offline.tiktoken_env(ctx.install_dir),
            **search_env.for_run(ctx),
        }
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if given is not None and given != ctx.workspace:
            ro.append(given)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch))

    # Returns: Completed when PaperQA answered and its report cites at least one paper;
    #   failed when it answered that the papers do not answer the question (exit 3), or
    #   failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode == 3 and not problems:
            return Outcome(status="failed", outputs=outputs,
                           problems=("PaperQA found no answer in the papers",),
                           detail="PaperQA could not answer the question from the papers.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"PaperQA exited with status {returncode}.")
        report = next((o for o in outputs if o.name == "report"), None)
        text = report.path.read_text(encoding="utf-8", errors="replace") if report else ""
        if "## References" not in text:
            return Outcome(status="failed", outputs=outputs,
                           problems=("report: its answer cites no paper",),
                           detail="PaperQA answered without citing any paper.")
        return Outcome(status="completed", outputs=outputs,
                       detail="PaperQA answered from the papers, citing them.")


RUNNER = _Runner()
