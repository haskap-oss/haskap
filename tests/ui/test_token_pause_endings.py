# tests/ui/test_token_pause_endings.py
# Purpose: Checks that a run paused at a token limit ends in that limit's words
#   everywhere its ending is said.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run's ending sentence (pause_words.ending: Activity's entry and the activity
# feed), the outcome summary, the execution model's "stopped because" and the
# troubleshooting report name the token limit from the same checkpoint code, never the
# request-bound words ("an agent used all its requests", "Continue with N more
# requests"). A run whose agent really used its requests keeps the request-bound words.
# The runs are written by the harness's own writers (tests/ui/test_token_pause_words.py,
# tests/execution/test_request_bound.py).

from __future__ import annotations

import json

import pytest

from harness.subscription import token_enforcement
from harness.ui import execution, reader, token_pause
from harness.ui import run_troubleshooting as ts
from tests.ui.test_token_pause_words import _token_paused_run

REQUEST_WORDS = ("used all", "all its requests", "requests it was allowed", "more requests")


# Collects every place a finished run states its ending.
# Returns: a dict of the timeline outcome sentences ("said"), the activity-feed outcome
# entries ("feed"), the summary head ("head"), the execution model's stopped_because
# ("because") and the troubleshooting summary ("report").
def _endings(run_dir) -> dict:
    view = reader.live_view(run_dir)
    report = ts.build_run(run_dir)["summary"]
    return {
        "said": [o.get("said") for o in view["timeline"] if o.get("event") == "outcome"],
        "feed": [a["what"] for a in view["activity"] if a.get("event") == "ticket_outcome"],
        "head": (view.get("summary") or {}).get("head"),
        "because": execution.model(run_dir)["run"]["stopped_because"],
        "report": report,
    }


# For each token limit: Activity, the feed, the summary, "stopped because" and the
# troubleshooting report use the limit's words and none of REQUEST_WORDS.
@pytest.mark.parametrize("code", [token_enforcement.CONTEXT_CODE,
                                  token_enforcement.RUN_INPUT_CODE])
def test_a_token_pause_ends_in_the_token_limits_words(tmp_path, code):
    run = _token_paused_run(tmp_path, tmp_path / "runs", code)
    words = token_pause.LABEL[code].removeprefix("Paused: ")
    got = _endings(run.dir)
    assert got["said"] == ["The run paused with its work saved: " + words], got["said"]
    assert got["feed"] == ["the run paused with its work saved: " + words], got["feed"]
    assert got["head"] == words[:1].upper() + words[1:], got["head"]
    assert got["because"] == "Paused: " + words, got["because"]
    rep = got["report"]
    assert rep["headline"] == f"Paused with its work saved: {words}.", rep["headline"]
    assert (rep["status_label"], rep["meaning"]) == (token_pause.LABEL[code], token_pause.NEXT)
    assert rep["recovery"]["what_to_do"] == token_pause.NEXT, rep["recovery"]
    [bound] = [p for p in rep["what_failed"] if p["kind"] == "request_bound"]
    assert bound["label"] == words[:1].upper() + words[1:], bound
    assert {lim["title"] for lim in rep["limits"] if lim["kind"] == "request_bound"} \
        == {words[:1].upper() + words[1:]}, rep["limits"]
    # The technical glossary: the checkpoint's code means the token limit.
    assert [f["meaning"] for f in rep["technical"]["failures"] if f["code"] == code] == [words]
    said = json.dumps([rep["headline"], rep["status_label"], rep["meaning"], rep["recovery"],
                       rep["what_failed"], rep["limits"], got["said"], got["feed"], got["head"],
                       got["because"]]).lower()
    assert not [w for w in REQUEST_WORDS if w in said], said


# A run paused because an agent used its requests keeps the request-bound words and the
# "Continue with N more requests" recovery.
def test_a_run_whose_agent_used_its_requests_keeps_the_request_words(tmp_path, monkeypatch):
    from tests.execution.test_request_bound import _paused_run

    run, _, _ = _paused_run(tmp_path, monkeypatch)
    ph = reader.live_view(run.dir)["phase"]
    assert ph["label"] == "Paused: an agent used all its requests" and "token_limit" not in ph
    got = _endings(run.dir)
    assert got["said"] == ["The run paused with its work saved: an agent used all its requests"]
    assert got["head"] == "An agent used all its requests"
    assert got["because"] == "Paused: an agent used all its requests"
    rep = got["report"]
    assert rep["headline"].startswith("Paused with its work saved. ") and "used all" in \
        rep["headline"], rep["headline"]
    assert rep["status_label"] == "Paused: an agent used all its requests"
    assert "Continue with N more requests" in rep["recovery"]["what_to_do"]
    [bound] = [p for p in rep["what_failed"] if p["kind"] == "request_bound"]
    assert bound["label"].startswith("Used all "), bound
