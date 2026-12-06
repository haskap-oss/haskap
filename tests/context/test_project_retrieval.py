# tests/context/test_project_retrieval.py
# Purpose: Checks project context retrieval (harness.context.project_context): only the asking
#   conversation's own project is searched; Trash, restore, moves, project deletion and the
#   sharing switches act at once; the person's overrides win and never change a run's records;
#   no secret leaves a search, a read or the knowledge view; the knowledge view groups items
#   with their sources.
# Used by: pytest (scripts/run_tests.py collects it).
# Every conversation is a run of its own (tests/support/project_index_world.py: its task and the
# person's change requests), placed in projects with harness.record.conversations; the index is
# the real one (harness.context.project_index) in the test's own folders. No model, provider,
# network or git.

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from harness.context import project_context as pc
from harness.context import project_index, project_knowledge, project_sources
from harness.record import conversations as conv
from tests.support import project_index_world as pw

INTERFACE = "The export endpoint must return RFC 4180 CSV with a header row."


# The test's tickets folder, its run folder and the roots retrieval reads.
@pytest.fixture
def w(tmp_path):
    root, runs = tmp_path / "tickets", tmp_path / "runs"
    root.mkdir()
    runs.mkdir()
    return SimpleNamespace(root=root, runs=runs, roots=[("live", runs)])


# Writes run rid whose task is problem, with the person's change requests (each said on day
#   `day` of October 2026), and puts it in project pid.
# Returns: rid.
def _conv(w, rid: str, problem: str, *requests: str, pid: str = "", day: int = 1) -> str:
    d = pw.task_run(w.runs, rid, problem)
    for n, text in enumerate(requests, 2):
        pw.feedback(d, text, n=n, ts=f"2026-10-{day:02d}T10:00:00+00:00")
    if pid:
        pw.place(w.root, rid, pid)
    return rid


# Brings the whole index up to date (what the server's indexer does in the background).
def _build(w) -> None:
    ix = project_index.Index.open(w.root)
    ix.scan(w.root, w.roots, budget_s=60)
    ix.close()


# Returns: The conversation ids of a search's items.
def _cids(found: dict) -> set[str]:
    return {i["conversation_id"] for i in found.get("items") or []}


# Two projects (and an Ungrouped run) hold the same words: a conversation of P finds only P's,
# in a search, a read and the knowledge view; an Ungrouped one finds nothing.
def test_only_the_conversations_own_project_is_searched(w):
    p = conv.create_project(w.root, "Exports")["id"]
    q = conv.create_project(w.root, "Other team")["id"]
    p1 = _conv(w, "run-p100000001", INTERFACE, pid=p)
    q1 = _conv(w, "run-q100000001", INTERFACE, pid=q)
    u1 = _conv(w, "run-u100000001", INTERFACE)
    cur = _conv(w, "run-cur0000001", "Build a client for the CSV export endpoint", pid=p, day=3)
    found = pc.search(w.root, w.roots, cur, "CSV export endpoint header")
    assert p1 in _cids(found) and not _cids(found) & {q1, u1}, found
    _build(w)
    ix = project_index.Index.open(w.root)
    q_key = next(it["key"] for it in ix.items_of({q1}))
    p_key = next(it["key"] for it in ix.items_of({p1}))
    ix.close()
    assert "error" in pc.detail(w.root, w.roots, cur, pc.ref_of(q_key))
    assert pc.detail(w.root, w.roots, cur, pc.ref_of(p_key))["item"]["conversation_id"] == p1
    assert "error" in pc.detail(w.root, w.roots, cur, "K'; DROP")
    know = json.dumps(pc.knowledge(w.root, w.roots, p))
    assert q1 not in know and u1 not in know
    assert pc.search(w.root, w.roots, u1, "CSV export") == {
        "error": "project context is off: ungrouped"}


# Trash removes a conversation from the context at once, restore brings it back, a move to
# another project removes it and a move back restores it, and deleting the project leaves every
# member Ungrouped with nothing retrieved; no index write is needed for any of it.
def test_trash_restore_moves_and_project_deletion_act_at_once(w):
    p = conv.create_project(w.root, "Exports")["id"]
    q = conv.create_project(w.root, "Elsewhere")["id"]
    p1 = _conv(w, "run-p100000001", INTERFACE, pid=p)
    cur = _conv(w, "run-cur0000001", "Build a client for the CSV export endpoint", pid=p, day=3)

    # Returns: The ids of the conversations a search of cur's finds.
    def found():
        return _cids(pc.search(w.root, w.roots, cur, "CSV export endpoint header row"))
    assert p1 in found()
    conv.update(w.root, p1, kind="run", trashed_at="2026-10-19T00:00:00Z")
    assert p1 not in found()
    _build(w)
    assert p1 not in json.dumps(pc.knowledge(w.root, w.roots, p))
    conv.update(w.root, p1, kind="run", trashed_at="")
    assert p1 in found()
    conv.set_project(w.root, p1, q, kind="run")
    assert p1 not in found()
    conv.set_project(w.root, p1, p, kind="run")
    assert p1 in found()
    conv.update(w.root, cur, kind="run", trashed_at="2026-10-19T00:00:00Z")
    assert pc.search(w.root, w.roots, cur, "CSV") == {"error": "project context is off: trashed"}
    conv.update(w.root, cur, kind="run", trashed_at="")
    conv.delete_project(w.root, p)
    for rid in (cur, p1):
        assert pc.search(w.root, w.roots, rid, "CSV export") == {
            "error": "project context is off: ungrouped"}


# The project's switch and the conversation's switch stop retrieval at once and delete nothing.
def test_sharing_switches(w):
    p = conv.create_project(w.root, "Exports")["id"]
    _conv(w, "run-p100000001", INTERFACE, pid=p)
    cur = _conv(w, "run-cur0000001", "Build a client for the CSV export endpoint", pid=p, day=3)
    assert _cids(pc.search(w.root, w.roots, cur, "CSV export header row"))
    index_file = project_index.path_of(w.root)
    assert index_file.is_file()
    conv.set_sharing(w.root, p, False)
    assert pc.search(w.root, w.roots, cur, "CSV") == {"error": "project context is off: sharing_off"}
    assert index_file.is_file(), "turning sharing off deletes nothing"
    conv.set_use_context(w.root, cur, True, kind="run")
    assert pc.search(w.root, w.roots, cur, "CSV")["error"].endswith("sharing_off")
    conv.set_sharing(w.root, p, True)
    conv.set_use_context(w.root, cur, False, kind="run")
    assert pc.search(w.root, w.roots, cur, "CSV")["error"].endswith("conversation_off")


# The person's overrides: a correction is given in place of the original (never changing the
# run's records), Exclude and Mark outdated keep an item out of a search but in the knowledge
# view, Remove hides it there too unless asked, and clearing brings the original back.
def test_the_persons_overrides_win_and_never_change_the_run(w):
    p = conv.create_project(w.root, "Exports")["id"]
    p1 = _conv(w, "run-p100000001", INTERFACE, pid=p)
    cur = _conv(w, "run-cur0000001", "Build a client for the CSV export endpoint", pid=p, day=3)
    before = (w.runs / p1 / "audit.jsonl").read_bytes()
    key = f"r:{p1}:tk:problem"

    # Returns: cur's search for the interface.
    def find():
        return pc.search(w.root, w.roots, cur, "CSV export endpoint header row RFC")
    assert key in json.dumps(find())
    project_knowledge.set_override(w.root, key, "correct",
                                   text="The CSV export endpoint returns TSV with a header row.",
                                   project_id=p)
    it = next(i for i in find()["items"] if i["key"] == key)
    assert it["text"].startswith("The CSV export endpoint returns TSV")
    assert it["override"] == "corrected" and it["status"] == "user_confirmed"
    for action in ("exclude", "outdated", "remove"):
        project_knowledge.set_override(w.root, key, action, project_id=p)
        assert key not in json.dumps(find()), action
        goals = pc.knowledge(w.root, w.roots, p, group="goals")["groups"]["goals"]["items"]
        if action == "remove":
            assert key not in json.dumps(goals)
            shown = pc.knowledge(w.root, w.roots, p, group="goals", removed=True)
            assert [e["override"] for e in shown["groups"]["goals"]["items"]
                    if e["key"] == key] == ["removed"]
        else:
            [entry] = [e for e in goals if e["key"] == key]
            assert entry["override"] == {"exclude": "excluded", "outdated": "outdated"}[action]
            assert entry["current"] is (action != "outdated")
            assert entry["source"]["link"] == f"#run/{p1}"
    assert project_knowledge.clear(w.root, key)
    assert "RFC 4180" in json.dumps(find())
    assert (w.runs / p1 / "audit.jsonl").read_bytes() == before


# No secret reaches a search, a read or the knowledge view: a key, a GitHub token, a sign-in
# link and a password said in a change request are removed.
def test_no_secret_leaves_retrieval(w):
    secrets = ["sk-ant-api03-" + "Q" * 40, "ghp_" + "A1b2C3d4E5" * 4,
               "https://example.test/#setup=" + "z9" * 16, "hunter2hunter2"]
    p = conv.create_project(w.root, "Exports")["id"]
    p1 = _conv(w, "run-p100000001", "Add the CSV export",
               f"The CSV export uses key {secrets[0]} and token {secrets[1]}; sign in "
               f"at {secrets[2]} with password={secrets[3]}.", pid=p)
    cur = _conv(w, "run-cur0000001", "Build a client for the CSV export", pid=p, day=3)
    project_sources.reset_redactor()
    try:
        _build(w)
        found = pc.search(w.root, w.roots, cur, "CSV export key token")
        read = pc.detail(w.root, w.roots, cur, pc.ref_of(f"r:{p1}:rev2:feedback"))
        know = pc.knowledge(w.root, w.roots, p)
    finally:
        project_sources.reset_redactor()
    blob = json.dumps([found, read, know])
    assert "CSV export" in blob
    for secret in secrets:
        assert secret not in blob, secret


# The knowledge view groups the project's items with their sources: goals (newest first), the
# person's change requests, and nothing from Trash.
def test_the_knowledge_view_groups_items_with_their_sources(w):
    p = conv.create_project(w.root, "Exports")["id"]
    p1 = _conv(w, "run-p100000001", "Add the CSV export", pid=p)
    p2 = _conv(w, "run-p200000001", "Add the JSON export", pid=p, day=2)
    p3 = _conv(w, "run-p300000001", "Old trashed idea", pid=p, day=3)
    conv.update(w.root, p3, kind="run", trashed_at="2026-10-19T00:00:00Z")
    _build(w)
    know = pc.knowledge(w.root, w.roots, p)
    assert know["share_context"] is True and not know["problem"]
    goals = know["groups"]["goals"]["items"]
    assert {e["source"]["conversation_id"] for e in goals} == {p1, p2}
    assert all(e["source"]["link"].startswith("#run/") for e in goals)
    assert p3 not in json.dumps(know)
    assert pc.key_in_project(w.root, w.roots, p, f"r:{p1}:tk:problem")
    assert not pc.key_in_project(w.root, w.roots, p, f"r:{p3}:tk:problem")
    assert pc.knowledge(w.root, w.roots, "prj-0000000000")["problem"]


# A superseded item is kept only together with what replaced it.
def test_a_superseded_item_needs_its_successor():
    a = {"key": "a", "superseded": True, "successor": "b"}
    b = {"key": "b", "superseded": False, "successor": ""}
    c = {"key": "c", "superseded": True, "successor": "gone"}
    assert pc._with_successors([a, b, c]) == [a, b]
    assert pc._with_successors([a, c]) == []
