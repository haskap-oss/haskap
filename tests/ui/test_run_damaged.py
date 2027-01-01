# tests/ui/test_run_damaged.py
# Purpose: A damaged file of a run takes only its own part from the run's page (harness.ui.host_runs.view), its graph and
#   its row in the list of runs, and each of them says that a part is missing ("damaged"), in one line on the page; a
#   whole run says nothing of it; and one odd line in what Haskap said as it drove the run, one odd note or one odd
#   question takes only itself away (harness.runtime.damaged).
# Used by: pytest (scripts/run_tests.py collects it).
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import types

import pytest

from harness.entries import ask_person, steering
from harness.host import live_driving, runs
from harness.platform import native
from harness.ui import host_runs
from tests.support.browser import CHROME
from tests.ui.test_run_graph_did import ODD, _with, run  # noqa: F401 - the run is a fixture
from tests.ui.test_run_questions_ui import _page, _running, _two_steps

LINE = "Part of this run’s record cannot be read."


# Returns: (the run's page, its graph, its row in the list) in folder ``d``; ``has_graph``: whether there is one to draw.
def _shown(d, has_graph=True):
    state = types.SimpleNamespace(host_runs_root=d.parent)
    code, page = host_runs.view(state, d.name)
    drawn, graph = host_runs.run_graph(state, d.name)
    assert (code, drawn) == (200, 200 if has_graph else 404), (page, graph)
    return page, graph, next(r for r in host_runs.listing(state)["runs"] if r["run_id"] == d.name)


# Returns: Whether (the page, the graph, the row) say that a part is missing.
def _said(d) -> tuple[bool, ...]:
    return tuple(bool(x.get("damaged")) for x in _shown(d))


def test_what_waits_on_you_and_what_is_held_say_when_they_cannot_be_read(run):  # noqa: F811
    d, _graph = run
    first = ask_person.ask(d, "Which folders?", ["Only src", "All"], entry_id="gitleaks", step="s3-gitleaks")
    ask_person.ask(d, "Which format?", ["Markdown"], entry_id="gitleaks", step="s3-gitleaks")
    steering.hold(d, "s6-superpowers", True)
    steering.post(d, "Mind the tests.", step="s6-superpowers")
    page, graph, row = _shown(d)
    assert (len(page["asking"]), row["asking"], _said(d)) == (2, 2, (False, False, False))
    assert "damaged" not in row and [x["kind"] for x in graph["did"]].count("hold") == 1
    asked = d / "questions" / "pending" / f"{first['id']}.json"
    kept = asked.read_text(encoding="utf-8")
    # A question cut off, one that is another thing, one with a value no question has: the other is still asked.
    for bad in (kept[:40], "[]", "", json.dumps({**json.loads(kept), "max_s": "soon"}), "[" * 100000):
        asked.write_text(bad, encoding="utf-8")
        page, graph, row = _shown(d)
        assert (len(page["asking"]), row["asking"], page["damaged"], row["damaged"]) == (1, 1, True, True), bad[:40]
    asked.write_text(kept, encoding="utf-8")
    # A step's stop: it is not drawn, and that is said.
    held = next((d / steering.HOLDS).glob("*.json"))
    kept = held.read_text(encoding="utf-8")
    held.write_text("{", encoding="utf-8")
    page, graph, row = _shown(d)
    assert "hold" not in [x["kind"] for x in graph["did"]] and page["damaged"] and graph["damaged"] and row["damaged"]
    held.write_text(kept, encoding="utf-8")
    # The run's own two files, and the browser's approval.
    for name in ("host/status.json", "host/run.json"):
        was = (d / name).read_bytes()
        (d / name).write_bytes(b"\xff{")
        page, _g, row = _shown(d)
        assert page["damaged"] and row["damaged"], name
        (d / name).write_bytes(was)
    (d / "host" / "changes.json").write_text("null\n", encoding="utf-8")
    assert _said(d) == (False, False, False), "a file that holds nothing is whole"


# A file nobody may read, or a named pipe in its place (which waits for whoever opens it), takes only its own part too, and
# that is said.
@pytest.mark.skipif(not hasattr(os, "mkfifo") or os.geteuid() == 0, reason="no named pipes here, or root, who may read all")
def test_a_file_that_cannot_be_opened_is_said_and_never_waited_for(run):  # noqa: F811
    d, _graph = run
    asked = ask_person.ask(d, "Which folders?", ["Only src"], entry_id="gitleaks", step="s3-gitleaks")
    steering.hold(d, "s6-superpowers", True)
    live_driving.log(d, {"at": "s1-superpowers", "kind": "note", "to": "s2-superpowers", "note": "Mind it."})
    assert _said(d) == (False, False, False)
    held = next((d / steering.HOLDS).glob("*.json"))
    host = ("run.json", "status.json", "workflow.json", "live.json")
    files = [d / "host" / n for n in host] + [d / "questions" / "pending" / f"{asked['id']}.json", held,
                                                d / "host" / "driving" / "log.jsonl", d / "audit.jsonl"]
    for path in files:
        kept = path.read_bytes()
        for how in ("closed", "pipe"):
            if how == "pipe":
                path.unlink()
                os.mkfifo(path)
            else:
                path.chmod(0)
            got = []
            look = threading.Thread(target=lambda got=got, path=path: got.append(_shown(d, path.name != "workflow.json")), daemon=True)
            look.start()
            look.join(60)
            assert got, (path, how)
            # (The graph and the row say it of what they show.)
            assert got[0][0]["damaged"], (path, how)
            assert got[0][2].get("damaged") or path.parent.name == "driving" or path.name in ("audit.jsonl", "workflow.json"), (path, how)
            path.unlink()
            path.write_bytes(kept)
    assert _said(d) == (False, False, False)
    # What says which process works on it, by what it holds; a question that is a link; a folder that may not be looked into.
    live = d / "host" / "live.json"
    kept = live.read_bytes()
    for bad in (b"\xff{", b"", b"{", b"[]", b"{}", b'{"pid": "1"}'):
        live.write_bytes(bad)
        page, _graph, row = _shown(d)
        assert page["damaged"] and row["damaged"], bad
    live.write_bytes(kept)
    question = d / "questions" / "pending" / f"{asked['id']}.json"
    question.rename(d / "elsewhere.json")
    question.symlink_to(d / "elsewhere.json")
    page, _graph, row = _shown(d)
    assert page["damaged"] and row["damaged"] and not page["asking"]
    question.unlink()
    (d / "elsewhere.json").rename(question)
    for folder in (d / "questions", d / "questions" / "pending", d / steering.HOLDS):
        folder.chmod(0)
        try:
            page, _graph, row = _shown(d)
        finally:
            folder.chmod(0o700)
        assert page["damaged"] and row["damaged"], folder
    assert _said(d) == (False, False, False)


# A run whose folder may not be looked into says so in the list, and takes none of the others away. Who must know of every run
# that works is told that it cannot.
@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="no such folders here, or root, who may look into all")
def test_a_run_whose_folder_is_closed_takes_only_itself_from_the_list(run):  # noqa: F811
    d, _graph = run
    other = d.parent / "host-20270101-000000-closed"
    shutil.copytree(d, other)
    state = types.SimpleNamespace(host_runs_root=d.parent)
    assert {r["run_id"] for r in host_runs.listing(state)["runs"]} == {d.name, other.name}
    for closed in (other / "host", other):
        closed.chmod(0)
        try:
            rows = {r["run_id"]: r for r in host_runs.listing(state)["runs"]}
            assert rows[other.name]["damaged"] and "damaged" not in rows[d.name] and len(rows) == 2
            assert [r["run_id"] for r in runs.list_runs(d.parent)] == [d.name]
            assert list(native.part("run_lists").noted(d.parent, 50)) == [d.name]
            # (Also where only the newest are asked for: when that one began is not known.)
            for most in (None, 1):
                with pytest.raises(PermissionError):
                    runs.list_runs(d.parent, most, lenient=False)
        finally:
            closed.chmod(0o700)
    assert len(runs.list_runs(d.parent, lenient=False)) == 2


# 300 lines of what Haskap said, one of them with a time that is none: only that line is missing.
@pytest.mark.parametrize("at", ["soon", [1], {"a": 1}, 10 ** 400, "9" * 5000 + "x"])
def test_one_impossible_time_takes_only_its_own_line(run, at):  # noqa: F811
    d, graph = run
    for n in range(300):
        live_driving.log(d, {"at": "s1-superpowers", "kind": "note", "to": "s2-superpowers", "note": f"Note {n}."})
    log = d / "host" / "driving" / "log.jsonl"
    lines = log.read_text(encoding="utf-8").splitlines()
    log.write_text("\n".join([*lines[:7], json.dumps({**json.loads(lines[7]), "ts": at}), *lines[8:]]) + "\n", encoding="utf-8")
    got = graph()
    assert [x["text"] for x in got["did"]] == [f"Note {n}." for n in range(300) if n != 7] and got["damaged"]
    # A line that is no text or no JSON is left out too; the last one may still be being written.
    log.write_bytes(b"\xff\xfe\n" + "\n".join(lines).encode() + b'\n{"at": "s1')
    got = graph()
    assert len(got["did"]) == 300 and got["damaged"]
    log.write_bytes("\n".join(lines).encode() + b'\n{"at": "s1')
    got = graph()
    assert len(got["did"]) == 300 and "damaged" not in got


# Every file of a run damaged in turn, whole or in any value of it: its page is given, its row is listed.
def test_a_damaged_file_never_takes_the_whole_page(run):  # noqa: F811
    d, _graph = run
    live_driving.log(d, {"at": "s1-superpowers", "kind": "note", "to": "s2-superpowers", "note": "Mind it."})
    ask_person.ask(d, "Which folders?", ["Only src"], entry_id="gitleaks", step="s3-gitleaks")
    steering.hold(d, "s6-superpowers", True)
    state = types.SimpleNamespace(host_runs_root=d.parent)

    # Checks that both are there with file ``path`` holding ``what``.
    def there(path, what) -> None:
        assert host_runs.view(state, d.name)[0] == 200, (path, what)
        assert host_runs.run_graph(state, d.name)[0] in (200, 404), (path, what)
        assert [r["run_id"] for r in host_runs.listing(state)["runs"]] == [d.name], (path, what)

    for path in sorted(d.rglob("*.json*")):
        kept = path.read_bytes()
        for bad in (b"\xff\xfe{", b"", b"{", b"[]", b"[" * 100000):
            path.write_bytes(bad)
            there(path, bad[:9])
        path.chmod(0)
        there(path, "what nobody may read")
        path.chmod(0o600)
        line = kept.decode().splitlines()[0] if path.suffix == ".jsonl" else kept.decode()
        for other in ODD[:4]:
            for one in _with(json.loads(line), other):
                path.write_text(json.dumps(one) + "\n", encoding="utf-8")
                there(path, one)
        path.write_bytes(kept)
    assert _said(d) == (False, False, False), "all of it is there again"


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_page_and_the_row_say_it_in_one_line(journey, tmp_path, monkeypatch):
    from harness.haskap_agents import planner
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d = _two_steps(state.host_runs_root, "host-20261121-120000-aaaaaa")
    driver = _running(d)
    steering.hold(d, "s1-gitleaks", True)
    held = next((d / steering.HOLDS).glob("*.json"))
    kept = held.read_text(encoding="utf-8")
    planner_standin.install(monkeypatch).queue.append([("text", "Hello.")])
    page = _page(journey, tmp_path)
    lines = ("return [...document.querySelectorAll('[data-part=run-damaged], [data-part=side-damaged]')]"
             ".filter(x => x.getClientRects().length).map(x => x.dataset.part + ': ' + x.innerText)")
    try:
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Check for secrets', connection: '"
                      + planner_standin.CONNECTION + "'}); await until(async () => "
                      "!(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id", timeout=60)
        planner.record_run(cid, {"run_id": d.name, "folder": str(d), "task_version": 1, "at": time.time()})
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector('[data-part=ws-open]'), 30000);"
                " await loadSidebar(); wsOpen('workflow'); await until(() => document.querySelector('[data-part=run-status-state]'), 30000);"
                " await new Promise(r => setTimeout(r, 800)); return 1", timeout=70)
        assert page.js(lines) == []
        held.write_text("{", encoding="utf-8")
        page.js("await until(() => document.querySelector('[data-part=run-damaged]:not([hidden])'), 30000); await loadSidebar();"
                " await until(() => document.querySelector('#list [data-part=side-damaged]'), 10000); return 1", timeout=50)
        said = page.js(lines)
        assert "run-damaged: " + LINE in said and "side-damaged: " + LINE in said, said
        assert page.js("return document.querySelectorAll('[data-part=run-damaged]:not([hidden])').length") == 1
        # (Its row shows all of it, however narrow the sidebar.)
        assert page.js("const m = document.querySelector('#list [data-part=side-damaged]'); return m.scrollWidth <= m.clientWidth + 1")
        held.write_text(kept, encoding="utf-8")
        page.js("await until(() => !document.querySelector('[data-part=run-damaged]:not([hidden])'), 30000); await loadSidebar();"
                " await until(() => !document.querySelector('[data-part=side-damaged]'), 10000); return 1", timeout=50)
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()
