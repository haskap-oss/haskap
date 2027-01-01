# tests/entries/test_other_models.py
# Purpose: Checks that an agent whose task names other models for some of its work says so in its launch plan, which the
#   run's record then names (AdapterStarted.other_models), so that no such step counts for the run's model alone.
#   Codex's and Claude Code's are shown with the programs themselves: test_codex_adapter.py, test_claude_own_runs.py.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import importlib
import sys

import pytest

from harness.entries import broker, homes, install, registry
from harness.entries.contract import RunContext

MODEL = "openai/gpt-6-sol"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="its own runs are driven so on Linux")
@pytest.mark.parametrize("entry, adapter, point, line, others", [
    ("aider", "aider", "change", "aider: --weak-model gpt-6-luna --architect --editor-model openai/gpt-5.4",
     {"gpt-6-luna", "gpt-5.4"}),
    ("pi", "pi", "terminal", "pi: --models gpt-5.4:high,gpt-6-sol", {"gpt-5.4"}),
    ("qwen-code", "qwen_code", "change", "qwen: --advisor gpt-5.4 --fallback-model gpt-6-luna", {"gpt-5.4", "gpt-6-luna"}),
    ("aider", "aider", "change", "", set()), ("pi", "pi", "change", "", set()),
    ("qwen-code", "qwen_code", "change", "", set())])
def test_the_plan_names_the_other_models_of_a_task(tmp_path, monkeypatch, entry, adapter, point, line, others):
    runner = importlib.import_module(f"adapters.{adapter}_adapter.runner")
    for name in ("home", "ws", "out", "scratch", "installed"):
        (tmp_path / name).mkdir()
    # (Each looks whether it is installed; none is started.)
    for program in (install.venv_python(tmp_path / "installed" / "venv"), *(
            tmp_path / "installed" / getattr(runner, name) for name in ("NODE", "CLI") if hasattr(runner, name))):
        program.parent.mkdir(parents=True, exist_ok=True)
        program.touch()
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home")
    (tmp_path / "task.md").write_text(f"{line}\nGo.\n")
    e = registry.get(entry)
    plan = runner.RUNNER.prepare(RunContext(
        entry=e, entry_point=next(p for p in e.manifest.entry_points if p.id == point),
        install_dir=tmp_path / "installed", workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
        scratch=tmp_path / "scratch", inputs={"task": tmp_path / "task.md"}, connection="api_key", model=MODEL,
        proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32, project="one"))
    assert {*plan.role_models.values()} - {MODEL.split("/", 1)[1]} == others
