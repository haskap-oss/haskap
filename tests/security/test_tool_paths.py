# tests/security/test_tool_paths.py
# Purpose: Checks that Haskap's own tools take a path inside the agent's working copy given relative to it or absolute, and refuse every path that leaves it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A runtime can tell the model its working copy's absolute path, so the model names files by
# it. The developer tools (run_tests, code_search, git_history), the Documents tools, the CAD
# source and export folder, the archive tool and a helper's scope take such a path as the
# relative one (harness.runtime.tool_paths.in_copy). A path outside the copy, through "..", or
# through a link that leads out is refused, and the refusal says what is accepted.

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from harness.agents import dev_tools
from harness.agents import document_tools as dt
from harness.agents.dev_tools import Place
from harness.runtime import confine
from harness.runtime.tool_paths import in_copy

needs_landlock = pytest.mark.skipif(confine.abi() < 6, reason="Landlock ABI below 6 here")
PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q"
TESTS = "def test_ok():\n    assert True\n\n\ndef test_bad():\n    assert False\n"


# Returns: (working copy, a file outside it) in tmp_path: the copy holds tests/test_calc.py,
#   src/app.py, a link out (out -> tmp_path/outside) and a link in (alias -> src); the copy is
#   also reachable through tmp_path/via (a link to it).
def _copy(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    (ws / "tests").mkdir(parents=True)
    (ws / "src").mkdir()
    (ws / "tests" / "test_calc.py").write_text(TESTS)
    (ws / "src" / "app.py").write_text("def compute():\n    return 3\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "test_secret.py").write_text("SECRET = 'hunter2'\ndef test_x():\n    pass\n")
    (ws / "out").symlink_to(outside)
    (ws / "alias").symlink_to(ws / "src")
    (tmp_path / "via").symlink_to(ws)
    return ws, outside


# The paths that leave the copy, each in the forms a model can give them.
def _escapes(ws: Path, outside: Path) -> list[str]:
    return [str(outside / "test_secret.py"), "../outside/test_secret.py",
            f"{ws}/../outside/test_secret.py", "tests/../../outside/test_secret.py",
            "out/test_secret.py", f"{ws}/out/test_secret.py", "out", "/etc/passwd"]


# One rule: relative and absolute paths inside the copy (also through the copy's own name as a
# link, and through a link that stays inside) give the same relative path; every escape is
# refused with a sentence that says what is accepted.
def test_in_copy_accepts_inside_and_refuses_every_escape(tmp_path):
    ws, outside = _copy(tmp_path)
    for raw in ("tests/test_calc.py", f"{ws}/tests/test_calc.py", f"{tmp_path}/via/tests/test_calc.py",
                "./tests//test_calc.py", f"{ws}/src/../tests/test_calc.py"):
        assert in_copy(ws, raw) == "tests/test_calc.py", raw
    assert in_copy(ws, f"{ws}/alias/app.py") == "alias/app.py"
    assert in_copy(ws, str(ws)) == "" and in_copy(ws, f"{ws}/") == "" and in_copy(ws, "") == ""
    for raw in _escapes(ws, outside) + [f"{ws}-other/x.py", "tests/\0x"]:
        got = in_copy(ws, raw)
        assert got.startswith("!") and "outside your working copy" in got, raw
        assert "e.g. tests/test_x.py" in got and f"absolute under {ws}" in got, got


# The developer tools: an absolute test id, search folder and history path inside the copy work
# as the relative ones do; every escape is refused before anything runs, saying what to give.
@needs_landlock
def test_dev_tools_take_absolute_paths_inside_the_copy_and_refuse_escapes(tmp_path):
    ws, outside = _copy(tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    place = Place(ws, writable=[ws], scratch=scratch, command=PYTEST)

    res = dev_tools.run_tests(place, tests=[f"{ws}/tests/test_calc.py::test_ok"])
    assert res["state"] == "passed" and res["counts"]["passed"] == 1, res
    assert sum(res["counts"].values()) == 1
    got = dev_tools.search_code(place, "compute", path=f"{ws}/src")
    assert [(m["file"], m["line"]) for m in got["matches"]] == [("src/app.py", 1)], got

    for raw in _escapes(ws, outside):
        res = dev_tools.run_tests(place, tests=[raw])
        assert res["state"] == "refused" and "inside your working copy" in res["error"], raw
        assert "e.g. tests/test_x.py" in dev_tools.tests_text(res)
        got = dev_tools.search_code(place, "hunter2", path=raw)
        assert "inside your working copy" in got.get("error", ""), (raw, got)
    assert "starts with" in dev_tools.run_tests(place, tests=["-x"])["error"]


# git_history reads an absolute path inside the copy as the relative one, and refuses escapes.
def test_git_history_takes_an_absolute_path_inside_the_copy(tmp_path):
    ws, outside = _copy(tmp_path)
    env = {**os.environ, "GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": "a@x.test",
           "GIT_COMMITTER_NAME": "A", "GIT_COMMITTER_EMAIL": "a@x.test"}
    for args in (("init", "-q", "-b", "main"), ("add", "src"), ("commit", "-qm", "add app"),
                 ("add", "tests"), ("commit", "-qm", "add tests")):
        subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True, env=env)
    place = Place(ws, writable=[], scratch=tmp_path / "scratch")
    text, bad = dev_tools.git_history(place, "log", path=f"{ws}/src/app.py")
    assert not bad and "add app" in text and "add tests" not in text, text
    for raw in _escapes(ws, outside):
        text, bad = dev_tools.git_history(place, "log", path=raw)
        assert bad and "inside your working copy" in text, (raw, text)


# The Documents tools read a file named by its absolute path inside the copy and write a chart
# there; an escape is refused with what to give instead.
def test_document_and_chart_paths_take_absolute_paths_inside_the_copy(tmp_path):
    ws, outside = _copy(tmp_path)
    (ws / "data.csv").write_text("a\n1\n")
    place = dt._Place(str(ws), str(tmp_path / "scratch"), True)
    assert place.file(f"{ws}/data.csv") == ws / "data.csv"
    assert dt.chart_target(ws, f"{ws}/charts/a.png") == ws / "charts" / "a.png"
    (outside / "data.csv").write_text("hunter2\n")
    for raw in _escapes(ws, outside) + [str(outside / "data.csv"), "out/data.csv"]:
        got = place.file(raw)
        assert isinstance(got, str) and "inside your working copy" in got, (raw, got)
    for raw in (str(outside / "a.png"), f"{ws}/../outside/a.png", f"{ws}/out/a.png"):
        got = dt.chart_target(ws, raw)
        assert isinstance(got, str) and got.startswith("!"), (raw, got)


# The CAD source and the archive tool take an absolute path inside the copy; escapes are
# refused before anything runs.
def test_cad_source_and_archive_take_absolute_paths_inside_the_copy(tmp_path):
    from harness.agents import cad_tools as ct
    from harness.runtime import archive_inspect

    ws, outside = _copy(tmp_path)
    (ws / "cad").mkdir()
    (ws / "cad" / "model.py").write_text("PARTS = []\n")
    (outside / "model.py").write_text("PARTS = []\n")
    (ws / "in.zip").write_bytes(b"PK\x05\x06" + b"\0" * 18)
    place = ct._Place(str(ws), str(tmp_path / "scratch"), True)
    assert place.source(f"{ws}/cad/model.py") == "cad/model.py"
    assert archive_inspect.resolve_archive(f"{ws}/in.zip", ws) == ws / "in.zip"
    for raw in (str(outside / "model.py"), f"{ws}/../outside/model.py", "out/model.py",
                "../outside/model.py"):
        got = place.source(raw)
        assert got.startswith("!") and "inside your working copy" in got, (raw, got)
        with pytest.raises(archive_inspect.ArchiveRefused, match="inside your working copy"):
            archive_inspect.resolve_archive(raw.replace("model.py", "in.zip"), ws)
    export = ct.CadExportExecutor(place)
    for folder in (str(outside), f"{ws}/out", "../outside"):
        obs = export(ct.HaskapCadExportAction(folder=folder))
        assert obs.is_error and "inside your working copy" in obs.content[0].text, folder
    assert sorted(p.name for p in outside.iterdir()) == ["model.py", "test_secret.py"]


# A builder's helper scope named by absolute paths inside the copy is kept as relative paths.
def test_a_helper_scope_takes_absolute_paths_inside_the_copy(tmp_path):
    from harness.delegation import handoff

    ws, _ = _copy(tmp_path)
    assert handoff.clean_scope([f"{ws}/src", f"{ws}/tests/*.py", "docs/"], str(ws)) == [
        "src", "tests/*.py", "docs/"]
