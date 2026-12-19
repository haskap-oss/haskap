# tests/entries/test_mutmut_browse.py
# Purpose: mutmut's browse entry point (its Textual terminal UI, `mutmut browse`), jailed: after
#   a score run keeps its results in its home, the pinned ttyd serves mutmut browse as a real
#   terminal on the jail's loopback; over the preview's bridge (as Haskap's previews reach it)
#   its page answers, its files and surviving mutants are drawn, a mutant applied from it (its
#   own `a` key) reaches the working copy when the run is stopped, and its results are kept.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where mutmut is not installed or
#   bubblewrap cannot start a sandbox.

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from harness.entries import registry
from tests.entries.test_code_quality_entries import PROJECT, _ready, _run_entry, _sample


def test_its_browse_is_a_preview_entry_point(tmp_path):
    from types import SimpleNamespace

    from adapters.mutmut_adapter import runner

    m = registry.entries()["mutmut"].manifest
    point = next(p for p in m.entry_points if p.id == "browse")
    assert m.sandbox.preview and point.workspace == "rw"
    assert {d.to for d in m.install.extra["linux-x64"]} == {"bin/ttyd"}
    task = tmp_path / "task.md"
    task.write_text("show-killed: on\n", encoding="utf-8")
    assert runner.task_settings(SimpleNamespace(inputs={"task": task}))["show_killed"] is True


# When the project's own dependencies are installed (a type checker its mutmut
# type_check_command names: mypy, pyrefly or ty is among them), their console scripts go first
# on PATH, so mutmut finds the checker as it would on the person's own machine.
def test_the_projects_type_checker_is_put_on_path():
    from adapters._shared import project_deps
    from adapters.mutmut_adapter import runner

    base = os.pathsep.join(["/entry/venv/bin", "/usr/bin", "/bin"])
    deps_env = {project_deps.ENV: "/home/u/project-deps/0123456789abcdef/site",
                "PYTHONPATH": "/entry/shim:/shared/project_site"}
    scripts = Path("/home/u/project-deps/0123456789abcdef/site/bin")
    assert runner.path_with_project_scripts(base, deps_env) == f"{scripts}{os.pathsep}{base}"
    # Without the project's dependencies, PATH is left alone.
    assert runner.path_with_project_scripts(base, {}) == base


@pytest.mark.skipif(not _ready("mutmut"), reason="mutmut is not installed here, or no sandbox")
def test_its_browse_serves_its_terminal_ui_and_applies_a_mutant(tmp_path, monkeypatch):
    from adapters.mutmut_adapter import runner
    from harness.entries import homes
    from tests.entries.test_mini_swe_agent_adapter import terminal_session
    from tests.support import preview_run

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = _sample(tmp_path / "ws", PROJECT)
    outcome, _out, _c = _run_entry("mutmut", "score", ws, tmp_path)
    assert outcome.status == "completed", outcome
    for d in ("out", "scratch"):
        shutil.rmtree(tmp_path / d, ignore_errors=True)
    before = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    with preview_run.serving("mutmut", "browse", tmp_path, "", runner.BROWSE_PORT) as page:
        assert page.ports == [runner.BROWSE_PORT], page.ports
        got = page.get(runner.BROWSE_PORT, "/")
        assert b" 200 " in got.split(b"\r\n", 1)[0] and b"ttyd" in got.lower(), got[:300]
        # Its files table, then (Tab) its mutants table, its first surviving mutant highlighted
        # (its description drawn), applied to disk (its `a`), then retested (its `r`: mutmut
        # suspends its UI and runs `mutmut run <mutant>` in the terminal, as in a terminal of
        # one's own), and back to it (Enter).
        drawn = terminal_session(page, runner.BROWSE_PORT, seconds=40.0,
                                 keys=((5.0, b"\t"), (8.0, b"a"), (10.0, b"r"), (34.0, b"\r")))
        assert b"calc.py" in drawn and b"Survived" in drawn, drawn[-3000:]
        assert b"press enter to return to browser" in drawn, drawn[-3000:]
    assert page.outcome is not None and page.outcome.status == "stopped", page.outcome
    # The mutant it applied is the change in the working copy; its results are kept.
    after = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert after != before, after
    assert not (ws / "mutants").exists()
    kept = list((tmp_path / "home" / "mutmut" / "results").glob("*/mutants"))
    assert kept, list((tmp_path / "home").rglob("*"))[:20]
