# tests/entries/test_hermes_agent_batch.py
# Purpose: Hermes Agent's batch runner (many prompts, each with an agent of its own): what a person
#   writes for it and what it refuses, what its launch is given, and a jailed batch against a stand-in
#   model: every command checked, none able to read the run's grant, the conversations kept, and a
#   later run going on with what is left.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where Hermes Agent is
#   not installed or no sandbox can start.

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

from adapters.hermes_agent_adapter import choices, runner
from harness.entries import accounts, homes, registry
from tests.entries import test_hermes_agent_adapter as hermes
from tests.support import grant_probe

jailed = pytest.mark.skipif(not hermes._ready(), reason="Hermes Agent is not installed here, or no "
                                                        "sandbox")


def test_the_lines_of_a_batch_give_its_prompts_and_its_own_options():
    got = choices.batch("options: --num_workers 2 --distribution=research --resume\n"
                        "environment: docker\n\nFirst.\n\n{\"prompt\": \"Second.\"}\n")
    assert got["prompts"] == ["First.", '{"prompt": "Second."}'] and got["file"] == ""
    assert got["options"] == {"batch_size": 10, "run_name": "hermes", "num_workers": 2,
                              "distribution": "research", "resume": True}
    assert got["place"] == ("docker", choices.IMAGE)
    got = choices.batch("prompts: data/all.jsonl\noptions: --run-name mine --verbose=false\n")
    assert got["file"] == "data/all.jsonl" and got["options"]["run_name"] == "mine"
    assert got["options"]["verbose"] is False
    for text, why in (("", "needs prompts"), ("prompts: a.jsonl\nAnd one.", "not both"),
                      ("options: --model x\nGo", "chosen in Haskap"),
                      ("options: --api_key=x\nGo", "chosen in Haskap"),
                      ("options: --dataset_file x\nGo", "prompts"),
                      ("options: --list_distributions\nGo", "terminal_only"),
                      ("options: --what 1\nGo", "not an option"),
                      ("options: --num_workers none\nGo", "a number"),
                      ("options: --num_workers\nGo", "needs a value"),
                      ("options: --run_name ../out\nGo", "names a folder"),
                      ("options: --resume=2\nGo", "takes no value")):
        with pytest.raises(ValueError, match=why):
            choices.batch(text)


# Every option of its own batch runner is given or refused with a reason, as upstream has them.
def test_every_option_of_its_batch_runner_is_known():
    import ast

    tree = ast.parse((hermes._source() / "batch_runner.py").read_text(encoding="utf-8"))
    [main] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"]
    own = {f"--{a.arg}" for a in main.args.args}
    assert own == set(choices.BATCH) | set(choices.BATCH_REFUSED)
    dists = ast.parse((hermes._source() / "toolset_distributions.py").read_text(encoding="utf-8"))
    [table] = [n.value for n in dists.body if isinstance(n, (ast.Assign, ast.AnnAssign))
               and isinstance(n.value, ast.Dict) and len(n.value.keys) > 5]
    said = choices.BATCH_REFUSED["--list_distributions"]
    assert all(k.value in said for k in table.keys)


def test_its_launch_names_the_prompts_and_where_they_work(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _id: tmp_path / "kept")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"DAYTONA_API_KEY": "not-real-0000"})
    ctx = hermes._ctx(tmp_path)
    hermes._python_of(ctx)
    point = next(p for p in ctx.entry.manifest.entry_points if p.id == "batch")
    import dataclasses

    ctx = dataclasses.replace(ctx, entry_point=point)
    ctx.workspace.mkdir(exist_ok=True)
    task = Path(ctx.inputs["task"])
    task.write_text("environment: daytona\nprompts: all.jsonl\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a file of your project"):
        runner.RUNNER.prepare(ctx)
    (ctx.workspace / "all.jsonl").write_text('{"prompt": "One."}\n', encoding="utf-8")
    launch = runner.RUNNER.prepare(ctx)
    plan = json.loads((ctx.scratch / "batch.json").read_text(encoding="utf-8"))
    assert (plan["file"], plan["service"], plan["model"]) == ("all.jsonl", "Daytona", "gpt-4.1-mini")
    assert "hx-test" not in json.dumps(plan)
    # Each prompt's sandbox is its own: the working copy is not sent there, and the person is asked.
    assert "HASKAP_HERMES_SEND" not in launch.env and launch.env["HASKAP_HERMES_LIFE"]
    task.write_text("environment: docker alpine:3\nOne.\n", encoding="utf-8")
    assert runner.RUNNER.prepare(ctx).container_daemon is True
    conf = yaml.safe_load((ctx.scratch / "hermes-home" / "config.yaml").read_text(encoding="utf-8"))
    assert conf["terminal"]["docker_mount_cwd_to_workspace"] is False


# The model, answering each prompt's agent by how far that conversation is.
class Model(hermes.StandIn):
    plan: ClassVar[dict] = {"Write the word.": {"command": "echo made > made.txt"},
                            "Look around.": {"command": grant_probe.command() + " > probe.txt"},
                            "Touch it.": {"command": "touch blocked.txt"}}
    asked: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        said = json.dumps(body["messages"])
        self.asked.append(body)
        call = next((a for p, a in self.plan.items() if p in said), None)
        if call and not any(m["role"] == "tool" for m in body["messages"]):
            message = {"role": "assistant", "content": None, "reasoning_content": "A command does it.",
                       "tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": {
                           "name": "terminal", "arguments": json.dumps(call)}}]}
            finish = "tool_calls"
        else:
            message, finish = {"role": "assistant", "content": "All done."}, "stop"
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        head = {"id": "c", "created": 0, "model": body.get("model", "m")}
        if not body.get("stream"):
            return self._json({**head, "object": "chat.completion", "usage": usage, "choices": [
                {"index": 0, "message": message, "finish_reason": finish}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"index": 0, "delta": message}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {"choices": [], "usage": usage}):
            data = {**head, "object": "chat.completion.chunk", **chunk}
            self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


@jailed
def test_its_batch_answers_every_prompt_checked_and_goes_on_later(tmp_path):
    Model.asked, hermes.Checker.asked = [], []
    lines = "options: --num_workers 2 --batch_size 1 --distribution terminal_only --run_name mine"
    prompts = [*Model.plan, "Say hello."]
    with hermes.haskap(tmp_path / "config", tmp_path / "kept", {}):
        got = hermes.run_once(tmp_path, Model, hermes.Checker(), point="batch",
                              task="\n".join([lines, *prompts]))
        ws = tmp_path / "ws"
        assert got.status == "completed", got
        # (One conversation has no reasoning in it: its batch runner leaves it out, and that is said.)
        assert "kept 3 trajectories" in got.detail and "left out 1" in got.detail, got.detail
        assert (ws / "made.txt").read_text(encoding="utf-8") == "made\n"
        assert not (ws / "blocked.txt").exists()
        assert any("blocked.txt" in a for a in hermes.Checker.asked)
        probed = (ws / "probe.txt").read_text(encoding="utf-8")
        assert grant_probe.found(probed) == "none", probed
        rows = [json.loads(ln) for ln in (tmp_path / "out" / "trajectories.jsonl").read_text(
            encoding="utf-8").splitlines()]
        assert sorted(r["prompt_index"] for r in rows) == [0, 1, 2]
        assert "hx-" not in json.dumps(rows)
        stats = json.loads((tmp_path / "out" / "statistics.json").read_text(encoding="utf-8"))
        assert stats["total_prompts"] == 4 and stats["tool_statistics"]["terminal"]["count"] == 3
        # A later run with one prompt more, going on: only that one is asked.
        Model.asked = []
        (ws / "more.txt").write_text("\n".join([*prompts, "Say goodbye."]), encoding="utf-8")
        again = tmp_path / "again"
        shutil.copytree(ws, again / "ws")
        got = hermes.run_once(again, Model, hermes.Checker(), point="batch",
                              task=f"{lines} --resume\nprompts: more.txt\n")
        assert got.status == "completed", got
        assert Model.asked and all("Say goodbye." in json.dumps(b["messages"]) for b in Model.asked)


def test_its_batch_is_shown_as_it_works():
    m = registry.get("hermes-agent").manifest
    rules = m.signals.for_point("batch")
    assert {r.step for r in rules if not r.unseen} >= {"agent", "terminal", "files", "web"}
