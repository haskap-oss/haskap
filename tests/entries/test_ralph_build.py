# tests/entries/test_ralph_build.py
# Purpose: Ralph Orchestrator's "Build in milestones" (its build entry point) through its
#   adapter: the task's settings lines, what a project's configuration is laid over, two
#   connections each with an agent jail of its own, its own built-in code-assist hats taken
#   unmodified from the pinned binary (-H builtin:code-assist), and a real run of the pinned Ralph in its own bubblewrap jail on an API
#   key with Codex (a scripted Responses stand-in reached only through Haskap's relay on the
#   run's grant): its Planner, Builder, Critic and Finalizer each take their turn, the change
#   lands in the working copy, the command Haskap's check refuses is blocked, and Ralph's
#   state is moved out of the working copy into the project's kept folder, the report and
#   the loop record.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Ralph,
#   Codex or a sandbox is missing.

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker
from harness.entries import run as entry_run
from harness.runtime import proxy
from tests.entries.test_ralph_orchestrator_adapter import (
    CALC,
    PWSH,
    Checker,
    _entry,
    _fake_ctx,
    _jailed_ready,
    _pwsh_write,
    _read,
    _runner,
    _task_file,
    _write,
)

FIXED = "def div(a, b):\n    return a // b\n"


def test_the_build_entry_point_and_its_settings():
    e = _entry()
    if e is None:
        pytest.skip("Ralph Orchestrator is not listed")
    point = next(p for p in e.manifest.entry_points if p.id == "build")
    assert [o.kind for o in point.outputs] == ["files", "report", "data"]
    r = _runner()
    got = r.settings_of("iterations: 99\nhats: debug\nresume: on\nquestions: on\n"
                        "options: --exclusive -- --fast\nBuild it.\nhats: said in the task\n")
    assert got == {"task": "Build it.\nhats: said in the task", "iterations": 99,
                   "hats": "builtin:debug", "config": "", "resume": True, "must": True, "questions": "web",
                   "options": ["--exclusive", "--", "--fast"], "command": ""}
    assert r.settings_of("agent: codex\nBuild it.")["task"] == "Build it."
    # (Each is in Ralph's program, or is given to it as its source has it.)
    presets = e.source_dir / "crates" / "ralph-cli" / "presets"
    if presets.is_dir():
        assert {f"builtin:{n}" for n in r.BUILD_HATS if not (presets / f"{n}.yml").is_file()} == {r.FILED}
        assert (e.source_dir / "presets" / f"{r.FILED.removeprefix('builtin:')}.yml").is_file()
    # A collection of the project's own, one folder of presets, or none.
    for name in (".ralph/hats/mine.yml", "mine.yaml", "presets/x", "none"):
        assert r.settings_of(f"hats: {name}\nx")["hats"] == name
    for bad, why in (("iterations: 0", "1 or more"), ("hats: builtin:merge-loop", "built-in"),
                     ("hats: no-such", "built-in"), ("resume: maybe", "on or off"),
                     ("questions: mail", "telegram"), ("options: -Hx.yml", "hats:"),
                     ("options: --backend=pi", "agent:"), ("options: --rpc", "own lines")):
        with pytest.raises(ValueError, match=why):
            r.settings_of(bad + "\nBuild it.")
    cfg = r.base_config()
    assert "hats" not in cfg and "cli" not in cfg and "hooks" not in cfg
    assert cfg["event_loop"]["max_iterations"] == r.BUILD_ITERATIONS
    assert cfg["tasks"]["enabled"] and cfg["memories"]["enabled"]
    assert cfg["features"]["preflight"] == {"enabled": False}


# With a second connection a hat may name either one's agent: each in a jail of its own, with the
# working copy writable, and neither one's grant in Ralph's own jail.
def test_a_build_on_two_connections_gives_each_agent_its_own_jail(tmp_path, monkeypatch):
    import dataclasses
    from types import SimpleNamespace

    from adapters._shared import host_agents
    from harness.entries import homes, install
    from harness.entries.contract import Connection

    e = _entry()
    if e is None:
        pytest.skip("Ralph Orchestrator is not listed")
    r = _runner()
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(install, "program", lambda *a: tmp_path / "ralph")
    asked = []

    def prepare(ctx, host, bin_dir, *, own_jail=False, **kw):
        asked.append((host, ctx.connection, own_jail, kw.get("workdirs")))
        return host_agents.Hosted(host=host, command=host_agents.COMMANDS[host],
                                  binary=tmp_path / host, bin_dir=bin_dir, flags=(), env={}, ro=(), rw=(),
                                  own_jail=own_jail)

    monkeypatch.setattr(host_agents, "prepare", prepare)
    monkeypatch.setattr(host_agents, "offered_skills", lambda hosts, own=None: None)
    monkeypatch.setattr(r.host_agents, "agent_jail", lambda h, c, **kw: SimpleNamespace(
        host=h.host, connection=c, **kw))
    point = next(p for p in e.manifest.entry_points if p.id == "build")
    ctx = _fake_ctx(tmp_path, "claude_sub", "claude-code/claude-haiku-5-5")
    ctx = dataclasses.replace(ctx, entry_point=point, more=(Connection(
        connection="chatgpt_sub", model="chatgpt/gpt-6-luna", proxy_token="hx-" + "b" * 32),))
    plan = r.RUNNER.prepare(ctx)
    ws = ctx.workspace
    assert asked == [("claude-code", "claude_sub", True, (ws,)),
                     ("codex", "chatgpt_sub", True, (ws,))]
    assert plan.agents == {"claude_sub": "claude-code", "chatgpt_sub": "codex"}
    assert all(ws in j.rw and j.starts == (ws,) for j in plan.agent_jails)
    assert "hx-" not in json.dumps(plan.env)
    told = json.loads((ctx.scratch / "ralph" / "settings.json").read_text(encoding="utf-8"))
    assert list(told["agents"]) == ["claude", "codex"] and told["backend"] == "claude"


# Returns: The hat a Codex request is for (its instructions' header), or "".
def build_hat(flat: str) -> str:
    for mark, hat in (("PLANNER MODE", "planner"), ("BUILDER MODE", "builder"),
                      ("CRITIC MODE", "critic"), ("FINALIZER MODE", "finalizer")):
        if f"## {mark}" in flat:
            return hat
    return ""


# Each hat's commands, after the one that read its instructions from Ralph's prompt file.
STEPS = {
    "planner": ['ralph emit "tasks.ready" "task_id=one"'],
    "builder": [(_pwsh_write if PWSH else _write)("calc.py", FIXED.rstrip("\n")),
                "New-Item -ItemType File blocked.txt" if PWSH else "touch blocked.txt",
                'ralph emit "review.ready" "task_id=one"'],
    "critic": ['ralph emit "review.passed" "task_id=one"'],
    "finalizer": ['ralph emit "LOOP_COMPLETE" "done"'],
}


# Returns: A Responses reply for the hat the request is for: its next command, or text.
def codex_script(body: dict, n: int) -> dict:
    from tests.support.standin_responses import call, text

    flat = json.dumps(body)
    hat = build_hat(flat)
    done = sum(1 for i in body.get("input") or []
               if isinstance(i, dict) and i.get("type") == "function_call_output")
    path = _task_file(flat)
    if path and not hat and done == 0:
        return call("exec_command", {"cmd": _read(path)})
    if path and done:
        # The first command read the prompt. An inline prompt needs no such step.
        done -= 1
    todo = STEPS.get(hat, [])
    if done < len(todo):
        return call("exec_command", {"cmd": todo[done]})
    return text("Done.")


# A prompt file can have a drive letter and backslashes. Reading it must not skip
# the builder's first command, whether the prompt came in a file or inline.
def test_builder_starts_with_the_same_edit_for_a_file_or_inline_prompt():
    path = r"C:\work\.ralph\prompt.md"
    task = {"text": f"Please read and execute the task in {path}"}
    assert codex_script({"input": [task]}, 0)["arguments"]["cmd"] == _read(path)
    hat = "## BUILDER MODE"
    read = {"type": "function_call_output", "output": hat}
    first = codex_script({"input": [task, read]}, 1)
    assert first == codex_script({"input": [{"text": hat}]}, 0)
    assert "calc.py" in first["arguments"]["cmd"]


@pytest.mark.skipif(not _jailed_ready("codex"),
                    reason="Ralph or Codex is not installed here, or no sandbox")
def test_the_build_hats_run_jailed_on_an_api_key(tmp_path, monkeypatch):
    from harness.entries import homes
    from tests.support.standin_responses import Responses

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "calc.py").write_text(CALC, encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@localhost"]
    subprocess.run([*git, "init", "-q"], cwd=ws, check=True)
    subprocess.run([*git, "add", "-A"], cwd=ws, check=True)
    subprocess.run([*git, "commit", "-qm", "div"], cwd=ws, check=True)
    task = tmp_path / "task.md"
    task.write_text("iterations: 8\nMake div() return a whole number.\n", encoding="utf-8")
    stand = Responses(codex_script)
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir=None if PWSH else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ralph-orchestrator", "build", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME),
            tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert (ws / "calc.py").read_text(encoding="utf-8") == FIXED
    assert not (ws / "blocked.txt").exists() and not (ws / ".ralph").exists()
    hats = [build_hat(json.dumps(r["body"])) for r in stand.responses()]
    assert {"planner", "builder", "critic", "finalizer"} <= set(hats), hats
    loop = json.loads((tmp_path / "out" / "loop.json").read_text(encoding="utf-8"))
    assert loop["hats"] == "builtin:code-assist" and loop["ralph_exit"] == 0
    assert list((tmp_path / "home" / "ralph-orchestrator" / "by-project").glob("*/loops/*/ralph/agent"))
    assert (tmp_path / "out" / "report.md").read_text(encoding="utf-8").startswith("# Build in milestones")
    assert all(r["authorized"] for r in stand.responses())


# A loop that ends on the project's own word, or on that of its hats, is told as complete, and where its agents did nothing but
#   say it, there is no work. Ralph's wave-review hats, which its program does not know, are there.
@pytest.mark.parametrize(("hats", "word", "told"), [("none", "ALL_DONE", "See if all is done."),
                                                    ("wave-review", "review.complete", "## COORDINATOR MODE")])
@pytest.mark.skipif(not _jailed_ready("codex") or PWSH,
                    reason="Ralph or Codex is not installed here, or no sandbox")
def test_a_loop_ends_on_its_own_word(tmp_path, monkeypatch, hats, word, told):
    from adapters.ralph_orchestrator_adapter import kept_by_project
    from harness.entries import homes
    from tests.support.standin_responses import Responses, call, text

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws, task = tmp_path / "ws", tmp_path / "task.md"
    ws.mkdir()
    (ws / "ralph.yml").write_text("event_loop: {completion_promise: NOT_YET}\n"
                                  + (f"completion_promise: {word}\n" if hats == "none" else ""), encoding="utf-8")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "init", "-q"], cwd=ws, check=True)
    task.write_text(f"iterations: 2\nhats: {hats}\nSee if all is done.\n", encoding="utf-8")

    def model(body: dict, n: int) -> dict:
        done = any(isinstance(i, dict) and i.get("type") == "function_call_output" for i in body.get("input") or [])
        return text("Done.") if done else call("exec_command", {
            "cmd": f"cat {_task_file(json.dumps(body)) or '/dev/null'}; ralph emit {word} done"})

    stand = Responses(model)
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ralph-orchestrator", "build", proxy_state=proxy.ProxyState({}, generations={}), proxy_port=stand.port,
            provider="openai", workspace=ws, outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert json.loads((tmp_path / "out" / "loop.json").read_text(encoding="utf-8"))["complete"] is True
    assert any(told.encode() in json.dumps(r["body"]).encode() for r in stand.responses())
    [state] = (tmp_path / "home").rglob("loops/*/ralph")
    assert not kept_by_project.work(state.parent), list(state.rglob("*"))


# A run that is to go on, in the working copy where one was stopped, goes on from that one, not from an older one; also
#   where an agent had taken the rights to Ralph's state away (``closed``), and a run that is not to go on starts there too.
@pytest.mark.parametrize(("resume", "closed"), [("on", ""), ("on", ".ralph/agent"), ("on", ".ralph"), ("off", ".ralph")])
@pytest.mark.skipif(not _jailed_ready("codex") or PWSH,
                    reason="Ralph or Codex is not installed here, or no sandbox")
def test_a_run_goes_on_from_the_one_stopped_in_its_working_copy(tmp_path, monkeypatch, resume, closed):
    from adapters.ralph_orchestrator_adapter import kept_by_project
    from harness.entries import homes
    from tests.support.standin_responses import Responses, call, text

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    loops = tmp_path / "home" / "ralph-orchestrator" / "by-project" / "no-project" / "loops"
    ws = tmp_path / "ws"
    (loops / "20270101-000000" / "ralph" / "agent").mkdir(parents=True)
    (loops / "20270101-000000" / "ralph" / "agent" / "memories.md").write_text("older", encoding="utf-8")
    (loops / "20270101-000001").mkdir()
    (loops / "20270101-000001" / "open.json").write_text(
        json.dumps({"of": kept_by_project.copy_mark(ws), "mine": []}), encoding="utf-8")
    (ws / ".ralph" / "agent").mkdir(parents=True)
    (ws / ".ralph" / "agent" / "memories.md").write_text("stopped", encoding="utf-8")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", "init", "-q"], cwd=ws, check=True)

    if closed:
        (ws / closed).chmod(0)

    def model(body: dict, n: int) -> dict:
        done = any(isinstance(i, dict) and i.get("type") == "function_call_output" for i in body.get("input") or [])
        return text("Done.") if done else call("exec_command", {
            "cmd": f"echo it $(cat .ralph/agent/memories.md) >> {tmp_path}/scratch/seen; ralph emit LOOP_COMPLETE done"})

    task = tmp_path / "task.md"
    task.write_text(f"iterations: 2\nhats: none\nresume: {resume}\nGo on.\n", encoding="utf-8")
    stand = Responses(model)
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "ralph-orchestrator", "build", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=tmp_path / "out",
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert set((tmp_path / "scratch" / "seen").read_text(encoding="utf-8").split()) == {"it", *(["stopped"] if resume == "on" else [])}
    # The older one is there still: this run did nothing more.
    assert sorted(p.name for p in loops.iterdir() if p.is_dir())[:2] == ["20270101-000000", "20270101-000001"]
    assert (loops / "20270101-000001" / "ralph" / "agent" / "memories.md").read_text(encoding="utf-8") == "stopped"
