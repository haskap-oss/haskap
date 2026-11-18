# tests/entries/test_ui_ux_pro_max_pack.py
# Purpose: Checks the UI/UX Pro Max entry ("Make my app look professional"): a skill pack (its
#   one design skill, unchanged at its v2.15.0 release, MIT), its brief naming its search
#   tool where this sandbox has it; its search tool, Python's standard library only, answering
#   from its own data with no network; and, where Codex is installed, the real jail against a
#   stand-in model: Codex runs the skill's search tool from the read-only source and edits
#   the working copy.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   ui-ux-pro-max claude-code/<model> polish.

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, packs, registry


def _entry() -> registry.Entry:
    e = registry.get("ui-ux-pro-max")
    assert e is not None, "ui-ux-pro-max is not listed in adapters/index.yaml"
    return e


def _search() -> Path:
    return _entry().source_dir / ".claude/skills/ui-ux-pro-max/scripts/search.py"


def test_it_is_a_sound_pack_of_one_skill():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "a38d04c3d5c298c851dbe5e6ee1965ee3de42cb5"
    assert m.upstream.licence == "MIT" and e.source_refusal() == ""
    assert packs.problems(e) == [] and [s.name for s in m.pack.skills] == ["ui-ux-pro-max"]
    assert m.install.method == "none" and m.compute.machine is True
    text = packs.brief(e, Path("/out"))
    assert str(_search()) in text and "no network" in text


def test_its_search_tool_answers_from_its_own_data_offline(tmp_path):
    # Python's standard library only (-S: no site packages), no network needed; run as its
    # skill runs it (the script's folder on its path).
    proc = subprocess.run([sys.executable, "-S", "-B", str(_search()), "fintech dashboard",
                           "--domain", "color"], capture_output=True, text=True, timeout=60,
                          cwd=tmp_path, env={"PATH": "/usr/bin:/bin"}, check=False)
    assert proc.returncode == 0, proc.stderr[-1000:]
    assert "#" in proc.stdout and len(proc.stdout) > 200
    assert not list(_entry().source_dir.rglob("__pycache__"))


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return toolchains.codex() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="Codex or bubblewrap is missing")
def test_codex_runs_its_search_tool_in_the_jail(tmp_path):
    import shutil

    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<button>Pay</button>\n")
    cmd = (f"python3 {_search()} 'fintech checkout' --domain color > palette.txt; "
           "printf '<button class=\"primary\">Pay</button>\\n' > index.html; echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a fintech palette applied.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make the checkout button look professional.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hxu-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "ui-ux-pro-max", "polish", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert "#" in (ws / "palette.txt").read_text()
    assert 'class="primary"' in (ws / "index.html").read_text()
    assert any("search.py" in c for c in Checker.asked)
    assert _entry().source_refusal() == ""
