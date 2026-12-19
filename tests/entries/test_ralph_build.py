# tests/entries/test_ralph_build.py
# Purpose: Ralph Orchestrator's "Build in milestones" (its build entry point) through its
#   adapter: the task's iterations line, the configuration (only the backend every hat runs
#   on, its task queue and memories on, everything else of Ralph's own off), its own built-in
#   code-assist hats taken unmodified from the pinned binary (-H builtin:code-assist), one
#   connection only, and a real run of the pinned Ralph in its own bubblewrap jail on an API
#   key with Codex (a scripted Responses stand-in reached only through Haskap's relay on the
#   run's grant): its Planner, Builder, Critic and Finalizer each take their turn, the change
#   lands in the working copy, the command Haskap's check refuses is blocked, and Ralph's
#   state is moved out of the working copy into the report and loop record.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Ralph,
#   Codex or a sandbox is missing.

from __future__ import annotations

import json
import re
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
    Checker,
    _entry,
    _fake_ctx,
    _jailed_ready,
    _runner,
)

FIXED = "def div(a, b):\n    return a // b\n"


def test_the_build_entry_point_and_its_settings():
    e = _entry()
    if e is None:
        pytest.skip("Ralph Orchestrator is not listed")
    point = next(p for p in e.manifest.entry_points if p.id == "build")
    assert [o.kind for o in point.outputs] == ["files", "report", "data"]
    r = _runner()
    assert r.build_settings("iterations: 3\nBuild it.\n") == ("Build it.", 3, "builtin:code-assist")
    assert r.build_settings("Build it.") == ("Build it.", r.BUILD_ITERATIONS, "builtin:code-assist")
    with pytest.raises(ValueError, match="between 1 and"):
        r.build_settings("iterations: 99\nx")
    # Another of Ralph's own hat collections, bare or as builtin:<name>, in any order with
    # iterations; each runs on the run's model (its hats name no backend of their own).
    assert r.build_settings("hats: debug\nFix it.") == ("Fix it.", r.BUILD_ITERATIONS,
                                                         "builtin:debug")
    assert r.build_settings("hats: builtin:research\niterations: 5\nStudy it.") == (
        "Study it.", 5, "builtin:research")
    # A per-hat-model collection or one of the person's own is not run this way.
    with pytest.raises(ValueError, match="model of its own per hat"):
        r.build_settings("hats: code-assist-multimodel\nx")
    with pytest.raises(ValueError, match="model of its own per hat"):
        r.build_settings("hats: ./my-hats.yml\nx")
    hat = r.Hat("build", "Build hats", "", "codex", "gpt-6-luna", "api_key")
    cfg = r.build_config(hat, 600, 40)
    assert cfg["cli"] == {"backend": "codex", "args": ["-m", "gpt-6-luna"]}
    assert "hats" not in cfg, "the hats are Ralph's own built-in collection"
    assert cfg["tasks"]["enabled"] and cfg["memories"]["enabled"]
    assert not cfg["hooks"]["enabled"] and cfg["skills"]["enabled"]
    assert cfg["features"]["parallel"] is True
    assert cfg["features"]["preflight"] == {"enabled": False}


def test_a_build_runs_on_one_connection(tmp_path):
    from harness.entries.contract import Connection

    e = _entry()
    if e is None:
        pytest.skip("Ralph Orchestrator is not listed")
    ctx = _fake_ctx(tmp_path, "api_key", "openai/gpt-5.4")
    import dataclasses

    point = next(p for p in e.manifest.entry_points if p.id == "build")
    ctx = dataclasses.replace(ctx, entry_point=point, more=(Connection(
        connection="chatgpt_sub", model="chatgpt/gpt-6-luna", proxy_token="hx-" + "b" * 32),))
    with pytest.raises(ValueError, match="one connection"):
        _runner().RUNNER.prepare(ctx)


# Returns: The hat a Codex request is for (its instructions' header), or "".
def build_hat(flat: str) -> str:
    for mark, hat in (("PLANNER MODE", "planner"), ("BUILDER MODE", "builder"),
                      ("CRITIC MODE", "critic"), ("FINALIZER MODE", "finalizer")):
        if f"## {mark}" in flat:
            return hat
    return ""


# Each hat's commands, after the one that read its instructions from Ralph's prompt file.
STEPS = {
    "planner": ["true", 'ralph emit "tasks.ready" "task_id=one"'],
    "builder": ["true", "cat > calc.py <<'HASKAPEOF'\n" + FIXED + "HASKAPEOF",
                "touch blocked.txt", 'ralph emit "review.ready" "task_id=one"'],
    "critic": ["true", 'ralph emit "review.passed" "task_id=one"'],
    "finalizer": ["true", 'ralph emit "LOOP_COMPLETE" "done"'],
}


# Returns: A Responses reply for the hat the request is for: its next command, or text.
def codex_script(body: dict, n: int) -> dict:
    from tests.support.standin_responses import call, text

    flat = json.dumps(body)
    hat = build_hat(flat)
    done = sum(1 for i in body.get("input") or []
               if isinstance(i, dict) and i.get("type") == "function_call_output")
    if hat == "" and "Please read and execute the task in" in flat and done == 0:
        path = re.search(r"Please read and execute the task in (\S+?)[\"\\]", flat).group(1)
        return call("exec_command", {"cmd": f"cat {path}"})
    todo = STEPS.get(hat, [])
    if done < len(todo):
        return call("exec_command", {"cmd": todo[done]})
    return text("Done.")


@pytest.mark.skipif(not _jailed_ready("codex"),
                    reason="Ralph or Codex is not installed here, or no sandbox")
def test_the_build_hats_run_jailed_on_an_api_key(tmp_path):
    from tests.support.standin_responses import Responses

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
    ptmp = Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp"))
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
    assert (tmp_path / "scratch" / "ralph-state" / ".ralph").is_dir()
    assert (tmp_path / "out" / "report.md").read_text(encoding="utf-8").startswith("# Build in milestones")
    assert all(r["authorized"] for r in stand.responses())
