# tests/entries/test_rendered_skills_paths.py
# Purpose: What a program in an orchestrator's jail sends Haskap's skill service (harness.entries.
#   rendered_skills) names no place outside what it may write: each file path of a skill that is
#   not a plain one inside it is refused before anything is written, in the offered folder or
#   anywhere else; a skills folder that is absolute, climbs, or is reached through a link out of
#   the run's folders is not read, while a link that stays inside them works; a folder swapped
#   for a link while it is read is not followed; and a call with sound skills is given its copy
#   for Claude Code and for Codex as before.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import pytest

from harness.entries import rendered_skills
from harness.runtime import anchored

SKILL = "---\nname: edit\ndescription: Edit it.\n---\nEdit program.py.\n"
linux_only = pytest.mark.skipif(sys.platform == "win32", reason="makes symbolic links")


# Returns: A service whose entry may write tmp_path/work (its calls run in work/call), offering its
#   checked copies in tmp_path/offered; an outside folder with a skill of its own is beside them.
def _service(tmp_path: Path) -> rendered_skills.SkillService:
    (tmp_path / "work" / "call").mkdir(parents=True)
    (tmp_path / "offered").mkdir()
    _skill(tmp_path / "outside" / "skills")
    return rendered_skills.SkillService(tmp_path / "s.sock", roots=(tmp_path / "work",),
                                        offered=tmp_path / "offered", record=None)


def _skill(folder: Path, name: str = "edit") -> None:
    (folder / name / "scripts").mkdir(parents=True)
    (folder / name / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (folder / name / "scripts" / "run.py").write_text("print()\n", encoding="utf-8")


def _ask(svc: rendered_skills.SkillService, **req) -> dict:
    return svc.decide(json.dumps(req).encode())


# Returns: Every path below ``folder``, by its path there.
def _held(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*"))


def _sent(files: dict[str, str], name: str = "edit") -> dict:
    return {name: {rel: base64.b64encode(text.encode()).decode() for rel, text in files.items()}}


@pytest.mark.parametrize("path", [
    "", "/", "{outside}/made.txt", "//{outside}/made.txt", "..", "../made.txt", "a/../../made.txt",
    "a/..", ".", "./made.txt", "a/./made.txt", "a//made.txt", "a/", "C:/made.txt", "C:made.txt",
    "C:\\made.txt", "..\\made.txt", "a\\made.txt", "a\0b"])
def test_a_file_path_that_is_not_inside_its_skill_is_refused_before_anything_is_written(
        tmp_path, path):
    svc = _service(tmp_path)
    before = _held(tmp_path)
    path = path.replace("{outside}", str(tmp_path / "outside"))
    # Beside a sound skill, before and after it: none of the call's skills is written.
    skills = {**_sent({"SKILL.md": SKILL}, "a"), **_sent({"SKILL.md": SKILL, path: "x"}, "b"),
              **_sent({"SKILL.md": SKILL}, "c")}
    got = _ask(svc, cwd="/workspace", skills=skills)
    assert "names a file outside itself" in got["refused"] and "plugin" not in got
    assert _held(tmp_path) == before
    # The copy's own writing refuses it too, whoever calls it.
    with pytest.raises(rendered_skills.Refused, match="outside itself"):
        rendered_skills.write_plugin(tmp_path / "offered" / "x", {"b": {path: b"x"}})
    assert _held(tmp_path) == before
    # On a machine, whose client writes what Haskap approves, it is not approved.
    remote = rendered_skills.SkillService(tmp_path / "r.sock", roots=(), offered=None, record=None)
    assert "outside itself" in _ask(remote, cwd="/x", skills=skills)["refused"]


@pytest.mark.parametrize("name", ["edit\n", "../edit", "/edit", "", ".", "a/b"])
def test_a_skill_name_that_is_not_plain_is_refused(tmp_path, name):
    svc = _service(tmp_path)
    before = _held(tmp_path)
    got = _ask(svc, cwd="/workspace", skills=_sent({"SKILL.md": SKILL}, name))
    assert "is not a plain name" in got["refused"] and _held(tmp_path) == before


@pytest.mark.parametrize("folder", ["{outside}/skills", "../../outside/skills", "..",
                                    "a/../../../outside/skills", "skills\0"])
def test_a_skills_folder_that_is_absolute_or_climbs_is_not_read(tmp_path, folder):
    svc = _service(tmp_path)
    got = _ask(svc, cwd=str(tmp_path / "work" / "call"),
               folder=folder.replace("{outside}", str(tmp_path / "outside")))
    assert "is not one below the call's folder" in got["refused"]
    assert _held(tmp_path / "offered") == []


@linux_only
def test_a_link_out_of_the_runs_folders_is_refused_and_one_inside_them_works(tmp_path):
    svc = _service(tmp_path)
    call = tmp_path / "work" / "call"
    ask = {"cwd": str(call), "folder": ".claude/skills"}
    (call / ".claude").symlink_to(tmp_path / "outside")
    assert "is outside what the entry may write" in _ask(svc, **ask)["refused"]
    assert _held(tmp_path / "offered") == []
    # (Also where nothing is there: what exists outside is not said.)
    assert "is outside what" in _ask(svc, cwd=str(call), folder=".claude/none")["refused"]
    # The project's own .claude elsewhere in the run's folders.
    (call / ".claude").unlink()
    _skill(tmp_path / "work" / "project" / "skills")
    (call / ".claude").symlink_to(Path("..", "project"))
    got = _ask(svc, **ask)
    assert got["skills"] == ["edit"]
    assert (Path(got["plugin"]) / "skills" / "edit" / "SKILL.md").read_text(
        encoding="utf-8") == SKILL


# A folder of the way, a skill's folder, or a file of it that becomes a link just before it is
# opened: refused, nothing of what it leads to is offered.
@linux_only
@pytest.mark.parametrize("swapped", [".claude", ".claude/skills", ".claude/skills/edit",
                                     ".claude/skills/edit/scripts",
                                     ".claude/skills/edit/SKILL.md"])
def test_a_folder_swapped_for_a_link_while_it_is_read_is_not_followed(
        tmp_path, monkeypatch, swapped):
    svc = _service(tmp_path)
    call = tmp_path / "work" / "call"
    _skill(call / ".claude" / "skills")
    (tmp_path / "outside" / "skills" / "edit" / "SKILL.md").write_text(
        SKILL + "secret\n", encoding="utf-8")
    to = {".claude": "outside", ".claude/skills": "outside/skills",
          ".claude/skills/edit": "outside/skills/edit",
          ".claude/skills/edit/scripts": "outside/skills/edit/scripts",
          ".claude/skills/edit/SKILL.md": "outside/skills/edit/SKILL.md"}[swapped]
    last = swapped.rsplit("/", 1)[-1]

    def swap(opened):
        def then(fd, name, *more, **kw):
            if name == last and not (call / swapped).is_symlink():
                (call / swapped).rename(call / "aside")
                (call / swapped).symlink_to(tmp_path / to)
            return opened(fd, name, *more, **kw)
        return then

    monkeypatch.setattr(anchored, "descend", swap(anchored.descend))
    monkeypatch.setattr(anchored, "read_at", swap(anchored.read_at))
    got = _ask(svc, cwd=str(call), folder=".claude/skills")
    assert (call / swapped).is_symlink()
    assert "changed while it was read" in got["refused"]
    assert _held(tmp_path / "offered") == []


@pytest.mark.parametrize("folder", [".claude/skills", ".codex/skills", ".pi/agent/skills"])
def test_a_call_with_sound_skills_is_given_its_copy(tmp_path, folder):
    svc = _service(tmp_path)
    call = tmp_path / "work" / "call"
    assert _ask(svc, cwd=str(call), folder=folder)["skills"] == []
    _skill(call / folder)
    _skill(call / folder, "write")
    got = _ask(svc, cwd=str(call), folder=folder)
    want = {f"{name}/{rel}" for name in ("edit", "write") for rel in ("SKILL.md", "scripts/run.py")}
    for top in (Path(got["plugin"]) / "skills", Path(got["codex_home"]) / ".agents" / "skills"):
        files = {p.relative_to(top).as_posix(): p.read_bytes() for p in top.rglob("*")
                 if p.is_file()}
        assert set(files) == want and files["edit/SKILL.md"] == SKILL.encode()
    assert got["call"] == 2 and got["skills"] == ["edit", "write"]
    if sys.platform == "linux":
        # Every descriptor it read through is closed.
        open_before = len(os.listdir("/proc/self/fd"))
        _ask(svc, cwd=str(call), folder=folder)
        assert len(os.listdir("/proc/self/fd")) == open_before
