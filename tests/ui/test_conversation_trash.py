# tests/ui/test_conversation_trash.py
# Purpose: Checks conversation deletion through the real UI server: Trash, Undo and restore,
#   permanent deletion only from Trash and only when confirmed, what it removes and keeps,
#   the protections, the "Don't ask me again" preference, the 30-day retention and automatic
#   cleanup of inactive conversations (thresholds, pins, preview, activity, restart, time zones),
#   and that permanent deletion drops the conversation from the project context.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The world is tests/support/github_world.py's (the real UI server over a finished run awaiting
# approval, GitHub stood in, signed in). Conversations are synthetic session files written with
# harness.decide.spec_session; runs are audit logs written by the real writers
# (tests/support/audit_fixture.py). Times are moved with the `now` the cleanup functions take
# (a fake clock), never by waiting. No model is asked anything and nothing reaches GitHub
# except where a test publishes on the stand-in on purpose.

from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest

from harness.decide import conversation_trash as ct
from harness.decide import conversations as conv
from harness.decide import spec_session
from harness.github import auth
from harness.github.record import journal_entries, read_publication
from harness.record import events
from harness.ui import conversation_care as care
from tests.support import audit_fixture as af
from tests.support.github_world import (
    TOKEN,
    approve_body,
    get,
    post,
    publish_cmd,
    viewer_of,
)

DAY = timedelta(days=1)


# Saves a synthetic conversation with one message from the person and one answer.
# Returns: its session id.
def _conversation(ui, objective="Add a word counter to the text tools.", run_ids=(), **kw):
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective=objective,
                             run_ids=list(run_ids), **kw)
    spec_session.append(s, "human", objective, request_id="r-" + s.session_id)
    spec_session.append(s, "spec", "Which file?")
    spec_session.save(s, ui["state"].tickets_root)
    return s.session_id


# Writes a finished run of conversation sid (its audit log names the session) with status.
# Returns: the run directory.
def _run(ui, run_id, sid, status="no_change_needed", end=True):
    d = ui["world"]["run_dir"].parent / run_id
    recs = [af.run_start(objective="count words"),
            events.SpecSessionLinked(ticket_path="", session_id=sid, file="spec_session.jsonl"),
            af.outcome(status)]
    if end:
        recs.append(af.run_end())
    af.write(d, *recs)
    # The run's own copy of the transcript, as harness.decide.spec_session.copy_into_run makes it.
    (d / "spec_session.jsonl").write_text(
        spec_session.path_for(ui["state"].tickets_root, sid).read_text())
    return d


# The store record of conversation sid.
def _rec(ui, sid):
    return conv.get(ui["state"].tickets_root, sid)


# The journal's (event, id, by) lines.
def _journal(ui):
    return [(r["event"], r["id"], r["by"]) for r in ct.journal(ui["state"].tickets_root)]


# Moving to Trash leaves everything on disk and only hides the conversation and its runs;
# Undo (restore) brings it back to its project; permanent deletion asks for confirmation,
# works only from Trash, removes the transcript, its reply drafts and attachments and the
# store record, and keeps its runs (still readable), its request ledger and a journal line.
def test_trash_restore_and_permanent_deletion_remove_only_the_conversation(ui):
    root = ui["state"].tickets_root
    sid = _conversation(ui)
    other = _conversation(ui, "Keep this one.")
    run_dir = _run(ui, "run-20261019-wc01", sid)
    att = spec_session.sessions_root(root).parent / "attachments" / "att-00000000000000aa"
    att.mkdir(parents=True)
    (att / "record.json").write_text(json.dumps({"id": att.name, "session_id": sid}))
    other_att = att.parent / "att-00000000000000bb"
    other_att.mkdir()
    (other_att / "record.json").write_text(json.dumps({"id": other_att.name, "session_id": other}))
    streams = spec_session.sessions_root(root) / "streams" / sid
    streams.mkdir(parents=True)
    (streams / "t.jsonl").write_text("{}\n")
    ledger = spec_session.sessions_root(root) / "requests" / sid
    ledger.mkdir(parents=True)
    (ledger / "request_ledger.jsonl").write_text("{}\n")
    project = conv.create_project(root, "Text tools")
    conv.set_project(root, sid, project["id"])
    conv.relate(root, other, relation="clarification", of_kind="run", of_id="run-20261019-wc01",
                origin=sid)

    code, r = post(ui, f"/api/session/{sid}/trash", {})
    assert code == 200 and r["trashed"] and r["purge_at"], r
    assert _rec(ui, sid)["trashed_at"] == r["trashed_at"]
    assert spec_session.path_for(root, sid).is_file(), "Trash removes nothing"
    assert sid in ct.hidden_sessions(root) and other not in ct.hidden_sessions(root)
    [item] = get(ui, "/api/trash")["items"]
    assert item["id"] == sid and item["days_left"] == 30 and item["by"] == "you"
    assert item["title"] == "Add a word counter to the text tools" and item["project_name"] == "Text tools"
    # Nothing more happens in a conversation in Trash.
    code, r = post(ui, f"/api/session/{sid}/turn", {"text": "More", "request_id": "r-2"})
    assert code == 409 and r["kind"] == "trashed" and "Restore it" in r["error"]
    code, r = post(ui, f"/api/conversation/{sid}/rename", {"title": "x"})
    assert code == 409 and r["kind"] == "trashed"
    code, r = post(ui, "/api/run/run-20261019-wc01/git/request-changes",
                   {"feedback": "Add a test.", "request_id": "rc-t"})
    assert code == 409 and r["kind"] == "trashed" and "Restore it" in r["error"]
    # Moving it again changes nothing.
    code, again = post(ui, f"/api/session/{sid}/trash", {})
    assert code == 200 and again["already"] and again["trashed_at"] == _rec(ui, sid)["trashed_at"]

    # Undo: back in its project.
    code, r = post(ui, f"/api/session/{sid}/restore", {})
    assert code == 200 and r["restored"] and not r["already"]
    rec = _rec(ui, sid)
    assert rec["trashed_at"] == "" and rec["project_id"] == project["id"] and rec["last_activity"]
    assert get(ui, "/api/trash")["items"] == []

    # Permanent deletion: only from Trash, only confirmed.
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 409 and "Move it to Trash first" in r["error"]
    post(ui, f"/api/session/{sid}/trash", {})
    for body in ({}, {"confirm": "yes"}, {"confirm": 1}):
        code, r = post(ui, f"/api/session/{sid}/purge", body)
        assert code == 400 and r["kind"] == "input", body
    assert spec_session.path_for(root, sid).is_file()
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 200 and r["deleted"] and r["kept_runs"] == ["run-20261019-wc01"], r
    assert r["removed"] == {"session": True, "streams": True, "attachments": [att.name]}
    assert not spec_session.path_for(root, sid).exists() and not att.exists()
    assert not streams.exists()
    # Kept: the other conversation and its attachment and its relation, the run and its copy of
    # the transcript, the request ledger.
    assert spec_session.path_for(root, other).is_file() and other_att.is_dir()
    assert any(x["of"]["id"] == "run-20261019-wc01" for x in _rec(ui, other)["relations"])
    assert (run_dir / "audit.jsonl").is_file() and (run_dir / "spec_session.jsonl").is_file()
    assert (ledger / "request_ledger.jsonl").is_file()
    assert get(ui, "/api/run/run-20261019-wc01")["run_id"] == "run-20261019-wc01"
    assert sid not in conv.read_all(root)["conversations"]
    assert sid in ct.hidden_sessions(root), "its runs stay out of the list"
    listed = get(ui, "/api/conversations")
    assert sid in listed["hidden_sessions"]
    assert "run-20261019-wc01" not in [c["id"] for c in listed["conversations"]], \
        "a run of a deleted conversation does not come back as a conversation of its own"
    assert _journal(ui) == [("trashed", sid, "you"), ("restored", sid, "you"),
                            ("trashed", sid, "you"), ("deleted", sid, "you")]
    code, r = post(ui, f"/api/session/{sid}/restore", {})
    assert code == 404 and "deleted permanently" in r["error"]
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 200 and r["already"]


# Permanent deletion drops the conversation from the project context at once: its rows in the
# derived index (its session and the run it owned) and the person's knowledge overrides of them
# go, another conversation's stay, and a later index pass never brings them back although the
# run folder stays on disk.
def test_permanent_deletion_forgets_the_project_context(ui):
    from harness.context import project_index
    from harness.decide import project_knowledge

    root = ui["state"].tickets_root
    roots = ui["state"].roots
    sid = _conversation(ui, "Export the word counts as CSV with a header row.")
    keep = _conversation(ui, "Keep this export conversation.")
    run_dir = _run(ui, "run-20261019-pc01", sid)
    ix = project_index.Index.open(root)
    ix.scan(root, roots, budget_s=60)
    assert ix.items_of({sid}) and ix.runs_of(sid) == ["run-20261019-pc01"]
    key = ix.items_of({sid})[0]["key"]
    run_key = next(it["key"] for it in ix.items_of({sid}) if it["run_id"])
    other_key = ix.items_of({keep})[0]["key"]
    for k, action in ((key, "exclude"), (run_key, "outdated"), (other_key, "remove")):
        project_knowledge.set_override(root, k, action)
    post(ui, f"/api/session/{sid}/trash", {})
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 200 and r["deleted"], r
    assert ix.items_of({sid}) == [] and ix.runs_of(sid) == []
    assert set(project_knowledge.read(root)["overrides"]) == {other_key}
    ix.scan(root, roots, budget_s=60)
    reopened = project_index.Index.open(root)
    reopened.scan(root, roots, budget_s=60)
    for index in (ix, reopened):
        assert index.items_of({sid, "run-20261019-pc01"}) == []
        assert all(not it["run_id"] for it in index.items_of({keep}))
        assert index.item(run_key) is None and index.item(key) is None
    assert (run_dir / "audit.jsonl").is_file()
    ix.close()
    reopened.close()


# "Don't ask me again" is saved for the owner with the deletion, read back by a new server on
# the same records, and Settings turns asking back on; values that are not true or false are
# refused.
def test_dont_ask_again_is_saved_and_reversible(ui):
    root = ui["state"].tickets_root
    assert get(ui, "/api/conversation-settings")["ask_before_delete"] is True
    sid = _conversation(ui)
    code, _r = post(ui, f"/api/session/{sid}/trash", {"dont_ask": True})
    assert code == 200
    assert get(ui, "/api/conversation-settings")["ask_before_delete"] is False
    assert json.loads(conv.store_path(root).read_text())["settings"]["ask_before_delete"] is False
    # A new server on the same records reads the same preference.
    from harness.ui import server

    fresh = server.UIState(ui["config"], ui["state"].config_path, root)
    assert care.settings(fresh)["ask_before_delete"] is False
    code, r = post(ui, "/api/conversation-settings", {"ask_before_delete": "no"})
    assert code == 400 and r["kind"] == "input"
    code, r = post(ui, "/api/conversation-settings", {"ask_before_delete": True})
    assert code == 200 and r["ask_before_delete"] is True
    assert care.settings(fresh)["ask_before_delete"] is True


# Each kind of unfinished work blocks Trash and permanent deletion with its state and what to
# do; nothing is approved, published, cancelled or changed by the attempt.
@pytest.mark.parametrize("kind", ["publishing", "paused", "turn_running", "clarification",
                                  "revision"])
def test_unfinished_work_blocks_trash_and_deletion(ui, kind, monkeypatch):
    st, root, w = ui["state"], ui["state"].tickets_root, ui["world"]
    sid = _conversation(ui, run_ids=["run-1"] if kind in ("publishing", "revision") else [])
    if kind == "publishing":
        from harness.github import stages

        auth.save_token(TOKEN)
        stages.authorize(w["run_dir"], approve_body(ui, "run-1", w["tip"]), where=w["where"],
                         git_base=w["git_base"], viewer=viewer_of(ui["fake"]))
    elif kind == "paused":
        _run(ui, "run-20261019-pz01", sid, status="paused_by_owner")
    elif kind == "turn_running":
        s = spec_session.load(root, sid)
        spec_session.begin_operation(s, op_id="op-1", request_id="r-9", kind="reply")
        spec_session.save(s, root)
        monkeypatch.setattr(st, "turn_running_here", lambda _sid: True)
    elif kind == "clarification":
        s = spec_session.load(root, sid)
        s.clarification = {"run_id": "run-1", "state": "open"}
        spec_session.save(s, root)
    elif kind == "revision":
        from harness.github import publish as pub
        from tests.ui.test_request_changes_ui import _revisions

        _revisions(ui, phase="planning")
        c = pub.candidate_of(w["run_dir"], w["where"])
        d = pub.candidate_diff(c)
        code, r = post(ui, "/api/run/run-1/git/request-changes",
                       {"candidate_id": c.candidate_id, "candidate_commit": d["tip"],
                        "candidate_tree": d["tree"], "request_id": "rc-1",
                        "feedback": "Add a test for an empty list."})
        assert code == 200 and r["ok"], r
    records_before = read_publication("run-1")
    calls_before = list(ui["fake"].calls)

    code, r = post(ui, f"/api/session/{sid}/trash", {"dont_ask": True})
    assert code == 409 and r["kind"] == "blocked", r
    assert kind in [b["state"] for b in r["blockers"]], r["blockers"]
    assert r["blockers"][0]["todo"] and r["error"].startswith("This conversation cannot be deleted now.")
    assert _rec(ui, sid)["trashed_at"] == ""
    assert get(ui, "/api/conversation-settings")["ask_before_delete"] is True, \
        "a refused deletion saves no preference"
    # Already in Trash (moved before the work started): still not deleted, by you or by retention.
    conv.update(root, sid, trashed_at=ct.stamp(ct.now_utc() - 40 * DAY))
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 409 and r["kind"] == "blocked"
    out = care.sweep(st)
    assert out["kept"] == [sid] and out["deleted"] == []
    assert spec_session.path_for(root, sid).is_file()
    # Automatic cleanup never takes it either.
    conv.update(root, sid, trashed_at="")
    assert care.eligible(st, 1, ct.now_utc() + 400 * DAY) == []
    assert read_publication("run-1") == records_before, "nothing was decided or published"
    assert ui["fake"].calls == calls_before


# A change that waits for an approval decision does not stop a person's deletion: the answer
# names it as left unapproved, nothing is decided or published, the run and its candidate stay
# readable, and the retention deletes it from Trash. Automatic cleanup never takes it.
def test_a_change_waiting_for_approval_does_not_stop_a_manual_deletion(ui):
    st, root = ui["state"], ui["state"].tickets_root
    sid = _conversation(ui, run_ids=["run-1"])
    records_before, calls_before = read_publication("run-1"), list(ui["fake"].calls)
    assert [b["state"] for b in care.blockers_of(st, sid, spec_session.load(root, sid),
                                                 care.run_rows(st))] == ["approval"]
    # Automatic cleanup leaves it, however old.
    post(ui, "/api/conversation-settings", {"auto_cleanup": True, "auto_cleanup_days": 1})
    assert care.eligible(st, 1, ct.now_utc() + 400 * DAY) == []
    assert care.sweep(st, now=ct.now_utc() + 400 * DAY)["trashed"] == []
    assert _rec(ui, sid)["trashed_at"] == ""
    # A person deletes it: moved, and the answer says the change was left unapproved.
    code, r = post(ui, f"/api/session/{sid}/trash", {})
    assert code == 200 and r["trashed"] and r["unapproved"] == ["run-1"], r
    code, r = post(ui, f"/api/session/{sid}/restore", {})
    assert code == 200 and r["restored"]
    t0 = ct.now_utc()
    assert care.trash(st, sid, now=t0)[0] == 200
    assert care.sweep(st, now=t0 + 30 * DAY)["deleted"] == [sid], "retention deletes it from Trash"
    assert not spec_session.path_for(root, sid).exists()
    assert read_publication("run-1") == records_before and ui["fake"].calls == calls_before
    live = get(ui, "/api/run/run-1/live")
    assert live["phase"]["action"] == "approve", "the run and its candidate stay as they were"


# A person's permanent deletion from Trash is not stopped by a change waiting for approval.
def test_permanent_deletion_with_a_change_waiting_for_approval(ui):
    root = ui["state"].tickets_root
    sid = _conversation(ui, run_ids=["run-1"])
    assert post(ui, f"/api/session/{sid}/trash", {})[0] == 200
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 200 and r["deleted"] and r["unapproved"] == ["run-1"] and r["kept_runs"] == ["run-1"]
    assert not spec_session.path_for(root, sid).exists()
    assert get(ui, "/api/run/run-1")["run_id"] == "run-1"


# A conversation whose change was published can be deleted; its run, publication record and
# Git journal stay readable afterwards.
def test_runs_and_git_journals_stay_readable_after_deletion(ui, capsys):
    root = ui["state"].tickets_root
    sid = _conversation(ui, run_ids=["run-1"])
    auth.save_token(TOKEN)
    assert publish_cmd("run-1", ui["world"]["tip"], ui) == 0, capsys.readouterr().err
    before = read_publication("run-1")
    assert "pr_opened" in [r.get("event") for r in before], before
    status_before = get(ui, "/api/run/run-1/git/status?live=0")
    assert post(ui, f"/api/session/{sid}/trash", {})[0] == 200
    code, r = post(ui, f"/api/session/{sid}/purge", {"confirm": True})
    assert code == 200 and "run-1" in r["kept_runs"]
    assert read_publication("run-1") == before
    assert journal_entries(read_publication("run-1")) == journal_entries(before)
    status_after = get(ui, "/api/run/run-1/git/status?live=0")
    assert status_after["git_state"] == status_before["git_state"] == "draft_pr_opened"
    assert status_after["activity"] == status_before["activity"]
    assert get(ui, "/api/run/run-1")["run_id"] == "run-1"
    assert not spec_session.path_for(root, sid).exists()


# Retention: a conversation is deleted permanently 30 days after it went to Trash, not a
# second earlier, by the periodic sweep; the journal says retention did it.
def test_trash_is_emptied_after_thirty_days(ui):
    st, root = ui["state"], ui["state"].tickets_root
    sid = _conversation(ui)
    t0 = ct.now_utc()
    assert care.trash(st, sid, now=t0)[0] == 200
    assert care.sweep(st, now=t0 + 30 * DAY - timedelta(seconds=1))["deleted"] == []
    assert spec_session.path_for(root, sid).is_file()
    assert care.sweep(st, now=t0 + 30 * DAY)["deleted"] == [sid]
    assert not spec_session.path_for(root, sid).exists()
    assert _journal(ui)[-1] == ("deleted", sid, "retention")


# The number of days: whole numbers from 1 to 3650 only, refused with words otherwise.
@pytest.mark.parametrize("bad,words", [(0, "at least 1"), (-5, "at least 1"),
                                       (3651, "at most 3650"), (1.5, "whole number"),
                                       ("abc", "whole number"), (True, "whole number"),
                                       (None, "whole number"), ("", "whole number")])
def test_invalid_cleanup_days_are_refused(ui, bad, words):
    code, r = post(ui, "/api/conversation-settings", {"auto_cleanup": True, "auto_cleanup_days": bad})
    assert code == 400 and words in r["error"], r
    assert get(ui, "/api/conversation-settings")["auto_cleanup"] is False
    code, r = get_status(ui, f"/api/conversation-settings/preview?days={bad}")
    assert code == 400 and words in r["error"]


# GETs path and returns (status, body), for error statuses too.
def get_status(ui, path):
    import urllib.error

    try:
        return 200, get(ui, path)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# Thresholds, pins, the preview and what counts as activity: a conversation is moved only after
# days x 24 hours without meaningful activity; a pinned one never; a recent message, run end,
# decision or explicit action keeps it; reading it, the list and the preview keep nothing; the
# preview counts exactly what the sweep then moves.
def test_cleanup_thresholds_pins_activity_and_preview(ui):
    st, root = ui["state"], ui["state"].tickets_root
    t0 = ct.now_utc()
    idle = _conversation(ui, "Idle one.")
    pinned = _conversation(ui, "Pinned one.")
    talked = _conversation(ui, "Talked to later.")
    ran = _conversation(ui, "Ran later.")
    assert post(ui, f"/api/session/{pinned}/pin", {"pinned": True}) == (200, {"id": pinned, "pinned": True})
    assert post(ui, f"/api/session/{pinned}/pin", {"pinned": "yes"})[0] == 400
    # Later activity, written as it really is: a message, a run that ended.
    s = spec_session.load(root, talked)
    s.turns[-1].ts = (t0 + 20 * DAY).isoformat()
    spec_session.save(s, root)
    later = _run(ui, "run-20261019-rn01", ran)
    log = later / "audit.jsonl"
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    lines[-1]["ts"] = (t0 + 20 * DAY).isoformat()
    log.write_text("".join(json.dumps(x) + "\n" for x in lines))

    # Reads and polling change nothing: no activity is recorded, no session file is written.
    files = {p: p.read_bytes() for p in spec_session.sessions_root(root).glob("*.jsonl")}
    for _poll in range(2):
        for path in ("/api/sessions", "/api/conversations", f"/api/session/{idle}", "/api/trash",
                     "/api/conversation-settings", "/api/conversation-settings/preview?days=7",
                     "/api/runs", f"/api/session/{idle}/verification"):
            get_status(ui, path)
    assert {c: r["last_activity"] for c, r in conv.read_all(root)["conversations"].items()
            if r["last_activity"]} == {pinned: _rec(ui, pinned)["last_activity"]}
    assert {p: p.read_bytes() for p in files} == files

    assert care.eligible(st, 30, t0 + 30 * DAY - timedelta(seconds=5)) == []
    at30 = t0 + 30 * DAY + timedelta(seconds=5)
    assert sorted(care.eligible(st, 30, at30)) == [idle]
    assert sorted(care.eligible(st, 30, t0 + 51 * DAY)) == sorted([idle, talked, ran])
    assert care.eligible(st, 7, t0 + 8 * DAY) == [idle]
    assert sorted(care.eligible(st, 7, t0 + 28 * DAY)) == sorted([idle, talked, ran])
    # An explicit action is activity: the conversation's own control.
    post(ui, f"/api/session/{idle}/test-command", {"command": "pytest -q"})
    touched = ct.utc(_rec(ui, idle)["last_activity"])
    assert touched >= t0.replace(microsecond=0)
    assert idle not in care.eligible(st, 30, touched + 30 * DAY - timedelta(seconds=1))
    # (The stamp is whole seconds; every earlier activity is at most 1 s after it.)
    assert idle in care.eligible(st, 30, touched + 30 * DAY + timedelta(seconds=1))

    # The preview says what the sweep will do; enabling saves it, and the sweep moves exactly those.
    code, p = get_status(ui, "/api/conversation-settings/preview?days=7")
    assert code == 200 and p["count"] == 0 and p["words"] == "No conversations would be moved to Trash."
    assert care.preview(st, 7, now=t0 + 70 * DAY)[1] == {
        "days": 7, "count": 3, "words": "3 conversations would be moved to Trash."}
    code, saved = post(ui, "/api/conversation-settings", {"auto_cleanup": True, "auto_cleanup_days": "7"})
    assert code == 200 and saved["auto_cleanup"] is True and saved["auto_cleanup_days"] == 7
    out = care.sweep(st, now=t0 + 70 * DAY)
    assert sorted(out["trashed"]) == sorted([idle, talked, ran])
    assert _rec(ui, pinned)["trashed_at"] == "" and _rec(ui, idle)["trashed_at"]
    assert ("trashed", idle, "automatic cleanup") in _journal(ui)
    # Restored: its activity is now, so the next sweep leaves it.
    assert care.restore(st, idle, now=t0 + 70 * DAY)[0] == 200
    assert idle not in care.sweep(st, now=t0 + 71 * DAY)["trashed"]
    # Turned off: nothing more is moved.
    post(ui, "/api/conversation-settings", {"auto_cleanup": False})
    assert care.sweep(st, now=t0 + 400 * DAY)["trashed"] == []


# The settings and Trash survive a restart, and the new server's startup sweep moves the
# inactive conversations by itself, without the page.
def test_cleanup_runs_at_startup_without_the_page(ui, monkeypatch):
    from harness.ui import server

    root = ui["state"].tickets_root
    sid = _conversation(ui, "Old work.")
    post(ui, "/api/conversation-settings", {"auto_cleanup": True, "auto_cleanup_days": 60})
    # This server's own sweeper stopped: only the new server's startup sweep may act below.
    ui["state"].conversation_sweeper.stop(wait=30)
    later = ct.now_utc() + 61 * DAY
    monkeypatch.setattr(ct, "now_utc", lambda: later)
    srv = server.serve(config=ui["config"], config_path=ui["state"].config_path,
                       tickets_root=root, port=0)
    try:
        sweeper = srv.RequestHandlerClass.state.conversation_sweeper
        deadline = time.time() + 30
        while sweeper.last is None and time.time() < deadline:
            time.sleep(0.05)
        assert sweeper.last == {"deleted": [], "trashed": [sid], "kept": []}
    finally:
        # Never served (serve_forever was not started): closing it stops its sweeper.
        srv.server_close()
    assert _rec(ui, sid)["trashed_at"] == ct.stamp(later)
    assert care.settings(ui["state"])["auto_cleanup_days"] == 60


# Inactivity is elapsed UTC time: the same answer in any local time zone, across a daylight
# saving change, for times written with an offset or without one.
@pytest.mark.parametrize("zone", ["America/New_York", "Europe/Berlin", "Asia/Kolkata", "UTC"])
def test_inactivity_is_counted_in_utc_across_a_dst_change(zone, monkeypatch):
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        # 2026-11-01: New York leaves daylight saving time inside this window; Berlin left it
        # on 2026-10-25.
        last = ct.last_activity(None, "2026-10-20T12:00:00Z", [{"started": "2026-10-20T07:59:59-04:00"}],
                                ["2026-10-20T13:59:00+02:00"])
        assert last == ct.utc("2026-10-20T12:00:00Z")
        boundary = ct.utc("2026-11-19T12:00:00Z")
        assert not ct.inactive_for(last, 30, boundary - timedelta(seconds=1))
        assert ct.inactive_for(last, 30, boundary)
        assert ct.utc("2026-11-19T07:00:00-05:00") == boundary
        assert ct.retention_over("2026-10-20T12:00:00Z", boundary)
        assert not ct.retention_over("2026-10-20T12:00:00Z", boundary - timedelta(seconds=1))
        assert ct.stamp(ct.utc("2026-10-20 08:00:00")) == "2026-10-20T08:00:00Z"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


# The blockers' rules on the run list's rows: a run resumed later and a published change no
# longer block; a candidate offered for approval does; a revision that ended does not.
def test_blocker_rules_on_rows():
    approval = {"run_id": "a", "phase": {"phase": "awaiting", "action": "approve"},
                "publication": {"state": "none", "approval": {"state": "awaiting_approval"}}}
    published = {"run_id": "b", "phase": {"phase": "awaiting", "action": "approve"},
                 "publication": {"state": "pushed", "approval": {"state": "published"}}}
    paused = {"run_id": "c", "phase": {"phase": "blocked", "paused": True}, "publication": {}}
    resumed = {"run_id": "d", "resumed_from": "c", "phase": {"phase": "finished"}, "publication": {}}
    ended_rev = {"run_id": "e", "phase": {"phase": "finished"}, "publication": {
        "approval": {"state": "changes_requested", "revision": {"phase": "failed"}}}}
    waiting_rev = {"run_id": "f", "phase": {"phase": "finished"}, "publication": {
        "approval": {"state": "changes_requested", "revision": {"phase": "clarifying"}}}}
    running = {"run_id": "g", "live": True, "phase": {"phase": "working"}, "publication": {}}
    states = lambda rows: [b["state"] for b in ct.blockers(rows)]
    assert states([approval]) == ["approval"] and states([published]) == []
    assert states([paused]) == ["paused"] and states([paused, resumed]) == []
    assert states([ended_rev]) == [] and states([waiting_rev]) == ["revision"]
    assert states([running]) == ["running"]
    assert ct.blocked_words(ct.blockers([approval, running])).endswith("(1 more below.)")
    # Who deletes decides what blocks: a waiting approval stops automatic cleanup only.
    found = ct.blockers([approval, running])
    assert [b["state"] for b in ct.blocking(found, automatic=True)] == ["approval", "running"]
    assert [b["state"] for b in ct.blocking(found, automatic=False)] == ["running"]


# The settings read safely: a damaged saved number of days turns cleanup off rather than
# deleting on a guess.
def test_damaged_cleanup_settings_never_delete():
    assert ct.settings_of({"auto_cleanup": True, "auto_cleanup_days": 0})["auto_cleanup"] is False
    assert ct.settings_of({"auto_cleanup": True, "auto_cleanup_days": "x"})["auto_cleanup"] is False
    assert ct.settings_of({"auto_cleanup": "yes"})["auto_cleanup"] is False
    assert ct.settings_of({"auto_cleanup": True, "auto_cleanup_days": 90}) == {
        "ask_before_delete": True, "auto_cleanup": True, "auto_cleanup_days": 90}
    assert ct.settings_of(None) == ct.DEFAULTS


# Every write a run takes, as the page sends it (the server refuses each before its own route).
RUN_WRITES = ["git/authorize", "git/preview", "git/validate-branch", "git/decline", "git/resume",
              "git/request-changes", "resume", "continuation", "revision",
              "newer-base", "working-copy", "checkpoint/approve", "criterion-check", "drafts",
              "drafts/regenerate", "steer", "pause"]


# A run of a conversation in Trash takes no write but Stop: approving and publishing, Request
# changes, resuming, continuing and Run verification are each refused with how to restore it,
# and nothing is decided or sent to GitHub; its page is told (conversation_hold). Restored, the
# same approval publishes. Deleted permanently, its runs are read only for good, and the
# conversation's address says it was deleted, with the runs it kept.
def test_runs_of_a_trashed_or_deleted_conversation_take_no_write(ui, capsys):
    root, w = ui["state"].tickets_root, ui["world"]
    sid = _conversation(ui, run_ids=["run-1"])
    auth.save_token(TOKEN)
    assert post(ui, f"/api/session/{sid}/trash", {})[0] == 200
    records_before, calls_before = read_publication("run-1"), list(ui["fake"].calls)
    for tail in RUN_WRITES:
        body = approve_body(ui, "run-1", w["tip"]) if tail == "git/authorize" else {"request_id": "x"}
        code, r = post(ui, f"/api/run/run-1/{tail}", body)
        assert code == 409 and r["kind"] == "trashed" and "Restore it" in r["error"], (tail, code, r)
    code, r = post(ui, "/api/run/run-1/stop", {})
    assert code == 200 and r.get("kind") != "trashed", r
    hold = get(ui, "/api/run/run-1/live")["conversation_hold"]
    assert hold["state"] == "trashed" and hold["conversation_id"] == sid and hold["kind"] == "session"
    assert hold["title"] == "Add a word counter to the text tools"
    # Linked by the session's run list only: still left out of the list with its conversation.
    assert "run-1" in get(ui, "/api/conversations")["hidden_runs"]
    assert read_publication("run-1") == records_before and ui["fake"].calls == calls_before

    # Restored: the run takes its approval again.
    assert post(ui, f"/api/session/{sid}/restore", {})[0] == 200
    assert get(ui, "/api/run/run-1/live")["conversation_hold"] is None
    assert publish_cmd("run-1", w["tip"], ui) == 0, capsys.readouterr().err
    assert "pr_opened" in [r.get("event") for r in read_publication("run-1")]

    # Deleted permanently: nothing more, and said so.
    assert post(ui, f"/api/session/{sid}/trash", {})[0] == 200
    assert post(ui, f"/api/session/{sid}/purge", {"confirm": True})[0] == 200
    after = read_publication("run-1")
    for tail in ("git/authorize", "git/request-changes", "resume", "criterion-check"):
        code, r = post(ui, f"/api/run/run-1/{tail}", {"request_id": "y"})
        assert code == 409 and r["kind"] == "deleted" and "deleted permanently" in r["error"], (tail, r)
    assert get(ui, "/api/run/run-1/live")["conversation_hold"]["state"] == "deleted"
    assert read_publication("run-1") == after
    code, gone = get_status(ui, f"/api/session/{sid}")
    assert code == 404 and gone["kind"] == "deleted" and gone["session_id"] == sid, gone
    assert [r["run_id"] for r in gone["runs"]] == ["run-1"] and "deleted permanently" in gone["error"]
    assert not spec_session.path_for(root, sid).exists()


# Trash blocks on the runs a conversation owns as the run list names them, not only those that
# name its session: a paused continuation of its run blocks deletion. Trash and its Undo name the
# conversation as the sidebar does (a clarification is "Changes to" its original's title).
def test_trash_reads_ownership_and_titles_as_the_sidebar(ui):
    root = ui["state"].tickets_root
    sid = _conversation(ui, "Count a partial last page.")
    _run(ui, "run-20261020-own1", sid)
    d = ui["world"]["run_dir"].parent / "run-20261020-own2"
    af.write(d, af.run_start(objective="count words", resumed_from="run-20261020-own1"),
             af.outcome("paused_by_owner"), af.run_end())
    assert [r["conversation_id"] for r in care.run_rows(ui["state"])
            if r["run_id"] == "run-20261020-own2"] == [sid]
    code, r = post(ui, f"/api/session/{sid}/trash", {})
    assert code == 409 and [b["run_id"] for b in r["blockers"]] == ["run-20261020-own2"], r

    clar = _conversation(ui, "Which tests should change?")
    conv.relate(root, clar, relation="clarification", of_kind="run", of_id="run-20261020-own1",
                origin=sid, title="Which tests should change?")
    sidebar = {c["id"]: c for c in get(ui, "/api/conversations")["conversations"]}
    code, r = post(ui, f"/api/session/{clar}/trash", {})
    assert code == 200 and r["title"] == 'Changes to "Count a partial last page"', r
    [item] = get(ui, "/api/trash")["items"]
    assert item["title"] == r["title"] == sidebar[clar]["title"]


# A run started from a terminal (no conversation) is its own entry: it goes to Trash, comes back
# and is deleted permanently by the same rules (a paused one is refused); its run folder stays.
def test_a_run_started_from_a_terminal_is_deleted_by_the_same_rules(ui):
    runs = ui["world"]["run_dir"].parent
    af.write(runs / "run-20261020-term", af.run_start(objective="Tidy the logs."),
             af.outcome("no_change_needed"), af.run_end())
    af.write(runs / "run-20261020-tpau", af.run_start(objective="Paused job."),
             af.outcome("paused_by_owner"), af.run_end())
    code, r = post(ui, "/api/session/run-20261020-tpau/trash", {})
    assert code == 409 and r["kind"] == "blocked" and r["error"].startswith("This run cannot"), r
    code, r = post(ui, "/api/session/run-20261020-term/trash", {})
    assert code == 200 and r["trashed"] and r["kind"] == "run" and r["title"] == "Tidy the logs", r
    assert "run-20261020-term" in get(ui, "/api/conversations")["hidden_sessions"]
    [item] = get(ui, "/api/trash")["items"]
    assert item["id"] == "run-20261020-term" and item["kind"] == "run"
    code, r = post(ui, "/api/run/run-20261020-term/resume", {"request_id": "z"})
    assert code == 409 and r["hold"]["kind"] == "run" and r["error"].startswith("This run is in Trash")
    assert post(ui, "/api/session/run-20261020-term/restore", {})[0] == 200
    assert get(ui, "/api/trash")["items"] == []
    assert post(ui, "/api/session/run-20261020-term/trash", {})[0] == 200
    code, r = post(ui, "/api/session/run-20261020-term/purge", {"confirm": True})
    assert code == 200 and r["deleted"] and r["removed"] == {}, r
    assert "run-20261020-term" in get(ui, "/api/conversations")["hidden_sessions"]
    assert (runs / "run-20261020-term" / "audit.jsonl").is_file()
    assert get(ui, "/api/run/run-20261020-term")["run_id"] == "run-20261020-term"


# Editing the opening message lets a stored automatic title follow it (the stored form, not only
# a shortened one), and never undoes a person's rename.
def test_an_edit_clears_only_an_automatic_title(ui):
    root = ui["state"].tickets_root
    sid = _conversation(ui, "Fix the totals. Then add a test.")
    conv.relate(root, sid, relation="clarification", of_kind="run", of_id="run-1",
                title="Fix the totals. Then add a test.")
    assert conv.get(root, sid)["title"] == "Fix the totals. Then add a test."
    ui["state"]._retitle_after_edit(sid, "Fix the totals. Then add a test.")
    assert conv.get(root, sid)["title"] == ""
    conv.set_title(root, sid, "Totals")
    ui["state"]._retitle_after_edit(sid, "Totals")
    assert conv.get(root, sid)["title"] == "Totals"
    assert conv.get(root, sid)["title_source"] == "user"


# The terminal commands that act on a run refuse a run of a conversation in Trash or deleted with
# the UI's own words (conversation_care.command_refusal): harness resume, harness publish and
# harness run --rebase-from; harness run --ticket refuses a task whose conversation is in Trash.
# Nothing is started, decided or sent to GitHub.
def test_terminal_commands_refuse_a_run_of_a_trashed_conversation(ui, capsys, monkeypatch):
    from harness import cli

    root = ui["state"].tickets_root
    sid = _conversation(ui, run_ids=["run-1"])
    s = spec_session.load(root, sid)
    ticket = root / "T-9.md"
    ticket.write_text("# T-9: Count words\n")
    s.ticket_path = str(ticket)
    spec_session.save(s, root)
    monkeypatch.setattr(cli, "_config_for", lambda _args: ui["config"])
    base = ["--config", "config/pipeline.yaml", "--tickets-root", str(root),
            "--repo", str(ui["world"]["clone"])]
    assert post(ui, f"/api/session/{sid}/trash", {})[0] == 200
    records_before, calls_before = read_publication("run-1"), list(ui["fake"].calls)
    ui_words = post(ui, "/api/run/run-1/resume", {"request_id": "q"})[1]["error"]
    for argv in (["resume", "run-1"], ["publish", "--authorization", "abc", "--", "run-1"],
                 ["run", "--rebase-from", "run-1", "count words"]):
        capsys.readouterr()
        code = cli.main(base + argv)
        err = capsys.readouterr().err
        assert code == 2 and ui_words in err, (argv, code, err)
    capsys.readouterr()
    assert cli.main(base + ["run", "--ticket", str(ticket), "count words"]) == 2
    assert "This task's conversation is in Trash." in capsys.readouterr().err
    assert read_publication("run-1") == records_before and ui["fake"].calls == calls_before
    # Deleted permanently: refused for good, with the same words as the UI.
    assert post(ui, f"/api/session/{sid}/purge", {"confirm": True})[0] == 200
    capsys.readouterr()
    assert cli.main(base + ["resume", "run-1"]) == 2
    assert "was deleted permanently" in capsys.readouterr().err
