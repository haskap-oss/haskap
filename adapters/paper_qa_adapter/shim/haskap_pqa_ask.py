# adapters/paper_qa_adapter/shim/haskap_pqa_ask.py
# Purpose: Asks PaperQA a question over a folder of papers through its documented Python
#   API (``paperqa.ask`` with ``paperqa.Settings``, as its README shows), then writes what it
#   answered: the answer with its citations and references as Markdown (report.md), and its
#   answer record (answer.json: status, answer, references, the evidence it used and from
#   which file). PaperQA's own command line only logs its answer, so this is how its answer
#   becomes a file; nothing of PaperQA is changed. Every setting is a documented one: its
#   models (answer, evidence summaries, agent, enrichment) the run's model at the given base
#   URL, or a model a task named for the summary, agent or enrichment role (--summary-llm,
#   --agent-llm, --enrichment-llm), each its own LiteLLM client at that same base URL; its
#   embeddings its preset's at Haskap's embeddings route (routed), its metadata
#   lookups only with --details, its pictures and tables parsed as its own default does
#   (multimodal, described by its enrichment model), its index in the given folder, its
#   PDFs read by the reader --reader names (its own packages: pypdf, its default; pypdf with
#   pdfplumber's figures and tables, "pypdf-enhanced"; PyMuPDF; Docling; Nvidia's
#   nemotron-parse), as its parsing.parse_pdf setting. With --search it searches the papers'
#   index for the words instead of answering; with --answers-index too, it searches the index
#   of prior answers PaperQA keeps as it answers (its `pqa --index answers search`), so a later
#   search reuses earlier work. With --web (a run with a search
#   grant), it first searches the web once for the question through Haskap's search service
#   (HASKAP_SEARCH_URL), has Haskap open each page found (HASKAP_FETCH_URL; both on the run's one way out, counted against the run's
#   search and fetch limits) and writes each page's text as a text paper (web-<n>.txt,
#   naming its title and URL) into the papers folder, so PaperQA reads them like any paper;
#   the report and answer record say which file is which page. With --zotero (ZoteroDB's
#   iterate options) or --qdrant (its QdrantVectorStore: Qdrant's local mode or a server), it
#   answers through its Docs API instead (docs.aadd each paper, then docs.aquery, as its
#   README's examples do): the papers of the person's Zotero library added under their
#   citation keys, the passages kept in and read back from the Qdrant collection.
#   It says on its output as each of PaperQA's steps begins (say_steps), one plain line each,
#   which Haskap's live graph reads (manifest.yaml signals).
# Used by: adapters/paper_qa_adapter/runner.py (this folder is on PYTHONPATH inside the
#   jail; run as ``python -m haskap_pqa_ask``). Runs under the entry's own Python.
#
# Exit status: 0 when PaperQA answered, 3 when it answered that it could not (status
# "unsure"), 1 when it failed.

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

# The most results one search asks for, and the most of a page's text a paper keeps.
WEB_RESULTS = 5
PAGE_CHARS = 200_000
# The most of a prior answer's text a "index: answers" search shows under its question.
ANSWER_SNIPPET = 500

# Its PDF readers (its packages/), by the name a task gives one: the function its
# parsing.parse_pdf setting names. pypdf is the one a plain install of PaperQA reads with
# (its other readers installed beside it, its own default would be PyMuPDF's), so it is
# named whenever no other is asked for; pypdf-enhanced is pypdf with pdfplumber, which its
# reader uses whenever it can import it (its enhanced extra).
READERS = {"pypdf": "paperqa_pypdf.parse_pdf_to_pages",
           "pypdf-enhanced": "paperqa_pypdf.parse_pdf_to_pages",
           "pymupdf": "paperqa_pymupdf.parse_pdf_to_pages",
           "docling": "paperqa_docling.parse_pdf_to_pages",
           "nemotron": "paperqa_nemotron.parse_pdf_to_pages"}


# The account keys its nemotron reader reads from its environment, as upstream documents them
# (paper-qa-nemotron's NVIDIA_API_KEY; aiobotocore's AWS credentials on SageMaker).
# And its Zotero papers' (the person's Zotero API key, library ID and type) and its Qdrant
# server's API key.
# And the person's own servers': their Qdrant server's address and key, and Zotero desktop's
# local API's address. And the person's Semantic Scholar key, which its metadata lookups send
# (its clients/semantic_scholar.py reads SEMANTIC_SCHOLAR_API_KEY).
ACCOUNT_KEYS = ("NVIDIA_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                "AWS_SESSION_TOKEN", "ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID",
                "ZOTERO_LIBRARY_TYPE", "QDRANT_API_KEY", "QDRANT_SERVER_URL",
                "QDRANT_SERVER_API_KEY", "ZOTERO_LOCAL_URL", "SEMANTIC_SCHOLAR_API_KEY")


# Says ``line`` on its output, at once: which of its steps begins.
def say(line: str) -> None:
    print(line, flush=True)


# What each tool of its agent is said as.
TOOL_LINES = {"paper_search": "Searching the papers", "gather_evidence": "Gathering evidence",
              "gen_answer": "Writing an answer"}
INDEXING = "Reading the papers into its index"
CHOOSING = "Choosing its next tool"


# Has PaperQA's agent say as each of its steps begins, in this process: its index, each choice of
#   its next tool and each tool it chose.
def say_steps() -> None:
    import importlib

    from paperqa.agents.env import PaperQAEnvironment

    # (By its full name: paperqa.agents has a function "main" too, which hides its module of that name.)
    agents = importlib.import_module("paperqa.agents.main")
    index, reset, step = (agents.get_directory_index, PaperQAEnvironment.reset,
                          PaperQAEnvironment.step)

    # Before its papers are indexed.
    async def get_directory_index(*args, **kwargs):
        say(INDEXING)
        return await index(*args, **kwargs)

    # Before its agent's first choice.
    async def begin(self, *args, **kwargs):
        got = await reset(self, *args, **kwargs)
        say(CHOOSING)
        return got

    # Before each tool, and before the next choice after it.
    async def go(self, action):
        for call in getattr(action, "tool_calls", None) or ():
            line = TOOL_LINES.get(call.function.name)
            if line:
                say(line)
        got = await step(self, action)
        if not got[2]:
            say(CHOOSING)
        return got

    agents.get_directory_index = get_directory_index
    PaperQAEnvironment.reset, PaperQAEnvironment.step = begin, go


# Has its Docs API say, in this process, when an answer's evidence is gathered and when the answer
#   is written from it (its aquery does the one, then the other).
def _say_docs_steps() -> None:
    from paperqa import Docs

    gather = Docs.aget_evidence

    # Around its gathering of evidence.
    async def aget_evidence(self, *args, **kwargs):
        say(TOOL_LINES["gather_evidence"])
        got = await gather(self, *args, **kwargs)
        say(TOOL_LINES["gen_answer"])
        return got

    Docs.aget_evidence = aget_evidence


# Puts the account keys of the file HASKAP_PQA_ACCOUNTS names (the runner's, in the run's
# scratch) into this process's environment, where its readers read them.
def load_accounts() -> None:
    path = os.environ.pop("HASKAP_PQA_ACCOUNTS", "")
    if not path:
        return
    # (The file is deleted as soon as it is read, before any agent or model code runs: the jail
    # can read its scratch, and the keys are in this process's own environment only.)
    try:
        with open(path, encoding="utf-8") as fh:
            got = json.load(fh)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    for k, v in (got.items() if isinstance(got, dict) else ()):
        if k in ACCOUNT_KEYS and isinstance(v, str):
            os.environ[k] = v


# Returns: The answer of Haskap's service at the address in environment variable ``where``
#   for doc, or None when it is not set, refused (the run's limit reached) or failed.
def _ask(where: str, doc: dict) -> dict | None:
    url, token = os.environ.get(where), os.environ.get("HASKAP_SEARCH_TOKEN")
    if not url or not token:
        return None
    req = urllib.request.Request(url, data=json.dumps(doc).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            out = json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return out if isinstance(out, dict) else None


# Searches the web once for question and writes each page found as a text paper in papers:
#   the page's text as Haskap's fetch read it, else (fetches used up, or a page that could not
#   be opened) the search's own title and snippet.
# Returns: {file name: {"url", "title", "read" (whether the page itself was read)}}.
def web_papers(question: str, papers: Path) -> dict[str, dict]:
    found = _ask("HASKAP_SEARCH_URL", {"query": question[:500], "max_results": WEB_RESULTS})
    out: dict[str, dict] = {}
    for i, h in enumerate((found or {}).get("results") or [], 1):
        url = str((h or {}).get("url") or "")
        if not url.startswith("http"):
            continue
        page = _ask("HASKAP_FETCH_URL", {"url": url})
        text = str((page or {}).get("text") or "").strip()
        title = str((page or {}).get("title") or h.get("title") or url)
        body = text[:PAGE_CHARS] if text else str(h.get("snippet") or "")
        if not body.strip():
            continue
        name = f"web-{i}.txt"
        (papers / name).write_text(f"{title}\nURL: {url}\n\n{body}\n", encoding="utf-8")
        out[name] = {"url": url, "title": title, "read": bool(text)}
    return out


# Returns: PaperQA's Settings for these arguments.
# Returns: A LiteLLM router config for one ``model`` at Haskap's proxy (``api_base``): its wait
#   for each answer (fhlmi's router_kwargs, over its default of 60 seconds,
#   lmi.utils.get_litellm_retrying_config), its three retries kept.
def _llm_config(model: str, api_base: str, timeout: float) -> dict:
    params = {"model": model, "api_base": api_base}
    if model.startswith("openai/"):
        # Its own tool calls' parameters, sent on the OpenAI-compatible route for a model newer
        # than this LiteLLM's list knows (it refuses tool_choice for gpt-5.5); on the Anthropic
        # route LiteLLM translates them itself.
        params["allowed_openai_params"] = ["tools", "tool_choice"]
    return {"model_list": [{"model_name": model, "litellm_params": params}],
            "router_kwargs": {"timeout": timeout, "num_retries": 3}}


def settings_for(args: argparse.Namespace):
    from paperqa import Settings

    config = _llm_config(args.model, args.api_base, args.timeout)
    # Its model roles: the run's model, or the one the task named for a role (--summary-llm,
    # --agent-llm, --enrichment-llm), each its own client at Haskap's proxy.
    summary = args.summary_llm or args.model
    agent_llm = args.agent_llm or args.model
    enrichment = args.enrichment_llm or args.model
    # Its preset (its configs/: high_quality, fast, wikicrow...), then the run's model in every
    # place one is named, the task's settings, its embeddings at Haskap's proxy (routed), and
    # its metadata lookups when asked for.
    base = Settings.from_name(args.preset) if args.preset else Settings()
    doc = base.model_dump(mode="python")
    doc.update(llm=args.model, llm_config=config, summary_llm=summary,
               summary_llm_config=_llm_config(summary, args.api_base, args.timeout))
    doc.setdefault("answer", {})["max_concurrent_requests"] = args.max_concurrent
    parsing = doc.setdefault("parsing", {})
    # Its pictures and tables read as its own default does (multimodal, enriched by its
    # enrichment model: the run's, or the one the task named), unless the task's settings say so.
    parsing.update(use_doc_details=bool(args.details), enrichment_llm=enrichment,
                   enrichment_llm_config=_llm_config(enrichment, args.api_base, args.timeout),
                   parse_pdf=READERS[args.reader])
    agent = doc.setdefault("agent", {})
    agent.update(agent_llm=agent_llm,
                 agent_llm_config=_llm_config(agent_llm, args.api_base, args.timeout))
    agent.setdefault("index", {}).update(paper_directory=args.papers,
                                          index_directory=args.index)
    for item in args.setting or ():
        key, _, raw = item.partition("=")
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        node = doc
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    doc["embedding"] = routed(str(doc.get("embedding") or "text-embedding-3-small"))
    return Settings(**doc)


# Returns: PaperQA's embedding ``name`` with its dense model on LiteLLM's OpenAI route, which is
#   Haskap's proxy here (OPENAI_API_BASE): OpenAI's own models by their own names (LiteLLM's
#   map knows their size), another provider's (ollama/granite3-dense) as openai/<its name>;
#   sparse as it is.
def routed(name: str) -> str:
    if name.startswith("hybrid-"):
        return "hybrid-" + routed(name[len("hybrid-"):])
    if name == "sparse" or name.startswith("st-"):
        return name
    name = name.removeprefix("litellm-")
    provider, _, bare = name.partition("/")
    if not bare:
        return name if name.startswith("text-embedding-") else f"openai/{name}"
    return name if provider == "openai" else f"openai/{bare}"


# Returns: The report's Markdown: the question, PaperQA's answer with its citation keys,
#   its references, and which file each cited document is.
def report_of(question: str, session, files: dict[str, str],
              web: dict[str, dict] | None = None) -> str:
    parts = [f"# {question.strip()}", "", session.answer.strip() or "(no answer)"]
    if session.references:
        parts += ["", "## References", "", session.references.strip()]
    if files:
        parts += ["", "## Documents", ""]
        parts += [f"- {name}: {file}" for name, file in sorted(files.items())]
    if web:
        parts += ["", "## Web pages", ""]
        parts += [f"- {file}: [{w['title']}]({w['url']})" for file, w in sorted(web.items())]
    return "\n".join(parts) + "\n"


# Returns: {document name: its file's name} for the evidence PaperQA used: each document
#   found by its content hash (PaperQA's own md5sum) among the files of ``papers``, or by
#   the file location it recorded.
def files_of(session, papers: Path) -> dict[str, str]:
    from paperqa.utils import md5sum

    by_hash = {md5sum(p): p.name for p in sorted(papers.rglob("*")) if p.is_file()}
    out: dict[str, str] = {}
    for c in session.contexts:
        doc = c.text.doc
        where = getattr(doc, "file_location", None)
        name = by_hash.get(doc.content_hash or "") or (Path(str(where)).name if where else "")
        if name:
            out[doc.docname] = name
    return out


# Its `pqa search`: the papers' index (built, or brought up to date with the folder, as its
# own get_directory_index does) searched for ``words`` with its full-text search; or, with
# --answers-index, the index of prior answers PaperQA keeps as it answers (its `pqa --index
# answers search`), so a later question reuses earlier work. Writes report.md (each match, best
# first) and search.json.
# Returns: 0 with matches, 3 with none.
def search(words: str, args) -> int:
    import asyncio

    from paperqa.agents.main import index_search

    if args.answers_index:
        # Its prior-answers index ("answers"), in the index folder kept for the papers (every
        # earlier ask wrote its answer there, agent_query.answers_index): searched on its own,
        # no papers index built.
        found = asyncio.run(index_search(words, index_name="answers",
                                         index_directory=args.index))
        return _write_answers(words, found, Path(args.out))
    from paperqa.agents.search import get_directory_index

    settings = settings_for(args)
    index = asyncio.run(get_directory_index(settings=settings))
    found = asyncio.run(index_search(words, index_name=index.index_name,
                                     index_directory=settings.agent.index.index_directory))
    rows = []
    for docs, filename in found:
        cited = [d.formatted_citation or d.citation for d in getattr(docs, "docs", {}).values()]
        rows.append({"file": filename, "citations": cited})
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    lines = [f"# Search: {words}", ""]
    lines += ([f"{n}. `{r['file']}`" + (f": {r['citations'][0]}" if r["citations"] else "")
               for n, r in enumerate(rows, 1)] or ["No paper matches."])
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "search.json").write_text(json.dumps({"query": words, "index": index.index_name,
                                                 "results": rows}, indent=2) + "\n",
                                     encoding="utf-8")
    print(f"{len(rows)} paper(s) match")
    return 0 if rows else 3


# Writes the prior answers ``found`` (its answers index's hits for ``words``: each an
# AnswerResponse and its file) to report.md (the question, then its answer's start) and
# search.json, in ``out``.
# Returns: 0 with matches, 3 with none.
def _write_answers(words: str, found, out: Path) -> int:
    rows = []
    for response, filename in found:
        session = getattr(response, "session", None)
        rows.append({"file": filename,
                     "question": (getattr(session, "question", "") or "").strip(),
                     "answer": (getattr(session, "answer", "") or "").strip()})
    out.mkdir(parents=True, exist_ok=True)
    lines = [f"# Prior answers matching: {words}", ""]
    if rows:
        for n, r in enumerate(rows, 1):
            snippet = r["answer"][:ANSWER_SNIPPET] + ("…" if len(r["answer"]) > ANSWER_SNIPPET
                                                      else "")
            lines += [f"{n}. **{r['question'] or '(question)'}**", "",
                      snippet or "(no answer)", ""]
    else:
        lines.append("No prior answer matches.")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "search.json").write_text(json.dumps({"query": words, "index": "answers",
                                                 "results": rows}, indent=2) + "\n",
                                     encoding="utf-8")
    print(f"{len(rows)} prior answer(s) match")
    return 0 if rows else 3


# The paper types its Docs API reads from the papers folder (its index's own default files).
PAPER_TYPES = (".pdf", ".txt", ".md", ".html", ".docx", ".pptx", ".xlsx")


# Returns: The Docs its answer starts from: with ``spec`` (--qdrant), a Docs whose texts index
#   is its QdrantVectorStore, in Qdrant's local mode at spec["path"], on the person's own
#   Qdrant server (spec["where"] "server": QDRANT_SERVER_URL, with QDRANT_SERVER_API_KEY when
#   it has one), or on the server at spec["where"] (port 443, the person's QDRANT_API_KEY
#   when connected), its collection's
#   documents and passages loaded when it already holds them (QdrantVectorStore.load_docs);
#   else a plain Docs.
async def starting_docs(spec: dict | None):
    from paperqa import Docs, QdrantVectorStore

    if not spec:
        return Docs()
    from qdrant_client import AsyncQdrantClient

    if spec["where"] == "local":
        client = AsyncQdrantClient(path=spec["path"])
    elif spec["where"] == "server":
        client = AsyncQdrantClient(url=os.environ["QDRANT_SERVER_URL"],
                                   api_key=os.environ.get("QDRANT_SERVER_API_KEY") or None)
    else:
        client = AsyncQdrantClient(url=spec["where"], port=443, https=True,
                                   api_key=os.environ.get("QDRANT_API_KEY") or None)
    name = spec["collection"]
    if await client.collection_exists(name):
        return await QdrantVectorStore.load_docs(client, name)
    return Docs(texts_index=QdrantVectorStore(client=client, collection_name=name))


# Adds the papers of its Zotero library that ``options`` (--zotero: ZoteroDB.iterate's) find
# to ``docs``, as its README shows (paperqa.contrib.ZoteroDB, each PDF downloaded to
# ``storage`` once and added with its Zotero citation key as its name), on the person's
# Zotero API key and library ID; or, with options["desktop"], the library of Zotero desktop on
# this computer through its local API (pyzotero's local mode: its own library, users/0, at the
# address ZOTERO_LOCAL_URL gives; its PDFs are in ``storage`` already, put there from the
# person's Zotero data folder by the runner, so none is downloaded).
# Returns: {citation key: {"title", "file"}} of the papers added.
async def zotero_papers(docs, options: dict, storage: str, settings) -> dict[str, dict]:
    from paperqa.contrib import ZoteroDB

    options = dict(options)
    if options.pop("desktop", False):
        zotero = ZoteroDB(library_type="user", library_id="0", api_key="", storage=storage,
                          local=True)
        # pyzotero's local mode is at Zotero's default address; the person's, when another.
        zotero.endpoint = os.environ["ZOTERO_LOCAL_URL"].rstrip("/") + "/api"
    else:
        zotero = ZoteroDB(library_type=os.environ.get("ZOTERO_LIBRARY_TYPE") or "user",
                          library_id=os.environ["ZOTERO_LIBRARY_ID"],
                          api_key=os.environ["ZOTERO_API_KEY"], storage=storage)
    out: dict[str, dict] = {}
    for item in zotero.iterate(**options):
        from paperqa.utils import md5sum

        if md5sum(item.pdf) not in docs.docs:
            await docs.aadd(item.pdf, docname=item.key, settings=settings)
        out[item.key] = {"title": item.title, "file": item.pdf.name}
    print(f"Zotero papers: {len(out)}")
    return out


# Answers ``question`` through its Docs API (docs.aadd each paper, then docs.aquery, as its
# README's own examples do), for a run whose papers or passages are its Zotero library's or
# its Qdrant vector store's: its agent clears the Docs it is given when it starts
# (PaperQAEnvironment._reset_docs), so these are read this way. Each paper of the papers folder
# is added unless the Docs already holds it (by its content, its own document key).
# Returns: (its session, its Zotero papers, the Docs).
async def docs_answer(question: str, args, settings):
    from paperqa.utils import md5sum

    say(INDEXING)
    docs = await starting_docs(json.loads(args.qdrant) if args.qdrant else None)
    for p in sorted(Path(args.papers).rglob("*")):
        if p.is_file() and p.suffix.lower() in PAPER_TYPES and md5sum(p) not in docs.docs:
            await docs.aadd(p, settings=settings)
    zotero = (await zotero_papers(docs, json.loads(args.zotero), args.zotero_storage, settings)
              if args.zotero else {})
    if not docs.docs:
        return None, zotero, docs
    _say_docs_steps()
    session = await docs.aquery(question, settings=settings)
    return session, zotero, docs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Ask PaperQA a question over a folder of papers.")
    ap.add_argument("--question", required=True)
    ap.add_argument("--papers", required=True)
    ap.add_argument("--index", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", required=True)
    # A model the task named for one of its roles (else the run's model, --model), in LiteLLM
    # form; the run's grant stands each for itself at Haskap's proxy (its role models).
    ap.add_argument("--summary-llm", default="")
    ap.add_argument("--agent-llm", default="")
    ap.add_argument("--enrichment-llm", default="")
    ap.add_argument("--api-base", required=True)
    ap.add_argument("--max-concurrent", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--preset", default="")
    ap.add_argument("--details", action="store_true",
                    help="look its papers up (Crossref, Semantic Scholar, OpenAlex, Unpaywall)")
    ap.add_argument("--setting", action="append", default=[])
    ap.add_argument("--reader", choices=sorted(READERS), default="pypdf",
                    help="its PDF reader (its parsing.parse_pdf); pypdf by default")
    ap.add_argument("--web", action="store_true",
                    help="first add the pages a web search finds as text papers")
    ap.add_argument("--search", action="store_true",
                    help="its `pqa search`: the papers' index searched for the words")
    ap.add_argument("--answers-index", action="store_true",
                    help="search its index of prior answers, not the papers (with --search)")
    ap.add_argument("--zotero", default="",
                    help="its Zotero papers: ZoteroDB.iterate's options, as JSON")
    ap.add_argument("--zotero-storage", default="",
                    help="where ZoteroDB keeps the PDFs it downloads")
    ap.add_argument("--qdrant", default="",
                    help="its Qdrant vector store: where and its collection, as JSON")
    args = ap.parse_args(argv)
    load_accounts()
    if args.reader != "pypdf-enhanced":
        # Its pypdf reader as it reads without its enhanced extra: pdfplumber not importable.
        sys.modules.setdefault("pdfplumber", None)
    question = args.question.strip()
    if args.search:
        return search(question, args)
    if args.web:
        say("Searching the web for papers")
    web = web_papers(question, Path(args.papers)) if args.web else {}
    if args.web:
        print(f"Web pages added as papers: {len(web)}")
    sourced = bool(args.zotero or args.qdrant)
    if not sourced and not any(p.is_file() for p in Path(args.papers).rglob("*")):
        print("PaperQA has no paper to read: none was given and the web search found none")
        return 3
    settings = settings_for(args)
    zotero: dict[str, dict] = {}
    if sourced:
        import asyncio

        from paperqa.agents import configure_cli_logging
        from paperqa.prompts import CANNOT_ANSWER_PHRASE

        configure_cli_logging(settings)

        # Returns: (its session, its Zotero papers), its Qdrant client closed.
        async def answered():
            session, papers, docs = await docs_answer(question, args, settings)
            close = getattr(docs.texts_index, "aclose", None)
            if close is not None:
                await close()
            return session, papers

        session, zotero = asyncio.run(answered())
        if session is None:
            print("PaperQA has no paper to read: none was given, found or kept")
            return 3
        status = "unsure" if CANNOT_ANSWER_PHRASE in (session.answer or "") else "success"
    else:
        from paperqa import ask

        say_steps()
        response = ask(question, settings=settings)
        session, status = response.session, str(response.status)
    parse_pdf = settings.parsing.parse_pdf
    files = files_of(session, Path(args.papers))
    files.update({key: f"zotero/{z['file']}" for key, z in zotero.items()
                  if any(c.text.doc.docname == key for c in session.contexts)})
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report_of(question, session, files, web),
                                   encoding="utf-8")
    record = {
        "status": status, "question": question, "answer": session.answer,
        "references": session.references, "has_successful_answer":
            session.has_successful_answer,
        "evidence": [{"document": c.text.doc.docname, "file": files.get(c.text.doc.docname),
                      "chunk": c.text.name, "score": c.score, "summary": c.context}
                     for c in session.contexts],
        "web_pages": web,
        "zotero_papers": zotero,
        # Its vector store: Qdrant's (where and its collection), or its own NumPy one.
        "qdrant": ({k: v for k, v in json.loads(args.qdrant).items() if k != "path"}
                   if args.qdrant else None),
        # Its PDF reader: the parse_pdf function its settings named.
        "pdf_reader": args.reader,
        "parse_pdf": f"{parse_pdf.__module__}.{parse_pdf.__qualname__}",
    }
    (out / "answer.json").write_text(json.dumps(record, indent=2, default=str) + "\n",
                                     encoding="utf-8")
    print(f"PaperQA finished: {status}")
    if status == "fail":
        return 1
    return 3 if status == "unsure" else 0


if __name__ == "__main__":
    sys.exit(main())
