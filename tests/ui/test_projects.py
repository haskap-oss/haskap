# tests/ui/test_projects.py
# Purpose: Checks Projects and conversation metadata: create, rename, move and delete projects,
#   automatic grouping on strong signals only, manual decisions kept, titles, relations,
#   persistence across a restart and a failed write that changes nothing; the context sharing
#   settings (a project's "Share context between conversations", a conversation's "Use project
#   context"): defaults, persistence, refusals, inheritance and a damaged store.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_projects_ui.py (_checkout,
#   _planner).
# Every conversation and run here is a synthetic record in the test's own folders: conversations
# with Haskap saved in Haskap's conversation store, runs as the few audit records the list reads,
# and checkouts that are empty git folders whose origin names a GitHub repository (nothing is
# fetched). The list is built the way GET /api/conversations builds it
# (harness.ui.conversation_list.listing on a UIState); changes go through the POST routes'
# function (conversation_list.post) and harness.record.conversations.

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from harness.config import load_config
from harness.haskap_agents import conversation
from harness.record import conversations as conv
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


# Saves a conversation with Haskap cid asking objective, started on the project at repo (none
# when repo is "").
# Returns: cid.
def _planner(state, cid: str, objective: str, repo: Path | str) -> str:
    folder = conversation.store()
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"id": cid, "kind": "planner", "version": 1, "request": objective, "messages": [],
           "runs": [], "created": 1.0, "updated": 1.0, "state": "open"}
    if repo:
        doc["project"] = {"name": Path(repo).name, "path": str(repo)}
    (folder / f"{cid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return cid


# Writes run run_id's audit log with the records the list reads: its start, its working copy's
# origin and, for a revision, the run it revises.
def _run(state, run_id: str, objective: str = "", origin: Path | str = "", *,
         resumed_from: str = "", revision_of: str = "", ticket: str = "") -> str:
    d = Path(state.runs_root) / run_id
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"event": "run_start", "ts": "2026-10-19T08:00:00+00:00", "objective": objective,
             "ticket_path": ticket, "resumed_from": resumed_from or revision_of}]
    if revision_of:
        rows.append({"event": "revision_started", "parent_run_id": revision_of, "revision": 2})
    if origin:
        rows.append({"event": "working_copy", "origin": str(origin), "path": "", "base_sha": "",
                     "reused": False})
    # A run that ended (its run_end): Trash holds back a conversation whose run is still going.
    rows.append({"event": "run_end", "ts": "2026-10-19T09:00:00+00:00"})
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return run_id


# Returns: The light list by conversation id, and its projects by id.
def _listing(state) -> tuple[dict, dict]:
    out = conversation_list.listing(state)
    return {c["id"]: c for c in out["conversations"]}, {p["id"]: p for p in out["projects"]}


# A project is created, renamed, given two conversations and deleted: its conversations go to
# Ungrouped as a manual decision, nothing in their own records changes, and a name that is empty
# or too long is refused.
def test_a_project_is_created_renamed_and_deleted_without_deleting_its_conversations(
        state, tmp_path):
    a = _planner(state, "planner-aaaa", "Add a word counter", tmp_path / "nowhere-a")
    b = _planner(state, "planner-bbbb", "Fix the paginator", tmp_path / "nowhere-b")
    before = {c: (conversation.store() / f"{c}.json").read_bytes() for c in (a, b)}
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
    assert {c: (conversation.store() / f"{c}.json").read_bytes() for c in (a, b)} == before, \
        "a conversation's own record was changed"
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
    a = _planner(state, "planner-a1", "Count words", one)
    b = _planner(state, "planner-b2", "Count lines", two)
    c = _planner(state, "planner-c3", "Tidy the README", local)
    d = _planner(state, "planner-d4", "Something else", tmp_path / "gone")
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
    _planner(state, "planner-e5", "Count characters", one)
    rows, again = _listing(state)
    assert len(again) == 2 and rows["planner-e5"]["project_id"] == p["id"]


# A person's decision is kept through new automatic signals: a conversation taken out of its
# project stays Ungrouped, one moved into a project of the person's stays there, a renamed one
# keeps its name, one placed (or taken out) before Haskap first saw its repository is never
# grouped, and a new conversation of the same repository goes to the person's project, which took
# the repository from the automatic one (removed once empty). With automatic grouping off, a new
# conversation is not grouped.
def test_a_manual_choice_survives_new_automatic_signals(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/app.git")
    a = _planner(state, "planner-man-a", "Add login", repo)
    b = _planner(state, "planner-man-b", "Add logout", repo)
    mine = conv.create_project(state.tickets_root, "My work")["id"]
    early = _planner(state, "planner-man-early", "Add a sign-up form", repo)
    out = _planner(state, "planner-man-out", "Add a password reset", repo)
    conv.set_project(state.tickets_root, early, mine)
    conv.set_project(state.tickets_root, out, "")
    rows, _ = _listing(state)
    auto = rows[a]["project_id"]
    assert auto and auto != mine and rows[b]["project_id"] == auto
    assert rows[early]["project_id"] == mine and rows[out]["project_id"] == "", rows
    conv.set_project(state.tickets_root, a, "")
    conv.set_project(state.tickets_root, b, mine)
    conv.set_title(state.tickets_root, b, "Logout button")
    _planner(state, "planner-man-c", "Add a profile page", repo)
    for _ in range(2):
        rows, _ = _listing(state)
    assert rows[a]["project_id"] == "" and rows[a]["project_source"] == "manual"
    assert rows[b]["project_id"] == mine and rows[b]["title"] == "Logout button"
    assert rows["planner-man-c"]["project_id"] == mine
    assert auto not in conv.read_all(state.tickets_root)["projects"]
    assert conversation_list.post(state, "/api/projects/settings", {"auto_group": "no"})[0] == 422
    assert conversation_list.post(state, "/api/projects/settings",
                                  {"auto_group": False})[1]["settings"]["auto_group"] is False
    _planner(state, "planner-man-d", "Add a settings page", repo)
    rows, _ = _listing(state)
    assert rows["planner-man-d"]["project_id"] == "" and rows["planner-man-d"]["project_source"] == ""


# Deleting an automatic project is the person's decision: a later conversation of that
# repository stays Ungrouped and no project is made for it again, also after a restart. Moving one
# of its conversations into a project the person made gives that project the repository, and the
# next conversation of it is grouped there, with those made in the meantime.
def test_a_deleted_automatic_project_is_not_made_again(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/notes.git")
    a = _planner(state, "planner-del-a", "Add tags", repo)
    rows, projects = _listing(state)
    pid = rows[a]["project_id"]
    assert projects[pid]["repo"] == "octo/notes"
    conv.delete_project(state.tickets_root, pid)
    b = _planner(state, "planner-del-b", "Add search", repo)
    d = _planner(state, "planner-del-d", "Add sorting", repo)
    for _ in range(2):
        rows, projects = _listing(state)
    assert projects == {} and rows[b]["project_id"] == "" and rows[b]["project_source"] == ""
    assert rows[d]["project_id"] == ""
    assert conv.read_all(state.tickets_root)["declined"] == ["repo:octo/notes"]
    mine = conv.create_project(state.tickets_root, "Notes app")["id"]
    conv.set_project(state.tickets_root, b, mine)
    c = _planner(state, "planner-del-c", "Add export", repo)
    rows, projects = _listing(state)
    assert list(projects) == [mine] and projects[mine]["repo"] == "octo/notes"
    assert rows[c]["project_id"] == mine and rows[c]["project_source"] == "auto"
    # One made while it was declined and never placed goes there too; the deleted project's own
    # conversation stays where its deletion put it.
    assert rows[d]["project_id"] == mine and rows[d]["project_source"] == "auto"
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
    a = _planner(state, "planner-ad-a", "Add a widget", repo)
    b = _planner(state, "planner-ad-b", "Add a gadget", repo)
    d = _planner(state, "planner-ad-d", "Add a gear", other)
    rows, projects = _listing(state)
    auto, gears = rows[a]["project_id"], rows[d]["project_id"]
    assert projects[auto]["repo"] == "acme/widgets" and projects[auto]["source"] == "auto"
    mine = conv.create_project(root, "widgets")["id"]
    spare = conv.create_project(root, "Spare")["id"]
    conv.set_project(root, a, mine)
    store = conv.read_all(root)
    assert store["projects"][mine]["repo"] == "acme/widgets"
    assert store["projects"][auto]["repo"] == "" and store["conversations"][b]["project_id"] == auto
    c = _planner(state, "planner-ad-c", "Add a sprocket", repo)
    rows, projects = _listing(state)
    assert rows[c]["project_id"] == mine and rows[c]["project_source"] == "auto"
    conv.set_project(root, b, "")
    store = conv.read_all(root)
    assert auto not in store["projects"] and store["declined"] == []
    assert store["projects"][spare]["source"] == "manual", "an empty project of the person's stays"
    conv.set_project(root, c, spare)
    assert conv.read_all(root)["projects"][spare]["repo"] == "", "a key was taken from the person"
    e = _planner(state, "planner-ad-e", "Add a lever", repo)
    assert _listing(state)[0][e]["project_id"] == mine
    conv.update(root, d, trashed_at="2026-10-19T09:00:00Z")
    rows, projects = _listing(state)
    assert gears in projects and projects[gears]["members"] == 0
    conv.forget(root, d)
    assert gears not in conv.read_all(root)["projects"]
    assert conv.read_all(root)["declined"] == []


# A long chain may arrive newest first. Count id lookups instead of timing the test.
def test_group_follows_a_reversed_chain_without_rescanning_it(tmp_path):
    class Run(dict):
        reads = 0

        # Count how often grouping goes back to a run for its id.
        def __getitem__(self, key):
            if key == "id":
                Run.reads += 1
            return super().__getitem__(key)

    ids = [f"run-{i}" for i in range(100)]
    found = [Run(id=cid, kind="run", origin=parent, relation="resumed",
                 of={"kind": "run", "id": parent}) for parent, cid in itertools.pairwise(ids)]
    found.reverse()
    found.append(Run(id=ids[0], kind="run", repo="octo/calc"))
    assert conv.group(tmp_path, found) == ids
    assert Run.reads < 30 * len(ids)
    recs = conv.read_all(tmp_path)["conversations"]
    assert len({recs[cid]["project_id"] for cid in ids}) == 1
    assert conv.group(tmp_path, found) == []


# Previously recorded relations follow a newly grouped origin. Cycles stay ungrouped.
def test_group_follows_known_relations_when_the_origin_gains_a_project(tmp_path):
    links = [{"id": cid, "kind": "run", "origin": parent, "relation": "resumed",
              "of": {"kind": "run", "id": parent}}
             for cid, parent in (("end", "mid"), ("mid", "start"), ("a", "b"), ("b", "a"))]
    assert conv.group(tmp_path, links) == []
    links.append({"id": "start", "kind": "run", "repo": "octo/calc"})
    assert conv.group(tmp_path, links) == ["start", "mid", "end"]
    recs = conv.read_all(tmp_path)["conversations"]
    assert recs["end"]["project_id"] == recs["start"]["project_id"]
    assert not recs["a"]["project_id"] and not recs["b"]["project_id"]


# A revision run and a resumed run started with no conversation join the project of the run they
# came from and record that relation, even when their own working copy names no repository.
def test_revision_and_resumed_runs_join_the_original_project(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/calc.git")
    first = _run(state, "run-orig01", "Add a total() helper", repo)
    rev = _run(state, "run-rev002", "Add a total() helper", "", revision_of=first)
    resumed = _run(state, "run-res003", "Add a total() helper", "", resumed_from=rev)
    rows, projects = _listing(state)
    pid = rows[first]["project_id"]
    assert pid and projects[pid]["repo"] == "octo/calc"
    assert rows[rev]["project_id"] == pid and rows[resumed]["project_id"] == pid
    assert [(r["kind"], r["of"]["id"]) for r in rows[rev]["relations"]] == [("revision", first)]
    assert rows[rev]["relations"][0]["title"] == "Add a total() helper"
    assert [(r["kind"], r["of"]["id"]) for r in rows[resumed]["relations"]] == [("resumed", rev)]
    assert {x["id"] for x in rows[first]["related"]} == {rev}


# Titles are concise and from the task's request (a ticket's headline only without one): a long
# one with no late clause end is cut at a word with an ellipsis, never a run id, and an empty title
# puts the automatic one back.
def test_titles_come_from_the_task_and_are_never_ids(state, tmp_path):
    assert conv.title_of("# T-12: Implement text statistics.\n\nmore") == "Implement text statistics"
    long = ("Refactor the parser module so that every tokenizer branch reports its position "
            "and the error messages name the line")
    cut = conv.request_title(long)
    assert len(cut) <= conv.REQUEST_TITLE_MAX and cut.endswith("…") and long.startswith(cut[:-1])
    assert long[len(cut) - 1] == " "
    quoted = conv.request_title('Rename the "Old reports [draft]" page, then check that every link in the project still leads to it')
    assert quoted == 'Rename the "Old reports [draft]" page' or quoted.endswith("…")
    assert conv.request_title('Write "' + "very long words " * 6).endswith('…"')
    rid = _run(state, "run-long01", long, "")
    bare = _run(state, "run-noname", "", "")
    rows, _ = _listing(state)
    assert rows[rid]["title"] == cut
    assert rows[bare]["title"] == "Untitled conversation"
    conv.set_title(state.tickets_root, rid, "Parser errors", kind="run")
    assert _listing(state)[0][rid]["title"] == "Parser errors"
    conv.set_title(state.tickets_root, rid, "", kind="run")
    assert _listing(state)[0][rid]["title"] == cut


# One record per conversation, also after it is renamed, moved, pinned, moved to Trash and
# restored; Restore puts it back in its project with its pin, and deleting the project deletes no
# conversation.
def test_a_conversation_and_its_runs_are_one_record_through_every_change(state, tmp_path):
    from harness.ui import conversation_care

    root = state.tickets_root
    sid = _planner(state, "planner-one", "Speed up the date parser", tmp_path / "nowhere")
    pid = conv.create_project(root, "Parsers")["id"]
    assert conversation_list.post(state, f"/api/conversation/{sid}/move", {"project_id": pid})[0] == 200
    assert conversation_list.post(state, f"/api/conversation/{sid}/rename", {"title": "Faster dates"})[0] == 200
    assert conversation_care.pin(state, sid, True)[0] == 200
    assert conversation_care.trash(state, sid)[0] == 200
    rows, _ = _listing(state)
    assert rows[sid]["trashed_at"]
    assert conversation_care.restore(state, sid)[0] == 200
    rows, projects = _listing(state)
    assert set(rows) == {sid} and set(conv.read_all(root)["conversations"]) == {sid}
    assert (rows[sid]["title"], rows[sid]["project_id"], rows[sid]["pinned"], rows[sid]["trashed_at"]) == \
        ("Faster dates", pid, True, "")
    assert projects[pid]["members"] == 1
    assert conversation_list.post(state, f"/api/project/{pid}/delete", {})[0] == 200
    rows, _ = _listing(state)
    assert rows[sid]["project_id"] == "" and (conversation.store() / f"{sid}.json").is_file()


# Projects, membership, titles, the collapsed state and the settings are read back the same by a
# new server process (a new UIState with nothing in memory), and W-trash fields set through
# update() keep the others.
def test_projects_and_titles_survive_a_restart(state, tmp_path):
    repo = _checkout(tmp_path / "repo", "https://github.com/octo/keep.git")
    a = _planner(state, "planner-keep-a", "Add caching", repo)
    rows, projects = _listing(state)
    pid = rows[a]["project_id"]
    conv.rename_project(state.tickets_root, pid, "Caching work")
    conv.set_collapsed(state.tickets_root, pid, True)
    conv.set_title(state.tickets_root, a, "Cache layer")
    conv.update(state.tickets_root, a, pinned=True, last_activity="2026-10-19T08:30:00Z")
    conversation_list._LIST.forget()
    config = load_config(CONFIG, mode="trial").model_copy(update={"runs_root": state.runs_root})
    again = server.UIState(config, CONFIG, state.tickets_root)
    rows, projects = _listing(again)
    assert projects[pid]["name"] == "Caching work" and projects[pid]["collapsed"] is True
    assert rows[a]["title"] == "Cache layer" and rows[a]["project_id"] == pid
    assert rows[a]["pinned"] is True and rows[a]["last_activity"] == "2026-10-19T08:30:00Z"


# Reading a damaged file leaves it alone. The next edit keeps its exact bytes for recovery.
@pytest.mark.parametrize("data", [
    b'{"v":1,"projects":{"name":"\xff"}}',
    b'{"v":1,"projects":["unexpected"]}',
    b'{"v":1,"conversations":"unexpected"}',
    b'{"v":1,"declined":42}',
])
def test_damaged_conversation_store_is_preserved_on_the_next_edit(tmp_path, data):
    path = conv.store_path(tmp_path)
    path.write_bytes(data)
    store = conv.read_all(tmp_path)
    assert store["problem"] and not store["projects"] and not store["conversations"]
    assert path.read_bytes() == data
    pid = conv.create_project(tmp_path, "Fresh")["id"]
    assert conv.read_all(tmp_path)["projects"][pid]["name"] == "Fresh"
    assert [p.read_bytes() for p in tmp_path.glob("conversations.json.damaged-*")] == [data]


# A store nested deeper than Haskap follows is not damaged: it is neither read nor written, and stays where it is.
def test_a_store_nested_too_deep_is_left_where_it_is(tmp_path):
    path = conv.store_path(tmp_path)
    data = '{"v": 1, "settings": {"x": ' + "[" * 200_000 + "]" * 200_000 + "}}"
    path.write_text(data)
    assert "too deeply" in conv.read_all(tmp_path)["problem"]
    with pytest.raises(conv.ConversationError, match="too deeply"):
        conv.create_project(tmp_path, "Fresh")
    assert path.read_text() == data and not list(tmp_path.glob("*damaged*"))


# A broken list of related runs affects only that field, even across a later edit.
def test_bad_relations_keep_the_conversation_title_and_pin(tmp_path):
    conv.store_path(tmp_path).write_text(json.dumps({
        "v": 1, "projects": None, "declined": None, "conversations": {"planner-one": {
            "title": "My title", "title_source": "user", "pinned": True, "relations": 42}}}))
    conv.create_project(tmp_path, "Fresh")
    row = conv.get(tmp_path, "planner-one")
    assert row["title"] == "My title" and row["pinned"] and row["relations"] == []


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
    conv.store_path(root).write_text("{not json", encoding="utf-8")
    assert conv.read_all(root)["problem"] and conv.read_all(root)["projects"] == {}
    conv.create_project(root, "Fresh")
    kept = [p for p in Path(root).iterdir() if p.name.startswith(conv.STORE_NAME + ".damaged-")]
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"


# A project shares context by default (a new one, and one written before the setting existed),
# and so does a conversation; the two POST routes save a change that a later read (a restart)
# keeps, the listing carries both fields, a value that is not true or false and an unknown
# project are refused, and turning sharing off deletes nothing (the derived index and the
# person's knowledge overrides stay).
def test_context_sharing_settings_default_on_persist_and_delete_nothing(state, tmp_path):
    root = state.tickets_root
    a = _planner(state, "planner-shr1", "Add a word counter", tmp_path / "nowhere-a")
    pid = conv.create_project(root, "Text tools")["id"]
    assert conv.read_all(root)["projects"][pid]["share_context"] is True
    assert conv.get(root, a)["use_context"] is True
    conv.set_project(root, a, pid)
    # A store written before the fields existed reads them as on.
    raw = json.loads(conv.store_path(root).read_text(encoding="utf-8"))
    raw["projects"][pid].pop("share_context")
    raw["conversations"][a].pop("use_context")
    conv.store_path(root).write_text(json.dumps(raw), encoding="utf-8")
    assert conv.read_all(root)["projects"][pid]["share_context"] is True
    assert conv.get(root, a)["use_context"] is True
    index = Path(root) / "context" / "index.sqlite3"
    index.parent.mkdir(parents=True)
    index.write_bytes(b"derived")
    (Path(root) / "project_knowledge.json").write_text('{"v": 1, "overrides": {}}', encoding="utf-8")
    code, out = conversation_list.post(state, f"/api/project/{pid}/context",
                                       {"share_context": False})
    assert code == 200 and out["project"]["share_context"] is False
    code, out = conversation_list.post(state, f"/api/conversation/{a}/context",
                                       {"use_context": False, "kind": "planner"})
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
    conv.store_path(root).write_text("{not json", encoding="utf-8")
    assert conv.read_all(root)["problem"]
    with pytest.raises(conv.ConversationError):
        conv.set_sharing(root, pid, False)
    kept = [p for p in Path(root).iterdir() if p.name.startswith(conv.STORE_NAME + ".damaged-")]
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "{not json"
    assert conv.set_use_context(root, "spec-orig2", True)["use_context"] is True


# While the folders of projects are looked at, which can be on a disk that does not answer, the rest of Haskap goes on.
@pytest.mark.skipif(sys.platform == "win32", reason="Links take a right there that a test does not have")
def test_other_work_goes_on_while_a_projects_folder_is_looked_at(state, tmp_path):
    # (Folders behind links that each go a long way round: looking at them takes long on any disk. Linux follows 40 at most,
    #   and counts some twice while other programs work.)
    links, round_about = tmp_path / "links", "./" * 1900
    links.mkdir()
    _checkout(tmp_path / "work")
    (links / "way0").symlink_to(tmp_path / "work")
    for i in range(1, 18):
        (links / f"way{i}").symlink_to(f"{round_about}way{i - 1}")
    places = []
    for i in range(800):
        places.append(str(links / f"place{i}"))
        Path(places[-1]).symlink_to(f"{round_about}way17")
        _planner(state, f"planner-{i:08x}", "Look", places[-1])
    began, ended, ticks = threading.Event(), threading.Event(), []

    def work():
        while not ended.is_set():
            ticks.append(time.perf_counter())
            began.set()
            time.sleep(0.001)

    other = threading.Thread(target=work, daemon=True)
    other.start()
    began.wait(10)
    start = time.perf_counter()
    known = {place: {"repo": "me/work"} for place in places}
    rows = conversation_list._LIST.planners(conversation.store(), known, lambda _path: "")
    took = time.perf_counter() - start
    during = sum(start <= at <= start + took for at in ticks)
    ended.set()
    other.join(10)
    assert {(r["repo"], r["workspace"]) for r in rows} == {("me/work", str((tmp_path / "work").resolve()))}
    assert len(rows) == 800 and took > 0.05, "the folders are looked at too fast for this test to say anything"
    assert during > took * 100, f"the other work went on {during} times in {took:.3f} s"


# A named pipe in the place of a conversation's record is passed over: nobody waits for what is never written.
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="There are no named pipes in folders here")
def test_a_pipe_in_place_of_a_record_holds_no_list(state):
    _planner(state, "planner-aaaaaaaa", "Look", "")
    os.mkfifo(conversation.store() / "planner-bbbbbbbb.json")
    got = []
    asked = threading.Thread(target=lambda: got.append((conversation.listing("planner"), _listing(state)[0])), daemon=True)
    asked.start()
    asked.join(20)
    assert got, "the lists wait for a pipe"
    assert [r["id"] for r in got[0][0]] == ["planner-aaaaaaaa"] and list(got[0][1]) == ["planner-aaaaaaaa"]


# Returns: The sidebar's lists: the conversations with Haskap by id, and every conversation's and run's title by id.
def _sidebar(state) -> tuple[dict, dict]:
    rows = conversation.listing("planner")
    json.dumps(rows, allow_nan=False)
    return {r["id"]: r for r in rows}, {cid: c["title"] for cid, c in _listing(state)[0].items()}


# A conversation whose record holds something of another type than Haskap writes there loses that part, and its row says so;
# the others are listed as ever.
@pytest.mark.parametrize("wrong", [
    '"project": "x"', '"project": {"path": 7}', '"task": "x"', '"task": {"title": ["x"]}', '"workflow": 5', '"updated": "x"',
    '"updated": NaN', '"updated": 1e300', '"updated": {"a": 1}', '"created": "x"', '"created": -1e999', '"runs": 5',
    '"runs": ["x"]', '"runs": [{"run_id": "r", "at": "x"}]', '"messages": 5', '"messages": {"a": 1}', '"guests": "x"', '"state": 5', '"kind": ["x"]',
    '"connection": {"a": NaN}', '"request": {"a": 1}', '"id": 5',
])
def test_a_wrong_type_in_one_record_takes_away_only_that_part(state, tmp_path, wrong):
    _planner(state, "planner-aaaaaaaa", "Look", _checkout(tmp_path / "work", "https://github.com/me/work.git"))
    before = _sidebar(state)
    whole = {"id": '"planner-bbbbbbbb"', "kind": '"planner"', "request": '"Hello"', "messages": "[]", "runs": "[]",
             "created": "1.0", "updated": "2.0", "state": '"open"', "damaged": "true"}
    record = conversation.store() / "planner-bbbbbbbb.json"
    record.write_text("{" + ", ".join(f'"{k}": {v}' for k, v in whole.items()) + "}", encoding="utf-8")
    rows, _ = _sidebar(state)
    assert list(rows) == ["planner-bbbbbbbb", "planner-aaaaaaaa"] and not any("damaged" in r for r in rows.values())
    key = wrong.split('"')[1]
    parts = [f'"{k}": {v}' for k, v in whole.items() if k not in (key, "damaged")]
    record.write_text("{" + ", ".join([*parts, wrong]) + "}  ", encoding="utf-8")
    rows, titles = _sidebar(state)
    hurt = rows.pop("planner-bbbbbbbb")
    assert rows == before[0] and titles.pop("planner-bbbbbbbb") == "" and titles == before[1]
    assert hurt["damaged"] is True and hurt["title"] == ("" if key == "request" else "Hello")
    assert all(hurt[k] is None or isinstance(hurt[k], float) for k in ("created", "updated"))


# A record too deep to be read, and runs whose logs name files and folders no system has, do not take the list away either.
def test_records_no_system_could_use_leave_the_list_whole(state):
    _planner(state, "planner-aaaaaaaa", "Look", "")
    (conversation.store() / "planner-bbbbbbbb.json").write_text('{"state": ' + "[" * 200_000 + "]" * 200_000 + "}", encoding="utf-8")
    _run(state, "run-good", "Add a theme")
    odd = {"run-half": {"ticket_path": "/x/\ud800"}, "run-zero": {"ticket_path": "/x/\0"}, "run-number": {"ticket_path": 7},
           "run-request": {"objective": {"a": [1, None]}, "ticket_path": ""}}
    for rid, told in odd.items():
        folder = Path(state.runs_root) / rid
        folder.mkdir()
        lines = [json.dumps({"event": "run_start", "objective": "", **told}), '{"event": "working_copy", "origin": "/x/\\ud800"}',
                 '{"event": "revision_started", "parent_run_id": "run-good", "revision": 1e999}',
                 '{"event": "run_failed", "a": ' + "[" * 200_000 + "]" * 200_000 + "}", '{"event": "control_reattached"}']
        (folder / "audit.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    rows, titles = _sidebar(state)
    assert list(rows) == ["planner-aaaaaaaa"] and titles["run-good"] == "Add a theme"
    assert set(titles) == {"planner-aaaaaaaa", "run-good", *odd}
    assert titles["run-half"] == titles["run-zero"] == titles["run-number"] == "Untitled conversation"
    facts = conversation_list.run_facts(Path(state.runs_root) / "run-half")
    assert facts["revision_of"] == "run-good" and facts["revision"] == 0 and facts["reattached"] is True


# A run's log that grows while several lists are made at once is read on by all of them, not from its beginning again.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="what was read is counted by Linux")
def test_a_growing_log_is_not_read_again_by_lists_made_at_once(state):
    run = Path(state.runs_root) / "run-long"
    run.mkdir(parents=True)
    line = json.dumps({"event": "other", "x": "y" * 900}) + "\n"
    log = run / "audit.jsonl"
    log.write_text(json.dumps({"event": "run_start", "objective": "Look", "ts": "2027-01-01T00:00:00Z"}) + "\n" + line * 4000)
    conversation_list._LIST.forget()
    until, read = time.monotonic() + 1.5, lambda: int(Path("/proc/self/io").read_text().split()[1])
    size, before, lists = log.stat().st_size, read(), []

    def looks():
        while time.monotonic() < until:
            lists.append(conversation_list.run_facts(run))

    threads = [threading.Thread(target=looks) for _ in range(4)]
    for one in threads:
        one.start()
    with log.open("a", encoding="utf-8") as grows:
        while time.monotonic() < until:
            grows.write('{"event": "other"}\n')
            grows.flush()
            time.sleep(0.0005)
    for one in threads:
        one.join()
    # (Each may have read it whole once, before any had.)
    assert read() - before < 8 * size, f"{(read() - before) / size:.0f} times the log was read for {len(lists)} lists"



# However many runs there are, the lists let the rest of Haskap go first a few times and not once a run: beside a thread
# that calculates each time would be a wait.
def test_the_lists_do_not_wait_for_their_turn_at_every_run(state, tmp_path):
    from tests.support import turns

    repo = _checkout(tmp_path / "project")

    def waits(total: int) -> int:
        for i in range(total):
            # (Every other one is named by its ticket alone.)
            ticket = tmp_path / f"{i}.md"
            ticket.write_text(f"# Ticket {i}\n", encoding="utf-8")
            _run(state, f"run-{i}", f"Request {i}" if i % 2 else "", repo, ticket="" if i % 2 else str(ticket))
        # (Nothing is known of them, as after a start.)
        return turns.waited(lambda: conversation_list.listing(state), conversation_list._LIST.forget)

    # (Some of the time is their own work, more on a busy computer; once a run would be 200 times and more.)
    few, many = waits(10), waits(200)
    assert many <= few + 100, f"they waited {few} times for 10 runs and {many} times for 200"
