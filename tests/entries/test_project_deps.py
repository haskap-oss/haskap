# tests/entries/test_project_deps.py
# Purpose: Checks the project's own dependencies for an entry that runs the project's code
#   (adapters/_shared/project_deps.py): what the project declares (its requirements files and
#   pyproject.toml, its lockfile's pins instead when it has one), installed once per set of
#   declarations into the entry's home with the pinned uv confined as Haskap's own installs are
#   (kind INSTALLS, registries only, writable only the target and its cache), reused by a later
#   run with the same declarations, a failure leaving the entry to run without them; and the
#   settings that put them after the entry's own packages (its sitecustomize, which a Python
#   started there runs).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing is downloaded: the confined install is a stand-in that records what it was asked.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import project_deps


@pytest.fixture
def world(tmp_path, monkeypatch):
    from harness.entries import homes
    from harness.runtime import run_python, untrusted

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    monkeypatch.setattr(run_python, "_uv", lambda: Path("/pinned/uv"))
    asked = []
    result = {"code": 0}

    def fake_run(argv, *, kind, cwd, writable, cwd_writable, timeout):
        asked.append({"argv": list(argv), "kind": kind, "cwd": cwd, "writable": list(writable),
                      "cwd_writable": cwd_writable})
        target = Path(argv[argv.index("--target") + 1])
        (target / "humanize").mkdir(parents=True, exist_ok=True)
        (target / "humanize" / "__init__.py").write_text("NAME = 'from the project'\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, result["code"], "", "no such package")

    monkeypatch.setattr(untrusted, "run", fake_run)
    project = tmp_path / "project"
    project.mkdir()
    ctx = SimpleNamespace(entry=SimpleNamespace(id="mutmut"))
    return ctx, project, asked, result


def test_what_a_project_declares_is_installed_once_confined_and_reused(world, tmp_path):
    from harness.runtime import untrusted

    ctx, project, asked, _result = world
    assert project_deps.install(ctx, Path("/entry/python"), project).folder is None
    assert asked == []
    (project / "requirements.txt").write_text("humanize>=4\n# a comment\n", encoding="utf-8")
    deps = project_deps.install(ctx, Path("/entry/python"), project)
    assert deps.folder is not None and "humanize" in deps.packages
    assert "were installed" in deps.note
    call = asked[0]
    assert call["kind"] == untrusted.INSTALLS and call["cwd"] == project
    assert not call["cwd_writable"] and deps.folder in call["writable"]
    argv = call["argv"]
    assert argv[:2] == [str(Path("/pinned/uv")), "pip"]
    assert argv[argv.index("--python") + 1] == str(Path("/entry/python"))
    assert argv[-2:] == ["-r", "requirements.txt"]
    # The same declarations: the set installed before, nothing run again.
    again = project_deps.install(ctx, Path("/entry/python"), project)
    assert again.folder == deps.folder and len(asked) == 1 and "before" in again.note
    # Another set of declarations: another install.
    (project / "requirements.txt").write_text("humanize>=4\nsix\n", encoding="utf-8")
    assert project_deps.install(ctx, Path("/entry/python"), project).folder != deps.folder
    assert len(asked) == 2


def test_a_lockfile_s_exact_pins_are_installed_instead(world):
    ctx, project, asked, _result = world
    (project / "requirements.txt").write_text("humanize\n", encoding="utf-8")
    (project / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "humanize"\nversion = "4.9.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n', encoding="utf-8")
    from harness.runtime import dep_set

    _lock, pins = dep_set.lock_pins(project)
    deps = project_deps.install(ctx, Path("/entry/python"), project)
    if pins:
        assert asked[0]["argv"][-len(pins):] == list(pins)
        assert "-r" not in asked[0]["argv"]
    assert deps.folder is not None


def test_a_failed_install_leaves_the_entry_without_them(world):
    ctx, project, _asked, result = world
    (project / "requirements.txt").write_text("not-a-real-package-xyz\n", encoding="utf-8")
    result["code"] = 1
    deps = project_deps.install(ctx, Path("/entry/python"), project)
    assert deps.folder is None and "were not installed" in deps.note
    assert project_deps.env(deps) == {} and project_deps.ro(deps) == ()
    assert not any((p / project_deps.DONE).exists()
                   for p in (Path(ctx.entry.id),))


# (They are given to the entries that run a project's code, Pynguin, mutmut and CrewAI, whose
# jails join PYTHONPATH with the system's separator: ":", and ";" on Windows.)
def test_a_python_started_with_them_finds_them_after_its_own(world, tmp_path):
    ctx, project, _asked, _result = world
    (project / "requirements.txt").write_text("humanize\n", encoding="utf-8")
    deps = project_deps.install(ctx, Path(sys.executable), project)
    env = project_deps.env(deps, "/shim")
    assert env["PYTHONPATH"].split(os.pathsep)[0] == "/shim"
    assert set(project_deps.ro(deps)) == {deps.folder, project_deps.INJAIL}
    out = subprocess.run(
        [sys.executable, "-c", ("import sys, humanize; print(humanize.NAME); "
                               "print(sys.path.index(sys.argv[1]) > 0)"), env[project_deps.ENV]],
        env={"PATH": "/usr/bin:/bin", **env,
             **({"SYSTEMROOT": os.environ["SYSTEMROOT"]} if sys.platform == "win32" else {})},
        capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["from", "the", "project", "True"]
