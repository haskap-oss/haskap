# tests/entries/test_gpt_researcher_skill.py
# Purpose: GPT Researcher's agent mode (its development skill): it works in the run's own copy, whose
#   changes its Python and its tests see, a small research there runs on the run's model over the
#   person's documents, and the pinned source stays as it was.
# Used by: pytest. The jailed test is skipped where GPT Researcher, Codex or the sandbox is missing.

from __future__ import annotations

import json

import pytest

from harness.entries import manifest, packs, registry
from tests.support import pack_run

ID = "gpt-researcher"
# A search source of the person's own, as its skill describes one, found by its plugin loader.
RETRIEVER = """class HarbourSearch:
    def __init__(self, query, query_domains=None):
        self.query = query

    def search(self, max_results=5):
        return [{"title": "Harbour", "href": "https://example.org/h", "body": "opens at seven"}]
"""
ADD = """import pathlib
p = pathlib.Path("gpt_researcher/actions/retriever.py")
text = p.read_text()
at = text.index('        case "duckduckgo":')
p.write_text(text[:at] + '''        case "harbour":
            from gpt_researcher.retrievers.harbour import HarbourSearch

            return HarbourSearch
''' + text[at:])
"""
RESEARCH = """import asyncio
from gpt_researcher import GPTResearcher

async def main():
    r = GPTResearcher(query="When does the harbour open?", report_source="local", verbose=False)
    await r.conduct_research()
    print("REPORT", await r.write_report())

asyncio.run(main())
"""

# A look at the research while it runs: Codex waits at most half a minute for one command.
WAIT = ("for i in $(seq 25); do grep -qE '^(REPORT|Traceback)' research.out && break; sleep 1; done;"
        " tail -15 research.out")


def test_it_gives_its_development_skill_and_a_copy():
    e = registry.get(ID)
    m = e.manifest
    assert packs.problems(e) == []
    assert [s.name for s in m.pack.skills] == ["gpt-researcher"]
    assert (e.source_dir / m.pack.skills[0].path / "references/retrievers.md").is_file()
    point = next(p for p in m.entry_points if p.id == "agent")
    assert manifest.on_host(m, point) and point.web == "public"
    # Its own runs are as they were: no page of the public web but through Haskap's search.
    assert not manifest.on_host(m, m.entry_points[0]) and m.network.web != "public"
    assert all(p.web != "public" for p in m.entry_points if p.id != "agent")
    assert set(m.accounts) == set(m.pack.accounts_apart) >= {"modelslab", "tavily", "serper"}


@pytest.mark.skipif(not pack_run.ready(ID), reason="GPT Researcher, Codex or bubblewrap is missing")
def test_jailed_it_is_changed_tested_and_run_in_a_copy(tmp_path, monkeypatch):
    e = registry.get(ID)
    before = (e.source_dir / "gpt_researcher/actions/retriever.py").read_bytes()
    asked: list[tuple[str, str]] = []

    # Its models, as Haskap's proxy answers them.
    def other(path, body):
        asked.append((path, str(body.get("model"))))
        if path.endswith("/embeddings"):
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            return 200, {"object": "list", "model": body["model"],
                         "usage": {"prompt_tokens": 5, "total_tokens": 5},
                         "data": [{"object": "embedding", "index": i, "embedding": [0.1] * 8}
                                  for i in range(len(texts))]}
        said = "The harbour opens at seven." if "seven" in str(body.get("messages")) else \
            '{"server": "Researcher", "agent_role_prompt": "You research."}'
        if body.get("stream"):
            part = {"id": "c1", "object": "chat.completion.chunk", "created": 1,
                    "model": body["model"]}
            return 200, "".join(f"data: {json.dumps({**part, 'choices': c})}\n\n" for c in (
                [{"index": 0, "delta": {"role": "assistant", "content": said},
                  "finish_reason": None}],
                [{"index": 0, "delta": {}, "finish_reason": "stop"}])) + "data: [DONE]\n\n"
        return 200, {"id": "c1", "object": "chat.completion", "created": 1, "model": body["model"],
                     "choices": [{"index": 0, "finish_reason": "stop",
                                  "message": {"role": "assistant", "content": said}}],
                     "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}}

    # The run's copy, whose path only the brief gives: found by its folder's name.
    here = ('cd "$(find / -type d -name gpt-researcher -path "*scratch*" -prune 2>/dev/null'
            ' | head -1)"')
    said, _ws, outcome, checker = pack_run.commands(
        tmp_path, monkeypatch, ID, "agent",
        [(f"{here} && mkdir gpt_researcher/retrievers/harbour"
          " && cp $OLDPWD/harbour.py gpt_researcher/retrievers/harbour/__init__.py"
          " && python $OLDPWD/add.py && python -c \"from gpt_researcher.actions.retriever import"
          " get_retriever as g; print(g('harbour')('x').search())\" 2>&1 | tail -3"),
         (f"{here} && python -m pytest tests/test_get_retrievers_whitespace.py"
          " tests/test_duckduckgo_normalize.py -q 2>&1 | tail -4"),
         ("W=$PWD; " + here + "; C=$PWD; cd $W; DOC_PATH=$W/docs CONTEXT_FILTER=keyword"
          " PYTHONPATH=$C setsid python research.py > research.out 2>&1 & sleep 1"),
         "env | grep -c MODELSLAB", *[WAIT] * 6],
        other=other, wait_ms=240_000,
        files={"harbour.py": RETRIEVER, "add.py": ADD, "research.py": RESEARCH,
               "docs/hours.md": "# Harbour hours\n\nThe harbour opens at seven every morning.\n"})
    assert "opens at seven" in said[0], (outcome, said)
    assert "passed" in said[1] and "failed" not in said[1], said[1]
    assert "REPORT" in said[-1], (said[-1], asked)
    assert "opens at seven" in said[-1].split("REPORT", 1)[1], (said[-1], asked)
    assert said[3].strip().endswith("0"), said[3]
    assert any("pytest" in c for c in checker.asked)
    # What it changed is its own copy: the pinned source is as it was.
    assert (e.source_dir / "gpt_researcher/actions/retriever.py").read_bytes() == before
