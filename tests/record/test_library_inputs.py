# tests/record/test_library_inputs.py
# Purpose: Checks Library items handed to a run, offline (harness.record.library_inputs, the host
#   workflow's "library", harness.host.graph's staging, the conversation's ledger and Haskap's
#   find_library tool): an item's kind from its file, which input of a step's entry point takes
#   it (by kind, or any files input), the plain refusal when no step takes it, the run's
#   read-only copies checked against the item's sha256, a step's copies staged under the input
#   that takes each, a workflow naming a path outside its copies refused, the ledger recording
#   each item as an input of its step, and find_library finding items by words, kind and age
#   and adding the one Haskap picks, said in the conversation.
# Used by: pytest (scripts/run_tests.py collects it).
# Nothing reaches a provider: Haskap's turn is the fake host session of tests/haskap_agents.

from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.haskap_agents import ledger, planner
from harness.host import workflow as hw
from harness.record import library_inputs
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener


# Records the run output at run_dir/store (named name, of kind) the way a host run's audit log
# holds a step's output (adapter_finished), as the Library reads it
# (harness.record.library.run_outputs).
def _recorded(run_dir: Path, *, name: str, kind: str, store: str) -> None:
    from tests.support import host_records

    host_records.output(run_dir, name=name, kind=kind, path=store)


PDF = b"%PDF-1.4\n% a report\n%%EOF\n"


# A Library of three run outputs (a PDF report, a spreadsheet, a picture) in a run folder under
# tmp_path, registered as the Library's places. Returns: {name: its item row}.
@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(library_inputs, "_PLACES", [])
    run_dir = tmp_path / "runs" / "run-lib"
    (run_dir / "rec").mkdir(parents=True)
    files = {"weekly-report.pdf": (PDF, "pdf"), "budget.xlsx": (b"PK\x03\x04 not really", "files"),
             "chart.png": (b"\x89PNG\r\n\x1a\n" + b"0" * 32, "image")}
    for name, (data, kind) in files.items():
        (run_dir / "rec" / name).write_bytes(data)
        _recorded(run_dir, name=name, kind=kind, store=f"rec/{name}")
    library_inputs.register([tmp_path / "runs"], tmp_path / "tickets")
    return {r["name"]: r for r in library_inputs.index()}


# An entry point stand-in with inputs (name, kind).
def _point(*inputs):
    return SimpleNamespace(id="go", inputs=[SimpleNamespace(name=n, kind=k) for n, k in inputs])


def test_an_items_kind_comes_from_its_file_and_inputs_take_it_by_kind(lib):
    pdf, sheet, png = lib["weekly-report.pdf"], lib["budget.xlsx"], lib["chart.png"]
    assert [library_inputs.kind_of(r) for r in (pdf, sheet, png)] == ["pdf", "", "image"]
    assert [library_inputs.words_of(r) for r in (pdf, sheet, png)] == [
        "a PDF", "a spreadsheet", "an image"]
    assert library_inputs.kind_name(sheet) == "Spreadsheet"
    # By kind (or a kind it satisfies), else a folder of any files; never the task.
    assert library_inputs.port_for(_point(("task", "task"), ("pages", "pdf")), "pdf") == "pages"
    assert library_inputs.port_for(_point(("task", "task"), ("notes", "document")),
                                   "report") == "notes"
    assert library_inputs.port_for(_point(("docs", "files"), ("pages", "pdf")), "pdf") == "pages"
    assert library_inputs.port_for(_point(("docs", "files")), "") == "docs"
    assert library_inputs.port_for(_point(("task", "task")), "pdf") == ""
    assert library_inputs.port_for(_point(("pages", "pdf")), "image") == ""


def test_a_plan_gives_each_item_to_every_step_that_takes_it_and_says_what_none_takes(lib):
    items = [library_inputs.brief(lib[n]) for n in ("weekly-report.pdf", "budget.xlsx")]
    wf = {"nodes": [
        {"id": "s1", "type": "entry", "entry": "pdf-math-translate", "entry_point": "translate"},
        {"id": "s2", "type": "entry", "entry": "superpowers", "entry_point": "plan-and-build",
         "library": [{"item": "f" * 64, "name": "planted", "port": "x"}]},
        {"id": "s3", "type": "entry", "entry": "d2", "entry_point": "render"},
        {"id": "s4", "type": "entry", "entry": "mutmut", "entry_point": "score"},
        {"id": "check", "type": "check", "of": ["s1"]}]}
    out, refused = library_inputs.attach(wf, items)
    by = {n["id"]: n for n in out["nodes"]}
    # Both go to every step with a files input (its own, else its input of files from the
    # Library: a host agent's skill pack reads them beside its work); a scanner of the working
    # copy gets none, and anything a workflow already said is dropped (only the matching
    # writes it).
    assert [x["name"] for x in by["s1"]["library"]] == ["weekly-report.pdf", "budget.xlsx"]
    assert {x["port"] for x in by["s1"]["library"]} == {"documents"}
    assert by["s1"]["library"][0]["kind"] == "pdf" and by["s3"]["library"][1]["port"] == "sources"
    assert [(x["name"], x["port"]) for x in by["s2"]["library"]] == [
        ("weekly-report.pdf", "library"), ("budget.xlsx", "library")]
    assert "library" not in by["s4"] and "library" not in by["check"] and refused == []
    # (The workflow given is not changed.)
    assert wf["nodes"][1]["library"][0]["name"] == "planted"
    # A plan whose steps cannot read files: refused, plainly.
    task_only = {"nodes": [wf["nodes"][3]]}
    out, refused = library_inputs.attach(task_only, items[1:])
    assert [r["name"] for r in refused] == ["budget.xlsx"] and "library" not in out["nodes"][0]
    assert library_inputs.refusal(refused) == (
        "Nothing in this plan takes a spreadsheet (budget.xlsx). Ask Haskap to change the plan, "
        "or remove it.")
    _, both = library_inputs.attach(task_only, items)
    assert library_inputs.refusal(both) == (
        "Nothing in this plan takes a PDF (weekly-report.pdf) or a spreadsheet (budget.xlsx). Ask "
        "Haskap to change the plan, or remove them.")
    assert library_inputs.refusal([]) == ""
    assert library_inputs.takes_words(out["nodes"][0].get("library") or []) == []


def test_the_run_and_its_step_get_read_only_copies_checked_against_the_item(lib, tmp_path):
    item = library_inputs.brief(lib["weekly-report.pdf"])
    run_copies = tmp_path / "host-runs" / ".ui" / "host-1" / "library"
    library_inputs.copy_for_run([item], run_copies)
    copy = run_copies / item["id"] / "weekly-report.pdf"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert copy.read_bytes() == PDF and stat.S_IMODE(copy.stat().st_mode) == 0o444
    assert hashlib.sha256(copy.read_bytes()).hexdigest() == item["id"]
    # The Library's own file is never the run's: a copy, not a link.
    assert not copy.is_symlink() and copy.stat().st_ino != Path(lib["weekly-report.pdf"]["path"]).stat().st_ino
    # The host stages the step's copy again, under the input that takes it.
    node = [{"item": item["id"], "name": "weekly-report.pdf", "kind": "pdf", "port": "documents"}]
    got = library_inputs.stage(node, run_copies, tmp_path / "step" / "inputs-library")
    staged = got["documents"] / "weekly-report.pdf"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert staged.read_bytes() == PDF and stat.S_IMODE(staged.stat().st_mode) == 0o444
    # A name outside the run's copies, or a copy that is not the item's bytes, is refused.
    with pytest.raises(ValueError, match="not one"):
        library_inputs.stage([{**node[0], "name": "../../etc/passwd"}], run_copies,
                             tmp_path / "step2")
    copy.chmod(0o644)
    copy.write_bytes(b"changed")
    with pytest.raises(ValueError, match="not the item's"):
        library_inputs.stage(node, run_copies, tmp_path / "step3")
    # An item gone from the Library is said, and nothing is left half copied.
    gone = {**item, "id": "0" * 64}
    with pytest.raises(ValueError, match="no longer in your Library"):
        library_inputs.copy_for_run([gone], tmp_path / "other")
    assert not (tmp_path / "other").exists()


def test_the_host_stages_a_steps_library_inputs_from_the_runs_copies(lib, tmp_path):
    from harness.host import graph

    item = library_inputs.brief(lib["chart.png"])
    root = tmp_path / "host-runs"
    library_inputs.copy_for_run([item], root / ".ui" / "host-2" / "library")
    run = SimpleNamespace(run_dir=root / "host-2", run_id="host-2")
    node = hw.parse({"format": hw.FORMAT, "name": "x", "start": "s1", "nodes": [
        {"id": "s1", "type": "entry", "entry": "d2", "entry_point": "render",
         "library": [{"item": item["id"], "name": "chart.png", "kind": "image",
                      "port": "sources"}]},
        {"id": "done", "type": "end"}], "edges": [{"from": "s1", "to": "done"}]}).nodes[0]
    got = graph._library_inputs(run, node, tmp_path / "node-folder")
    assert list(got) == ["sources"] and (got["sources"] / "chart.png").is_file()
    assert graph.library_source(run) == root / ".ui" / "host-2" / "library"
    # Not copied for the run: the step fails, saying why, and nothing runs.
    other = SimpleNamespace(run_dir=root / "host-3", run_id="host-3")
    failed = graph._library_inputs(other, node, tmp_path / "node-3")
    assert failed["status"] == "failed" and "from your Library" in failed["detail"]
    # A workflow may not name a path for one.
    for bad in ("../x", "/etc/passwd", ".hidden"):
        with pytest.raises(hw.HostWorkflowError):
            hw.parse({"format": hw.FORMAT, "name": "x", "start": "s1", "nodes": [
                {"id": "s1", "type": "entry", "entry": "d2", "entry_point": "render",
                 "library": [{"item": item["id"], "name": bad, "port": "sources"}]},
                {"id": "done", "type": "end"}], "edges": [{"from": "s1", "to": "done"}]})
    # Without one, the workflow's file is as it was (nothing is added to it).
    plain = hw.parse({"format": hw.FORMAT, "name": "x", "start": "s1", "nodes": [
        {"id": "s1", "type": "entry", "entry": "d2", "entry_point": "render"},
        {"id": "done", "type": "end"}], "edges": [{"from": "s1", "to": "done"}]})
    assert "library" not in plain.dump()["nodes"][0]


def test_the_ledger_records_each_item_as_an_input_of_its_step(tmp_path):
    cid = "planner-0123456789abcdef"
    led = ledger.update_many(cid, [
        {"kind": "library", "items": [{"id": "a" * 64, "name": "weekly-report.pdf",
                                       "words": "a PDF", "by": "haskap", "at": 1_795_000_000.0}]},
        {"kind": "input", "run_id": "host-1", "node": "s1-pdf-math-translate", "step": 1,
         "entry": "pdf-math-translate", "item": "a" * 64, "name": "weekly-report.pdf",
         "item_kind": "pdf", "port": "documents"}], root=tmp_path)
    assert led["library"] == [{"id": "a" * 64, "name": "weekly-report.pdf", "words": "a PDF",
                               "by": "haskap", "read": "",
                               "said": ledger.said(1_795_000_000.0)}]
    row = led["inputs"][0]
    assert {k: row[k] for k in ("run_id", "step", "entry", "name", "port", "item_kind")} == {
        "run_id": "host-1", "step": 1, "entry": "pdf-math-translate",
        "name": "weekly-report.pdf", "port": "documents", "item_kind": "pdf"}
    # The same input again changes nothing.
    again = ledger.update(cid, {"kind": "input", "run_id": "host-1", "node": "s1-pdf-math-translate",
                                "item": "a" * 64, "name": "weekly-report.pdf"}, root=tmp_path)
    assert len(again["inputs"]) == 1 and again["events"] == led["events"]
    text = ledger.text(cid, root=tmp_path)
    assert "weekly-report.pdf (a PDF), added by you" in text
    assert "host-1, step 1 (pdf-math-translate): weekly-report.pdf as its documents input" in text


def test_a_runs_library_inputs_reach_the_ledger_when_it_is_recorded(tmp_path):
    conv = planner.create("Translate my report", CLAUDE, root=tmp_path)
    planner.record_run(conv.id, {"run_id": "host-9", "at": 1.0, "task_version": 1,
                                 "connection": CLAUDE, "max_usd": 5.0, "library": [
                                     {"node": "s1-x", "step": 1, "entry": "pdf-math-translate",
                                      "item": "b" * 64, "name": "r.pdf", "item_kind": "pdf",
                                      "port": "documents"}]}, root=tmp_path)
    led = ledger.of(conv.id, root=tmp_path)
    assert [(r["run_id"], r["name"], r["port"]) for r in led["inputs"]] == [
        ("host-9", "r.pdf", "documents")]


# A specific query must not turn into an unfiltered list or a match on a single letter.
@pytest.mark.parametrize(("query", "expected"), [
    ("報告", ["報告.pdf"]),
    ("猫", ["猫.png"]),
    ("不存在", []),
    ("Straße", ["STRASSE.txt"]),
    ("cafe\u0301", ["Café.pdf"]),
    ("किताब", ["किताब.pdf"]),
    ("CSS", ["styles.css"]),
    ("class", ["class.txt"]),
    ("reports", ["report.pdf"]),
    ("Alex's", ["Alex.png"]),
])
def test_find_library_keeps_meaningful_search_words(query, expected):
    names = ["報告.pdf", "猫.png", "STRASSE.txt", "Café.pdf", "किताब.pdf", "styles.css",
             "class.txt", "clash.txt", "report.pdf", "Alex.png", "काम.pdf", "strand.txt"]
    rows = [{"id": str(i), "name": name} for i, name in enumerate(names)]
    assert [r["name"] for r in library_inputs.find(query, rows=rows)] == expected


def test_find_library_finds_items_by_words_kind_and_age(lib):
    rows = list(lib.values())
    def names(found):
        return [f["name"] for f in found]

    assert names(library_inputs.find("last week's report", rows=rows)) == ["weekly-report.pdf"]
    assert names(library_inputs.find("budget", rows=rows)) == ["budget.xlsx"]
    assert names(library_inputs.find("", kind="spreadsheet", rows=rows)) == ["budget.xlsx"]
    assert names(library_inputs.find("", kind="image", rows=rows)) == ["chart.png"]
    assert names(library_inputs.find("", kind="pdf", rows=rows)) == ["weekly-report.pdf"]
    assert library_inputs.find("nothing-like-it", rows=rows) == []
    assert len(library_inputs.find("", rows=rows)) == 3
    # Only from the last so many days.
    later = (datetime.now(UTC) + timedelta(days=30)).timestamp()
    assert library_inputs.find("report", days=7, rows=rows, now=later) == []
    assert names(library_inputs.find("report", days=60, rows=rows, now=later)) == [
        "weekly-report.pdf"]
    found = library_inputs.find("report", rows=rows)[0]
    assert found["words"] == "a PDF" and found["kind"] == "pdf" and found["from"] == "Run run-lib"
    # Looked up by id: one that is not an item's is said, plainly.
    assert library_inputs.lookup([found["id"]], rows=rows)[0]["name"] == "weekly-report.pdf"
    with pytest.raises(ValueError, match="gone"):
        library_inputs.lookup(["0" * 64], rows=rows)


def test_haskap_finds_an_item_and_adds_it_to_the_next_run_saying_which(lib, tmp_path):
    rid = lib["weekly-report.pdf"]["id"]
    op, made = opener([[("names",), ("call", "find_library", {"words": "report", "kind": "pdf"}),
                        ("call", "find_library", {"attach": rid}),
                        ("call", "find_library", {"attach": "0" * 64}),
                        ("text", "I added weekly-report.pdf, last week's report.")]])
    view = planner.start("Use last week's report", CLAUDE, root=tmp_path / "convs", opener=op)
    s = made[0]
    assert "find_library" in s.listed
    found = json.loads(s.results[0]["content"][0]["text"])
    assert [i["name"] for i in found["items"]] == ["weekly-report.pdf"] and not s.results[0]["isError"]
    said = s.results[1]["content"][0]["text"]
    assert said.startswith("Added weekly-report.pdf (a PDF, ") and not s.results[1]["isError"]
    assert s.results[2]["isError"] and "gone" in s.results[2]["content"][0]["text"]
    assert [x["name"] for x in view["library"]] == ["weekly-report.pdf"]
    assert view["library"][0]["by"] == "haskap" and view["library"][0]["kind"] == "pdf"
    # Said in the conversation, which item it picked.
    assert any(m["who"] == "system" and m["text"] == "Haskap added from your Library: "
               "weekly-report.pdf" for m in view["messages"])
    led = ledger.of(view["id"], root=tmp_path / "convs")
    assert [x["name"] for x in led["library"]] == ["weekly-report.pdf"]
    # Removed by the person: said, and no longer held (nor in the ledger).
    after = planner.remove_library(view["id"], rid, root=tmp_path / "convs")
    assert after["library"] == [] and after["messages"][-1]["text"] == (
        "Removed from this conversation: weekly-report.pdf")
    assert ledger.of(view["id"], root=tmp_path / "convs")["library"] == []


COSTS = b"item,usd\nrent,1200\nfood,450\n"


# Records costs.csv as another run output of ``lib``'s run. Returns: its item.
def _costs(tmp_path) -> dict:
    run_dir = tmp_path / "runs" / "run-lib"
    (run_dir / "rec" / "costs.csv").write_bytes(COSTS)
    _recorded(run_dir, name="costs.csv", kind="files", store="rec/costs.csv")
    return next(library_inputs.brief(r) for r in library_inputs.index() if r["name"] == "costs.csv")


def test_library_items_are_copied_for_haskaps_readers_under_an_attachments_limits(lib, tmp_path,
                                                                                monkeypatch):
    from harness.documents import attachments

    costs = _costs(tmp_path)
    items = [costs, library_inputs.brief(lib["weekly-report.pdf"]),
             library_inputs.brief(lib["chart.png"])]
    done, refused = library_inputs.copy_for_reading(items, tmp_path / "conv.files")
    assert [(f["name"], f["kind"]) for f in done] == [("costs.csv", "text"),
                                                      ("weekly-report.pdf", "pdf")]
    row = done[0]
    assert row["id"] == "lib-" + costs["id"][:16] and row["library"] == costs["id"]
    assert row["path"] == f"@attachments/{row['id']}/costs.csv" and row["picture"] == ""
    copy = tmp_path / "conv.files" / row["id"] / "costs.csv"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert copy.read_bytes() == COSTS and stat.S_IMODE(copy.stat().st_mode) == 0o444
    assert refused == [("chart.png", "the readers read no picture")]
    # The size limit of an attached file holds too.
    real = attachments.Limits
    monkeypatch.setattr(attachments, "Limits", lambda: real(max_bytes=10))
    _, big = library_inputs.copy_for_reading([costs], tmp_path / "other.files")
    assert big == [("costs.csv", "it is larger than 0 MB, the most an attached file may be")]


def test_haskap_reads_what_is_in_a_library_item_it_added(lib, tmp_path):
    costs = _costs(tmp_path)
    root = tmp_path / "convs"
    # (Haskap's readers are always offered, for its own workspace too: harness.haskap_agents.
    # workspace_tools. So the session that added the item reads it, without a new one.)
    op, made = opener([[("names",), ("call", "find_library", {"attach": costs["id"]}),
                        ("text", "I added costs.csv.")],
                       [("names",),
                        ("call", "read_document", {"path": f"@attachments/lib-{costs['id'][:16]}"
                                                           "/costs.csv"}),
                        ("text", "Rent is the biggest cost.")]])
    view = planner.start("Plan from my costs", CLAUDE, root=root, opener=op)
    first = made[0]
    said = first.results[0]["content"][0]["text"]
    assert "read_document (path @attachments/lib-" in said and " now." in said
    assert "read_document" in first.listed
    # Recorded as one of the conversation's attached files, and in its ledger.
    [f] = [f for f in view["files"] if f.get("library")]
    assert f["library"] == costs["id"] and f["name"] == "costs.csv"
    assert view["library"][0]["read"] == f["path"]
    assert "read it with read_document as " + f["path"] in ledger.text(view["id"], root=root)
    # Its next turn, in the same session: it reads the spreadsheet's rows.
    planner.say(view["id"], "What costs the most?", root=root, opener=op)
    assert len(made) == 1
    second = made[0]
    assert "read_document" in second.listed and "query_data" in second.listed
    read = second.results[1]
    assert not read["isError"], read
    assert "3 rows x 2 columns" in read["content"][0]["text"]
    assert "2 | rent | 1200" in read["content"][0]["text"]
    # Removed: no longer one of its files, and its copy is gone.
    after = planner.remove_library(view["id"], costs["id"], root=root)
    assert not [f for f in after["files"] if f.get("library")]
    assert not (root / f"{view['id']}.files" / f"lib-{costs['id'][:16]}").exists()
