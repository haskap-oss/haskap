# tests/entries/test_gascity_placed.py
# Purpose: What comes back to the project from a Gas City run's own folder (adapters/gascity_adapter/shim/
#   haskap_gascity_placed.py with haskap_gascity_collaborate.py): what Gas City itself puts there never does, for each
#   coding agent's folder, whatever it is called, in the rig and in what a polecat merged; what an agent or the person did
#   beside it, or in the same file, does, and what the project had stays.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import socket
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

    # The Refinery merges the files ``now`` ({path: text, None for one that goes}), which come into the project.
    def merges(self, merges, now: dict[str, str | None]) -> None:
        for path, text in now.items():
            if text is None:
                (self.rig / path).unlink()
            else:
                put(self.rig / path, text)
        for words in (("add", "-A", "-f", "--", *now), ("commit", "-qm", "w"), ("push", "-q", "origin", "HEAD:main")):
            subprocess.run(["git", "-C", str(self.rig), *words], check=True, capture_output=True)
        assert merges.bring()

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
    for place in ("new", "with"):       # (Agents that open in a folder of the project's.)
        put(run.rig / place / ".gemini/skills/.gc-skill-ownership.json", {"targets": {}})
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
    got = run.s.write_back(run.bare, run.base, "main", run.ws, run.s._placed().Placed(run.work), run.base)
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


# A skill of the person's own city is theirs, whatever their city's list of links says; a city of the run's does not get the list.
def test_the_skills_of_the_persons_own_city_stay(tmp_path, monkeypatch):
    far = "/home/person/mycity/packs/foo/skills/foo"
    def project(ws: Path) -> None:
        for name in ("foo", "bar"):
            link(ws / ".claude/skills" / name, far)
        put(ws / ".claude/skills/.gc-skill-ownership.json", {"targets": {"foo": far, "bar": far}})

    run = Run(tmp_path, monkeypatch, project)
    was = run.project()
    assert not (run.rig / ".claude/skills/.gc-skill-ownership.json").exists() and run.left == []
    run.skills(run.rig / ".claude/skills")
    (run.rig / ".claude/skills/bar").unlink()       # (Then it is an agent that took this one out.)
    assert run.ends() == [".claude/skills/bar"]
    del was[".claude/skills/bar"]
    assert run.project() == was


# Gas City's state, and its beads', is neither given to a city nor comes back; the person's formulas for bd are given.
def test_the_state_of_gas_city_does_not_come_back_and_the_persons_stays(tmp_path, monkeypatch):
    def project(ws: Path) -> None:
        put(ws / ".gc/mcp-managed/claude.json", "mine")
        put(ws / ".beads/config.yaml", "issue-prefix: w\n")
        put(ws / ".beads/formulas/mine.formula.toml", "mine")
        put(ws / "sub/.gc/mcp-managed/claude.json", "mine")
        put(ws / "testdata/.gc/settings.json", "{}")

    run = Run(tmp_path, monkeypatch, project)
    was = run.project()
    assert sorted(p.relative_to(run.rig).as_posix() for p in run.rig.rglob("*") if p.is_file() and ".git" not in p.parts) == [
        ".beads/formulas/mine.formula.toml", "testdata/.gc/settings.json"]
    for place in ("", "sub/"):
        put(run.rig / place / ".claude/skills/.gc-skill-ownership.json", {"targets": {}})
        for name in ("settings.json", "mcp-managed/claude.json", "mcp-adopted/claude/1.json", "tmp/skill-catalog-x.b64"):
            put(run.rig / place / ".gc" / name, "gas city's")
    put(run.rig / ".beads/redirect", "/x/rig/.beads")
    put(run.rig / "testdata/.gc/settings.json", "an agent's")
    assert run.ends() == ["testdata/.gc/settings.json"]
    assert run.project() == {**was, "testdata/.gc/settings.json": "an agent's"}


# Of a .gitignore Gas City wrote in, an agent's lines come back and nothing else, with what Gas City took out of it.
@pytest.mark.parametrize(("mine", "now", "then"), [
    ("node_modules/\n", "node_modules/\n\n# Gas City\n.beads/*\n!.beads/identity.toml\n\n# Gas City\n.mcp.json\nopencode.json\n", None),
    ("a\n.beads/\nb", "a\nb\n\n# Gas City\n.beads/*\n!.beads/identity.toml\ndist/\n\n# Gas City\n.mcp.json\n", "a\n.beads/\nb\ndist/\n"),
    ("a\n.beads/\nb", "a\nb\n\n# Gas City\n.beads/*\n!.beads/identity.toml\n", None),
    ("a\n\n", "a\n\n# Gas City\n.mcp.json\n", None),
    (None, "# Gas City\n.beads/*\n!.beads/identity.toml\n", None),
    (None, "# Gas City\n.beads/*\n!.beads/identity.toml\n*.log\n", "*.log\n"),
    ("a\n\n# Gas City\n.mcp.json\nb\n", "a\n\n# Gas City\n.mcp.json\n", "a\n\n# Gas City\n.mcp.json\n"),
])
@pytest.mark.parametrize("merged", [False, True])
def test_only_an_agents_lines_of_a_gitignore_come_back(tmp_path, monkeypatch, mine, now, then, merged):
    run = Run(tmp_path, monkeypatch, lambda ws: put(ws / ".gitignore", mine) if mine else put(ws / "a", "a"))
    put(run.rig / ".gitignore", now)
    if merged:
        for words in (("add", "-A"), ("commit", "-qm", "w"), ("push", "-q", "origin", "HEAD:main")):
            subprocess.run(["git", "-C", str(run.rig), *words], check=True, capture_output=True)
        merges = run.s.Merges(run.bare, run.base, run.ws, run.placed)
        assert merges.bring()
    got = sorted(merges.changed) if merged else run.ends()
    assert got == ([".gitignore"] if then else []) and run.project().get(".gitignore") == (then or mine)


# What an agent wrote in a file that Gas City's lines in the rig's .gitignore hide comes back, unless the project's own hide it.
def test_a_file_gas_city_has_git_ignore_comes_back(tmp_path, monkeypatch):
    def project(ws: Path) -> None:
        put(ws / ".gitignore", ".mcp.json\n")
        put(ws / ".mcp.json", "mine, and git's to ignore")

    run = Run(tmp_path, monkeypatch, project)
    put(run.rig / ".gitignore", ".mcp.json\n\n# Gas City\nopencode.json\nmimocode.json\n")
    put(run.rig / "opencode.json", {"mcp": {"notes": {"command": ["x"]}}, "theme": "an agent's"})
    put(run.rig / "mimocode.json", {"mcp": {"notes": {"command": ["x"]}}})
    put(run.rig / ".mcp.json", {"mcpServers": {"notes": {"command": "x"}}})
    # (So do its worktrees' lines in the rig's own exclude file, for what is an agent's.)
    with (run.rig / ".git/info/exclude").open("a") as f:
        f.write(".claude/\n.opencode/\n__pycache__/\n")
    put(run.rig / ".claude/skills/new/SKILL.md", "an agent's")
    put(run.rig / "sub/.claude/more.md", "an agent's")
    put(run.rig / "sub/__pycache__/x.pyc", "x")
    run.skills(run.rig / ".claude/skills")
    put(run.rig / ".opencode/plugins/gascity.js", "// gas city\n")
    assert run.ends() == [".claude/skills/new/SKILL.md", "opencode.json", "sub/.claude/more.md"] and run.project()[".mcp.json"] == "mine, and git's to ignore"
    assert json.loads((run.ws / "opencode.json").read_text()) == {"theme": "an agent's"}


# A file is Gas City's only at the very place it puts it: a pack of the project's that was moved comes back whole, and a file
# that is gone is gone, though an overlay has one alike.
def test_files_like_gas_citys_elsewhere_are_the_projects(tmp_path, monkeypatch):
    def project(ws: Path) -> None:
        put(ws / "ops/overlay/.opencode/plugins/gascity.js", "// gas city\n")
        put(ws / "ops/pack.toml", "x")
        put(ws / ".opencode/plugins/gascity.js", "// gas city\n")
        put(ws / "folder", "a file")
        link(ws / "file", "folder")
        put(ws / "other/a", "a")

    run = Run(tmp_path, monkeypatch, project)
    (run.rig / "ops").rename(run.rig / "tools")
    (run.rig / ".opencode/plugins/gascity.js").unlink()
    (run.rig / "folder").unlink()
    put(run.rig / "folder/b", "b")
    (run.rig / "file").unlink()
    put(run.rig / "file", "now a file")
    (run.rig / "other/a").unlink()
    (run.rig / "other").rmdir()
    link(run.rig / "other", "tools")
    run.ends()
    assert run.project() == {"tools/overlay/.opencode/plugins/gascity.js": "// gas city\n", "tools/pack.toml": "x",
                             "folder/b": "b", "file": "now a file", "other": "tools"}


# What the city alone had is not what the project has by that name and git ignores there.
def test_a_file_that_git_ignores_in_the_project_is_not_deleted(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, lambda ws: (put(ws / ".gitignore", "kept.txt\n"), put(ws / "kept.txt", "mine")))
    put(run.rig / "kept.txt", "the city's")
    subprocess.run(["git", "-C", str(run.rig), "add", "-f", "kept.txt"], check=True)
    subprocess.run(["git", "-C", str(run.rig), "commit", "-qm", "x"], check=True)
    run.before = run.s.tree_of(run.rig)
    (run.rig / "kept.txt").unlink()
    assert run.ends() == [] and run.project()["kept.txt"] == "mine"


def test_many_files_take_few_programs(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, lambda ws: [put(ws / f"d{i % 20}/f{i}", str(i)) for i in range(400)])
    (run.rig / "d0").rename(run.rig / "n0")
    for i in range(300):
        put(run.rig / f"m/f{i}", str(i))
    started, real = [], subprocess.Popen

    class Counted(real):
        def __init__(self, *args, **how) -> None:
            started.append(args)
            super().__init__(*args, **how)

    monkeypatch.setattr(subprocess, "Popen", Counted)
    got = run.ends()
    assert len(got) == 340 and len(started) < 20, len(started)


# What an agent made in its worktree where git does not show it, and in Gas City's folder, is kept and named; not what Gas City
# put there, what the agent took away again, what the project hides itself, what Haskap covers, nor what the project got.
def test_what_git_hides_in_a_worktree_is_kept_and_named(tmp_path, monkeypatch):
    from adapters.gascity_adapter import runner

    def project(ws: Path) -> None:
        put(ws / ".gitignore", "*.log\n")
        put(ws / ".gc/mine", "mine")

    run = Run(tmp_path, monkeypatch, project)
    trees, out = run.work / "city/.gc/worktrees/work", tmp_path / "out"
    tree = trees / "polecats/gastown.furiosa"
    subprocess.run(["git", "-C", str(run.rig), "worktree", "add", "-q", "-b", "x", str(tree)], check=True)
    with (run.rig / ".git/info/exclude").open("a") as f:
        f.write(".claude/\n.opencode/\n.codex/\n.github/hooks/\n")
    hidden = run.s._hidden().Hidden(trees, run.rig, run.placed, [".codex"], out)
    run.skills(tree / ".claude/skills")
    put(tree / ".opencode/plugins/gascity.js", "// gas city\n")
    put(tree / ".gc/settings.json", "gas city's")
    for path in (".claude/skills/new/SKILL.md", ".claude/gone.md", ".claude/x.log", ".codex/config.toml", "sub/.claude/got.md",
                 ".github/hooks/mine.json"):
        put(tree / path, "an agent's")
    link(tree / ".claude/commands", "skills/new")
    subprocess.run(["git", "init", "-q", str(tree / ".opencode/own")], check=True)
    put(tree / ".opencode/own/of.ts", "an agent's")
    os.mkfifo(tree / ".opencode/own/pipe")          # (Nobody waits for one that writes into it.)
    put(tree / "a.txt", "a")
    put(run.rig / ".gc/tmp/skill-catalog-x.b64", "gas city's")
    put(run.rig / ".gc/noted.md", "an agent's")
    hidden.look()
    (tree / ".claude/gone.md").unlink()
    put(tree / ".claude/skills/new/SKILL.md", "an agent's, changed")
    put(tree / ".gc/merged.md", "an agent's")
    for words in (("add", "-A"), ("commit", "-qm", "w"), ("push", "-q", "origin", "HEAD:main")):
        subprocess.run(["git", "-C", str(tree), *words], check=True, capture_output=True)
    hidden.look()
    subprocess.run(["git", "-C", str(run.rig), "worktree", "remove", "--force", str(tree)], check=True)
    hidden.look()
    # A later agent of the same name.
    subprocess.run(["git", "-C", str(run.rig), "worktree", "add", "-q", "-b", "y", str(tree)], check=True)
    hidden.look()
    put(tree / ".claude/two.md", "the second's")
    hidden.look()
    merges = run.s.Merges(run.bare, run.base, run.ws, run.placed)
    assert merges.bring() and merges.changed == {"a.txt"}
    put(run.ws / "sub/.claude/got.md", "an agent's")
    names = ["merged/.gc/merged.md", "polecats/gastown.furiosa/.claude/commands", "polecats/gastown.furiosa/.claude/skills/new/SKILL.md",
             "polecats/gastown.furiosa/.github/hooks/mine.json", "polecats/gastown.furiosa/.opencode/own/of.ts",
             "polecats/gastown.furiosa-2/.claude/two.md", "rig/.gc/noted.md"]
    assert hidden.ended(run.ws) == names
    kept = out / "left-by-agents"
    assert sorted(p.relative_to(kept).as_posix() for p in kept.rglob("*") if (p.is_symlink() or p.is_file()) and ".git" not in p.parts) == sorted(names)
    assert (kept / names[2]).read_text() == "an agent's, changed" and os.readlink(kept / names[1]) == "skills/new"
    said = runner._of_the_files(SimpleNamespace(workspace=run.ws), {"hidden": names})
    assert "The city was not given your project's .gc folder" in said and "rig/.gc/noted.md. They are in the folder" in said


# A file of MCP servers that Gas City itself deleted, as the pack has none any more, stays in the project, and so does a skill
# as an older Gas City wrote it; one that an agent deleted goes.
@pytest.mark.parametrize("its_own", [True, False])
def test_what_gas_city_itself_deletes_stays(tmp_path, monkeypatch, its_own):
    stub = "---\nname: gc-work\ndescription: Finding — beads\n---\n!`gc skills work`\n"

    def project(ws: Path) -> None:
        put(ws / ".mcp.json", {"mcpServers": {"own": {"command": "o"}}})
        put(ws / ".gemini/settings.json", {"theme": "x", "mcpServers": {"own": {"command": "o"}}})
        put(ws / ".claude/skills/gc-work/SKILL.md", stub if its_own else "mine")

    run = Run(tmp_path, monkeypatch, project)
    was = run.project()
    hidden = run.s._hidden().Hidden(run.work / "none", run.rig, run.placed, [], tmp_path / "out")
    if its_own:
        for name in ("claude", "gemini"):
            put(run.rig / ".gc/mcp-adopted" / name / "20270101T000000Z.json", "{}")
    (run.rig / ".mcp.json").unlink()
    (run.rig / ".claude/skills/gc-work/SKILL.md").unlink()
    put(run.rig / ".gemini/settings.json", {"theme": "x"})
    hidden.look()
    changed = run.ends()
    assert changed == ([] if its_own else [".claude/skills/gc-work/SKILL.md", ".gemini/settings.json", ".mcp.json"])
    assert run.project() == (was if its_own else {".gemini/settings.json": json.dumps({"theme": "x"})})


# What a second merge takes back of a first is no longer in the project, also in a file Gas City wrote in.
def test_what_a_later_merge_takes_back_goes(tmp_path, monkeypatch):
    def project(ws: Path) -> None:
        put(ws / ".gitignore", "a\n")
        put(ws / ".gemini/settings.json", {"theme": "x"})
        put(ws / "with/gone.txt", "mine")

    run = Run(tmp_path, monkeypatch, project)
    was, merges = run.project(), run.s.Merges(run.bare, run.base, run.ws, run.placed)
    lines = "\n# Gas City\n.mcp.json\n"
    run.placed.places.add("with")
    run.merges(merges, {".gitignore": f"a\ndist/\n{lines}", ".gemini/settings.json": json.dumps({**HOOKS, "theme": "x", "own": 1}),
                        "with/.gitignore": f"b\n{lines}", "with/gone.txt": None, ".opencode/plugins/gascity.js": "// changed\n"})
    assert run.project() == {".gitignore": "a\ndist/\n", "with/.gitignore": "b\n", ".opencode/plugins/gascity.js": "// changed\n",
                             ".gemini/settings.json": json.dumps({"theme": "x", "own": 1}, indent=2) + "\n"}
    run.merges(merges, {".gitignore": f"a\n{lines}", ".gemini/settings.json": json.dumps({**HOOKS, "theme": "x"}),
                        "with/.gitignore": lines, "with/gone.txt": "mine", ".opencode/plugins/gascity.js": "// gas city\n"})
    assert run.project() == was and not run.placed.failed


# A thing of the project's that cannot be read, or is no file, is not written over or deleted, and is named.
def test_what_cannot_be_read_in_the_project_stays(tmp_path, monkeypatch):
    def project(ws: Path) -> None:
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        put(ws / ".gitignore", "*.key\n")
        for name in ("known.txt", "gone.txt"):
            put(ws / name, "was")

    run = Run(tmp_path, monkeypatch, project)
    merges = run.s.Merges(run.bare, run.base, run.ws, run.placed)
    os.mkfifo(run.ws / "c.key")
    put(run.ws / "b.key", "secret")
    for name in ("b.key", "known.txt", "gone.txt"):
        (run.ws / name).chmod(0)
    run.merges(merges, {"b.key": "an agent's", "c.key": "an agent's", "known.txt": "new", "gone.txt": None, "a.txt": "a"})
    assert merges.changed == {"a.txt"}
    assert {k: why for k, (why, _) in run.placed.failed.items()} == {
        "b.key": "your project has a file there that git ignores", "c.key": "your project has a file there that git ignores",
        "known.txt": "what is there now cannot be read", "gone.txt": "it is still there: what is there now cannot be read"}
    assert (run.ws / "c.key").is_fifo() and not list(run.ws.glob(".haskap-*"))
    for name, text in (("b.key", "secret"), ("known.txt", "was"), ("gone.txt", "was")):
        (run.ws / name).chmod(0o600)
        assert (run.ws / name).read_text(encoding="utf-8") == text


# What cannot be put in the project, as it has something of its own there that the city was not given, is kept aside and named;
# the rest comes back.
def test_one_file_that_cannot_come_back_keeps_no_other_out(tmp_path, monkeypatch):
    from adapters.gascity_adapter import runner

    far = tmp_path / "far"
    far.mkdir()

    def project(ws: Path) -> None:
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        put(ws / ".gitignore", "*.key\nlinked\n")
        put(ws / "t/my.key", "secret")
        put(ws / "b.key", "secret")
        link(ws / "linked", far)
        put(ws / "was.txt", "was")

    run = Run(tmp_path, monkeypatch, project)
    was = {k: v for k, v in run.project().items() if not k.startswith(".git/")}
    merges = run.s.Merges(run.bare, run.base, run.ws, run.placed)
    made = {"a.txt": "a", "t": "a file", "b.key": "an agent's", "linked/x/y.txt": "y", "was.txt": None, "z/z.txt": "z"}
    run.merges(merges, made)
    del was["was.txt"]
    assert {k: v for k, v in run.project().items() if not k.startswith(".git/")} == {**was, "a.txt": "a", "z/z.txt": "z"}
    assert merges.changed == {"a.txt", "was.txt", "z/z.txt"} and not list(far.iterdir())
    names = ["b.key", "linked/x/y.txt", "t"]
    assert sorted(run.placed.failed) == names
    hidden = run.s._hidden().Hidden(run.work / "none", run.rig, run.placed, [], tmp_path / "out")
    assert hidden.ended(run.ws) == []
    assert [(tmp_path / "out/left-by-agents/merged" / n).read_text(encoding="utf-8") for n in names] == [made[n] for n in names]
    said = runner._of_the_files(SimpleNamespace(workspace=run.ws), {"failed": {k: why for k, (why, _) in run.placed.failed.items()}})
    assert "t (your project has a folder there, with t/my.key)" in said and "left-by-agents/merged" in said


# What a person, or another program, does in the project while the city is at work stays; what the agents made of the same file is
# kept aside and named, and the rest comes back.
def test_what_was_changed_in_the_project_meanwhile_stays(tmp_path, monkeypatch):
    def project(ws: Path) -> None:
        for name in ("both.txt", "deleted.txt", "gone.txt", "same.txt", "moved/in.txt"):
            put(ws / name, "was\n")
        put(ws / ".gitattributes", "*.win text eol=crlf\n")
        (ws / "a.win").write_bytes(b"one\r\n")

    run = Run(tmp_path, monkeypatch, project)
    merges = run.s.Merges(run.bare, run.base, run.ws, run.placed)
    run.merges(merges, {"first.txt": "1", "second.txt": "1", "third.txt": "1"})
    for name in ("both.txt", "gone.txt", "first.txt", "second.txt"):
        put(run.ws / name, "mine")
    put(run.ws / "same.txt", "new")
    put(run.ws / "made.txt", "mine")
    (run.ws / "deleted.txt").unlink()
    (run.ws / "third.txt").unlink()
    (run.ws / "moved").rename(tmp_path / "far")
    link(run.ws / "moved", tmp_path / "far")
    mine = run.project()
    run.merges(merges, {"both.txt": "an agent's", "deleted.txt": "an agent's", "gone.txt": None, "same.txt": "new", "a.win": "two\n",
                        "first.txt": "2", "made.txt": "2", "moved/in.txt": None, "other.txt": "other"})
    # (At the end all of it is looked at once more.)
    got = run.s.write_back(run.bare, run.base, "main", run.ws, run.placed, run.base)
    assert sorted(got) == ["a.win", "other.txt", "same.txt", "second.txt", "third.txt"]
    assert run.project() == {**mine, "a.win": "two\n", "other.txt": "other"}
    assert (tmp_path / "far/in.txt").read_text() == "was\n"
    changed, deleted = (f"it was {how} there while the city was at work" for how in ("changed", "deleted"))
    assert {k: why for k, (why, _) in run.placed.failed.items()} == {
        "both.txt": changed, "deleted.txt": deleted, "first.txt": changed, "gone.txt": f"it is still there: {changed}", "made.txt": changed,
        "moved/in.txt": "it is still there: a link of your project is in the place of its folder"}
    hidden = run.s._hidden().Hidden(run.work / "none", run.rig, run.placed, [], tmp_path / "out")
    assert hidden.ended(run.ws) == []
    kept = tmp_path / "out/left-by-agents/merged"
    assert {p.name: p.read_text() for p in kept.iterdir()} == {"both.txt": "an agent's", "deleted.txt": "an agent's", "first.txt": "2", "made.txt": "2"}


# So it is for what is changed in the rig's own folder, when the city stops; what cannot be read there keeps no other file out.
def test_what_was_changed_in_the_project_stays_when_the_city_stops(tmp_path, monkeypatch):
    run = Run(tmp_path, monkeypatch, lambda ws: [put(ws / n, "was") for n in ("a.txt", "b.txt", "shut.txt")])
    put(run.ws / "a.txt", "mine")
    for name in ("a.txt", "b.txt", "shut.txt", "new.txt"):
        put(run.rig / name, "theirs")
    for name in ("shut.txt", "new.txt"):
        (run.rig / name).chmod(0)
    unread: list[str] = []
    after = run.s.teardown(run.work / "city", None, rig=run.rig, unread=unread)
    record = {"changed": [], "final": run.base, "base": run.base}
    assert run.s.in_the_rig(run.rig, run.before, after, run.bare, record, run.ws, run.placed) == ["b.txt"]
    assert run.project() == {"a.txt": "mine", "b.txt": "theirs", "shut.txt": "was"}
    assert unread == ["new.txt", "shut.txt"] and list(run.placed.failed) == ["a.txt"]


# A city starts on a project with a pipe, a socket or what cannot be read in it: none of them is given to it, and only the last is named.
def test_a_project_with_a_pipe_or_what_cannot_be_read_has_a_city(tmp_path, monkeypatch):
    from adapters.gascity_adapter import runner

    ws, work = tmp_path / "ws", tmp_path / "work"
    for name in ("a.txt", "sub/b.txt", "shut.txt", "room/c.txt", ".beads/formulas/f.toml"):
        put(ws / name, "x")
    for name in ("pipe", "sub/pipe", ".beads/formulas/pipe"):
        os.mkfifo(ws / name)
    monkeypatch.chdir(ws)
    with socket.socket(socket.AF_UNIX) as s:
        s.bind("sock")
    for name in ("shut.txt", "room"):
        (ws / name).chmod(0)
    work.mkdir()
    unread: list[str] = []
    try:
        _shim().snapshot(ws, work / "snapshot", work / "up.git", work / "rig", unread=unread)
    finally:
        (ws / "room").chmod(0o700)
    assert unread == ["room", "shut.txt"]
    assert sorted(p.relative_to(work / "rig").as_posix() for p in (work / "rig").rglob("*") if p.is_file() and ".git" not in p.parts) == [
        ".beads/formulas/f.toml", "a.txt", "sub/b.txt"]
    assert "cannot be read" not in runner._of_the_files(SimpleNamespace(workspace=ws), {"unread": []})
    assert "as they cannot be read: room, shut.txt." in runner._of_the_files(SimpleNamespace(workspace=ws), {"unread": unread})
