# tests/planning/test_saved_workflows.py
# Purpose: Checks the person's saved workflows (harness.record.saved_workflows): the inputs a
#   workflow asks for each time (a name, a hint, an optional default; checked); a saved workflow's
#   document is checked exactly as a plan's workflow is (harness.haskap_agents.planner.checked:
#   the same problems refuse it, and nothing is written) and holds nothing a run sets, nor the
#   person's Library items; the saved ones listed newest first, then the imported ones; found by
#   id or name; counted as used once a conversation; and a plan saved as a workflow from its card
#   (workflow_recipes.save_plan): its steps, its goal left out of the steps' tasks, its inputs from
#   the plan's answers and the repository, no model called, the plan's version read. Rename
#   (checked as a new name, never another's, only the name changes), Delete to Trash, Restore
#   (never renaming) and Delete permanently of a saved or imported workflow, store and routes;
#   Haskap is not shown a deleted one and is told plainly it was deleted; a plan made from one
#   keeps its copy, and its view says the workflow was deleted.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import copy
import json

import pytest

from harness.haskap_agents import conversation, planner, workflow_recipes
from harness.record import saved_workflows as sw
from tests.haskap_agents.test_haskap_agents import CLAUDE, SURVEY, TASK, opener
from tests.haskap_agents.test_workflow_recipes import OWN

LIB = "a" * 64


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    # What is installed is this computer's, not the test's.
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])


def test_inputs_are_checked():
    got, why = sw.check_inputs([{"name": " What  to fix ", "hint": "the bug"},
                                {"name": "Repository", "hint": "", "default": "The chosen one"}])
    assert why == [] and got == [{"name": "What to fix", "hint": "the bug", "default": ""},
                                 {"name": "Repository", "hint": "", "default": "The chosen one"}]
    assert sw.check_inputs(None) == ([], [])
    for bad, word in (([{"name": ""}], "name"), ([{"name": "x" * 41}], "name"),
                      ([{"name": "A"}, {"name": "a"}], "twice"), ("x", "list"),
                      ([{"name": "A", "hint": "h" * 161}], "hint"),
                      ([{"name": f"n{k}"} for k in range(9)], "at most")):
        assert any(word in p for p in sw.check_inputs(bad)[1]), (bad, word)


# The same check as a plan's workflow: what planner.checked refuses, saving refuses with the same
# problems, and nothing is written; what a run sets and the Library items are left out.
def test_a_saved_workflow_is_checked_as_a_plans_and_holds_nothing_a_run_sets():
    unbounded = copy.deepcopy(OWN)
    unbounded["edges"][2].pop("max")
    unknown = copy.deepcopy(OWN)
    unknown["nodes"][0]["entry"] = "made-up"
    for bad in (unbounded, unknown):
        want = planner.checked(bad)[2]
        with pytest.raises(sw.SavedWorkflowError) as exc:
            sw.save(bad, name="Scan until clean")
        assert want and all(p in exc.value.problems for p in want), (want, exc.value.problems)
    with pytest.raises(sw.SavedWorkflowError) as exc:
        sw.save(OWN, name="x", description="two\nlines", inputs=[{"name": ""}], shape="loop")
    assert len(exc.value.problems) == 4, exc.value.problems
    assert sw.listing() == [], "nothing is written for a refused workflow"
    run = copy.deepcopy(OWN)
    run["nodes"][0].update(model="openai/gpt-6", machine="local", notes="Our notes.",
                           library=[{"item": LIB, "name": "a.pdf", "kind": "pdf",
                                     "port": "docs"}])
    rec = sw.save(run, name="Scan until clean", description="Loops until clean.",
                  inputs=[{"name": "What to fix", "hint": "the bug"}], shape="own",
                  source={"conversation": "planner-0123456789abcdef", "from": "plan",
                          "version": 2})
    assert sw.ID_RE.fullmatch(rec["id"]) and rec["workflow"]["name"] == "Scan until clean"
    assert all(k not in n for n in rec["workflow"]["nodes"] for k in sw.RUN_ONLY)
    assert planner.checked(rec["workflow"])[2] == []
    assert sw.get(rec["id"]) == rec and rec["used_in"] == []


# Listed newest first, then the imported ones; found by id or by name (case and spaces aside);
# a conversation that uses one counts once.
def test_saved_and_imported_workflows_are_listed_found_and_counted():
    first = sw.save(OWN, name="First one")
    second = sw.save(OWN, name="Second one")
    imp = sw.add_imported(planner.checked({**OWN, "name": "Imported one"})[0],
                          [{"name": "Question", "hint": "what to ask"}])
    rows = sw.every()
    assert [r["id"] for r in rows] == [second["id"], first["id"], imp["id"]]
    assert [r["kind"] for r in rows] == ["saved", "saved", "imported"]
    assert rows[2]["inputs"] == [{"name": "Question", "hint": "what to ask", "default": ""}]
    assert sw.find("  first   ONE ")["id"] == first["id"] and sw.find(imp["id"])["id"] == imp["id"]
    assert sw.find("nothing") is None
    for _ in range(2):
        sw.mark_used(first["id"], "planner-0000000000000001")
    sw.mark_used(imp["id"], "planner-0000000000000001")
    assert sw.find("First one")["used"] == 1 and sw.find("Imported one")["used"] == 1


# A damaged date must not hide other workflows or keep a workflow from being restored.
def test_bad_dates_leave_workflows_available_in_the_tab_export_and_trash():
    from harness.ui import agents_page

    saved = sw.save(OWN, name="Saved")
    recent = sw.save(OWN, name="Recent")
    imported = sw.add_imported({**OWN, "name": "Imported"})
    later = sw.add_imported({**OWN, "name": "Later"})
    sw._write(sw._dir() / f"{saved['id']}.json", {**saved, "saved_at": "unknown"})
    sw._write(sw._imported_dir() / f"{imported['id']}.json", {**imported, "imported_at": "bad"})
    expected = [recent["id"], saved["id"], imported["id"], later["id"]]
    assert [r["id"] for r in agents_page.workflows(None)] == expected
    exported = agents_page.export_workflows(None)["file"]["workflows"]
    assert [doc["name"] for doc in exported] == ["Recent", "Saved", "Imported", "Later"]

    sw.trash(saved["id"])
    sw.trash(recent["id"])
    sw._write(sw.trash_dir() / f"{saved['id']}.json", {**saved, "trashed_at": 10**400})
    assert [r["id"] for r in sw.trashed()] == [recent["id"], saved["id"]]
    assert sw.trashed()[-1]["trashed_at"] == 0
    sw.restore(saved["id"])
    assert sw.find("Saved")["id"] == saved["id"]


# Nor does any other part of a record that is not what Haskap wrote there: it counts as empty.
@pytest.mark.parametrize("bad", [5, True, "ab", {"a": 1}, None, [3]])
@pytest.mark.parametrize("part", ["used_in", "inputs", "steps", "checks", "delivers", "source"])
def test_a_damaged_part_of_one_workflow_leaves_them_all_in_the_tab(part, bad):
    from harness.haskap_agents import workflow_recipes
    from harness.ui import agents_page

    whole, saved, imported = sw.save(OWN, name="Whole"), sw.save(OWN, name="Saved"), sw.add_imported(OWN)
    sw._write(sw._dir() / f"{saved['id']}.json", {**saved, part: bad})
    sw._write(sw._imported_dir() / f"{imported['id']}.json", {**imported, part: bad})
    assert {r["id"] for r in agents_page.workflows(None)} == {whole["id"], saved["id"], imported["id"]}
    assert len(workflow_recipes.listing()) == 3
    assert sw.find("Saved")["id"] == saved["id"] and sw.users_of("a-none") == []
    sw.mark_used(saved["id"], "c-1")
    unread = part == "used_in" and not isinstance(bad, list | None)
    assert sw.get(saved["id"])["used_in"][-1:] == ([] if unread else ["c-1"])


# What Haskap cannot read of a record, being damaged or of a newer Haskap, is still in its file after the workflow was used,
# renamed, deleted and restored: only what these change is another.
@pytest.mark.parametrize("bad", [5, "ab", {"a": 1}, [3, {"entry": "deep-research"}, None]])
def test_what_cannot_be_read_of_a_workflow_is_never_lost(bad):
    def kept(folder, r):
        return json.loads((folder / f"{r['id']}.json").read_text(encoding="utf-8"))

    for r, home in ((sw.save(OWN, name="Saved"), sw._dir()), (sw.add_imported(OWN), sw._imported_dir())):
        odd = {**r, **dict.fromkeys(("inputs", "steps", "checks", "delivers", "source", "description"), bad),
               "schema": 9, "saved_at": "next spring", "more": {"new": [bad]},
               "workflow": {**r["workflow"], "more": bad}}
        sw._write(home / f"{r['id']}.json", odd)
        sw.mark_used(r["id"], "c-1")
        odd["used_in"] = ["c-1"]
        assert kept(home, r) == odd
        sw.rename(r["id"], "Another name")
        odd["workflow"]["name"] = "Another name"
        if "name" in odd:
            odd["name"] = "Another name"
        assert kept(home, r) == odd
        sw.trash(r["id"])
        assert kept(sw.trash_dir(), r) == {**odd, "trashed_at": sw.trashed()[0]["trashed_at"]}
        sw.restore(r["id"])
        assert kept(home, r) == odd
        sw._write(home / f"{r['id']}.json", {**odd, "used_in": {"c-0": 7}})
        sw.mark_used(r["id"], "c-1")
        assert kept(home, r)["used_in"] == {"c-0": 7}
        sw.rename(r["id"], f"Put by {r['id']}")


# A record that lacks a part (its name, say) is listed with what is there, and found by its document's name.
@pytest.mark.parametrize("name", [None, 7, [], "", "gone"])
def test_a_saved_workflow_with_no_name_of_its_own_is_listed(name):
    from harness.haskap_agents import workflow_recipes
    from harness.ui import agents_page

    whole, saved = sw.save(OWN, name="Whole"), sw.save(OWN, name="Saved")
    bare = {"id": saved["id"], "workflow": saved["workflow"], **({"name": name} if name != "gone" else {})}
    sw._write(sw._dir() / f"{saved['id']}.json", bare)
    assert {(r["id"], r["name"]) for r in agents_page.workflows(None)} == {(whole["id"], "Whole"), (saved["id"], "Saved")}
    assert {r["name"] for r in workflow_recipes.listing()} == {"Whole", "Saved"}
    assert sw.find("saved")["id"] == saved["id"] and sw.find("whole")["id"] == whole["id"]
    sw._write(sw._dir() / f"{saved['id']}.json", {**bare, "workflow": {"nodes": []}})
    assert sw.get(saved["id"])["name"] == "A workflow" and len(agents_page.workflows(None)) == 2


# Save as workflow on a plan's card: its steps in order, named and described by the plan, its
# steps' tasks without this task's goal, its inputs from the questions Haskap asked about the work
# (their answers the defaults) and the repository; the conversation says it was saved and where,
# and the plan's version must be the one read.
def test_a_plan_saved_as_a_workflow_keeps_its_steps_and_asks_for_its_answers(tmp_path, monkeypatch):
    # SURVEY asks a spending limit, asked only with a pay-per-use key connected.
    monkeypatch.setattr(planner, "_key_billed", lambda: True)
    op, _made = opener([[("call", "ask_questions", SURVEY), ("text", "Questions.")],
                        [("call", "propose_task", TASK), ("text", "Here is the plan.")]])
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    v = planner.answer_survey(v["id"], [{"choice": 0}, {"choice": 1}, {"choice": 0},
                                        {"choice": 1}], root=tmp_path, opener=op)
    assert v["task"]["version"] == 1, v.get("error")
    inputs = workflow_recipes.inputs_of_plan(v, works_on_project=True)
    assert inputs == [{"name": "Which language", "hint": "Which language?", "default": "Python"},
                      {"name": "Repository", "hint": "The repository it works on",
                       "default": "The chosen project"}]
    with pytest.raises(conversation.AgentError, match="changed"):
        workflow_recipes.save_plan(v["id"], 2, "plan", v["workflow"], inputs, root=tmp_path)
    rec = workflow_recipes.save_plan(v["id"], 1, "plan", v["workflow"], inputs, root=tmp_path)
    assert (rec["name"], rec["description"], rec["shape"]) == (
        "Fix the login bug", "Users can log in again", "steps")
    assert [s["entry"] for s in rec["steps"]] == ["superpowers", "gitleaks"]
    assert rec["inputs"] == inputs and rec["delivers"] == ["the login test passes"]
    tasks = [n["task"] for n in rec["workflow"]["nodes"] if n["type"] == "entry"]
    assert tasks and not any("Users can log in again" in t for t in tasks), tasks
    assert rec["source"] == {"conversation": v["id"], "from": "plan", "version": 1}
    after = planner.get(v["id"], root=tmp_path)
    assert after["plan_saved"]["id"] == rec["id"] and after["plan_saved"]["task_version"] == 1
    # (Saving says nothing in the chat: the card itself says it was saved.)
    assert not any("Workflows tab" in str(m.get("text")) for m in after["messages"])
    # Saved again, it is a second workflow with a name of its own.
    again = workflow_recipes.save_plan(v["id"], 1, "plan", v["workflow"], [], root=tmp_path)
    assert again["name"] == "Fix the login bug 2"


# Any plan can be saved: its "done when" is held to what a saved workflow delivers (12 lines of at
# most 400 characters), and one recorded before that, with a longer line, is saved with it cut.
def test_a_plan_with_long_done_when_lines_can_always_be_saved(tmp_path):
    from tests.haskap_agents.test_haskap_agents import _error

    long = "the hero watch " + "turns smoothly when dragged on a phone and on a desktop, " * 8
    op, made = opener([[("call", "propose_task", {**TASK, "done_when": [long]}),
                        ("call", "propose_task", {**TASK, "done_when": [long[:390]]}),
                        ("text", "Plan.")]])
    v = planner.start("Fix my login bug", CLAUDE, root=tmp_path, opener=op)
    bad, why = _error(made[0].results[0])
    assert bad and "done_when: at most 12 lines of at most 400 characters" in why
    assert v["task"]["version"] == 1 and len(long) > sw.LINE_MAX
    # A plan recorded before the limit, with a longer line, is saved with the line cut.
    conv = conversation.load(planner.Planner, v["id"], tmp_path)
    conv.doc["task"]["done_when"] = [long]
    conv.save()
    rec = workflow_recipes.save_plan(v["id"], 1, "plan", v["workflow"], [], root=tmp_path)
    [kept] = rec["delivers"]
    assert len(kept) <= sw.LINE_MAX and kept.endswith("…") and long.startswith(kept[:-1])


# ---------------------------------------------------------------- Rename, Delete and Trash

# Rename changes only the name (on its document too), checked as a new one's is, and never one
# another workflow has; an imported workflow is renamed the same way.
def test_rename_checks_the_name_like_a_new_one_and_changes_only_it():
    rec = sw.save(OWN, name="First one", description="Loops until clean.",
                  inputs=[{"name": "What to fix", "hint": "the bug"}])
    sw.save(OWN, name="Second one")
    imp = sw.add_imported(planner.checked({**OWN, "name": "Imported one"})[0])
    got = sw.rename(rec["id"], "  Renamed   one ")
    assert got["name"] == "Renamed one" and got["workflow"]["name"] == "Renamed one"
    after = sw.get(rec["id"])
    assert {k: v for k, v in after.items() if k not in ("name", "workflow")} == \
        {k: v for k, v in rec.items() if k not in ("name", "workflow")}
    assert {k: v for k, v in after["workflow"].items() if k != "name"} == \
        {k: v for k, v in rec["workflow"].items() if k != "name"}
    for bad, word in (("x", "2 to 60"), ("a" * 61, "2 to 60"), ("two\nlines", "one line"),
                      ("second ONE", "another workflow is named")):
        with pytest.raises(sw.SavedWorkflowError) as exc:
            sw.rename(rec["id"], bad)
        assert any(word in p for p in exc.value.problems), (bad, exc.value.problems)
    assert sw.get(rec["id"])["name"] == "Renamed one", "nothing is written for a refused name"
    assert sw.rename(rec["id"], "renamed ONE")["name"] == "renamed ONE", "its own name, recased"
    assert sw.rename(imp["id"], "Imported, renamed")["workflow"]["name"] == "Imported, renamed"
    assert sw.find("Imported, renamed")["id"] == imp["id"] and sw.find("Imported one") is None
    with pytest.raises(sw.SavedWorkflowError, match="no such workflow"):
        sw.rename("ws-0000000000", "Anything")


# Delete moves a saved or imported workflow to Trash: nothing lists or finds it there, and it
# keeps everything; Restore brings it back as it was (refused, never renamed, when its name was
# taken meanwhile); Delete permanently removes it.
def test_delete_moves_to_trash_restore_brings_back_and_purge_removes():
    rec = sw.save(OWN, name="Scan until clean")
    imp = sw.add_imported(planner.checked({**OWN, "name": "Imported scan"})[0])
    sw.mark_used(rec["id"], "planner-0000000000000001")
    rec = sw.get(rec["id"])
    item = sw.trash(rec["id"])
    assert item["id"] == rec["id"] and item["kind"] == "saved" and item["name"] == "Scan until clean"
    assert sw.get(rec["id"]) is None and sw.find("Scan until clean") is None
    assert [r["id"] for r in sw.every()] == [imp["id"]]
    assert sw.in_trash("scan   UNTIL clean")["id"] == rec["id"] and sw.in_trash(rec["id"])
    sw.mark_used(rec["id"], "planner-0000000000000002")  # left alone while it is in Trash
    with pytest.raises(sw.SavedWorkflowError, match="no such workflow"):
        sw.trash(rec["id"])
    sw.trash(imp["id"])
    assert [(x["id"], x["kind"]) for x in sw.trashed()] == [(imp["id"], "imported"),
                                                           (rec["id"], "saved")]
    assert sw.every() == []
    sw.restore(rec["id"])
    assert sw.get(rec["id"]) == rec, "back as it was"
    # Its name taken meanwhile: said, and it stays in Trash.
    sw.save(OWN, name="Imported scan")
    with pytest.raises(sw.SavedWorkflowError, match="another workflow is named Imported scan"):
        sw.restore(imp["id"])
    assert [x["id"] for x in sw.trashed()] == [imp["id"]]
    sw.purge(imp["id"])
    assert sw.trashed() == [] and sw.get(imp["id"]) is None and sw.in_trash(imp["id"]) is None
    for do in (sw.restore, sw.purge):
        with pytest.raises(sw.SavedWorkflowError, match="not in Trash"):
            do(imp["id"])


class _Handler:
    def __init__(self):
        self.sent = []

    def _json(self, status, body):
        self.sent.append((status, body))


# The routes: Rename's refusal in plain sentences; Delete, Trash's list, Restore and Delete
# permanently (which asks for confirmation); an unknown id is 404; other paths are not theirs.
def test_the_manage_routes():
    from harness.ui import saved_workflow_routes as routes

    rec = sw.save(OWN, name="Scan until clean")

    def post(action, body=None, wid=rec["id"]):
        h = _Handler()
        assert routes.post(h, f"/api/agents/workflows/{wid}/{action}", body or {})
        return h.sent[0]

    def trash_list():
        h = _Handler()
        assert routes.get(h, "/api/agents/workflows/trash", {})
        return h.sent[0]

    status, out = post("rename", {"name": "x"})
    assert status == 409 and out == {"ok": False,
                                     "error": "The name is one line of 2 to 60 characters."}
    assert post("rename", {"name": "Scan, renamed"}) == (
        200, {"ok": True, "workflow": {"id": rec["id"], "name": "Scan, renamed"}})
    assert post("rename", {"name": "Anything"}, wid="ws-0000000000")[0] == 404
    status, out = post("trash")
    assert status == 200 and out["item"]["name"] == "Scan, renamed"
    assert trash_list() == (200, {"items": [out["item"]]})
    status, out = post("purge")
    assert status == 400 and "confirmation" in out["error"] and sw.trashed()
    assert post("restore")[0] == 200 and sw.get(rec["id"])["name"] == "Scan, renamed"
    status, out = post("restore")
    assert status == 409 and out["error"] == "It is not in Trash."
    post("trash")
    assert post("purge", {"confirm": True})[0] == 200 and trash_list() == (200, {"items": []})
    h = _Handler()
    assert not routes.post(h, "/api/agents/workflows/nothing/trash", {})
    assert not routes.get(h, "/api/agents/workflows/elsewhere", {}) and not h.sent


# Haskap's tools: a deleted workflow is not listed, and using or reading it by its name or id
# says plainly that the person deleted it and that it is in Trash; once deleted permanently,
# that there is none.
def test_haskap_is_told_a_deleted_workflow_was_deleted():
    rec = sw.save(OWN, name="Scan until clean")
    assert [r["name"] for r in workflow_recipes.listing()] == ["Scan until clean"]
    sw.trash(rec["id"])
    assert workflow_recipes.listing() == []
    for key in ("Scan until clean", rec["id"]):
        said, err = workflow_recipes.read_one({"id": key})
        assert err and "deleted the workflow Scan until clean" in said and "Trash" in said, said
        _a, use, problems = workflow_recipes.taking({"title": "x", "from_workflow": {"id": key}})
        assert use is None and "deleted the workflow Scan until clean" in problems[0], problems
    sw.purge(rec["id"])
    said, err = workflow_recipes.read_one({"id": "Scan until clean"})
    assert err and "There is no saved workflow" in said and "deleted permanently" in said


# A plan made from a saved workflow is left alone when that workflow is deleted: the
# conversation's record keeps its copy, and its view says the workflow was deleted (in Trash,
# then deleted permanently); renamed, the plan keeps the name it had.
def test_a_plan_from_a_deleted_workflow_keeps_its_copy_and_says_so(tmp_path):
    from tests.haskap_agents.test_workflow_recipes import USE

    rec = sw.save(OWN, name="Scan until clean", steps=workflow_recipes.steps_of(OWN), shape="own",
                  inputs=[{"name": "What to fix", "hint": "the bug"}])
    op, _made = opener([[("call", "propose_task", {**USE, "from_workflow": {
        "id": rec["id"], "inputs": {"What to fix": "the login bug"}}}), ("text", "ok")]])
    v = planner.start("Use Scan until clean on my login bug", CLAUDE, root=tmp_path, opener=op)
    want = {"id": rec["id"], "name": "Scan until clean", "inputs": v["from_workflow"]["inputs"]}
    assert v["from_workflow"] == want, v.get("error")
    plan, workflow = v["plan"], v["workflow"]
    sw.rename(rec["id"], "Renamed scan")
    assert planner.get(v["id"], root=tmp_path)["from_workflow"] == want
    sw.trash(rec["id"])
    got = planner.get(v["id"], root=tmp_path)
    assert got["from_workflow"] == {**want, "deleted": True, "in_trash": True}
    assert got["plan"] == plan and got["workflow"] == workflow
    assert got["workflow_notes"] == "From your workflow Scan until clean."
    sw.purge(rec["id"])
    got = planner.get(v["id"], root=tmp_path)
    assert got["from_workflow"] == {**want, "deleted": True, "in_trash": False}
    assert got["plan"] == plan and got["workflow"] == workflow
    raw = planner._load(planner.Planner, v["id"], tmp_path).doc["from_workflow"]
    assert raw == want, "the record itself is never changed"
