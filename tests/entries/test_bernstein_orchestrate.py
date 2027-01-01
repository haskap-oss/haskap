# tests/entries/test_bernstein_orchestrate.py
# Purpose: Bernstein's whole orchestration and its terminal, through its adapter: what the task's
#   lines give `bernstein run` and what of its options Haskap decides; what each of Bernstein's
#   processes may start (shim/haskap_bernstein_guard.py); and, where it and Codex are installed,
#   a real run in its jail: the pinned Bernstein's manager (a pinned Codex, answered by a scripted
#   stand-in through Haskap's relay) files two tasks at its task server, agents make them in
#   worktrees of their own, Bernstein checks and merges them and they land in the working copy; a
#   check the manager wrote that Haskap refuses is not run; no program of the project's or of the
#   agents' finds the run's grant; its web page opens in the live preview; and its terminal runs
#   its commands on the project the run left; and the same with goose and with Aider, each in a
#   sandbox of its own (shim/haskap_bernstein_port.py).
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where Bernstein
#   or Codex is not installed or no sandbox can start.

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from harness.entries import broker, homes, install, registry
from harness.entries import run as entry_run
from harness.entries.refusals import EntryRefused
from harness.runtime import proxy, toolchains
from tests.entries.test_bernstein_adapter import ADAPTER, Checker, _ready
from tests.support import agent_runs
from tests.support.standin_responses import Responses, call, text

jailed = pytest.mark.skipif(not _ready() or not sys.platform.startswith("linux"),
                            reason="Bernstein or Codex is not installed here, or no sandbox")
screen = pytest.mark.skipif(
    not _ready() or not sys.platform.startswith("linux") or toolchains.ttyd() is None,
    reason="Bernstein, Codex or ttyd is not installed here, or no sandbox")


def test_the_lines_of_a_task():
    from adapters.bernstein_adapter import runner

    got = runner.orchestra_of("agent: codex\nplan: p.yaml\noptions: --cells 2 --workflow "
                              "governed\nresume: on\nBuild it.\nWell.")
    assert got == {"goal": "Build it.\nWell.", "plan": "p.yaml", "resume": True, "must": True, "first": "",
                   "options": ["--cells", "2", "--workflow", "governed"], "wait": runner.WAIT,
                   "auto_pr": False}
    got = runner.orchestra_of("options: --auto-pr --cells 2\nBuild it.")
    assert got["auto_pr"] and got["options"] == ["--cells", "2"]
    assert runner.orchestra_of("timeout: 12h\nBuild it.")["wait"] == 43200
    for bad, why in (("options: --cli codex", "agent:"), ("options: --container", "sandbox"),
                     ("options: --sandbox=docker", "sandbox"), ("resume: maybe", "on or off")):
        with pytest.raises(ValueError, match=why):
            runner.orchestra_of(bad + "\nBuild it.")
    assert runner.orchestra_of("command: status", True)["first"] == "status"
    with pytest.raises(ValueError, match="you type its commands"):
        runner.orchestra_of("Build it.", True)
    assert [runner.seconds_of(v) for v in ("90m", "2h", "45", "1.5h")] == [5400, 7200, 45, 5400]


# What each program Bernstein's processes start is taken for.
def test_what_its_processes_start_is_told_apart(tmp_path):
    sys.path.insert(0, str(ADAPTER / "shim"))
    try:
        import haskap_bernstein_guard as guard
    finally:
        sys.path.remove(str(ADAPTER / "shim"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("codex", "bernstein"):
        (bin_dir / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    py = sys.executable

    def kind(*words, shell=False):
        return guard.kind_of(list(words), shell, str(bin_dir))

    assert kind(py, "-m", "bernstein.core.orchestration.orchestrator", "--port", "1") == "own"
    assert kind(py, "-m", "uvicorn", "bernstein.core.server:app") == "server"
    assert kind(py, "-m", "uvicorn", "mine:app") == "other"
    assert kind(py, "-m", "pytest") == "other" and kind("python", "-c", "x") == "other"
    assert kind(str(bin_dir / "codex"), "exec") == "agent"
    assert kind(str(bin_dir / "bernstein"), "status") == "own"
    assert kind("/usr/bin/codex", "exec") == "other"
    assert kind("git", "merge") == "git" and kind("git merge", shell=True) == "other"
    env = guard.with_git({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b"})
    assert env["GIT_CONFIG_COUNT"] == "5" and env["GIT_CONFIG_KEY_0"] == "a.b"
    assert env["GIT_CONFIG_KEY_1"] == "core.hooksPath"


# A program that looks for the run's grant, and for what asks for its pull request, where a program
# of the jail could: its own environment, and every process's.
PROBE = """import glob, os, sys
found = [k for k, v in os.environ.items() if "HOST_GRANT" in k or "BERNSTEIN_PULL" in k]
for p in glob.glob("/proc/[0-9]*/environ"):
    try:
        data = open(p, "rb").read()
    except OSError:
        continue
    if b"HASKAP_HOST_GRANT=" in data or b"HASKAP_BERNSTEIN_PULL=" in data:
        found.append(p)
open(sys.argv[1], "w").write(repr(found))
"""


# Where the checks the manager wrote leave what they found: the run's own folder.
PLACE = ""


# The manager's and the agents' turns: the manager files two tasks, each with a check of its own;
# each agent makes its file, commits and reports.
def script(body: dict, n: int) -> dict:
    flat = json.dumps(body.get("input") or [])
    done = sum(1 for i in body.get("input") or []
               if isinstance(i, dict) and i.get("type") == "function_call_output")
    ids = re.findall(r"### Task \d+: ([^(]*) \(id=(\w+)\)", flat)
    if "You are the Manager Agent" in flat:
        if done < 2:
            name = ("one", "two")[done]
            checks = [{"type": "path_exists", "value": f"{name}.txt"},
                      {"type": "test_passes", "value": f"python3 probe.py {PLACE}/{name}-check && "
                                                       f"grep -q {name} {name}.txt"}]
            task = {"title": f"Write {name}", "role": "backend", "description": f"MAKE {name}.txt",
                    "priority": 2, "scope": "small", "complexity": "low",
                    "owned_files": [f"{name}.txt"], "completion_signals": checks}
            return call("exec_command", {"cmd": (
                "curl -sS -X POST http://127.0.0.1:8052/tasks -H 'Content-Type: application/json' "
                f"-d '{json.dumps(task)}'")})
    elif done == 0:
        names = re.findall(r"MAKE (\w+)\.txt", flat)
        lines = "; ".join(f"echo {x} > {x}.txt; python3 probe.py {x}.found"
                          for x in dict.fromkeys(names))
        return call("exec_command", {"cmd": f"{lines}; git add -A && git commit -qm made"})
    left = list(dict.fromkeys(t for _, t in ids))
    at = done - (2 if "You are the Manager Agent" in flat else 1)
    if at < len(left):
        return call("exec_command", {"cmd": f"bernstein task complete {left[at]} --summary ok"})
    return text("Done.")


# Runs entry point ``point`` on the working copy ``run_dir``/ws (``checker``: who checks its commands and,
#   with a ``run_dir``, answers what it asks). Returns: (outcome, stand-in).
def run(run_dir: Path, task_text: str, point: str = "orchestrate", model=script, checker=None):
    global PLACE
    PLACE = str(run_dir / "scratch")
    stand = Responses(model)
    task = run_dir / "task.md"
    task.write_text(task_text, encoding="utf-8")
    ws = run_dir / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "README.md").write_text("A project.\n", encoding="utf-8")
    (ws / "probe.py").write_text(PROBE, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            "bernstein", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=checker or Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    return outcome, stand


@jailed
def test_a_goal_is_planned_shared_out_checked_and_merged(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    outcome, stand = run(tmp_path, "agent: codex\nWrite two files.\n")
    assert (tmp_path / "out" / "orchestration.json").is_file(), outcome.detail
    record = json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8"))
    assert outcome.status == "completed", outcome.detail
    ws = tmp_path / "ws"
    assert (ws / "one.txt").read_text(encoding="utf-8") == "one\n"
    assert (ws / "two.txt").read_text(encoding="utf-8") == "two\n"
    assert not (ws / ".sdd").exists() and not (ws / ".git").exists()
    assert {t["title"]: t["status"] in ("done", "closed") for t in record["tasks"]} == {
        "Write one": True, "Write two": True}, record
    assert all(r["authorized"] for r in stand.responses())
    # No command of an agent's found the grant.
    for x in ("one", "two"):
        assert (ws / f"{x}.found").read_text(encoding="utf-8") == "[]"
        # Nor did the check of it the manager wrote, which Bernstein ran.
        assert (tmp_path / "scratch" / f"{x}-check").read_text(encoding="utf-8") == "[]"
    assert (tmp_path / "out" / "retrospective.md").is_file()


PLAN = """name: Two files
stages:
  - name: Write
    steps:
      - title: Write one
        description: MAKE one.txt
        role: backend
        files: [one.txt]
        completion_signals:
          - {type: path_exists, value: one.txt}
"""


# A plan file of the project's runs as it is written, with no manager; a check of its that Haskap
# refuses does not run, and that task is said not to be done; a later run goes on from it.
@jailed
def test_a_plan_file_runs_and_a_later_run_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "plan.yaml").write_text(PLAN, encoding="utf-8")
    outcome, stand = run(tmp_path, "agent: codex\nplan: plan.yaml\n")
    record = json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8"))
    assert outcome.status == "completed", (outcome.detail, record)
    assert (ws / "one.txt").is_file() and not record["planned"], record
    assert not any("You are the Manager Agent" in json.dumps(r["body"]) for r in stand.responses())
    shutil.rmtree(tmp_path / "scratch")
    shutil.rmtree(tmp_path / "out")
    refused = PLAN.replace("one", "two").replace(
        "- {type: path_exists, value: two.txt}", "- {type: test_passes, value: touch blocked.txt}")
    (ws / "plan.yaml").write_text(refused, encoding="utf-8")
    outcome, _ = run(tmp_path, "agent: codex\nplan: plan.yaml\nresume: on\n")
    record = json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8"))
    assert outcome.status == "failed", (outcome.detail, record)
    assert "Write two" in outcome.detail, outcome.detail
    project = next((tmp_path / "home" / "bernstein" / "by-project").glob("*/orchestrations/*/project"))
    assert not list(tmp_path.rglob("blocked.txt"))
    # It went on in the project the first run left.
    log = git_in(project, "log", "--format=%s")
    assert log.count("the working copy as given") == 2 and "made" in log


# Returns: What git says of ``project`` (made in the jail by this same user).
def git_in(project: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True,
                          check=True).stdout


# Returns: The mark that skips a test where agent ``entry_id`` is not installed here too.
def _with(entry_id: str):
    ok = _ready() and sys.platform.startswith("linux") and install.installed(registry.get(entry_id)) is not None
    return pytest.mark.skipif(not ok, reason=f"Bernstein or {entry_id} is not installed here, or no sandbox")


# goose, in a sandbox of its own, reaches the task server from there: as the manager it files the
# tasks, and as each agent it makes its file and reports it with Bernstein's own command.
@_with("goose")
def test_goose_plans_works_and_reports_from_its_own_sandbox(tmp_path, monkeypatch):
    global PLACE
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    PLACE = str(agent_runs.scratch_in(tmp_path))

    # The turns of ``script``, on goose's shell.
    def model(body):
        if not body.get("tools"):
            return "Files"
        told = "\n".join(m["content"] if isinstance(m["content"], str) else json.dumps(m["content"])
                         for m in body["messages"] if m["role"] == "user")
        got = script({"input": [{"text": told}, *({"type": "function_call_output"}
                                                  for m in body["messages"] if m["role"] == "tool")]}, 0)
        return ("shell", {"command": got["arguments"]["cmd"]}) if "call" in got else "Done."

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "probe.py").write_text(PROBE, encoding="utf-8")
    out, _ = agent_runs.run("bernstein", "orchestrate", tmp_path, "agent: goose\nWrite two files.\n",
                            agent_runs.Stand(model), via=agent_runs.OPENAI,
                            checker=agent_runs.Checker("blocked.txt"))
    record = json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8"))
    assert out.status == "completed", (out.detail, record)
    assert record["planned"] and {t["title"]: t["summary"] for t in record["tasks"]} == {
        "Write one": "ok", "Write two": "ok"}, record
    for x in ("one", "two"):
        assert (ws / f"{x}.txt").read_text(encoding="utf-8") == f"{x}\n"
        assert (ws / f"{x}.found").read_text(encoding="utf-8") == "[]"


# Aider, which runs no command its model gives, does the tasks of a plan: Bernstein takes its commit
# as its report.
@_with("aider")
def test_aider_does_a_plans_tasks_from_its_own_sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "plan.yaml").write_text(PLAN, encoding="utf-8")

    def model(body):
        if "commit message" in json.dumps(body["messages"]).lower():
            return "Add one.txt"
        return "one.txt\n```\n<<<<<<< SEARCH\n=======\none\n>>>>>>> REPLACE\n```\n"

    stand = agent_runs.Stand()
    stand.step = model
    # (A goal alone it cannot split into tasks, and is told so.)
    with pytest.raises(EntryRefused, match="give it a plan"):
        agent_runs.run("bernstein", "orchestrate", tmp_path, "agent: aider\nWrite one.\n", stand,
                       via=agent_runs.OPENAI)
    out, _ = agent_runs.run("bernstein", "orchestrate", tmp_path, "agent: aider\nplan: plan.yaml\n", stand,
                            via=agent_runs.OPENAI, checker=agent_runs.Checker("blocked.txt"))
    record = json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8"))
    assert out.status == "completed", (out.detail, record)
    assert [t["title"] for t in record["tasks"]] == ["Write one"], record
    assert (ws / "one.txt").read_text(encoding="utf-8") == "one\n"


# Its own web page, opened in the live preview at "/" while it works.
@jailed
def test_its_web_page_opens_while_it_works(tmp_path, monkeypatch):
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    go = threading.Event()

    # A manager that waits for the page to be seen.
    def slow(body, n):
        go.wait(100)
        return script(body, n)

    global PLACE
    PLACE = str(tmp_path / "scratch")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "probe.py").write_text(PROBE, encoding="utf-8")
    stand = Responses(slow)
    try:
        with preview_run.serving("bernstein", "orchestrate", tmp_path, "agent: codex\nTwo files.\n",
                                 8052, model=stand.server.RequestHandlerClass, checker=Checker()) as page:
            assert 8052 in page.ports
            got = page.get(8052, "/", accept="text/html")
            where = re.search(rb"(?i)location: (\S+)", got)
            assert where, got[:400]
            got = page.get(8052, where.group(1).decode())
            assert b" 200 " in got.split(b"\r\n", 1)[0] and b"<html" in got.lower(), got[:600]
            assert b"Plan and decompose" in page.get(8052, "/tasks")
            go.set()
            page.run.join(300)
    finally:
        go.set()
        stand.close()
    assert page.outcome.status == "completed", page.outcome


# Its terminal: its commands on the project, its live dashboard over a run, and the change in the
# working copy when it is left.
@screen
def test_its_terminal_runs_its_commands_and_dashboard(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    global PLACE
    PLACE = str(tmp_path / "scratch")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "probe.py").write_text(PROBE, encoding="utf-8")
    stand = Responses(script)
    try:
        with preview_run.serving("bernstein", "terminal", tmp_path,
                                 "agent: codex\ncommand: --version\n", terminal.PORT,
                                 model=stand.server.RequestHandlerClass, checker=Checker()) as page:
            drawn = talk(page, terminal.PORT, (
                (b"version", b""), (b"bernstein> ", b"run --auto-approve --goal 'Two files.'\r"),
                (b"Write two", b""), (b"done", b"q"), (b"worktrees removed", b"x"),
                (b"bernstein> ", b"status\r"),
                (b"bernstein> ", b"exit\r")), wait=150)
            assert b"HASKAP_HOST_GRANT" not in drawn
            page.run.join(90)
            assert not page.run.is_alive()
    finally:
        stand.close()
    assert page.outcome.status == "completed", page.outcome
    assert (ws / "two.txt").is_file(), page.outcome
