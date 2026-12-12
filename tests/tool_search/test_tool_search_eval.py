# tests/tool_search/test_tool_search_eval.py
# Purpose: Measures tool search with the real installed model on the test requests of the tool-search experiment and 4 for each pack added since: the right skill must be in the top 20 for at least 95% of them.
# Used by: pytest (scripts/run_tests.py collects it; slow, and skipped where the model is not
#   installed: ./setup.sh install tool-search).
#
# tests/fixtures/tool_search/queries.json: 334 requests a person might make (the experiment's 300
# but two for a skill no entry offers any more, then 2 direct and 2 indirect for the skill packs
# added on 2026-11-19, 2026-11-20 and 2026-11-24), each naming the
# skill it should find ("<entry>/<name>"), half direct (they say what they want) and half
# indirect (they only describe their situation). As in the experiment, a hit is that skill or a
# skill of the same name from another entry. A request whose skill is not in the library (its entry unlisted, not a skill pack, or a skill its pack does not offer)
# (and has no same-named skill in the library) cannot be found and is not scored; at least 180
# must be. The index is built in the test's own folder, from the checkout's library.

from __future__ import annotations

import json

import pytest

from harness.paths import harness_root
from harness.tool_search import runtime

QUERIES = harness_root() / "tests" / "fixtures" / "tool_search" / "queries.json"
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(runtime.find() is None,
                                 reason="the search model is not installed here "
                                        "(./setup.sh install tool-search)")]


# Returns: {"all", "direct", "indirect"}: the share of requests whose skill is in the top k.
def recall(found: list[tuple[str, list[str]]], kinds: list[str], k: int = 20) -> dict:
    out = {}
    for label in ("all", "direct", "indirect"):
        rows = [(want, got) for (want, got), kind in zip(found, kinds)
                if label == "all" or kind == label]
        out[label] = round(sum(want in got[:k] for want, got in rows) / len(rows), 4)
    return out


def test_the_right_skill_is_in_the_top_20(tmp_path, capsys):
    from harness.haskap_agents import tool_search as ts
    from harness.tool_search import worker

    skills = ts.library_skills()
    names = {s.name for s in skills}
    queries = [q for q in json.loads(QUERIES.read_text(encoding="utf-8"))
               if q["id"].split("/", 1)[1].split("#")[0] in names]
    assert len(queries) >= 180
    where = tmp_path / "index.json"
    embed, why = ts.model_embedder()
    assert embed is not None, why
    try:
        index = ts.refresh(skills, embed, path=where)
        assert len(index["rows"]) == len(skills)
        found = []
        for q in queries:
            got = ts.search(q["query"], 20, embed=embed, skills=skills, index=where)
            assert got.mode == ts.SEMANTIC, got.note
            found.append((q["id"].split("/", 1)[1].split("#")[0], [r["skill"] for r in got]))
    finally:
        worker.close_all()
    kinds = [q["kind"] for q in queries]
    r20, r5, r1 = recall(found, kinds, 20), recall(found, kinds, 5), recall(found, kinds, 1)
    with capsys.disabled():
        print(f"\ntool search over {len(skills)} skills, {len(queries)} requests: "
              f"R@20 {r20}, R@5 {r5}, R@1 {r1}")
    assert r20["all"] >= 0.95
