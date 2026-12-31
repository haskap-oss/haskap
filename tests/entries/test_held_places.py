# tests/entries/test_held_places.py
# Purpose: Checks that a place a jail is given is the one Haskap checked, whatever a program of
#   another jail puts in its place before the jail is made (harness.runtime.jail.hold): each test
#   swaps the folder for a link to the person's files at the moment the jail is started (or its
#   covers made). Nothing of the person's is read, written or made, with a bubblewrap that binds by
#   a descriptor and with an older one (harness.runtime.held_check); a jail given folders nobody
#   changes works as ever, its descriptors not seen inside it.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where bubblewrap cannot start one.

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from harness.entries import broker, install
from harness.paths import harness_root
from harness.runtime import anchored, browser_relay, jail, memory_limit
from tests.entries.test_agent_jails import _entry_dir
from tests.entries.test_manifest_and_registry import _m
from tests.entries.test_run_entry import _bwrap_works

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a Linux jail's mounts"),
    pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here")]


# A run whose writable folder ``work`` another jail writes in, its agent's folder ``review`` in it,
# the person's own folder, and what starts a jail of the run's entry given a plan's places.
@pytest.fixture
def run(tmp_path, monkeypatch):
    # (The person's folder has the shorter path, as a home has.)
    co, inst, work, person = (tmp_path / n for n in ("co", "inst", "the-run/work", "me"))
    (co / "adapters").mkdir(parents=True)
    shutil.copytree(harness_root() / "adapters" / "_shared", co / "adapters" / "_shared")
    (co / "adapters" / "index.yaml").write_text(yaml.safe_dump({"entries": ["echo-agent"]}),
                                                encoding="utf-8")
    _entry_dir(co, "echo-agent", _m(compute={"platforms": [install.platform_key()]}),
               "RUNNER = None\n", {})
    for d in (inst, work / "review", person):
        d.mkdir(parents=True)
    (person / "own.txt").write_text("private", encoding="utf-8")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    ptmp = Path(tempfile.mkdtemp(prefix="hhp-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path / "the-run"],
                      base=co).start()

    # Returns: (how it ended: "exited" or "refused", what it printed or why).
    def launch(script: str, **plan) -> tuple[str, str]:
        plan = {"argv": ["/bin/sh", "-c", script], "env": {}, "chdir": str(inst),
                "ro": [str(inst)], "rw": [str(work / "review")], **plan}
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(60)
            s.connect(str(b.path))
            f = s.makefile("rwb", buffering=0)
            f.write(json.dumps({"op": "launch", "entry": "echo-agent", "stream": True,
                                "plan": plan}).encode() + b"\n")
            out = ""
            for line in f:
                e = json.loads(line)
                if e["event"] == "refused":
                    return "refused", e["reason"]
                if e["event"] == "out":
                    import base64

                    out += base64.b64decode(e["data"]).decode()
                if e["event"] == "exited":
                    return "exited", out
        raise AssertionError("no answer")

    # What a program of the other jail does: puts a link to the person's folder in review's place.
    def swap() -> None:
        if not (work / "moved").exists():
            os.rename(work / "review", work / "moved")
            (work / "review").symlink_to(person)

    # Swaps at the moment ``module`` starts a process.
    def at_start(module) -> None:
        real = subprocess.Popen

        def popen(*a, **k):
            swap()
            return real(*a, **k)

        monkeypatch.setattr(module, "subprocess", SimpleNamespace(
            **{n: getattr(subprocess, n) for n in subprocess.__all__ if n != "Popen"}, Popen=popen))

    try:
        yield SimpleNamespace(launch=launch, swap=swap, at_start=at_start, work=work,
                              person=person, review=work / "review")
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)


def _untouched(run) -> None:
    assert [p.name for p in run.person.iterdir()] == ["own.txt"]
    assert (run.person / "own.txt").read_text(encoding="utf-8") == "private"


STEAL = "cat {0}/own.txt; echo planted > {0}/planted.txt"


# Its folder swapped for a link once checked: it has the folder that was checked, not the person's.
def test_a_folder_swapped_as_its_jail_starts_is_the_one_checked(run):
    run.at_start(broker)
    how, said = run.launch(STEAL.format(run.review))
    _untouched(run)
    assert "private" not in said
    if jail.binds_by_fd(shutil.which("bwrap")):
        assert how == "exited"
        assert (run.work / "moved" / "planted.txt").read_text(encoding="utf-8") == "planted\n"


# The same with a bubblewrap that binds by name alone: it is not started.
def test_an_older_bubblewraps_jail_does_not_start_in_another_folder(run, monkeypatch):
    monkeypatch.setattr(jail, "binds_by_fd", lambda program: False)
    assert run.launch("echo mine > mine.txt; cat mine.txt",
                      chdir=str(run.review)) == ("exited", "mine\n")
    run.at_start(broker)
    how, said = run.launch(STEAL.format(run.review))
    _untouched(run)
    assert "private" not in said and how == "exited"
    assert not (run.work / "moved" / "planted.txt").exists()


# Swapped before it is checked, or between that and its start: refused.
def test_a_folder_that_is_a_link_is_refused(run, monkeypatch):
    real = jail.hold

    def late(layout, roots=()):
        run.swap()
        return real(layout, roots)

    monkeypatch.setattr(jail, "hold", late)
    for _ in range(2):
        how, _why = run.launch(STEAL.format(run.review))
        assert how == "refused"
    _untouched(run)


# The empty folders made for what a jail must see empty are made in the folder checked, and only
# they are removed when it ends.
def test_no_cover_is_made_through_a_link(run, monkeypatch):
    real = broker._covers

    def covers(*a, **k):
        got = real(*a, **k)
        run.swap()
        return got

    monkeypatch.setattr(broker, "_covers", covers)
    how, _said = run.launch("true", hidden=[str(run.review / "deep" / "er")])
    assert how == "refused"
    _untouched(run)


# Places nobody changes: written and covered as ever, no descriptor of theirs left in the jail, and no
# memory limit asked for one that is no container.
def test_a_jail_works_as_before_with_its_places_held(run, monkeypatch):
    monkeypatch.setattr(memory_limit, "problem", lambda: "no limit is needed here")
    (run.review / "sealed").mkdir()
    (run.review / "sealed" / "f").write_text("s", encoding="utf-8")
    how, said = run.launch(
        f"cd {run.review}; echo a > a; echo b 2>/dev/null > sealed/g; cat sealed/f; ls gone; "
        "ls -l /proc/self/fd | grep -c review",
        hidden=[str(run.review / "gone")], sealed=[str(run.review / "sealed")])
    assert (how, said) == ("exited", "s0\n")
    assert sorted(p.name for p in run.review.iterdir()) == ["a", "sealed"]
    assert not (run.review / "sealed" / "g").exists()


# Held places: a folder this jail itself writes holds those inside it too; nothing else is held.
def test_what_is_held(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "c").mkdir()
    (tmp_path / "a" / "out").symlink_to(tmp_path / "c")
    a, c = tmp_path / "a", tmp_path / "c"
    got = jail.hold(jail.JailSpec(chdir=a, mounts=(jail.rw(a), jail.ro(a / "b"), jail.ro(c))))
    try:
        assert [h.source for h in got.held] == [str(a), str(a / "b")]
        assert [os.readlink(f"/proc/self/fd/{fd}") for fd in jail.held_fds(got)] == [
            str(a), str(a / "b")]
        cmd = jail.argv(got, ["/bin/true"], missing=RuntimeError())
        if jail.binds_by_fd(shutil.which("bwrap")):
            at = cmd.index("--ro-bind-fd")
            assert cmd[at:at + 3] == ["--ro-bind-fd", str(got.held[1].fd), str(a / "b")]
        assert jail.by_fd(got, [*jail.rw(a), *jail.ro(c)]) == [
            "--bind-fd", str(got.held[0].fd), str(a), *jail.ro(c)]
        assert ("--ro-bind", str(c), str(c)) in list(zip(cmd, cmd[1:], cmd[2:], strict=False))
    finally:
        assert jail.release(got).held == ()
    with pytest.raises(anchored.UnsafePath):
        jail.hold(jail.JailSpec(chdir=a, mounts=(jail.rw(a), jail.ro(a / "out"))))
    # A place bound twice has a descriptor for each: bubblewrap closes one as it binds it.
    twice = (jail.ro(a / "b"), jail.ro(a / "b"))
    got = jail.hold(jail.JailSpec(chdir=a, mounts=twice), [a])
    once, again = jail.held_fds(got)
    opts = [x for m in twice for x in m]
    assert [x for x in jail.by_fd(got, opts) if x.isdigit()] == [str(once), str(again)]
    with pytest.raises(ValueError, match="more often"):
        jail.by_fd(got, [*opts, *twice[0]])
    jail.release(got)
    # Its way out's socket too; a place covered by a later one is not looked for in the jail.
    way = jail.Forward(socket=a / "way.sock", forwarder=Path(jail.__file__), port=1, python="x")
    way.socket.touch()
    got = jail.hold(jail.JailSpec(chdir=a, forward=way, mounts=(
        jail.ro(a / "b"), jail.tmpfs(a / "b"))), [a])
    assert [(h.source, h.seen) for h in got.held] == [(str(a / "b"), False),
                                                      (str(way.socket), True)]
    jail.release(got)


# A link put in the place of a checked folder is refused where it leads to another entry's folder too, though
# that one is among the folders runs write.
def test_a_link_to_another_entrys_folder_is_refused(tmp_path):
    homes = tmp_path / "entry-homes"
    mine, other = homes / "one" / "kept", homes / "other" / "kept"
    mine.mkdir(parents=True)
    other.mkdir(parents=True)
    spec = jail.JailSpec(chdir=mine, mounts=(jail.rw(mine),))
    jail.release(jail.hold(spec, [homes]))
    mine.rename(homes / "one" / "aside")
    mine.symlink_to(other)
    with pytest.raises(anchored.UnsafePath):
        jail.hold(spec, [homes])
    # So is one on the way to it.
    mine.unlink()
    (homes / "one" / "aside").rmdir()
    (homes / "one").rmdir()
    (homes / "one").symlink_to(homes / "other")
    with pytest.raises(anchored.UnsafePath):
        jail.hold(spec, [homes])


# The folder an entry's browser puts its downloads in, swapped as the browser's jail starts.
@pytest.mark.skipif(bool(memory_limit.problem()), reason="no memory limit can be set here")
def test_a_browsers_downloads_folder_is_the_one_checked(run, tmp_path, monkeypatch):
    program = tmp_path / "browser" / "chrome"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\n{STEAL.format(run.review)}\n", encoding="utf-8")
    program.chmod(0o755)
    run.at_start(browser_relay)
    monkeypatch.setattr(browser_relay, "START_TIMEOUT", 3)
    with pytest.raises(browser_relay.BrowserError):
        browser_relay.BrowserService(program, record=None, downloads=run.review).start()
    _untouched(run)


# The profile an entry's browser keeps, a link to the person's folder put in its place once it was checked, or while
# it is made: the browser is not started with it, and the person's folder is as it was.
@pytest.mark.skipif(bool(memory_limit.problem()), reason="no memory limit can be set here")
@pytest.mark.parametrize("moved", [False, True], ids=["", "moved"])
@pytest.mark.parametrize("when", ["checked", "made"])
def test_a_browsers_kept_profile_is_the_one_checked(run, tmp_path, monkeypatch, when, moved):
    homes = tmp_path / "data" / "entry-homes"
    homes.mkdir(parents=True)
    # (The person may have put the home on another disk, with a link in its place.)
    home = tmp_path / "disk" / "echo-agent" if moved else homes / "echo-agent"
    home.mkdir(parents=True)
    if moved:
        (homes / "echo-agent").symlink_to(home)
    program = tmp_path / "inst" / "chrome"
    program.write_text("#!/bin/sh\nfor a; do case $a in --user-data-dir=*) echo planted > ${a#*=}/planted.txt;; esac; done\n",
                       encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(broker, "_homes", lambda entry: [home])
    monkeypatch.setattr(broker, "_needs", lambda manifest: ("browser",))
    entry = SimpleNamespace(id="echo-agent", manifest=SimpleNamespace(
        name="Echo", sandbox=SimpleNamespace(browser="chrome", home=True)))
    monkeypatch.setattr(broker.registry, "get", lambda *a: entry)
    monkeypatch.setattr(browser_relay, "START_TIMEOUT", 3)
    profile = home / "profile"

    def swap() -> None:
        profile.rename(home / "aside")
        profile.symlink_to(run.person)

    # (Whatever makes the folder: another run swaps it right afterwards.)
    def then_swapped(real):
        def made(*a, **k):
            got = real(*a, **k)
            if when == "made" and profile.is_dir() and not profile.is_symlink():
                swap()
            return got
        return made

    monkeypatch.setattr(anchored, "folder", then_swapped(anchored.folder))
    monkeypatch.setattr(broker.file_lock, "mkdir_private", then_swapped(broker.file_lock.mkdir_private))
    downloads = tmp_path / "the-run" / "downloads"
    downloads.mkdir()
    ptmp = Path(tempfile.mkdtemp(prefix="hhp-", dir="/tmp"))       # (a socket's path is short)
    b = broker.Broker(ptmp / "unused.sock", private_tmp=ptmp, writable=[tmp_path / "the-run"])
    monkeypatch.setattr("harness.paths.data_dir", lambda: tmp_path / "data")
    service = b.browser_for({"entry": "echo-agent", "browser": {"downloads": str(downloads),
                                                                "profile": str(profile)}})
    if when == "checked":
        swap()
    try:
        with pytest.raises(browser_relay.BrowserError):
            service.start()
    finally:
        shutil.rmtree(ptmp, ignore_errors=True)
    _untouched(run)


# A link in the folder of the homes that leads round to itself takes nothing away from the other homes.
def test_a_link_to_itself_among_the_homes_is_left_out(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.paths.data_dir", lambda: tmp_path)
    kept, disk = tmp_path / "entry-homes", tmp_path / "disk"
    kept.mkdir()
    disk.mkdir()
    (kept / "round").symlink_to(kept / "round")
    (kept / "moved").symlink_to(disk)
    ptmp = tmp_path / "p"
    ptmp.mkdir()
    roots = broker.Broker(ptmp / "s", private_tmp=ptmp, writable=[])._shared_roots()
    assert disk in roots and kept in roots
