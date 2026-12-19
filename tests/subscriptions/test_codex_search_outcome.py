# tests/subscriptions/test_codex_search_outcome.py
# Purpose: Checks how a Codex search completed with no results is settled from the thread's
#   record (codex_runtime.AppServer._settle), with no runtime started.
# Used by: pytest (scripts/run_tests.py collects it).
# Codex 0.171 completes a refused or failed standalone search as a webSearch item with
# ``results`` null, exactly as one that ran and returned none; the thread's rollout says which
# (the call's ``function_call_output`` is a list when it ran, the error text when it did not).
# A record that never says is a failed search, never one that ran.

from __future__ import annotations

import json

from harness.subscription import codex_runtime


# Returns: An AppServer whose thread "t1" is recorded at a rollout in its home, the rollout's
#   path, and the items passed to on_item.
def _server(tmp_path):
    seen: list = []
    home = tmp_path / "home"
    (home / "sessions").mkdir(parents=True)
    rec = home / "sessions" / "rollout-t1.jsonl"
    rec.write_text(json.dumps({"type": "session_meta", "payload": {}}) + "\n", encoding="utf-8")
    a = codex_runtime.AppServer(token="", base_url="http://127.0.0.1:9", home=home,
                                workdir=tmp_path / "work", on_item=seen.append, search=True)
    a._note_record({"id": "t1", "path": str(rec)})
    a._read_to["t1"] = rec.stat().st_size
    return a, rec, seen


# Appends one response item to the rollout ``rec``.
def _add(rec, payload: dict) -> None:
    with open(rec, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "response_item", "payload": payload}) + "\n")


# Returns: A webSearch item as Codex 0.171 completes it: a query, no results.
def _item(cid: str) -> dict:
    return {"type": "webSearch", "id": cid, "query": "haskap", "results": None,
            "action": {"type": "search", "query": "haskap"}, "status": "completed"}


# Checks that an error text output settles the search as failed with the provider's status
# and words, and a list output as a search that ran; each passed on once.
def test_the_record_tells_a_refused_search_from_one_that_ran(tmp_path):
    a, rec, seen = _server(tmp_path)
    a._unsettled = {"c1": _item("c1"), "c2": _item("c2")}
    _add(rec, {"type": "function_call_output", "call_id": "c1",
               "output": 'http 401 Unauthorized: Some("{\\"error\\": {\\"message\\": \\"not '
                         'authorized\\", \\"type\\": \\"rejected_by_hardened_oauth_boundary\\"}}")'})
    _add(rec, {"type": "function_call_output", "call_id": "c2",
               "output": [{"type": "input_text", "text": "nothing found"}]})
    a._settle("t1")
    by = {i["id"]: i for i in seen}
    assert by["c1"]["status"] == "failed"
    assert by["c1"]["error"]["codexErrorInfo"] == codex_runtime.SEARCH_FAILED
    assert by["c1"]["error"]["message"].startswith("http 401 Unauthorized: not authorized")
    assert "rejected_by_hardened_oauth_boundary" in by["c1"]["error"]["message"]
    assert by["c2"]["status"] == "completed" and "error" not in by["c2"]
    assert len(seen) == 2 and a._unsettled == {}


# Checks that a hosted search's own status settles it, and that a search the record never
# speaks of is failed at the end of the turn, never taken as one that ran.
def test_a_hosted_status_settles_it_and_silence_is_a_failure(tmp_path):
    a, rec, seen = _server(tmp_path)
    a._unsettled = {"ws1": _item("ws1"), "c9": _item("c9")}
    _add(rec, {"type": "web_search_call", "id": "ws1", "status": "failed"})
    a._settle("t1", wait=0.1, final=True)
    by = {i["id"]: i for i in seen}
    assert by["ws1"]["status"] == "failed" and "failed" in by["ws1"]["error"]["message"]
    assert by["c9"]["status"] == "failed"
    assert "recorded no outcome" in by["c9"]["error"]["message"]


# Checks that only this turn's lines are read, a half-written line is left for later, and a
# record outside the runtime's home is never kept.
def test_only_whole_new_lines_of_its_own_record_are_read(tmp_path):
    a, rec, seen = _server(tmp_path)
    a._unsettled = {"c1": _item("c1")}
    line = json.dumps({"type": "response_item", "payload": {
        "type": "function_call_output", "call_id": "c1", "output": []}})
    with open(rec, "a", encoding="utf-8") as fh:
        fh.write(line[:20])
    a._settle("t1")
    assert a._unsettled and not seen
    with open(rec, "a", encoding="utf-8") as fh:
        fh.write(line[20:] + "\n")
    a._settle("t1")
    assert seen and seen[0]["status"] == "completed"
    outside = tmp_path / "elsewhere.jsonl"
    outside.write_text("", encoding="utf-8")
    a._note_record({"id": "t2", "path": str(outside)})
    assert "t2" not in a._records
