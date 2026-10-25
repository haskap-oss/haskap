# harness/research/own_citations.py
# Purpose: Derives the citations of an agent's own-runtime searches from its recorded answer.
# Used by: harness.research.evidence, harness.research.planner_search, harness.research.run.

# Derives the citations of searches that a research agent's own runtime ran (Claude
# Code's or Codex's web search). Such a search is recorded before the agent has answered,
# so its record has no citations. When the answer is recorded
# (harness.research.run.RunResearch.note_findings), the URLs the answer names, and the URLs of the
# sources its findings cite, are matched against the results each of its own-runtime
# searches returned (native.cited). research.jsonl is only appended to, so each search's
# citations are a separate "citations" record naming the search (agent, query, when);
# evidence.searches and planner_search.cited read them with the search.

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

KIND = "citations"


# Returns everything an answer says as text: a pydantic model or mapping as JSON, any
# other value as str ("" for None).
def _answer_text(out: Any) -> str:
    if hasattr(out, "model_dump"):
        with_urls = out.model_dump(mode="json")
    elif isinstance(out, Mapping):
        with_urls = dict(out)
    else:
        return str(out or "")
    return json.dumps(with_urls, ensure_ascii=False)


# Returns a search's identity in the records: (agent, query, search_at or at).
def key(row: Mapping) -> tuple[str, str, str]:
    return (str(row.get("agent") or ""), str(row.get("query") or ""),
            str(row.get("search_at") or row.get("at") or ""))


# Appends a citations record for each own-runtime search (via "own") of agent label
# that has results, has no citations record yet, and is cited by the answer beyond the
# citations already on the search.
# Inputs: out is the agent's answer; cited_ids are the source ids its findings cite,
#   whose recorded URLs count as named.
# Returns: the records appended.
# Side effects: appends to the run's research.jsonl through ResearchLog._write.
def derive(run_dir: Path, label: str, out: Any, *, cited_ids: Iterable[str] = ()) -> list[dict]:
    from harness.research import native
    from harness.research.records import ResearchLog

    log = ResearchLog(run_dir, agent=label)
    rows = log.entries()
    ids = set(cited_ids)
    reported = [str(r.get(k) or "") for r in rows if r.get("kind") == "source"
                and r.get("id") in ids for k in ("final_url", "requested_url")]
    done = {key(r) for r in rows if r.get("kind") == KIND}
    text = _answer_text(out)
    added = []
    for r in rows:
        if r.get("kind") != "search" or r.get("agent") != label or r.get("via") != "own" \
                or key(r) in done or not r.get("results"):
            continue
        hits = [SimpleNamespace(url=str(h.get("url") or "")) for h in r["results"]
                if isinstance(h, Mapping) and h.get("url")]
        # Beyond what the runtime's own summary cited (recorded with the search).
        cited = [u for u in native.cited(text, hits, *reported) if u not in (r.get("citations") or ())]
        if cited:
            added.append(log._write(KIND, {"query": r.get("query", ""), "search_at": r.get("at", ""),
                                           "citations": cited,
                                           "derived_from": "the agent's findings"}))
    return added
