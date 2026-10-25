# harness/research/records.py
# Purpose: The run's research record (research.jsonl): searches, pages read, failures and findings.
# Used by: harness.research.tools, harness.research.run, harness.research.evidence_gate,
#   harness.research.own_citations, harness.specialists.engine.

# What each agent read while researching, and what it concluded from it, appended to
# research.jsonl in the run directory as it happens (one JSON object per line, newline
# last, as harness.record.jsonl reads it). For every agent a reviewer can see which
# searches it ran and what they listed, which pages it read (when, from which address,
# through which redirects, with the sha256 of the bytes), which requests were refused
# or failed and why, and which findings rest on which sources.
# Record kinds, each with kind, agent and at: "search" (query, engine, cost, every
# result shown, and the route fields the caller passes: connection, route, mode, via,
# billing, citations, usage or "unknown"); "source" (one page read: via search, with
# the query that listed it, or direct; requested and final URL, body hash, which
# characters the agent was shown; the text itself is not kept here); "failure" (a
# refused or failed search or fetch, why, and for a search its failure kind and
# connection); "finding" (a question, the finding, the source ids it rests on,
# alternatives and uncertainty). Two more kinds are written through ResearchLog._write
# by other modules: "citations" (harness.research.own_citations) and "limitation"
# (harness.research.evidence_gate).
# Several agents append to the same file: each line goes to an O_APPEND descriptor
# under a per-file lock within the process, so lines from one process never interleave.

from __future__ import annotations

import json
import os
import secrets
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from harness.research.fetch import FetchResult, page_url
from harness.research.search import SearchResult

FILE = "research.jsonl"
SEARCH, DIRECT = "search", "direct"


# Returns the current UTC time in ISO format, to the second.
def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# One page read, as its "source" record keeps it. Immutable.
@dataclass(frozen=True)
class Source:
    id: str
    agent: str
    via: str                    # SEARCH or DIRECT
    query: str                  # the search that listed the URL, when via is SEARCH
    requested_url: str
    final_url: str
    redirects: tuple[str, ...]
    address: str
    status: int
    content_type: str
    byte_count: int
    sha256: str
    title: str
    fetched_at: str
    truncated: bool
    gaps: tuple[str, ...]
    chars_shown: tuple[int, int]   # [start, end) of the text the agent was shown
    chars_total: int

    # Returns the record of a fetch result read by agent, with a new "src-" id; shown
    # defaults to the whole text.
    @classmethod
    def of(cls, result: FetchResult, *, agent: str, via: str, query: str = "",
           shown: tuple[int, int] | None = None) -> Source:
        total = len(result.text)
        return cls(id="src-" + secrets.token_hex(5), agent=agent, via=via, query=query,
                   requested_url=result.requested_url, final_url=result.final_url,
                   redirects=result.redirects, address=result.address,
                   status=result.status, content_type=result.content_type,
                   byte_count=result.byte_count, sha256=result.sha256, title=result.title,
                   fetched_at=result.fetched_at, truncated=result.truncated,
                   gaps=result.gaps, chars_shown=shown or (0, total), chars_total=total)


# A finding, the source ids it rests on, alternatives and uncertainty. Immutable.
@dataclass(frozen=True)
class Finding:
    question: str
    finding: str
    source_ids: tuple[str, ...]
    alternatives: tuple[str, ...] = ()
    uncertainty: str = ""
    at: str = field(default_factory=_now)


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_LOCK = threading.Lock()


# Returns the process-wide lock for a file (by resolved path), creating it once.
def _lock_for(path: Path) -> threading.Lock:
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(str(path.resolve()), threading.Lock())


# Appends one JSON line to path with O_APPEND and O_NOFOLLOW (never through a symlink),
# under the file's in-process lock, looping until every byte is written.
# Errors: OSError from os.open / os.write (ELOOP when path is a symlink).
def _append(path: Path, record: dict) -> None:
    line = (json.dumps(record, sort_keys=False) + "\n").encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW
    with _lock_for(path):
        fd = os.open(path, flags, 0o644)
        try:
            view = memoryview(line)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)


# Returns obj with tuples turned into lists (recursively), so a record reads back as
# it was written.
def _plain(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_plain(v) for v in obj]
    return obj


# One agent's view of the run's research.jsonl. What it appends is signed with its
# agent (and role / independent when set). It remembers the URLs its own searches
# listed, so a later fetch of one is recorded as found by that search. Thread-safe.
class ResearchLog:
    # Opens the log for agent in run_dir, creating the folder when needed.
    # Inputs: role and independent mark the rows of a reviewer's or the Evaluator's call
    #   (and their helpers'), which are never handed to a builder.
    def __init__(self, run_dir: Path | str, agent: str = "", *, role: str = "",
                 independent: bool = False) -> None:
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / FILE
        self.agent = agent
        # The engine role of the call, and whether it is a reviewer's or the
        # Evaluator's (or their helpers'): its rows are never handed to a
        # builder (``harness.research.evidence``).
        self.role = role
        self.independent = independent
        self._listed: dict[str, str] = {}
        self._lock = threading.Lock()

    # Appends one record of kind, signed with the agent, at at (default now).
    # Returns: the record written. Errors: through _append.
    def _write(self, kind: str, fields: dict, at: str | None = None) -> dict:
        rec = {"kind": kind, "agent": self.agent,
               **({"role": self.role} if self.role else {}),
               **({"independent": True} if self.independent else {}),
               "at": at or _now(), **_plain(fields)}
        _append(self.path, rec)
        return rec

    # Records a search and remembers the URLs it listed.
    # Inputs: route holds connection, route, engine, mode, via, billing, executes,
    #   citations and usage; None values are dropped, and usage defaults to "unknown".
    # Returns: the record written.
    def add_search(self, result: SearchResult, **route: object) -> dict:
        with self._lock:
            for hit in result.hits:
                self._listed.setdefault(page_url(hit.url), result.query)
        extra = {k: v for k, v in route.items() if v is not None}
        extra.setdefault("usage", "unknown")
        return self._write("search", {
            "query": result.query, "backend": result.backend, "status": result.status,
            "cost_usd": result.cost_usd, "result_count": len(result.hits), **extra,
            "results": [asdict(h) for h in result.hits]}, at=result.searched_at)

    # Returns the query of this agent's search that listed url, or None.
    def listed_by(self, url: str) -> str | None:
        with self._lock:
            return self._listed.get(page_url(url))

    # Records a page read. Without via, a URL one of this agent's searches listed is
    # recorded as found by that search, anything else as direct.
    # Returns: the Source. Errors: ValueError when via is neither "search" nor "direct".
    def add_source(self, result: FetchResult, *, via: str | None = None, query: str = "",
                   shown: tuple[int, int] | None = None) -> Source:
        if via is None:
            listed = self.listed_by(result.requested_url)
            via, query = (SEARCH, listed) if listed is not None else (DIRECT, "")
        if via not in (SEARCH, DIRECT):
            raise ValueError(f"a source is obtained by {SEARCH!r} or {DIRECT!r}, not {via!r}")
        source = Source.of(result, agent=self.agent, via=via, query=query, shown=shown)
        fields = asdict(source)
        fields.pop("agent")
        self._write("source", fields, at=result.fetched_at)
        return source

    # Records a search or fetch that produced nothing to read: refused by rule (refused)
    # or attempted and failed. failure is the kind of search failure; route as for
    # add_search (None values dropped). Returns: the record written.
    def add_failure(self, *, tool: str, target: str, reason: str, refused: bool,
                    cost_usd: float = 0.0, failure: str = "", **route: object) -> dict:
        extra = {k: v for k, v in route.items() if v is not None}
        return self._write("failure", {"tool": tool, "target": target, "refused": refused,
                                       "reason": reason, "cost_usd": cost_usd,
                                       **({"failure": failure} if failure else {}), **extra})

    # Records a finding. Every source id must be a source recorded in this run's file (by
    # any agent): a finding cites what was read.
    # Returns: the record written.
    # Errors: ValueError for an empty question or finding, or an unknown source id.
    def add_finding(self, finding: Finding) -> dict:
        if not finding.question.strip() or not finding.finding.strip():
            raise ValueError("a finding needs a question and a finding")
        known = {r.get("id") for r in self.entries() if r.get("kind") == "source"}
        unknown = sorted(set(finding.source_ids) - known)
        if unknown:
            raise ValueError(f"no source recorded in this run has id {', '.join(unknown)}")
        fields = asdict(finding)
        at = fields.pop("at")
        return self._write("finding", fields, at=at)

    # Returns every record of the run's research.jsonl (harness.record.jsonl.read_jsonl).
    def entries(self) -> list[dict]:
        from harness.record.jsonl import read_jsonl

        return read_jsonl(self.path)
