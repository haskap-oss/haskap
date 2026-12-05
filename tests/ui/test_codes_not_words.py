# tests/ui/test_codes_not_words.py
# Purpose: Checks that the page tells the server's answers apart by codes, not by matching their
#   English words, so the words can change (or be translated) without the page misreading them.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Checked here: a harness turn of a Task Planner conversation keeps its kind
# (harness.decide.spec_session.turn_kind), and one saved before kinds were kept is still read
# by its opening words; leaving a call that is already over says kind "no_call"; an attachment
# that is already gone is NoSuchAttachment; a connection's web search says whether it searches
# at all; and the page has none of the English matches these replaced.

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from harness.decide import spec_session

ROOT = Path(__file__).resolve().parents[2]


# A harness turn's kind is saved with it and read back; a turn saved before kinds were kept is
# read by its opening words; the person's and Haskap's turns have none.
def test_a_harness_turn_keeps_its_kind_and_an_older_one_is_read_by_its_words(tmp_path):
    s = spec_session.Session(session_id="planner-0123456789abcdef", objective="x")
    spec_session.append(s, "human", "Make it faster.", request_id="r1")
    spec_session.append(s, "system", spec_session.VALIDATION_FEEDBACK + "\n- no tests",
                        kind="validation")
    spec_session.append(s, "system", spec_session.CHANGE_REQUESTED + " Revise it.", kind="change")
    spec_session.append(s, "spec", "Here is the task.")
    assert [spec_session.turn_kind(t) for t in s.turns] == ["", "validation", "change", ""]
    assert [t.to_json().get("kind") for t in s.turns] == [None, "validation", "change", None]
    # Read back from its saved form.
    back = [spec_session.Turn(**{k: v for k, v in t.to_json().items()
                                 if k in ("who", "text", "ts", "id", "kind")}) for t in s.turns]
    assert [spec_session.turn_kind(t) for t in back] == ["", "validation", "change", ""]
    # Saved before kinds were kept: by its opening words.
    old = [spec_session.Turn(who="system", text=spec_session.VALIDATION_FEEDBACK + "\n- x"),
           spec_session.Turn(who="system", text=spec_session.CHANGE_REQUESTED + " y"),
           spec_session.Turn(who="system", text=spec_session.CHANGES_REQUESTED + " z"),
           spec_session.Turn(who="system", text="The person chose to leave a.pdf p. 2 out."),
           spec_session.Turn(who="human", text=spec_session.CHANGE_REQUESTED)]
    assert [spec_session.turn_kind(t) for t in old] == [
        "validation", "change", "candidate_changes", "", ""]
    # A kind given wins over the words.
    assert spec_session.turn_kind(spec_session.Turn(who="system", text="Anything at all.",
                                                    kind="validation")) == "validation"


# Leaving a call that is already over: the answer says so by kind, which the page leaves unsaid.
def test_leaving_a_call_that_is_over_says_no_call():
    from harness.voice import call_route

    body = json.dumps({"op": "leave", "c": "planner-0123456789abcdef"}).encode()
    status, out = call_route.post("/api/voice/call", len(body), io.BytesIO(body))
    assert status == 404 and out["kind"] == "no_call" and out["call"] is None


# An attachment that is not there (an unknown or malformed id) is NoSuchAttachment, still an
# AttachmentError; one sent with a message stays a plain AttachmentError.
def test_an_attachment_already_gone_is_told_apart_by_its_class(tmp_path):
    from harness.documents import attachments

    for att in ("att-0123456789abcdef", "not-an-id"):
        with pytest.raises(attachments.NoSuchAttachment):
            attachments.discard(tmp_path, att)
    assert issubclass(attachments.NoSuchAttachment, attachments.AttachmentError)
    d = attachments.root_of(tmp_path) / "att-00000000000000aa"
    d.mkdir(parents=True)
    (d / "record.json").write_text(json.dumps({"session_id": "planner-0123456789abcdef"}))
    with pytest.raises(attachments.AttachmentError) as err:
        attachments.discard(tmp_path, "att-00000000000000aa")
    assert not isinstance(err.value, attachments.NoSuchAttachment)


# A connection's web search says whether it searches at all ("searches"), the flag the page reads
# where it once matched "No web search".
def test_a_connections_web_search_says_whether_it_searches(monkeypatch, tmp_path):
    from harness.research import routes
    from harness.ui import search_view
    from tests.support import team_world as tw

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    rts = tw.routes(monkeypatch, connected=("claude-code", "kimi-code", "kimi", "openai"))
    seen = set()
    for conn in rts:
        c = search_view.card(conn, rts)
        has_tool = bool(routes.route_for(conn, rts).tool)
        assert c["searches"] is has_tool
        assert c["line"].startswith("No web search") is (not has_tool)
        seen.add(has_tool)
    assert True in seen


# The page reads these answers by their codes; none of the English matches they replaced is
# left, so a change of words cannot change what the page does.
def test_the_page_matches_no_server_sentence_these_codes_replaced():
    page = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8") + "".join(
        p.read_text(encoding="utf-8") for p in sorted((ROOT / "harness/ui/page").glob("*.js")))
    for words in (r"/\^No web search/", r"/\^Not connected/", r"no such attachment",
                  r"isn.t installed/", r"That ticket did not pass validation",
                  r"startsWith\('CHANGE REQUESTED", r"/no call/", r"/\^the server sent/",
                  r"indexOf\('Agents and workflows'\)"):
        assert not re.search(words, page), words
