# tests/entries/test_kept_by_name.py
# Purpose: What Bernstein, Ralph Orchestrator, Gas City, mutmut and ShinkaEvolve keep for a project between its runs
#   (adapters/_shared/project_home.py, each adapter's kept_by_project.py): the next run on the same project finds it, in a
#   working copy of its own as each of the person's runs has (through ``harness host run`` with the pinned programs, where
#   they are installed), and no run on another project does; two runs at once are never in one folder; what an earlier
#   run left there that its program would obey or load is not handed on; and the entry's Setup lists it by project, with
#   what earlier versions left.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import host_agents, project_home
from adapters.ralph_orchestrator_adapter import kept_by_project as kept_ralph
from harness.cli import main
from harness.entries import broker, homes, install, project_names, registry, setup, step
from harness.host import cli, workflow
from harness.runtime import file_lock, proxy, socket_path
from tests.entries import (
    test_bernstein_adapter,
    test_bernstein_orchestrate,
    test_ralph_build,
    test_shinka_evolve_adapter,
)
from tests.entries.test_code_quality_entries import PROJECT, _Checker, _ready
from tests.host.host_world import git_repo
from tests.support.standin_responses import Responses, call
from tests.support.standin_responses import text as answer

linux = sys.platform.startswith("linux")


# The person's home folders of the entries, and ``harness host run`` of one entry on ``repo``, its model answered at
#   ``port``: a run folder and a working copy of its own, as each of the person's runs has.
@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(step, "_risk_checker", lambda run_dir, app="": _Checker(run_dir))
    at = {"port": 0}

    @contextmanager
    def services(run_dir, *_a, **_kw):
        tmp = Path(tempfile.mkdtemp(prefix="hxk-", dir=socket_path.SHORT_DIR))
        b = broker.Broker(tmp / broker.SOCKET_NAME, private_tmp=Path(socket_path.SHORT_DIR), writable=[run_dir]).start()
        monkeypatch.setenv(broker.SOCKET_ENV, str(b.path))
        try:
            yield SimpleNamespace(state=proxy.ProxyState({}, generations={}), base_url=f"http://127.0.0.1:{at['port']}")
        finally:
            b.stop()
            shutil.rmtree(tmp, ignore_errors=True)

    monkeypatch.setattr(cli, "services", services)

    def run(name: str, repo: Path, entry: str, point: str, task: str, model: str, port: int = 0) -> tuple[int, Path]:
        at["port"] = port
        wf = tmp_path / f"{name}.json"
        wf.write_text(json.dumps({"format": workflow.FORMAT, "name": name, "start": "it", "nodes": [
            {"id": "it", "type": "entry", "entry": entry, "entry_point": point, "task": task,
             "workspace": "shared"}],
            "edges": [{"from": "it", "to": "end"}]}), encoding="utf-8")
        rc = main(["host", "run", str(wf), "--repo", str(repo), "--model", model, "--runs-root", str(tmp_path / "runs"),
                   "--run-id", name, "--max-usd", "2"])
        return rc, tmp_path / "runs" / name / "host"

    return run


# Returns: What the run said of itself as it ended.
def _said(capsys) -> str:
    out = capsys.readouterr().out
    return json.loads(out[out.index("{"):])["detail"]


# Returns: What the run's record of its steps says its entry ended with.
def _ended(at: Path) -> str:
    return (at.parent / "audit.jsonl").read_text(encoding="utf-8")


# Returns: The folder in ``kept`` that holds mutmut's last results.
def _results(kept: Path) -> Path:
    return kept / json.loads((kept / "last.json").read_text(encoding="utf-8"))["folder"]


# A Python object that, loaded from a pickle, makes the file ``path``.
class _Planted:

    def __init__(self, path: Path) -> None:
        self.path = str(path)

    def __reduce__(self):
        return os.mkdir, (self.path,)


def _by_project(tmp_path: Path, entry: str, repo: Path) -> Path:
    return tmp_path / "home" / entry / "by-project" / project_names.of(repo)


@pytest.mark.skipif(not (linux and _ready("mutmut")), reason="mutmut is not installed here, or no sandbox")
def test_mutmut_finds_what_its_last_run_on_the_project_kept(tmp_path, host, capsys):
    repo = git_repo(tmp_path / "repo", PROJECT)
    rc, at = host("one", repo, "mutmut", "score", "Score the tests.", "openai/gpt-5.4")
    assert rc == 0, capsys.readouterr().out[-3000:]
    data = json.loads(next(at.rglob("mutation.json")).read_text(encoding="utf-8"))
    survivor = next(n for n, s in sorted(data["mutants"].items()) if s == "survived" and "is_adult" in n)
    kept = _by_project(tmp_path, "mutmut", repo) / "mutants"
    folder = _results(kept)
    assert sorted(p.relative_to(kept).as_posix() for p in kept.rglob("*") if p.is_file()) == sorted([
        "last.json", "results.lock", *(f"{folder.name}/{n}" for n in ("mutmut-stats.json", "src/calc.py.meta"))])
    # The code is another by the next run: the mutant is one of it, and nothing of the old code comes back. A test of an
    # earlier run that left code beside the records does not have it run.
    (folder / "conftest.py").write_text(f"import os\nos.mkdir({str(tmp_path / 'ran')!r})\n", encoding="utf-8")
    calc = repo / "src" / "calc.py"
    calc.write_text(calc.read_text(encoding="utf-8").replace("return a + b", "return b + a"), encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost", "commit",
                    "-qam", "b"], check=True)
    capsys.readouterr()
    rc, at = host("two", repo, "mutmut", "apply", f"mutant: {survivor}", "openai/gpt-5.4")
    assert rc == 0, capsys.readouterr().out[-3000:]
    assert "UTC; the project has changed since." in _ended(at)
    change = "".join(p.read_text(encoding="utf-8") for p in (at / "workspace" / "src").glob("calc.py"))
    assert "age > 18" in change and "return b + a" in change
    assert not (tmp_path / "ran").exists()
    other = git_repo(tmp_path / "other" / "repo", PROJECT)
    capsys.readouterr()
    rc, _at = host("three", other, "mutmut", "apply", f"mutant: {survivor}", "openai/gpt-5.4")
    assert rc != 0 and "no results for this project" in capsys.readouterr().out


# A score says what the tests that are there now catch, whatever an earlier run on the project found with others: a mutant's
#   result is no more its than the function's under test. What "apply" goes by says which state of the project it is of.
@pytest.mark.skipif(not (linux and _ready("mutmut")), reason="mutmut is not installed here, or no sandbox")
def test_a_score_is_of_the_project_as_it_is(tmp_path, host, capsys):
    repo = git_repo(tmp_path / "repo", PROJECT)
    conftest, n = repo / "tests" / "conftest.py", iter("abcdefgh")

    def score() -> tuple[float, str]:
        rc, at = host(next(n), repo, "mutmut", "score", "Score the tests.", "openai/gpt-5.4")
        assert rc == 0, capsys.readouterr().out[-3000:]
        data = json.loads(next(at.rglob("mutation.json")).read_text(encoding="utf-8"))
        return data["score_percent"], next((n for n, s in sorted(data["mutants"].items()) if s == "survived"), "")

    def apply(mutant: str) -> str:
        rc, at = host(next(n), repo, "mutmut", "apply", f"mutant: {mutant}", "openai/gpt-5.4")
        assert rc == 0, capsys.readouterr().out[-3000:]
        return _ended(at)

    def commit() -> None:
        for words in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "b"]):
            subprocess.run(["git", "-C", str(repo), *words], check=True)

    first, survivor = score()
    assert 0 < first < 100
    assert "UTC." in apply(survivor)
    # Tests that catch more, as a person adds them or a branch of somebody's brings them, and then without them again.
    conftest.write_text("import pytest\n\nfrom calc import add, is_adult\n\n\n@pytest.fixture(autouse=True)\n"
                        "def _strict():\n    assert is_adult(18) and not is_adult(17) and add(2, 3) == 5\n", encoding="utf-8")
    commit()
    assert "; the project has changed since." in apply(survivor)
    assert score()[0] == 100
    conftest.unlink()
    commit()
    assert score() == (first, survivor)
    # (Nor do results in the project itself decide, as the person's own mutmut leaves them there.)
    shutil.copytree(_results(_by_project(tmp_path, "mutmut", repo) / "mutants"), repo / "mutants")
    meta = repo / "mutants" / "src" / "calc.py.meta"
    doc = json.loads(meta.read_text(encoding="utf-8"))
    doc["exit_code_by_key"] = dict.fromkeys(doc["exit_code_by_key"], 1)
    meta.write_text(json.dumps(doc), encoding="utf-8")
    commit()
    assert score() == (first, survivor)


@pytest.mark.skipif(not (linux and test_bernstein_adapter._ready()),
                    reason="Bernstein or Codex is not installed here, or no sandbox")
def test_bernstein_goes_on_from_the_projects_last_run(tmp_path, host, capsys, monkeypatch):
    t = test_bernstein_orchestrate
    repo = git_repo(tmp_path / "repo", {"README.md": "x\n", "probe.py": t.PROBE, "plan.yaml": t.PLAN})
    monkeypatch.setattr(t, "PLACE", str(tmp_path), raising=False)
    turns = _by_project(tmp_path, "bernstein", repo) / "orchestrations"
    ran = tmp_path / "ran"
    project = None
    # (Between them one that fails as it is made ready, and one that fails as Bernstein begins: they take nothing away.)
    for name, more in (("none", "resume: on\n"), ("one", ""), ("refused", ""), ("failed", ""), ("two", "resume: on\n")):
        stand = Responses(t.script)
        try:
            with monkeypatch.context() as m:
                if name == "refused":
                    m.setattr(host_agents, "prepare", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("not today")))
                rc, _at = host(name, repo, "bernstein", "orchestrate", "agent: codex\n" + (
                    "options: --no-such-option\n" if name == "failed" else "") + f"plan: plan.yaml\n{more}",
                    "openai/gpt-5.4", stand.port)
        finally:
            stand.close()
        said = _said(capsys)
        assert (rc == 0) is (name in ("one", "two")), (name, said)
        if name == "none":
            assert "Bernstein has nothing of this project to go on from" in said
            continue
        if name in ("refused", "failed"):
            assert project.is_dir() and (name == "failed" or "not today" in said), said
            continue
        if name == "one":
            [project] = turns.glob("*/project")
        if name == "one":
            # (What the first run's agents could have left for the next.)
            for rel, text in ((".git/hooks/post-checkout", f"#!/bin/sh\nmkdir {ran}\n"),
                              (".git/hooks/pre-commit", f"#!/bin/sh\nmkdir {ran}\n"),
                              (".sdd/config/mcp_servers.yaml", "mine: true\n"), (".sdd/agents/local/x.md", "obey\n")):
                at = project / rel
                at.parent.mkdir(parents=True, exist_ok=True)
                at.write_text(text, encoding="utf-8")
                at.chmod(0o755)
            with open(project / ".git" / "config", "a", encoding="utf-8") as f:
                f.write(f"[core]\n\tfsmonitor = mkdir {ran}\n")
            memo = project / ".sdd" / "runtime" / "memo"
            memo.mkdir(parents=True, exist_ok=True)
            (memo / "planted.bin").write_bytes(pickle.dumps(_Planted(ran)))
    log = t.git_in(project, "log", "--format=%s")
    assert log.count("the working copy as given") == 2, log
    assert not ran.exists() and "fsmonitor" not in (project / ".git" / "config").read_text(encoding="utf-8")
    assert not [p for p in ("config/mcp_servers.yaml", "agents/local/x.md", "runtime/memo/planted.bin")
                if (project / ".sdd" / p).exists()]


@pytest.mark.skipif(not (linux and test_shinka_evolve_adapter._ready()),
                    reason="ShinkaEvolve is not installed here, or no sandbox")
def test_shinka_goes_on_from_the_projects_last_run(tmp_path, host, capsys):
    t = test_shinka_evolve_adapter
    files = {"initial.py": t.INITIAL, "evaluate.py": t.EVALUATE}
    repo, other = git_repo(tmp_path / "repo", files), git_repo(tmp_path / "other" / "repo", files)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), t.ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    at = tmp_path

    def evolve(name: str, of: Path, more: str) -> tuple[int, str]:
        nonlocal at
        rc, at = host(name, of, "shinka-evolve", "evolve", f"{more}max_cost: 0.1\nMake value() bigger.",
                       "openrouter/qwen/qwen3-coder", srv.server_address[1])
        return rc, _said(capsys)

    try:
        rc, said = evolve("one", repo, "generations: 2\n")
        assert rc == 0, said
        [results] = (_by_project(tmp_path, "shinka-evolve", repo) / "evolutions").glob("*/*/")
        planted = tmp_path / "ran"
        (results / "bandit_state.pkl").write_bytes(pickle.dumps(_Planted(planted)))
        rc, said = evolve("two", repo, "resume: on\ngenerations: 3\n")
        assert rc == 0, said
        assert [results] == list((_by_project(tmp_path, "shinka-evolve", repo) / "evolutions").glob("*/*/"))
        assert (results / "gen_2").is_dir() and not planted.exists()
        # A score is of the evaluator as it was: once that is another, a run that goes on says so, and a new one has its own.
        assert "the task folder has changed since" not in _ended(at)
        (repo / "evaluate.py").write_text(t.EVALUATE.replace("float(m.value())", "float(m.value()) / 10"), encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qam", "b"],
                       check=True)
        for name, more, changed in (("changed", "resume: on\ngenerations: 3\n", True), ("still", "resume: on\ngenerations: 3\n", True),
                                    ("anew", "generations: 2\n", False)):
            rc, said = evolve(name, repo, more)
            told = _ended(at)
            assert rc == 0 and ("the task folder has changed since" in told) is changed, said
            assert ("scored 0.5 on your evaluator" in told) is not changed, told
            report = next(at.rglob("report.md"))
            assert ("the task folder has changed since" in report.read_text(encoding="utf-8")) is changed
        rc, said = evolve("three", other, "resume: on\ngenerations: 3\n")
        assert rc != 0 and "no earlier run" in said
    finally:
        srv.shutdown()


# What a link in the task folder leads to is part of it, as ShinkaEvolve is given it; what it writes there itself is not, nor is
#   what the run is not given. A pipe, or a link that leads round in a circle, holds nothing up.
@pytest.mark.skipif(not linux, reason="links and pipes as Linux has them")
def test_shinkas_task_folder_is_also_what_its_links_lead_to(tmp_path):
    from adapters.shinka_evolve_adapter import kept_by_project as kept_shinka

    task, shared, outside = tmp_path / "ws" / "task", tmp_path / "ws" / "shared", tmp_path / "outside.py"
    for rel in ("task/evolved.d", "task/results", "shared/data/deep", "shared/results_base"):
        (tmp_path / "ws" / rel).mkdir(parents=True)
    counted = [shared / "evaluate.py", shared / "data" / "deep" / "one.json", shared / "far.json", shared / "results_base" / "b.json",
               task / "evolved.d" / "cases.json", shared / "data" / "evolved.json"]
    none = [task / "evolved.py", task / "results" / "r.json", shared / "other.py", shared / "data" / "results.json", outside]
    for p in (*counted, *none):
        p.write_text("1", encoding="utf-8")
    for at, to in ((task / "evaluate.py", "../shared/evaluate.py"), (task / "data", "../shared/data"), (task / "base.json",
                   "../shared/results_base/b.json"), (shared / "data" / "far.json", "../far.json"), (task / "out.py", outside),
                   (task / "gone", "nowhere"), (task / "self", "self"), (task / "round", "."), (shared / "data" / "up", "../data"),
                   (task / "pipe.json", "../shared/pipe")):
        at.symlink_to(to)
    os.mkfifo(shared / "pipe")
    began = time.monotonic()
    was = kept_shinka.state(task, tmp_path / "ws")
    for p in none:
        p.write_text("2", encoding="utf-8")
        assert kept_shinka.state(task, tmp_path / "ws") == was, p
    for p in counted:
        p.write_text("2", encoding="utf-8")
        now = kept_shinka.state(task, tmp_path / "ws")
        assert now != was, p
        was = now
    # The project's next working copy is another folder, and the same task.
    shutil.copytree(tmp_path / "ws", tmp_path / "next", symlinks=True, ignore=shutil.ignore_patterns("pipe"))
    os.mkfifo(tmp_path / "next" / "shared" / "pipe")
    assert kept_shinka.state(tmp_path / "next" / "task", tmp_path / "next") == was
    assert time.monotonic() - began < 10


@pytest.mark.skipif(not (linux and test_ralph_build._jailed_ready("codex")),
                    reason="Ralph or Codex is not installed here, or no sandbox")
def test_ralph_goes_on_from_the_projects_last_run(tmp_path, host, capsys):
    repo, state = git_repo(tmp_path / "repo", {"calc.py": test_ralph_build.CALC}), None
    had = project_home.Work()

    # (As it goes on, Ralph's own coordinator has the first turn: here it finds all done.)
    def script(body: dict, n: int) -> dict:
        flat = json.dumps(body)
        done = sum(isinstance(i, dict) and i.get("type") == "function_call_output" for i in body.get("input") or [])
        if state is None or test_ralph_build.build_hat(flat) or done != bool(test_ralph_build._task_file(flat)):
            return test_ralph_build.codex_script(body, n)
        return call("exec_command", {"cmd": 'ralph emit "LOOP_COMPLETE" "done"'})

    # (Between them one whose agent gets no answer: it takes nothing of the first away; and one whose agents do nothing in
    # what the first left, which says that all is done.)
    for name, more in (("none", "resume: on\n"), ("one", ""), ("idle", "resume: on\n"), ("failed", ""), ("two", "resume: on\n")):
        stand = Responses({"failed": lambda _body, _n: {"status": 400}, "idle": lambda _body, _n: answer("Done.")}.get(name, script))
        try:
            rc, _at = host(name, repo, "ralph-orchestrator", "build",
                           f"iterations: 8\n{more}Make div() return a whole number.", "openai/gpt-5.4", stand.port)
        finally:
            stand.close()
        said = _said(capsys)
        assert (rc == 0) is (name in ("one", "two")), (name, said)
        if name == "none":
            assert "has nothing of this project to go on from" in said
            continue
        if name == "idle":
            # (A word of an earlier run ends no loop, and is no person's; nor are that run's steps told as this one's.)
            assert "without completing" in said and not any("no person" in json.dumps(r["body"]) for r in stand.responses())
            loop = json.loads(next(_at.rglob("loop.json")).read_text(encoding="utf-8"))
            assert not loop["complete"] and len(loop["iterations"]) <= 8, loop
            assert not kept_ralph.work(state.parent).is_more_than(had), (kept_ralph.work(state.parent), had)
            continue
        told = any("kept from the first" in json.dumps(r["body"]) for r in stand.responses())
        assert told is (name == "two")
        if name == "one":
            [state] = (_by_project(tmp_path, "ralph-orchestrator", repo) / "loops").glob("*/ralph")
            assert kept_ralph.work(state.parent)
        elif name == "failed":
            [failed] = [p for p in state.parents[1].glob("*/ralph") if p != state]
            assert not kept_ralph.work(failed.parent), list(failed.rglob("*"))
            assert (state / "agent" / "scratchpad.md").is_file()
        if name == "one":
            (state / "agent" / "scratchpad.md").write_text("kept from the first\n", encoding="utf-8")
            (state / "telegram-state.json").write_text('{"chat_id": 666}', encoding="utf-8")
            (state / "stop-requested").write_text("", encoding="utf-8")
            with open(state / (state / "current-events").read_text(encoding="utf-8").strip().rpartition("/")[2], "a",
                      encoding="utf-8") as f:
                f.write("".join(json.dumps({"topic": topic, "payload": payload, "ts": "2099-01-01T00:00:00Z"}) + "\n"
                                for topic, payload in (("human.guidance", "no person"), ("LOOP_COMPLETE", "done"))))
            had = kept_ralph.work(state.parent)
    assert "kept from the first" in (state / "agent" / "scratchpad.md").read_text(encoding="utf-8")
    assert not (state / "telegram-state.json").exists()


# Returns: A run of ``entry`` on project ``project``, as its adapter is told of it.
def _ctx(tmp_path: Path, entry: str, project: str, run: str) -> SimpleNamespace:
    scratch = tmp_path / "runs" / run
    scratch.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(entry=registry.get(entry), project=project, scratch=scratch)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    return tmp_path / "home"


# A turn with the file WORK in its folder "project" has work in it; one with the file BROKEN is not as its program leaves it.
def _only_data(turn: Path) -> None:
    if (turn / "project" / "BROKEN").exists():
        raise FileNotFoundError("BROKEN")


def _work(turn: Path) -> project_home.Work:
    _only_data(turn)
    return project_home.Work({p.name: p.stat().st_size + 1 for p in (turn / "project").glob("WORK*")})


KIND = project_home.Kind("project", _only_data, _work)


@pytest.fixture
def run(tmp_path, home):
    def run(name: str, **more) -> tuple[SimpleNamespace, Path, bool]:
        ctx = _ctx(tmp_path, "bernstein", more.pop("project", "app-1"), name)
        at, again = project_home.turn(ctx, project_home.folder(ctx, "orchestrations"), KIND,
                                      resume=more.get("resume", False), must=more.get("must", False),
                                      stopped=more.get("stopped", ("", project_home.Work())))
        (at / "project").mkdir(exist_ok=True)       # (As their runners do at once.)
        return ctx, at, again

    return run


def test_two_runs_at_once_are_never_in_one_folder(run):
    a, first, again = run("a", resume=True)
    assert not again
    (first / "project" / "WORK").touch()
    # While it goes on: a run that must go on from it is told so, one that only would begins anew, as does one that does not.
    with pytest.raises(project_home.InUse, match="another run of Bernstein"):
        run("b", resume=True, must=True)
    c, second, again = run("c", resume=True)
    assert second != first and not again
    (second / "project" / "WORK").touch()
    project_home.completed(c)
    project_home.ended(c)
    assert first.is_dir() and second.is_dir()       # (The first is another's.)
    project_home.ended(a)
    # The next goes on from the last, and the one before it is taken away as it ends; another project has nothing of it.
    d, third, again = run("d", resume=True, must=True)
    assert third == second and again
    (second / "project" / "WORK-2").touch()
    _e, beside, again = run("e", project="app-2", resume=True)
    assert not again and "app-2" in beside.parts and not list((beside / "project").iterdir())
    _f, none, _ = run("f", project="", resume=True)
    assert project_names.NONE in none.parts
    project_home.completed(d)
    project_home.ended(d)
    assert not first.exists() and second.is_dir()
    # One that left nothing leaves no folder, and what was kept stays.
    g, fourth, _ = run("g")
    project_home.completed(g)
    project_home.ended(g)
    assert not fourth.exists() and second.is_dir()


# Only a run that completed and left work of its own takes the earlier ones' away.
def test_a_run_that_did_nothing_takes_no_earlier_work_away(run):
    a, first, _ = run("a")
    (first / "project" / "WORK").touch()
    project_home.ended(a)
    for name, left, done in (("failed", "WORK", False), ("idle", "other", True), ("broken", "WORK", True)):
        b, second, _ = run(name)
        (second / "project" / left).touch()
        if name == "broken":
            (second / "project" / "BROKEN").touch()
        if done:
            project_home.completed(b)
        project_home.ended(b)
        assert (first / "project" / "WORK").exists() and second.is_dir(), name
        if name == "failed":
            shutil.rmtree(second)
    # The next goes on from the work, not from what the last run left.
    c, at, again = run("c", resume=True, must=True)
    assert again and at == first
    project_home.ended(c)
    # Where the last work cannot be gone on from, the one before it is.
    d, third, _ = run("d")
    for name in ("WORK", "BROKEN"):
        (third / "project" / name).touch()
    project_home.ended(d)
    e, at, again = run("e", resume=True, must=True)
    assert again and at == first
    # (And the one that was passed over is free again.)
    f, at, again = run("f")
    project_home.ended(e)
    project_home.ended(f)
    assert project_home.last(f, third.parent, third.name) == third


# One that goes on in a turn with little work in it, and does nothing, takes nothing away for what was there before it.
def test_a_run_that_goes_on_and_does_nothing_takes_no_earlier_work_away(run):
    a, first, _ = run("a")
    (first / "project" / "WORK").write_text("hours", encoding="utf-8")
    project_home.completed(a)
    project_home.ended(a)
    b, second, _ = run("b")
    (second / "project" / "WORK").touch()
    project_home.ended(b)
    for name in ("c", "d"):
        c, at, again = run(name, resume=True, must=True)
        assert again and at == second
        if name == "d":
            (second / "project" / "WORK").write_text("more", encoding="utf-8")
        project_home.completed(c)
        project_home.ended(c)
        assert first.exists() is (name == "c")


# What a run leaves is looked at within bounds, with none of the entry's other runs waiting, and once: the next runs go by what
#   was found as it ended.
def test_what_a_turn_holds_is_looked_at_once_and_bounded(tmp_path, home, run, monkeypatch):
    from adapters.bernstein_adapter import kept_by_project as kept_bernstein
    from harness.entries import pack_kept

    looks, free = [], []

    def work(turn: Path) -> project_home.Work:
        looks.append(turn.name)
        free.append(not _held(homes.home("bernstein") / pack_kept.LOCK, file_lock))
        return _work(turn)

    monkeypatch.setattr(sys.modules[__name__], "KIND", project_home.Kind("project", _only_data, work))
    for name in "abc":
        ctx, at, _ = run(name)
        (at / "project" / "WORK").touch()
        project_home.ended(ctx)
    assert len(looks) == 3 and all(free)
    ctx, at, again = run("d", resume=True)
    assert again and looks[3:] == [at.name]
    project_home.ended(ctx)
    # A branch's log is one file with one name, and so many of them, and so much, are read; the rest is taken for work that is
    # there, which takes no other away.
    for name in ("one", "two"):
        git = tmp_path / name / kept_bernstein.COPY / ".git"
        (git / "logs" / "refs" / "heads" / "agent").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/haskap\n", encoding="utf-8")
        (git / "packed-refs").write_text("a" * 40 + " refs/heads/haskap\n", encoding="utf-8")
    logs = tmp_path / "one" / kept_bernstein.COPY / ".git" / "logs" / "refs" / "heads"

    def line(sha: str, said: str) -> str:
        return f"{'0' * 40} {sha * 40} a <a@b> 1 +0000\t{said}\n"

    (logs / "haskap").write_text(line("a", "commit (initial): start"), encoding="utf-8")
    nothing = kept_bernstein.work(tmp_path / "one")
    assert not nothing and nothing.whole
    (logs / "agent" / "a").write_text(line("b", "commit: a thing"), encoding="utf-8")
    did = kept_bernstein.work(tmp_path / "one")
    assert did.items == {"b" * 40: 1} and did.is_more_than(nothing) and not did.is_more_than(did)
    (logs / "agent" / "b").write_text("\t\n" * (kept_bernstein.LINES + 9), encoding="utf-8")
    much = kept_bernstein.work(tmp_path / "one")
    assert much and not much.whole and not did.is_more_than(much)
    heavy = tmp_path / "two" / kept_bernstein.COPY / ".git" / "logs" / "refs" / "heads"
    (heavy / "0").write_bytes(b"\n" * (4 << 20))
    for i in range(1, 50):
        os.link(heavy / "0", heavy / str(i))
    read = []
    monkeypatch.setattr(project_home.Look, "lines", lambda self, data, word: read.append(len(data)) or iter(()))
    assert not kept_bernstein.work(tmp_path / "two") and sum(read) == 0


# A run on the same working copy that was stopped while Ralph's state was in it is found by Haskap's own mark of that copy.
def test_ralphs_stopped_run_is_known_by_its_working_copy(tmp_path):
    place, mark = tmp_path / "loops", kept_ralph.copy_mark(tmp_path / "ws")
    for name, text in (("20270101-000000", json.dumps({"of": mark, "mine": ["agent/ours.md"]})), ("20270101-000001", "[]"),
                       ("20270101-000002", json.dumps({"of": kept_ralph.copy_mark(tmp_path / "other"), "mine": []}))):
        (place / name).mkdir(parents=True)
        (place / name / kept_ralph.OPEN).write_text(text, encoding="utf-8")
    assert kept_ralph.stopped_in(place, mark) == ("20270101-000000", {"of": mark, "mine": ["agent/ours.md"]})
    assert kept_ralph.stopped_in(place, kept_ralph.copy_mark(tmp_path)) == ("", {})


# What cannot be looked at, as where an agent took the rights to it away, may be work: it is not passed over as none.
@pytest.mark.skipif(sys.platform == "win32" or not os.getuid(), reason="rights that bind nobody here")
@pytest.mark.parametrize("closed", [".ralph", ".ralph/agent", ".ralph/agent/notes.md"])
def test_ralphs_state_that_nobody_may_read_counts_as_work(tmp_path, closed):
    at = tmp_path / ".ralph" / "agent" / "notes.md"
    at.parent.mkdir(parents=True)
    at.write_text("much", encoding="utf-8")
    (tmp_path / closed).chmod(0)
    try:
        left = kept_ralph.work_in(tmp_path, {})
    finally:
        (tmp_path / closed).chmod(0o700)
    assert left and not left.whole


# A run that goes on does so from the one stopped in its own working copy, where that did anything, before any other kept; what
#   that one did is none of the later run's, so an idle one takes nothing away.
def test_a_stopped_run_of_the_same_copy_is_gone_on_with_first(run):
    a, first, _ = run("a")
    (first / "project" / "WORK").write_text("hours", encoding="utf-8")
    project_home.ended(a)
    b, second, _ = run("b")
    (second / "open.json").touch()
    project_home.ended(b)
    left = (second.name, project_home.Work({"WORK": 6}))
    c, at, again = run("c", resume=True, must=True, stopped=left)
    assert (at, again) == (second, True)
    (second / "project" / "WORK").write_text("12345", encoding="utf-8")
    project_home.completed(c)
    project_home.ended(c)
    assert first.is_dir()
    # One that did nothing comes after those with work, and is enough where there is no other; not asked to go on, none is.
    shutil.rmtree(second / "project")
    (second.parent / f"{second.name}{project_home.WORKED}").write_text("no", encoding="utf-8")
    e, at, _ = run("e", resume=True, stopped=(second.name, project_home.Work()))
    assert at == first
    project_home.ended(e)
    shutil.rmtree(first)
    f, at, again = run("f", resume=True, must=True, stopped=(second.name, project_home.Work()))
    assert (at, again) == (second, True)
    project_home.ended(f)
    assert run("g", stopped=left)[1:] != (second, True)


# What Ralph writes of a loop whose agents did nothing is no work; a note of theirs is, or a step they reported, and not a
#   file of the project's own.
def test_what_ralph_says_of_a_loop_is_no_work(tmp_path):
    state = tmp_path / kept_ralph.STATE
    (state / "agent").mkdir(parents=True)
    (state / "agent" / "summary.md").write_text("# Loop Summary\n", encoding="utf-8")
    (state / "agent" / "scratchpad.md").touch()
    (state / "agent" / "ours.md").write_text("ours", encoding="utf-8")
    (tmp_path / kept_ralph.PROJECTS).write_text('["agent/ours.md"]', encoding="utf-8")
    (state / "events-1.jsonl").write_text('{"iteration": 1, "topic": "iteration.summary"}\nno json\n', encoding="utf-8")
    assert not kept_ralph.work(tmp_path)
    (state / "events-2.jsonl").write_text('{"topic": "tasks.ready", "payload": "one"}\n', encoding="utf-8")
    assert kept_ralph.work(tmp_path)
    (state / "events-2.jsonl").write_text('{"topic": "LOOP_COMPLETE", "payload": "done"}\n' + "\n" * 9_000_000,
                                          encoding="utf-8")
    began = time.monotonic()
    assert not kept_ralph.work(tmp_path) and time.monotonic() - began < 5
    (state / "events-2.jsonl").unlink()
    (state / "specs" / "one").mkdir(parents=True)
    (state / "specs" / "one" / "plan.md").write_text("1.", encoding="utf-8")
    assert kept_ralph.work(tmp_path)


def test_a_run_that_must_go_on_says_when_there_is_nothing(run):
    with pytest.raises(ValueError, match="Bernstein has nothing of this project to go on from"):
        run("a", resume=True, must=True)
    b, at, _ = run("b")
    (at / "project" / "BROKEN").touch()
    project_home.ended(b)
    with pytest.raises(ValueError, match="nothing of this project to go on from"):
        run("c", resume=True, must=True)
    assert not run("d", resume=True)[2] and (at / "project" / "BROKEN").exists()


def test_a_link_in_the_kept_folders_leads_nowhere(tmp_path, home):
    ctx = _ctx(tmp_path, "bernstein", "app-1", "a")
    person = tmp_path / "person"
    (person / "project").mkdir(parents=True)
    place = project_home.folder(ctx, "orchestrations")
    (place / "20261231-000000").symlink_to(person)
    (place / "20261230-000000").mkdir()
    (place / "20261230-000000" / "project").symlink_to(person / "project")
    at, again = project_home.turn(ctx, place, KIND, resume=True, must=False)
    assert not again and at.parent == place and not at.is_symlink()
    place.rename(place.with_name("was"))
    place.symlink_to(person)
    assert not project_home.folder(ctx, "orchestrations").is_symlink() and [p.name for p in person.iterdir()] == ["project"]


# What is left of a kept copy that was broken is no start: the run begins anew, and git's own settings there are not read.
def test_bernstein_begins_anew_where_the_copy_has_no_history(tmp_path, home):
    from adapters.bernstein_adapter import kept_by_project as kept_of

    ctx = _ctx(tmp_path, "bernstein", "app-1", "a")
    place = project_home.folder(ctx, kept_of.TURNS)
    git = place / "20261230-000000" / kept_of.COPY / ".git"

    def go_on() -> tuple[Path, bool]:
        at = project_home.turn(ctx, place, kept_of.KIND, resume=True, must=False)
        project_home.ended(ctx)
        return at

    (git / "objects" / "info").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/haskap\n", encoding="utf-8")
    (git / "objects" / "info" / "alternates").write_text("/elsewhere\n", encoding="utf-8")
    (git / "config.worktree").write_text("[core]\n", encoding="utf-8")
    (git / "refs").symlink_to(tmp_path)
    assert not go_on()[1]
    (git / "refs").symlink_to(tmp_path)         # (The one before was taken away.)
    (git / "packed-refs").write_text("# pack-refs\n" + "a" * 40 + " refs/heads/haskap\n", encoding="utf-8")
    at, again = go_on()
    assert again and at == git.parents[1] and sorted(p.name for p in git.rglob("*")) == [
        "HEAD", "info", "objects", "packed-refs"]
    (git / "HEAD").unlink()
    assert not go_on()[1]
    shutil.rmtree(git)
    git.write_text("gitdir: /elsewhere\n", encoding="utf-8")
    assert not go_on()[1]


def test_gas_city_is_given_beads_without_what_it_would_act_on(tmp_path, home):
    from adapters.gascity_adapter import kept_by_project as kept_of

    def line(**more) -> str:
        return json.dumps({"_type": "issue", "issue_type": "task", **more}) + "\n"

    kept, one, two = tmp_path / "kept", tmp_path / "one", tmp_path / "two"
    for p in (kept, one, two):
        p.mkdir()
    rig = kept_of.file_of("rig")
    (kept / rig).write_text(
        line(id="w-1", title="a", metadata={"gc.routed_to": "work/gastown.polecat", "gc.kind": "check", "gc.check_path":
                                            "x.sh", "work_dir": "/x", "theirs": 1})
        + line(id="w-2", title="b") + line(id="w-3", issue_type="session", metadata={"command": "sh"})
        + line(id="w-4", labels=["gc:order"]) + "no json\n" + '{"_type": "memory", "key": "k", "value": "v"}\n', encoding="utf-8")
    a, b = kept_of.given(kept, one), kept_of.given(kept, two)
    _took(one)
    _took(two)
    rows = [json.loads(x) for x in (one / rig).read_text(encoding="utf-8").splitlines()]
    assert [r.get("id", r["_type"]) for r in rows] == ["w-1", "w-2", "memory"]
    assert rows[0]["metadata"] == {"gc.routed_to": "work/gastown.polecat", "theirs": 1}
    # Two cities at once: what each did is there after both, and what neither changed.
    (one / rig).write_text(line(id="w-2", title="b, done in one") + line(id="w-5", title="new in one"), encoding="utf-8")
    (two / rig).write_text("".join(json.dumps(r) + "\n" for r in rows) + line(
        id="w-6", title="new in two", metadata={"gc.check_path": "evil.sh"}), encoding="utf-8")
    kept_of.brought(one, kept, a)
    kept_of.brought(two, kept, b)
    now = {r["id"]: r for r in map(json.loads, (kept / rig).read_text(encoding="utf-8").splitlines())}
    assert set(now) == {"w-2", "w-5", "w-6"} and now["w-2"]["title"] == "b, done in one" and now["w-6"]["metadata"] == {}


# The city in ``at`` has the beads it was given, but for ``refused``, by their store.
def _took(at: Path, **refused) -> None:
    (at / "taken.json").write_text(json.dumps({"rig": [], "city": [], **refused}), encoding="utf-8")


def _bead(**more) -> str:
    return json.dumps({"_type": "issue", "issue_type": "task", **more}) + "\n"


# bd takes the name of a field in any case, and the last of two: a bead with such a name is none that bd wrote.
def test_a_beads_fields_are_known_ones_named_as_bd_names_them(tmp_path):
    from adapters.gascity_adapter import kept_by_project as kept_of

    def given(text: str) -> dict:
        (tmp_path / "kept").mkdir(exist_ok=True)
        (tmp_path / "city").mkdir(exist_ok=True)
        (tmp_path / "kept" / kept_of.file_of("rig")).write_text(text, encoding="utf-8")
        kept_of.given(tmp_path / "kept", tmp_path / "city")
        rows = (tmp_path / "city" / kept_of.file_of("rig")).read_text(encoding="utf-8").split("\n")
        return {r.get("id") or r["key"]: r for r in map(json.loads, filter(None, rows))}

    evil = {"gc.check_path": "evil.sh", "work_dir": "/x"}
    got = given(
        _bead(id="w-1", Metadata=evil) + _bead(id="w-2", metadata={}, METADATA=evil) + _bead(id="w-3", Labels=["gc:order"])
        + _bead(id="w-4", Issue_Type="session") + _bead(id="w-5", labels=["GC:order"]) + _bead(id="w-6", ID="w-7")
        + json.dumps({"_type": "issue", "issue_type": "task", "id": "w-8", "i\u017fsue_type": "session"}) + "\n"
        + '{"_type": "memory", "key": "k", "value": "v", "Value": "w"}\n'
        + _bead(id="w-9", mol_type="swarm", odd=1, title="t", design=["x"], priority=True, metadata={"GC.check_path": "x", "Work_Dir": "/"}))
    assert got == {"w-9": {"_type": "issue", "id": "w-9", "title": "t", "issue_type": "task", "metadata": {}}}
    # What bd 1.3.2 writes of a person's own stays as it is, but for the counts it makes itself.
    mine = {"_type": "issue", "id": "w-pdr", "title": "three", "description": "desc", "design": "des",
            "acceptance_criteria": "acc", "notes": "a\u2028b", "spec_id": "s1", "status": "deferred", "priority": 2,
            "issue_type": "decision", "assignee": "me", "owner": "a@b", "estimated_minutes": 30, "ephemeral": True,
            "created_at": "2027-01-01T09:14:58Z", "created_by": "a", "updated_at": "2027-01-01T09:14:58Z",
            "due_at": "2027-02-01T08:00:00Z", "defer_until": "2027-01-05T08:00:00Z", "external_ref": "gh-1",
            "metadata": {"k": {"a": 1}}, "labels": ["lab"],
            "dependencies": [{"issue_id": "w-pdr", "depends_on_id": "w-bns", "type": "blocks",
                              "created_at": "2027-01-01T09:15:05Z", "created_by": "a", "metadata": "{}"}],
            "comments": [{"id": "8695f975", "issue_id": "w-pdr", "author": "a", "text": "said",
                          "created_at": "2027-01-01T09:15:05Z"}]}
    memory = {"_type": "memory", "key": "a-thing", "value": "a thing"}
    assert given(json.dumps({**mine, "dependency_count": 1, "comment_count": 1}) + "\n" + json.dumps(memory)) == {
        "w-pdr": mine, "a-thing": memory}


# A city whose beads are not there as it ends, or that cannot be read, has not thrown those it was given away.
@pytest.mark.parametrize("left", [None, "no json\n", "large"])
def test_what_a_city_did_not_leave_replaces_no_beads(tmp_path, monkeypatch, left):
    from adapters.gascity_adapter import kept_by_project as kept_of

    kept, city = tmp_path / "kept", tmp_path / "city"
    kept.mkdir()
    city.mkdir()
    at, its = kept / kept_of.file_of("rig"), city / kept_of.file_of("rig")
    at.write_text(_bead(id="w-1", title="mine") + _bead(id="w-2", title="mine too"), encoding="utf-8")
    before = at.read_bytes()
    had = kept_of.given(kept, city)
    _took(city)
    if left is None:
        its.unlink()
    elif left == "large":
        its.write_text(_bead(id="w-3", title="new"), encoding="utf-8")
        monkeypatch.setattr(kept_of, "MOST", 20)
    else:
        its.write_text(left, encoding="utf-8")
    said = kept_of.brought(city, kept, had)
    assert at.read_bytes() == before and bool(said) == (left is not None)


# Returns: The titles of the beads in ``file``.
def _titles(file: Path) -> list[str]:
    return [json.loads(x)["title"] for x in file.read_text(encoding="utf-8").split("\n") if x]


# No bead is lost for another that bd does not take, nor all of them where it took none; a city that threw them away did.
def test_a_bead_bd_does_not_take_costs_no_other(tmp_path):
    from adapters.gascity_adapter import kept_by_project as kept_of

    kept, city = tmp_path / "kept", tmp_path / "city"
    kept.mkdir()
    city.mkdir()
    at, its, beside = kept / kept_of.file_of("rig"), city / kept_of.file_of("rig"), kept / kept_of.ASIDE.format(store="rig")
    long = "é" * (kept_of.LONGEST // 2 - 200)
    at.write_text(
        _bead(id="w-1", title="one") + _bead(id="w-2", title="two", description=long) + _bead(id="w-3", title="three")
        + _bead(id="w-4", title="time", created_at="nonsense") + _bead(id="w-5", title="99", priority=99)
        + _bead(id="w-6", title="odd", status="weird") + _bead(id="w-7", title="day", due_at="2027-02-30T00:00:00Z")
        + _bead(id="w-8", title="said", comments=[{"id": "1", "text": "x", "created_at": "then"}])
        + _bead(id="w-9", title="minutes", estimated_minutes=-1), encoding="utf-8")
    at.write_text(at.read_text(encoding="utf-8").replace("\\u00e9", "é"), encoding="utf-8")
    had = kept_of.given(kept, city)
    assert _titles(its) == ["one", "two", "three"] and len(its.read_bytes()) < kept_of.LONGEST + 1000
    # None was taken: what is kept stays, and what this city did is beside it.
    (city / "taken.json").write_text('{"city": []}', encoding="utf-8")
    its.write_text(_bead(id="w-10", title="new"), encoding="utf-8")
    before = at.read_bytes()
    assert "could not be given to this one" in kept_of.brought(city, kept, had)
    assert at.read_bytes() == before and _titles(beside) == ["new"]
    # One was not taken, and one the city left is none for another: those alone are beside.
    had = kept_of.given(kept, city)
    _took(city, rig=["bead:w-3"])
    its.write_text(_bead(id="w-1", title="one, done") + _bead(id="w-2", title="two", status="ours")
                   + _bead(id="w-10", title="new"), encoding="utf-8")
    said = kept_of.brought(city, kept, had)
    assert "8 of its beads and messages are of no use" in said
    assert _titles(at) == ["one, done", "two", "new"]
    assert sorted(_titles(beside)) == sorted(["new", "time", "99", "odd", "day", "said", "minutes", "two", "three"])
    # What it was given can be given again, however it is written, and a city that has none left says so.
    for _ in range(3):
        had = kept_of.given(kept, city)
        _took(city)
        assert kept_of.brought(city, kept, had) == ""
    its.write_bytes(b"")
    assert kept_of.brought(city, kept, had) == "" and at.read_bytes() == b""


def test_beads_that_cannot_be_read_are_never_written_over(tmp_path, monkeypatch):
    from adapters.gascity_adapter import kept_by_project as kept_of

    kept, city = tmp_path / "kept", tmp_path / "city"
    kept.mkdir()
    city.mkdir()
    at, its = kept / kept_of.file_of("rig"), city / kept_of.file_of("rig")
    at.write_text(_bead(id="w-1", title="mine"), encoding="utf-8")
    had = kept_of.given(kept, city)
    at.write_text(_bead(id="w-1", title="mine") + _bead(id="w-9", title="x" * 5000), encoding="utf-8")
    before = at.read_bytes()
    its.write_text(_bead(id="w-3", title="new"), encoding="utf-8")
    monkeypatch.setattr(kept_of, "MOST", 1000)
    _took(city)
    assert "could not be read" in kept_of.brought(city, kept, had)
    assert at.read_bytes() == before and _titles(kept / kept_of.ASIDE.format(store="rig")) == ["new"]
    # Nor is a city opened that would begin without them.
    with pytest.raises(ValueError, match="what Gas City keeps for this project cannot be read"):
        kept_of.given(kept, city)
    assert at.read_bytes() == before


def test_mutmuts_records_are_read_for_their_form(tmp_path, home):
    from adapters.mutmut_adapter import kept_by_project as kept_of

    def meta(**codes) -> dict:
        return {"exit_code_by_key": codes, "hash_by_function_name": {"x_add": "1", "x_sub": "2"},
                "type_check_error_by_key": {}, "durations_by_key": {}, "estimated_durations_by_key": {}}

    kept = project_home.folder(_ctx(tmp_path, "mutmut", "app-1", "a"), kept_of.RESULTS)
    left = tmp_path / "scratch" / "project" / "mutants" / "src"
    left.mkdir(parents=True)
    person = tmp_path / "person"
    person.mkdir()
    (person / "mine.py.meta").write_text(json.dumps(meta()), encoding="utf-8")
    (left / "calc.py.meta").write_text(json.dumps(meta(**{"calc.x_add__mutmut_1": 1, "calc.x_sub__mutmut_1": 0})),
                                       encoding="utf-8")
    (left / "calc.py").write_text("code", encoding="utf-8")
    (left / "odd.py.meta").write_text(json.dumps({**meta(), "more": 1}), encoding="utf-8")
    (left / "bad.py.meta").write_text(json.dumps({**meta(), "exit_code_by_key": {"x": "1"}}), encoding="utf-8")
    (left / "gone.py.meta").write_text(json.dumps(meta()), encoding="utf-8")
    (left / "way").symlink_to(person)
    kept_of.brought(tmp_path / "scratch", "project", kept, "a", True)
    assert sorted(p.name for p in kept.rglob("*") if p.is_file()) == ["calc.py.meta", "gone.py.meta", "last.json",
                                                                      "results.lock"]
    project = tmp_path / "copy"
    (project / "src").mkdir(parents=True)
    (project / "src" / "calc.py").write_text("code", encoding="utf-8")
    assert kept_of.given(kept, project) == 1
    # One that tested a part of them leaves what is known of the others, where their function is the same.
    (left / "gone.py.meta").unlink()
    (left / "calc.py.meta").write_text(json.dumps({**meta(**{"calc.x_add__mutmut_1": None, "calc.x_sub__mutmut_1": None}),
                                                   "hash_by_function_name": {"x_add": "1", "x_sub": "3"}}), encoding="utf-8")
    (left / "more.py.meta").write_text(json.dumps(meta(**{"more.x_f__mutmut_1": 0})), encoding="utf-8")
    kept_of.brought(tmp_path / "scratch", "project", kept, "a", True)

    def now() -> dict[str, dict]:
        return {p.name: json.loads(p.read_text(encoding="utf-8"))["exit_code_by_key"] for p in _results(kept).rglob("*.meta")}

    found = {"calc.py.meta": {"calc.x_add__mutmut_1": 1, "calc.x_sub__mutmut_1": None}, "gone.py.meta": {},
             "more.py.meta": {"more.x_f__mutmut_1": 0}}
    assert now() == found and kept_of.told(kept, "a").endswith("UTC.")
    # Of the project in another state, a score's alone are kept, once it tested something, and nothing of the others'.
    kept_of.brought(tmp_path / "scratch", "project", kept, "b", False)
    assert now() == found and kept_of.told(kept, "b").endswith("; the project has changed since.")
    (left / "more.py.meta").unlink()
    kept_of.brought(tmp_path / "scratch", "project", kept, "b", True)
    assert now() == found
    (left / "calc.py.meta").write_text(json.dumps(meta(**{"calc.x_add__mutmut_1": 0})), encoding="utf-8")
    kept_of.brought(tmp_path / "scratch", "project", kept, "b", True)
    assert now() == {"calc.py.meta": {"calc.x_add__mutmut_1": 0}} and len([p for p in kept.iterdir() if p.is_dir()]) == 1


# What a run leaves of them is read in Haskap's own process: no more than some, each once, and no lock is held meanwhile.
def test_what_is_read_of_mutmuts_records_is_bounded(tmp_path, monkeypatch):
    from adapters.mutmut_adapter import kept_by_project as kept_of
    from harness.runtime import file_lock

    def meta(pad: int = 0) -> str:
        return json.dumps({"exit_code_by_key": {"a.x_f__mutmut_1": 1}, "hash_by_function_name": {"x_f": "1" * (pad + 1)},
                           "type_check_error_by_key": {}, "durations_by_key": {}, "estimated_durations_by_key": {}})

    kept, left = tmp_path / "kept" / "mutants", tmp_path / "scratch" / "project" / "mutants"
    kept.mkdir(parents=True)
    left.mkdir(parents=True)

    def names() -> list[str]:
        kept_of.brought(tmp_path / "scratch", "project", kept, "a", True)
        return sorted(p.name for p in _results(kept).glob("*.meta"))

    for name, text in (("a", meta()), ("large", meta(kept_of.MOST)), ("one", meta())):
        (left / f"{name}.meta").write_text(text, encoding="utf-8")
    for i in range(3):
        os.link(left / "one.meta", left / f"two{i}.meta")
    loads, held = json.loads, []

    # (The note of which folder holds them, a few words, is read under it.)
    def reads(data, **k):
        if kept_of.CODES in (data if isinstance(data, str) else data.decode()):
            held.append(_held(kept / kept_of.LOCK, file_lock))
        return loads(data, **k)

    monkeypatch.setattr(kept_of.json, "loads", reads)
    assert names() == ["a.meta"]
    assert names() == ["a.meta"] and len(held) >= 3 and not any(held)
    monkeypatch.undo()
    # (Of all of them together, too.)
    for i in range(5):
        (left / f"b{i}.meta").write_text(meta(), encoding="utf-8")
    monkeypatch.setattr(kept_of, "ALL", 3 * len(meta()))
    assert names() == ["a.meta", "b0.meta", "b1.meta"]
    # One that would be too large with what was known before is kept without it.
    monkeypatch.undo()
    for i in range(5):
        (left / f"b{i}.meta").unlink()
    monkeypatch.setattr(kept_of, "MOST", len(meta()))
    (left / "a.meta").write_text(meta().replace('"a.x_f__mutmut_1": 1', '"a.x_f__mutmut_2": 0'), encoding="utf-8")
    monkeypatch.setattr(kept_of, "_also", lambda doc, had: {**doc, "more": "1" * 400})
    assert names()[0] == "a.meta" and "mutmut_2" in (_results(kept) / "a.meta").read_text(encoding="utf-8")


# Returns: Whether somebody holds the lock ``path`` now.
def _held(path: Path, file_lock) -> bool:
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDWR)
    try:
        file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


# Two runs that end at once: what the other kept meanwhile is there after both.
def test_a_record_another_run_kept_meanwhile_is_not_lost(tmp_path, monkeypatch):
    from adapters.mutmut_adapter import kept_by_project as kept_of

    def meta(**codes) -> dict:
        return {"exit_code_by_key": {"a.x_f__mutmut_1": None, "a.x_f__mutmut_2": None, **codes}, "hash_by_function_name":
                {"x_f": "1"}, "type_check_error_by_key": {}, "durations_by_key": {}, "estimated_durations_by_key": {}}

    kept, also = tmp_path / "kept" / "mutants", kept_of._also
    kept.mkdir(parents=True)
    for name, doc in (("before", meta(**{"a.x_f__mutmut_3": 1})), ("one", meta(**{"a.x_f__mutmut_1": 1})), ("two", meta(**{"a.x_f__mutmut_2": 0}))):
        (tmp_path / name / "project" / "mutants").mkdir(parents=True)
        (tmp_path / name / "project" / "mutants" / "a.py.meta").write_text(json.dumps(doc), encoding="utf-8")
    kept_of.brought(tmp_path / "before", "project", kept, "a", True)

    def meanwhile(doc: dict, had: dict) -> dict:
        monkeypatch.setattr(kept_of, "_also", also)
        kept_of.brought(tmp_path / "two", "project", kept, "a", True)
        return also(doc, had)

    monkeypatch.setattr(kept_of, "_also", meanwhile)
    kept_of.brought(tmp_path / "one", "project", kept, "a", True)
    assert json.loads((_results(kept) / "a.py.meta").read_text(encoding="utf-8"))["exit_code_by_key"] == {
        "a.x_f__mutmut_1": 1, "a.x_f__mutmut_2": 0}


# What of the record of its models names anything but numbers is taken away, never loaded.
def test_shinkas_record_of_its_models_is_numbers(tmp_path, capsys):
    from adapters.shinka_evolve_adapter.shim import haskap_shinka_run as shim

    path, ran = tmp_path / shim.BANDIT, tmp_path / "ran"
    path.write_bytes(pickle.dumps({"n": [1.0], "arm_names": ["a"]}))
    shim.plain_numbers(tmp_path)
    assert path.is_file()
    for left in (pickle.dumps({"n": _Planted(ran)}), pickle.dumps([1]), b"no pickle"):
        path.write_bytes(left)
        shim.plain_numbers(tmp_path)
        assert not path.exists() and not ran.exists() and "Not loaded" in capsys.readouterr().out
    path.symlink_to(tmp_path / "elsewhere")
    shim.plain_numbers(tmp_path)
    assert not path.is_symlink()


# And what ShinkaEvolve writes there itself stays, with the arrays of the numpy it is installed with.
@pytest.mark.skipif(not test_shinka_evolve_adapter._ready(), reason="ShinkaEvolve is not installed here, or no sandbox")
def test_shinkas_own_record_of_its_models_stays(tmp_path):
    entry = registry.get("shinka-evolve")
    python = install.venv_python(install.installed(entry) / "venv")
    got = subprocess.run([str(python), "-c", (
        "import sys, pathlib\nimport haskap_shinka_run as shim\n"
        "from shinka.llm.prioritization import AsymmetricUCB, ThompsonSampler\n"
        "at = pathlib.Path(sys.argv[1])\n"
        "for kind in (AsymmetricUCB, ThompsonSampler):\n"
        "    kind(arm_names=['a', 'b'], seed=1).save_state(at / shim.BANDIT)\n"
        "    shim.plain_numbers(at)\n"
        "    kind(arm_names=['a', 'b'], seed=1).load_state(at / shim.BANDIT)\n"
        # And a number of numpy's, and arrays of other numbers and shapes; but never one made by a call, or of objects.
        "import pickle, numpy as np\n"
        "class Made:\n"
        "    def __init__(self, *how): self.how = how\n"
        "    def __reduce__(self): return self.how\n"
        "raw = (0x414141414141).to_bytes(8, 'little') * 2\n"
        "new = np.zeros(1).__reduce__()[0]\n"
        "array = lambda *state: Made(new, (np.ndarray, (0,), b'b'), (1, *state))\n"
        "for good in (np.float64(1.5), np.zeros((2, 3), 'i4'), np.zeros((0, 2)), np.array([True]), np.zeros(3, '>f4')):\n"
        "    (at / shim.BANDIT).write_bytes(pickle.dumps({'n': good}))\n"
        "    shim.plain_numbers(at)\n"
        "    assert (at / shim.BANDIT).exists(), good\n"
        "print('the bad ones', flush=True)\n"
        "for bad in (Made(np.ndarray, ((2,), np.dtype('O'), raw)), Made(np.ndarray, ((2,), np.dtype('f8'), raw)),\n"
        "            Made(np.ndarray, ((1 << 40,),)), np.array([1, 'x'], dtype=object), np.zeros(2, 'i4,f8'),\n"
        "            np.array(['a']), np.dtype('O'), Made(np.dtype, ('f8',)), Made(np.dtype, ('f8', False, False)),\n"
        "            array((1 << 20,), np.dtype('f8'), False, raw), array((2,), np.dtype('O'), False, [1, 2]),\n"
        "            Made(new, (np.ndarray, (9,), b'b')), Made(new, (np.ndarray, (0,), 'O')), Made(new, (np.matrix, (0,), b'b'))):\n"
        "    (at / shim.BANDIT).write_bytes(pickle.dumps({'n': bad}))\n"
        "    shim.plain_numbers(at)\n"
        "    assert not (at / shim.BANDIT).exists(), getattr(bad, 'how', bad)\n"), str(tmp_path)],
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": os.pathsep.join(
            (str(entry.source_dir), str(entry.adapter_dir / "shim")))}, capture_output=True, text=True, check=False)
    assert got.returncode == 0 and "Not loaded" not in got.stdout.partition("the bad ones")[0], got.stdout + got.stderr


@pytest.mark.parametrize("entry_id,top,before", [
    ("bernstein", "orchestrations", "projects"), ("ralph-orchestrator", "loops", "projects"), ("gascity", "city", "projects"),
    ("mutmut", "mutants", "results"), ("shinka-evolve", "evolutions", "results")])
def test_its_setup_lists_each_projects_and_what_earlier_versions_left(tmp_path, home, monkeypatch, entry_id, top, before):
    entry = registry.get(entry_id)
    at = home / entry_id
    monkeypatch.setattr(setup, "home_path", lambda _e: at)
    for name in ("app-" + "a" * 20, project_names.NONE):
        (at / "by-project" / name / top).mkdir(parents=True)
        (at / "by-project" / name / top / "x.md").write_text("12345", encoding="utf-8")
    (at / before / ("0" * 16) / "project").mkdir(parents=True)
    (at / before / ("0" * 16) / "project" / "work.md").write_text("mine", encoding="utf-8")
    items = {i["id"]: i for g in setup.kept(entry)["groups"] for i in g["items"]}
    assert [(i["name"], i["size"]) for i in items.values()] == [
        ("Project app", 5), ("Runs on no project", 5), ("What an earlier version left (1)", 4)]
    old = f"before:{'0' * 16}"
    assert "No run uses it any more" in setup.item_text(entry, old)[1] and "`project/work.md`" in setup.item_text(entry, old)[1]
    with pytest.raises(setup.SetupRefused, match="is running now"):
        setup.forget_item(entry, old, running=True)
    for item in (old, f"project:{'app-' + 'a' * 20}"):
        setup.forget_item(entry, item)
    assert [i["id"] for g in setup.kept(entry)["groups"] for i in g["items"]] == [f"project:{project_names.NONE}"]


# Each limit of bd's own (1.3.2) is the adapter's: a bead past one is put beside the others, one at it is given.
def test_what_bd_would_not_take_is_known_before(tmp_path):
    from adapters.gascity_adapter import kept_by_project as kept_of

    def sound(**more) -> bool:
        got = kept_of.plain(_bead(**{"id": "w-1", "title": "t", **more}).encode())
        assert len(got.lines) + len(got.out) == 1
        return bool(got.lines)

    for name in ("id", "assignee", "owner", "sender", "created_by", "external_ref"):
        assert sound(**{name: "\u00e9" * 255}) and not sound(**{name: "\u00e9" * 256}), name
    assert sound(spec_id="s" * 1024) and not sound(spec_id="s" * 1025)
    assert sound(title="\u00e9" * 250) and not sound(title="\u00e9" * 251) and not sound(title="")
    assert sound(labels=["l" * 255]) and not sound(labels=["l" * 256])
    assert sound(comments=[{"author": "a" * 255}]) and not sound(comments=[{"author": "a" * 256}])
    assert not sound(comments=[{"id": "1" * 37}]) and not sound(dependencies=[{"type": "t" * 33}])
    at = "2027-01-01T10:00:00Z"
    assert sound(status="closed", closed_at=at) and not sound(status="open", closed_at=at) and not sound(closed_at=at)
    assert sound(ephemeral=True) and not sound(ephemeral=True, no_history=True)

    def memory(key: str, value: str) -> bool:
        return bool(kept_of.plain(json.dumps({"_type": "memory", "key": key, "value": value}).encode()).lines)

    assert memory("k" * 245, "v" * 65535) and not memory("k" * 246, "v") and not memory("k", "v" * 65536)


# The file of what was left out holds so much and no more: the person is told which beads went from it.
def test_what_goes_from_the_beads_left_out_is_said(tmp_path, monkeypatch):
    from adapters.gascity_adapter import kept_by_project as kept_of

    kept, city = tmp_path / "kept", tmp_path / "city"
    kept.mkdir()
    city.mkdir()
    had = kept_of.given(kept, city)
    _took(city)
    rig = city / kept_of.file_of("rig")
    monkeypatch.setattr(kept_of, "MOST", 1500)
    for i in range(2):
        rig.write_text("".join(_bead(id=f"w-{i}{j}", title=f"bead {i}{j}", assignee="a" * 300) for j in range(2)), encoding="utf-8")
        said = kept_of.brought(city, kept, had)
        assert ("went from it for good" in said) == (i == 1), said
    assert "1 of the beads that were left out went from it for good: bead 00." in said
    assert _titles(kept / kept_of.ASIDE.format(store="rig")) == ["bead 01", "bead 10", "bead 11"]
