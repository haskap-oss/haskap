# tests/host/test_deliverables.py
# Purpose: A run's deliverables (harness.host.deliverables), from its own records: grouped by
#   the entry that made them in the workflow's order; one deliverable per declared output, a
#   set when it is many files of one output (24 sprites, one deliverable of 24 items, with its
#   progress while the step runs); each step's earlier versions kept behind the latest; whether
#   Haskap can show it or only offer it to download; the verdict of Haskap's check of it; a code
#   change as a deliverable of its own; an output still to come listed as pending.
# Used by: pytest (scripts/run_tests.py collects it). Offline: the host's stand-in entries
#   (tests/host/host_world.py), everything else real.

from __future__ import annotations

import json
import os

import pytest

from harness.host import deliverables as dv
from harness.host import graph
from harness.host import workflow as hw
from tests.host.host_world import CATALOG, REVIEWER, World, _entry, _point, act

SPRITES = {"id": "sprites", "type": "entry", "entry": "artist", "entry_point": "draw",
           "task": "Draw the sprites."}
REPORT = {"id": "research", "type": "entry", "entry": "researcher", "entry_point": "report",
          "task": "Find out."}
CHECK = {"id": "check", "type": "check", "of": ["research"]}


def _sprites(n):
    return act(outputs={f"sprite-{i}": ("image", f"sprite-{i}.png", "png") for i in range(3)})


def test_by_entry_in_workflow_order_with_sets_versions_and_verdicts(tmp_path, monkeypatch):
    monkeypatch.setitem(CATALOG, "artist", _entry(
        "artist", "own-client", _point("draw", ("sprites", "image", True, "*.png"),
                                       ("notes", "document", False, "notes.md"))))
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": lambda n: act(
        outputs={"report": ("report", "report.md", f"# Round {n + 1}\nIt prints hello.\n")}),
        "artist": _sprites}
    # The stand-in names each output by the file; a set is many files of one output.
    inner = w._run_entry

    def run_entry(entry_id, entry_point_id, **kw):
        if entry_id == "artist":
            told = kw["on_event"]

            def on_event(e):
                if e.get("event") == "adapter_finished":
                    e = {**e, "outputs": [{**o, "name": "sprites"} for o in e["outputs"]]}
                told(e)

            kw["on_event"] = on_event
        out = inner(entry_id, entry_point_id, **kw)
        if entry_id == "artist":
            from dataclasses import replace

            out = replace(out, outputs=tuple(replace(o, name="sprites") for o in out.outputs))
        return out

    from harness.entries import run as entry_run

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    data = {"format": hw.FORMAT, "name": "t", "start": "research",
            "nodes": [REPORT, CHECK, SPRITES,
                      {"id": "ask", "type": "person", "of": ["research"]}],
            "edges": [{"from": "research", "to": "check"},
                      {"from": "check", "to": "ask"},
                      {"from": "ask", "to": "research", "when": ["revise"], "max": 2},
                      {"from": "ask", "to": "sprites", "when": ["accept"]},
                      {"from": "ask", "to": "end"},
                      {"from": "sprites", "to": "end"}]}
    status = w.host(data, reviewers=(REVIEWER,)).start()
    assert status["status"] == "waiting"
    got = dv.of_run(w.run_dir)
    assert [g["node"] for g in got["groups"]] == ["research", "sprites"]
    research, sprites = got["groups"]
    assert research["deliverables"][0]["check"] == "passed"
    # Not run yet: what it will make is listed, still to come.
    assert sprites["state"] == "waiting"
    assert [d["pending"] for d in sprites["deliverables"]] == [True]
    w.host(data, reviewers=(REVIEWER,)).resume({"decision": "revise", "note": "again"})
    w.host(data, reviewers=(REVIEWER,)).resume({"decision": "approve"})
    got = dv.of_run(w.run_dir)
    research, sprites = got["groups"]
    report = research["deliverables"][0]
    assert (report["name"], report["kind"], report["version"], report["versions"]) == (
        "report", "report", 2, 2)
    assert report["view"] == "document" and report["renderable"]
    assert (report["entry_name"], report["check_words"]) == ("Researcher", "Checks passed")
    assert [e["version"] for e in report["earlier"]] == [1]
    assert (w.run_dir / report["items"][0]["path"]).read_text(encoding="utf-8").startswith("# Round 2")
    set_ = sprites["deliverables"][0]
    assert set_["set"] and set_["progress"] == {"made": 3, "expected": None}
    assert [i["name"] for i in set_["items"]] == ["sprite-0.png", "sprite-1.png", "sprite-2.png"]
    assert set_["view"] == "image" and set_["check"] == "" and set_["check_words"]
    assert got["total"] == 2 and got["ready"] == 2


def test_a_code_change_and_a_step_still_running(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"coder": lambda n: act(workspace={"app.py": "print('hi')\n"})}
    code = {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}
    w.host({"format": hw.FORMAT, "name": "t", "start": "code", "nodes": [code],
            "edges": [{"from": "code", "to": "end"}]}).start()
    got = dv.of_run(w.run_dir)
    change = got["groups"][0]["deliverables"][0]
    assert change["name"] == "Code change" and change["view"] == "code-diff"
    # A step running now: the files it has written so far of an output (its live signals) are
    # its deliverable in progress, with how many it would make when the run knows.
    run_dir = tmp_path / "live"
    (run_dir / graph.HOST_DIR).mkdir(parents=True)
    monkeypatch.setitem(CATALOG, "artist", _entry(
        "artist", "own-client", _point("draw", ("sprites", "image", True, "*.png"))))
    graph.write_json(run_dir / graph.HOST_DIR / graph.WORKFLOW, {
        "start": "sprites", "nodes": [SPRITES], "edges": []})
    graph.write_json(run_dir / graph.HOST_DIR / "expected.json", {"sprites": {"sprites": 24}})
    rows = [{"ts": "2026-11-18T10:00:00+00:00", "event": "adapter_started", "state": "sprites",
             "entry_id": "artist", "entry_point": "draw"}]
    rows += [{"ts": f"2026-11-18T10:00:0{i + 1}+00:00", "event": "adapter_signal",
              "state": "sprites", "entry_id": "artist", "signal": "file",
              "path": f"outputs/bat-{i}.png", "change": "added", "size": 400} for i in range(8)]
    (run_dir / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    live = dv.of_run(run_dir)["groups"][0]
    d = live["deliverables"][0]
    assert live["state"] == "working" and d["in_progress"] and d["set"]
    assert d["progress"] == {"made": 8, "expected": 24} and d["check"] == "running"
    assert d["check_words"] == "Checked when it is done"


# A code change is shown as its diff, read from what the run recorded: the patch of the change
# Haskap's checks took when there is one, else the run's working copy against its base (its
# tracked changes, then each new file); never the person's repository.
def test_a_code_change_is_shown_as_its_diff_from_the_runs_records(tmp_path, monkeypatch):
    from tests.host.host_world import APP, FIXED

    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"coder": lambda n: act(workspace={"app.py": FIXED, "notes/new.md": "one\ntwo\n"})}
    code = {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}
    w.host({"format": hw.FORMAT, "name": "t", "start": "code", "nodes": [code],
            "edges": [{"from": "code", "to": "end"}]}).start()
    host = w.run_dir / graph.HOST_DIR
    graph.write_json(host / "run.json", {"base": w.base})
    # The person's repository changes after the run: what is shown is the run's copy.
    (w.repo / "app.py").write_text("print('changed by the person')\n", encoding="utf-8")
    got = dv.change_of(w.run_dir)
    assert got["source"] == "working_copy" and "not checked yet" in got["source_words"]
    by = {f["path"]: f for f in got["files"]}
    assert set(by) == {"app.py", "notes/new.md"}
    app = by["app.py"]
    assert app["status"] == "changed" and (app["added"], app["removed"]) == (1, 1)
    lines = [ln for h in app["hunks"] for ln in h["lines"]]
    assert ["del", 2, None, "    return 'hello'"] in lines
    assert ["add", None, 2, "    return 'hello, world'"] in lines
    assert ["ctx", 1, 1, "def greet():"] in lines
    new = by["notes/new.md"]
    assert new["status"] == "added" and [ln[:3] for ln in new["hunks"][0]["lines"]] == [
        ["add", None, 1], ["add", None, 2]]
    assert "changed by the person" not in json.dumps(got) and APP.splitlines()[0] in json.dumps(got)
    # Once Haskap's checks took the change, its patch is what is shown.
    folder = host / "candidates" / "abc123"
    folder.mkdir(parents=True)
    (folder / "change.patch").write_text(
        "diff --git a/app.py b/app.py\nindex 1..2 100644\n--- a/app.py\n+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n def greet():\n-    return 'hello'\n+    return 'hi'\n"
        "diff --git a/old.txt b/old.txt\ndeleted file mode 100644\n--- a/old.txt\n+++ /dev/null\n"
        "@@ -1 +0,0 @@\n-gone\n\\ No newline at end of file\n"
        "diff --git a/logo.png b/logo.png\nnew file mode 100644\n"
        "Binary files /dev/null and b/logo.png differ\n", encoding="utf-8")
    graph.write_json(host / "candidate.json", {"folder": str(folder)})
    got = dv.change_of(w.run_dir)
    assert got["source"] == "candidate" and (got["added"], got["removed"]) == (1, 2)
    files = {f["path"]: f for f in got["files"]}
    assert files["old.txt"]["status"] == "removed" and files["old.txt"]["old_path"] == "old.txt"
    assert files["old.txt"]["hunks"][0]["lines"] == [["del", 1, None, "gone"],
                                                     ["note", None, None,
                                                      "No newline at end of file"]]
    assert files["logo.png"]["binary"] and files["logo.png"]["status"] == "added"
    # A candidate record that names a folder outside the run is not read.
    graph.write_json(host / "candidate.json", {"folder": str(tmp_path / "repo")})
    assert dv.change_of(w.run_dir)["source"] == "working_copy"


# A new file's name cannot make the change show other files than it has: it is written as git writes it.
def test_a_new_files_name_is_one_name_in_the_diff(tmp_path, monkeypatch):
    name = 'a"\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x'
    w = World(tmp_path, monkeypatch, git=True)
    w.script = {"coder": lambda n: act(workspace={name: "one\n"})}
    code = {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve"}
    w.host({"format": hw.FORMAT, "name": "t", "start": "code", "nodes": [code],
            "edges": [{"from": "code", "to": "end"}]}).start()
    graph.write_json(w.run_dir / graph.HOST_DIR / "run.json", {"base": w.base})
    got = dv.change_of(w.run_dir)
    assert [(f["path"], f["status"]) for f in got["files"]] == [(name, "added")] and (got["added"], got["removed"]) == (1, 0)


# A file of the working copy that an agent turns into a link, or whose folder it does, while Haskap is between looking
# at the path and reading it: nothing of what the link names is shown, or told to the model that drives the run.
@pytest.mark.skipif(os.name == "nt", reason="made with symbolic links")
@pytest.mark.parametrize("swapped", ["notes/a.md", "notes"])
def test_a_link_put_in_a_files_place_while_it_is_read_shows_nothing(tmp_path, monkeypatch, swapped):
    from harness.runtime import anchored

    ws, private = tmp_path / "ws", tmp_path / "private"
    for folder, text in ((ws / "notes", "mine"), (private, "SECRET")):
        folder.mkdir(parents=True)
        (folder / "a.md").write_text(text, encoding="utf-8")
    assert dv._read_inside(ws, ws / "notes/a.md", 3) == ("min", True)
    real = anchored.open_anchor

    def swap_first(root):
        (ws / swapped).rename(tmp_path / "moved")
        (ws / swapped).symlink_to(private / "a.md" if swapped.endswith(".md") else private)
        return real(root)

    monkeypatch.setattr(anchored, "open_anchor", swap_first)
    assert dv._read_inside(ws, ws / "notes/a.md", 100) is None
    monkeypatch.setattr(anchored, "open_anchor", real)
    assert dv._read_inside(ws, ws / "notes/a.md", 100) is None


# A long file's lines past the most shown are counted, not sent; a run with no copy says so.
def test_a_long_change_is_cut_and_a_run_without_a_copy_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(dv, "MAX_FILE_LINES", 3)
    [f] = dv.parse_patch("diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1,0 +1,5 @@\n"
                         + "".join(f"+{i}\n" for i in range(5)))
    assert f["added"] == 5 and f["cut"] == 2 and len(f["hunks"][0]["lines"]) == 3
    (tmp_path / graph.HOST_DIR).mkdir()
    got = dv.change_of(tmp_path)
    assert got["source"] == "" and got["files"] == [] and "no copy" in got["why"]


# A name as people read it, whatever git writes for one; a line with a character that ends one for some programs is one line.
def test_a_patch_is_read_by_gits_own_lines_and_names():
    got = dv.parse_patch('diff --git "a/\\303\\251 \\"x\\".py" "b/\\303\\251 \\"x\\".py"\nBinary files differ\n'
                         "diff --git a/a b/c.py b/a b/c.py\nold mode 100644\nnew mode 100755\n"
                         "diff --git a/w.py b/w.py\n--- a/w.py\n+++ b/w.py\n@@ -1 +1,2 @@\n-one\r\n+two\r\n"
                         "+a\rdiff --git a/x b/x\u2028+++ b/x\n")
    assert [f["path"] for f in got] == ['é "x".py', "a b/c.py", "w.py"]
    assert [x[3] for x in got[2]["hunks"][0]["lines"]] == [
        "one", "two", "a<U+000D>diff --git a/x b/x<U+2028>+++ b/x"]
    assert dv.visible("+a\rb\r\n") == "+a<U+000D>b\r\n"


# What a step says it made: its agent's own closing message, however long, else its tool's
# line; nothing for one that says only that it finished, or that failed.
def test_what_a_step_says_it_made():
    def said(detail, status="completed", own=""):
        return dv._said({"status": status, "detail": detail, "said": own})

    own = "Built the home page.\n\n- A hero with the watch. " + "Every page has it. " * 200
    assert said("Claude Code finished its task in 12 model requests.", own=own) == own.strip()
    assert said("DuckDB ran the query: 12 rows.") == "DuckDB ran the query: 12 rows."
    assert said("Claude Code finished its task in 12 model requests.") == ""
    assert said("Codex finished its turn.") == "" and said("done") == "" and said("") == ""
    assert said("It broke.", "failed", own="Sorry") == ""


# A step without an id (a damaged workflow file) is passed over: the others keep their order.
def test_a_step_without_an_id_is_passed_over():
    wf = {"start": "b", "nodes": [{"type": "entry"}, {"id": 5, "type": "entry"}, {"id": "a", "type": "entry"},
                                  {"id": "b", "type": "agent"}], "edges": []}
    assert dv.order(wf) == ["b", "a"]


# One that was made ready and never started has an ending too: the next that starts is one that runs all the same.
def test_an_ending_without_a_start_hides_no_running_step():
    def going(*events: str) -> bool:
        return dv._going([{"event": f"adapter_{e}", "state": "a"} for e in events], {"a"})

    assert going("finished", "started") and going("started", "finished", "started")
    assert not going("finished") and not going("started", "finished") and not going()
