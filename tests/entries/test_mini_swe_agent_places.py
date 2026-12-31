# tests/entries/test_mini_swe_agent_places.py
# Purpose: Where mini-swe-agent's commands may run, and the person working with it, on its real,
#   pinned program in its jail against a scripted model: its interactive mode in the run's terminal
#   (a confirmation, a comment, a refused command, a next task, commands the person types); a
#   container of the task's image, the working copy in it; its ProgramBench; and a sandbox in the
#   person's Modal account, its own Modal environment and SWE-ReX's server run for real with Modal's
#   client answered by a stand-in here (no Modal account is used): asked first, the working copy
#   sent and brought back, every command checked, the sandbox ended.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the entry is
#   not installed or no sandbox can start.

from __future__ import annotations

import json
import shutil
import sys
import tarfile
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.mini_swe_agent_adapter import runner
from harness.entries import accounts, ask_person, broker, homes
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries import test_mini_swe_agent_adapter as mini

jailed = pytest.mark.skipif(not mini._ready(), reason="mini-swe-agent is not installed here, or no "
                                                      "sandbox")
daemon = pytest.mark.skipif(not mini._daemon_ready(), reason="mini-swe-agent, the container daemon or "
                                                             "a static busybox is not here")
DONE = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
CHANGES = ("pwd; cat src/app.txt; echo fixed > src/app.txt; rm old.txt; echo new > new.txt; "
           "ln -s /etc/hostname out.txt; head -c 9000000 /dev/zero > big.bin")
SECRET = "as-not-a-real-secret-000000000"


# Returns: The scripted model's turns that run ``commands``.
def turns(*commands: str) -> list:
    return [("bash", {"command": c}) for c in commands]


# Runs its entry point ``point`` on ``text`` with a scripted model that runs ``commands``; ``use``: a
# runner in place of its own; the person answers ``says`` to its questions.
# Returns: (its outcome, the questions it asked).
def run(tmp_path: Path, monkeypatch, point: str, text: str, commands: tuple[str, ...], use=None,
        says: str = "") -> tuple[entry_run.Outcome, list[dict]]:
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(mini, "SCRIPT", turns(*commands))
    mini.ScriptedModel.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mini.ScriptedModel)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ended, asked, scratch = threading.Event(), [], tmp_path / "scratch"

    def answering() -> None:
        while not ended.wait(0.3):
            for q in ask_person.pending(scratch):
                asked.append(q)
                ask_person.answer(scratch, q["id"],
                                  choice=[c["label"] for c in q["choices"]].index(says))

    threading.Thread(target=answering, daemon=True).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxm-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    (tmp_path / "ws").mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    try:
        got = entry_run.run_entry(
            "mini-swe-agent", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=srv.server_address[1], provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=scratch, inputs={"task": task},
            connection="api_key", model="openai/gpt-4.1-mini", checker=mini.Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, runner=use)
    finally:
        ended.set()
        b.stop()
        srv.shutdown()
        shutil.rmtree(ptmp, ignore_errors=True)
    return got, asked


# Returns: What the model was told, in its last request.
def told() -> str:
    return json.dumps(mini.ScriptedModel.seen[-1]["body"]["messages"])


# "environment:" names a place it can work in, never a program or an option.
def test_where_its_commands_run_comes_from_the_task(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    assert runner.task_settings("environment: docker python:3.12\nFix it.", ws) == (
        "Fix it.", "mini.yaml", [], ("docker", "python:3.12"))
    assert runner.task_settings("Environment: Modal ghcr.io/a/b@sha256:0a\nx", ws)[3] == (
        "modal", "ghcr.io/a/b@sha256:0a")
    for bad in ("docker", "local python:3.12", "singularity x", "docker -v/:/h", "docker a b"):
        with pytest.raises(ValueError, match="environment: is local"):
            runner.task_settings(f"environment: {bad}\nx", ws)
    for bad in ("environment.executable=sh", "environment.image=x"):
        with pytest.raises(ValueError):
            runner.task_settings(f"set: {bad}\nx", ws)


# A container holds the working copy at its own path, and the person's own container options.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the container daemon is Linux only")
def test_a_container_is_given_the_working_copy(tmp_path):
    ctx = SimpleNamespace(workspace=Path("/w"), inputs={"library": Path("/lib-files")})
    args, env, patterns = runner.place(ctx, ("docker", "a:1"),
                                       ['environment.run_args=["--rm", "--memory", "4g"]'])
    assert (env, patterns) == ({}, ())
    assert args[-1] == ('environment.run_args=["--rm", "-v", "/w:/w", "-v", '
                        '"/lib-files:/lib-files:ro", "--memory", "4g"]')
    assert 'environment.image="a:1"' in args and "environment.cwd=/w" in args
    with pytest.raises(ValueError, match="run_args is a list"):
        runner.place(ctx, ("docker", "a:1"), ["environment.run_args=--privileged"])


# With no Modal account connected, nothing starts, and it says what to do.
def test_a_modal_sandbox_needs_the_persons_account(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    ctx = SimpleNamespace(entry=SimpleNamespace(manifest=None), scratch=tmp_path,
                          entry_point=SimpleNamespace(timeout_s=60), workspace=tmp_path)
    with pytest.raises(ValueError, match="connect Modal"):
        runner.place(ctx, ("modal", "a:1"), [])


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="its terminal is Linux only")
@jailed
def test_the_person_works_with_it_in_its_terminal(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(mini, "SCRIPT", turns(
        "echo one > a.txt", "rm -rf /", "echo two > b.txt", "echo two > c.txt", DONE,
        "echo three > e.txt", DONE, DONE))
    mini.ScriptedModel.seen = []
    ask, end = b"Execute 1 action(s)?", b"Agent wants to finish"
    with preview_run.serving("mini-swe-agent", "terminal", tmp_path, "", terminal.PORT,
                             model=mini.ScriptedModel, checker=mini.Checker()) as page:
        talk(page, terminal.PORT, (
            (b"What do you want to do?", b"Write a.txt"), (b"Write a.txt", b"\x1b\r"),
            (ask, b"\r"), (ask, b"\r"), (ask, b"call it c.txt\r"),
            # On by itself from here, until it wants to finish; then a next task.
            (ask, b"/y\r"), (end, b"now e.txt\r"),
            # The person's own commands, checked like its own.
            (end, b"/u\r"), (b"> ", b"echo mine > d.txt\r"), (b"> ", b"rm -rf /\r"),
            (b"did not allow", b""), (b"> ", b"/y\r"), (end, b"\r")), wait=150)
        page.run.join(60)
        assert not page.run.is_alive()
    ws = tmp_path / "ws"
    assert page.outcome.status == "completed", page.outcome
    assert {p.name: p.read_text(encoding="utf-8") for p in ws.iterdir()} == {
        "a.txt": "one\n", "c.txt": "two\n", "e.txt": "three\n", "d.txt": "mine\n"}
    said = told()
    assert "did not allow this command" in said and "call it c.txt" in said and "now e.txt" in said
    assert all(s["auth"].startswith("Bearer hx-") for s in mini.ScriptedModel.seen)
    # What was typed is there the next time.
    assert "call it c.txt" in (tmp_path / "home" / "mini-swe-agent" / "by-project" / preview_run.PROJECT
                               / runner.HISTORY).read_text(encoding="utf-8")


# Its commands in a container of the task's image, on the working copy: the image's own programs,
# what they write in the project, and no grant even where a setting asks for it.
@daemon
def test_its_commands_run_in_a_container_of_the_tasks_image(tmp_path, monkeypatch):
    ref = "localhost/haskap/mswea-tiny:1"
    mini._tiny_instance_image(tmp_path, ref)
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "app.txt").write_text("ours\n", encoding="utf-8")
    got, _ = run(tmp_path, monkeypatch, "solve", (
        f"environment: docker {ref}\nset: environment.interpreter=[\"sh\", \"-c\"]\n"
        "set: environment.forward_env=[\"OPENAI_API_KEY\"]\nFix app.txt."), (
        ("cat app.txt /testbed/app.txt > seen.txt; echo fixed > app.txt; "
         "echo \"key:$OPENAI_API_KEY:\""), "rm -rf /", DONE))
    assert got.status == "completed" and "submitted" in got.detail, got
    ws = tmp_path / "ws"
    assert (ws / "app.txt").read_text(encoding="utf-8") == "fixed\n"
    assert (ws / "seen.txt").read_text(encoding="utf-8") == "ours\noriginal\n"
    assert "key::" in told() and "did not allow this command" in told()


@daemon
def test_its_programbench_hands_in_what_it_wrote(tmp_path, monkeypatch):
    # (One of its instances, its image a stand-in under the same name.)
    one = "abishekvashok__cmatrix.5c082c6"
    mini._tiny_instance_image(tmp_path, "docker.io/" + _program_image(one), "/workspace")
    got, _ = run(tmp_path, monkeypatch, "programbench", (
        f"programbench: --filter {one}\nset: environment.interpreter=[\"sh\", \"-c\"]\n"
        "set: environment.run_args=[\"--rm\"]\n"), ("echo new > main.c", "rm -rf /", DONE))
    log = tmp_path / "out" / "minisweagent.log"
    assert got.status == "completed" and "handed in 1" in got.detail, (
        got, log.read_text(encoding="utf-8")[-3000:] if log.exists() else "")
    with tarfile.open(tmp_path / "out" / one / "submission.tar.gz") as tar:
        assert tar.extractfile("./main.c").read() == b"new\n"
    assert "did not allow this command" in told()


# Returns: The name of a ProgramBench instance's image, as the installed programbench gives it.
def _program_image(instance: str) -> str:
    import subprocess

    from harness.entries import install, registry

    python = install.venv_python(install.installed(registry.entries()["mini-swe-agent"]) / "venv")
    return subprocess.run(
        [str(python), "-B", "-c", ("import sys; from programbench.constants import "
         "image_name_from_instance_id as n; print(n(sys.argv[1]) + ':task_cleanroom_v6')"), instance],
        capture_output=True, text=True, check=True, timeout=60).stdout.strip()


# Modal's client answered here: the sandbox it "creates" is SWE-ReX's own server, started with the
# command Modal would be given, in this same jail. What it was asked goes to $HOME/modal.jsonl.
STAND_IN = '''
import json, os, subprocess, sys

if "haskap_mswea_run" in sys.orig_argv:
    import types

    import aiohttp
    import swerex.deployment.modal as deployment

    def note(**what):
        with open(os.path.join(os.environ["HOME"], "modal.jsonl"), "a") as f:
            f.write(json.dumps(what) + "\\n")

    made = aiohttp.ClientSession.__init__

    def session(self, *args, **kwargs):
        note(session=bool(kwargs.get("trust_env")))
        made(self, *args, **kwargs)

    aiohttp.ClientSession.__init__ = session

    def aio(f):
        async def call(*args, **kwargs):
            return f(*args, **kwargs)
        return types.SimpleNamespace(aio=call)

    def create(*command, **asked):
        note(create=command[:3], timeout=asked["timeout"], secret=os.environ["MODAL_TOKEN_SECRET"])
        bin = os.path.dirname(sys.executable)
        server = subprocess.Popen(command, env={**os.environ, "PATH": bin + ":/usr/bin:/bin"},
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def end():
            note(ended=server.poll() is None)
            server.kill()

        there = types.SimpleNamespace(url="http://127.0.0.1:8880")
        return types.SimpleNamespace(
            object_id="sb-1", tunnels=aio(lambda: {8880: there}), poll=aio(server.poll),
            terminate=aio(end), _get_task_id=aio(lambda: "ta-1"))

    deployment._get_modal_user = lambda: "you"
    deployment.modal = types.SimpleNamespace(
        Image=deployment.modal.Image, Sandbox=types.SimpleNamespace(create=aio(create)),
        App=types.SimpleNamespace(lookup=lambda name, **kw: types.SimpleNamespace(name=name)))
'''


# Returns: Its runner with Modal's stand-in on its path, the sandbox's folder ``box``.
def modal_runner(tmp_path: Path, monkeypatch, box: Path):
    from dataclasses import replace

    monkeypatch.setattr(accounts, "env_for", lambda _m: {"MODAL_TOKEN_ID": "ak-not-real-00000000",
                                                         "MODAL_TOKEN_SECRET": SECRET})
    monkeypatch.setattr(runner, "MODAL_FOLDER", str(box))
    place = tmp_path / "stand-in"
    place.mkdir()
    (place / "sitecustomize.py").write_text(STAND_IN, encoding="utf-8")

    class WithStandIn(type(runner.RUNNER)):
        def prepare(self, ctx):
            plan = super().prepare(ctx)
            return replace(plan, ro=(*plan.ro, place), env={
                **plan.env, "PYTHONPATH": f"{place}:{plan.env['PYTHONPATH']}"})

    return WithStandIn()


@jailed
def test_a_modal_sandbox_is_asked_for_checked_and_its_work_comes_back(tmp_path, monkeypatch):
    ws, box = tmp_path / "ws", tmp_path / "scratch" / "box"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.txt").write_text("ours\n", encoding="utf-8")
    (ws / "old.txt").write_text("old\n", encoding="utf-8")
    got, asked = run(tmp_path, monkeypatch, "solve", "environment: modal python:3.12\nFix app.txt.", (
        CHANGES, "rm -rf /", DONE),
        modal_runner(tmp_path, monkeypatch, box), "Yes, start it")
    assert got.status == "completed" and "submitted" in got.detail, got
    [question] = asked
    assert "your Modal account" in question["question"] and "2 files" in question["question"]
    assert str(box) in told() and "ours" in told() and "did not allow this command" in told()
    assert (ws / "src" / "app.txt").read_text(encoding="utf-8") == "fixed\n"
    assert (ws / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert (ws / "big.bin").stat().st_size == 9_000_000
    # A link out of the sandbox's folder is not brought back; what was taken out there is gone here.
    assert not (ws / "old.txt").exists() and not (ws / "out.txt").is_symlink()
    notes = [json.loads(x) for x in (tmp_path / "scratch" / "modal.jsonl").read_text(
        encoding="utf-8").splitlines()]
    [made] = [n for n in notes if "create" in n]
    # (Its client signs in with the account; no command is given its secret, nor is the model told.)
    assert made["secret"] == SECRET and made["timeout"] == 86400
    assert SECRET not in told()
    assert {n["session"] for n in notes if "session" in n} == {True}
    assert [n for n in notes if "ended" in n] == [{"ended": True}]


@jailed
def test_no_modal_sandbox_starts_without_the_persons_yes(tmp_path, monkeypatch):
    use = modal_runner(tmp_path, monkeypatch, tmp_path / "scratch" / "box")
    got, asked = run(tmp_path, monkeypatch, "solve", "environment: modal python:3.12\nFix it.",
                     (DONE,), use, "No")
    assert got.status == "failed" and len(asked) == 1, got
    assert not (tmp_path / "scratch" / "modal.jsonl").exists() and mini.ScriptedModel.seen == []


# The trajectories kept while every project's were together are their project's by the folder each says it
# worked in, and what is typed in the terminal is the project's; a link a run left is no history.
def test_its_trajectories_and_history_are_each_projects(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from adapters._shared import own_sessions
    from adapters.mini_swe_agent_adapter import runner
    from harness.entries import project_names
    from tests.support import agent_runs

    agent_runs.homes_in(tmp_path / "homes", monkeypatch)

    def ctx(project: str) -> SimpleNamespace:
        for d in ("scratch", "out"):
            (tmp_path / project / d).mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
            entry=SimpleNamespace(id="mini-swe-agent"), workspace=tmp_path / "ws", project=project,
            project_before=(project_names.of(tmp_path / f"{project}-copy"),), scratch=tmp_path / project / "scratch",
            outputs_dir=tmp_path / project / "out", entry_point=SimpleNamespace(id="solve"))

    home = own_sessions.place(ctx("one")).home
    kept = home / runner.TRAJECTORIES
    for name, config in (("r1", {"agent": {"output_path": str(tmp_path / "one-copy" / "t.traj.json")},
                                 "environment": {}}),
                         ("r2", {"agent": {}, "environment": {"cwd": str(tmp_path / "two-copy")}}),
                         ("r3", {"agent": {}, "environment": {"cwd": "/testbed"}}), ("r4", "[")):
        (kept / name).mkdir(parents=True)
        (kept / name / "t.traj.json").write_text(json.dumps({"info": {"config": config}}))
    (home / runner.HISTORY).write_text("typed before")
    for project, run in (("one", "r1"), ("two", "r2")):
        mine = runner.own(ctx(project))
        assert [p.name for p in (mine / runner.TRAJECTORIES).iterdir()] == [run]
        (tmp_path / project / "out" / "a.traj.json").write_text("{}")
        runner.keep_trajectories(ctx(project))
        assert len(list((mine / runner.TRAJECTORIES).iterdir())) == 2
    assert sorted(p.name for p in kept.iterdir()) == ["r1", "r2", "r3", "r4"]
    typed = tmp_path / "one" / "scratch" / "mini-swe-agent" / runner.HISTORY
    runner.RUNNER._history(ctx("one"), back=False)
    assert not typed.exists()
    typed.parent.mkdir()
    typed.write_text("SECRETWORDS")
    runner.RUNNER._history(ctx("one"), back=True)
    for project, there in (("one", True), ("two", False)):
        there_ = tmp_path / project / "scratch" / "mini-swe-agent" / runner.HISTORY
        there_.unlink(missing_ok=True)
        runner.RUNNER._history(ctx(project), back=False)
        assert there_.exists() is there
    if sys.platform != "win32":
        typed.unlink()
        typed.symlink_to(home / runner.HISTORY)
        runner.RUNNER._history(ctx("one"), back=True)
        assert (runner.own(ctx("one")) / runner.HISTORY).read_text() == "SECRETWORDS"
