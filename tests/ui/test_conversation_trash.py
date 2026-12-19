# tests/ui/test_conversation_trash.py
# Purpose: Checks conversation deletion through the real UI server: Trash, Undo and restore,
#   permanent deletion only from Trash and only when confirmed, what it removes and keeps,
#   the protections (a run of a conversation's plan still going), the "Don't ask me again"
#   preference, the 30-day retention of a run's own entry, the automatic cleanup settings, and
#   that permanent deletion drops a conversation's runs from the project context.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The world is tests/support/github_world.py's (the real UI server with
# GitHub stood in, signed in). Conversations with Haskap are saved records written into
# Haskap's conversation store; runs started without a conversation are audit logs written by the
# real writers (tests/support/audit_fixture.py); a plan's runs are host runs' records
# (tests/support/host_records.py) in the test's own host runs folder. Times are moved with the
# `now` the cleanup
# functions take (a fake clock), never by waiting. No model is asked anything and nothing
# reaches GitHub.

from __future__ import annotations

import json
import time
from datetime import timedelta
from pathlib import Path

import pytest

from harness.haskap_agents import conversation
from harness.record import conversation_trash as ct
from harness.record import conversations as conv
from harness.ui import conversation_care as care
from tests.support import audit_fixture as af
from tests.support import host_records as hr
from tests.support.github_world import (
    get,
    post,
)

DAY = timedelta(days=1)


# Saves a conversation with Haskap asking `request`. Returns: its id.
def _planner(cid: str, request: str = "Add a word counter to the text tools.") -> str:
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"id": cid, "kind": "planner", "version": 1, "request": request, "messages": [],
           "runs": [], "created": time.time(), "updated": time.time(), "state": "open"}
    (folder / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


# Writes a run started without a conversation (its own entry): ended (a run_end line, as an
# ended run's log closes; status is not read), or still going (end False).
# Returns: the run directory.
def _run(ui, run_id, status="no_change_needed", end=True, objective="count words"):
    d = Path(ui["state"].runs_root) / run_id
    af.write(d, af.run_start(objective=objective))
    if end:
        with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": "2026-10-19T08:00:00Z", "run_id": run_id,
                                 "event": "run_end"}) + "\n")
    return d


# The store record of conversation sid.
def _rec(ui, sid):
    return conv.get(ui["state"].tickets_root, sid)


# The journal's (event, id, by) lines.
def _journal(ui):
    return [(r["event"], r["id"], r["by"]) for r in ct.journal(ui["state"].tickets_root)]


# An interrupted line must not swallow the next permanent deletion. The run folder
# survives deletion, so the journal is how the list knows to keep that run hidden.
def test_deletion_after_an_interrupted_trash_record_stays_hidden(tmp_path):
    now = ct.now_utc()
    first = ct.record(tmp_path, "trashed", "run-one", at=now, by=ct.BY_YOU)
    with ct.journal_path(tmp_path).open("ab") as fh:
        fh.write(b'{"event":"resto')
    deleted = ct.record(tmp_path, "deleted", "run-one", at=now, by=ct.BY_YOU)
    assert ct.journal(tmp_path) == [first, deleted]
    assert ct.hidden_ids(tmp_path) == {"run-one"}


# A short write still records the whole change before record returns.
def test_trash_record_finishes_a_short_write(tmp_path, monkeypatch):
    import os

    write = os.write
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda fd, data: write(fd, data[:11]))
        row = ct.record(tmp_path, "deleted", "run-one", at=ct.now_utc(), by=ct.BY_YOU)
    assert ct.journal(tmp_path) == [row]


# Moving to Trash leaves the conversation's record in place; Undo (restore) brings it back to its
# project; permanent deletion asks for confirmation, works only from Trash, removes its record
# and its store entry, and keeps a journal line.
def test_trash_restore_and_permanent_deletion_remove_only_the_conversation(ui):
    root = ui["state"].tickets_root
    cid = _planner("planner-0000000000000aa1")
    other = _planner("planner-0000000000000aa2", "Keep this one.")
    project = conv.create_project(root, "Text tools")
    conv.set_project(root, cid, project["id"])

    code, r = post(ui, f"/api/conversation/{cid}/trash", {})
    assert code == 200 and r["trashed"] and r["purge_at"] and r["kind"] == "planner", r
    assert _rec(ui, cid)["trashed_at"] == r["trashed_at"]
    assert (conversation.store() / f"{cid}.json").is_file(), "Trash removes nothing"
    assert cid in ct.hidden_ids(root) and other not in ct.hidden_ids(root)
    [item] = get(ui, "/api/trash")["items"]
    assert item["id"] == cid and item["days_left"] == 30 and item["by"] == "you"
    assert item["title"] == "Add a word counter to the text tools." and item["project_name"] == "Text tools"
    # Renamed or moved in Trash: refused with how to restore it.
    code, r = post(ui, f"/api/conversation/{cid}/rename", {"title": "x", "kind": "planner"})
    assert code == 409 and r["kind"] == "trashed" and "Restore it" in r["error"]
    # Moving it again changes nothing.
    code, again = post(ui, f"/api/conversation/{cid}/trash", {})
    assert code == 200 and again["already"] and again["trashed_at"] == _rec(ui, cid)["trashed_at"]

    # Undo: back in its project.
    code, r = post(ui, f"/api/conversation/{cid}/restore", {})
    assert code == 200 and r["restored"] and not r["already"]
    rec = _rec(ui, cid)
    assert rec["trashed_at"] == "" and rec["project_id"] == project["id"] and rec["last_activity"]
    assert get(ui, "/api/trash")["items"] == []

    # Permanent deletion: only from Trash, only confirmed.
    code, r = post(ui, f"/api/conversation/{cid}/purge", {"confirm": True})
    assert code == 409 and "Move it to Trash first" in r["error"]
    post(ui, f"/api/conversation/{cid}/trash", {})
    for body in ({}, {"confirm": "yes"}, {"confirm": 1}):
        code, r = post(ui, f"/api/conversation/{cid}/purge", body)
        assert code == 400 and r["kind"] == "input", body
    assert (conversation.store() / f"{cid}.json").is_file()
    code, r = post(ui, f"/api/conversation/{cid}/purge", {"confirm": True})
    assert code == 200 and r["deleted"] and r["kept_runs"] == [], r
    assert r["removed"] == {"conversation": True, "workspace": False}
    assert not (conversation.store() / f"{cid}.json").exists()
    # Kept: the other conversation.
    assert (conversation.store() / f"{other}.json").is_file()
    assert cid not in conv.read_all(root)["conversations"]
    assert cid in ct.hidden_ids(root)
    assert _journal(ui) == [("trashed", cid, "you"), ("restored", cid, "you"),
                            ("trashed", cid, "you"), ("deleted", cid, "you")]
    code, r = post(ui, f"/api/conversation/{cid}/restore", {})
    assert code == 404 and "deleted permanently" in r["error"]
    code, r = post(ui, f"/api/conversation/{cid}/purge", {"confirm": True})
    assert code == 200 and r["already"]


# Permanent deletion of a conversation with Haskap drops its runs from the project context at
# once: their rows in the derived index and the person's knowledge overrides of them go, another
# conversation's stay, and a later index pass never brings them back although the run folders
# stay on disk.
def test_permanent_deletion_forgets_the_project_context(ui, tmp_path, monkeypatch):
    from harness.context import project_index, project_knowledge

    root = ui["state"].tickets_root
    hosts = tmp_path / "host-runs"
    monkeypatch.setattr(ui["state"], "host_runs_root", hosts, raising=False)
    roots = [("host", hosts)]
    sid, keep = "planner-00000000000000c1", "planner-00000000000000c2"
    rid, other = "host-20261019-000000-0000c1", "host-20261019-000000-0000c2"
    run_dir = hr.write_run(hosts, rid, conversation=sid, status={"status": "ended"},
                           goal="Export the word counts as CSV with a header row.")
    hr.write_run(hosts, other, conversation=keep, status={"status": "ended"},
                 goal="Keep this export run.")
    hr.planner(sid, runs=(rid,))
    hr.planner(keep, runs=(other,))
    ix = project_index.Index.open(root)
    ix.scan(root, roots, budget_s=60)
    assert ix.items_of({sid}) and ix.items_of({keep})
    key = ix.items_of({sid})[0]["key"]
    other_key = ix.items_of({keep})[0]["key"]
    for k, action in ((key, "exclude"), (other_key, "remove")):
        project_knowledge.set_override(root, k, action)
    post(ui, f"/api/conversation/{sid}/trash", {})
    code, r = post(ui, f"/api/conversation/{sid}/purge", {"confirm": True})
    assert code == 200 and r["deleted"] and r["kept_runs"] == [rid], r
    assert ix.items_of({sid}) == []
    assert set(project_knowledge.read(root)["overrides"]) == {other_key}
    ix.scan(root, roots, budget_s=60)
    reopened = project_index.Index.open(root)
    reopened.scan(root, roots, budget_s=60)
    for index in (ix, reopened):
        assert index.items_of({sid}) == [] and index.item(key) is None
        assert index.items_of({keep})
    assert (run_dir / "audit.jsonl").is_file()
    ix.close()
    reopened.close()


# "Don't ask me again" is saved for the owner with the deletion, read back by a new server on
# the same records, and Settings turns asking back on; values that are not true or false are
# refused.
def test_dont_ask_again_is_saved_and_reversible(ui):
    root = ui["state"].tickets_root
    assert get(ui, "/api/conversation-settings")["ask_before_delete"] is True
    cid = _planner("planner-0000000000000bb1")
    code, _r = post(ui, f"/api/conversation/{cid}/trash", {"dont_ask": True})
    assert code == 200
    assert get(ui, "/api/conversation-settings")["ask_before_delete"] is False
    assert json.loads(conv.store_path(root).read_text(encoding="utf-8"))["settings"]["ask_before_delete"] is False
    # A new server on the same records reads the same preference.
    from harness.ui import server

    fresh = server.UIState(ui["config"], ui["state"].config_path, root)
    assert care.settings(fresh)["ask_before_delete"] is False
    code, r = post(ui, "/api/conversation-settings", {"ask_before_delete": "no"})
    assert code == 400 and r["kind"] == "input"
    code, r = post(ui, "/api/conversation-settings", {"ask_before_delete": True})
    assert code == 200 and r["ask_before_delete"] is True
    assert care.settings(fresh)["ask_before_delete"] is True


# Unfinished work blocks Trash and permanent deletion with its state and what to do; nothing is
# approved, published or changed by the attempt: a run of a conversation's plan still going (a
# live process drives it) blocks its conversation, and so does Haskap answering in it.
@pytest.mark.parametrize("kind", ["running", "turn_running"])
def test_unfinished_work_blocks_trash_and_deletion(ui, kind, tmp_path, monkeypatch, request):
    st, root = ui["state"], ui["state"].tickets_root
    sid = _planner("planner-0000000000000cc1")
    if kind == "running":
        import subprocess
        import sys

        hosts, rid = tmp_path / "host-runs", "host-20261019-000000-00cc01"
        monkeypatch.setattr(st, "host_runs_root", hosts, raising=False)
        # A process whose command line says it is `harness host` driving the run.
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "host",
                                 "resume", rid])
        request.addfinalizer(lambda: (proc.kill(), proc.wait()))
        hr.write_run(hosts, rid, conversation=sid, pid=proc.pid)
        hr.planner(sid, runs=(rid,))
    calls_before = list(ui["fake"].calls)

    def attempt(path, body):
        if kind == "turn_running":
            with conversation._lock(sid):
                return post(ui, path, body)
        return post(ui, path, body)

    code, r = attempt(f"/api/conversation/{sid}/trash", {"dont_ask": True})
    assert code == 409 and r["kind"] == "blocked", r
    assert kind in [b["state"] for b in r["blockers"]], r["blockers"]
    assert r["blockers"][0]["todo"]
    assert _rec(ui, sid)["trashed_at"] == ""
    assert get(ui, "/api/conversation-settings")["ask_before_delete"] is True, \
        "a refused deletion saves no preference"
    # Already in Trash (moved before the work started): still not deleted, by you or by retention.
    conv.update(root, sid, kind="planner", trashed_at=ct.stamp(ct.now_utc() - 40 * DAY))
    code, r = attempt(f"/api/conversation/{sid}/purge", {"confirm": True})
    assert code == 409 and r["kind"] == "blocked"
    if kind == "running":
        out = care.sweep(st)
        assert out["kept"] == [sid] and out["deleted"] == []
    assert ui["fake"].calls == calls_before, "nothing was asked of GitHub"


# Retention: a run's own entry is deleted permanently 30 days after it went to Trash, not a
# second earlier, by the periodic sweep; the journal says retention did it. Trash names it by its
# task, as the sidebar does.
def test_a_runs_entry_in_trash_is_deleted_after_thirty_days(ui):
    st = ui["state"]
    rid = "run-20261019-rt01"
    run_dir = _run(ui, rid, objective="Count a partial last page.")
    t0 = ct.now_utc()
    code, r = care.trash(st, rid, now=t0)
    assert code == 200 and r["kind"] == "run" and r["title"] == "Count a partial last page", r
    [item] = get(ui, "/api/trash")["items"]
    assert item["title"] == r["title"] and item["kind"] == "run"
    assert care.sweep(st, now=t0 + 30 * DAY - timedelta(seconds=1))["deleted"] == []
    assert care.sweep(st, now=t0 + 30 * DAY)["deleted"] == [rid]
    assert _journal(ui)[-1] == ("deleted", rid, "retention")
    assert (run_dir / "audit.jsonl").is_file(), "the run folder is kept"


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


# Organizing an old conversation is activity. Automatic grouping should leave its age alone.
def test_cleanup_waits_after_organizing_a_conversation(ui, monkeypatch):
    st = ui["state"]
    root = st.tickets_root
    now = ct.now_utc().replace(microsecond=0)
    monkeypatch.setattr(conv, "now", lambda: ct.stamp(now))
    renamed, moved, context, automatic = [
        hr.planner(f"planner-{i:016x}") for i in range(1, 5)]
    project = conv.create_project(root, "Active work")
    assert care.eligible(st, 7, now) == [renamed, moved, context, automatic]
    assert post(ui, f"/api/conversation/{renamed}/rename", {"title": "New title"})[0] == 200
    assert post(ui, f"/api/conversation/{moved}/move", {"project_id": project["id"]})[0] == 200
    assert post(ui, f"/api/conversation/{context}/context", {"use_context": False})[0] == 200
    conv.group(root, [{"id": automatic, "kind": "planner", "repo": "octo/calc"}])
    assert care.eligible(st, 7, now + 6 * DAY) == [automatic]
    # Replaying an unchanged setting must not keep postponing cleanup.
    monkeypatch.setattr(conv, "now", lambda: ct.stamp(now + 6 * DAY))
    conv.set_title(root, renamed, "New title")
    conv.set_project(root, moved, project["id"])
    conv.set_use_context(root, context, False)
    assert care.eligible(st, 7, now + 7 * DAY) == [renamed, moved, context, automatic]


# Pin takes true or false only; automatic cleanup is saved and read back; it moves a conversation
# with Haskap idle for its days to Trash, never a pinned one, and its preview counts them; the
# retention then deletes it 30 days later.
def test_pins_and_the_cleanup_settings(ui):
    st = ui["state"]
    t0 = ct.now_utc()
    idle = _planner("planner-0000000000000dd1", "Idle one.")
    pinned = _planner("planner-0000000000000dd2", "Pinned one.")
    assert post(ui, f"/api/conversation/{pinned}/pin", {"pinned": True}) == (
        200, {"id": pinned, "pinned": True})
    assert post(ui, f"/api/conversation/{pinned}/pin", {"pinned": "yes"})[0] == 400
    assert post(ui, "/api/conversation/planner-0000000000000dd9/pin", {"pinned": True})[0] == 404
    code, p = get_status(ui, "/api/conversation-settings/preview?days=7")
    assert code == 200 and p["count"] == 0 and p["words"] == "No conversations would be moved to Trash."
    code, saved = post(ui, "/api/conversation-settings", {"auto_cleanup": True, "auto_cleanup_days": "7"})
    assert code == 200 and saved["auto_cleanup"] is True and saved["auto_cleanup_days"] == 7
    assert care.eligible(st, 7, t0 + 6 * DAY) == []
    assert care.eligible(st, 7, t0 + 8 * DAY) == [idle]
    assert care.sweep(st, now=t0 + 70 * DAY)["trashed"] == [idle]
    assert _rec(ui, idle)["trashed_at"] and _rec(ui, pinned)["trashed_at"] == ""
    assert _journal(ui)[-1] == ("trashed", idle, "automatic cleanup")
    assert care.sweep(st, now=t0 + 99 * DAY)["deleted"] == []
    assert care.sweep(st, now=t0 + 101 * DAY)["deleted"] == [idle]
    assert not care.planner_conv(idle) and care.planner_conv(pinned)


# A plan's host runs count as their conversation's activity (when each started and ended) and
# say whether they are still going: a run that ended after the conversation's own last change
# keeps it from automatic cleanup until that end is old too; an interrupted run (no process, no
# safe point) is not going; a run waiting for the person's decision is, and holds its
# conversation.
def test_a_plans_host_runs_count_for_cleanup(ui, tmp_path, monkeypatch):
    import os

    st = ui["state"]
    hosts = tmp_path / "host-runs"
    monkeypatch.setattr(st, "host_runs_root", hosts, raising=False)
    t0 = ct.now_utc()
    ended, crashed, waiting = ("host-20261019-000000-0000e1", "host-20261019-000000-0000e2",
                               "host-20261019-000000-0000e3")
    old = hr.planner("planner-0000000000000ee1", runs=(ended,))
    cut = hr.planner("planner-0000000000000ee2", runs=(crashed,))
    held = hr.planner("planner-0000000000000ee3", runs=(waiting,))
    d = hr.write_run(hosts, ended, conversation=old, status={"status": "ended"},
                     started=ct.stamp(t0 + 10 * DAY))
    os.utime(d / "host" / "status.json", (time.time() + 11 * 86400,) * 2)
    hr.write_run(hosts, crashed, conversation=cut, started=ct.stamp(t0 - 30 * DAY))
    hr.write_run(hosts, waiting, conversation=held, started=ct.stamp(t0 - 30 * DAY),
                 status={"status": "waiting", "node": "approve"})
    rows = {r["run_id"]: r for r in care.run_rows(st) if r["source"] == "host"}
    assert {k: r["running"] for k, r in rows.items()} == {ended: False, crashed: False,
                                                          waiting: True}
    assert rows[ended]["ended"] and not rows[crashed]["ended"]
    assert care.eligible(st, 7, t0 + 15 * DAY) == [cut]
    assert care.eligible(st, 7, t0 + 19 * DAY) == [old, cut]


# A plan still waiting for a decision protects its conversation beyond the 50 recent runs.
def test_older_unfinished_run_blocks_cleanup_trash_and_purge(ui, tmp_path, monkeypatch):
    st, hosts = ui["state"], tmp_path / "host-runs"
    monkeypatch.setattr(st, "host_runs_root", hosts, raising=False)
    rid = "host-20261019-000000-00ff01"
    sid = hr.planner("planner-0000000000000ff1", runs=(rid,))
    hr.write_run(hosts, rid, conversation=sid, started="2026-01-01T00:00:00Z",
                 status={"status": "waiting", "node": "approve"})
    for i in range(50):
        hr.write_run(hosts, f"host-20261020-000000-{i:06d}", status={"status": "ended"})

    now = ct.now_utc() + 60 * DAY
    assert sid not in care.eligible(st, 7, now)
    code, refusal = care.trash(st, sid)
    assert code == 409 and refusal["blockers"][0]["run_id"] == rid
    conv.update(st.tickets_root, sid, kind="planner", trashed_at=ct.stamp(now - 40 * DAY))
    assert care.purge(st, sid, confirm=True)[0] == 409
    assert care.sweep(st, now=now)["kept"] == [sid]

    # Stopping that run explicitly releases the hold even while its last status says waiting.
    stopped = hosts / ".ui" / rid / "stopped.json"
    stopped.parent.mkdir(parents=True, exist_ok=True)
    stopped.write_text(json.dumps({"at": now.timestamp()}))
    assert care.sweep(st, now=now)["deleted"] == [sid]


# The settings and Trash survive a restart, and the new server's startup sweep deletes a run's
# entry past its retention by itself, without the page.
def test_retention_runs_at_startup_without_the_page(ui, monkeypatch):
    from harness.ui import server

    root = ui["state"].tickets_root
    rid = "run-20261019-st01"
    _run(ui, rid)
    post(ui, "/api/conversation-settings", {"auto_cleanup": True, "auto_cleanup_days": 60})
    assert care.trash(ui["state"], rid)[0] == 200
    # This server's own sweeper stopped: only the new server's startup sweep may act below.
    ui["state"].conversation_sweeper.stop(wait=30)
    later = ct.now_utc() + 31 * DAY
    monkeypatch.setattr(ct, "now_utc", lambda: later)
    srv = server.serve(config=ui["config"], config_path=ui["state"].config_path,
                       tickets_root=root, port=0)
    try:
        sweeper = srv.RequestHandlerClass.state.conversation_sweeper
        deadline = time.time() + 30
        while sweeper.last is None and time.time() < deadline:
            time.sleep(0.05)
        assert sweeper.last == {"deleted": [rid], "trashed": [], "kept": []}
    finally:
        # Never served (serve_forever was not started): closing it stops its sweeper.
        srv.server_close()
    assert care.settings(ui["state"])["auto_cleanup_days"] == 60


# Retention is elapsed UTC time: the same answer in any local time zone, across a daylight
# saving change, for times written with an offset or without one.
@pytest.mark.parametrize("zone", ["America/New_York", "Europe/Berlin", "Asia/Kolkata", "UTC"])
def test_retention_is_counted_in_utc_across_a_dst_change(zone, monkeypatch):
    # Windows has no time.tzset (a process keeps the computer's zone): there each case runs
    # in this computer's own zone.
    tzset = getattr(time, "tzset", lambda: None)
    monkeypatch.setenv("TZ", zone)
    tzset()
    try:
        # 2026-11-01: New York leaves daylight saving time inside this window; Berlin left it
        # on 2026-10-25.
        boundary = ct.utc("2026-11-19T12:00:00Z")
        assert ct.utc("2026-11-19T07:00:00-05:00") == boundary
        assert ct.retention_over("2026-10-20T12:00:00Z", boundary)
        assert not ct.retention_over("2026-10-20T12:00:00Z", boundary - timedelta(seconds=1))
        assert ct.retention_over("2026-10-20T08:00:00-04:00", boundary)
        assert ct.stamp(ct.utc("2026-10-20 08:00:00")) == "2026-10-20T08:00:00Z"
    finally:
        monkeypatch.delenv("TZ")
        tzset()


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
