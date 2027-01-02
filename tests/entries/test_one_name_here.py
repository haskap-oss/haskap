# tests/entries/test_one_name_here.py
# Purpose: What a run on another machine leaves, put back where the system takes two names for one, "A" for "a" (a Mac, Windows;
#   here a folder of memory made so, which says nothing of those two themselves), costs no file of the person's: what the run
#   made under such a name is put beside what is here, or kept where the person is told. And so is what it made under a name
#   that another program takes in that very moment.
# Used by: pytest.

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import remote

CASES = '''
import json, os, shutil, subprocess, sys
from pathlib import Path
at = Path(sys.argv[1])
subprocess.run(["mount", "-t", "tmpfs", "-o", "casefold", "none", str(at)], check=True)
for name in ("one", "two"):
    (at / name).mkdir()
subprocess.run(["chattr", "+F", str(at / "one")], check=True)
from harness.entries import remote
from tests.entries import test_links_turned
from tests.entries.test_links_turned import Place

# Files by their names, what is put for them there, and links ("-> ").
def put(top, files):
    for name, text in files.items():
        p = top / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if text.startswith("-> "):
            os.symlink(text[3:], p)
        elif name.endswith("/"):
            p.mkdir(exist_ok=True)
        else:
            p.write_text(text)

def removed(there, name):
    shutil.rmtree(there / name) if (there / name).is_dir() else (there / name).unlink()

def twice(there, name):
    (there / name).write_text("other")
    os.link(there / name, there / "zz")

out = {}
def tried(name, was, run):
    for how in ("project", "home", "vm", "incus"):
        # What came back is unpacked where the names are one too, and where they are not.
        for spool in ("one", "two") if how in ("project", "home") else ("one",):
            remote.spool_dir = lambda spool=spool: str(at / spool)
            tmp = at / "two" / f"t{len(out)}"
            tmp.mkdir()
            place = Place(tmp, how)
            # (The copy that the run changes is on a disk that tells the names apart, as a Linux machine's.)
            here = place.here = at / "one" / f"h{len(out)}"
            shutil.copytree(tmp / "here", here, symlinks=True)
            place.vm.places, place.vm._project = [here], here
            place.into = at / spool / f"i{len(out)}"
            place.into.mkdir()
            put(here, was)
            try:
                said = place.run(run)
            except (remote.RemoteRefused, AssertionError) as exc:
                said = f"not put back: {exc}"
            tree = test_links_turned._tree(here)
            beside = [p.read_text() for d in (at / spool).glob("hx-kept-*") for p in d.rglob("*") if p.is_file()]
            for d in (at / spool).glob("hx-kept-*"):
                shutil.rmtree(d)
            beside += [v for k, v in tree.items() if k.startswith("from-machines/") and v != "/"]
            own = {k: v for k, v in tree.items() if not k.startswith(("from-machines", "projects.lock", "data", "d/")) and k != "d"}
            out[f"{name} {how} {spool}"] = [own, sorted(beside), said]

for up, a, b in (("", "bk", "BK"), ("up/to/", "\\u00e9k", "\\u00c9K"), ("up/to/", "e\\u0301k", "\\u00e9k")):
    was, which = {f"{up}{a}/keep": "mine", f"{up}{a}/c/deep": "mine too"}, f"{up}{a}"
    tried(f"folder {which}", was, lambda t: put(t, {f"{up}{b}/new": "new"}))
    tried(f"empty {which}", was, lambda t: put(t, {f"{up}{b}/": ""}))
    tried(f"again {which}", was, lambda t: [removed(t, up + a), put(t, {f"{up}{b}/new": "new"})])
    tried(f"called {which}", was, lambda t: os.rename(t / (up + a), t / (up + b)))
    one = {up + a: "mine"}
    tried(f"file {which}", one, lambda t: put(t, {up + b: "other"}))
    tried(f"both {which}", one, lambda t: put(t, {up + a: "changed", up + b: "other"}))
    tried(f"renamed {which}", one, lambda t: os.rename(t / (up + a), t / (up + b)))
    tried(f"over {which}", one, lambda t: put(t, {f"{up}{b}/new": "new"}))
    tried(f"under {which}", was, lambda t: put(t, {up + b: "other"}))
    tried(f"link {which}", {up + a: "-> up", f"{up}up/x": "x"}, lambda t: put(t, {up + b: "other"}))
    tried(f"two {which}", was, lambda t: put(t, {up + b: "other", up + a + "x": "1", up + b + "X": "2", up + b + "x": "3"}))
    tried(f"inside {which}", {f"{up}{a}/l": "-> ../up"}, lambda t: put(t, {f"{up}{b}/l": "other"}))
    tried(f"above {which}", {f"{up}{a}/c/l": "-> ../../up"}, lambda t: put(t, {f"{up}{b}/c": "other"}))
tried("linked", {"bk": "mine"}, lambda t: twice(t, "BK"))
# A database, and the log that SQLite keeps beside it.
IS = "SQLite format 3\\0"
db, log = {"k.db": IS + "mine"}, {"k.db": IS + "mine", "k.db-wal": "my log"}
tried("dbnew", db, lambda t: put(t, {"K.db": IS + "other", "K.db-wal": "its log"}))
tried("dbin", {"a/k.db": IS + "mine"}, lambda t: put(t, {"A/k.db": IS + "other", "A/k.db-wal": "its log"}))
tried("dblone", db, lambda t: put(t, {"K.db-wal": "its log"}))
tried("dbold", log, lambda t: [removed(t, "k.db-wal"), put(t, {"k.db": IS + "changed", "K.db-wal": "its log"})])
tried("dbmine", log, lambda t: put(t, {"K.db": IS + "other"}))
tried("dbordinary", {"K.db-wal": "mine"}, lambda t: put(t, {"k.db": IS + "other", "k.db-wal": "its log"}))
tried("dbboth", {"k.db": IS + "mine", "K.db-wal": "my log"}, lambda t: put(t, {"new": "new"}))
tried("dbtwo", {}, lambda t: put(t, {"K.db": IS + "1", "k.db": IS + "2", "k.db-wal": "its log"}))
tried("dbfolder", log, lambda t: put(t, {"K.db/new": "new"}))
tried("dbfolders", db, lambda t: put(t, {"K.db/new": "new", "K.db-wal": "its log"}))
tried("linknew", {}, lambda t: put(t, {"BK": "new", "bk": "-> d"}))
print(json.dumps(out))
'''


@pytest.fixture(scope="module")
def came(tmp_path_factory):
    at = tmp_path_factory.mktemp("cf")
    able = subprocess.run(["unshare", "-rm", "sh", "-c", 'mount -t tmpfs -o casefold none "$1" && mkdir "$1/x" && chattr +F "$1/x"',
                           "sh", str(at)], check=False, capture_output=True)
    if able.returncode:
        pytest.skip(f"no folder can be made here that takes two names for one: {able.stderr.decode()[-200:]}")
    p = subprocess.run(["unshare", "-rm", sys.executable, "-c", CASES, str(at)], check=False, capture_output=True, text=True,
                       cwd=Path(remote.__file__).parents[2])
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout.replace("SQLite format 3\\u0000", ""))


# What each case leaves here: what is at the name as it was here (None: nothing needs to be), and what is kept beside.
@pytest.mark.parametrize(("case", "here", "beside"), [
    ("folder", {"/keep": "mine", "/c/deep": "mine too", "/new": "new"}, []),
    ("empty", {"/keep": "mine", "/c/deep": "mine too"}, []),
    ("again", {"/keep": None, "/c/deep": None, "/new": "new"}, []),
    ("called", {"/keep": "mine", "/c/deep": "mine too"}, []),
    ("file", {"": "mine"}, ["other"]),
    ("both", {"": "changed"}, ["other"]),
    ("renamed", {"": "mine"}, []),
    ("over", {"": "mine"}, ["new"]),
    ("under", {"/keep": "mine", "/c/deep": "mine too"}, ["other"]),
    ("inside", {"/l": "-> ../up"}, ["other"]),
    ("above", {"/c": "/", "/c/l": "-> ../../up"}, ["other"]),
    ("link", {"": "-> up"}, ["other"])])
def test_what_is_here_stays_and_what_came_beside_it_is_there(came, case, here, beside):
    cases = {k: v for k, v in came.items() if k.startswith(f"{case} ")}
    assert len(cases) == 18
    wrong = {}
    for which, (own, kept, said) in cases.items():
        name = which.split(" ")[1]
        got = {end: own.get(name + end) for end in here}
        if got != here or kept != beside or bool(beside) != ("takes their names for" in said):
            wrong[which] = (own, kept, said)
    assert not wrong, json.dumps(wrong, indent=1)


# Of three new ones with one name here, one is put there and the two others beside each other.
def test_each_of_what_has_one_name_is_there(came):
    for which in (k for k in came if k.startswith("two ")):
        own, beside, said = came[which]
        (name, one), = ((k, v) for k, v in own.items() if v in ("1", "2", "3"))
        assert sorted([one, *beside]) == ["1", "2", "3", "other"] and said.count("You can delete that folder") == 1, came[which]
        assert own[which.split(" ")[1] + "/keep"] == "mine" and len(name) == len(which.split(" ")[1]) + 1


def test_a_second_name_of_a_file_that_is_left_out_has_what_that_had(came):
    for which in (k for k in came if k.startswith("linked")):
        own, beside, _said = came[which]
        assert (own["bk"], own["zz"], beside) == ("mine", "other", ["other"]), (which, came[which])


# A file that another program makes here in the moment that the run's is put there, under its name, is no twin of the run's own.
def test_a_file_made_here_in_that_very_moment_stays_and_the_runs_is_kept(tmp_path, monkeypatch):
    got, here = tmp_path / "got", tmp_path / "here"
    for d in (got, here, tmp_path / "spool"):
        d.mkdir()
    for n in range(4000):
        (got / f"f{n:04}").write_text("new")
    (got / "last").write_text("the run's")
    monkeypatch.setattr(remote, "spool_dir", lambda: str(tmp_path / "spool"))
    makes = ("import os, sys\nprint(flush=True)\nwhile not os.path.exists('f0000'): pass\n"
             "open('last', 'x').write('of another')")
    with subprocess.Popen([sys.executable, "-c", makes], cwd=here, stdout=subprocess.PIPE) as other:
        other.stdout.readline()
        said = " ".join(remote.mirror(got, here))
    assert other.returncode == 0 and (here / "last").read_text() == "of another" and len(os.listdir(here)) == 4001
    kept, = (tmp_path / "spool").glob("hx-kept-*/last")
    assert kept.read_text() == "the run's" and str(kept.parent) in said
    assert "Another program here" in said and said.count(": last.") == 1 and "takes their names" not in said


# A database's log is never beside another database, whose system would take it for that one's own, and is kept with its own.
@pytest.mark.parametrize(("case", "here", "beside"), [
    ("dbnew", {"k.db": "mine"}, ["its log", "other"]),
    ("dbin", {"a/k.db": "mine"}, ["its log", "other"]),
    ("dblone", {"k.db": "mine"}, ["its log"]),
    ("dbold", {"k.db": "changed"}, ["its log"]),
    ("dbmine", {"k.db": "mine", "k.db-wal": "my log"}, ["other"]),
    ("dbordinary", {"K.db-wal": "mine"}, ["its log", "other"]),
    ("dbboth", {"k.db": "mine", "K.db-wal": "my log", "new": "new"}, []),
    ("dbtwo", {"K.db": "1"}, ["2", "its log"]),
    ("dbfolder", {"k.db": "mine", "k.db-wal": "my log"}, ["new"]),
    ("dbfolders", {"k.db": "mine"}, ["its log", "new"])])
def test_a_log_goes_where_its_database_goes(came, case, here, beside):
    cases = {k: v for k, v in came.items() if k.startswith(f"{case} ")}
    assert len(cases) == 6
    wrong = {k: v for k, v in cases.items() if ({n: is_ for n, is_ in v[0].items() if is_ != "/"}, sorted(v[1])) != (here, beside)}
    assert not wrong, json.dumps(wrong, indent=1)


def test_a_new_link_whose_name_is_taken_is_said_to_be_that(came):
    for which in (k for k in came if k.startswith("linknew")):
        own, _beside, said = came[which]
        assert own["BK"] == "new" and "computer takes" in said and "lead out" not in said, came[which]
