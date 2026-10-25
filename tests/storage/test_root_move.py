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

import pytest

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
        (co / "setup.sh").write_text("#!/bin/sh\n")
        (co / "pyproject.toml").write_text("[project]\nname='x'\n")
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
    (repo / ".gitignore").write_text((ROOT / ".gitignore").read_text())
    (repo / "README.md").write_text("x\n")
    samples = ["haskap-data/config/provider-keys.json", "haskap-data/config/access-owner.json",
               "haskap-data/state/ui-8766.log", "haskap-data/state/claude-code/config/x.json",
               "haskap-data/copies/acme-1/.git/config", "haskap-data/copies/acme-1/src/a.py",
               "haskap-data/runs/run-1/audit.jsonl", "haskap-data/toolchains/uv/uv",
               "haskap-data/.haskap-root.json", "haskap-data/config/access.json.damaged-1"]
    for s in samples:
        (repo / s).parent.mkdir(parents=True, exist_ok=True)
        (repo / s).write_text("fake\n")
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
    (worktree / "work.txt").write_text("the builder's unfinished work\n")
    run = root / "runs" / "run-1"
    run.mkdir(parents=True)
    (run / "audit.jsonl").write_text(json.dumps({"event": "working_copy", "path": str(copy),
                                                 "origin": str(origin)}) + "\n")
    work = root / "state" / "claude-code" / "work"
    work.mkdir(parents=True)
    session = root / "state/claude-code/config/projects" / root_move._slug(str(work))
    session.mkdir(parents=True)
    (session / "sess-1.jsonl").write_text('{"type":"user"}\n')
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
    assert f"worktree {wt}" in _git(copy, "worktree", "list", "--porcelain").stdout
    assert _git(wt, "status", "--porcelain").stdout == "?? work.txt\n"
    origin = moved / "clones" / "acme" / "widgets"
    assert _git(copy, "remote", "get-url", "origin").stdout.strip() == str(origin)
    assert _git(copy, "fetch", "-q", "origin").returncode == 0
    assert [str(copy), "remote.origin.url", str(root / "clones/acme/widgets"), str(origin)] in \
        reloc["remotes"], "what the remote was is kept"
    assert (moved / "state/claude-code/config/projects" /
            root_move._slug(str(moved / "state/claude-code/work"))).is_dir()
    # Records still name where the run was; read, they name where it is.
    recorded = json.loads((moved / "runs/run-1/audit.jsonl").read_text())["path"]
    assert recorded == str(layout["copy"]) and paths.current_path(recorded) == copy
    handed = json.loads(storage.moves_env()[storage.MOVES_ENV])
    assert [str(root), str(moved)] in handed["relocated"]
    assert root_move.note_location()["relocations"] == m["relocations"], "found once"


# Checks that ensure_home creates the root with config and state at mode 0700 and writes its
#   marker.
def test_ensure_home_makes_the_root_private(tmp_path, monkeypatch):
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "fresh"))
    home = root_move.ensure_home()
    assert home == tmp_path / "fresh"
    assert [_mode(home), _mode(home / "config"), _mode(home / "state")] == [0o700] * 3
    assert root_move.read_marker(home)["path"] == str(home)


# ------------------------------------------------------------------ the demo

# Checks that, with no Haskap or XDG variable set, the installation's own root is refused
#   under a test; that scripts/demo_walkthrough.py keeps its sessions under the home's state
#   folder, outside the installation and the checkout; that a session's configuration loads
#   there; and that isolate_early moves every Haskap place into the session.
def test_the_demo_never_keeps_anything_in_the_installations_folder(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("demo_walkthrough",
                                                  ROOT / "scripts" / "demo_walkthrough.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    for name in [n for n in os.environ if n.startswith(("HASKAP_", "XDG_"))]:
        if name != "HASKAP_TOOLCHAINS":
            monkeypatch.delenv(name)
    installation = paths.default_home()
    # Named for the comparison only: under a test, using it is refused.
    with paths.reference_only():
        assert installation is not None and paths.haskap_home() == installation
    with pytest.raises(paths.RealDataRefused):
        paths.haskap_home()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    sessions = demo.sessions_root()
    assert installation not in sessions.parents and ROOT not in sessions.parents
    assert sessions == tmp_path / "home" / ".local" / "state" / "haskap-demo" / "sessions"
    # A session there holds the snapshots and archive of runs on the checkout:
    # its configuration loads (inside the checkout, both would be refused).
    from harness.config import load_config
    from tests.support.standin import write_config

    where = sessions / "8790-test"
    where.mkdir(parents=True)
    # The other roots are the installation's (this environment has no isolation): named only.
    with paths.reference_only():
        cfg = load_config(write_config(where), repo_path=ROOT)
    assert ROOT not in cfg.resolved_snapshot_root.parents
    assert ROOT not in cfg.resolved_archive_root.parents
    session = tmp_path / "session"
    saved = dict(os.environ)
    try:
        demo.isolate_early(session)
        for place in (paths.config_dir(), paths.state_dir(), paths.data_dir(), paths.cache_dir(),
                      paths.resolve("runs")):
            assert session in place.parents, place
    finally:
        os.environ.clear()
        os.environ.update(saved)
