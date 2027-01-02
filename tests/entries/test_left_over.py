# tests/entries/test_left_over.py
# Purpose: What a run could not clear away is cleared by a later one (harness.entries.left_over): its folder on a machine
#   that did not answer or when Haskap was killed, never one of a run that goes on; and the registry logins versions
#   before left there (harness.entries.remote_agent.old_logins).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import errno
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import left_over, remote, remote_agent
from tests.entries.test_key_forms import _ready
from tests.entries.test_remote_entries import machine, machine_root, on_machine  # noqa: F401


def _what(kind: str) -> list[dict]:
    return [n.what for n in left_over.gone(kind)]


def test_a_note_is_anothers_only_when_its_run_is_gone():
    kind = "test-notes"
    mine = left_over.note(kind, {"run": 1})
    assert _what(kind) == []
    mine.kept()
    assert _what(kind) == [{"run": 1}] == _what(kind)
    for one in left_over.gone(kind):
        one.done()
    assert _what(kind) == [] == list(left_over.folder(kind).iterdir())
    mine.done()


# Killed, a process leaves its note to the next one.
def test_a_killed_process_leaves_its_note():
    kind = "test-killed"
    code = (f"import time\nfrom harness.entries import left_over\nn = left_over.note({kind!r}, {{'run': 2}})\n"
            "print('on', flush=True)\ntime.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code],
                         stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[2], env=dict(os.environ))
    try:
        assert p.stdout.readline() == "on\n"
        assert _what(kind) == []
    finally:
        p.kill()
        p.wait()
    assert _what(kind) == [{"run": 2}]


class _Machine:
    def __init__(self, answers: bool = True) -> None:
        self.asked, self.answers, self.said = [], answers, {"stay": []}

    def _agent(self, *args, **_kw):
        if not self.answers:
            raise remote.RemoteRefused("the machine did not answer")
        self.asked.append(args)
        return SimpleNamespace(stdout=json.dumps(self.said).encode(), returncode=0)


def test_the_next_run_on_a_machine_clears_what_was_left_there(monkeypatch):
    monkeypatch.setattr(remote, "_LOOKED", set())
    mine = {"machine": "m7", "root": "/r", "run": "/r/runs/0123456789ab", "of": "Aider", "at": 0, "work": {"3": "/here/ws", "x": "y"}}
    live = left_over.note(remote.LEFT, {**mine, "run": "/r/runs/aaaaaaaaaaaa"})
    for what in (mine, {**mine, "machine": "m8"}, {**mine, "run": "/r/runs/../../home"}):
        left_over.note(remote.LEFT, what).kept()
    remote._cleared(_Machine(answers=False), "m7", "/r")
    there = _Machine()
    # (Its run goes on there: nothing is taken away under it, and its note stays.)
    there.said = {"goes_on": True}
    remote._cleared(there, "m7", "/r")
    assert remote._left_there("m7", "/r") == []
    there.said = {"stay": ["3", "9"]}
    remote._cleared(there, "m7", "/r")
    remote._cleared(there, "m7", "/r")
    assert there.asked == [("strip", mine["run"], "3"), ("old-logins", "/r"), ("strip", mine["run"], "3")]
    # It is there until it was brought here: one search at a time has it.
    for _ in range(2):
        (one,) = remote._left_there("m7", "/r")
        assert "/r/runs/0123456789ab/places/3 (of /here/ws)" in remote._work_left(one.what) and "Aider" in remote._work_left(one.what)
        assert remote._left_there("m7", "/r") == [] == remote._left_there("m8", "/r")
        remote._changed(one, {**one.what, "told": True})
    assert [(w["work"], w["told"]) for w in _what(remote.WORK)] == [({"3": "/here/ws"}, True)]
    for n in left_over.gone(remote.WORK):
        n.done()
    live.done()


# A machine's folder goes only when its run is over; one that goes on there, or that does not answer, is left to a later run.
def test_a_folder_whose_run_goes_on_is_left(monkeypatch):
    note = {"machine": "m9", "root": "/r", "run": "/r/runs/0123456789ab", "of": "Aider", "at": 0, "work": {"3": "/here/ws"}}
    for returncode, answers, left in ((0, True, []), (3, True, [{"3": "/here/ws"}]), (0, False, [{}])):
        m = _Machine(answers)
        if answers:
            m._agent = lambda *_a, returncode=returncode, **_k: SimpleNamespace(returncode=returncode)
        remote._clean(m, note["run"], left_over.note(remote.LEFT, note))
        mine = [n for n in left_over.gone(remote.LEFT) if n.what.get("machine") == "m9"]
        assert [n.what["work"] for n in mine] == left
        for n in left_over.gone(remote.LEFT):
            if n.what.get("machine") == "m9":
                n.done()
    remote._clean(_Machine(), note["run"], None)
    # (No room for a note: what was noted before stays, and with it the folder's work.)
    monkeypatch.setattr(left_over, "note", lambda *_a: (_ for _ in ()).throw(OSError("full")))
    assert remote._noted(SimpleNamespace(machine="m9", entry_name="x", project=None, results=None, spec=SimpleNamespace(mounts=[])), "/r", "/x") is None


# Of a run's folder that nobody fetched, only the work in it that the run changed stays, whatever the machine's clock says, and
#   all of it when nobody can tell.
def test_what_the_run_changed_stays_and_nothing_else(tmp_path, capsys):
    def made(name: str, change, began: bool = True) -> tuple[list[str], list[str]]:
        top = tmp_path / name
        for file in ("places/0/src/a.py", "places/0/b.py", "places/1/report.md", "places/2/docker/config.json", "login/passwd", "kit"):
            (top / file).parent.mkdir(parents=True, exist_ok=True)
            (top / file).write_text("x")
        (top / "places/0/to").symlink_to(tmp_path)
        if began:
            os.close(remote_agent._alive(str(top), make=True))
            remote_agent._note_start(str(top), ["0", "1"])
        change(top / "places")
        assert remote_agent.strip(str(top), ["0", "1", "7"]) == 0
        return json.loads(capsys.readouterr().out)["stay"], sorted(
            p.relative_to(top).as_posix() for p in top.rglob("*") if p.is_file() and p.name not in ("alive", "began"))

    def same_size_and_old(p: Path) -> None:
        (p / "0/src/a.py").write_text("y")
        os.utime(p / "0/src/a.py", (1, 1))

    both = ["places/0/b.py", "places/0/src/a.py"]
    assert made("edited", same_size_and_old) == (["0"], both)
    assert made("removed", lambda p: (p / "0/src/a.py").unlink()) == (["0"], both[:1])
    assert made("private", lambda p: (p / "2/docker/more").write_text("y")) == ([], [])
    assert made("told", lambda p: (p / "1/report.md").write_text("y")) == (["1"], ["places/1/report.md"])
    assert made("untouched", lambda p: None) == ([], []) == made("never-began", lambda p: None, began=False)
    assert made("no-marks", lambda p: (p.parent / "began").unlink()) == (["0", "1"], [*both, "places/1/report.md"])
    assert made("half-marks", lambda p: (p.parent / "began").write_text('{"0"')) == (["0", "1"], [*both, "places/1/report.md"])
    assert not (tmp_path / "untouched").exists() and tmp_path.exists()
    assert made("gone", lambda p: shutil.rmtree(p.parent)) == ([], [])


# Nothing goes while the run's agent lives there.
def test_nothing_goes_under_a_run_that_goes_on(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(remote_agent, "ENDS", 0.3)
    (tmp_path / "places" / "0").mkdir(parents=True)
    fd = remote_agent._alive(str(tmp_path), make=True)
    assert remote_agent.strip(str(tmp_path), []) == 0 and json.loads(capsys.readouterr().out) == {"goes_on": True}
    assert remote_agent.main(["clean", str(tmp_path)]) == 3 and (tmp_path / "places" / "0").is_dir()
    assert remote_agent._alive(str(tmp_path), make=True) is None
    os.close(fd)
    assert remote_agent.main(["clean", str(tmp_path)]) == 0 and not tmp_path.exists()


# A disk that knows no locks: runs go on there as before, a run's own end clears up, and what a cut-off one left stays.
@pytest.mark.parametrize("number", [errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOLCK])
def test_a_disk_without_locks(tmp_path, capsys, monkeypatch, number):
    import fcntl

    monkeypatch.setattr(fcntl, "flock", lambda *_a: (_ for _ in ()).throw(OSError(number, "no locks")))
    (tmp_path / "r" / "places" / "0").mkdir(parents=True)
    assert remote_agent._alive(str(tmp_path / "r"), make=True) == remote_agent.NO_LOCKS
    assert remote_agent.strip(str(tmp_path / "r"), ["0"]) == 0 and json.loads(capsys.readouterr().out) == {"goes_on": True}
    assert (tmp_path / "r" / "places" / "0").is_dir()
    assert remote_agent.main(["clean", str(tmp_path / "r")]) == 0 and not (tmp_path / "r").exists()


# A machine that cannot be reached as the run ends (``away``: how the next word to it fares), until ``away`` is emptied.
class _Gone(remote.LocalTransport):
    away: str = ""
    made: list = []     # noqa: RUF012 - (the folders in /tmp of a test that is killed)

    def run(self, command, **kw):
        what = {"pack", "clean", "strip"} & set(shlex.split(command))
        if self.away == "kill" and what:
            for d in self.made:
                shutil.rmtree(d, ignore_errors=True)
            os.kill(os.getpid(), signal.SIGKILL)
        if self.away == "lost" and what:
            return subprocess.CompletedProcess(command, 255, b"", b"no route to host")
        return super().run(command, **kw)


# Returns: The outcome of a run of Spec Kit, which writes in the project, on the machine at ``root``, from ``run``.
def _spec_kit(root: Path, run: Path, away: str = ""):
    run.mkdir()
    ws = run / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("# x\n")
    _Gone.away, real = away, remote.LocalTransport
    remote.LocalTransport = _Gone
    try:
        return on_machine(root, "spec-kit", run, workspace=ws, task="Set it up.\nintegration: claude\n", point="init")[0]
    finally:
        remote.LocalTransport = real


# The work of a run that was cut off is on the machine alone: it stays there, the rest goes, and the next run there brings it
#   into a folder of its own and says so, once.
@pytest.mark.skipif(not _ready("spec-kit"), reason="spec-kit is not installed here, or no sandbox")
@pytest.mark.parametrize("how", ["lost", "kill"])
def test_work_that_was_not_fetched_comes_with_the_next_run(machine, tmp_path, monkeypatch, how):  # noqa: F811
    _fresh(machine, monkeypatch)
    if how == "kill":
        code = ("import sys, tempfile\nfrom pathlib import Path\nfrom harness.entries import remote\nfrom harness.machines import placement\n"
                "from tests.entries import test_left_over as t\nreal = tempfile.mkdtemp\n"
                "tempfile.mkdtemp = lambda *a, **k: (t._Gone.made.append(real(*a, **k)), t._Gone.made[-1])[1]\nplacement.any_ready = lambda: ''\n"
                "remote.spool_dir = lambda: sys.argv[3]\nt._spec_kit(Path(sys.argv[1]), Path(sys.argv[2]), 'kill')")
        p = subprocess.run([sys.executable, "-c", code, str(machine), str(tmp_path / "one"), remote.spool_dir()], cwd=Path(__file__).parents[2],
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])}, check=False, capture_output=True, text=True, timeout=100)
        assert p.returncode == -signal.SIGKILL, p
    else:
        first = _spec_kit(machine, tmp_path / "one", "lost")
        assert "is still on the machine" in str(first.problems), first
    (left,) = (machine / "runs").iterdir()
    assert len(list((left / "places").iterdir())) > 2
    # (The next one is refused, so it tells nothing.)
    real = remote._run
    monkeypatch.setattr(remote, "_run", lambda *_a, **_k: (_ for _ in ()).throw(remote.RemoteRefused("it has no sandbox")))
    refused = _spec_kit(machine, tmp_path / "no")
    assert refused.status == "failed" and "cut off" not in str(refused.problems)
    monkeypatch.setattr(remote, "_run", real)
    assert {p.name for p in left.iterdir()} == {"places", remote_agent.BEGAN, remote_agent.ALIVE}
    second = _spec_kit(machine, tmp_path / "two")
    (told,) = [x for x in second.problems if "was cut off" in x]
    here = Path(re.search(rf"brought back now: (?:.*, )?(\S+) \(of {re.escape(str(tmp_path / 'one' / 'ws'))}\)", told)[1])
    assert second.status == "completed" and (here / ".specify").is_dir() and (here / "README.md").read_text() == "# x\n"
    assert not (tmp_path / "one" / "ws" / ".specify").exists()
    _gone_soon(lambda: list((machine / "runs").iterdir()) + _what(remote.WORK))
    third = _spec_kit(machine, tmp_path / "three")
    assert not [x for x in third.problems if "cut off" in x] and here.is_dir(), third
    shutil.rmtree(here.parent)


# Of a run that had accounts, whose keys never went there, it says what is where a file held one.
def test_what_is_said_of_keys_in_that_work(machine, tmp_path):  # noqa: F811
    def noted(keys):
        launch = SimpleNamespace(machine="m", entry_name="X", project=None, results=None, keys=keys,
                                 spec=SimpleNamespace(mounts=[]))
        one = remote._noted(launch, "/r", "/r/runs/0")
        one.done()
        return {**one.what, "work": {"0": "/p"}}

    some = SimpleNamespace(replacing=lambda: {"a-key-of-theirs": "PLACEHOLDER"})
    assert "a placeholder or nothing is in its place" in remote._work_left(noted(some))
    assert "in its place" not in remote._work_left(noted(None))


# One that cannot be brought yet is told of once, and tried again; one the person removed there is not told of.
@pytest.mark.skipif(not _ready("spec-kit"), reason="spec-kit is not installed here, or no sandbox")
def test_work_that_cannot_be_brought_yet(machine, tmp_path, monkeypatch):  # noqa: F811
    _fresh(machine, monkeypatch)
    _spec_kit(machine, tmp_path / "one", "lost")
    (left,) = (machine / "runs").iterdir()
    real = remote._brought
    monkeypatch.setattr(remote, "_brought", lambda *_a: None)
    told = [[x for x in _spec_kit(machine, tmp_path / n).problems if "cut off" in x] for n in ("two", "three")]
    assert len(told[0]) == 1 and str(left) in told[0][0] and told[1] == [] and left.is_dir()
    monkeypatch.setattr(remote, "_brought", real)
    shutil.rmtree(left)
    assert not [x for x in _spec_kit(machine, tmp_path / "four").problems if "cut off" in x]
    _gone_soon(lambda: _what(remote.WORK))


# (What is there of a cut-off run goes once its words are sent, so a moment after the outcome is here.)
def _gone_soon(left) -> None:
    until = time.monotonic() + 20
    while left() and time.monotonic() < until:
        time.sleep(0.1)
    assert not left()


# Forgets what other tests left on the machine at ``root``, there and here.
def _fresh(root: Path, monkeypatch) -> None:
    monkeypatch.setattr(remote, "_LOOKED", set())
    for old in (root / "runs").glob("*"):
        shutil.rmtree(old)
    for kind in (remote.LEFT, remote.WORK):
        for one in left_over.gone(kind):
            one.done()


# Fetching failed, the machine then answers, and the run had changed nothing: its folder goes, and nobody is sent there.
@pytest.mark.skipif(not _ready("spec-kit"), reason="spec-kit is not installed here, or no sandbox")
def test_a_run_that_changed_nothing_sends_nobody_there(machine, tmp_path, monkeypatch):  # noqa: F811
    for old in (machine / "runs").glob("*"):
        shutil.rmtree(old)
    monkeypatch.setattr(remote, "_work", lambda _launch: {})
    monkeypatch.setattr(remote.Machine, "fetch", lambda *_a: (_ for _ in ()).throw(remote.NotFetched("no route to host")))
    out = _spec_kit(machine, tmp_path / "one")
    assert out.status == "failed" and str(machine) not in str(out.problems) and not list((machine / "runs").iterdir()), out


def test_old_logins_go_and_nothing_else(tmp_path, monkeypatch):
    login = json.dumps({"auths": {"registry.example.com": {"auth": "bWU6cHc="}}})
    for run in ("old", "now"):
        for place, text, mode in (("0", login, 0o600), ("1", login, 0o644), ("2", json.dumps({"auths": {}, "x": 1}), 0o600)):
            file = tmp_path / "runs" / run / "places" / place / "docker" / "config.json"
            file.parent.mkdir(parents=True)
            file.write_text(text)
            file.chmod(mode)
    outside = tmp_path / "outside" / "docker"
    outside.mkdir(parents=True)
    (outside / "config.json").write_text(login)
    (outside / "config.json").chmod(0o600)
    (tmp_path / "runs" / "old" / "places" / "3").symlink_to(outside.parent)
    real = os.lstat
    monkeypatch.setattr(remote_agent, "OVER", -1)
    monkeypatch.setattr(remote_agent.os, "lstat", lambda p, **k: real(p, **k) if not str(p).endswith("/now") else (_ for _ in ()).throw(OSError()))
    assert remote_agent.old_logins(str(tmp_path)) == 0
    left = sorted(str(p.relative_to(tmp_path / "runs")) for p in (tmp_path / "runs").rglob("config.json"))
    assert left == [f"now/places/{n}/docker/config.json" for n in "012"] + [f"old/places/{n}/docker/config.json" for n in "12"]
    assert (outside / "config.json").is_file()


@pytest.mark.parametrize("text", ["", "{", "[]"])
def test_a_note_that_says_nothing_goes_after_a_while(text):
    kind = "test-empty"
    top = left_over.folder(kind)
    top.mkdir(parents=True, exist_ok=True)
    (top / "x.json").write_text(text)
    assert _what(kind) == [] and (top / "x.json").exists()
    os.utime(top / "x.json", (1, 1))
    assert _what(kind) == [] and not (top / "x.json").exists()
