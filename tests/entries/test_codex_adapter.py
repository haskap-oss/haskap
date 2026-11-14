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

import shutil
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.runtime import proxy, risk_checker
from tests.support.standin_responses import Responses, call, text


class Checker:
    async def check(self, action, **kw):
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


STEPS = [call("exec_command", {"cmd": "printf 'hello from codex\\n' > hello.txt"}),
         call("exec_command", {"cmd": "touch blocked.txt"}),
         text("Done: hello.txt written.")]


def scenario(run_dir: Path):
    stand = Responses(lambda body, n: STEPS[min(n, len(STEPS) - 1)])
    task = run_dir / "task.md"
    task.write_text("Create hello.txt containing 'hello from codex'.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        outcome = entry_run.run_entry(
            "codex", "change", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=run_dir / "ws",
            outputs_dir=run_dir / "out", scratch=run_dir / "scratch", inputs={"task": task},
            connection="api_key", model="openai/gpt-5.4", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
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
    assert support.refusal(e.manifest, "api_key") == ""
    assert "own sign-in" in support.refusal(e.manifest, "chatgpt_sub")


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry()
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="Codex is not installed or listed here, or no sandbox")
def test_it_runs_jailed_and_its_hook_blocks_what_haskap_refuses(tmp_path):
    (tmp_path / "ws").mkdir()
    outcome, stand, results = scenario(tmp_path)
    assert outcome.status == "completed", outcome
    assert (tmp_path / "ws" / "hello.txt").read_text() == "hello from codex\n"
    assert not (tmp_path / "ws" / "blocked.txt").exists()
    assert "Haskap's safety check did not allow" in str(results[-1].get("output"))
    assert all(r["authorized"] for r in stand.responses())
