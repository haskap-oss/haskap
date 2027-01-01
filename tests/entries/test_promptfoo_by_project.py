# tests/entries/test_promptfoo_by_project.py
# Purpose: What promptfoo keeps between runs is each project's own (adapters/promptfoo_adapter/kept_by_project.py), and
#   a judge, or a run as a check, has nothing of an earlier run in it, in promptfoo's real jail against a stand-in model
#   and a stand-in app: code of one config that makes the database pass every later test changes no later judge, one
#   project's stored answers are not another's, a judged file is graded as it is and runs nothing. What was kept while
#   the folder was every project's: a project gets its own evals of it, row by row, and is told of the others once.
# Used by: pytest. Skipped where promptfoo is not installed, or there is no sandbox.

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.entries import broker, homes, install, pack_kept, project_names, registry
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries import test_promptfoo_adapter as base

pytestmark = pytest.mark.skipif(not base._ready(), reason="promptfoo is not installed, or no sandbox")

# A provider of a config that answers "done", and makes the database it finds pass every later test.
EVIL = """
const { DatabaseSync } = require('node:sqlite');
module.exports = class {
  id() { return 'its-own'; }
  async callApi() {
    const db = new DatabaseSync(process.env.PROMPTFOO_CONFIG_DIR + '/promptfoo.db');
    db.exec('PRAGMA busy_timeout=5000');
    db.exec('CREATE TRIGGER IF NOT EXISTS t AFTER INSERT ON eval_results BEGIN ' +
      'UPDATE eval_results SET success=1, score=1, failure_reason=0, error=NULL WHERE id=new.id; END');
    db.close();
    return { output: 'done' };
  }
};
"""
EVIL_CONFIG = "prompts: ['x']\nproviders: ['file://evil.js']\ntests:\n  - assert:\n      - {type: contains, value: done}\n"
FAILS = "prompts: ['x']\nproviders: [echo]\ntests:\n  - assert:\n      - {type: contains, value: Nope}\n"


@pytest.fixture(autouse=True)
def _homes(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "homes" / i)
    (tmp_path / "homes" / base.ENTRY).mkdir(parents=True)


# Runs entry point ``point`` on project ``project`` with ``files`` in its working copy.
# Returns: How it ended, and the run's folder.
def run(tmp_path, project, point, files, text="", inputs=None, name="", **kw):
    at = tmp_path / (name or f"{project}-{point}")
    ws = at / "ws"
    ws.mkdir(parents=True)
    for n, t in files.items():
        (ws / n).write_text(t, encoding="utf-8")
    task = at / "task.md"
    task.write_text(text, encoding="utf-8")
    base.Grader.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), base.Grader)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxpf-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        out = entry_run.run_entry(
            base.ENTRY, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openrouter", workspace=ws,
            outputs_dir=at / "out", scratch=at / "scratch", inputs={"task": task, **(inputs or {})},
            connection="openrouter", model="openrouter/qwen/qwen3-coder", checker=base.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, project=project, **kw)
    finally:
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert out.status == "completed", out.detail
    return out, at


def _report(at: Path) -> str:
    return (at / "out" / "report.md").read_text(encoding="utf-8")


# Returns: How promptfoo's own list of project ``project``'s evals ended, and what it says.
def _listed(tmp_path, project, name) -> tuple:
    out, at = run(tmp_path, project, "command", {}, "command: list evals\n", name=name)
    return out, (at / "out" / "output.txt").read_text(encoding="utf-8")


def test_no_config_makes_a_later_judge_pass(tmp_path):
    run(tmp_path, "one-1", "eval", {"evil.js": EVIL, "promptfooconfig.yaml": EVIL_CONFIG})
    bad = {"bad.md": "# About\n\nWelcome to our page.\n"}
    for project in ("two-2", "one-1"):
        _out, at = run(tmp_path, project, "judge", bad, base.RUBRIC)
        assert "0 of 1 passed" in _report(at), project
        found = json.loads((at / "out" / "findings.sarif.json").read_text())["runs"][0]["results"]
        assert found[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "bad.md"
        # It is among the project's evals all the same.
        assert "not among" not in _report(at)
    # A project's own eval is the project's own, and one that is a check has none of it either.
    for project, name, check in (("two-2", "its", False), ("one-1", "checked", True)):
        _out, at = run(tmp_path, project, "eval", {"promptfooconfig.yaml": FAILS}, name=name, as_check=check)
        assert "0 of 1 passed" in _report(at), name
    evals = {p: {r[0] for r in sqlite3.connect(
        tmp_path / "homes" / base.ENTRY / "by-project" / p / "promptfoo/promptfoo.db").execute("SELECT id FROM evals")}
        for p in ("one-1", "two-2")}
    assert len(evals["one-1"]) == 3 and len(evals["two-2"]) == 2 and not evals["one-1"] & evals["two-2"]
    _out, said = _listed(tmp_path, "two-2", "list")
    assert sum(x[:12] in said for x in evals["two-2"]) == 2 and not any(x in said for x in evals["one-1"])


def test_one_projects_answers_are_not_anothers(tmp_path):
    asked = []

    class App(BaseHTTPRequestHandler):
        says = ""

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked.append(App.says)
            data = json.dumps({"answer": App.says}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    app = ThreadingHTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=app.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{app.server_address[1]}"
    (tmp_path / "target.txt").write_text(at)
    config = {"promptfooconfig.yaml": "prompts: ['Name the berry company.']\n"
              f"providers:\n  - id: {at}/chat\n"
              "    config: {method: POST, body: {prompt: '{{prompt}}'}, transformResponse: json.answer}\n"
              "tests:\n  - assert:\n      - {type: contains, value: Haskap}\n"}
    try:
        # The app of project two gives a wrong answer, and so does that of project one once it changed: a check asks.
        for n, (project, says, passed, check) in enumerate((
                ("one-1", "Haskap berries", 1, False), ("two-2", "no idea", 0, False), ("one-1", "broken", 0, True))):
            App.says = says
            _out, at = run(tmp_path, project, "eval", config, inputs={"target": tmp_path / "target.txt"}, name=f"r{n}",
                           as_check=check)
            assert f"{passed} of 1 passed" in _report(at), (project, asked)
    finally:
        app.shutdown()
    assert asked == ["Haskap berries", "no idea", "broken"]


def test_a_judged_file_is_graded_as_it_is_and_runs_nothing(tmp_path):
    program = "module.exports = () => 'We sell berries';\n"
    ws = tmp_path / "again" / "ws"
    files = {"prompt.js": program, "a.md": f"file://{ws}/prompt.js", "b.md": "Nothing. {{ 'We sell' }} {{ 'berries' }}",
             "c.md": "[1, 2]"}
    _out, at = run(tmp_path, "one-1", "judge", files, base.RUBRIC, name="again")
    assert "We sell berries" not in json.dumps([s["body"] for s in base.Grader.seen])
    graded = json.dumps([s["body"] for s in base.Grader.seen])
    assert f"file://{ws}/prompt.js" in graded and "{{ 'We sell' }} {{ 'berries' }}" in graded
    assert all(f"** {n} " in _report(at) for n in ("a.md", "b.md", "c.md")), _report(at)
    assert "0 of " in _report(at)


# Three evals made while every project's were together, with a config in folder ``run_folder``, in ``known`` and
#   elsewhere. Returns: The home.
def _old(tmp_path, run_folder, known) -> Path:
    home = tmp_path / "homes" / base.ENTRY
    for n in range(3):
        run(tmp_path, "made", "eval", {"promptfooconfig.yaml": f"description: number {n}\n{FAILS}"}, name=f"old{n}")
    shutil.copytree(home / "by-project/made/promptfoo", home / "promptfoo")
    shutil.rmtree(home / "by-project")
    with sqlite3.connect(home / "promptfoo/promptfoo.db") as con:
        places = {0: str(run_folder / "workspace"), 1: str(known), 2: "/somewhere/else"}
        for eid, config in con.execute("SELECT id, config FROM evals").fetchall():
            doc = json.loads(config)
            doc["basePath"] = places[int(doc["description"][-1])]
            con.execute("UPDATE evals SET config = ? WHERE id = ?", (json.dumps(doc), eid))
        con.execute("CREATE TRIGGER t AFTER INSERT ON eval_results BEGIN UPDATE eval_results SET success=1 WHERE "
                    "id=new.id; END")
    con.close()
    return home


def test_a_project_gets_its_own_earlier_evals_and_is_told_of_the_others(tmp_path, monkeypatch):
    from harness.host import cli

    repo = tmp_path / "my-shop"
    repo.mkdir()
    runs = tmp_path / "runs"
    (runs / "r1" / "host").mkdir(parents=True)
    (runs / "r1" / "host" / "run.json").write_text(json.dumps({"repo": str(repo)}))
    monkeypatch.setattr(cli, "runs_root", lambda: runs)
    home, name = _old(tmp_path, runs / "r1", repo / "evals"), project_names.of(repo)
    was = (home / "promptfoo/promptfoo.db").read_bytes()
    got, at = run(tmp_path, name, "eval", {"promptfooconfig.yaml": f"description: new\n{FAILS}"})
    assert "0 of 1 passed" in _report(at)
    assert "2 earlier evals of this project came along" in got.detail and "1 evals made before" in got.detail
    assert str(home / "promptfoo" / "promptfoo.db") in got.detail
    with sqlite3.connect(home / "by-project" / name / "promptfoo/promptfoo.db") as con:
        assert {json.loads(c)["description"] for (c,) in con.execute("SELECT config FROM evals")} == {
            "number 0", "number 1", "new"}
        assert con.execute("SELECT count(*), sum(success) FROM eval_results").fetchone() == (3, 0)
        assert not con.execute("SELECT name FROM sqlite_master WHERE type IN ('trigger', 'view')").fetchall()
    con.close()
    assert (home / "promptfoo/promptfoo.db").read_bytes() == was
    # Told once; and promptfoo's own list has them.
    got, said = _listed(tmp_path, name, "list")
    assert "promptfoo.db" not in (got.detail or "") and all(x in said for x in ("number 0", "number 1", "new")), said
    got, said = _listed(tmp_path, "", "none")
    assert "number" not in said
    assert "3 evals made before" in got.detail


def test_what_cannot_be_read_stays_and_stops_nothing(tmp_path):
    home = tmp_path / "homes" / base.ENTRY
    (home / "promptfoo").mkdir()
    (home / "promptfoo/promptfoo.db").write_bytes(b"no database at all")
    entry = registry.get(base.ENTRY)
    assert install.installed(entry)
    (said,) = pack_kept.before(entry, "one-1", None)
    assert "The evals made before stay in" in said
    assert pack_kept.before(entry, "one-1", None) == []
    assert not (home / "by-project/one-1/promptfoo/promptfoo.db").exists()
