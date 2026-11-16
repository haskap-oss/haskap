# tests/ui/test_projects.py
# Purpose: Checks Projects and conversation metadata: create, rename, move and delete projects,
#   automatic grouping on strong signals only, manual decisions kept, titles, relations,
#   persistence across a restart and a failed write that changes nothing; the context sharing
#   settings (a project's "Share context between conversations", a conversation's "Use project
#   context"): defaults, persistence, refusals, inheritance and a damaged store.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_projects_ui.py (_checkout,
#   _session).
# Every conversation and run here is a synthetic record in the test's own folders: sessions
# saved with harness.decide.spec_session, runs as the few audit records the list reads, and
# checkouts that are empty git folders whose origin names a GitHub repository (nothing is
# fetched). The list is built the way GET /api/conversations builds it
# (harness.ui.conversation_list.listing on a UIState); changes go through the POST routes'
# function (conversation_list.post) and harness.decide.conversations.

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from harness.config import load_config
from harness.decide import conversations as conv
from harness.decide import spec_session
from harness.runtime import private_json
from harness.ui import conversation_list, server

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# A UIState on the trial mode with the test's own runs and tickets folders.
@pytest.fixture
def state(tmp_path):
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": tmp_path / "runs"})
    return server.UIState(config, CONFIG, tmp_path / "tickets")


# Returns: path made a git folder whose origin is url (none when url is "").
def _checkout(path: Path, url: str = "") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    if url:
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", url], check=True,
                       capture_output=True)
    return path


# Saves a Task Planner conversation sid about objective in repo (a ready one with a ticket
# whose headline is ticket, when given).
# Returns: sid.
def _session(state, sid: str, objective: str, repo: Path | str, ticket: str = "",
             **extra) -> str:
    s = spec_session.Session(session_id=sid, objective=objective, repo_path=str(repo), **extra)
    spec_session.append(s, "human", objective)
    spec_session.append(s, "spec", "Which file?")
    if ticket:
        t = Path(state.tickets_root) / f"{sid}-T-1.md"
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(f"# T-1: {ticket}\n\n<!-- haskap-ticket v2 -->\n")
        s.ticket_path, s.status = str(t), "ready"
    spec_session.save(s, state.tickets_root)
    return sid


# Writes run run_id's audit log with the records the list reads: its start, its conversation,
# its working copy's origin and, for a revision, the run it revises.
def _run(state, run_id: str, objective: str = "", origin: Path | str = "", *, session: str = "",
         resumed_from: str = "", revision_of: str = "") -> str:
    d = Path(state.runs_root) / run_id
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"event": "run_start", "ts": "2026-10-19T08:00:00+00:00", "objective": objective,
             "ticket_path": "", "resumed_from": resumed_from or revision_of}]
    if session:
        rows.append({"event": "spec_session_linked", "session_id": session, "ticket_path": "",
                     "file": ""})
    if revision_of:
        rows.append({"event": "revision_started", "parent_run_id": revision_of, "revision": 2})
    if origin:
        rows.append({"event": "working_copy", "origin": str(origin), "path": "", "base_sha": "",
                     "reused": False})
    # A run that ended (its run_end): Trash holds back a conversation whose run is still going.
    rows.append({"event": "run_end", "ts": "2026-10-19T09:00:00+00:00"})
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run_id


# Returns: The light list by conversation id, and its projects by id.
def _listing(state) -> tuple[dict, dict]:
    out = conversation_list.listing(state)
    return {c["id"]: c for c in out["conversations"]}, {p["id"]: p for p in out["projects"]}


# Returns: Every session file's bytes, by name.
def _session_files(state) -> dict:
    return {p.name: p.read_bytes()
            for p in spec_session.sessions_root(state.tickets_root).glob("*.jsonl")}


# A project is created, renamed, given two conversations and deleted: its conversations go to
# Ungrouped as a manual decision, nothing in their own records changes, and a name that is empty
# or too long is refused.
def test_a_project_is_created_renamed_and_deleted_without_deleting_its_conversations(
        state, tmp_path):
    a = _session(state, "spec-aaaa", "Add a word counter", tmp_path / "nowhere-a")
    b = _session(state, "spec-bbbb", "Fix the paginator", tmp_path / "nowhere-b")
    before = _session_files(state)
    code, made = conversation_list.post(state, "/api/projects", {"name": "  Text   tools "})
    assert code == 200 and made["project"]["name"] == "Text tools"
    pid = made["project"]["id"]
    for cid in (a, b):
        assert conversation_list.post(state, f"/api/conversation/{cid}/move",
                                      {"project_id": pid})[0] == 200
    assert conversation_list.post(state, f"/api/project/{pid}/rename",
                                  {"name": "Text statistics"})[1]["project"]["name"] \
        == "Text statistics"
    rows, projects = _listing(state)
    assert projects[pid]["members"] == 2 and rows[a]["project_id"] == pid
    assert conversation_list.post(state, "/api/projects", {"name": " "})[0] == 422
    assert conversation_list.post(state, "/api/projects", {"name": "x" * 81})[0] == 422
    code, gone = conversation_list.post(state, f"/api/project/{pid}/delete", {})
    assert code == 200 and sorted(gone["moved"]) == [a, b]
    rows, projects = _listing(state)
    assert projects == {}
    assert all(rows[c]["project_id"] == "" and rows[c]["project_source"] == "manual"
               for c in (a, b))
    assert _session_files(state) == before, "a conversation's own record was changed"
    assert conversation_list.post(state, f"/api/project/{pid}/rename", {"name": "x"})[0] == 422


# Two clones of one GitHub repository (an HTTPS and an SSH origin, in another case) are one
# project named after the repository; a local folder without a GitHub origin is its own project
# by its path; a conversation whose folder is gone and not a Haskap clone stays Ungrouped; and a
# second read creates no second project for the same repository.
def test_two_clones_of_one_repository_are_one_project_and_ambiguity_stays_ungrouped(
        state, tmp_path):
    one = _checkout(tmp_path / "one" / "textstats", "https://github.com/Octo-Org/TextStats.git")
    two = _checkout(tmp_path / "two" / "copy", "git@github.com:octo-org/textstats.git")
    local = _checkout(tmp_path / "plain-folder")
    a = _session(state, "spec-a1", "Count words", one)
    b = _session(state, "spec-b2", "Count lines", two)
    c = _session(state, "spec-c3", "Tidy the README", local)
    d = _session(state, "spec-d4", "Something else", tmp_path / "gone")
    r = _run(state, "run-loose1", "Add a histogram", one)
    rows, projects = _listing(state)
    repo_projects = [p for p in projects.values() if p["repo"] == "octo-org/textstats"]
    assert len(repo_projects) == 1, projects
    p = repo_projects[0]
    assert p["name"] == "TextStats" and p["source"] == "auto"
    assert {rows[x]["project_id"] for x in (a, b, r)} == {p["id"]}
    ws = projects[rows[c]["project_id"]]
    assert ws["workspace"] == str(local.resolve()) and ws["name"] == "plain-folder"
    assert rows[d]["project_id"] == "" and rows[d]["project_source"] == ""
    assert rows[a]["repo"] == "Octo-Org/TextStats"
    _session(state, "spec-e5", "Count characters", one)
    rows, again = _listing(state)
    assert len(again) == 2 and rows["spec-e5"]["project_id"] == p["id"]


# A person's decision is kept through new automatic signals: a conversation taken out of its
# project stays Ungrouped, one moved into a project of the person's stays there, a renamed one
# keeps its name, one placed (or taken out) before Haskap first saw its repository is never
# grouped, and a new conversation of the same repository goes to the person's project, which took
# the repository from the automatic one (removed once empty). With automatic grouping off, a new
# conversation is not grouped.
def test_a_manual_choice_survives_new_automatic_signals(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/app.git")
    a = _session(state, "spec-man-a", "Add login", repo)
    b = _session(state, "spec-man-b", "Add logout", repo)
    mine = conv.create_project(state.tickets_root, "My work")["id"]
    early = _session(state, "spec-man-early", "Add a sign-up form", repo)
    out = _session(state, "spec-man-out", "Add a password reset", repo)
    conv.set_project(state.tickets_root, early, mine)
    conv.set_project(state.tickets_root, out, "")
    rows, _ = _listing(state)
    auto = rows[a]["project_id"]
    assert auto and auto != mine and rows[b]["project_id"] == auto
    assert rows[early]["project_id"] == mine and rows[out]["project_id"] == "", rows
    conv.set_project(state.tickets_root, a, "")
    conv.set_project(state.tickets_root, b, mine)
    conv.set_title(state.tickets_root, b, "Logout button")
    _session(state, "spec-man-c", "Add a profile page", repo)
    for _ in range(2):
        rows, _ = _listing(state)
    assert rows[a]["project_id"] == "" and rows[a]["project_source"] == "manual"
    assert rows[b]["project_id"] == mine and rows[b]["title"] == "Logout button"
    assert rows["spec-man-c"]["project_id"] == mine
    assert auto not in conv.read_all(state.tickets_root)["projects"]
    assert conversation_list.post(state, "/api/projects/settings", {"auto_group": "no"})[0] == 422
    assert conversation_list.post(state, "/api/projects/settings",
                                  {"auto_group": False})[1]["settings"]["auto_group"] is False
    _session(state, "spec-man-d", "Add a settings page", repo)
    rows, _ = _listing(state)
    assert rows["spec-man-d"]["project_id"] == "" and rows["spec-man-d"]["project_source"] == ""


# Deleting an automatic project is the person's decision: a later conversation of that
# repository stays Ungrouped and no project is made for it again, also after a restart. Moving one
# of its conversations into a project the person made gives that project the repository, and the
# next conversation of it is grouped there.
def test_a_deleted_automatic_project_is_not_made_again(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/notes.git")
    a = _session(state, "spec-del-a", "Add tags", repo)
    rows, projects = _listing(state)
    pid = rows[a]["project_id"]
    assert projects[pid]["repo"] == "octo/notes"
    conv.delete_project(state.tickets_root, pid)
    b = _session(state, "spec-del-b", "Add search", repo)
    for _ in range(2):
        rows, projects = _listing(state)
    assert projects == {} and rows[b]["project_id"] == "" and rows[b]["project_source"] == ""
    assert conv.read_all(state.tickets_root)["declined"] == ["repo:octo/notes"]
    mine = conv.create_project(state.tickets_root, "Notes app")["id"]
    conv.set_project(state.tickets_root, b, mine)
    c = _session(state, "spec-del-c", "Add export", repo)
    rows, projects = _listing(state)
    assert list(projects) == [mine] and projects[mine]["repo"] == "octo/notes"
    assert rows[c]["project_id"] == mine and rows[c]["project_source"] == "auto"
    assert rows[a]["project_id"] == "" and conv.read_all(state.tickets_root)["declined"] == []


# An automatic project is removed in the same write that takes its last conversation away (moved
# out, or deleted permanently; one in the Trash still counts), without declining its repository;
# a project the person made stays when empty. A person's project without a repository takes it
# from an automatic project when a conversation of it is moved in, so later conversations go
# there; it never takes one from another project the person made.
def test_empty_automatic_projects_go_and_a_persons_project_takes_the_repository(state, tmp_path):
    root = state.tickets_root
    repo = _checkout(tmp_path / "repo", "https://github.com/acme/widgets.git")
    other = _checkout(tmp_path / "other", "https://github.com/acme/gears.git")
    a = _session(state, "spec-ad-a", "Add a widget", repo)
    b = _session(state, "spec-ad-b", "Add a gadget", repo)
    d = _session(state, "spec-ad-d", "Add a gear", other)
    rows, projects = _listing(state)
    auto, gears = rows[a]["project_id"], rows[d]["project_id"]
    assert projects[auto]["repo"] == "acme/widgets" and projects[auto]["source"] == "auto"
    mine = conv.create_project(root, "widgets")["id"]
    spare = conv.create_project(root, "Spare")["id"]
    conv.set_project(root, a, mine)
    store = conv.read_all(root)
    assert store["projects"][mine]["repo"] == "acme/widgets"
    assert store["projects"][auto]["repo"] == "" and store["conversations"][b]["project_id"] == auto
    c = _session(state, "spec-ad-c", "Add a sprocket", repo)
    rows, projects = _listing(state)
    assert rows[c]["project_id"] == mine and rows[c]["project_source"] == "auto"
    conv.set_project(root, b, "")
    store = conv.read_all(root)
    assert auto not in store["projects"] and store["declined"] == []
    assert store["projects"][spare]["source"] == "manual", "an empty project of the person's stays"
    conv.set_project(root, c, spare)
    assert conv.read_all(root)["projects"][spare]["repo"] == "", "a key was taken from the person"
    e = _session(state, "spec-ad-e", "Add a lever", repo)
    assert _listing(state)[0][e]["project_id"] == mine
    conv.update(root, d, trashed_at="2026-10-19T09:00:00Z")
    rows, projects = _listing(state)
    assert gears in projects and projects[gears]["members"] == 0
    conv.forget(root, d)
    assert gears not in conv.read_all(root)["projects"]
    assert conv.read_all(root)["declined"] == []


# A revision run and a resumed run started with no conversation join the project of the run they
# came from and record that relation, even when their own working copy names no repository; a
# run of a conversation is listed with its conversation, not on its own.
def test_revision_and_resumed_runs_join_the_original_project(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/calc.git")
    first = _run(state, "run-orig01", "Add a total() helper", repo)
    rev = _run(state, "run-rev002", "Add a total() helper", "", revision_of=first)
    resumed = _run(state, "run-res003", "Add a total() helper", "", resumed_from=rev)
    sid = _session(state, "spec-with-run", "Add an average() helper", tmp_path / "gone")
    nested = _run(state, "run-nest04", "Add an average() helper", repo, session=sid)
    rows, projects = _listing(state)
    pid = rows[first]["project_id"]
    assert pid and projects[pid]["repo"] == "octo/calc"
    assert rows[rev]["project_id"] == pid and rows[resumed]["project_id"] == pid
    assert [(r["kind"], r["of"]["id"]) for r in rows[rev]["relations"]] == [("revision", first)]
    assert rows[rev]["relations"][0]["title"] == "Add a total() helper"
    assert [(r["kind"], r["of"]["id"]) for r in rows[resumed]["relations"]] == [("resumed", rev)]
    assert {x["id"] for x in rows[first]["related"]} == {rev}
    assert nested not in rows and sid in rows


# A clarification conversation (opened from feedback on a run of a project conversation)
# inherits that project, is titled after the original conversation's title (the person's request,
# not the ticket's headline) and is linked both ways; a title the person gave it is never
# replaced, even when the relation is recorded again.
def test_a_clarification_inherits_the_project_and_a_title_from_the_original(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/textstats.git")
    orig = _session(state, "spec-orig", "please add text stats",
                    repo, ticket="Implement text statistics. It counts words.")
    run = _run(state, "run-candid", "", repo, session=orig)
    rows, _ = _listing(state)
    pid = rows[orig]["project_id"]
    assert pid and rows[orig]["title"] == "Add text stats"
    clar = _session(state, "spec-clar", "I hate everything", tmp_path / "elsewhere")
    rec = conv.relate(state.tickets_root, clar, relation="clarification", of_kind="run",
                      of_id=run, origin=orig)
    assert rec["project_id"] == pid and rec["project_source"] == "auto"
    rows, _ = _listing(state)
    assert rows[clar]["title"] == 'Changes to "Add text stats"'
    assert rows[clar]["relations"][0]["conversation"] == orig
    assert rows[clar]["relations"][0]["title"] == "Add text stats"
    assert [(x["id"], x["relation"]) for x in rows[orig]["related"]] == [(clar, "clarification")]
    conv.set_title(state.tickets_root, clar, "Spacing feedback")
    conv.relate(state.tickets_root, clar, relation="clarification", of_kind="run", of_id=run,
                origin=orig, title="Changes to something")
    rows, _ = _listing(state)
    assert rows[clar]["title"] == "Spacing feedback" and len(rows[clar]["relations"]) == 1


# Titles are concise and from the person's request (a ticket's headline only without one): a long
# one with no late clause end is cut at a word with an ellipsis, never a run or session id, and an
# empty title puts the automatic one back.
def test_titles_come_from_the_task_and_are_never_ids(state, tmp_path):
    assert conv.title_of("# T-12: Implement text statistics.\n\nmore") == "Implement text statistics"
    long = ("Refactor the parser module so that every tokenizer branch reports its position "
            "and the error messages name the line")
    cut = conv.request_title(long)
    assert len(cut) <= conv.REQUEST_TITLE_MAX and cut.endswith("…") and long.startswith(cut[:-1])
    assert long[len(cut) - 1] == " "
    sid = _session(state, "spec-t1", long, tmp_path / "x")
    bare = _run(state, "run-noname", "", "")
    rows, _ = _listing(state)
    assert rows[sid]["title"] == cut
    assert rows[bare]["title"] == "Untitled conversation"
    conv.set_title(state.tickets_root, sid, "Parser errors")
    assert _listing(state)[0][sid]["title"] == "Parser errors"
    conv.set_title(state.tickets_root, sid, "")
    assert _listing(state)[0][sid]["title"] == cut


# The list reads each conversation's header line only: with whole-session reads refused, it is
# still built with every title.
def test_the_list_never_reads_whole_conversations(state, tmp_path, monkeypatch):
    sid = _session(state, "spec-light", "Add a word counter", tmp_path / "x")

    # Refuses a whole-session read.
    def refused(*a, **k):
        raise AssertionError("a whole conversation was read to list it")
    monkeypatch.setattr(spec_session, "load", refused)
    monkeypatch.setattr(spec_session, "parse", refused)
    assert _listing(state)[0][sid]["title"] == "Add a word counter"


# One record per conversation: a run of a conversation has no entry of its own in the list or the
# store, also after its conversation is renamed, moved, pinned, moved to Trash and restored; Restore
# puts it back in its project with its pin, and deleting the project deletes no conversation.
def test_a_conversation_and_its_runs_are_one_record_through_every_change(state, tmp_path):
    from harness.ui import conversation_care

    root = state.tickets_root
    sid = _session(state, "spec-one", "Speed up the date parser", tmp_path / "nowhere")
    _run(state, "run-20261019-one1", "speed up the parser", session=sid)
    pid = conv.create_project(root, "Parsers")["id"]
    assert conversation_list.post(state, f"/api/conversation/{sid}/move", {"project_id": pid})[0] == 200
    assert conversation_list.post(state, f"/api/conversation/{sid}/rename", {"title": "Faster dates"})[0] == 200
    assert conversation_care.pin(state, sid, True)[0] == 200
    assert conversation_care.trash(state, sid)[0] == 200
    rows, _ = _listing(state)
    assert rows[sid]["trashed_at"] and "run-20261019-one1" not in rows
    assert conversation_care.restore(state, sid)[0] == 200
    rows, projects = _listing(state)
    assert set(rows) == {sid} and set(conv.read_all(root)["conversations"]) == {sid}
    assert (rows[sid]["title"], rows[sid]["project_id"], rows[sid]["pinned"], rows[sid]["trashed_at"]) == \
        ("Faster dates", pid, True, "")
    assert projects[pid]["members"] == 1
    assert conversation_list.post(state, f"/api/project/{pid}/delete", {})[0] == 200
    rows, _ = _listing(state)
    assert rows[sid]["project_id"] == "" and spec_session.path_for(root, sid).is_file()


# Projects, membership, titles, the collapsed state and the settings are read back the same by a
# new server process (a new UIState with nothing in memory), and W-trash fields set through
# update() keep the others.
def test_projects_and_titles_survive_a_restart(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/keep.git")
    a = _session(state, "spec-keep-a", "Add caching", repo)
    rows, projects = _listing(state)
    pid = rows[a]["project_id"]
    conv.rename_project(state.tickets_root, pid, "Caching work")
    conv.set_collapsed(state.tickets_root, pid, True)
    conv.set_title(state.tickets_root, a, "Cache layer")
    conv.update(state.tickets_root, a, pinned=True, last_activity="2026-10-19T08:30:00Z")
    conversation_list._RUN_FACTS.clear()
    conversation_list._HEADLINES.clear()
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": state.runs_root})
    again = server.UIState(config, CONFIG, state.tickets_root)
    rows, projects = _listing(again)
    assert projects[pid]["name"] == "Caching work" and projects[pid]["collapsed"] is True
    assert rows[a]["title"] == "Cache layer" and rows[a]["project_id"] == pid
    assert rows[a]["pinned"] is True and rows[a]["last_activity"] == "2026-10-19T08:30:00Z"


# A write that fails between reading and replacing the store (the process killed in the middle)
# leaves the earlier store whole: a conversation moving between projects is in exactly one, a
# project being deleted keeps its members, and a damaged store is kept aside, never overwritten.
def test_a_failed_write_changes_nothing_and_never_duplicates_membership(
        state, tmp_path, monkeypatch):
    root = state.tickets_root
    p1 = conv.create_project(root, "One")["id"]
    p2 = conv.create_project(root, "Two")["id"]
    conv.set_project(root, "spec-x1", p1)
    conv.set_project(root, "spec-x2", p1)
    before = conv.store_path(root).read_bytes()
    real = os.replace

    # Fails the replace of the store: the temporary file is written, the rename never happens.
    def crash(src, dst, *a, **k):
        if Path(dst).name == conv.STORE_NAME:
            raise OSError(5, "simulated crash before the rename")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(private_json.os, "replace", crash)
    with pytest.raises(OSError):
        conv.set_project(root, "spec-x1", p2)
    with pytest.raises(OSError):
        conv.delete_project(root, p1)
    assert conversation_list.post(state, f"/api/project/{p1}/delete", {})[0] == 500
    monkeypatch.setattr(private_json.os, "replace", real)
    assert conv.store_path(root).read_bytes() == before
    store = conv.read_all(root)
    members = {pid: sorted(c for c, r in store["conversations"].items() if r["project_id"] == pid)
               for pid in store["projects"]}
    assert members == {p1: ["spec-x1", "spec-x2"], p2: []}
    assert not [p for p in Path(root).iterdir() if p.name.startswith(".tmp-")]
    conv.store_path(root).write_text("{not json")
    assert conv.read_all(root)["problem"] and conv.read_all(root)["projects"] == {}
    conv.create_project(root, "Fresh")
    kept = [p for p in Path(root).iterdir() if p.name.startswith(conv.STORE_NAME + ".damaged-")]
    assert len(kept) == 1 and kept[0].read_text() == "{not json"


# A project shares context by default (a new one, and one written before the setting existed),
# and so does a conversation; the two POST routes save a change that a later read (a restart)
# keeps, the listing carries both fields, a value that is not true or false and an unknown
# project are refused, and turning sharing off deletes nothing (the derived index and the
# person's knowledge overrides stay).
def test_context_sharing_settings_default_on_persist_and_delete_nothing(state, tmp_path):
    root = state.tickets_root
    a = _session(state, "spec-shr1", "Add a word counter", tmp_path / "nowhere-a")
    pid = conv.create_project(root, "Text tools")["id"]
    assert conv.read_all(root)["projects"][pid]["share_context"] is True
    assert conv.get(root, a)["use_context"] is True
    conv.set_project(root, a, pid)
    # A store written before the fields existed reads them as on.
    raw = json.loads(conv.store_path(root).read_text())
    raw["projects"][pid].pop("share_context")
    raw["conversations"][a].pop("use_context")
    conv.store_path(root).write_text(json.dumps(raw))
    assert conv.read_all(root)["projects"][pid]["share_context"] is True
    assert conv.get(root, a)["use_context"] is True
    index = Path(root) / "context" / "index.sqlite3"
    index.parent.mkdir(parents=True)
    index.write_bytes(b"derived")
    (Path(root) / "project_knowledge.json").write_text('{"v": 1, "overrides": {}}')
    code, out = conversation_list.post(state, f"/api/project/{pid}/context",
                                       {"share_context": False})
    assert code == 200 and out["project"]["share_context"] is False
    code, out = conversation_list.post(state, f"/api/conversation/{a}/context",
                                       {"use_context": False, "kind": "session"})
    assert code == 200 and out["conversation"]["use_context"] is False
    again = conv.read_all(root)
    assert again["projects"][pid]["share_context"] is False
    assert again["conversations"][a]["use_context"] is False
    rows, projects = _listing(state)
    assert rows[a]["use_context"] is False and projects[pid]["share_context"] is False
    assert index.read_bytes() == b"derived"
    assert (Path(root) / "project_knowledge.json").is_file()
    for body in ({"share_context": "no"}, {"share_context": None}, {}):
        assert conversation_list.post(state, f"/api/project/{pid}/context", body)[0] == 422
    assert conversation_list.post(state, f"/api/conversation/{a}/context",
                                  {"use_context": 1})[0] == 422
    assert conversation_list.post(state, "/api/project/prj-0000000000/context",
                                  {"share_context": True})[0] == 422
    assert conversation_list.post(state, "/api/conversation/../x/context",
                                  {"use_context": True})[0] == 422
    assert conv.read_all(root)["projects"][pid]["share_context"] is False
    assert conversation_list.post(state, f"/api/project/{pid}/context",
                                  {"share_context": True})[1]["project"]["share_context"] is True


# A clarification (or any new related record) takes its origin's "Use project context" when the
# relation is first recorded; a later choice of its own is kept when the relation is recorded
# again. A damaged store keeps its file aside and the setters write a fresh one.
def test_a_related_conversation_inherits_use_context_and_a_damaged_store_is_kept(state, tmp_path):
    root = state.tickets_root
    pid = conv.create_project(root, "Stats")["id"]
    conv.set_project(root, "spec-orig2", pid)
    conv.set_use_context(root, "spec-orig2", False)
    rec = conv.relate(root, "spec-clar2", relation="clarification", of_kind="run",
                      of_id="run-x2", origin="spec-orig2")
    assert rec["use_context"] is False and rec["project_id"] == pid
    conv.set_use_context(root, "spec-clar2", True)
    rec = conv.relate(root, "spec-clar2", relation="clarification", of_kind="run",
                      of_id="run-x2", origin="spec-orig2")
    assert rec["use_context"] is True
    on = conv.relate(root, "spec-clar3", relation="clarification", of_kind="run",
                     of_id="run-x3", origin="spec-other")
    assert on["use_context"] is True
    conv.store_path(root).write_text("{not json")
    assert conv.read_all(root)["problem"]
    with pytest.raises(conv.ConversationError):
        conv.set_sharing(root, pid, False)
    kept = [p for p in Path(root).iterdir() if p.name.startswith(conv.STORE_NAME + ".damaged-")]
    assert len(kept) == 1 and kept[0].read_text() == "{not json"
    assert conv.set_use_context(root, "spec-orig2", True)["use_context"] is True


# A workflow draft (a conversation with Designer) belongs to no repository: it is grouped
# into the Workflow drafts folder whatever repository is selected, a draft that once
# inherited the then-selected repository's project is moved there by the same read, the
# placement a turn makes keeps a draft out of a repository's project, and a draft the
# person moved somewhere stays where they put it.
def test_workflow_drafts_belong_to_no_repository(state, tmp_path):
    nest = _checkout(tmp_path / "one" / "nest1", "https://github.com/Octo-Org/NEST1.git")
    # An ordinary conversation in that repository: that repository's project.
    plain = _session(state, "spec-plain", "Fix the parser", nest)
    # A draft made now, with no repository at all.
    fresh = _session(state, "spec-draft-new", "Design a test workflow", "", designer={"workflow": ""})
    rows, projects = _listing(state)
    drafts = next(p["id"] for p in projects.values() if p["name"] == "Workflow drafts")
    assert rows[plain]["project_id"] == next(p["id"] for p in projects.values()
                                             if p["name"] == "NEST1")
    assert rows[fresh]["project_id"] == drafts, "a draft carries no repository"
    assert not projects[drafts].get("repo") and not projects[drafts].get("workspace")

    # Before drafts stopped carrying one, a turn placed a draft by the repository that
    # happened to be selected (the placement then had no Designer mark); the next read
    # moves it back to the Workflow drafts folder.
    stray = _session(state, "spec-draft-stray", "Design an older workflow", nest,
                     designer={"workflow": ""})
    conv.group(state.tickets_root, [{"id": stray, "kind": "session",
                                     "repo": "Octo-Org/NEST1", "workspace": ""}])
    before = conv.read_all(state.tickets_root)["conversations"][stray]
    assert before["signal"] == "repo:octo-org/nest1", before
    rows, _ = _listing(state)
    assert rows[stray]["project_id"] == drafts, "an inherited repository is not kept"
    assert conv.read_all(state.tickets_root)["conversations"][stray]["signal"] == "designer"

    # The placement a turn makes sends a draft to the drafts folder even while its record
    # still names a repository, so it never lands in that repository's project first.
    from harness.context import project_context

    turn = spec_session.Session(session_id="spec-draft-turn", objective="Design another workflow",
                                repo_path=str(nest), designer={"workflow": ""})
    assert project_context.place_for_turn(state, turn) == drafts

    # A draft a person moved to a project of their own keeps its place.
    own = conversation_list.post(state, "/api/projects", {"name": "Mine"})[1]["project"]
    conversation_list.post(state, f"/api/conversation/{fresh}/move", {"project_id": own["id"]})
    rows, _ = _listing(state)
    assert rows[fresh]["project_id"] == own["id"]
