# tests/entries/test_links_back.py
# Purpose: What comes back from another machine when links in it, or in the person's own place here, lead out of that place:
#   the person's own links stay as they are, whatever came back in their place; a new one that leads out is left out and
#   named; all else comes back; nothing is ever written, read or removed through a link.
# Used by: pytest

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.entries import brought_home, remote, remote_agent
from harness.machines import placement, vm_session
from tests.entries import test_remote_entry as entry
from tests.entries.test_remote_entry import _archive, _Packs

DIR, FILE, LINK, PIPE = tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.SYMTYPE, tarfile.FIFOTYPE


@pytest.fixture(autouse=True)
def _nothing_kept_after():
    yield
    for d in Path(remote.spool_dir()).glob("hx-kept-*"):
        shutil.rmtree(d)


# The person's project, with links of theirs to data on another disk.
@pytest.fixture
def here(tmp_path):
    (tmp_path / "disk" / "sub").mkdir(parents=True)
    (tmp_path / "disk" / "big.csv").write_text("mine")
    at = tmp_path / "project"
    (at / "deep" / "er").mkdir(parents=True)
    (at / "work.txt").write_text("old")
    (at / "deep" / "f").write_text("old")
    os.symlink(tmp_path / "disk", at / "data")
    os.symlink("../disk/sub", at / "beside")
    os.symlink("../../../disk", at / "deep" / "er" / "far")
    os.symlink("data/sub", at / "through")
    os.symlink("./work.txt", at / "inside")
    return at


# What the folder at ``at`` holds: each file's text, each link's target.
def _tree(at: Path) -> dict[str, str]:
    out = {}
    for d, folders, files in os.walk(at):
        for n in [*folders, *files]:
            p = Path(d) / n
            out[p.relative_to(at).as_posix()] = (
                "-> " + os.readlink(p) if p.is_symlink() else "/" if p.is_dir() else p.read_text())
    return out


# Brings ``there`` (the machine's copy) back to ``here``, as a run does. Returns: What the person is told.
def _back(there, here, tmp_path, kept=(), sent=None, m=None) -> str:
    into = tmp_path / f"into{len(list(tmp_path.glob('into*')))}"
    into.mkdir()
    m = m or remote.Machine(remote.LocalTransport(), root=str(tmp_path / "root"))
    left = m.fetch([str(there)], into, {0: list(kept)} if kept else None)
    return "\n".join(remote.mirror(into / "0", here, tuple(kept), left.get(0, ()), sent))


def test_the_persons_own_links_cost_nothing_and_stay(here, tmp_path):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    was = _tree(here)
    (there / "work.txt").write_text("new")
    (there / "deep" / "er" / "more").write_text("more")
    os.symlink("deep/er/more", there / "new")
    assert _back(there, here, tmp_path) == ""
    assert _tree(here) == {**was, "work.txt": "new", "deep/er/more": "more", "new": "-> deep/er/more"}
    assert _tree(tmp_path / "disk") == {"sub": "/", "big.csv": "mine"}
    # Both are the same again, so nothing is sent a second time.
    assert remote.tree_digest(here) == remote_agent.tree_digest(there)


def test_what_the_links_lead_to_was_not_there_and_the_person_is_told(here, tmp_path):
    there = tmp_path / "there"
    os.symlink("/usr/bin/env", here / "system")
    os.symlink(here / "deep", here / "whole")
    os.symlink("/nowhere/at/all", here / "dead")
    shutil.copytree(here, there, symlinks=True)
    said = _back(there, here, tmp_path, sent=[])
    assert said == ("What these links of the project lead to was not sent to the machine, so the run there worked without it: "
                    "beside, data, deep/er/far and through.")
    # What the run had there too is not missed.
    assert _back(there, here, tmp_path, sent=[tmp_path / "disk"]) == ""


@pytest.mark.parametrize("how", ["link", "file", "folder", "gone", "other-link", "inside-link"])
def test_a_link_of_the_person_stays_whatever_came_in_its_place(here, tmp_path, how):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    was = _tree(here)
    (there / "work.txt").write_text("new")
    for name in ("data", "deep/er/far"):
        (there / name).unlink()
        if how == "file":
            (there / name).write_text("result")
        elif how == "folder":
            (there / name).mkdir()
            (there / name / "big.csv").write_text("result")
        elif how == "other-link":
            os.symlink("/etc/passwd", there / name)
        elif how == "inside-link":
            os.symlink("work.txt" if name == "data" else "../f", there / name)
        elif how == "link":
            os.symlink(os.readlink(here / name), there / name)
    said = _back(there, here, tmp_path)
    assert _tree(here) == {**was, "work.txt": "new"}
    assert _tree(tmp_path / "disk") == {"sub": "/", "big.csv": "mine"}
    assert ("data" in said and "deep/er/far" in said) == (how != "link"), said
    if how in ("file", "folder"):
        kept, = Path(remote.spool_dir()).glob("hx-kept-*")
        end = "/big.csv" if how == "folder" else ""
        assert str(kept) in said
        assert (kept / f"data{end}").read_text() == (kept / f"deep/er/far{end}").read_text() == "result"


@pytest.mark.parametrize("how", ["gone", "file", "link"])
def test_a_folder_that_holds_such_a_link_stays_for_it(here, tmp_path, how):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    shutil.rmtree(there / "deep")
    if how == "file":
        (there / "deep").write_text("result")
    elif how == "link":
        os.symlink("work.txt", there / "deep")
    said = _back(there, here, tmp_path)
    assert os.readlink(here / "deep" / "er" / "far") == "../../../disk" and "deep" in said
    # (Of a folder that is gone there, all else goes here too.)
    assert (here / "deep" / "f").exists() == (how != "gone")
    if how == "file":
        kept, = Path(remote.spool_dir()).glob("hx-kept-*/deep")
        assert kept.read_text() == "result"


def test_a_new_link_that_leads_out_is_left_out_and_named(here, tmp_path):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    was = _tree(here)
    (there / "work.txt").write_text("new")
    for name, to in {"a": "/etc/passwd", "b": "../x", "c": ".", "d": "c/../x", "e": "data/sub", "f": "e", "ok": "deep/f",
                     "round": "round", "deep/up": "../..", "dangling": "deep/none"}.items():
        os.symlink(to, there / name)
    # One in the place of a folder of the person's: that stays.
    (here / "mine").mkdir()
    (here / "mine" / "m").write_text("m")
    os.symlink("/etc", there / "mine")
    said = _back(there, here, tmp_path)
    assert _tree(here) == {**was, "work.txt": "new", "c": "-> .", "ok": "-> deep/f", "dangling": "-> deep/none",
                           "mine": "/", "mine/m": "m"}
    assert said == ("Left out of what came back from the machine, since they are links that lead out of project: "
                    "a, b, d, deep/up, e and 3 more.")
    # The next run is sent what is here, not what was there.
    assert remote.tree_digest(here) != remote_agent.tree_digest(there)


# The person's own link is gone there, so a new one through it seems to stay inside.
def test_a_new_link_through_a_link_that_stays_is_left_out(here, tmp_path):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    (there / "data").unlink()
    (there / "through").unlink()
    (there / "data").mkdir()
    (there / "data" / "sub").mkdir()
    os.symlink("data/sub", there / "sly")
    os.symlink("deep/../data", there / "sly2")
    said = _back(there, here, tmp_path)
    assert not os.path.lexists(here / "sly") and not os.path.lexists(here / "sly2")
    assert "links that lead out of project: sly and sly2." in said


def test_pipes_are_left_out_and_named(here, tmp_path):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    (there / "work.txt").write_text("new")
    os.mkfifo(there / "deep" / "pipe")
    said = _back(there, here, tmp_path)
    assert (here / "work.txt").read_text() == "new" and "deep/pipe" in said
    assert not os.path.lexists(here / "deep" / "pipe")


# Links that lead to each other twice each: followed one by one this would take for ever.
def test_a_chain_of_links_takes_no_time(here, tmp_path):
    there = tmp_path / "there"
    there.mkdir()
    (there / "l0").mkdir()
    for n in range(1, 60):
        os.symlink(f"l{n - 1}/../l{n - 1}", there / f"l{n}")
    _back(there, here, tmp_path)
    assert (here / "l1").is_symlink() and (here / "l4").is_symlink()
    assert not os.path.lexists(here / "l59")


# An archive made by hand, where a link stands in the way of a file: the file goes in a folder of its own, never through it.
@pytest.mark.parametrize("to", ["/etc", "../disk", "deep", "../../1"])
def test_nothing_is_unpacked_through_a_link(here, tmp_path, to):
    archive = _archive([("0", DIR, ""), ("0/deep", DIR, ""), ("0/l", LINK, to), ("0/l/planted", FILE, "x"), ("1", DIR, ""),
                        ("0/deep/p", PIPE, "")])
    into = tmp_path / "into"
    into.mkdir()
    left = remote.Machine(_Packs(archive), root="/nowhere").fetch(["/a", "/b"], into)
    assert (into / "0" / "l" / "planted").read_text() == "x" and not (into / "0" / "l").is_symlink()
    assert sorted((rel, brought_home.leads_to(is_)) for rel, is_ in left[0]) == [("deep/p", ""), ("l", to)]
    assert list((into / "1").iterdir()) == [] and list((into / "0" / "deep").iterdir()) == []
    assert _tree(tmp_path / "disk") == {"sub": "/", "big.csv": "mine"}


# A folder here that is exchanged for a link, before or after it was looked at: nothing goes through it.
@pytest.mark.parametrize("when", ["a", "z"])
def test_a_folder_exchanged_for_a_link_is_not_written_through(here, tmp_path, monkeypatch, when):
    got = tmp_path / "got"
    shutil.copytree(here, got, symlinks=True)
    for name in ("data", "beside", "deep/er/far", "through"):
        (got / name).unlink()
    (got / "deep" / "planted").write_text("x")
    (got / when).write_text("x")
    from harness.runtime import file_lock

    real = file_lock.rmtree_at

    # (Called while the project itself is put back, before the folders in it are gone into.)
    def exchanged(name, fd):
        os.rename(here / "deep", tmp_path / "deep-was")
        os.symlink(tmp_path / "disk", here / "deep")
        real(name, fd)
    monkeypatch.setattr(file_lock, "rmtree_at", exchanged)
    (here / when).mkdir()
    if when == "a":
        remote.mirror(got, here)
        assert (here / "deep" / "planted").read_text() == "x" and not (here / "deep").is_symlink()
    else:
        with pytest.raises(OSError):
            remote.mirror(got, here)
    assert _tree(tmp_path / "disk") == {"sub": "/", "big.csv": "mine"}


# The instance's way: the same, and its fingerprints agree though links are left out.
def test_what_an_instance_wrote_comes_back_but_for_the_links(here, tmp_path):
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True)
    was = _tree(here)
    (there / "work.txt").write_text("new")
    os.symlink("/etc/passwd", there / "bad")
    out = subprocess.run([sys.executable, "-I", remote_agent.__file__, "packto", str(tmp_path / "back.tar"), str(there)],
                         capture_output=True, check=True).stdout

    class T:
        def run(self, *_a, **_k):
            return subprocess.CompletedProcess([], 0, out, b"")

    m = placement.IncusMachine(T(), root="/nowhere", pull=lambda _there, dest: shutil.copy(tmp_path / "back.tar", dest))
    said = _back(there, here, tmp_path, m=m)
    assert _tree(here) == {**was, "work.txt": "new"} and said.endswith(": bad.")
    prints = json.loads(out)
    prints["files"]["0/work.txt"] = hashlib.sha256(b"other").hexdigest()
    with pytest.raises(remote.RemoteRefused, match="none of it was put back"), \
            open(tmp_path / "back.tar", "rb"):
        placement.check_pulled(tmp_path / "back.tar", prints, tmp_path)


# The Linux VM's way, twice: the second time what is there is what is here.
def test_the_vm_has_what_is_here_before_the_second_run(here, tmp_path):
    s = vm_session.Session(transport=remote.LocalTransport(), guest="PY", popen=lambda argv: None)
    s.m = remote.Machine(remote.LocalTransport(), root=str(tmp_path / "root"))
    s.there = lambda p: f"{tmp_path}/vm{p}"
    vm = Path(s.there(here))
    was = _tree(here)
    s.places, s._project = [here], here
    s.push([here])
    assert _tree(vm) == was
    (vm / "work.txt").write_text("new")
    os.symlink("/etc/passwd", vm / "bad")
    (vm / "data").unlink()
    (vm / "data").mkdir()
    assert s.finish() == ""
    assert _tree(here) == {**was, "work.txt": "new"}
    assert [("bad" in t, "data" in t) for t in s.told] == [(True, False), (False, True), (False, True)]
    s.push([here])
    assert _tree(vm) == _tree(here)


# Where the system takes "A" and "a" for one (a Mac, Windows; here a folder of memory made so), what came back as "DATA" does
# not take the place of the person's own link "data", nor does a link through "DATA" lead out by it.
INSENSITIVE = '''
import json, os, subprocess, sys
from pathlib import Path
from harness.entries import brought_home, remote
at = Path(sys.argv[1])
subprocess.run(["mount", "-t", "tmpfs", "-o", "casefold", "none", str(at)], check=True)
(at / "x").mkdir()
subprocess.run(["chattr", "+F", str(at / "x")], check=True)
got, here, disk = at / "x" / "got", at / "x" / "here", at / "disk"
for d in (got, here / "Deep", here / "Conf", disk):
    d.mkdir(parents=True)
(disk / "big").write_text("mine")
os.symlink(disk, here / "data")
os.symlink(disk, here / "Deep" / "far")
(here / "Conf" / "c").write_text("c")
(here / "Work").write_text("old")
for d in sys.argv[2:]:
    (got / d).mkdir(parents=True)
    (got / d / "f").write_text("new")
(got / "work").write_text("new")
os.symlink("DATA/big", got / "sly")
os.symlink("CONF/c", got / "sly2")
remote.spool_dir = lambda: str(at / "x")
said = remote.mirror(got, here, ("Conf",) if "conf" in sys.argv else ())
print(json.dumps([sorted(os.listdir(here)), os.readlink(here / "data"), os.readlink(here / "Deep" / "far"),
                  sorted(os.listdir(disk)), (here / "Work").read_text(), said]))
'''


@pytest.mark.parametrize("names", [["DATA"], ["DATA", "deep", "conf"], ["conf"]])
def test_a_name_in_other_letters_is_the_same_name(tmp_path, names):
    at = tmp_path / "cf"
    at.mkdir()
    able = subprocess.run(["unshare", "-rm", "sh", "-c", 'mount -t tmpfs -o casefold none "$1" && mkdir "$1/x" && chattr +F "$1/x"',
                           "sh", str(at)], check=False, capture_output=True)
    if able.returncode:
        pytest.skip(f"no folder that takes A and a for one can be made here: {able.stderr.decode()[-200:]}")
    p = subprocess.run(["unshare", "-rm", sys.executable, "-c", INSENSITIVE, str(at), *names],
                       check=False, capture_output=True, text=True, cwd=Path(remote.__file__).parents[2])
    assert p.returncode == 0, p.stderr
    listed, data, far, disk, work, said = json.loads(p.stdout)
    assert listed == sorted(["data", "Deep", "Work", "Conf" if "conf" in names else "sly2"])
    assert data == far == f"{at}/disk" and disk == ["big"] and work == "new"
    assert any("sly" in s for s in said), said


# What an entry keeps between its runs: a link there that leads out stays too.
def test_a_link_out_of_what_an_entry_keeps_stays(tmp_path):
    from tests.entries.test_brought_home import Trip

    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    for name in ("mine", "gone", "turned"):
        os.symlink("/opt/mine", home / "skills" / name)
    trip = Trip(home, tmp_path)
    at = trip.there / "skills"
    (at / "mine").unlink()
    (at / "mine").mkdir()
    (at / "mine" / "s.md").write_text("made there")
    (at / "gone").unlink()
    (at / "turned").unlink()
    os.symlink("../skills", at / "turned")
    os.symlink("/opt/new", at / "new")
    (at / "ok.md").write_text("ok")
    said = trip.back()
    assert {n: os.readlink(home / "skills" / n) for n in ("mine", "gone", "turned")} == dict.fromkeys(
        ("mine", "gone", "turned"), "/opt/mine")
    assert (home / "skills" / "ok.md").read_text() == "ok" and not os.path.lexists(home / "skills" / "new")
    kept, = home.glob("from-machines/*/skills/mine/s.md")
    assert kept.read_text() == "made there" and str(kept.parents[2]) in said
    assert all(f": skills/{n}" in said for n in ("new", "gone", "turned", "mine/s.md")), said


# One whole run of an entry on the machine, in a project with such links.
def test_a_run_on_a_machine_in_a_project_with_links_out_of_it(tmp_path, monkeypatch):
    script = entry.WRITER + r'''
assert not os.path.exists("data") and os.path.islink("data")
os.remove("kept")
os.makedirs("kept")
open("kept/result.txt", "w").write("made there")
os.symlink("/etc/passwd", "bad")
os.symlink(os.path.join(os.getcwd(), "pkg", "new.py"), "pkg/whole")
'''
    disk = tmp_path / "disk"
    disk.mkdir()
    (disk / "big.csv").write_text("mine")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    w, close = entry._world(tmp_path, monkeypatch, script=script)
    ws = w["run"] / "ws"
    os.symlink(disk, ws / "data")
    os.symlink(disk, ws / "kept")
    try:
        events = []
        outcome = entry._run(w, on_event=events.append)
    finally:
        close()
    assert outcome.status == "completed", outcome
    what = [e.get("control") or e["event"] for e in events]
    at = what.index("links_not_sent")
    assert what[at - 1] == "adapter_started" and events[at]["reason"].endswith("so this run works without it: data and kept.")
    assert os.readlink(ws / "pkg" / "whole") == "../pkg/new.py"
    assert (ws / "pkg" / "new.py").read_text() == "x = 1\n" and not (ws / "old.txt").exists()
    assert os.readlink(ws / "data") == os.readlink(ws / "kept") == str(disk) and not os.path.lexists(ws / "bad")
    assert _tree(disk) == {"big.csv": "mine"}
    kept, = Path(remote.spool_dir()).glob("hx-kept-*/kept/result.txt")
    assert kept.read_text() == "made there"
    said = "\n".join(outcome.problems)
    assert "that lead out of the project: bad." in said and str(kept.parents[1]) in said and "You can delete that folder" in said
    assert "the run there worked without it: data and kept." in said


# An entry that does not work in the project misses nothing of it.
def test_a_run_outside_the_project_is_not_told_of_its_links(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    w, close = entry._world(tmp_path, monkeypatch, sandbox={"workspace": "none"})
    os.symlink(tmp_path / "ptmp", w["run"] / "ws" / "data")
    monkeypatch.setattr(remote, "not_sent", lambda *_a: pytest.fail("looked through the project"))
    try:
        events = []
        outcome = entry._run(w, on_event=events.append)
    finally:
        close()
    assert outcome.status == "completed", outcome
    assert "links_not_sent" not in [e.get("control") for e in events]


def test_an_archive_that_is_refused_is_kept(tmp_path):
    here = tmp_path / "project"
    (here / "a" / "b").mkdir(parents=True)
    archive = _archive([("0", DIR, ""), ("0/a2", DIR, ""), ("0/a2/work", FILE, "x"), ("0/a", LINK, "a2")])
    m = remote.Machine(_Packs(archive), root="/nowhere")
    plan = SimpleNamespace(back=[("/there", here)], covered={0: ["a/b"]}, sent={}, told=[])
    launch = SimpleNamespace(keys=None, guard=None, entry_name="Echo", spec=SimpleNamespace(chdir=here, mounts=()))
    said = remote._bring_back(m, plan, launch, "/run", None)
    kept, = Path(remote.spool_dir()).glob("hx-kept-*/came-back.tar")
    assert str(kept) in said and "came back as a link" in said and "You can delete it" in said
    with tarfile.open(fileobj=io.BytesIO(kept.read_bytes())) as tar:
        assert tar.extractfile("0/a2/work").read() == b"x"


# A full disk: what could not be put back is kept, and the other places come back all the same.
def test_one_place_that_cannot_be_put_back_does_not_cost_the_others(tmp_path, monkeypatch):
    full, other = tmp_path / "full", tmp_path / "other"
    full.mkdir()
    other.mkdir()
    archive = _archive([("0", DIR, ""), ("0/w", FILE, "x"), ("1", DIR, ""), ("1/w", FILE, "y")])
    plan = SimpleNamespace(back=[("/a", full), ("/b", other)], covered={}, sent={}, told=[])
    launch = SimpleNamespace(keys=None, guard=None, entry_name="Echo", spec=SimpleNamespace(chdir=full, mounts=()))
    mirror = remote.mirror

    def mirrored(got, here, *more):
        if here == full:
            raise OSError(errno.ENOSPC, "No space left on device")
        return mirror(got, here, *more)
    monkeypatch.setattr(remote, "mirror", mirrored)
    said = remote._bring_back(remote.Machine(_Packs(archive), root="/nowhere"), plan, launch, "/run", None)
    kept, = Path(remote.spool_dir()).glob("hx-kept-*/0")
    assert "No space left" in said and str(kept) in said and (kept / "w").read_text() == "x"
    assert (other / "w").read_text() == "y"


# A disk of 3 MB, full before what came back is unpacked.
FULL = '''
import json, os, shutil, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
from harness.entries import brought_home, remote
from tests.entries.test_remote_entry import _archive, _Packs
at = Path(sys.argv[1])
subprocess.run(["mount", "-t", "tmpfs", "-o", "size=3m", "none", str(at)], check=True)
remote.spool_dir = lambda: str(at)
if "no name" in sys.argv:
    def refused(*_a, **_k):
        raise PermissionError(1, "Operation not permitted")
    os.link = refused
archive = _archive([("0", b"5", ""), ("0/big", b"0", "x" * (2 << 20))])
here = at / "project"
here.mkdir()
plan = SimpleNamespace(back=[("/there", here)], covered={}, sent={}, told=[])
launch = SimpleNamespace(keys=None, guard=None, entry_name="Echo", spec=SimpleNamespace(chdir=here, mounts=()))
said = remote._bring_back(remote.Machine(_Packs(archive), root="/nowhere"), plan, launch, "/run", None)
kept = list(at.glob("hx-kept-*/*"))
print(json.dumps([said, [str(p) for p in kept], all(p.read_bytes() == archive for p in kept), sorted(os.listdir(at))]))
'''


@pytest.mark.parametrize("how", ["", "no name"])
def test_what_came_back_to_a_full_disk_is_kept_or_said_to_be_lost(tmp_path, how):
    at = tmp_path / "full"
    at.mkdir()
    able = subprocess.run(["unshare", "-rm", "sh", "-c", 'mount -t tmpfs -o size=3m none "$1"', "sh", str(at)], check=False,
                          capture_output=True)
    if able.returncode:
        pytest.skip(f"no small disk can be made here: {able.stderr.decode()[-200:]}")
    p = subprocess.run(["unshare", "-rm", sys.executable, "-c", FULL, str(at), how], check=False, capture_output=True,
                       text=True, cwd=Path(remote.__file__).parents[2])
    assert p.returncode == 0, p.stderr
    said, kept, whole, left = json.loads(p.stdout)
    assert "No space left on device" in said
    if how:
        assert kept == [] and left == ["project"] and "could not be kept here either" in said, (said, left)
    else:
        assert whole and len(kept) == 1 and f"All that came back is in {kept[0]}" in said, (said, left)


def test_what_cannot_be_kept_leaves_no_empty_folder(tmp_path):
    said = remote.kept_copy(tmp_path / "gone")
    assert "could not be kept here either" in said and not list(Path(remote.spool_dir()).glob("hx-kept-*"))


# The whole project came back as one file: that does not take the place of all that is here.
def test_a_folder_that_came_back_as_a_file_stays(here, tmp_path):
    was = _tree(here)
    plan = SimpleNamespace(back=[("/there", here)], covered={}, sent={}, told=[])
    launch = SimpleNamespace(keys=None, guard=None, entry_name="Echo", spec=SimpleNamespace(chdir=here, mounts=()))
    m = remote.Machine(_Packs(_archive([("0", FILE, "x")])), root="/nowhere")
    said = remote._bring_back(m, plan, launch, "/run", None)
    assert here.is_dir() and _tree(here) == was
    kept, = Path(remote.spool_dir()).glob("hx-kept-*/0")
    assert kept.read_text() == "x" and f"{kept}. You can delete it" in said and "is a folder here" in said


# What Python gives up on (folders too deep in one another, a name it cannot read) is refused and kept as any other.
@pytest.mark.parametrize("exc", [RecursionError("maximum recursion depth exceeded"), ValueError("embedded null byte")])
def test_an_archive_that_python_gives_up_on_is_kept(here, tmp_path, monkeypatch, exc):
    def unpack(*_a):
        raise exc
    monkeypatch.setattr(remote, "unpack", unpack)
    archive = _archive([("0", DIR, ""), ("0/w", FILE, "x")])
    (tmp_path / "back.tar").write_bytes(archive)
    prints = json.dumps({"sha256": hashlib.sha256(archive).hexdigest(), "files": {}}).encode()

    class T:
        def run(self, *_a, **_k):
            return subprocess.CompletedProcess([], 0, prints, b"")

    for m in (remote.Machine(_Packs(archive), root="/nowhere"),
              placement.IncusMachine(T(), root="/nowhere", pull=lambda _there, dest: shutil.copy(tmp_path / "back.tar", dest))):
        with pytest.raises(remote.RemoteRefused) as said:
            _back(tmp_path / "there", here, tmp_path, m=m)
        kept, = Path(remote.spool_dir()).glob("hx-kept-*/came-back.tar")
        assert str(kept) in str(said.value) and kept.read_bytes() == archive
        assert ("too deep" if isinstance(exc, RecursionError) else "null byte") in str(said.value)
        shutil.rmtree(kept.parent)


# The person's link may be in a folder that is never sent.
def test_a_link_through_one_of_the_persons_in_a_folder_that_is_not_sent(here, tmp_path):
    (here / "__pycache__").mkdir()
    os.symlink(tmp_path / "disk", here / "__pycache__" / "theirs")
    there = tmp_path / "there"
    shutil.copytree(here, there, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    os.symlink("__pycache__/theirs/big.csv", there / "sly")
    was = _tree(here)
    assert ": sly." in _back(there, here, tmp_path) and _tree(here) == was


# A new link that says the whole path of a file of the project leads to that file here too.
def test_a_new_link_into_the_project_comes_back_as_a_relative_one(here, tmp_path):
    there = tmp_path / "there"
    at = "/srv/work/project"
    os.symlink(f"{at}/work.txt", here / "whole")
    shutil.copytree(here, there, symlinks=True)
    was = _tree(here)
    new = {"a": f"{at}/work.txt", "deep/er/b": f"{at}/deep//f", "deep/top": at, "top": f"{at}/", "via": "a", "gone": f"{at}/later",
           "up": f"{at}/../secret", "mine": f"{at}/data/big.csv", "other": f"{at}-2/f", "shut": f"{at}/conf/x", "etc": "/etc/passwd",
           "up2": f"{at}/deep/../../secret"}
    for rel, to in new.items():
        os.symlink(to, there / rel)
    into = tmp_path / "into"
    into.mkdir()
    left = remote.Machine(remote.LocalTransport(), root=str(tmp_path / "root")).fetch([str(there)], into, {0: ["conf"]})
    still = remote.inward(into / "0", here, left[0], [at], ("conf",))
    said = "\n".join(remote.mirror(into / "0", here, ("conf",), still))
    assert _tree(here) == {**was, "a": "-> work.txt", "deep/er/b": "-> ../../deep//f", "deep/top": "-> ..", "top": "-> .", "via": "-> a",
                           "gone": "-> later"}
    assert (here / "deep" / "er" / "b").read_text() == "old" and (here / "deep" / "top").resolve() == here
    assert all(name in said for name in ("etc", "mine", "other", "shut", "up", "up2")) and "whole" not in said, said


# What an entry keeps between its runs: the same, and the person's own link there, by its whole path, stays as it is.
def test_a_new_link_into_what_an_entry_keeps_comes_back(tmp_path):
    from tests.entries.test_brought_home import Trip

    home = tmp_path / "home"
    (home / "versions" / "1").mkdir(parents=True)
    os.symlink("/home/me/versions/1", home / "mine")
    trip = Trip(home, tmp_path)
    os.symlink("/home/me/versions/1", trip.there / "current")
    os.symlink("/home/me/mine/x", trip.there / "through")
    got = tmp_path / "into"
    got.mkdir()
    left = remote.Machine(remote.LocalTransport(), root=str(tmp_path / "root")).fetch([str(trip.there)], got)
    launch = SimpleNamespace(keys=None, entry_name="Echo", spec=SimpleNamespace(
        chdir="/", mounts=(("--unshare-net",), ("--bind", str(tmp_path), "/home/me-not"), ("--bind", str(home), "/home/me"))))
    said = "\n".join(remote._put_back(got / "0", home, trip.sent, (), left[0], launch))
    assert os.readlink(home / "current") == "versions/1" and os.readlink(home / "mine") == "/home/me/versions/1"
    assert not os.path.lexists(home / "through") and ": through." in said and "mine" not in said, said


def test_what_a_run_works_without_is_said_before_it(here, tmp_path):
    assert remote.not_sent(here, []).endswith("without it: beside, data, deep/er/far and through.")
    assert remote.not_sent(here, [tmp_path / "disk"]) == "" == remote.not_sent(tmp_path / "none", [])
