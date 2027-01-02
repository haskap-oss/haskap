# tests/entries/test_key_files.py
# Purpose: The files of a run's own folder that hold a key of the person's go when the run is over (harness.entries.
#   key_files): however it ended, after a kill as the next run begins, once in the folders of earlier runs, and never
#   through a link, nor a file of the person's or of a run that goes on.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import homes, install, key_files, left_over, registry
from harness.entries import run as entry_run
from harness.entries.refusals import EntryRefused
from harness.host import cli
from tests.support import agent_programs, agent_runs

NAMES = ("docker/config.json", "config/*/auth.json*", "sealed.env", "over/*")
RUNNER = SimpleNamespace(key_files=NAMES)


@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "runs_root", lambda given="": tmp_path / "runs")
    return tmp_path / "runs"


# Writes each of ``names`` in ``top``.
def _write(top: Path, *names: str) -> None:
    for n in names:
        (top / n).parent.mkdir(parents=True, exist_ok=True)
        (top / n).write_text("MADEUP-key")


# Returns: The files and links in ``top``.
def _there(top: Path) -> list[str]:
    return sorted(p.relative_to(top).as_posix() for p in top.rglob("*") if p.is_symlink() or p.is_file())


def test_only_the_named_files_go(tmp_path, runs):
    s = tmp_path / "scratch"
    _write(s, "docker/config.json", "docker/other.json", "config/a/auth.json", "config/b/auth.json.corrupt", "config/auth.json",
           "sealed.env", "over/x", "over/deep/y", "deep/sealed.env")
    key_files.begin("one", RUNNER, s)
    key_files.also(s, "deep/sealed.env")
    key_files.over(RUNNER, s)
    assert _there(s) == ["config/auth.json", "docker/other.json", "over/deep/y"]
    assert not list(left_over.folder(key_files.KIND).glob("*.json"))
    # (One with nothing named leaves no note.)
    key_files.begin("two", SimpleNamespace(), s)
    assert not list(left_over.folder(key_files.KIND).glob("*.json"))


# A run may have put a link in a folder's or a file's place: the person's own behind it stays.
def test_nothing_behind_a_link_goes(tmp_path, runs):
    mine, s = tmp_path / "mine", tmp_path / "scratch"
    _write(mine, "config.json", "a/auth.json", "x", "env")
    s.mkdir()
    for name, to in (("docker", mine), ("config", mine), ("over", mine), ("sealed.env", mine / "env")):
        (s / name).symlink_to(to)
    key_files.over(RUNNER, s)
    assert _there(mine) == ["a/auth.json", "config.json", "env", "x"]
    assert not (s / "sealed.env").is_symlink()              # (The link itself may go.)
    whole = tmp_path / "linked"
    whole.symlink_to(mine)
    assert not key_files.remove(whole, ["env", "x"]) and _there(mine) == ["a/auth.json", "config.json", "env", "x"]


# Haskap killed in the middle of a run: the next run of any entry takes its files away, and none of a run that goes on.
def test_after_a_kill_the_next_run_does_it(tmp_path, runs):
    s, on = tmp_path / "killed", tmp_path / "on"
    code = ("import sys, time\nfrom pathlib import Path\nfrom types import SimpleNamespace\nfrom harness.entries import key_files\n"
            "s = Path(sys.argv[1])\ns.mkdir()\nkey_files.begin('one', SimpleNamespace(key_files=('sealed.env',)), s)\n"
            "(s / 'sealed.env').write_text('MADEUP-key')\nprint('on', flush=True)\ntime.sleep(60)")
    both = [subprocess.Popen([sys.executable, "-c", code, str(at)], stdout=subprocess.PIPE, text=True,
                             cwd=Path(__file__).parents[2], env=dict(os.environ)) for at in (s, on)]
    try:
        assert [p.stdout.readline() for p in both] == ["on\n"] * 2
        both[0].kill()
        both[0].wait()
        key_files.begin("another", SimpleNamespace(), tmp_path / "later")
        assert (_there(s), _there(on)) == ([], ["sealed.env"])
    finally:
        for p in both:
            p.kill()
            p.wait()


# Makes a run's folder ``name`` in ``runs``, whose step "scan" was of entry ``entry``, driven by process ``pid``.
def _run(runs: Path, name: str, entry: str, pid: int = 0) -> Path:
    host = runs / name / "host"
    host.mkdir(parents=True)
    (host / "workflow.json").write_text(json.dumps({"nodes": [{"id": "scan", "entry": entry}, {"id": "other-2", "entry": "x"}]}))
    (host / "run.json").write_text(json.dumps({"run_id": name}))
    (host / "live.json").write_text(json.dumps({"pid": pid or 2**22 + 1}))
    for step in ("scan-1", "scan-2-1", "other-2-1"):
        _write(host / "nodes" / step / "scratch", "sealed.env")
    _write(host / "nodes" / "scan-1" / "workspace", "sealed.env", "scratch/sealed.env")
    return host


# What versions before left in the folders of earlier runs goes once, as the first run of its entry begins.
def test_earlier_runs_are_cleared_once(tmp_path, runs):
    old, others, now = _run(runs, "old", "three"), _run(runs, "others", "four"), _run(runs, "now", "three", os.getpid())
    stays = ["nodes/other-2-1/scratch/sealed.env", "nodes/scan-1/workspace/scratch/sealed.env", "nodes/scan-1/workspace/sealed.env"]

    def left(host: Path) -> list[str]:
        return [n for n in _there(host) if n.endswith("sealed.env")]

    def begin() -> None:
        key_files.begin("three", RUNNER, tmp_path / "scratch")
        key_files.over(RUNNER, tmp_path / "scratch")

    everything = left(others)
    begin()
    assert left(old) == stays and left(others) == everything == left(now)
    # (One that went on is looked at again, until none is left; after that no folder is read.)
    (now / "live.json").write_text(json.dumps({"pid": 2**22 + 1}))
    begin()
    assert left(now) == stays
    _write(old / "nodes" / "scan-1" / "scratch", "sealed.env")
    begin()
    assert len(left(old)) == len(stays) + 1


class _Stand(agent_runs.Stand):

    def __init__(self, how: str, controls) -> None:
        super().__init__()
        self.how, self.controls = how, controls

    def step(self, body):
        if body.get("tools") and self.how == "stop":
            self.controls.stop.set()
            time.sleep(6)
        elif body.get("tools") and self.how == "time":
            time.sleep(25)
        return "ENDED"


# A whole run, its adapter writing a key: gone however it ended.
@pytest.mark.parametrize("how", ["itself", "stop", "time", "refused"])
def test_gone_however_the_run_ended(tmp_path, monkeypatch, runs, how):
    pi = entry_run.load_runner(registry.get("pi"))
    if install.installed(registry.get("pi")) is None:
        pytest.skip("pi is not installed here")

    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    real, seen = pi.prepare, []

    def prepare(ctx):
        plan = real(ctx)
        _write(ctx.scratch, "sealed.env", "other")
        seen.append(ctx.scratch)
        if how == "refused":
            raise ValueError("the test says no")
        return plan

    monkeypatch.setattr(pi, "key_files", ("sealed.env",), raising=False)
    monkeypatch.setattr(pi, "prepare", prepare)
    monkeypatch.setattr(entry_run, "load_runner", lambda _e: pi)
    agent_programs.git_that_tells(tmp_path / "a" / "ws")
    controls = entry_run.Controls()
    args = {"stop": {"controls": controls}, "time": {"timeout_s": 8}}.get(how, {})
    def run():
        return agent_runs.run("pi", "change", tmp_path / "a", "Go\n", _Stand(how, controls), via=agent_runs.ANTHROPIC, **args)[0]

    if how == "refused":
        with pytest.raises(EntryRefused, match="the test says no"):
            run()
    else:
        out = run()
        assert (how == "itself") == (out.status == "completed"), out
    (scratch,) = seen
    assert (scratch / "other").is_file() and not (scratch / "sealed.env").exists()


# Every adapter names files of the run's own folder alone.
def test_what_the_adapters_name():
    named = {e.id: key_files.named(r) for e in registry.entries().values() if (r := _runner(e)) is not None}
    assert {k for k, v in named.items() if v} >= {
        "trivy", "browser-use", "codex-security", "spec-kit", "videolingo", "strix", "paper-qa", "gpt-researcher", "duckdb", "hermes-agent"}
    for names in named.values():
        for n in names:
            assert n and not n.startswith("/") and ".." not in n.split("/") and n.split("/")[0] != "*", n


def _runner(entry):
    try:
        return entry_run.load_runner(entry)
    except Exception:  # noqa: BLE001 - (one whose programs are not here)
        return None


# The keys goose types into its own configuration: each run's own, never in the home its runs share.
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="goose's own command line is for Linux")
def test_gooses_keys_are_each_runs_own(tmp_path, monkeypatch):
    from adapters.goose_adapter import kept

    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    home = homes.home("goose")
    file = home / "config" / "goose" / "secrets.yaml"
    _write(home, "config/goose/secrets.yaml", "config/goose/config.yaml")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    config, _, writes = kept.linked(home, tmp_path / "a", True)
    assert config in writes and os.readlink(file) == kept.OWN_SECRETS
    inode = os.lstat(file).st_ino
    copy, _, _ = kept.linked(home, tmp_path / "b", False)   # (A second one meanwhile does not take it away.)
    kept.forget_keys(home)
    assert os.lstat(file).st_ino == inode and _there(copy) == ["goose/config.yaml"]
    # (Saved over the link, as a new file renamed to it: gone as that run ends, and as the next one begins.)
    _write(home, "new")
    os.replace(home / "new", file)
    kept.forget_keys(home)
    assert os.readlink(file) == kept.OWN_SECRETS
    # (Where no link can be: the file goes as each run begins and ends.)
    monkeypatch.setattr(sys, "platform", "win32")
    real = os.readlink

    # (As on Windows, where no link is read from a folder held open.)
    def readlink(path, *, dir_fd=None):
        if dir_fd is not None:
            raise NotImplementedError("dir_fd unavailable on this platform")
        return real(path)

    monkeypatch.setattr(os, "readlink", readlink)
    kept.forget_keys(home)
    _write(home, "new")
    os.replace(home / "new", file)
    kept.forget_keys(home)
    assert not os.path.lexists(file)
