# tests/entries/test_codex_adapter.py
# Purpose: Runs the real, pinned Codex CLI through its adapter in its own bubblewrap jail,
#   against the Responses API stand-in reached only through Haskap's relay with the run's
#   grant token: it makes a change in its workspace, and a command Haskap's safety check
#   refuses (one Codex's own rules allow) is blocked by its PreToolUse hook and never runs,
#   Codex being told why. Also checks its manifest and support matrix.
# Used by: pytest (scripts/run_tests.py collects it); scripts/verify_entry.py runs the same
#   scenario outside test mode. The jailed run is skipped where Codex is not installed (test
#   mode hides the toolchains folder), the entry is not listed, or no sandbox can start.

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support import agent_runs
from tests.support.standin_responses import Responses, call, text


class Checker:
    async def check(self, action, **kw):
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


STEPS = [call("exec_command", {"cmd": "printf 'hello from codex\\n' > hello.txt"}),
         call("exec_command", {"cmd": "touch blocked.txt"}),
         text("Done: hello.txt written.")]
# On Windows Codex's shell is Windows PowerShell (its default there): the same steps as a model
# writes them for it.
if sys.platform == "win32":
    STEPS = [call("exec_command", {"cmd": "[IO.File]::WriteAllText(\"$PWD\\hello.txt\", "
                                          "\"hello from codex`n\")"}),
             call("exec_command", {"cmd": "New-Item -ItemType File blocked.txt"}),
             text("Done: hello.txt written.")]


def scenario(run_dir: Path, point: str = "change",
             words: str = "Create hello.txt containing 'hello from codex'.\n", steps=STEPS, on_event=None):
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = run_dir / "task.md"
    task.write_text(words, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir=None if sys.platform == "win32" else "/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            "codex", point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp, on_event=on_event)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    results = [i for r in stand.responses() for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    return outcome, stand, results


def _entry():
    try:
        return registry.entries().get("codex")
    except ValueError:
        return None


def test_its_manifest_routes_and_controls():
    e = _entry()
    if e is None:
        pytest.skip("Codex is not listed in this checkout")
    assert e.manifest.controls["risky_commands"] == "hooks"
    # Its pinned Windows x64 build runs in Windows' sandbox too.
    assert "windows-x64" in e.manifest.platforms
    assert support.refusal(e.manifest, "api_key") == ""
    # On the ChatGPT plan it is the plan's own client: its requests are relayed with the
    # plan's token, which never enters its jail (tests/entries/test_plan_relay.py).
    assert support.refusal(e.manifest, "chatgpt_sub") == ""
    # On the Claude plan it is re-hosted (tests/entries/test_rehost.py); on a local model's
    # server, which speaks Chat Completions, its Responses requests are translated
    # (tests/entries/test_translate.py, tests/entries/test_routes_by_kind.py).
    assert support.refusal(e.manifest, "claude_sub") == ""
    assert e.manifest.models.connections["local"] == "rehost"
    assert support.refusal(e.manifest, "local") == ""


# What `codex exec` itself is given (a review, an orchestrator's Codex, Windows and Mac runs; its
# own Linux runs: tests/entries/test_codex_own_runs.py).
def test_exec_keeps_its_shell_code_mode_and_hooks_and_nothing_else():
    from adapters.codex_adapter import runner

    for kept in ("shell_tool", "unified_exec", "hooks", "code_mode", "code_mode_only",
                 "multi_agent", "view_image"):
        assert kept not in runner.FEATURES_OFF
    for off in ("image_generation", "apps", "plugins", "browser_use", "computer_use",
                "memories", "multi_agent_v2"):
        assert off in runner.FEATURES_OFF


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="Codex is not installed or listed here, or no sandbox")
def test_it_runs_jailed_and_its_hook_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, stand, results = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "ws" / "hello.txt").read_text(encoding="utf-8") == "hello from codex\n"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    assert "Haskap's safety check did not allow" in str(results[-1].get("output"))
    assert all(r["authorized"] for r in stand.responses())


# Its review on another model of the run's connection, which the run's record names; one that connection does not serve is refused.
@pytest.mark.skipif(not _ready(), reason="Codex is not installed or listed here, or no sandbox")
def test_its_review_runs_on_the_model_its_line_names(tmp_path):
    (tmp_path / "ws").mkdir()
    said = json.dumps({"findings": [], "overall_correctness": "patch is correct",
                       "overall_explanation": "Fine.", "overall_confidence_score": 1.0})
    told: list[dict] = []
    outcome, stand, _results = scenario(tmp_path, "review", "Look for races.\ncodex: --review-model "
                                        "gpt-5.4-mini\n", [text(said)], told.append)
    assert agent_runs.other_models(told) == ["gpt-5.4-mini"]
    assert outcome.status == "completed", outcome
    assert {r["body"]["model"] for r in stand.responses()} == {"gpt-5.4-mini"}
    with pytest.raises(entry_run.EntryRefused, match="connection serves"):
        scenario(tmp_path, "review", "Look.\ncodex: --review-model claude-opus-5-5\n", [text(said)])


def test_review_args_read_the_scope_from_a_codex_line(tmp_path):
    from adapters.codex_adapter import runner

    task = tmp_path / "t.md"
    task.write_text("Have a look.\ncodex: --uncommitted\n")
    assert runner.review_args(task) == (["--uncommitted"], True)
    task.write_text("codex: --base main\n")
    assert runner.review_args(task) == (["--base", "main"], True)
    task.write_text('codex: --commit=abc123\ncodex: --title "Fix the leak"\n')
    assert runner.review_args(task) == (["--commit", "abc123", "--title", "Fix the leak"], True)
    # A trust line is left for trusts_project; with no scope flag, none is chosen.
    task.write_text("Review error handling.\ncodex: --trust-project\n")
    assert runner.review_args(task) == ([], False)
    task.write_text("codex: --base main --review-model gpt-5.4-mini\n")
    assert runner.review_args(task) == (["--base", "main", "--review-model", "gpt-5.4-mini"], True)
    for line in ("codex: --model gpt-x", "codex: --base", "codex: --review-model"):
        task.write_text("Do it.\n" + line + "\n")
        with pytest.raises(ValueError):
            runner.review_args(task)


def _review_argv(tmp_path, monkeypatch, task_text: str) -> list[str]:
    from adapters.codex_adapter import runner
    from harness.entries.contract import RunContext
    from harness.runtime import toolchains

    e = _entry()
    point = next(p for p in e.manifest.entry_points if p.id == "review")
    ws, out, scratch = tmp_path / "ws", tmp_path / "out", tmp_path / "scratch"
    for d in (ws, out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(task_text)
    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    ctx = RunContext(entry=e, entry_point=point, install_dir=tmp_path, workspace=ws,
                     outputs_dir=out, scratch=scratch, inputs={"task": task},
                     connection="api_key", model="openai/gpt-5.5",
                     proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32)
    return list(runner.RUNNER.prepare(ctx).argv)


@pytest.mark.skipif(_entry() is None, reason="Codex is not listed in this checkout")
def test_the_review_entry_point_runs_codex_exec_review(tmp_path, monkeypatch):
    # A scope from a codex: line: `codex exec review --base main`, no prompt (upstream refuses a
    # scope and a prompt together), and still -m and -o as the change entry point has them.
    argv = _review_argv(tmp_path, monkeypatch, "Look at my branch.\ncodex: --base main\n")
    assert argv[1] == "exec" and "review" in argv
    assert argv[argv.index("review"):] == ["review", "--base", "main"]
    assert "-m" in argv and argv[argv.index("-o") + 1].endswith("last_message.md")
    # No scope and task text: the task is its custom review instructions.
    argv = _review_argv(tmp_path, monkeypatch, "Review the error handling for races.\n")
    assert argv[argv.index("review"):] == ["review", "Review the error handling for races."]
    # Its reviewing model is its own setting, not one of the review command's options.
    argv = _review_argv(tmp_path, monkeypatch, "codex: --base main --review-model gpt-5.4-mini\n")
    assert argv[argv.index("review"):] == ["review", "--base", "main"]
    assert 'review_model="gpt-5.4-mini"' in argv
    # Nothing to go on: its uncommitted changes by default.
    argv = _review_argv(tmp_path, monkeypatch, "   \n")
    assert argv[argv.index("review"):] == ["review", "--uncommitted"]
