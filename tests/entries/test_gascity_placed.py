# tests/entries/test_gascity_placed.py
# Purpose: What comes back to the project from a Gas City run's own folder (adapters/gascity_adapter/shim/
#   haskap_gascity_placed.py with haskap_gascity_collaborate.py): what Gas City itself puts there never does, for each
#   coding agent's folder, whatever it is called, in the rig and in what a polecat merged; what an agent or the person did
#   beside it, or in the same file, does, and what the project had stays.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.entries.test_gascity_adapter import _shim

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
SHA = "a" * 64
SKILLS = f"gc-home/cache/repos/{SHA}/internal/bootstrap/packs/core/skills"
OVERLAY = f"gc-home/cache/repos/{SHA}/internal/bootstrap/packs/core/overlay/per-provider"
SINKS = (".claude/skills", ".agents/skills", ".gemini/skills", ".opencode/skills", ".some-new-agent/skills")
HOOKS = {"tools": {"shell": {"interactive": False}}, "hooks": {
    "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "gc prime --hook"}]}]}}


def put(at: Path, text: str | dict) -> Path:
    at.parent.mkdir(parents=True, exist_ok=True)
    at.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    return at


def link(at: Path, target) -> Path:
    at.parent.mkdir(parents=True, exist_ok=True)
    at.symlink_to(target)
    return at


# A run of a city on the project ``ws`` made by ``project``: its folder as Gas City leaves it, without Gas City.
class Run:
    def __init__(self, tmp_path: Path, monkeypatch, project) -> None:
        self.s, self.ws, self.work = _shim(), tmp_path / "ws", tmp_path / "scratch" / "gascity"
        self.ws.mkdir()
        self.work.mkdir(parents=True)
        monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))
        monkeypatch.setenv("GC_HOME", str(self.work / "gc-home"))
        for k in ("AUTHOR", "COMMITTER"):
            monkeypatch.setenv(f"GIT_{k}_NAME", "t")
            monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@localhost")
        project(self.ws)
        for name in ("gc-work", "gc-mail"):
            put(self.work / SKILLS / name / "SKILL.md", name)
        put(self.work / OVERLAY / "gemini/.gemini/settings.json", HOOKS)
        put(self.work / OVERLAY / "opencode/.opencode/plugins/gascity.js", "// gas city\n")
        put(self.work / "city/packs/own/skills/plan/SKILL.md", "plan")
        put(self.work / "city/packs/own/mcp/notes.toml", 'name = "notes"\ncommand = "x"\n')
        self.left: list[str] = []
        self.rig, self.bare = self.work / "rig", self.work / "upstream.git"
        self.base = self.s.snapshot(self.ws, self.work / "snapshot", self.bare, self.rig, left=self.left)
        self.placed = self.s._placed().Placed(self.work)
        self.before = self.s.tree_of(self.rig)

    # Gas City's links to its skills in the folder ``at``, where none of that name is.
    def skills(self, at: Path) -> None:
        for name, to in (("core.gc-work", SKILLS + "/gc-work"), ("core.gc-mail", SKILLS + "/gc-mail"),
                         ("own.plan", "city/packs/own/skills/plan")):
            if not os.path.lexists(at / name):
                link(at / name, self.work / to)
        put(at / ".gc-skill-ownership.json", {"own.plan": "x"})

    # The city stops. Returns: what it is said to have changed.
    def ends(self) -> list[str]:
        after = self.s.teardown(self.work / "city", None, rig=self.rig)
        record = {"changed": [], "final": self.base, "base": self.base}
        return sorted(self.s.in_the_rig(self.rig, self.before, after, self.bare, record, self.ws, self.placed))

    # Returns: Each file and link of the project, by its path.
    def project(self) -> dict[str, str]:
        return {p.relative_to(self.ws).as_posix(): os.readlink(p) if p.is_symlink() else p.read_text(encoding="utf-8")
                for p in sorted(self.ws.rglob("*")) if p.is_symlink() or p.is_file()}


@pytest.mark.parametrize("already", [False, True])
def test_gas_citys_skills_do_not_come_back_and_the_persons_do(tmp_path, monkeypatch, already):
    def project(ws: Path) -> None:
        put(ws / ".claude/skills/mine/SKILL.md", "mine")
        put(ws / ".claude/skills/core.gc-mail/SKILL.md", "named alike")

    run = Run(tmp_path, monkeypatch, project)
    for sink in SINKS:
        run.skills(run.rig / sink)
    if already:             # (Gas City may have put them there before, or after, the first look at the rig.)
        run.before = run.s.tree_of(run.rig)
    was = run.project()
    put(run.rig / ".claude/skills/new/SKILL.md", "an agent's")
    link(run.rig / ".claude/skills/core.gc-mine", "mine")
    assert run.ends() == [".claude/skills/core.gc-mine", ".claude/skills/new/SKILL.md"]
    assert run.project() == {**was, ".claude/skills/core.gc-mine": "mine", ".claude/skills/new/SKILL.md": "an agent's"}


def test_the_persons_own_links_stay_as_they_are(tmp_path, monkeypatch):
    far = tmp_path / "far"
    far.mkdir()

    def project(ws: Path) -> None:
        put(ws / "a.txt", "a")
        link(ws / "data", far)
        link(ws / "a", ws / "a.txt")
        link(ws / "beside", "../far")
        link(ws / "nowhere", "/none/there")
        link(ws / ".claude/skills/mine", far)
        link(ws / ".claude/skills/core.gc-work", far)
        link(ws / "gone", far)

    run = Run(tmp_path, monkeypatch, project)
    was = run.project()
    assert run.left == []
    (run.rig / "gone").unlink()
    link(run.rig / "sub/new", run.rig / "a.txt")
    link(run.rig / "other", "/etc/hostname")
    assert run.ends() == ["gone", "other", "sub/new"]
    del was["gone"]
    assert run.project() == {**was, "other": "/etc/hostname", "sub/new": "../a.txt"}


def test_hooks_and_servers_of_gas_citys_are_taken_out_of_the_projects_settings(tmp_path, monkeypatch):
    mine = {"tools": {"mine": 1}, "hooks": {"SessionStart": [
        {"matcher": "", "hooks": [{"type": "command", "command": "mine"}]}]}, "mcpServers": {"own": {"command": "o"}}}

    def project(ws: Path) -> None:
        put(ws / ".gemini/settings.json", mine)
        put(ws / ".mcp.json", {"mcpServers": {"own": {"command": "o"}}})
        put(ws / "with/.gemini/settings.json", mine)

    run = Run(tmp_path, monkeypatch, project)
    was = run.project()
    merged = {**HOOKS, "mcpServers": {"notes": {"command": "x"}}}       # (Its hook of the same matcher replaces theirs.)
    put(run.rig / ".gemini/settings.json", merged)
    put(run.rig / ".mcp.json", {"mcpServers": {"notes": {"command": "x"}}})
    put(run.rig / "opencode.json", {"mcp": {"notes": {"command": ["x"]}}})
    put(run.rig / "new/.gemini/settings.json", json.dumps(HOOKS, indent=2, sort_keys=True))
    put(run.rig / ".opencode/plugins/gascity.js", "// gas city\n")
    put(run.rig / "with/.gemini/settings.json", {**merged, "ui": {"theme": "dark"}})
    put(run.rig / ".opencode/plugins/mine.js", "// an agent's\n")
    put(run.rig / "opencode.jsonc", '{"mcp": {"theirs": {}}} // an agent\'s\n')
    assert run.ends() == [".opencode/plugins/mine.js", "opencode.jsonc", "with/.gemini/settings.json"]
    now = run.project()
    assert json.loads(now.pop("with/.gemini/settings.json")) == {**mine, "ui": {"theme": "dark"}}
    assert {k: now[k] for k in was if k in now} == {k: v for k, v in was.items() if not k.startswith("with/")}


# A polecat commits all that is in its worktree: what Gas City put there is in the change that is merged.
def test_what_gas_city_put_in_a_worktree_is_not_merged_into_the_project(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, lambda ws: put(ws / "a.txt", "a"))
    tree = run.work / "city/.gc/worktrees/work/polecats/gastown.furiosa"
    git = lambda *a: subprocess.run(["git", "-C", str(tree), *a], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(run.rig), "worktree", "add", "-q", "-b", "x", str(tree)], check=True)
    run.skills(tree / ".agents/skills")
    put(tree / ".agents/skills/new/SKILL.md", "an agent's")
    put(tree / "b.txt", "b")
    link(tree / "sub/b", tree / "b.txt")
    git("add", "-A")
    git("commit", "-qm", "work")
    git("push", "-q", "origin", "x:main")
    merges = run.s.Merges(run.bare, run.base, run.ws, run.placed)
    assert merges.bring() and merges.changed == {".agents/skills/new/SKILL.md", "b.txt", "sub/b"}
    assert run.project() == {".agents/skills/new/SKILL.md": "an agent's", "a.txt": "a", "b.txt": "b", "sub/b": "../b.txt"}
    # (At the end, when the worktree is gone: the same.)
    (run.ws / "sub/b").unlink()
    (tree / ".git").unlink()
    got = run.s.write_back(run.bare, run.base, "main", run.ws, run.placed, run.base)
    assert sorted(got) == [".agents/skills/new/SKILL.md", "b.txt", "sub/b"] and run.project()["sub/b"] == "../b.txt"


def test_links_an_earlier_city_left_are_not_in_the_next_and_are_told(tmp_path, monkeypatch):
    from adapters.gascity_adapter import runner

    live = tmp_path / "home/.gc/cache/repos" / SHA / "packs/x/skills/live"
    live.mkdir(parents=True)

    def project(ws: Path) -> None:
        for name in ("core.gc-work", "core.gc-mail"):
            link(ws / ".claude/skills" / name, f"../../../{SKILLS}/{name[5:]}")
        link(ws / ".agents/skills/own.plan", "/x/scratch/gascity/city/packs/own/skills/plan")
        link(ws / ".gemini/skills/x.live", live)
        link(ws / ".claude/skills/mine", "../../../elsewhere/skills/mine")
        link(ws / ".claude/skills/other", f"../../../{SKILLS}/gc-work")

    run = Run(tmp_path, monkeypatch, project)
    was = run.project()
    assert run.left == [".agents/skills/own.plan", ".claude/skills/core.gc-mail", ".claude/skills/core.gc-work",
                        ".gemini/skills/x.live"]
    for sink in SINKS:
        run.skills(run.rig / sink)
    assert (run.rig / ".claude/skills/core.gc-work/SKILL.md").read_text() == "gc-work"
    assert run.ends() == [] and run.project() == was
    ctx = SimpleNamespace(workspace=run.ws)
    said = runner._of_the_files(ctx, {"left_over": [*run.left, "../x", 3]})
    assert "left 3 links" in said and "core.gc-mail" in said and "x.live" not in said
    assert runner._of_the_files(ctx, {}) == runner._of_the_files(ctx, {"left_over": "x"}) == ""


def test_a_repository_within_the_rig_is_named_and_keeps_nothing_else_out(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, lambda ws: put(ws / "a.txt", "a"))
    subprocess.run(["git", "clone", "-q", str(run.bare), str(run.rig / "lib")], check=True)
    put(run.rig / "z.txt", "z")
    assert run.ends() == ["z.txt"] and run.placed.repositories == ["lib"]
