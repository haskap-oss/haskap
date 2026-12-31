# tests/storage/test_root_move.py
# Purpose: Checks that everything Haskap owns lives in one folder of its checkout
#   (harness.paths), and that it is found again and repaired when that folder moves
#   (harness.runtime.root_move).
# Used by: pytest (scripts/run_tests.py collects it).
# Every check uses real files and real git under tmp_path, never the person's own folder.

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from harness import paths
from harness.runtime import root_move, storage

ROOT = Path(__file__).resolve().parents[2]


# Returns: the completed git -C cwd process with args (output captured, not checked).
def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=False)


# Returns: the permission bits of p.
def _mode(p: Path) -> int:
    return p.stat().st_mode & 0o777


# ------------------------------------------------------------------ the resolver

# Creates a stand-in checkout (a real one has setup.sh and pyproject.toml) and makes
#   harness_root return it, with the layout, home and data root variables removed.
# Returns: the checkout path.
def _checkout(tmp_path: Path, monkeypatch, *, real: bool = True) -> Path:
    co = tmp_path / "any-name-for-a-clone"
    (co / "harness").mkdir(parents=True)
    if real:
        (co / "setup.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        (co / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    monkeypatch.setattr(paths, "harness_root", lambda: co)
    for name in ("HASKAP_LAYOUT", "HASKAP_HOME", "HASKAP_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    return co


# Checks that in a real checkout the layout is "checkout" with haskap-data as the home,
#   whatever the working directory or an exported XDG_CONFIG_HOME, and that config, state,
#   cache, the data kinds other than the archive, the GitHub token and the Claude Code home
#   are under it.
def test_the_root_is_the_installations_checkout_never_the_working_directory(tmp_path, monkeypatch):
    co = _checkout(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    # XDG_* exported by a desktop session do not move it.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    home = co / "haskap-data"
    assert paths.layout() == "checkout" and paths.haskap_home() == home
    assert (paths.config_dir(), paths.state_dir(), paths.cache_dir(), paths.data_dir()) == (
        home / "config", home / "state", home / "cache", home)
    for kind, folder in paths.DATA_KINDS.items():
        if kind != "archive":
            assert paths.resolve(kind) == home / folder
    assert paths.resolve("copies", "haskap-copies") == home / "copies"   # the setting's default
    assert paths.token_path() == home / "config" / "github-token"
    assert paths.claude_code_home() == home / "state" / "claude-code"


# Checks that HASKAP_HOME (relative to the checkout) gives the custom layout,
#   HASKAP_DATA_HOME moves only the data kinds, a setting's own absolute path wins, and
#   HASKAP_LAYOUT=xdg chooses the XDG layout.
def test_explicit_locations_win_in_one_order(tmp_path, monkeypatch):
    co = _checkout(tmp_path, monkeypatch)
    monkeypatch.setenv("HASKAP_HOME", "rel/../custom")            # relative: to the checkout
    assert paths.layout() == "custom" and paths.haskap_home() == co / "custom"
    monkeypatch.setenv("HASKAP_DATA_HOME", "data-elsewhere")      # the data kinds only
    assert paths.data_dir() == co / "data-elsewhere"
    assert paths.resolve("runs") == co / "data-elsewhere" / "runs"
    assert paths.config_dir() == co / "custom" / "config"
    assert paths.resolve("copies", str(tmp_path / "mine")) == tmp_path / "mine"   # a setting's own
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")                     # the isolation layout, chosen
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xc"))
    assert paths.layout() == "xdg" and paths.config_dir() == tmp_path / "xc" / "haskap"


# Checks that an installation that is not a checkout uses the XDG layout.
def test_an_installation_that_is_not_a_checkout_keeps_the_isolation_layout(tmp_path, monkeypatch):
    _checkout(tmp_path, monkeypatch, real=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xs"))
    assert paths.layout() == "xdg" and paths.state_dir() == tmp_path / "xs" / "haskap"


# Checks with the checkout's .gitignore that git ignores every kind of file under
#   haskap-data and still shows the repository's own files.
def test_git_ignores_everything_under_the_checkouts_haskap_data(tmp_path):
    repo = tmp_path / "clone"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text((ROOT / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    samples = ["haskap-data/config/provider-keys.json", "haskap-data/config/access-owner.json",
               "haskap-data/state/ui-8766.log", "haskap-data/state/claude-code/config/x.json",
               "haskap-data/copies/acme-1/.git/config", "haskap-data/copies/acme-1/src/a.py",
               "haskap-data/runs/run-1/audit.jsonl", "haskap-data/toolchains/uv/uv",
               "haskap-data/.haskap-root.json", "haskap-data/config/access.json.damaged-1"]
    for s in samples:
        (repo / s).parent.mkdir(parents=True, exist_ok=True)
        (repo / s).write_text("fake\n", encoding="utf-8")
    for s in samples:
        assert _git(repo, "check-ignore", "-q", s).returncode == 0, s
    status = _git(repo, "status", "--porcelain", "--ignored", "--untracked-files=all").stdout
    assert "?? haskap-data" not in status and "!! haskap-data/" in status, status
    assert "?? .gitignore" in status and "?? README.md" in status


# ------------------------------------------------------------------ startup

# Checks that startup reports a problem naming the checkout's haskap-data and "Unset
#   HASKAP_HOME" when HASKAP_HOME names an empty root while the checkout's root holds the
#   data, and none without it.
def test_startup_refuses_an_empty_custom_root_while_the_checkouts_holds_the_data(
        tmp_path, monkeypatch):
    co = _checkout(tmp_path, monkeypatch)
    (co / "haskap-data" / "runs" / "run-1").mkdir(parents=True)
    monkeypatch.delenv("HASKAP_SANDBOX", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "empty"))
    problem = root_move.startup_problem()
    assert problem and str(co / "haskap-data") in problem and "Unset HASKAP_HOME" in problem
    monkeypatch.delenv("HASKAP_HOME")
    assert root_move.startup_problem() is None


# ------------------------------------------------------------------ a moved checkout

# Creates under root what a running Haskap leaves: a managed clone, a working copy of it
#   whose builder worktree holds unfinished work, a run record naming the copy, and a Claude
#   Code session folder named after its directory.
# Returns: a dict with the copy's path.
def _installation(root: Path) -> dict:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    origin = root / "clones" / "acme" / "widgets"
    origin.mkdir(parents=True)
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "a",
                  "--allow-empty")):
        subprocess.run(["git", "-C", str(origin), *args], check=True, capture_output=True, env=env)
    copy = root / "copies" / "origin-0123456789"
    copy.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(copy)], check=True,
                   capture_output=True, env=env)
    worktree = copy / ".haskap-worktrees" / "builder-a"
    subprocess.run(["git", "-C", str(copy), "worktree", "add", "-q", str(worktree), "-b",
                    "haskap/run-1/builder-a"], check=True, capture_output=True, env=env)
    (worktree / "work.txt").write_text("the builder's unfinished work\n", encoding="utf-8")
    run = root / "runs" / "run-1"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps({"event": "working_copy", "path": str(copy),
                                                 "origin": str(origin)}) + "\n", encoding="utf-8")
    work = root / "state" / "claude-code" / "work"
    work.mkdir(parents=True)
    session = root / "state/claude-code/haskap-config/projects" / root_move._slug(str(work))
    session.mkdir(parents=True)
    (session / "sess-1.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
    return {"copy": copy}


# Checks that after the root is moved note_location records one relocation without problems,
#   repairs the copy's worktree list and origin URL (keeping the old value), renames the
#   Claude Code session folder, resolves recorded paths to the new place, hands the pair to
#   sandboxed commands, and records the move only once.
def test_a_moved_root_is_found_and_its_git_and_sessions_repaired(tmp_path, monkeypatch):
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "HASKAP_SANDBOX", storage.MOVES_ENV):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "root"
    monkeypatch.setenv("HASKAP_HOME", str(root))
    layout = _installation(root)
    root_move._PAIRS_CACHE.clear()
    assert root_move.note_location()["path"] == str(root)
    moved = tmp_path / "moved" / "haskap-data"
    moved.parent.mkdir()
    os.rename(root, moved)
    monkeypatch.setenv("HASKAP_HOME", str(moved))
    assert root_move.startup_problem() is None
    m = root_move.note_location()
    [reloc] = m["relocations"]
    assert reloc["from"] == str(root) and reloc["to"] == str(moved) and reloc["problems"] == []
    copy = moved / "copies" / layout["copy"].name
    wt = copy / ".haskap-worktrees" / "builder-a"
    # (Git on Windows lists "C:/..." with forward slashes: compared in the system's own form.)
    listed = _git(copy, "worktree", "list", "--porcelain").stdout.splitlines()
    assert str(wt) in {os.path.normpath(line[len("worktree "):]) for line in listed
                       if line.startswith("worktree ")}
    assert _git(wt, "status", "--porcelain").stdout == "?? work.txt\n"
    origin = moved / "clones" / "acme" / "widgets"
    assert _git(copy, "remote", "get-url", "origin").stdout.strip() == str(origin)
    assert _git(copy, "fetch", "-q", "origin").returncode == 0
    assert [str(copy), "remote.origin.url", str(root / "clones/acme/widgets"), str(origin)] in \
        reloc["remotes"], "what the remote was is kept"
    assert (moved / "state/claude-code/haskap-config/projects" /
            root_move._slug(str(moved / "state/claude-code/work"))).is_dir()
    # Records still name where the run was; read, they name where it is.
    recorded = json.loads((moved / "runs/run-1/audit.jsonl").read_text(encoding="utf-8"))["path"]
    assert recorded == str(layout["copy"]) and paths.current_path(recorded) == copy
    handed = json.loads(storage.moves_env()[storage.MOVES_ENV])
    assert [str(root), str(moved)] in handed["relocated"]
    assert root_move.note_location()["relocations"] == m["relocations"], "found once"


# Checks that what a run wrote in its working copy's own Git settings names no folder of the
#   person's: a worktree that is not one is told and nothing is run or read there, no link or pipe
#   in the place of its files is followed, and the worktrees of the copy itself are still checked.
def test_a_copys_own_git_files_lead_the_check_nowhere(tmp_path, monkeypatch):
    from harness.runtime import host_git

    root = tmp_path / "root"
    copy = _installation(root)["copy"]
    person = tmp_path / "person"
    person.mkdir()
    _git(person, "init", "-q")
    (person / "secret-name.txt").write_text("x", encoding="utf-8")
    fake = copy / ".git" / "worktrees" / "fake"
    fake.mkdir()
    (fake / "gitdir").write_text(f"{person}/.git\n", encoding="utf-8")
    (fake / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (fake / "commondir").write_text("../..\n", encoding="utf-8")
    ran, real = [], host_git.run_confined
    monkeypatch.setattr(host_git, "run_confined", lambda repo, *a, **k: ran.append((str(repo), k)) or real(repo, *a, **k))
    problems, summary = root_move._git_check(root / "copies", [])
    assert [p for p in problems if f"registers {person}, which is not a worktree of it" in p]
    assert not [r for r in ran if str(person) in (r[0], *map(str, r[1].get("readable") or ()))]
    # Without it, the copy's own worktree is checked as before; and so is one outside it that names it back.
    for p in fake.iterdir():
        p.unlink()
    fake.rmdir()
    outside = tmp_path / "beside"
    _git(copy, "worktree", "add", "-q", "-b", "b2", str(outside))
    problems, summary = root_move._git_check(root / "copies", [])
    assert problems == [] and summary == {"repositories": 1, "worktrees": 2}


def test_a_link_or_a_pipe_in_a_copys_git_folder_is_not_read(tmp_path):
    root = tmp_path / "root"
    copy = _installation(root)["copy"]
    theirs = tmp_path / "theirs"
    theirs.write_text(f'[remote "o"]\n\turl = {tmp_path}/old/the-persons-project\n', encoding="utf-8")
    (copy / ".git" / "config").unlink()
    (copy / ".git" / "config").symlink_to(theirs)
    assert not [p for p in root_move._git_check(root / "copies", [f"{tmp_path}/old"])[0] if "the-persons-project" in p]
    if hasattr(os, "mkfifo"):
        os.mkfifo(copy / ".git" / "worktrees" / "builder-a" / "x")
        (copy / ".git" / "worktrees" / "pipe").mkdir()
        os.mkfifo(copy / ".git" / "worktrees" / "pipe" / "gitdir")
        assert set(root_move._recorded(copy)) == {str(copy / ".haskap-worktrees" / "builder-a")}


# Checks that a path git wrote is compared in the system's own form: on Windows git's
#   "C:/..." becomes "C:\\..." (so it names an earlier place recorded with backslashes),
#   elsewhere it is left as it is.
def test_a_path_git_wrote_is_read_in_the_systems_own_form():
    if os.name == "nt":
        assert root_move._from_git("C:/data/root/copies/x/.git") == r"C:\data\root\copies\x\.git"
        assert root_move._names_old(root_move._from_git("C:/data/root/copies/x"), [r"C:\data\root"])
    else:
        assert root_move._from_git("/data/root/copies/x/.git") == "/data/root/copies/x/.git"


# Checks that ensure_home creates the root with config and state at mode 0700 and writes its
#   marker.
def test_ensure_home_makes_the_root_private(tmp_path, monkeypatch):
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "fresh"))
    home = root_move.ensure_home()
    assert home == tmp_path / "fresh"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert [_mode(home), _mode(home / "config"), _mode(home / "state")] == [0o700] * 3
    assert root_move.read_marker(home)["path"] == str(home)


# ------------------------------------------------------------------ the demo


# A folder is moved to a new name, never over one that is there (on every platform: Linux's
# renameat2, Windows' own rename).
def test_a_rename_never_replaces_what_is_there(tmp_path):
    import errno

    import pytest

    src, dst = tmp_path / "a", tmp_path / "b"
    src.mkdir()
    (src / "f").write_text("1", encoding="utf-8")
    root_move._rename_noreplace(src, dst)
    assert not src.exists() and (dst / "f").read_text(encoding="utf-8") == "1"
    other = tmp_path / "c"
    other.mkdir()
    with pytest.raises(OSError) as got:
        root_move._rename_noreplace(other, dst)
    assert got.value.errno == errno.EEXIST or isinstance(got.value, FileExistsError)
    assert other.is_dir() and (dst / "f").exists()
