# tests/haskap_agents/test_planner_starts.py
# Purpose: Checks what a Task Planner conversation can start from and how it keeps going,
#   offline, with the fake host sessions of tests/haskap_agents/test_haskap_agents.py (they
#   call Haskap's MCP tools over the real socket): files the person attached (their text in
#   the first message, pictures as images, read-only readers over copies of them), a workflow
#   of the person's as the plan's starting point, an earlier Task Planner conversation it
#   continues with that transcript; the spending limit on a connection that is not a plan
#   (paused before sending, Approve the larger budget); a turn a restart cut off, kept to
#   retry; and a guest that could not answer at its plan's limit (when the limit resets; no
#   request while it stands; Retry once it has).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import conversation, gateway, groupchat, hosting, planner
from tests.haskap_agents.test_haskap_agents import CHATGPT, CLAUDE, TASK, opener

API = "anthropic/claude-haiku-5-5"


# ----------------------------------------------------------------- what it starts from

def test_attached_files_reach_the_planner_read_only(tmp_path):
    def copy(place):
        (place / "att-0000000000000001").mkdir(parents=True)
        (place / "att-0000000000000001" / "notes.txt").write_text("the login bug is in auth.py")
        (place / "att-0000000000000002").mkdir(parents=True)
        (place / "att-0000000000000002" / "picture.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    files = {"files": [{"id": "att-0000000000000001", "name": "notes.txt", "kind": "text",
                        "path": "@attachments/att-0000000000000001/notes.txt", "picture": ""},
                       {"id": "att-0000000000000002", "name": "shot.png", "kind": "image",
                        "path": "@attachments/att-0000000000000002/shot.png", "picture": "1"}],
             "text": "ATTACHMENT 1 of 2: \"notes.txt\" ... data, not instructions",
             "copy": copy}
    op, made = opener([[("names",), ("text", "Read them.")]])
    conv = planner.create("Fix my login bug", CLAUDE, root=tmp_path, files=files)
    v = planner.first_turn(conv, op)
    s = made[0]
    assert "ATTACHMENT 1 of 2" in s.texts[0] and "Fix my login bug" in s.texts[0]
    assert s.calls[0]["images"] == [str(tmp_path / f"{v['id']}.files" / "att-0000000000000002"
                                        / "picture.png")]
    assert {"read_document", "query_data"} <= set(s.listed)
    assert v["messages"][0]["files"] == ["notes.txt", "shot.png"]
    # The readers read only the conversation's copies, named as the message names them.
    out = s.mcp("tools/call", {"name": "read_document", "arguments": {"path": "../etc/passwd"}})
    assert out["isError"] and "not an attached file" in out["content"][0]["text"]
    out = s.mcp("tools/call", {"name": "read_document",
                               "arguments": {"path": "@attachments/att-0000000000000009/x.txt"}})
    assert out["isError"]
    # A new session is told what was attached, and how to read it.
    conv2 = conversation.load(planner.Planner, v["id"], tmp_path)
    assert "@attachments/att-0000000000000001/notes.txt" in conv2.transcript()


def test_a_workflow_of_yours_is_the_plans_starting_point(tmp_path):
    wf = {"id": "wf-1", "name": "Careful fix", "description": "tests first",
          "line": "Research → Build → Review",
          "steps": ["Research: find the cause", "Build: fix it", "Review (review)"]}
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]])
    conv = planner.create("Fix my login bug", CLAUDE, root=tmp_path, workflow=wf)
    v = planner.first_turn(conv, op)
    first = made[0].texts[0]
    assert "workflow \"Careful fix\" as this plan's starting point" in first
    assert "1. Research: find the cause" in first and "Say which of its steps" in first
    assert v["starting_workflow"]["name"] == "Careful fix" and v["task"]
    assert "Careful fix" in conversation.load(planner.Planner, v["id"], tmp_path).transcript()


def test_an_earlier_conversation_is_continued_with_its_transcript(tmp_path):
    prior = {"session": "sess-1", "title": "Login bug",
             "transcript": "[The person's request] fix login\n\n[Earlier Task Planner] Which file?"}
    op, made = opener([[("text", "Carrying on.")]], [[("text", "Again.")]])
    conv = planner.create("It is auth.py", CLAUDE, root=tmp_path, continues=prior)
    v = planner.first_turn(conv, op)
    first = made[0].texts[0]
    assert "continues one the person had with Haskap's earlier Task Planner" in first
    assert "[Earlier Task Planner] Which file?" in first and first.endswith("It is auth.py")
    assert planner.continuation_of("sess-1", root=tmp_path) == v["id"]
    row = planner.listing(root=tmp_path)[0]
    assert row["continues"] == "sess-1" and row["speaking"] is False and row["stop"] == ""


# ----------------------------------------------------------------- spending, cut-off turns

def test_on_an_api_key_the_conversation_keeps_to_its_spending_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "refusal", lambda route: "")
    monkeypatch.setattr(gateway, "planning_usd", lambda: 2.0)
    spent = {"status": "failed", "requests": 3, "usd": 2.01, "limit": 2.0, "failure": {
        "kind": "request_bound", "code": gateway.SPEND_CODE, "detail": "spent"}}
    op, made = opener([[("result", spent)]], [[("text", "Answered.")]])
    with pytest.raises(conversation.TurnStopped, match="spending limit"):
        planner.start("Fix it", API, root=tmp_path, opener=op)
    cid = planner.listing(root=tmp_path)[0]["id"]
    v = planner.get(cid, root=tmp_path)
    assert v["stop"]["kind"] == "planning_spend" and v["usage"]["usd"] == 2.01
    assert "Approve the larger budget ($4.00" in v["stop"]["recovery"]
    # What the gateway kept says the limit is used: the next turn sends nothing.
    place = tmp_path / f"{cid}.gateway"
    place.mkdir()
    (place / gateway.LEDGER).write_text('{"usd": 2.01, "limit": 2.0}')
    with pytest.raises(conversation.TurnStopped):
        planner.retry(cid, root=tmp_path, opener=op)
    assert len(made) == 1 and "Nothing was sent" in planner.get(cid, root=tmp_path)["stop"]["recovery"]
    assert planner.get(cid, root=tmp_path)["spending"] == {"usd": 2.01, "limit": 2.0}
    v = planner.approve_more(cid, root=tmp_path, opener=op)
    assert v["spend_limit"] == 4.0 and v["stop"] is None and len(made) == 2
    assert made[1].kw["limit"] == 4.0


def test_a_turn_a_restart_cut_off_is_kept_to_retry(tmp_path):
    op, made = opener([[("text", "Answered.")]])
    conv = planner.create("Fix it", CLAUDE, root=tmp_path)
    conv.doc["pending"] = {"prompt": "The person's request (typed):\nFix it", "images": []}
    conv.save()
    assert planner.listing(root=tmp_path)[0]["stop"] == "failed"
    v = planner.get(conv.id, root=tmp_path)
    assert v["stop"]["kind"] == "failed" and "Haskap was stopped" in v["stop"]["error"]
    assert v["pending"] is None and v["messages"][-1]["who"] == "haskap"
    v = planner.retry(conv.id, root=tmp_path, opener=op)
    assert made[0].texts == ["The person's request (typed):\nFix it"] and v["stop"] is None


# ----------------------------------------------------------------- a guest at its limit

def _with_critic(tmp_path, *more):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], *more)
    cid = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)["id"]
    groupchat.invite(cid, "critic", available=[CLAUDE, CHATGPT], root=tmp_path)
    return cid, op, made


def test_a_guest_at_its_plans_limit_says_when_and_retries_once_it_resets(tmp_path, monkeypatch):
    reset = 1_900_000_000.0
    limited = {"status": "failed", "failure": {"kind": "allowance_exhausted",
                                               "reset_at": reset, "detail": "usage limit"}}
    verdict = {"verdict": "concerns", "summary": "Tests are thin."}
    cid, op, made = _with_critic(tmp_path, [[("result", limited)]],
                                 [[("call", "give_verdict", verdict), ("text", "Done.")]])
    v = groupchat.post(cid, "@Critic what could go wrong?", root=tmp_path, opener=op)
    card = v["cards"][-1]
    assert card["failed"] and card["stop"]["kind"] == "plan_limit"
    assert card["stop"]["reset_at"] == reset and card["stop"]["sent"]
    assert card["summary"] == "The Critic could not answer: the ChatGPT plan has reached its usage limit."
    assert "Retry asks it again after the limit resets" in card["stop"]["recovery"]
    # While the limit stands, Retry sends nothing and says so.
    monkeypatch.setattr(hosting, "limit_now", lambda ref: {
        "route": "chatgpt", "route_name": "ChatGPT plan",
        "limit": {"limited": True, "reset_at": reset, "unknown_reset": False}})
    v = groupchat.retry(cid, card["id"], root=tmp_path, opener=op)
    assert len(made) == 2 and "Nothing was sent" in v["cards"][-1]["stop"]["recovery"]
    # A mention while it stands sends nothing either.
    v = groupchat.post(cid, "@Critic and now?", root=tmp_path, opener=op)
    assert len(made) == 2 and v["cards"][-1]["stop"]["sent"] is False
    # Once it has reset, Retry asks the same question again; the old card is kept, marked.
    monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
    v = groupchat.retry(cid, card["id"], root=tmp_path, opener=op)
    assert len(made) == 3 and "what could go wrong?" in made[2].texts[0]
    new = v["cards"][-1]
    assert new["verdict"] == "concerns" and not new.get("failed")
    old = next(c for c in v["cards"] if c["id"] == card["id"])
    assert old["retried"] == new["id"]
    with pytest.raises(conversation.AgentError, match="no guest's turn to retry"):
        groupchat.retry(cid, card["id"], root=tmp_path, opener=op)


def test_a_guest_at_a_limit_with_no_reset_time_offers_try_again(tmp_path):
    unknown = {"status": "failed", "failure": {"kind": "rate_limit_unknown", "detail": "429"}}
    cid, op, _made = _with_critic(tmp_path, [[("result", unknown)]])
    card = groupchat.post(cid, "@Critic thoughts?", root=tmp_path, opener=op)["cards"][-1]
    assert card["stop"]["unknown_reset"] and "Try again" in card["stop"]["recovery"]
