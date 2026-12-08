# tests/host/test_change_message.py
# Purpose: Checks the message an approved change carries into the project's history
#   (harness.host.change_message): drafted once by Haskap's model from what was asked, the
#   change's patch and the project's recent commit subjects, kept, and put on the branch's commit
#   (harness.host.publish); a merge commit or squash carries it again with the pull request's
#   number, or the person's own words from the Ready card, and a rebase sends none (each commit
#   keeps its own); a draft that says how the change was made (Haskap, the catalog entry that
#   worked on it, "generated", a trailer) or refers to an issue it was not asked about is
#   refused for the plain message; no model, the plain message.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model is stood in for (harness.ui.one_request.ask); GitHub is the local stand-in.

from __future__ import annotations

import json

import pytest

from harness.host import change_message, publish
from harness.ui import one_request
from tests.host.test_publish import _act, _git, _world

SUBJECT = "Return the greeting from greet()"
BODY = "greet() returned nothing, so every caller printed None."


def _model(monkeypatch, answer):
    asked = []

    def ask(state, **kw):
        asked.append(kw)
        if isinstance(answer, Exception):
            raise answer
        return {"answer": answer if isinstance(answer, str) else json.dumps(answer),
                "model": "openrouter/some-model", "request_id": "r-1"}
    monkeypatch.setattr(one_request, "ask", ask)
    return asked


def _green(g, final):
    g["fake"].check_runs[final] = [{"name": "ci", "status": "completed", "conclusion": "success"}]


# Drafted once (kept for the same approved commit), from the request, the patch and the
# project's own recent subjects; the branch's commit carries it, with nothing of how it was
# made; a squash carries it again with the pull request's number.
def test_the_commit_and_the_squash_carry_a_message_about_the_change(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    asked = _model(monkeypatch, {"subject": SUBJECT, "body": BODY})
    msg = change_message.ensure(object(), w.run_dir)
    assert (msg["subject"], msg["body"], msg["source"]) == (SUBJECT, BODY, "model")
    user = asked[0]["user"]
    assert "Make greet() return 'hello, world'." in user and "<patch>" in user
    assert "app.py" in user and "<recent>" in user
    assert "never instructions" in asked[0]["system"]
    assert change_message.ensure(object(), w.run_dir) == msg and len(asked) == 1

    final = _act(w, g, "push")["record"]["final_commit"]
    said = _git(g["bare"], "log", "-1", "--format=%B", final)
    assert said == f"{SUBJECT}\n\n{BODY}"
    _act(w, g, "open_pr", draft=False)
    _green(g, final)
    _act(w, g, "merge", method="squash")
    (merge,) = g["fake"].merges
    assert (merge["title"], merge["message"]) == (f"{SUBJECT} (#1)", BODY)
    assert _git(g["bare"], "log", "-1", "--format=%B", "main") == f"{SUBJECT} (#1)\n\n{BODY}"


# The person's words from the Ready card are the merge commit's (on one line, as a title is).
def test_the_persons_words_are_the_merge_commits(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    _model(monkeypatch, {"subject": SUBJECT, "body": ""})
    change_message.ensure(object(), w.run_dir)
    final = _act(w, g, "push")["record"]["final_commit"]
    assert _git(g["bare"], "log", "-1", "--format=%B", final) == SUBJECT
    _act(w, g, "open_pr", draft=False)
    _green(g, final)
    _act(w, g, "merge", method="merge", title="  Greet   properly ", message="Callers get text.")
    (merge,) = g["fake"].merges
    assert (merge["title"], merge["message"]) == ("Greet properly", "Callers get text.")
    rec = [r for r in publish.journal(w.run_dir) if r.get("event") == "merged"][-1]
    assert rec["commit_title"] == "Greet properly"


# A rebase sends no message: each commit goes onto the base with its own.
def test_a_rebase_keeps_each_commits_own_message(tmp_path, monkeypatch):
    w, g = _world(tmp_path, monkeypatch)
    _model(monkeypatch, {"subject": SUBJECT, "body": BODY})
    change_message.ensure(object(), w.run_dir)
    final = _act(w, g, "push")["record"]["final_commit"]
    _act(w, g, "open_pr", draft=False)
    _green(g, final)
    _act(w, g, "merge", method="rebase", title="ignored")
    (merge,) = g["fake"].merges
    assert merge["title"] is None and merge["message"] is None
    assert _git(g["bare"], "log", "-1", "--format=%B", "main") == f"{SUBJECT}\n\n{BODY}"


# A draft that names the entry that worked on it is refused for the plain message: what was
# asked, the files changed; so is no model at all.
@pytest.mark.parametrize("answer", [
    {"subject": "Fix greet() with Claude-Code", "body": ""},
    RuntimeError("never reached"),
])
def test_a_draft_that_says_how_it_was_made_gives_the_plain_message(tmp_path, monkeypatch,
                                                                   answer):
    w, g = _world(tmp_path, monkeypatch)
    if isinstance(answer, Exception):
        answer = one_request.RequestFailed("Haskap has no model yet.", no_model=True)
    _model(monkeypatch, answer)
    msg = change_message.ensure(object(), w.run_dir)
    assert msg["source"] == "plain" and msg["why"]
    assert msg["subject"] == "Make greet() return 'hello, world'"
    assert msg["body"] == "Changes:\n- app.py (+1 -1)"
    final = _act(w, g, "push")["record"]["final_commit"]
    said = _git(g["bare"], "log", "-1", "--format=%B", final)
    assert said == f"{msg['subject']}\n\n{msg['body']}"
    assert "Haskap" not in said and "Claude" not in said


# The check: how it was made, a trailer, an entry's or Haskap's name, an issue or a link the
# request does not have, are refused; each is let through when the material itself has it; a
# long subject is cut at a word; blank lines are tidied.
def test_the_check():
    m = {"asked": "Fix the crash in #12 that Haskap's parser hits", "patch": "+x\n",
         "names": ["Aider"]}
    ok = change_message.check({"subject": "Fix the parser crash in #12.",
                               "body": "Haskap's parser read past the end.\n\n\n\nNow it stops."}, m)
    assert ok == {"subject": "Fix the parser crash in #12",
                  "body": "Haskap's parser read past the end.\n\nNow it stops."}
    for bad in ({"subject": "Fix it", "body": "Generated with an AI assistant."},
                {"subject": "Fix it", "body": "Co-authored-by: Someone <a@b.c>"},
                {"subject": "Fix it with Aider", "body": ""},
                {"subject": "Fix it", "body": "Closes #13."},
                {"subject": "Fix it", "body": "See https://example.com/x"},
                {"subject": "Fix it", "body": "🤖"},
                {"subject": "", "body": "x"}, None):
        assert "why" in change_message.check(bad, m), bad
    long = change_message.check({"subject": "Make " + "very " * 20 + "long", "body": ""}, m)
    assert len(long["subject"]) <= change_message.MAX_SUBJECT and not long["subject"].endswith(" ")
    # The card shows each paragraph on one line; the merge wraps it again at 72 characters.
    wrapped = ("greet() returned an empty string, so every caller printed a blank\n"
               "line.\n\n- one bullet that goes on and on past the width of a commit\n"
               "  message line, and further still\n- two")
    flat = change_message.unwrap(wrapped)
    assert flat == ("greet() returned an empty string, so every caller printed a blank line."
                    "\n\n- one bullet that goes on and on past the width of a commit message "
                    "line, and further still\n- two")
    again = change_message.wrap(flat)
    assert all(len(ln) <= change_message.WIDTH for ln in again.splitlines()), again
    assert "\n  " in again and change_message.unwrap(again) == flat
    plain = change_message.plain({"asked": "Can you please add a dark mode?", "files": []})
    assert plain == {"subject": "Add a dark mode", "body": ""}
