# adapters/paper_qa_adapter/shim/haskap_pqa_ask.py
# Purpose: Asks PaperQA a question over a folder of papers through its documented Python
#   API (``paperqa.ask`` with ``paperqa.Settings``, as its README shows), then writes what it
#   answered: the answer with its citations and references as Markdown (report.md), and its
#   answer record (answer.json: status, answer, references, the evidence it used and from
#   which file). PaperQA's own command line only logs its answer, so this is how its answer
#   becomes a file; nothing of PaperQA is changed. Every setting is a documented one: its
#   three models (answer, evidence summaries, agent) one LiteLLM model at the given base
#   URL, its embeddings the local sparse keyword embedding (no embeddings endpoint), no
#   metadata lookups (parsing.use_doc_details off), text-only parsing, its index in the
#   given folder. With --web (a run with a search grant), it first searches the web once for
#   the question through Haskap's search service (HASKAP_SEARCH_URL), has Haskap open each
#   page found (HASKAP_FETCH_URL; both on the run's one way out, counted against the run's
#   search and fetch limits) and writes each page's text as a text paper (web-<n>.txt,
#   naming its title and URL) into the papers folder, so PaperQA reads them like any paper;
#   the report and answer record say which file is which page.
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
def settings_for(args: argparse.Namespace):
    from paperqa import Settings

    # Its LLM client's wait for each answer (fhlmi's router_kwargs, over its default of 60
    # seconds, lmi.utils.get_litellm_retrying_config), its three retries kept.
    params = {"model": args.model, "api_base": args.api_base}
    if args.model.startswith("openai/"):
        # Its own tool calls' parameters, sent on the OpenAI-compatible route for a model newer
        # than this LiteLLM's list knows (it refuses tool_choice for gpt-5.5); on the Anthropic
        # route LiteLLM translates them itself.
        params["allowed_openai_params"] = ["tools", "tool_choice"]
    config = {"model_list": [{"model_name": args.model, "litellm_params": params}],
              "router_kwargs": {"timeout": args.timeout, "num_retries": 3}}
    return Settings(
        llm=args.model, llm_config=config,
        summary_llm=args.model, summary_llm_config=config,
        embedding="sparse",
        answer={"max_concurrent_requests": args.max_concurrent},
        parsing={"use_doc_details": False, "multimodal": False,
                 "enrichment_llm": args.model, "enrichment_llm_config": config},
        agent={"agent_llm": args.model, "agent_llm_config": config,
               "index": {"paper_directory": args.papers,
                         "index_directory": args.index}},
    )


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Ask PaperQA a question over a folder of papers.")
    ap.add_argument("--question", required=True)
    ap.add_argument("--papers", required=True)
    ap.add_argument("--index", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--api-base", required=True)
    ap.add_argument("--max-concurrent", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--web", action="store_true",
                    help="first add the pages a web search finds as text papers")
    args = ap.parse_args(argv)
    question = args.question.strip()
    web = web_papers(question, Path(args.papers)) if args.web else {}
    if args.web:
        print(f"Web pages added as papers: {len(web)}")
    if not any(p.is_file() for p in Path(args.papers).rglob("*")):
        print("PaperQA has no paper to read: none was given and the web search found none")
        return 3
    from paperqa import ask

    response = ask(question, settings=settings_for(args))
    session = response.session
    files = files_of(session, Path(args.papers))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report_of(question, session, files, web),
                                   encoding="utf-8")
    record = {
        "status": str(response.status), "question": question, "answer": session.answer,
        "references": session.references, "has_successful_answer":
            session.has_successful_answer,
        "evidence": [{"document": c.text.doc.docname, "file": files.get(c.text.doc.docname),
                      "chunk": c.text.name, "score": c.score, "summary": c.context}
                     for c in session.contexts],
        "web_pages": web,
    }
    (out / "answer.json").write_text(json.dumps(record, indent=2, default=str) + "\n",
                                     encoding="utf-8")
    status = str(response.status)
    print(f"PaperQA finished: {status}")
    if status == "fail":
        return 1
    return 3 if status == "unsure" else 0


if __name__ == "__main__":
    sys.exit(main())
