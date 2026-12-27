# harness/haskap_agents/research.py
# Purpose: How the agents of a conversation research: Haskap's own web search and page reading,
#   each recorded (web_search, read_page), and a cited report on a question (report_spec: the tool
#   research_report), which is a run of a pinned, unmodified catalog entry, GPT Researcher, with
#   the controls every run has (harness.ui.host_runs). A report is a Sources card in the chat: the
#   question and, once its run ends, the report with numbered citations and its sources (title,
#   site, link).
# Used by: harness.haskap_agents.helpers (every agent's search, page reading and report tools),
#   harness.haskap_agents.agent_entries (the entry a report runs), harness.voice.call_tools (a
#   report shown on a call's stage), harness.ui.agents_routes (a report whose run ended: settle),
#   harness.ui.server (use_ui), tests/haskap_agents/test_research.py.
#
# Honesty, checked here, never left to the model:
#   * Every search and page read is recorded, with the agent that made it, in the conversation's
#     research record (<conversation>.research/searches.jsonl, the rows Haskap's search service
#     writes for a run: harness.entries.search_service); a report's own are in its run's
#     searches.jsonl (named on the card by its run id).
#   * A report's sources are only links its run's searches returned; one that cites none of them
#     is not kept.
#
# A card (the conversation's "answers"): {"id", "kind": "sources", "question", "answer",
# "sources": [{"n", "title", "site", "url"}], "status": "researching" | "answered" | "failed",
# "depth": "deep", "engine": {"entry", "name", "run_id"}, "searches" (how many were made for it),
# "why" (a failure's reason), "at", "asked" (the agent's id)}. Its message in the chat: {"who":
# "sources", "text" (the report, for Haskap and a transcript), "name" and "guest" (the agent that
# asked for it), "answer": its id}.

from __future__ import annotations

import contextlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

# The catalog entry a report is a run of, its entry point, and its name as a person reads it.
ENTRY, POINT = "gpt-researcher", "research"
ENGINE = "GPT Researcher"
# The spending limit a run it starts gets on an API key (USD); a plan's usage is the plan's.
RUN_USD = 2.0
# The most of a page's text, and of an engine's answer, it is shown back (characters).
PAGE_CHARS = 12_000
RECORD = "searches.jsonl"
_MU = threading.Lock()
# The searches that run at the same time, of every agent together: on a plan each is a small session of
# its own (its memory, its plan's rate limit). The rest wait their turn.
SEARCHES = 4
_SEARCHING = threading.BoundedSemaphore(SEARCHES)


class ResearchError(ValueError):
    """A search, a page or a report that cannot be had; the message says why, plainly."""


# ----------------------------------------------------------------- links and citations

# Returns: url without its fragment, its host in lower case: how two links are compared.
def norm(url: str) -> str:
    try:
        p = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    return urlunsplit((p.scheme, p.netloc.lower(), p.path or "/", p.query, ""))


# Returns: The site a link is on, as a person reads it ("en.wikipedia.org" less "www.").
def site_of(url: str) -> str:
    return urlsplit(str(url or "")).netloc.lower().removeprefix("www.")


# ----------------------------------------------------------------- the record

# Returns: The folder of conversation ``conv``'s research record (made on first use).
def folder(conv) -> Path:
    return Path(conv.root) / f"{conv.id}.research"


# Appends one row, of agent ``by``, to the conversation's research record (with its time).
def record(conv, row: dict, by: str = "haskap") -> None:
    d = folder(conv)
    d.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "cid": conv.id,
                       "agent": by, **row}, ensure_ascii=False)
    with _MU, open(d / RECORD, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    if row.get("status") == "refused":
        # The call under way is said as refused, with why (harness.haskap_agents.activity).
        from harness.haskap_agents import activity

        why = row.get("why")
        activity.refuse(" ".join(map(str, why)) if isinstance(why, list) else str(why or ""))


# Returns: The conversation's research record, oldest first ([] when none).
def searches(conv) -> list[dict]:
    try:
        lines = (folder(conv) / RECORD).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        with contextlib.suppress(ValueError):
            out.append(json.loads(ln))
    return out


# Returns: Every link the conversation's searches and page reads returned (norm'd): its own
#   rows, and each engine run's rows its record names.
def found(conv) -> set[str]:
    out: set[str] = set()
    for r in searches(conv):
        for h in r.get("results") or []:
            out.add(norm(h.get("url") if isinstance(h, dict) else h))
        for u in (r.get("url"), r.get("final_url")):
            if r.get("status") == "fetched" and u:
                out.add(norm(u))
    out.discard("")
    return out


# ----------------------------------------------------------------- a report's run

# How reports run: each GPT Researcher run as a host run started from the UI (harness.ui.
#   host_runs.start: the same controls, record and run page as a run started from the entry's
#   page), on the model of the agent that asked. ``state`` is the UI's (use_ui); without it none
#   can run, and the agent is told so. Tests give a stand-in with ``start`` and ``result``.
class HostReports:
    def __init__(self):
        self.state = None

    # Returns: The folder of host run ``run_id`` (None when it is not one of this UI's).
    def _dir(self, run_id: str) -> Path | None:
        from harness.ui import host_runs

        return host_runs.run_dir(self.state, run_id) if self.state is not None else None

    # Starts a report on ``question``, on model ``connection``. Returns: its run id.
    # Errors: ResearchError.
    def start(self, question: str, connection: str) -> str:
        from harness.ui import host_runs

        if self.state is None:
            raise ResearchError("the catalog's runs cannot be started here")
        status, out = host_runs.start(self.state, ENTRY, {
            "entry_point": POINT, "task": question, "model": connection, "works_on": "nothing",
            "max_usd": RUN_USD, "request_id": f"report-{secrets.token_hex(6)}",
            # (Its end is said in the chat, by its card: no run notice of its own.)
            "purpose": host_runs.AGENT_PURPOSE})
        if status != 202:
            raise ResearchError(str(out.get("error_en") or out.get("error")
                                    or f"it could not start ({status})"))
        return str(out["run_id"])

    # Returns: (the run's state, how its entry step ended: "" while it runs, else its status
    #   ("completed", "failed", ...), the files it made by output name). Read from the run's
    #   own folder: its state (harness.host.runs) and its journal of finished steps
    #   (host/loop/journal.jsonl: the step's outputs, by their paths in the run folder).
    #   A run whose process this window started and which still runs is "running", though its
    #   folder is not made or its record not begun yet.
    def _outputs(self, run_id: str) -> tuple[str, str, dict[str, Path]]:
        from harness.host import runs
        from harness.ui import host_runs

        d = self._dir(run_id)
        if d is None:
            # (Read again once its process is seen to have ended: it may have made it meanwhile.)
            if host_runs.working(run_id):
                return "running", "", {}
            d = self._dir(run_id)
            if d is None:
                return "missing", "", {}
        working = host_runs.working(run_id)
        st = (runs.describe(d) or {}).get("state") or "running"
        if st == "interrupted" and working:
            st = "running"
        ended, result = _step_end(d / "host" / "loop" / "journal.jsonl", "run")
        made = {}
        for o in result.get("outputs") or []:
            path = (d / str(o.get("path") or "")).resolve()
            if isinstance(o, dict) and o.get("name") and path.is_relative_to(d.resolve()) \
                    and path.is_file():
                made[str(o["name"])] = path
        return st, ended, made

    # Returns: The links the run's searches returned through Haskap (its searches.jsonl).
    def _searched(self, run_id: str) -> list[dict]:
        from harness.entries import search_service

        d = self._dir(run_id)
        return search_service.searches(d) if d is not None else []

    # Returns: A report once its run made it: {"state": "running" |
    #   "done" | "failed", "report" (Markdown), "searches": [rows], "why"}.
    def result(self, run_id: str) -> dict:
        st, ended, made = self._outputs(run_id)
        report = made.get("report")
        if ended == "completed" and report is not None:
            return {"state": "done", "report": report.read_text(encoding="utf-8"),
                    "searches": self._searched(run_id)}
        if ended or st in ("ended", "interrupted", "missing"):
            return {"state": "failed", "why": f"GPT Researcher's run {run_id} made no report"
                                              + (f" ({ended})" if ended else "")}
        return {"state": "running"}


# Returns: (how the last visit of step ``node`` of a host run ended, from its journal: the
#   status its finished event gives ("completed", "failed", "stopped"), "" while it has not
#   finished or the journal cannot be read; that event's result, {} before).
def _step_end(journal: Path, node: str) -> tuple[str, dict]:
    try:
        lines = journal.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "", {}
    ops, out, got = set(), "", {}
    for ln in lines:
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if ev.get("event") == "started" and ev.get("node") == node:
            ops.add(ev.get("op_id"))
            out, got = "", {}
        elif ev.get("event") == "finished" and ev.get("op_id") in ops:
            got = ev.get("result") if isinstance(ev.get("result"), dict) else {}
            out = str(got.get("status") or (got.get("agent_outputs") or {}).get("exit_status")
                      or "finished")
    return out, got


REPORTS = HostReports()


# Gives reports the UI's state, so they can start the catalog's runs (harness.ui.server).
def use_ui(state) -> None:
    if isinstance(REPORTS, HostReports):
        REPORTS.state = state


# ----------------------------------------------------------------- Haskap's own search

# Returns: The backend an agent's own searches go through on its connection
#   ``connection``: a bounded helper turn of a plan's own client with its web
#   search, chosen as an entry's search is (harness.entries.search_service.route_for: the
#   plan's own when it can search, else the saved fallback, else another connected plan, else,
#   with Paid web search on, an API key on conversation ``conv``'s spending limit:
#   harness.haskap_agents.paid_search), each search decided again as it is sent. Errors: ResearchError when none can be used.
def _backend(connection: str, conv=None):
    from harness.entries import search_service
    from harness.haskap_agents import hosting
    from harness.providers.search import engine_search, routes
    from harness.providers.search.helper_search import RuntimeSearch, SearchCounter

    r, why = search_service.route_for(hosting.split(connection)[0])
    if r is None:
        raise ResearchError(f"no web search can be used now: {why}")
    if r.billing == engine_search.OWN:
        return engine_search.EngineSearch(r, SearchCounter(limit=None))
    if r.billing == routes.API:
        # No plan can search, and Paid web search is on: the person's key, within this
        # conversation's spending limit.
        from harness.haskap_agents import paid_search
        from harness.providers import accounts
        from harness.providers.search import key_search

        rec = accounts.routes().get(r.connection)
        return paid_search.ConversationSearch(conv, r, key_search.model_for(
            r.connection, rec.offered if rec is not None else None)
            if r.connection in key_search.MODEL_PATHS else "")
    return RuntimeSearch(r, model=routes.helper_model(r.connection),
                         counter=SearchCounter(limit=None),
                         status=lambda: routes.route_for(r.connection))


# One search through Haskap's search for agent ``by`` (its id) of ``conv``, recorded.
# Returns: [{"title", "url", "snippet", "date", "site"}]. Errors: ResearchError.
def web_search(conv, query: str, connection: str, *, backend=None, limit: int = 6,
               by: str = "haskap") -> list[dict]:
    from harness.providers.search import query_guard
    from harness.providers.search.search import SearchError

    query = " ".join(str(query or "").split())[:300]
    row = {"kind": "search", "query": query, "via": "haskap", "agent": by}
    why = query_guard.problem(query) if query else "the query is empty"
    if why:
        record(conv, {**row, "status": "refused", "why": why})
        raise ResearchError(why)
    try:
        b = backend if backend is not None else _backend(connection, conv)
        with _SEARCHING:
            result = b.search(query, limit)
    except ResearchError as exc:
        record(conv, {**row, "status": "refused", "why": str(exc)})
        raise
    except SearchError as exc:
        record(conv, {**row, "status": "failed", "why": str(exc)[:300], **_cost(b)})
        raise ResearchError(f"the search failed: {exc}") from None
    hits = [{"title": h.title, "url": h.url, "snippet": h.snippet, "date": h.date,
             "site": site_of(h.url)} for h in result.hits[:limit]]
    record(conv, {**row, "status": "searched", "backend": getattr(result, "backend", ""),
                  "results": [{"title": h["title"], "url": h["url"]} for h in hits],
                  **_cost(b)})
    return hits


# Returns: What backend ``b``'s search was billed to a key, for its recorded row ({} on a plan).
def _cost(b) -> dict:
    from harness.entries import search_service

    return search_service.cost_of(b) if getattr(b, "route", None) is not None else {}


# Reads one page through Haskap's fetch (its rules: public addresses only, each redirect
#   checked, no cookie sent, size and time capped) for agent ``by`` of ``conv``, recorded.
# Returns: {"url", "final_url", "title", "text"}. Errors: ResearchError.
def read_page(conv, url: str, *, fetcher=None, by: str = "haskap") -> dict:
    from harness.providers.search import fetch as research_fetch
    from harness.providers.search import search_policy

    url = research_fetch.page_url(str(url or "").strip())[:2000]
    row = {"kind": "fetch", "url": url, "agent": by}
    if not url:
        raise ResearchError("give the page's link")
    if search_policy.is_search_url(url):
        why = "a search engine's results page is a search, not a page to read"
        record(conv, {**row, "status": "refused", "why": why})
        raise ResearchError(why)
    try:
        page = (fetcher or research_fetch.fetch)(url)
    except research_fetch.FetchError as exc:
        record(conv, {**row, "status": "refused" if isinstance(exc, research_fetch.FetchRefused)
                      else "failed", "why": str(getattr(exc, "reason", exc))[:300]})
        raise ResearchError(f"the page could not be read: {getattr(exc, 'reason', exc)}") \
            from None
    record(conv, {**row, "status": "fetched", "final_url": page.final_url,
                  "title": page.title[:300], "sha256": page.sha256})
    return {"url": url, "final_url": page.final_url, "title": page.title,
            "text": page.text[:PAGE_CHARS]}


# ----------------------------------------------------------------- reports

# Returns: The tool with which agent ``who`` (named ``name``) of ``conv``, on model ``connection``,
#   has a cited report made: its card is in the chat at once, and takes the report when its run
#   ends (settle). One at a time in a conversation.
def report_spec(conv, who: str, name: str, connection):
    from harness.haskap_agents.tools import Spec, _obj

    def start(a: dict) -> tuple[str, bool]:
        q = " ".join(str(a.get("question") or "").split())[:1000]
        if not q:
            return "Give the question to research, standing on its own.", True
        with conv.mu:
            busy = any(c.get("status") == "researching" for c in conv.doc.get("answers") or [])
        if busy:
            return ("A report is being made in this conversation already. Wait for it, or search "
                    "yourself with web_search."), True
        try:
            run_id = REPORTS.start(q, connection() if callable(connection) else connection)
        except ResearchError as exc:
            record(conv, {"kind": "engine", "entry": ENTRY, "question": q, "status": "failed",
                          "why": str(exc)}, by=who)
            return f"{ENGINE} could not start: {exc}. Search with web_search instead.", True
        record(conv, {"kind": "engine", "entry": ENTRY, "question": q, "status": "started",
                      "run_id": run_id}, by=who)
        card = {"id": secrets.token_hex(6), "kind": "sources", "question": q, "answer": "",
                "sources": [], "status": "researching", "depth": "deep",
                "engine": {"entry": ENTRY, "name": ENGINE, "run_id": run_id}, "searches": 0,
                "why": "", "at": round(time.time(), 3), "asked": who}
        with conv.mu:
            conv.doc.setdefault("answers", []).append(card)
        conv.add("sources", f"Researching: {q}", name=name, guest=who, answer=card["id"])
        return ("Started: its card is in the chat and takes the cited report when it is done, in "
                "some minutes. Say so in one sentence; do not wait for it."), False

    return Spec("research_report", (
        "Have a cited report made on a question, in a run of its own (minutes): "
        "only when the person asks for depth or a report; for a fact, use "
        "web_search."),
                _obj({"question": {"type": "string"}}, ["question"]), start)


# Returns: The sources of a GPT Researcher report: its links that a search of its run
#   returned through Haskap, numbered in the order the report first names them, and the
#   report with each such link's citation marked by its number.
def report_sources(report: str, searched: list[dict]) -> tuple[list[dict], str]:
    ok = {norm(h.get("url")): h.get("title") or "" for r in searched
          for h in r.get("results") or [] if isinstance(h, dict)}
    ok.update({norm(r.get("url")): r.get("title") or "" for r in searched
               if r.get("status") == "fetched" and r.get("url")})
    out: list[dict] = []
    index: dict[str, int] = {}
    for m in re.finditer(r"\((https?://[^\s)]+)\)|<(https?://[^>\s]+)>|(?<![(<\w])(https?://[^\s)\]>]+)",
                         report):
        url = (m.group(1) or m.group(2) or m.group(3)).rstrip(".,;")
        key = norm(url)
        if key and key in ok and key not in index:
            index[key] = len(out) + 1
            out.append({"n": len(out) + 1, "title": ok[key] or site_of(url), "site": site_of(url),
                        "url": url})

    def mark(m):
        url = m.group(2).rstrip(".,;")
        n = index.get(norm(url))
        return f"{m.group(0)} [{n}]" if n else m.group(0)

    return out, re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", mark, report)


# Finishes the report cards of ``conv`` whose runs ended: the card takes the report and
#   its sources (only links its run's searches returned), or says it failed; a report that
#   cites no link its searches returned is not kept as an answer.
# Returns: Whether a card changed (the conversation is then saved).
def settle_conv(conv) -> bool:
    changed = False
    for card in conv.doc.get("answers") or []:
        if card.get("status") != "researching" or not (card.get("engine") or {}).get("run_id"):
            continue
        run_id = card["engine"]["run_id"]
        try:
            got = REPORTS.result(run_id)
        except Exception as exc:  # noqa: BLE001 - said on the card
            got = {"state": "failed", "why": f"{type(exc).__name__}: {exc}"}
        if got.get("state") == "running":
            continue
        if got.get("state") == "done":
            sources, report = report_sources(str(got.get("report") or ""),
                                             got.get("searches") or [])
            if sources:
                card.update(status="answered", answer=report, sources=sources,
                            searches=len(got.get("searches") or []))
            else:
                card.update(status="failed", why="its report cites no link its searches "
                            "returned, so it is not kept as an answer")
        else:
            card.update(status="failed", why=str(got.get("why") or "it made no report"))
        changed = True
        record(conv, {"kind": "engine", "entry": ENTRY, "run_id": run_id,
                      "status": card["status"], "sources": len(card.get("sources") or [])},
               by=str(card.get("asked") or "haskap"))
        for m in conv.doc.get("messages") or []:
            if m.get("who") == "sources" and m.get("answer") == card["id"]:
                m["text"] = (card["answer"] if card["status"] == "answered"
                             else f"The report could not be made: {card.get('why')}")
    return changed


# Settles conversation ``cid``'s reports (settle_conv) when no one speaks in it; a
#   conversation busy now is settled on a later read.
def settle(cid: str, *, root: Path | None = None) -> None:
    from harness.haskap_agents.conversation import _lock, load
    from harness.haskap_agents.planner import Planner

    conv = load(Planner, cid, root)
    if not any(a.get("status") == "researching" for a in conv.doc.get("answers") or []):
        return
    lock = _lock(cid)
    if not lock.acquire(blocking=False):
        return
    try:
        if settle_conv(conv):
            conv.save()
    finally:
        lock.release()


# Returns: The card ``aid`` of ``doc`` ("" the latest), or None.
def answer_of(doc: dict, aid: str = "") -> dict | None:
    rows = [a for a in doc.get("answers") or [] if isinstance(a, dict)]
    if not aid:
        return rows[-1] if rows else None
    return next((a for a in rows if a.get("id") == aid), None)


__all__ = ("ENGINE", "ENTRY", "POINT", "REPORTS", "HostReports", "ResearchError", "answer_of",
           "found", "norm", "read_page", "record", "report_sources", "report_spec", "searches",
           "settle", "settle_conv", "site_of", "use_ui", "web_search")
