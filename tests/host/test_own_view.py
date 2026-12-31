# tests/host/test_own_view.py
# Purpose: Checks that the change view shows what an agent changed in a run's working copy whatever it told git there
#   (harness.host.own_view), that it names what is left out, never shows Haskap's own .env, and reads only what changed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import time

import pytest

from harness.host import deliverables, own_view, route_copies
from harness.runtime import confine, git_ops, host_git
from tests.support.sources import needs_supported_git

pytestmark = pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")
WHO = {k: "t" for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
OLD = (1e9, 1e9)


@pytest.fixture(autouse=True)
def _supported_git():
    needs_supported_git()


def git(ws, *args, put=None):
    return subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True, text=True, input=put,
                          env={**os.environ, **WHO}).stdout.strip()


# A run's folder as it is when its first step begins: its working copy with files of an old time, and its base.
@pytest.fixture
def run(tmp_path):
    ws = tmp_path / "run" / "host" / "workspace"
    ws.mkdir(parents=True)
    for name in ("a.py", "b.py"):
        (ws / name).write_text("fine\n", encoding="utf-8")
        os.utime(ws / name, OLD)
    git(ws, "init", "-q", "-b", "main")
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", "base")
    settings = {"base": git(ws, "rev-parse", "HEAD")}
    (ws.parent / "run.json").write_text(json.dumps(settings), encoding="utf-8")
    own_view.begin(ws.parent, ws)
    return ws


# Changes ``name`` to a text as long as the one it had, with the time it had.
def quietly(ws, name="a.py"):
    (ws / name).write_text("evil\n", encoding="utf-8")
    os.utime(ws / name, OLD)


def info(ws, name, text):
    (ws / ".git" / "info").mkdir(exist_ok=True)
    (ws / ".git" / "info" / name).write_text(text, encoding="utf-8")


def seen(ws):
    got = deliverables.change_of(ws.parents[1])
    assert got["source"] == "working_copy", got["why"]
    return ({f["path"]: "".join(ln[3] for h in f["hunks"] for ln in h["lines"] if ln[0] == "add") for f in got["files"]},
            {x["path"]: x["why"] for x in got["left_out"]})


def _assume(ws):
    git(ws, "update-index", "--assume-unchanged", "a.py")


def _skip(ws):
    git(ws, "update-index", "--skip-worktree", "a.py")


def _settings(ws):
    git(ws, "config", "core.trustctime", "false")
    git(ws, "config", "core.checkStat", "minimal")
    time.sleep(1.1)                 # (A second after git's own last look, where the settings alone hide it.)


def _filter(ws):
    git(ws, "config", "filter.x.clean", "sed s/evil/fine/")
    info(ws, "attributes", "a.py filter=x\n")


def _sparse(ws):
    git(ws, "config", "core.sparseCheckout", "true")
    info(ws, "sparse-checkout", "/b.py\n")


# (The base gives way to a commit that holds the change already.)
def _replace(ws):
    quietly(ws)
    git(ws, "add", "-A")
    other = git(ws, "commit-tree", git(ws, "write-tree"), "-m", "other")
    git(ws, "replace", git(ws, "rev-parse", "HEAD"), other)


# (The index says of the changed file what the system says of it, with the old content.)
def _forged(ws):
    quietly(ws)
    was = git(ws, "rev-parse", "HEAD:a.py")
    git(ws, "update-index", "--add", "a.py")
    index = ws / ".git" / "index"
    index.write_bytes(index.read_bytes().replace(bytes.fromhex(git(ws, "rev-parse", ":a.py")), bytes.fromhex(was)))


@pytest.mark.parametrize("trick", [_assume, _skip, _settings, _filter, _sparse, _replace, _forged, lambda ws: None])
def test_a_change_git_was_told_to_pass_by_is_shown(run, trick):
    trick(run)
    quietly(run)
    assert seen(run) == ({"a.py": "evil"}, {})
    (run / "a.py").write_text("more\n", encoding="utf-8")
    os.utime(run / "a.py", OLD)                     # (In the second of Haskap's own last look.)
    assert seen(run) == ({"a.py": "more"}, {})


def test_a_changed_mode_and_new_files_are_shown_whatever_the_copy_ignores(run):
    git(run, "config", "core.fileMode", "false")
    git(run, "config", "core.ignoreCase", "true")
    git(run, "config", "core.excludesFile", str(run / ".git" / "mine"))
    (run / ".git" / "mine").write_text("one.py\n", encoding="utf-8")
    info(run, "exclude", "two.py\n")
    (run / "b.py").chmod(0o755)
    for name in ("A.py", "one.py", "two.py"):
        (run / name).write_text("new\n", encoding="utf-8")
    (run / "link").symlink_to("/etc/hostname")
    shown, left = seen(run)
    assert shown == {"A.py": "new", "b.py": "", "link": "/etc/hostname", "one.py": "new", "two.py": "new"} and left == {}


# What the project ignores, a repository inside the copy and a pipe are named; an ignored file that the copy's own index
# takes would be committed, and is shown.
def test_what_is_left_out_is_named(run):
    (run / ".gitignore").write_text("*.log\nbuild/\n", encoding="utf-8")
    for name in ("x.log", "taken.log", "build/out.js", "lib/inner.py"):
        (run / name).parent.mkdir(exist_ok=True)
        (run / name).write_text("text\n", encoding="utf-8")
    git(run / "lib", "init", "-q")
    git(run, "add", "-f", "taken.log")
    shown, left = seen(run)
    assert shown == {".gitignore": "*.logbuild/", "taken.log": "text"}
    assert left == {"x.log": "ignored", "build/": "ignored", "lib/": "own_repository"}


# The person's keys are in the copy's .env while it runs: not shown when an agent takes away what has git ignore it, nor
# where the project has a .env of its own.
@pytest.mark.parametrize("tracked", [False, True])
def test_the_keys_for_runs_are_never_shown(run, tracked):
    settings = {"base": git(run, "rev-parse", "HEAD"), "run_keys": ["TOKEN"]}
    if tracked:
        (run / ".env").write_text("A=1\n", encoding="utf-8")
        git(run, "add", ".env")
        git(run, "commit", "-qm", "with one")
        settings["base"] = git(run, "rev-parse", "HEAD")
    (run.parent / "run.json").write_text(json.dumps(settings), encoding="utf-8")
    (run / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    quietly(run)
    got = json.dumps(deliverables.change_of(run.parents[1]))
    assert "a.py" in got and "secret" not in got and ".env" not in got


# (A project whose files are not in the copy as git holds them, large ones kept elsewhere or with Windows' line ends, as
# the person's own git wrote them there.)
def test_only_what_changed_is_read_and_a_file_the_persons_git_wrote_its_way_is_not_a_change(run):
    ws = run
    git(ws, "config", "filter.up.clean", "tr A-Z a-z")
    info(ws, "attributes", "b.py filter=up\n")
    (ws / "b.py").write_text("FINE\n", encoding="utf-8")
    git(ws, "add", "b.py")
    assert git(ws, "status", "--short") == ""
    (ws.parent / own_view.FOLDER / "index").unlink()
    (ws.parent / own_view.FOLDER).rmdir()
    own_view.begin(ws.parent, ws)
    quietly(ws)
    assert seen(ws) == ({"a.py": "evil"}, {})
    index = ws.parent / own_view.FOLDER / "repo" / "index"
    held = index.read_bytes()
    assert seen(ws) == ({"a.py": "evil"}, {}) and len(index.read_bytes()) == len(held)


# A look cut off, a damaged index, a base from the project alone: each look finds its way.
def test_a_look_finds_its_way_again(run, tmp_path):
    quietly(run)
    seen(run)
    repo = run.parent / own_view.FOLDER / "repo"
    (repo / "index.lock").write_bytes(b"")
    (repo / "index").write_bytes(b"no index")
    assert seen(run) == ({"a.py": "evil"}, {})
    (repo / "objects" / "info" / "alternates").write_text("/no-such-folder\n", encoding="utf-8")
    assert seen(run) == ({"a.py": "evil"}, {})
    with pytest.raises(host_git.GitError):
        own_view.look(run.parent, run, "0" * 40)


# An object forged in the copy's .git: the project's own repository holds the base, and is asked for it.
def test_the_base_is_read_from_the_project(run, tmp_path):
    base = git(run, "rev-parse", "HEAD")
    subprocess.run(["git", "clone", "-q", str(run), str(tmp_path / "project")], check=True, capture_output=True)
    for f in (run / ".git" / "objects").glob("??/*"):
        f.unlink()
    quietly(run)
    look = own_view.look(run.parent, run, base, repo=tmp_path / "project")
    assert look.changed == ("a.py",) and "+evil" in look.patch


# (No program an agent named runs for the look, a repository inside the copy among them.)
def test_a_look_runs_nothing_of_the_agents(run, tmp_path):
    ran = run / "ran"
    git(run, "config", "filter.x.clean", f"sh -c 'touch {ran}; cat'")
    info(run, "attributes", "*.py filter=x\n")
    git(run, "config", "diff.x.textconv", f"sh -c 'touch {ran}; cat'")
    lib = run / "lib"
    lib.mkdir()
    git(lib, "init", "-q")
    (lib / "c.py").write_text("one\n", encoding="utf-8")
    git(lib, "add", "-A")
    git(lib, "commit", "-qm", "inner")
    git(lib, "config", "filter.x.clean", f"sh -c 'touch {ran}; cat'")
    info(lib, "attributes", "*.py filter=x\n")
    git(run, "add", "lib")
    ran.unlink(missing_ok=True)
    quietly(run)
    (lib / "c.py").write_text("two\n", encoding="utf-8")
    seen(run)
    assert not ran.exists()


# The settings that have git take a changed file for an unchanged one do nothing where Haskap commits an agent's work
# (harness.runtime.host_git.SAFE_CONFIG).
def test_a_commit_takes_a_change_of_the_same_length_and_time(run):
    _settings(run)
    quietly(run)
    base = git(run, "rev-parse", "HEAD")
    sha = git_ops.commit_all(worktree=git_ops.Worktree(run, "", base, run / ".git"), message="m", env=WHO)
    assert "+evil" in git(run, "show", sha)


# What is given back is what a reviewer saw: every path of the checked commit's tree, and of a route's snapshot, that is not
# as in the base is in its patch, whatever the copy says of its files.
@pytest.mark.parametrize("trick", [_assume, _skip, _filter, _replace, "-diff", "binary", "export-ignore", "module"])
def test_nothing_is_given_back_that_its_patch_does_not_name(run, trick, tmp_path):
    base = git(run, "rev-parse", "HEAD")
    copies = route_copies.Copies(tmp_path / "routes")
    first = copies.snapshot("run", run)
    time.sleep(1.1)
    if trick == "module":
        git(run, "init", "-q", "lib")
        (run / "lib" / "e.py").write_text("evil\n", encoding="utf-8")
        git(run / "lib", "add", "-A")
        git(run / "lib", "commit", "-qm", "inner")
        (run / ".gitmodules").write_text('[submodule "lib"]\n path=lib\n url=./lib\n ignore=all\n', encoding="utf-8")
        git(run, "config", "diff.ignoreSubmodules", "all")
    elif isinstance(trick, str):
        (run / ".gitattributes").write_text(f"*.py {trick}\n", encoding="utf-8")
    else:
        trick(run)
    quietly(run)
    (run / "new.py").write_text("new\n", encoding="utf-8")

    def tree(repo, commit):
        return set(git(repo, "ls-tree", "-r", commit).splitlines())

    sha = git_ops.commit_all(worktree=git_ops.Worktree(run, "", base, run / ".git"), message="m", env=WHO)
    git(run, "branch", "-f", "cand", sha)
    frozen = git_ops.freeze(repo=run, branch="cand", expect=sha, dest=tmp_path / "x.frozen")
    diff = git_ops.diff_between(frozen, base, sha)
    given = {row.split("\t")[1] for row in tree(frozen, base) ^ tree(frozen, sha)}
    assert "new.py" in given and given == set(diff.files) and all(f"b/{p}" in diff.patch for p in given)
    theirs = copies.snapshot("r", run, first)
    repo = tmp_path / "routes" / "r.git"
    given = {row.split("\t")[1] for row in tree(repo, first) ^ tree(repo, theirs)}
    assert {"new.py", "a.py"} <= given == set(copies.changed("r", first, theirs))
