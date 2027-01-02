# tests/entries/test_bernstein_unmerged.py
# Purpose: Checks that no work of Bernstein's agents goes missing unsaid: what a quality gate refused or git could not merge
#   is a patch in the run's outputs, named with its task, and no task without its work in the project counts as done
#   (adapters/bernstein_adapter/shim/haskap_bernstein_unmerged.py); that two agents may both add to CLAUDE.md, and one that
#   never saw the person's text there does not take it away (haskap_bernstein_own.py); and, where Bernstein and Codex are
#   installed, the same in real runs in their jail, with a scripted stand-in for the model.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where Bernstein or Codex is not
#   installed or no sandbox can start.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.entries.test_bernstein_own_files import (
    ORDERS,
    _does,
    guard,
    homes,
    own,
    whole,
)
from tests.entries.test_bernstein_pull_request import git

with pytest.MonkeyPatch.context() as _path:
    _path.syspath_prepend(str(Path(own.__file__).parent))
    _path.setitem(sys.modules, "haskap_bernstein_own", own)
    import haskap_bernstein_unmerged as unmerged

ADDS = ORDERS + b"\nUse tabs.\n"


# A copy of a project as Haskap makes it ready (haskap_bernstein_run.prepare), and its agents, each in a worktree of its own.
class _Copy:

    def __init__(self, at: Path, files: dict[str, bytes]) -> None:
        self.repo, self.out = at / "copy", at / "out"
        self.out.mkdir()
        self.repo.mkdir()
        for words in (("init", "-q", "-b", "haskap"), ("config", "user.name", "t"), ("config", "user.email", "t@localhost")):
            git(self.repo, *words)
        for name, data in files.items():
            (self.repo / name).symlink_to(data) if isinstance(data, str) else (self.repo / name).write_bytes(data)
        with open(self.repo / ".git/info/exclude", "a") as f:
            f.write("".join(f"/{p}\n" for p in own.OWN))
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")
        self.base = git(self.repo, "rev-parse", "HEAD").strip()
        own.both_sides(self.repo, self.base)
        self.before, self.tasks = unmerged.branches(self.repo), []
        (self.repo / ".sdd/runs/1").mkdir(parents=True)

    def git(self, *words: str, at: Path | None = None) -> int:
        guard.keep(["git", *words], at or self.repo)
        return subprocess.run(["git", *words], cwd=at or self.repo, capture_output=True, check=False).returncode

    # An agent in session ``name`` on a task of that title, which leaves ``files``.
    def agent(self, name: str, title: str = "", **files: bytes) -> None:
        at = self.repo / own.WORKTREES / name
        git(self.repo, "worktree", "add", "-q", "-b", f"agent/{name}", str(at))
        (at / "CLAUDE.md").unlink(missing_ok=True)
        (at / "CLAUDE.md").write_bytes(ORDERS)
        self.git("update-index", "--skip-worktree", "CLAUDE.md", at=at)
        for file, data in files.items():
            (at / file.replace("_", ".")).write_bytes(data)
        self.git("add", "-A", at=at)
        self.git("commit", "-q", "-m", "made", at=at)
        task = {"id": f"t{len(self.tasks)}", "title": title or f"Task {name}", "role": "backend", "status": "done"}
        self.tasks.append(task)
        with open(self.repo / ".sdd/runs/1/journal.jsonl", "a") as f:
            f.write(json.dumps({"event": "agent_spawned", "agent_id": name, "task_ids": [task["id"]]}) + "\n")

    # Bernstein's merge of ``name``, and its worktree taken away after; a branch that is not merged goes to its graveyard.
    def merge(self, name: str, refused: bool = False) -> bool:
        ok = not refused and self.git("merge", "--no-ff", "--no-edit", f"agent/{name}") == 0
        if not ok:
            self.git("merge", "--abort")
        self.git("worktree", "remove", "--force", str(self.repo / own.WORKTREES / name))
        if not ok:
            git(self.repo, "update-ref", f"refs/graveyard/{name}-20270101T101010Z", f"agent/{name}")
        git(self.repo, "branch", "-D", f"agent/{name}")
        return ok

    # Returns: (what the person is told, the titles of the tasks whose work is in the project) once the run is over.
    def over(self) -> tuple[list[str], list[str]]:
        own.settled(self.repo, "haskap", self.base)
        own.look_at_both(self.repo, "haskap", self.base)
        rows = [dict(t) for t in {t["title"]: t for t in self.tasks}.values()]
        said = unmerged.put_by(self.repo, "haskap", self.base, self.before, self.tasks, rows, self.out)
        return [*said, *own.told(self.repo)], [r["title"] for r in rows if r.get("merged", True)]

    def read(self, name: str) -> str:
        return (self.repo / name).read_text()


@pytest.fixture
def copy(tmp_path, monkeypatch):
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        monkeypatch.setenv(name, os.devnull)
    return lambda **files: _Copy(tmp_path, {n.replace("_", "."): data for n, data in files.items()})


# Agents that each add to CLAUDE.md keep all of their work, whatever the project itself says of how git merges that file, also
# where it is a link, and where there was none.
@pytest.mark.parametrize("how", ["file", "link", "none"])
def test_agents_that_all_add_to_claude_md_keep_their_work(copy, how):
    files = {"file": {"CLAUDE_md": b"Ours.\n"}, "link": {"CLAUDE_md": "AGENTS.md", "AGENTS_md": b"Ours.\n"}, "none": {}}[how]
    c = copy(_gitattributes=b"CLAUDE.md merge=binary\n*.md -merge\n", **files)
    for n in "abc":
        c.agent(n, **{"CLAUDE_md": ORDERS + f"\nRule {n}.\n".encode(), f"{n}_txt": n.encode()})
    assert all(c.merge(n) for n in "abc")
    assert c.over() == ([], ["Task a", "Task b", "Task c"])
    text = c.read("AGENTS.md" if how == "link" else "CLAUDE.md")
    assert sorted(filter(None, text.splitlines())) == [*(["Ours."] if files else []), "Rule a.", "Rule b.", "Rule c."]
    assert [c.read(f"{n}.txt") for n in "abc"] == ["a", "b", "c"]


# Where two changed the same line of the person's, both versions stay, and that is said.
def test_two_versions_of_a_line_are_said(copy):
    c = copy(CLAUDE_md=b"Ours.\nIndent with four spaces.\nMore of ours.\n")
    for n in "ab":
        c.agent(n, CLAUDE_md=f"Ours.\nIndent with {n}.\nMore of ours.\n".encode())
        assert c.repo.joinpath(own.WORKTREES, n).is_dir()
    assert c.merge("a") and c.merge("b")
    said, done = c.over()
    assert "Indent with a.\nIndent with b.\n" in c.read("CLAUDE.md") and len(done) == 2
    assert "Two agents changed the same lines of CLAUDE.md: it holds both versions now, look at it." in said


# Any other file two agents change in the same place costs the second its merge: its work is a patch, and its task is not done.
def test_what_git_cannot_merge_is_a_patch(copy):
    c = copy(CLAUDE_md=b"Ours.\n", one_txt=b"one\n")
    c.agent("a", "Write a", one_txt=b"a\n")
    c.agent("b", "Write b", one_txt=b"b\n", two_bin=bytes(range(256)), CLAUDE_md=ADDS)
    assert c.merge("a") and not c.merge("b")
    assert c.over() == ([("The work of \"Write b\" is not in your project: it changes the same places as other work, in one.txt. "
                         "It is the patch not-merged/write-b-b.patch in the run's outputs.")], ["Write a"])
    git(c.repo, "checkout", "-q", "--detach", c.base)
    git(c.repo, "apply", str(c.out / "not-merged/write-b-b.patch"))
    assert c.read("one.txt") == "b\n" and (c.repo / "two.bin").read_bytes() == bytes(range(256))
    assert c.read("CLAUDE.md") == "Ours.\n\nUse tabs.\n"


# What a quality gate refused is told with the gate's own words.
def test_what_a_quality_gate_refused_is_told(copy):
    c = copy(CLAUDE_md=b"Ours.\n")
    c.agent("a", "Write a", one_txt=b"a\n")
    (c.repo / ".sdd/runtime/gates").mkdir(parents=True)
    (c.repo / ".sdd/runtime/refused_merges.jsonl").write_text(json.dumps(
        {"session_id": "a", "reason": "quality-gates-blocked", "detail": "refused: quality gates blocked merge", "ts": 1}) + "\n")
    (c.repo / ".sdd/runtime/gates/t0.json").write_text(json.dumps({"results": [
        {"name": "lint", "blocked": False, "details": "fine"}, {"name": "tests", "blocked": True, "details": "1 failed\n"}]}))
    c.merge("a", refused=True)
    said, done = c.over()
    assert said == [("The work of \"Write a\" is not in your project: it did not pass Bernstein's quality gate \"tests\" (1 failed). "
                    "It is the patch not-merged/write-a-a.patch in the run's outputs.")] and done == []


# Nothing is said of a branch an earlier run left, nor of a first try whose task a later one did; where no patch can be
# written, the person is told where the work is.
def test_only_work_that_is_nowhere_else_is_told(copy):
    c = copy()
    c.agent("old", one_txt=b"old\n")
    c.merge("old", refused=True)
    c.before, c.tasks = unmerged.branches(c.repo), []
    c.agent("first", "Write a", one_txt=b"first\n")
    c.agent("second", "Write a", one_txt=b"second\n")
    c.merge("first", refused=True)
    assert c.merge("second") and c.over() == ([], ["Write a"])
    c.agent("b", "Write b", two_txt=b"b\n")
    c.merge("b", refused=True)
    (c.out / "not-merged").write_text("in the way")
    said, done = c.over()
    assert done == ["Write a"] and said == [
        ("The work of \"Write b\" is not in your project: Bernstein did not merge it. It is on refs/graveyard/b-20270101T101010Z in "
        f"Bernstein's copy of the project, {c.repo}.")]


# Bernstein merges what an agent committed, and keeps the files it had not for itself: that part is told, whoever settled a clash.
def test_what_an_agent_had_not_committed_is_told(copy):
    c = copy()
    c.agent("a", "Write a", one_txt=b"a\n")
    at = c.repo / own.WORKTREES / "a"
    assert c.git("merge", "--no-ff", "--no-edit", "agent/a") == 0
    (at / "two.txt").write_bytes(b"two\n")
    c.git("add", "-A", at=at)
    c.git("commit", "-q", "-m", "WIP: salvage a", at=at)
    c.git("branch", "-m", "agent/a", "salvage/a", at=at)
    c.git("worktree", "remove", "--force", str(at))
    said, done = c.over()
    assert said == [("Part of the work of \"Write a\" is not in your project: its agent ended before it had committed all of it. "
                    "It is the patch not-merged/write-a-a.patch in the run's outputs.")] and done == ["Write a"]
    git(c.repo, "apply", str(c.out / "not-merged/write-a-a.patch"))
    assert c.read("one.txt") == "a\n" and c.read("two.txt") == "two\n"


# Two branches of one agent of which neither goes on from the other are two patches, each named.
def test_two_branches_of_one_agent_are_two_patches(copy):
    c = copy()
    c.agent("a", "Write a", one_txt=b"a\n")
    at = c.repo / own.WORKTREES / "a"
    c.git("branch", "salvage/a", at=at)
    c.git("commit", "-q", "--amend", "-m", "again", at=at)
    c.git("checkout", "-q", "salvage/a", at=at)
    (at / "two.txt").write_bytes(b"two\n")
    c.git("add", "-A", at=at)
    c.git("commit", "-q", "--amend", "-m", "salvage", at=at)
    c.git("worktree", "remove", "--force", str(at))
    said, done = c.over()
    assert done == [] and len(said) == 2 and "not-merged/write-a-a.patch" in said[0] and "not-merged/write-a-a-2.patch" in said[1]
    texts = [(c.out / f"not-merged/write-a-a{n}.patch").read_text() for n in ("", "-2")]
    assert sorted("two.txt" in t for t in texts) == [False, True] and all("one.txt" in t for t in texts)


# What the person took back themselves (`bernstein undo`) is not told as missing, and its task does not count as one whose work
# is in the project, unless it was put there again or a part of it is there still.
@pytest.mark.parametrize("how", ["all", "part", "merge", "again"])
def test_what_was_taken_back_is_not_told_as_missing(copy, how):
    c = copy()
    c.agent("a", "Write a", one_txt=b"a\n")
    if how == "part":
        at = c.repo / own.WORKTREES / "a"
        (at / "two.txt").write_bytes(b"two\n")
        c.git("add", "-A", at=at)
        c.git("commit", "-q", "-m", "more", at=at)
    assert c.merge("a")
    made = git(c.repo, "log", "--format=%H", "HEAD^2", "--", "one.txt").strip()
    git(c.repo, "revert", "--no-edit", *(["-m", "1", "HEAD"] if how == "merge" else [made]))
    if how == "again":
        git(c.repo, "revert", "--no-edit", "HEAD")
    rows = [dict(t) for t in c.tasks]
    assert unmerged.put_by(c.repo, "haskap", c.base, c.before, c.tasks, rows, c.out) == []
    assert rows[0].get("merged", True) == ("undone" if how in ("all", "merge") else True)
    assert (c.repo / "one.txt").exists() == (how == "again")


# Of a task that was not done, what its agent had begun is pointed at.
def test_what_was_begun_is_pointed_at(copy):
    c = copy()
    c.agent("a", "Write a", one_txt=b"a\n")
    c.tasks[0]["status"] = "in_progress"
    at = c.repo / own.WORKTREES / "a"
    (at / "two.txt").write_bytes(b"two\n")
    assert c.over()[0][-1] == f"What was begun of \"Write a\" is in {at}."


# Where Bernstein had another agent settle a clash, the work it was about is a patch all the same, and that is said with it.
def test_a_settled_clash_is_told_with_its_patch(copy):
    c = copy(one_txt=b"one\n")
    c.agent("a", "Write a", one_txt=b"a\n")
    c.agent("b", "Write b", one_txt=b"b\n")
    assert c.merge("a") and not c.merge("b")
    c.agent("r", "[CONFLICT] Write b", one_txt=b"a and b\n")
    assert c.merge("r")
    said, done = c.over()
    assert done == ["Write a", "[CONFLICT] Write b"] and len(said) == 1 and (c.out / "not-merged/write-b-b.patch").is_file()
    assert said[0].endswith("outputs. Bernstein had another agent settle it: see whether what that one did is enough.")


# An agent that writes CLAUDE.md anew, where it had Bernstein's orders, has not seen the person's text, which stays; what it
# wrote is kept. One whose version has some of that text saw it: its version goes in, and that is said.
@pytest.mark.parametrize("link", [False, True])
def test_a_text_that_was_not_seen_is_not_replaced(copy, link):
    had = b"Ours.\nAnd more of ours.\n"
    c = copy(**({"CLAUDE_md": "AGENTS.md", "AGENTS_md": had} if link else {"CLAUDE_md": had}))
    c.agent("a", CLAUDE_md=b"Use tabs.\n", one_txt=b"a\n")
    assert c.merge("a")
    said, done = c.over()
    assert said == [("An agent wrote CLAUDE.md anew, where it had Bernstein's orders and not your text, so yours stays. What it "
                    "wrote is left-by-agents/a-CLAUDE.md in the run's outputs.")] and done == ["Task a"]
    assert c.read("CLAUDE.md").encode() == had and c.read("one.txt") == "a\n"
    assert (c.repo / ".git/left-by-agents/a-CLAUDE.md").read_bytes() == b"Use tabs.\n"
    c.agent("b", CLAUDE_md=b"Ours.\nUse tabs.\n")
    assert c.merge("b") and c.read("CLAUDE.md") == "Ours.\nUse tabs.\n"
    assert "An agent put its own version of CLAUDE.md in place of yours: look at what it took out." in c.over()[0]


# The orders stay out where the project's text has a line of them too and the agent changed another.
def test_changed_orders_do_not_go_in_for_a_line_the_project_has_too():
    had = b"- NEVER force-push or skip git hooks.\n"
    now = ORDERS.replace(b"You are a **backend** agent.", b"You are an agent.") + b"\nUse tabs.\n"
    assert own.kept("CLAUDE.md", now, had, ORDERS) == had + b"\nYou are an agent.\n\nUse tabs.\n"


# ---- Real runs

GATE = """goal: Do it
quality_gates:
  enabled: true
  lint: false
  type_check: false
  tests: true
  test_command: "sh gate.sh"
  cache_enabled: false
"""


# Returns: (how a run on a plan of ``titles`` at once ended, its record, the working copy), whose agents each do ``command``,
#   given $ME, a name of their own; ``gate``: what its quality gate does.
def _run(tmp_path: Path, monkeypatch, titles: list[str], command: str, files: dict, gate: str = "") -> tuple:
    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    for name, data in files.items():
        (ws / name).symlink_to(data) if isinstance(data, str) else (ws / name).write_bytes(data)
    roles = ("backend", "qa", "docs")
    (ws / "plan.yaml").write_text("name: One\nstages:\n  - name: Write\n    steps:\n" + "".join(
        f"      - title: {t}\n        description: Do it\n        role: {roles[i]}\n        files: [{i}.txt]\n"
        for i, t in enumerate(titles)))
    if gate:
        (ws / "bernstein.yaml").write_text(GATE)
        (ws / "gate.sh").write_text(gate)
    outcome, _ = whole.run(tmp_path, "agent: codex\nplan: plan.yaml\n", model=_does(f"ME=$(basename $PWD); {command}"))
    return outcome, json.loads((tmp_path / "out" / "orchestration.json").read_text(encoding="utf-8")), ws


# A quality gate that passes lets the work through (it looks at what the agent changed, not at all of the project); one that
# does not pass costs the run its plain success, and the work is a patch.
@whole.jailed
@pytest.mark.parametrize("passes", [True, False])
@pytest.mark.parametrize("link", [False, True])
def test_a_quality_gate_decides_and_its_no_is_said(tmp_path, monkeypatch, passes, link):
    files = {"CLAUDE.md": "AGENTS.md", "AGENTS.md": b"Ours.\n"} if link else {"CLAUDE.md": b"Ours.\n"}
    outcome, record, ws = _run(
        tmp_path, monkeypatch, ["Write one"], "echo x=1 > one.py; printf '\\nUse tabs.\\n' >> CLAUDE.md; git add -A; git commit -qm made",
        files, f"cat CLAUDE.md > {tmp_path}/scratch/seen; echo no good; exit {0 if passes else 1}")
    assert (tmp_path / "scratch/seen").read_text() == "Ours.\n\nUse tabs.\n"
    text = "AGENTS.md" if link else "CLAUDE.md"
    if passes:
        assert outcome.status == "completed" and sorted(record["files"]) == [text, "one.py"] and record["told"] == []
        assert (ws / text).read_text() == "Ours.\n\nUse tabs.\n"
        return
    assert outcome.status == "failed" and record["files"] == [] and not (ws / "one.py").exists()
    assert "0 of 1 tasks done, 0 file(s) changed; done, but not in your project: Write one" in outcome.detail
    assert "it did not pass Bernstein's quality gate \"tests\" (no good)" in outcome.detail, outcome.detail
    patch = next(o for o in outcome.outputs if o.name == "not-merged").path
    assert f"It is the patch not-merged/{patch.name} in the run's outputs." in outcome.detail
    subprocess.run(["git", "apply", str(patch)], cwd=ws, check=True)
    assert (ws / "one.py").read_text() == "x=1\n" and (ws / text).read_text() == "Ours.\n\nUse tabs.\n"


# Of three agents at once that all add to CLAUDE.md nothing is lost unsaid: not where two of them also change one other file in
# the same place, nor where they are ended before they committed (a command that goes on past Codex's 10 seconds).
@whole.jailed
@pytest.mark.parametrize("how", ["apart", "clash", "ended"])
def test_agents_at_once_lose_nothing_unsaid(tmp_path, monkeypatch, how):
    outcome, record, ws = _run(
        tmp_path, monkeypatch, ["Write one", "Write two", "Write three"],
        "echo $ME > made-$ME.txt; printf '\\nRule %s.\\n' $ME >> CLAUDE.md; " + ("echo $ME > same.txt; " if how == "clash" else "")
        + f"sleep {15 if how == 'ended' else 5}; git add -A; git commit -qm made",
        {"CLAUDE.md": b"Ours.\n", "same.txt": b"same\n"})
    patches = {o.path.name: o.path.read_text() for o in outcome.outputs if o.name == "not-merged"}
    agents = {j["agent_id"] for at in (tmp_path / "home").rglob("journal.jsonl") for j in map(json.loads, at.open()) if j.get("agent_id")}
    assert outcome.status == "completed" and len(agents) >= 3, (outcome, record)
    for me in agents:
        for place, what in ((ws / f"made-{me}.txt", f"made-{me}.txt"), (ws / "CLAUDE.md", f"Rule {me}.")):
            there = place.is_file() and (place.name != "CLAUDE.md" or what in place.read_text())
            assert there or any(what in text for text in patches.values()), (what, outcome, record)
    assert all(f"not-merged/{name} " in outcome.detail for name in patches)
    whole_ones = [t for t in record["tasks"] if t.get("merged", True) is True]
    assert f"{len(whole_ones)} of {len(record['tasks'])} tasks done" in outcome.detail
    if how == "apart":
        assert len(whole_ones) == 3 and not patches and record["told"] == []
    if how == "clash":
        assert patches and outcome.detail.count("in same.txt") == len(patches) == len(record["tasks"]) - len(whole_ones)
