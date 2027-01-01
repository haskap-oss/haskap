# tests/entries/test_mutmut_browse.py
# Purpose: mutmut's browse entry point (its Textual terminal UI, `mutmut browse`), jailed: after
#   a score run keeps its results in its home, mutmut browse opens in the run's terminal; over the
#   preview's bridge (as Haskap's previews reach it) its page answers, its files and surviving
#   mutants are drawn, a mutant applied from it (its own `a` key) reaches the working copy, its
#   results are kept, and the project's own code, run by a retest, can neither read that terminal
#   nor type in it.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where mutmut is not installed or
#   bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from harness.entries import registry
from harness.runtime import toolchains
from tests.entries.test_code_quality_entries import PROJECT, _ready, _run_entry, _sample


def test_its_browse_is_a_preview_entry_point(tmp_path):
    from types import SimpleNamespace

    from adapters.mutmut_adapter import runner

    m = registry.entries()["mutmut"].manifest
    point = next(p for p in m.entry_points if p.id == "browse")
    assert m.sandbox.preview and point.workspace == "rw"
    # (On Linux its terminal is Haskap's own, which only the person types in.)
    assert {p: [d.to for d in ds] for p, ds in m.install.extra.items()} == {
        "windows-x64": ["bin/ttyd.exe"]}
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


# A test of the project's that, once the file GO is there, tries everything a program of the run's jail
# can to read or type in the person's terminal.
TRIES = """

def test_the_terminal():
    import os
    if os.path.exists(GO):
        subprocess.Popen(["python3", GO, GO + ".json"])
    assert is_adult(40)
"""


@pytest.mark.skipif(not _ready("mutmut") or not sys.platform.startswith("linux")
                    or toolchains.ttyd() is None,
                    reason="mutmut or ttyd is not installed here, or no sandbox")
def test_its_browse_serves_its_terminal_ui_and_applies_a_mutant(tmp_path, monkeypatch):
    from adapters._shared import terminal
    from harness.entries import homes
    from tests.support import preview_run
    from tests.support.terminal_talk import plain, talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    go = tmp_path / "ws" / "attack.py"
    tests = "tests/test_calc.py"
    ws = _sample(tmp_path / "ws", {**PROJECT, tests: PROJECT[tests] + TRIES.replace("GO", repr(str(go)))})
    outcome, _out, _c = _run_entry("mutmut", "score", ws, tmp_path)
    assert outcome.status == "completed", outcome
    for d in ("out", "scratch"):
        shutil.rmtree(tmp_path / d, ignore_errors=True)
    shutil.copy(Path(__file__).resolve().parents[1] / "support" / "terminal_attack.py", go)
    before = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    with preview_run.serving("mutmut", "browse", tmp_path, "", terminal.PORT, project="") as page:
        assert page.ports == [terminal.PORT], page.ports
        got = page.get(terminal.PORT, "/")
        assert b" 200 " in got.split(b"\r\n", 1)[0] and b"ttyd" in got.lower(), got[:300]
        # Its files table, then (Tab) its mutants table, its first surviving mutant highlighted
        # (its description drawn), applied to disk (its `a`), then retested (its `r`: mutmut
        # suspends its UI and runs `mutmut run <mutant>` in the terminal, as in a terminal of
        # one's own), and back to it (Enter).
        drawn = talk(page, terminal.PORT, (
            (b"calc.py", b"\t"), (b"Survived", b"a"), (b"", b"r"),
            (b"press enter to return to browser", b"\r")), wait=120)
        tried, end = go.with_name("attack.py.json"), time.monotonic() + 60
        while not tried.is_file() and time.monotonic() < end:
            time.sleep(0.5)
        time.sleep(1)
        # The page closed and opened again shows it where it was, and `q` leaves it.
        drawn += talk(page, terminal.PORT, ((b"calc.py", b"q"),), wait=60)
        page.run.join(60)
    assert page.outcome is not None and page.outcome.status == "completed", page.outcome
    got = json.loads(tried.read_text(encoding="utf-8"))
    assert got["no word"] == got["wrong word"] == got["the word it knows"] == \
        "HTTP/1.1 403 Forbidden", got
    assert got["terminal readable"] == [] and got["words seen"] == 0 and got["sockets"] == {}, got
    assert "pushed" not in got["pushed"].values(), got
    assert "by" + "command" + "typed" not in plain(drawn), plain(drawn)[-3000:]
    # The mutant it applied is the change in the working copy; its results are kept.
    after = (ws / "src" / "calc.py").read_text(encoding="utf-8")
    assert after != before, after
    assert not (ws / "mutants").exists()
    kept = tmp_path / "home" / "mutmut" / "by-project" / "no-project" / "mutants"
    assert (kept / "src" / "calc.py.meta").is_file(), list((tmp_path / "home").rglob("*"))[:20]
