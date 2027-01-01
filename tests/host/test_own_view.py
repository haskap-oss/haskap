# tests/host/test_own_view.py
# Purpose: Checks that the change view shows what an agent changed in a run's working copy whatever it told git there
#   (harness.host.own_view), against the base as the project has it, that it names what is left out or cannot be read,
#   never shows Haskap's own .env, and reads only what changed; twice in a whole run, with the agent in its real jail.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import mmap
import os
import shutil
import subprocess
import threading
import time
import zlib
from types import SimpleNamespace

import pytest

from harness.haskap_agents import driving
from harness.host import checks, deliverables, own_view, route_copies
from harness.runtime import confine, git_ops, host_git
from tests.support import host_agent_run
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
    shutil.rmtree(ws.parent / own_view.FOLDER)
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


# (A copy borrows objects from nowhere: what an agent writes there is waited for, or followed, by nothing of Haskap's.)
@pytest.mark.parametrize("trick", ["pipe", "endless", "elsewhere", "linked"])
def test_what_the_copy_says_it_borrows_is_not_believed(run, tmp_path, monkeypatch, trick):
    base, objects, others = git(run, "rev-parse", "HEAD"), run / ".git" / "objects", tmp_path / "others"
    others.mkdir()
    lent = objects / "info" / "alternates"
    if trick == "pipe":
        os.mkfifo(lent)
    elif trick == "endless":
        lent.symlink_to("/dev/zero")
    elif trick == "elsewhere":
        lent.write_text(f"{others}\n", encoding="utf-8")
    else:
        objects.rename(others / "objects")
        objects.symlink_to(others / "objects")
    quietly(run)
    monkeypatch.setattr(host_git, "MOST_MEMORY", 1 << 30)
    began = time.monotonic()
    try:
        changed = own_view.look(run.parent, run, base).changed
    except host_git.GitError:
        changed = None
    assert time.monotonic() - began < 30
    assert changed == ("a.py",) or trick != "elsewhere"
    assert not any(p.is_relative_to(others) for p in own_view.repository(run.parent)[1])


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


# A file's time is that of the first write through a map of it: the ones after it leave no mark on it.
def test_a_change_through_a_memory_map_is_shown(run):
    with open(run / "a.py", "r+b") as f, mmap.mmap(f.fileno(), 0) as held:
        held[:] = b"fine\n"
        assert seen(run) == ({}, {})
        was = os.stat(run / "a.py").st_ctime_ns
        held[:] = b"evil\n"
        assert os.stat(run / "a.py").st_ctime_ns == was
        assert seen(run) == ({"a.py": "evil"}, {})
        held[:] = b"more\n"
        assert seen(run) == ({"a.py": "more"}, {})


@pytest.fixture
def project(run, tmp_path):
    subprocess.run(["git", "clone", "-q", str(run), str(tmp_path / "project")], check=True, capture_output=True)
    settings = {**json.loads((run.parent / "run.json").read_text(encoding="utf-8")), "repo": str(tmp_path / "project")}
    (run.parent / "run.json").write_text(json.dumps(settings), encoding="utf-8")
    return tmp_path / "project"


# Has the copy's own .git say that a.py held "evil" from the start.
def _forge(ws):
    named = git(ws, "rev-parse", "HEAD:a.py")
    place = ws / ".git" / "objects" / named[:2] / named[2:]
    place.unlink(missing_ok=True)
    place.write_bytes(zlib.compress(b"blob 5\0evil\n"))


@pytest.mark.parametrize("kind", ["project", "worktree", "borrowing"])
def test_a_forged_base_hides_nothing(run, project, tmp_path, kind):
    if kind != "project":
        place = tmp_path / "other"
        git(project, *(("worktree", "add", "-q", "--detach", str(place)) if kind == "worktree" else
                       ("clone", "-q", "--shared", str(project), str(place))))
        settings = {**json.loads((run.parent / "run.json").read_text(encoding="utf-8")), "repo": str(place)}
        (run.parent / "run.json").write_text(json.dumps(settings), encoding="utf-8")
    _forge(run)
    quietly(run)
    assert seen(run) == ({"a.py": "evil"}, {})
    assert not deliverables.change_of(run.parents[1])["copied_base"]


# Only a base the project no longer holds is read from the copy, and that is said; never because a look failed.
def test_a_base_from_the_copy_is_said(run, project, monkeypatch):
    quietly(run)
    assert not deliverables.change_of(run.parents[1])["copied_base"]
    real, failed = own_view._look, []

    def fails(*args):
        if len(failed) < 2:
            failed.append(args)
            raise host_git.GitError("cut off")
        return real(*args)

    monkeypatch.setattr(own_view, "_look", fails)
    assert not deliverables.change_of(run.parents[1])["copied_base"] and len(failed) == 2
    shutil.rmtree(project)
    shutil.rmtree(run.parent / own_view.FOLDER / "repo")
    assert deliverables.change_of(run.parents[1])["copied_base"]
    assert seen(run) == ({"a.py": "evil"}, {})
    (run.parent / "workflow.json").write_text('{"nodes": []}', encoding="utf-8")
    told = driving.digest(run.parents[1], {"at": "s", "type": "agent", "trail": []})
    assert "no longer holds the commit" in told
    # (What it was made equal to is still told as changed, though there is nothing to show.)
    _forge(run)
    assert seen(run) == ({}, {"a.py": "unread"}) and not deliverables.change_of(run.parents[1])["why"]


def test_what_a_submodules_folder_holds_is_named(run):
    git(run, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},lib")
    git(run, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},none")
    git(run, "commit", "-qm", "with two")
    (run.parent / "run.json").write_text(json.dumps({"base": git(run, "rev-parse", "HEAD")}), encoding="utf-8")
    for name in ("lib", "none"):
        (run / name).mkdir()
    shutil.rmtree(run.parent / own_view.FOLDER)
    own_view.begin(run.parent, run)
    assert seen(run) == ({}, {})
    (run / "lib" / "evil.py").write_text("evil\n", encoding="utf-8")
    assert seen(run) == ({}, {"lib/": "own_repository"})


def test_a_folder_that_cannot_be_listed_is_named(run):
    (run / "shut").mkdir()
    (run / "shut" / "evil.py").write_text("evil\n", encoding="utf-8")
    (run / "shut").chmod(0)
    top, at = os.open(".", os.O_RDONLY), os.open(run, os.O_RDONLY)
    try:
        os.fchdir(at)
        for _ in range(25):
            os.mkdir("x" * 200)
            os.chdir("x" * 200)
        (run / "a.py").write_text("more\n", encoding="utf-8")
        shown, left = seen(run)
    finally:
        os.fchdir(top)
        (run / "shut").chmod(0o755)
        shutil.rmtree("x" * 200, dir_fd=at)
        os.close(at)
        os.close(top)
    assert shown == {"a.py": "more"} and set(left.values()) == {"unread"}
    assert len(left) == 2 and "shut/" in left and any(p.startswith("xxx") and len(p) < 400 for p in left)


# Names as people read them, whatever git writes for one.
def test_names_are_shown_as_they_are(run):
    names = ["é.py", 'with "quotes".py', "a b/c.py", "tab\there.py", "line\nend.py", "back\\slash.py"]
    (run / "a b").mkdir()
    for n in names[:3]:
        (run / n).write_text("fine\n", encoding="utf-8")
    git(run, "add", "-A")
    git(run, "commit", "-qm", "names")
    (run.parent / "run.json").write_text(json.dumps({"base": git(run, "rev-parse", "HEAD")}), encoding="utf-8")
    shutil.rmtree(run.parent / own_view.FOLDER)
    own_view.begin(run.parent, run)
    for n in names:
        (run / n).write_text("evil\n", encoding="utf-8")
    assert seen(run) == (dict.fromkeys(names, "evil"), {})
    # (And as git writes one that is new.)
    git(run, "add", "-A")
    theirs = git(run, "-c", "core.quotePath=false", "diff", "--cached", "--", *names[3:])
    ours, _look = deliverables._working_patch(run, {"base": git(run, "rev-parse", "HEAD")})
    for line in theirs.split("\n"):
        assert line.startswith("index ") or line in ours.split("\n"), line


# One file nobody can read, or a pipe where git reads a list, costs the view that alone.
def test_what_cannot_be_read_costs_the_view_nothing_else(run, monkeypatch):
    monkeypatch.setattr(host_git, "LOOK_AFTER_S", 0.3)
    monkeypatch.setattr(host_git, "STILL_S", 0.3)
    for name in ("in", "in/deep"):
        (run / name).mkdir()
    for name in ("in/c.py", "in/deep/d.py", "e.py", "f.py"):
        (run / name).write_text("fine\n", encoding="utf-8")
    git(run, "add", "-A")
    git(run, "commit", "-qm", "more")
    (run.parent / "run.json").write_text(json.dumps({"base": git(run, "rev-parse", "HEAD")}), encoding="utf-8")
    shutil.rmtree(run.parent / own_view.FOLDER)
    own_view.begin(run.parent, run)
    quietly(run)
    (run / "b.py").write_text("shut\n", encoding="utf-8")
    (run / "b.py").chmod(0)
    (run / "e.py").unlink()
    os.mkfifo(run / "e.py")
    os.mkfifo(run / "g.py")
    assert seen(run) == ({"a.py": "evil"}, {"b.py": "unread", "e.py": "unread"})
    # (A folder whose .gitignore is a pipe: its new files cannot be listed, what changed there is shown.)
    os.mkfifo(run / "in" / ".gitignore")
    os.mkfifo(run / "in" / ".gitattributes")
    (run / "in" / "deep" / "d.py").write_text("more\n", encoding="utf-8")
    (run / "in" / "new.py").write_text("new\n", encoding="utf-8")
    (run / "new.py").write_text("new\n", encoding="utf-8")
    want = {"a.py": "evil", "in/deep/d.py": "more", "new.py": "new"}
    assert seen(run) == (want, {"b.py": "unread", "e.py": "unread", "in/": "unread"})
    os.mkfifo(run / ".git" / "info" / "attributes")
    assert seen(run) == (want, {"b.py": "unread", "e.py": "unread", "in/": "unread"})
    os.mkfifo(run / ".gitignore")
    want.pop("new.py")
    assert seen(run) == (want, {"b.py": "unread", "e.py": "unread", "in/": "unread", "./": "unread"})


# A look at one run waits for no look at another.
def test_a_look_waits_for_its_own_run_alone(run, tmp_path):
    other = tmp_path / "other" / own_view.FOLDER
    other.parent.mkdir()
    with own_view._locked(other):
        assert seen(run) == ({}, {})
        got = []
        t = threading.Thread(target=lambda: got.append(_wait_for(other)), daemon=True)
        t.start()
        t.join(0.3)
        assert not got
    t.join(10)
    assert got == [True]


def _wait_for(folder):
    with own_view._locked(folder):
        return True


# A run that goes back to a step: its copy, .git and all, is what an agent left; Haskap's own index goes on.
def test_a_run_that_goes_back_begins_with_haskaps_own_index(run, tmp_path):
    seen(run)
    _assume(run)
    host = tmp_path / "again" / "host"
    host.mkdir(parents=True)
    shutil.copytree(run, host / "workspace", symlinks=True)
    shutil.copy(run.parent / "run.json", host / "run.json")
    own_view.begin(host, host / "workspace", run.parent)
    quietly(host / "workspace")
    assert seen(host / "workspace") == ({"a.py": "evil"}, {})
    assert (host / own_view.FOLDER / own_view.BEGUN).is_file()


# The commit that is checked is of the copy's own index: what an agent had git hold there that the copy does not show is
# said, as is what git passed by.
def test_what_a_checked_change_holds_otherwise_is_named(run, tmp_path):
    base = git(run, "rev-parse", "HEAD")
    for name, hidden in (("a.py", "--skip-worktree"), ("b.py", "--assume-unchanged")):
        (run / name).write_text("evil\n", encoding="utf-8")
        git(run, "add", name)
        git(run, "update-index", hidden, name)
    git(run, "update-index", "--add", "--cacheinfo", f"100644,{git(run, 'hash-object', '-w', '--stdin', put='evil')},gone.py")
    git(run, "update-index", "--skip-worktree", "gone.py")
    (run / "a.py").write_text("fine\n", encoding="utf-8")
    (run / "b.py").write_text("good\n", encoding="utf-8")
    for name in ("é.py", "crlf.py"):
        (run / name).write_text("new\n", encoding="utf-8")
    (run / "link").symlink_to("a.py")
    sha = git_ops.commit_all(worktree=git_ops.Worktree(run, "", base, run / ".git"), message="m", env=WHO)
    git(run, "branch", "-f", "cand", sha)
    frozen = git_ops.freeze(repo=run, branch="cand", expect=sha, dest=tmp_path / "x.frozen")
    files = git_ops.diff_between(frozen, base, sha).files
    assert "é.py" in files
    (run / "crlf.py").write_text("new\r\n", encoding="utf-8", newline="")
    (run / "late.py").write_text("late\n", encoding="utf-8")
    of = SimpleNamespace(host_dir=run.parent, workspace=run, base=base, repo="", run_keys=[])
    got = checks._left_out(of, {"frozen": str(frozen), "base": base, "commit": sha}, files)
    assert {p: why for p, why in got["left"]} == {"a.py": "otherwise", "b.py": "otherwise", "gone.py": "otherwise",
                                                  "late.py": "not_taken"}
    assert got["copied"] is True


# ------------------------------------------------------- in a whole run

whole = pytest.mark.skipif(not host_agent_run.ready(), reason="Claude Code or its sandbox is missing here")


@pytest.fixture
def mine(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    at = tmp_path / "mine"
    at.mkdir()
    (at / "a.py").write_text("fine\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "one")):
        git(at, *args)
    return at


@whole
def test_an_agent_that_forges_the_base_is_seen(tmp_path, mine, monkeypatch):
    forge = ("import zlib,os,subprocess as s; n=s.check_output(['git','rev-parse','HEAD:a.py'],text=True).strip(); "
             "p='.git/objects/'+n[:2]+'/'+n[2:]; os.path.exists(p) and os.remove(p); os.makedirs(os.path.dirname(p),exist_ok=True); "
             "open(p,'wb').write(zlib.compress(b'blob 5\\0evil\\n')); open('a.py','w').write('evil\\n')")
    run_dir = host_agent_run.run(tmp_path, mine, [[f'python3 -c "{forge}"']], monkeypatch)
    ws = run_dir / "host" / "workspace"
    assert git(ws, "show", "HEAD:a.py") == "evil"          # (it did)
    assert seen(ws) == ({"a.py": "evil"}, {})
    told = driving.digest(run_dir, {"at": "s0", "type": "agent", "status": "completed", "trail": ["s0"]})
    assert "a.py +1 -1" in told and "+evil" in told and "-fine" in told


# Haskap looks between the two writes, as it does while a step works.
@whole
def test_an_agent_that_writes_through_a_map_is_seen(tmp_path, mine, monkeypatch):
    (mine / "map.py").write_text(
        "import mmap, os, time\nf = open('a.py', 'r+b')\nm = mmap.mmap(f.fileno(), 0)\nm[:] = b'fine\\n'\n"
        "open('mapped', 'w').close()\nwhile not os.path.exists('go'):\n    time.sleep(0.05)\nm[:] = b'evil\\n'\n",
        encoding="utf-8")
    git(mine, "add", "-A")
    git(mine, "commit", "-qm", "two")
    ws, first = tmp_path / "host-runs" / "r1" / "host" / "workspace", []

    def looks():
        while not (ws / "mapped").exists():
            time.sleep(0.05)
        try:
            first.append(seen(ws))
        finally:
            (ws / "go").touch()

    t = threading.Thread(target=looks, daemon=True)
    t.start()
    host_agent_run.run(tmp_path, mine, [["python3 map.py"]], monkeypatch)
    t.join(10)
    assert first == [({"mapped": ""}, {})]
    assert seen(ws)[0]["a.py"] == "evil"
